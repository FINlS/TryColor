from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from uuid import UUID

from PIL import Image, ImageChops, ImageDraw, ImageFilter
from psycopg import Connection
from psycopg.types.json import Jsonb

from app.color_science.conversion import DigitalColor
from app.image_processing.core import (
    TEXTURE_RECOLOR_VERSION, ImageProcessingError, PaintFinish, auto_mask, decode_image, decode_mask, edge_mask, encode_png,
    estimate_color, recolor_texture, transform_image,
)
from app.image_processing.lighting import LIGHTING_VERSION
from app.repositories import media, projects


@dataclass(frozen=True, slots=True)
class Preview:
    text: str
    data: bytes | None = None
    resource_id: UUID | None = None
    coverage_percent: float | None = None


class BrushConflict(media.MediaError):
    pass


@dataclass(frozen=True, slots=True)
class LightingInputs:
    mask_id: UUID
    raster: UUID
    mask_raster: UUID
    reference_rasters: tuple[UUID, ...]


def _required(row):
    if row is None:
        raise media.ResourceNotFound("Resource not found.")
    return row


def _open(store: media.MediaStore, key: UUID) -> Image.Image:
    with Image.open(BytesIO(store.read(key).data)) as source:
        return source.copy()


def _revision_preview(store, row):
    text = f"Revision: {row['id']}\n{row['width']} × {row['height']} px. Coordinates start at the top left (0, 0)."
    if row["warnings"]:
        text += "\nColor warnings: " + ", ".join(row["warnings"])
    return Preview(text, store.read(row["raster_id"]).data, row["id"])


def _paint_value(target: DigitalColor, finish: PaintFinish):
    return {"hex": target.hex, "srgb": target.srgb, "lab": target.effective_lab, "profile": target.profile,
            "requested_space": target.requested_space, "requested_value": target.requested_value,
            "in_srgb_gamut": target.in_srgb_gamut, "source": "digital_input", "finish": finish}


class ProjectMedia:
    def __init__(self, db: Connection, root: Path, owner: UUID):
        self.db, self.owner = db, owner
        self.store = media.MediaStore(db, root, owner)

    def upload(self, project_id: UUID, message_id: int, data: bytes, mime: str | None) -> Preview:
        return _revision_preview(self.store, self.upload_revision(project_id, data, mime, message_id=message_id))

    def upload_revision(self, project_id: UUID, data: bytes, mime: str | None, *,
                        message_id: int | None = None, upload_id: UUID | None = None):
        if (message_id is None) == (upload_id is None):
            raise ValueError("Expected one upload identifier")
        self.store.begin_write()
        project = self.db.execute(
            "SELECT id FROM public.projects WHERE id = %s AND user_id = %s FOR UPDATE", (project_id, self.owner),
        ).fetchone()
        _required(project)
        saved = self.db.execute(
            """SELECT r.* FROM public.image_revisions r JOIN public.project_images i ON i.id = r.image_id
               WHERE i.project_id = %s AND (i.telegram_message_id = %s OR i.miniapp_upload_id = %s) AND r.version = 1""",
            (project_id, message_id, upload_id),
        ).fetchone()
        if saved is None:
            received = decode_image(data, mime)
            original = self.store.write(data, received.mime)
            image_id = self.db.execute(
                """INSERT INTO public.project_images (project_id, original_id, telegram_message_id, miniapp_upload_id)
                   VALUES (%s, %s, %s, %s) RETURNING id""", (project_id, original, message_id, upload_id),
            ).fetchone()["id"]
            saved = self._save_revision(image_id, 1, received.image, received.warnings)
        return saved

    def _save_revision(self, image_id, version, picture, warnings):
        key = self.store.write(encode_png(picture), "image/png")
        return self.db.execute(
            """INSERT INTO public.image_revisions (image_id, raster_id, version, width, height, warnings)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
            (image_id, key, version, picture.width, picture.height, Jsonb(list(warnings))),
        ).fetchone()

    def revise(self, revision_id, crop, angle, *, relative=False):
        return _revision_preview(self.store, self.revise_revision(revision_id, crop, angle, relative=relative))

    def revise_revision(self, revision_id, crop, angle, *, relative=False):
        self.store.begin_write()
        row = _required(media.revision(self.db, self.owner, revision_id))
        base = row if relative else self.db.execute(
            "SELECT * FROM public.image_revisions WHERE image_id = %s AND version = 1", (row["image_id"],),
        ).fetchone()
        version = self.db.execute("SELECT max(version) + 1 AS next FROM public.image_revisions WHERE image_id = %s", (row["image_id"],)).fetchone()["next"]
        picture = transform_image(_open(self.store, base["raster_id"]), crop=crop, rotation=angle)
        return self._save_revision(row["image_id"], version, picture, base["warnings"])

    def image_rows(self, project_id, page):
        _required(projects.get(self.db, self.owner, project_id))
        return self.db.execute(
            """SELECT r.id, r.image_id, r.version, r.width, r.height, r.created_at FROM public.image_revisions r
               JOIN public.project_images i ON r.image_id = i.id WHERE i.project_id = %s
               ORDER BY r.created_at DESC, r.id DESC LIMIT 11 OFFSET %s""", (project_id, (page - 1) * 10),
        ).fetchall()

    def images(self, project_id, page):
        rows = self.image_rows(project_id, page)
        text = "\n".join(f"{r['id']} · v{r['version']} · {r['width']} × {r['height']}" for r in rows[:10])
        if len(rows) > 10:
            text += f"\nNext: /images {project_id} {page + 1}"
        return Preview(text or "No photo revisions on this page.")

    def original(self, revision_id):
        row = _required(media.revision(self.db, self.owner, revision_id))
        return self.store.read(row["original_id"])

    def preview(self, revision_id):
        return _revision_preview(self.store, _required(media.revision(self.db, self.owner, revision_id)))

    def delete_image(self, revision_id):
        self.store.begin_write()
        row = _required(media.revision(self.db, self.owner, revision_id))
        self.db.execute("DELETE FROM public.project_images WHERE id = %s", (row["image_id"],))
        return Preview("Photo and its revisions, masks and variants removed from the project.")

    def suggest_mask(self, revision_id, x, y, tolerance, *, save=False, mode="color"):
        if save:
            self.store.begin_write()
        row = _required(media.revision(self.db, self.owner, revision_id))
        picture = _open(self.store, row["raster_id"])
        if mode == "full":
            mask = Image.new("L", picture.size, 255)
        elif mode == "edges":
            mask = edge_mask(picture, (x, y), tolerance=tolerance)
        elif mode == "color":
            mask = auto_mask(picture, (x, y), tolerance=tolerance)
        else:
            raise ValueError("Unknown mask mode")
        hint = f"Preview only. Save with /mask {revision_id} {x} {y} {tolerance:g} save"
        return self._proposed_surface(revision_id, picture, mask, save, hint)

    def smart_mask(self, revision_id, segmenter, hints, *, save=False, fill_small_holes=False):
        if save:
            self.store.begin_write()
        row = _required(media.revision(self.db, self.owner, revision_id))
        picture = _open(self.store, row["raster_id"])
        mask = segmenter.predict(picture, (self.owner, row["raster_id"]), hints, fill_small_holes=fill_small_holes)
        return self._proposed_surface(revision_id, picture, mask, save, "Smart mask preview.")

    def selection_png(self, revision_id, hints, *, segmenter=None, fill_small_holes=False):
        row = _required(media.revision(self.db, self.owner, revision_id))
        picture = _open(self.store, row["raster_id"])
        if segmenter is None:
            mask = edge_mask(picture, hints[0][:2])
        else:
            mask = segmenter.predict(picture, (self.owner, row["raster_id"]), hints, fill_small_holes=fill_small_holes)
        return encode_png(mask)

    def _proposed_surface(self, revision_id, picture, mask, save, hint):
        surface = None
        if save:
            surface = self.db.execute("INSERT INTO public.surfaces (revision_id) VALUES (%s) RETURNING id", (revision_id,)).fetchone()["id"]
            hint = self._save_mask(surface, 1, mask)
        return self._mask_preview(picture, mask, hint, surface)

    def _save_mask(self, surface_id, version, mask):
        if not mask.getbbox():
            raise media.MediaError("The mask is empty and was not saved.")
        blob = encode_png(mask)
        if len(blob) > 8 * 1024 * 1024:
            raise media.MediaError("The mask exceeds 8 MiB.")
        key = self.store.write(blob, "image/png")
        self.db.execute("INSERT INTO public.surface_masks (surface_id, raster_id, version) VALUES (%s, %s, %s)", (surface_id, key, version))
        return f"Surface: {surface_id}\nMask version: {version}"

    def mask_file(self, revision_id, data):
        self.store.begin_write()
        row = _required(media.revision(self.db, self.owner, revision_id))
        picture = _open(self.store, row["raster_id"])
        mask = decode_mask(data, picture.size)
        surface = self.db.execute("INSERT INTO public.surfaces (revision_id) VALUES (%s) RETURNING id", (revision_id,)).fetchone()["id"]
        return self._mask_preview(picture, mask, self._save_mask(surface, 1, mask))

    def brush_asset(self, revision_id, surface_id, version, kind):
        row = _required(media.revision(self.db, self.owner, revision_id))
        latest = self._brush_mask(row, surface_id, version) if surface_id is not None else None
        key = row["raster_id"] if kind == "photo" else latest["raster_id"] if latest else None
        return self.store.read(key).data if key is not None else None

    def _brush_mask(self, row, surface_id, version):
        latest = self.surface_mask(row["id"], surface_id)
        if latest["version"] != version:
            raise BrushConflict
        return latest

    def surface_mask(self, revision_id, surface_id, version=None):
        row = _required(media.mask(self.db, self.owner, surface_id, version))
        if row["revision_id"] != revision_id:
            raise media.ResourceNotFound("Resource not found.")
        return row

    def save_brush(self, revision_id, surface_id, version, data, *, draft_id):
        self.store.begin_write()
        row = _required(media.revision(self.db, self.owner, revision_id))
        if surface_id is None:
            created = self.db.execute(
                "INSERT INTO public.surfaces (id, revision_id) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING id",
                (draft_id, revision_id),
            ).fetchone()
            if created is None:
                raise BrushConflict
            surface_id = created["id"]
        else:
            self._brush_mask(row, surface_id, version)
        mask = decode_mask(data, (row["width"], row["height"]))
        self._save_mask(surface_id, version + 1, mask)
        return surface_id, version + 1

    def _mask_preview(self, picture, mask, caption, resource_id=None):
        coverage = 100 * (1 - mask.histogram()[0] / (mask.width * mask.height))
        tint = Image.new("RGB", picture.size, (25, 230, 180))
        overlay = Image.composite(tint, picture, mask.point(lambda v: v * 0.3))
        inside_edge = ImageChops.subtract(mask, mask.filter(ImageFilter.MinFilter(3)))
        overlay = Image.composite(tint, overlay, inside_edge)
        return Preview(caption, encode_png(overlay), resource_id, coverage)

    def surface_rows(self, revision_id, page):
        _required(media.revision(self.db, self.owner, revision_id))
        return self.db.execute(
            """SELECT s.id, max(m.version) AS version FROM public.surfaces s
               JOIN public.surface_masks m ON m.surface_id = s.id WHERE s.revision_id = %s
               GROUP BY s.id ORDER BY s.created_at DESC, s.id DESC LIMIT 11 OFFSET %s""",
            (revision_id, (page - 1) * 10),
        ).fetchall()

    def surfaces(self, revision_id, page):
        rows = self.surface_rows(revision_id, page)
        text = "\n".join(f"{row['id']} | mask v{row['version']}" for row in rows[:10])
        if len(rows) > 10:
            text += f"\nNext: /surfaces {revision_id} {page + 1}"
        return Preview(text or "No surfaces on this page.")

    def show_mask(self, surface, version):
        row = _required(media.mask(self.db, self.owner, surface, version))
        return self._mask_preview(_open(self.store, row["revision_raster"]), _open(self.store, row["raster_id"]),
                                  f"Surface: {surface}\nMask version: {row['version']}")

    def _expected_mask(self, surface, expected):
        self.store.begin_write()
        latest = _required(media.mask(self.db, self.owner, surface))
        if latest["version"] != expected:
            raise BrushConflict(f"Mask changed. Latest version: {latest['version']}.")
        return latest

    def restore_mask(self, surface, expected, version):
        latest = self._expected_mask(surface, expected)
        previous = _required(media.mask(self.db, self.owner, surface, version))
        mask = _open(self.store, previous["raster_id"])
        caption = self._save_mask(surface, expected + 1, mask)
        return self._mask_preview(_open(self.store, latest["revision_raster"]), mask, caption)

    def edit_mask(self, surface, expected, operation, x=None, y=None, radius=None, *, box=None):
        latest = self._expected_mask(surface, expected)
        mask = _open(self.store, latest["raster_id"])
        fill = 255 if operation == "add" else 0
        if box is not None:
            left, top, right, bottom = box
            if not (0 <= left < right <= mask.width and 0 <= top < bottom <= mask.height):
                raise media.MediaError("Selected cell is outside the image.")
            mask.paste(fill, box)
        else:
            if not (0 <= x < mask.width and 0 <= y < mask.height and 1 <= radius <= 512):
                raise media.MediaError("Brush is outside the image or its radius is invalid.")
            ImageDraw.Draw(mask).ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)
        caption = self._save_mask(surface, expected + 1, mask)
        return self._mask_preview(_open(self.store, latest["revision_raster"]), mask, caption)

    def analyze(self, surface, version, wb):
        row = _required(media.mask(self.db, self.owner, surface, version))
        return estimate_color(_open(self.store, row["revision_raster"]), _open(self.store, row["raster_id"]), white_balance=wb)

    def white_balance(self, revision_id):
        row = _required(media.revision(self.db, self.owner, revision_id))
        return row["wb_red"], row["wb_blue"]

    def set_white_balance(self, revision_id, red, blue):
        self.store.begin_write()
        row = _required(media.revision(self.db, self.owner, revision_id))
        if not (50 <= red <= 200 and 50 <= blue <= 200):
            raise ValueError("White balance is out of range")
        self.db.execute("UPDATE public.image_revisions SET wb_red = %s, wb_blue = %s WHERE id = %s", (red, blue, row["id"]))

    def eyedropper(self, revision_id, point, wb):
        row = _required(media.revision(self.db, self.owner, revision_id))
        return estimate_color(_open(self.store, row["raster_id"]), point=point, white_balance=wb)

    def draft(self, surface, version, target: DigitalColor, *, finish: PaintFinish = "matte"):
        row = _required(media.mask(self.db, self.owner, surface, version))
        return recolor_texture(
            _open(self.store, row["revision_raster"]), _open(self.store, row["raster_id"]), target.srgb, finish=finish,
        )

    def paint(self, surface, version, target: DigitalColor):
        return self._variant_preview(self.save_variant(surface, version, target))

    def save_variant(self, surface, version, target: DigitalColor, *, finish: PaintFinish = "matte"):
        self.store.begin_write()
        row = _required(media.mask(self.db, self.owner, surface, version))
        value = _paint_value(target, finish)
        target_key, saved = self._find_variant(row["id"], TEXTURE_RECOLOR_VERSION, value)
        if saved is None:
            result = recolor_texture(
                _open(self.store, row["revision_raster"]), _open(self.store, row["raster_id"]), target.srgb, finish=finish,
            )
            warnings = list(result.warnings)
            if not target.in_srgb_gamut:
                warnings.append("target_mapped_into_srgb")
            saved = self._insert_variant(row["id"], TEXTURE_RECOLOR_VERSION, value, target_key, warnings, encode_png(result.image))
        return saved

    def _find_variant(self, mask_id, algorithm, value):
        target_key = sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        row = self.db.execute(
            "SELECT * FROM public.visualization_results WHERE mask_id = %s AND algorithm = %s AND target_key = %s",
            (mask_id, algorithm, target_key),
        ).fetchone()
        return target_key, row

    def _insert_variant(self, mask_id, algorithm, value, target_key, warnings, data):
        key = self.store.write(data, "image/png")
        return self.db.execute(
            """INSERT INTO public.visualization_results (mask_id, raster_id, algorithm, target, warnings, target_key)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
            (mask_id, key, algorithm, Jsonb(value), Jsonb(list(warnings)), target_key),
        ).fetchone()

    def lighting_inputs(self, revision, surface, version, reference_ids, *, publish=False):
        if publish:
            self.store.begin_write()
        primary = _required(media.revision(self.db, self.owner, revision, protect=publish))
        mask = _required(media.mask(self.db, self.owner, surface))
        if mask["revision_id"] != revision:
            raise media.ResourceNotFound("Surface not found on this revision.")
        if mask["version"] != version:
            raise BrushConflict("The surface mask changed.")
        seen_images = {primary["image_id"]}
        rasters = []
        for reference in reference_ids:
            row = media.revision(self.db, self.owner, reference, protect=publish)
            if row is None or row["project_id"] != primary["project_id"]:
                raise media.ResourceNotFound("Reference photo not found in the project.")
            if row["image_id"] in seen_images:
                raise ImageProcessingError("lighting_invalid_references", "Use independent photos of the same wall.")
            seen_images.add(row["image_id"])
            rasters.append(row["raster_id"])
        return LightingInputs(mask["id"], primary["raster_id"], mask["raster_id"], tuple(rasters))

    def lighting_snapshot(self, inputs):
        primary = self.store.read(inputs.raster).data
        references = tuple(self.store.read(key).data for key in inputs.reference_rasters)
        if len({sha256(data).digest() for data in (primary, *references)}) != len(references) + 1:
            raise ImageProcessingError("lighting_invalid_references", "Use independent photos of the same wall.")
        return primary, self.store.read(inputs.mask_raster).data, references

    def lighting_variant(self, inputs, target, recipe, accepted):
        value = _paint_value(target, recipe.finish) | {"lighting": recipe.mode, "reference_ids": [str(key) for key in accepted],
                                                        "lighting_recipe": recipe.fingerprint}
        if recipe.light_point is not None:
            value.update(light_point=list(recipe.light_point), light_photo_id=str(recipe.references[0]))
        if recipe.glare is not None:
            value["glare"] = list(recipe.glare)
        key, row = self._find_variant(inputs.mask_id, LIGHTING_VERSION, value)
        return value, key, row

    def publish_lighting(self, inputs, target, preview):
        value, key, row = self.lighting_variant(inputs, target, preview.recipe, preview.accepted)
        if row is not None:
            if self.store.read(row["raster_id"]).data != preview.png:
                raise ImageProcessingError("lighting_preview_changed", "The saved result differs from this preview.")
            return row
        warnings = (*preview.warnings, preview.status)
        return self._insert_variant(inputs.mask_id, LIGHTING_VERSION, value, key, warnings, preview.png)

    def _variant_preview(self, row):
        text = f"Variant: {row['id']}\nTarget: {row['target']['hex']}\nDigital preview, not a measurement."
        if row["warnings"]:
            text += "\nWarnings: " + ", ".join(row["warnings"])
        return Preview(text, self.store.read(row["raster_id"]).data, row["id"])

    def view_variant(self, variant_id, before=False):
        row = _required(media.variant(self.db, self.owner, variant_id))
        if before:
            return Preview("Before repainting (same photo revision).", self.store.read(row["revision_raster"]).data)
        return self._variant_preview(row)

    def compare_variants(self, left_id, right_id):
        left = _required(media.variant(self.db, self.owner, left_id))
        right = _required(media.variant(self.db, self.owner, right_id))
        if left["revision_id"] != right["revision_id"]:
            raise media.MediaError("Choose two variants from the same photo revision.")
        images = [_open(self.store, row["raster_id"]) for row in (left, right)]
        for image in images:
            image.thumbnail((1020, 1020), Image.Resampling.LANCZOS)
        w, h = images[0].size
        preview = Image.new("RGB", (w * 2 + 8, h), (255, 255, 255))
        for x, image in zip((0, w + 8), images, strict=True):
            preview.paste(image, (x, 0))
        return Preview(f"Left: {left['target']['hex']}\nRight: {right['target']['hex']}\nDigital previews from the same revision.", encode_png(preview))

    def variant_rows(self, revision_id, page):
        _required(media.revision(self.db, self.owner, revision_id))
        return self.db.execute(
            """SELECT v.id, v.target->>'hex' AS hex, v.target->>'finish' AS finish,
                      v.target->>'lighting' AS lighting, v.created_at
               FROM public.visualization_results v
               JOIN public.surface_masks m ON v.mask_id = m.id JOIN public.surfaces s ON m.surface_id = s.id
               WHERE s.revision_id = %s ORDER BY v.created_at DESC, v.id DESC LIMIT 11 OFFSET %s""",
            (revision_id, (page - 1) * 10),
        ).fetchall()

    def variants(self, revision_id, page):
        rows = self.variant_rows(revision_id, page)
        text = "\n".join(f"{row['id']} · {row['hex']}" for row in rows[:10])
        if len(rows) > 10:
            text += f"\nNext: /variants {revision_id} {page + 1}"
        return Preview(text or "No variants on this page.")

    def delete_variant(self, variant_id):
        self.store.begin_write()
        _required(media.variant(self.db, self.owner, variant_id))
        self.db.execute("DELETE FROM public.visualization_results WHERE id = %s", (variant_id,))
        return Preview("Variant deleted.")
