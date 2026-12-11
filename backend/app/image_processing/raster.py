"""Decode bounded still images and write metadata-free work assets."""

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from struct import error as StructError, unpack_from
from xml.etree import ElementTree
from zlib import crc32

import numpy as np
from PIL import Image, ImageCms, ImageOps

MAX_IMAGE_BYTES = 20 * 1024**2
MAX_MASK_BYTES = 8 * 1024**2
MAX_IMAGE_PIXELS = 32_000_000
MAX_IMAGE_SIDE = 8192
MAX_WORK_SIDE = 2048

_PNG = b"\x89PNG\r\n\x1a\n"
_HEIC_BRANDS = {b"heic", b"heix", b"heim", b"heis"}
_SEQUENCE_BRANDS = {b"msf1", b"hevc", b"hevx", b"hevm", b"hevs", b"avis"}
_HEIF_MIMES = {"image/heic", "image/heif"}
_PNG_COLOR_CHUNKS = {b"cICP", b"iCCP", b"sRGB", b"cHRM", b"gAMA", b"mDCv", b"cLLi"}
_PNG_SRGB_CHRM = (31270, 32900, 64000, 33000, 30000, 60000, 15000, 6000)
_DISPLAY_P3_TO_SRGB = np.array([
    [1.22494018, -0.22494018, 0.],
    [-0.04205695, 1.04205695, 0.],
    [-0.01963755, -0.07863605, 1.09827360],
])
_HDR_GAIN_MAP_XMP = "{http://ns.adobe.com/hdr-gain-map/1.0/}"
_HEIF_GAIN_MAP = "urn:com:apple:photo:2020:aux:hdrgainmap"
_DECODE_ERRORS = (OSError, ValueError, SyntaxError, EOFError, RuntimeError, IndexError, StructError)


class ImageProcessingError(ValueError):
    """Invalid image input, with a stable code for the calling layer."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class DecodedImage:
    image: Image.Image
    mime: str
    warnings: tuple[str, ...]


def validate_size(size: tuple[int, int], *, work: bool = False) -> None:
    width, height = size
    limit = MAX_WORK_SIDE if work else MAX_IMAGE_SIDE
    if min(width, height) <= 0:
        raise ImageProcessingError("invalid_dimensions", "Image dimensions must be positive.")
    if max(width, height) > limit or (not work and width * height > MAX_IMAGE_PIXELS):
        raise ImageProcessingError("image_dimensions_exceeded", "Image dimensions exceed the permitted limit.")


def _check_bytes(data: bytes, limit: int) -> None:
    if not data:
        raise ImageProcessingError("invalid_image", "The image is empty.")
    if len(data) > limit:
        raise ImageProcessingError("image_too_large", f"The image exceeds the {limit // 1024**2} MiB upload limit.")


def _signature(data: bytes) -> str:
    if data.startswith(_PNG):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 16 and data[4:8] == b"ftyp":
        size = int.from_bytes(data[:4], "big")
        if size < 16 or size > len(data) or size % 4:
            raise ImageProcessingError("invalid_image", "The image contains an invalid file type box.")
        major = data[8:12]
        if major in _HEIC_BRANDS or major == b"mif1" or major in _SEQUENCE_BRANDS:
            if any(data[off:off + 4] in _SEQUENCE_BRANDS for off in range(16, size, 4)) or major in _SEQUENCE_BRANDS:
                raise ImageProcessingError("image_sequence", "Upload a still image, not a HEIF sequence.")
            if major in _HEIC_BRANDS:
                return "image/heic"
            if all(data[off:off + 4] != b"avif" for off in range(16, size, 4)):
                return "image/heif"
    raise ImageProcessingError("unsupported_image_type", "Upload a JPEG, PNG, or HEIC/HEIF still image.")


def _profile_error(detail: str, *, hdr: bool = False) -> ImageProcessingError:
    return ImageProcessingError("unsupported_hdr" if hdr else "unsupported_profile", f"{detail} Choose an SDR JPEG.")


def _color_model(cicp: tuple[int, int, int, int], *, png: bool) -> str:
    primaries, transfer, matrix, full_range = cicp
    if transfer in (16, 18):
        raise _profile_error("PQ/HLG base images are not supported.", hdr=True)
    supported_encoding = (matrix, full_range) == (0, 1) if png else matrix in (0, 1, 5, 6) and full_range in (0, 1)
    if not supported_encoding or transfer != 13 or primaries not in (1, 12):
        raise _profile_error("The CICP/NCLX color encoding is not supported.")
    return "display_p3" if primaries == 12 else "srgb"


def _png_chunks(data: bytes, *, mask: bool = False) -> tuple[tuple[int, int], tuple[int, int], dict[bytes, bytes]]:
    """Validate PNG framing/CRC and inspect depth and color tags without decoding pixels."""
    if len(data) < 33 or data[8:16] != b"\x00\x00\x00\x0dIHDR":
        raise ImageProcessingError("invalid_image", "The PNG header is damaged.")
    width, height, depth, kind = unpack_from(">IIBB", data, 16)
    size = (width, height)
    validate_size(size, work=mask)
    offset = 8
    colors = {}
    seen_data = False
    content = memoryview(data)
    for _ in range(10_000):
        if len(data) - offset < 12:
            break
        length = unpack_from(">I", data, offset)[0]
        tag = data[offset + 4:offset + 8]
        end = offset + 8 + length
        if end + 4 > len(data) or crc32(content[offset + 4:end]) != unpack_from(">I", data, end)[0]:
            break
        if tag in (b"acTL", b"fcTL", b"fdAT"):
            raise ImageProcessingError("image_sequence", "Animated PNGs are not supported.")
        if tag == b"IDAT":
            seen_data = True
        elif tag == b"IEND":
            if seen_data and length == 0 and end + 4 == len(data):
                return size, (depth, kind), colors
            break
        elif tag in _PNG_COLOR_CHUNKS and not mask:
            if tag in colors or seen_data:
                raise _profile_error("The PNG has invalid or duplicated color tags.")
            colors[tag] = b"" if tag == b"iCCP" else data[offset + 8:end]
        elif tag == b"IHDR" and offset != 8:
            break
        offset = end + 4
    raise ImageProcessingError("invalid_image", "The PNG is damaged or exceeds the chunk limit.")


def _png_model(tags: dict[bytes, bytes]) -> str | None:
    if b"cICP" in tags:
        cicp = tags[b"cICP"]
        if len(cicp) != 4:
            raise _profile_error("The PNG CICP tag is damaged.")
        return _color_model(tuple(cicp), png=True)
    if b"mDCv" in tags or b"cLLi" in tags:
        raise _profile_error("The PNG has HDR metadata without a verified SDR encoding.", hdr=True)
    if b"sRGB" in tags:
        if tags[b"sRGB"] not in (b"\0", b"\1", b"\2", b"\3") or b"iCCP" in tags:
            raise _profile_error("The PNG sRGB tag is damaged or conflicts with the ICC tag.")
        return "srgb"
    if b"iCCP" not in tags and (b"gAMA" in tags or b"cHRM" in tags):
        gamma = tags.get(b"gAMA")
        chroma = tags.get(b"cHRM")
        if ((gamma is not None and gamma != (45455).to_bytes(4, "big"))
                or (chroma is not None and (len(chroma) != 32 or unpack_from(">8I", chroma) != _PNG_SRGB_CHRM))):
            raise _profile_error("The PNG gamma or chromaticities do not match sRGB.")
        if gamma is not None and chroma is not None:
            return "srgb"
    return None


@lru_cache(maxsize=1)
def _srgb_profile() -> ImageCms.ImageCmsProfile:
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))


def _icc_profile(payload: object) -> ImageCms.ImageCmsProfile:
    if not isinstance(payload, bytes) or len(payload) < 132:
        raise _profile_error("The embedded ICC profile is missing or damaged.")
    declared_size = unpack_from(">I", payload)[0]
    count = unpack_from(">I", payload, 128)[0]
    if declared_size != len(payload) or payload[36:40] != b"acsp" or 132 + 12 * count > declared_size:
        raise _profile_error("The embedded ICC profile is damaged.")
    for index in range(count):
        tag, offset, size = unpack_from(">4sII", payload, 132 + 12 * index)
        if offset < 132 + 12 * count or size < 8 or offset + size > declared_size:
            raise _profile_error("The embedded ICC profile has a damaged tag.")
        if tag == b"cicp":
            if size != 12 or payload[offset:offset + 4] != b"cicp":
                raise _profile_error("The ICC CICP tag is damaged.")
            _color_model(tuple(payload[offset + 8:offset + 12]), png=True)
    if payload[12:16] not in (b"scnr", b"mntr", b"spac", b"prtr") or payload[16:20] != b"RGB ":
        raise _profile_error("Only RGB input ICC profiles are supported.")
    try:
        return ImageCms.ImageCmsProfile(BytesIO(payload))
    except (ImageCms.PyCMSError, OSError, ValueError) as exc:
        raise _profile_error("The embedded ICC profile could not be opened.") from exc


def _opaque(image: Image.Image) -> None:
    alpha = next((band for band in image.getbands() if band in ("A", "a")), None)
    if alpha is not None:
        extrema = image.getchannel(alpha).getextrema()
    elif "transparency" in image.info:
        extrema = image.convert("RGBA").getchannel("A").getextrema()
    else:
        return
    if extrema != (255, 255):
        raise ImageProcessingError("transparent_image", "Photo pixels must be opaque.")


def _jpeg_gain_map(image: Image.Image, data: bytes) -> bool:
    xmp = image.info.get("xmp", b"")
    if _HDR_GAIN_MAP_XMP[1:-1].encode() not in xmp:
        return False
    try:
        root = ElementTree.fromstring(xmp.rstrip(b"\0"))
    except ElementTree.ParseError as exc:
        raise _profile_error("The JPEG HDR gain map metadata cannot be verified.", hdr=True) from exc
    values = {}
    for element in root.iter():
        if element.tag.startswith(_HDR_GAIN_MAP_XMP):
            values.setdefault(element.tag, set()).add(element.text or "")
        for key, value in element.attrib.items():
            if key.startswith(_HDR_GAIN_MAP_XMP):
                values.setdefault(key, set()).add(value)
    if values.get(_HDR_GAIN_MAP_XMP + "Version") != {"1.0"} or (
        values.get(_HDR_GAIN_MAP_XMP + "BaseRenditionIsHDR", {"False"}) != {"False"}
    ):
        raise _profile_error("The JPEG does not describe a supported SDR gain-map base.", hdr=True)
    # Pillow usually exposes an Ultra HDR JPEG as ordinary JPEG, not as MPO.
    mp = image.mpinfo if image.format == "MPO" else image._getmp()
    if mp is None or mp[0xB001] != 2:
        raise _profile_error("The JPEG did not contain a supported gain-map attachment.", hdr=True)
    base, gain = mp[0xB002]
    # If Pillow adopted the JPEG as MPO it already consumed mpoffset. The
    # primary frame's declared end still bounds the second image in this case.
    start = image.info["mpoffset"] + gain["DataOffset"] if "mpoffset" in image.info else base["Size"]
    end = start + gain["Size"]
    if (start < base["Size"] or base["Size"] < 4 or end > len(data)
            or data[base["Size"] - 2:base["Size"]] != b"\xff\xd9"
            or data[start:start + 3] != b"\xff\xd8\xff" or data[end - 2:end] != b"\xff\xd9"):
        raise _profile_error("The JPEG gain-map attachment is damaged.", hdr=True)
    return True


def _jpeg_model(image: Image.Image) -> str | None:
    color_space = image.getexif().get_ifd(0x8769).get(0xA001)
    if color_space == 1:
        return "srgb"
    if color_space not in (None, 65535):
        raise _profile_error("The JPEG has an unsupported EXIF color space and no RGB ICC profile.")
    return None


def _to_srgb(image: Image.Image, profile: ImageCms.ImageCmsProfile | None, model: str | None) -> Image.Image:
    _opaque(image)
    if image.mode == "CMYK":
        raise _profile_error("CMYK photos are not supported.")
    rgb = image.convert("RGBA").convert("RGB") if image.mode == "RGBa" else image.convert("RGB")
    if profile is not None:
        try:
            rgb = ImageCms.profileToProfile(rgb, profile, _srgb_profile(), renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC)
        except (ImageCms.PyCMSError, OSError, ValueError) as exc:
            raise _profile_error("The embedded ICC profile cannot be converted to sRGB.") from exc
    elif model == "display_p3":
        pixels = np.asarray(rgb)
        converted = np.empty_like(pixels)
        for start in range(0, rgb.height, 64):
            rows = slice(start, start + 64)
            code = pixels[rows].astype(np.float64) / 255.
            linear = np.where(code <= 0.04045, code / 12.92, ((code + 0.055) / 1.055)**2.4)
            linear = np.clip(linear @ _DISPLAY_P3_TO_SRGB.T, 0., 1.)
            srgb = np.where(linear <= 0.0031308, 12.92 * linear, 1.055 * linear**(1 / 2.4) - 0.055)
            converted[rows] = np.floor(255. * srgb + 0.5).astype(np.uint8)
        rgb = Image.fromarray(converted)
    return rgb


def _decode_pillow(data: bytes, mime: str) -> tuple[Image.Image, str | None, bool]:
    png = mime == "image/png"
    tags = {}
    if png:
        _, (depth, _), tags = _png_chunks(data)
        model = _png_model(tags)
        if depth > 8:
            raise ImageProcessingError("unsupported_bit_depth", "Choose an 8-bit SDR PNG or SDR JPEG.")
    else:
        model = None

    expected = "PNG" if png else "JPEG"
    with Image.open(BytesIO(data), formats=[expected]) as image:
        validate_size(image.size)
        gain_map = not png and _jpeg_gain_map(image, data)
        if image.format != expected and not (gain_map and image.format == "MPO" and image.n_frames == 2):
            raise ImageProcessingError("image_sequence", "Upload a still image, not a multi-picture image.")
        if not png and not gain_map and any(
            marker == "APP2" and contents.startswith(b"urn:iso:std:iso:ts:21496:-1\0")
            for marker, contents in image.applist
        ):
            raise _profile_error("The JPEG ISO gain map does not have a verified SDR base.", hdr=True)
        if not png and "mp" in image.info and not gain_map:
            raise ImageProcessingError("image_sequence", "The JPEG multi-picture data is not a supported gain map.")

        profile = None
        has_icc = (b"iCCP" in tags) if png else any(
            marker == "APP2" and contents.startswith(b"ICC_PROFILE\0") for marker, contents in image.applist
        )
        if has_icc:
            profile = _icc_profile(image.info.get("icc_profile"))
            if b"cICP" in tags:  # PNG's CICP has priority, but a damaged ICC is still rejected.
                profile = None
        elif not png:
            model = _jpeg_model(image)
        image.load()
        ImageOps.exif_transpose(image, in_place=True)
        return _to_srgb(image, profile, model), "icc" if profile is not None else model, gain_map


def _primary_heif_cicp(data: bytes) -> tuple[int, int, int, int] | None:
    """Preflight extents and inspect NCLX on the primary item, even if ICC is also present."""
    primary = None
    properties = [None]  # HEIF property indices are one-based.
    associations = []
    box_count = 0

    def visit(start: int, stop: int, level: bytes) -> None:
        nonlocal primary, box_count
        while start < stop:
            box_count += 1
            if stop - start < 8 or box_count > 10_000:
                raise ValueError("Short HEIF box")
            length, tag = unpack_from(">I4s", data, start)
            body = start + 8
            if length == 1:
                if stop - body < 8:
                    raise ValueError("Short HEIF extended box")
                length = unpack_from(">Q", data, body)[0]
                body += 8
            if length == 0:
                length = stop - start
            end = start + length
            if end < body or end > stop:
                raise ValueError("Invalid HEIF box size")
            if level == b"" and tag == b"moov":
                raise ImageProcessingError("image_sequence", "Upload a still HEIF image without video tracks.")
            if level == b"" and tag == b"meta":
                if end - body < 4:
                    raise ValueError("Invalid HEIF metadata box")
                visit(body + 4, end, tag)
            elif (level, tag) in ((b"meta", b"iprp"), (b"iprp", b"ipco")):
                visit(body, end, tag)
            elif level == b"meta" and tag == b"pitm":
                if end - body not in (6, 8) or data[body] not in (0, 1) or end - body != 6 + 2 * data[body]:
                    raise ValueError("Invalid HEIF primary item")
                primary = int.from_bytes(data[body + 4:end], "big")
            elif level == b"iprp" and tag == b"ipma":
                associations.append((body, end))
            elif level == b"ipco":
                cicp = None
                if tag == b"ispe":
                    if end - body != 12:
                        raise ValueError("Invalid HEIF spatial extents")
                    validate_size(unpack_from(">II", data, body + 4))
                if tag == b"av1C":
                    raise ImageProcessingError("unsupported_image_type", "AVIF images are not supported.")
                if tag == b"colr" and data[body:body + 4] == b"nclx":
                    if end - body != 11:
                        raise _profile_error("The HEIF NCLX profile is damaged.")
                    primaries, transfer, matrix, range_bits = unpack_from(">HHHB", data, body + 4)
                    cicp = primaries, transfer, matrix, range_bits >> 7
                properties.append(cicp)
            start = end

    visit(0, len(data), b"")
    primary_colors = set()
    for start, end in associations:
        if end - start < 8 or data[start] not in (0, 1):
            raise ValueError("Invalid HEIF property associations")
        item_bytes = 2 if data[start] == 0 else 4
        index_bytes = 2 if data[start + 3] & 1 else 1
        count = unpack_from(">I", data, start + 4)[0]
        cursor = start + 8
        for _ in range(count):
            if cursor + item_bytes + 1 > end:
                raise ValueError("Short HEIF property association")
            item = int.from_bytes(data[cursor:cursor + item_bytes], "big")
            length = data[cursor + item_bytes]
            cursor += item_bytes + 1
            item_end = cursor + length * index_bytes
            if item_end > end:
                raise ValueError("Short HEIF property indices")
            if item == primary:
                for offset in range(cursor, item_end, index_bytes):
                    index = int.from_bytes(data[offset:offset + index_bytes], "big") & (0x7FFF if index_bytes == 2 else 0x7F)
                    if index >= len(properties):
                        raise ValueError("Invalid HEIF property index")
                    if (cicp := properties[index]) is not None:
                        primary_colors.add(cicp)
            cursor = item_end
    if len(primary_colors) > 1:
        raise _profile_error("The HEIF primary image has conflicting NCLX profiles.")
    return next(iter(primary_colors), None)


def _decode_heif(data: bytes, mime: str) -> tuple[Image.Image, str | None, bool]:
    from pillow_heif import open_heif

    primary_cicp = _primary_heif_cicp(data)
    container = open_heif(data, convert_hdr_to_8bit=True)
    if container.mimetype != mime:
        raise ImageProcessingError("unsupported_image_type", "The HEIF format does not match its signature.")
    if len(container) != 1:
        raise ImageProcessingError("image_sequence", "Upload a single still HEIF image.")
    validate_size(container.size)
    info = container.info
    profile = _icc_profile(info["icc_profile"]) if "icc_profile" in info else None
    if primary_cicp is None and "nclx_profile" in info:
        nclx = info["nclx_profile"]
        primary_cicp = (nclx.get("color_primaries"), nclx.get("transfer_characteristics"),
                        nclx.get("matrix_coefficients"), nclx.get("full_range_flag"))
    model = None if primary_cicp is None else _color_model(primary_cicp, png=False)
    hdr_metadata = "content_light_level" in info or "mastering_display_colour_volume" in info
    if model is None and (hdr_metadata or info["bit_depth"] > 8):
        raise _profile_error("The HEIF image has no verified 8-bit or SDR base.", hdr=True)
    gain_map = _HEIF_GAIN_MAP in info.get("aux", {})
    if gain_map and model is None and profile is None:
        raise _profile_error("The HEIF gain map has no verified SDR base.", hdr=True)
    if container.has_alpha and info["bit_depth"] > 8:
        raise ImageProcessingError("unsupported_bit_depth", "High-bit-depth HEIF alpha is not supported.")

    # libheif already applies irot/imir/clap. HEIF EXIF is descriptive, not a second transform.
    image = container.to_pillow()
    validate_size(image.size)
    return _to_srgb(image, profile, model), "icc" if profile is not None else model, gain_map


def decode_image(data: bytes, declared_mime: str | None = None) -> DecodedImage:
    """Decode a supported opaque still to an oriented RGB8 sRGB base raster."""
    _check_bytes(data, MAX_IMAGE_BYTES)
    mime = _signature(data)
    declared = (declared_mime or "").partition(";")[0].strip().lower()
    if (declared not in ("", "application/octet-stream", mime)
            and not (declared in _HEIF_MIMES and mime in _HEIF_MIMES)):
        raise ImageProcessingError("mime_mismatch", "The declared MIME type does not match the image format.")
    try:
        image, model, gain_map = _decode_heif(data, mime) if mime in _HEIF_MIMES else _decode_pillow(data, mime)
    except ImageProcessingError:
        raise
    except Image.DecompressionBombError as exc:
        raise ImageProcessingError("image_dimensions_exceeded", "Image dimensions exceed the permitted limit.") from exc
    except _DECODE_ERRORS as exc:
        raise ImageProcessingError("invalid_image", "The image is damaged or could not be decoded.") from exc
    image.thumbnail((MAX_WORK_SIDE, MAX_WORK_SIDE), Image.Resampling.LANCZOS)
    image.info.clear()
    warnings = []
    if model is None:
        warnings.append("assumed_srgb")
    if gain_map:
        warnings.append("hdr_gain_map_ignored")
    return DecodedImage(image, mime, tuple(warnings))


def decode_mask(data: bytes, expected_size: tuple[int, int]) -> Image.Image:
    """Accept only an L8 or RGBA8 PNG on the exact work raster grid."""
    _check_bytes(data, MAX_MASK_BYTES)
    if not data.startswith(_PNG):
        raise ImageProcessingError("invalid_mask", "Masks must be L8 or RGBA8 PNGs.")
    size, pixel_type, _ = _png_chunks(data, mask=True)
    if size != expected_size:
        raise ImageProcessingError("mask_size_mismatch", "The mask dimensions must match the work raster exactly.")
    if pixel_type not in ((8, 0), (8, 6)):
        raise ImageProcessingError("invalid_mask", "Masks must contain L8 values or RGBA8 alpha.")
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            image.load()
            result = image.getchannel("A") if pixel_type == (8, 6) else image.copy()
    except _DECODE_ERRORS as exc:
        raise ImageProcessingError("invalid_mask", "The mask PNG is damaged or could not be decoded.") from exc
    if result.getbbox() is None:
        raise ImageProcessingError("empty_mask", "A mask must contain some nonzero coverage.")
    result.info.clear()
    return result


def encode_png(image: Image.Image) -> bytes:
    """Serialize RGB work images with the trusted sRGB ICC or L8 masks without tags."""
    if image.mode not in ("RGB", "L"):
        raise ImageProcessingError("invalid_raster", "Expected an RGB8 work image or L8 mask.")
    validate_size(image.size, work=True)
    clean = image.copy()
    clean.info.clear()
    output = BytesIO()
    clean.save(output, format="PNG", icc_profile=_srgb_profile().tobytes() if clean.mode == "RGB" else None)
    return output.getvalue()
