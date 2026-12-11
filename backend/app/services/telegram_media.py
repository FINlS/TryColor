from uuid import UUID

import psycopg

from app.color_science.conversion import srgb_to_hex
from app.core.database import connect_database
from app.image_processing.core import ImageProcessingError
from app.repositories import projects
from app.repositories.media import Asset, MediaError, revision, variant
from app.services.catalog import match_catalogs
from app.services.project_media import Preview, ProjectMedia

_PRIVACY = (
    "Use a private chat. Telegram and this service receive your photo; the service stores it privately. "
    "File uploads preserve the bytes Telegram delivers, which can include EXIF. Telegram photos may be compressed. "
    "Deleting a project removes access here, not copies already sent to Telegram. Send /mediaaccept to allow uploads."
)
_MEDIA_HELP = _PRIVACY + (
    "\n\n"
    "Attach a photo or file with caption /upload PROJECT_ID (20 MiB max).\n"
    "Attach a PNG file with caption /maskfile REVISION_ID to import a mask.\n"
    "/images PROJECT_ID [page], /photo REVISION_ID, /original REVISION_ID\n"
    "/crop REVISION_ID x y width height [0|90|180|270]\n"
    "/mask REVISION_ID x y [tolerance] [save]\n"
    "/surfaces REVISION_ID [page], /showmask SURFACE_ID [version]\n"
    "/brush SURFACE_ID version add|erase x y radius\n"
    "/restoremask SURFACE_ID current_version previous_version\n"
    "/analyze SURFACE_ID version [red_gain blue_gain], /pick REVISION_ID x y [red_gain blue_gain]\n"
    "/paint SURFACE_ID version #809070, /variants REVISION_ID [page], /variant ID [before]\n"
    "/comparevariants VARIANT_ID VARIANT_ID\n"
    "/matchphoto SURFACE_ID version [official|demo]\n"
    "/deletephoto REVISION_ID confirm, /deletevariant ID confirm\n"
    "Coordinates refer to the saved revision, not to the scaled preview on screen."
)

MEDIA_COMMANDS = {
    "/media", "/mediaaccept", "/upload", "/maskfile", "/images", "/photo", "/original", "/crop", "/mask", "/brush",
    "/analyze", "/pick", "/paint", "/variants", "/variant", "/deletephoto", "/deletevariant", "/matchphoto",
    "/surfaces", "/showmask", "/restoremask", "/comparevariants",
}


def format_matches(db, lab, mode):
    if mode not in {"official", "demo"}:
        raise ValueError
    result = match_catalogs(db, lab, limit=5)
    entries = getattr(result, mode)
    heading = "DEMO (synthetic, not for purchase)" if mode == "demo" else "Official digital catalog"
    lines = [heading]
    for row in entries:
        source = f"{row.manufacturer_name} / " if row.manufacturer_name else ""
        lines.append(f"{row.code} {row.name} | {source}{row.catalog_name} | \u0394E00 {row.delta_e00:.4f}")
    if not entries:
        lines.append("No compatible published colors. Use demo mode to see synthetic examples.")
    excluded = getattr(result, mode + "_excluded", 0)
    if excluded:
        lines.append(f"Excluded {excluded} entries with no comparable digital profile.")
    lines.append("Compare digital swatches only. Check a physical paint sample before buying.")
    return "\n".join(lines)


def _operation(command, args, parse_color):
    parts = args.split()
    if command in {"/images", "/variants", "/surfaces"} and len(parts) in {1, 2}:
        page = int(parts[1]) if len(parts) == 2 else 1
        if 1 <= page <= 1000:
            return (command[1:], UUID(parts[0]), page), {}
    if command == "/showmask" and len(parts) in {1, 2}:
        return ("show_mask", UUID(parts[0]), _version(parts[1]) if len(parts) == 2 else None), {}
    if command == "/restoremask" and len(parts) == 3:
        return ("restore_mask", UUID(parts[0]), _version(parts[1]), _version(parts[2])), {}
    if command in {"/photo", "/original"} and len(parts) == 1:
        return ("preview" if command == "/photo" else "original", UUID(parts[0])), {}
    if command in {"/deletephoto", "/deletevariant"} and len(parts) in {1, 2}:
        identifier = UUID(parts[0])
        if len(parts) == 1:
            return ("confirm", command, identifier), {}
        if parts[1] == "confirm":
            return ("delete_image" if command == "/deletephoto" else "delete_variant", identifier), {}
    if command == "/variant" and (len(parts) == 1 or len(parts) == 2 and parts[1] == "before"):
        return ("view_variant", UUID(parts[0])), {"before": len(parts) == 2}
    if command == "/comparevariants" and len(parts) == 2:
        return ("compare_variants", UUID(parts[0]), UUID(parts[1])), {}
    if command == "/crop" and len(parts) in {5, 6}:
        return ("revise", UUID(parts[0]), tuple(map(int, parts[1:5])), int(parts[5]) if len(parts) == 6 else 0), {}
    if command == "/mask":
        save = bool(parts and parts[-1] == "save")
        parts = parts[:-1] if save else parts
        if len(parts) in {3, 4}:
            return ("suggest_mask", UUID(parts[0]), int(parts[1]), int(parts[2]), float(parts[3]) if len(parts) == 4 else 12.0), {"save": save}
    if command == "/brush" and len(parts) == 6 and parts[2] in {"add", "erase"}:
        return ("edit_mask", UUID(parts[0]), _version(parts[1]), parts[2], *map(int, parts[3:])), {}
    if command in {"/analyze", "/pick"}:
        base = 2 if command == "/analyze" else 3
        if len(parts) in {base, base + 2}:
            wb = tuple(map(float, parts[base:])) or None
            if command == "/analyze":
                return ("analyze", UUID(parts[0]), _version(parts[1]), wb), {}
            return ("eyedropper", UUID(parts[0]), tuple(map(int, parts[1:3])), wb), {}
    if command == "/paint" and len(parts) >= 3:
        return ("paint", UUID(parts[0]), _version(parts[1]), parse_color(" ".join(parts[2:]))), {}
    if command == "/matchphoto" and len(parts) in {2, 3}:
        mode = parts[2] if len(parts) == 3 else "official"
        if mode in {"official", "demo"}:
            return ("matchphoto", UUID(parts[0]), _version(parts[1]), mode), {}
    raise ValueError


def _version(value):
    version = int(value)
    if not 1 <= version < 2**31 - 1:
        raise ValueError
    return version


def _attachment(message, command):
    document = message.get("document")
    if isinstance(document, dict):
        return document, document.get("mime_type")
    photos = message.get("photo")
    if command == "/upload" and isinstance(photos, list) and photos:
        photo = max(photos, key=lambda f: f["width"] * f["height"])
        return photo, "image/jpeg"
    raise MediaError("Attach a photo or a supported file with the command in its caption. Use a PNG document for masks.")


def media_reply(settings, owner_id, command, args, *, message, download, parse_color) -> Preview | Asset:
    if command == "/media":
        return Preview(_MEDIA_HELP)
    if command == "/mediaaccept":
        if args.strip():
            return Preview(_PRIVACY)
        try:
            with connect_database(settings) as db:
                owner = projects.telegram_owner(db, owner_id, create_if_missing=True)
                db.execute("UPDATE public.user_settings SET telegram_media_consent = true WHERE user_id = %s", (owner,))
            return Preview("Uploads enabled. See /media for the upload and editing commands.")
        except psycopg.Error:
            return Preview("Could not enable uploads. Try again later.")
    if command in {"/upload", "/maskfile"}:
        try:
            identifier = UUID(args.strip())
            attachment, mime = _attachment(message, command)
            message_id = message.get("message_id")
            if command == "/upload" and (type(message_id) is not int or not 0 < message_id < 2**63):
                raise ValueError
            limit = (20 if command == "/upload" else 8) * 1024 * 1024
            if attachment.get("file_size", 0) > limit:
                raise MediaError(f"File exceeds {limit // 1024**2} MiB.")
        except MediaError as error:
            return Preview(str(error))
        except ValueError:
            return Preview("Invalid attachment caption. See /media.")
    else:
        try:
            operation, options = _operation(command, args, parse_color)
        except ValueError:
            return Preview("Invalid arguments. See /media for syntax.")

    try:
        with connect_database(settings) as db:
            owner = projects.telegram_owner(db, owner_id)
            if owner is None:
                return Preview("Resource not found.")
            if command in {"/upload", "/maskfile"}:
                # Check ownership before downloading an attachment and again when publishing it.
                if command == "/upload":
                    if projects.get(db, owner, identifier) is None:
                        return Preview("Resource not found.")
                else:
                    if revision(db, owner, identifier) is None:
                        return Preview("Resource not found.")
                consent = db.execute("SELECT telegram_media_consent FROM public.user_settings WHERE user_id = %s", (owner,)).fetchone()
                if not consent or not consent["telegram_media_consent"]:
                    return Preview(_PRIVACY)
        if command in {"/upload", "/maskfile"}:
            data = download(attachment["file_id"], limit)
            with connect_database(settings) as db:
                service = ProjectMedia(db, settings.blob_root, owner)
                return service.upload(identifier, message_id, data, mime) if command == "/upload" else service.mask_file(identifier, data)
        method, *parameters = operation
        with connect_database(settings) as db:
            service = ProjectMedia(db, settings.blob_root, owner)
            if method == "matchphoto":
                surface, version, mode = parameters
                estimate = service.analyze(surface, version, None)
                return Preview("Query: camera estimate.\n" + format_matches(db, estimate.lab, mode))
            if method == "confirm":
                action, identifier = parameters
                lookup = revision if action == "/deletephoto" else variant
                if lookup(db, owner, identifier) is None:
                    return Preview("Resource not found.")
                return Preview(f"This removes the item and related data. Confirm with {action} {identifier} confirm")
            result = getattr(service, method)(*parameters, **options)
            if method in {"analyze", "eyedropper"}:
                l, a, b = result.lab
                return Preview(f"Estimated from photo: {srgb_to_hex(result.srgb)}\nLab: {l:.2f} {a:.2f} {b:.2f}\n"
                               f"{result.sample_count} valid pixels. Camera estimate, not a paint measurement.")
            return result
    except (MediaError, ImageProcessingError) as error:
        return Preview(str(error))
    except (psycopg.Error, OSError):
        return Preview("Media storage is temporarily unavailable. Check saved items before retrying a change.")
