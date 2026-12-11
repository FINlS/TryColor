"""Image-processing operations on a single, oriented RGB8 sRGB work raster."""

from dataclasses import dataclass
from numbers import Integral, Real
from typing import Literal

import cv2
import numpy as np
from PIL import Image

from app.color_science.conversion import (
    D65_WHITE,
    Triplet,
    linear_to_srgb,
    linear_to_xyz,
    srgb_to_linear,
    xyz_to_lab,
)

from .raster import DecodedImage, ImageProcessingError, decode_image, decode_mask, encode_png, validate_size

__all__ = [
    "DecodedImage", "ImageProcessingError", "PaintFinish", "PhotoEstimate", "RecolorResult", "RECOLOR_VERSION", "TEXTURE_RECOLOR_VERSION",
    "auto_mask", "edge_mask", "decode_image", "decode_mask", "encode_png", "estimate_color", "recolor", "recolor_texture",
    "transform_image",
]

RECOLOR_VERSION = "v1"
TEXTURE_RECOLOR_VERSION = "v5"
PaintFinish = Literal["matte", "satin", "gloss"]
_SPECULAR_STRENGTH = {"matte": 0.15, "satin": 0.45, "gloss": 0.90}
_ROTATIONS = {0: None, 90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
_RGB_TO_XYZ = np.array([linear_to_xyz(primary) for primary in np.eye(3)])
_Y = _RGB_TO_XYZ[:, 1].copy()
_LINEAR = np.array([srgb_to_linear((i / 255, 0, 0))[0] for i in range(256)])
_Y_F32 = _Y.astype(np.float32)
_LINEAR_F32 = _LINEAR.astype(np.float32)
_CORE_ALPHA = 230  # ceil(0.9 * 255)
_MIN_Y, _MAX_Y = 0.02, 0.98


@dataclass(frozen=True, slots=True)
class PhotoEstimate:
    srgb: Triplet
    xyz: Triplet
    lab: Triplet
    sample_count: int  # Valid pixels before trimming.
    status: str = "estimated"


@dataclass(frozen=True, slots=True)
class RecolorResult:
    image: Image.Image
    warnings: tuple[str, ...]


def _work_image(image: Image.Image) -> None:
    if image.mode != "RGB":
        raise ImageProcessingError("invalid_raster", "Expected an RGB8 work raster.")
    validate_size(image.size, work=True)


def _integers(value: object, count: int, code: str, message: str) -> tuple[int, ...]:
    if not isinstance(value, (list, tuple)) or len(value) != count or not all(
        isinstance(n, Integral) and not isinstance(n, bool) for n in value
    ):
        raise ImageProcessingError(code, message)
    return tuple(map(int, value))


def _point(point: object, size: tuple[int, int]) -> tuple[int, int]:
    x, y = _integers(point, 2, "invalid_point", "Expected a point in integer pixel coordinates.")
    if not (0 <= x < size[0] and 0 <= y < size[1]):
        raise ImageProcessingError("invalid_point", "The point must be inside the work raster.")
    return x, y


def _mask_pixels(image: Image.Image, mask: Image.Image) -> np.ndarray:
    if mask.mode != "L" or mask.size != image.size:
        raise ImageProcessingError("invalid_mask", "Expected an L8 mask on the same pixel grid as the work raster.")
    return np.asarray(mask)


def transform_image(
    image: Image.Image, *, crop: tuple[int, int, int, int] | None = None, rotation: int = 0,
) -> Image.Image:
    """Crop [x, y, width, height] on the input grid, then rotate clockwise."""
    _work_image(image)
    if isinstance(rotation, bool) or not isinstance(rotation, Integral) or rotation not in _ROTATIONS:
        raise ImageProcessingError("invalid_rotation", "Expected a clockwise rotation of 0, 90, 180, or 270 degrees.")
    if crop is None:
        result = image.copy()
    else:
        x, y, w, h = _integers(crop, 4, "invalid_crop", "Expected integer crop coordinates and dimensions.")
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > image.width or y + h > image.height:
            raise ImageProcessingError("invalid_crop", "The crop must be non-empty and inside the work raster.")
        result = image.crop((x, y, x + w, y + h))
    if (method := _ROTATIONS[rotation]) is not None:
        result = result.transpose(method)
    result.info.clear()
    return result


def auto_mask(image: Image.Image, seed: tuple[int, int], *, tolerance: float = 12.0) -> Image.Image:
    """Suggest the seed's 8-connected component under a fixed Lab distance."""
    _work_image(image)
    x, y = _point(seed, image.size)
    if isinstance(tolerance, bool) or not isinstance(tolerance, Real) or not 3 <= tolerance <= 30:
        raise ImageProcessingError("invalid_tolerance", "Expected a Delta E 76 threshold between 3 and 30.")
    pixels = np.asarray(image)
    seed_xyz = linear_to_xyz(tuple(_LINEAR[pixels[y, x]]))
    seed_L, seed_a, seed_b = xyz_to_lab(seed_xyz, white_xyz=D65_WHITE)
    # Work in strips to bound transient floating-point memory on full-size work rasters.
    candidates = np.empty(pixels.shape[:2], dtype=np.uint8)
    delta = 6 / 29
    for start in range(0, image.height, 128):
        strip = pixels[start:start + 128]
        xyz = (_LINEAR[strip] @ _RGB_TO_XYZ) / D65_WHITE
        lab_f = np.where(xyz > delta**3, np.cbrt(xyz), xyz / (3 * delta**2) + 4 / 29)
        fx, fy, fz = np.moveaxis(lab_f, -1, 0)
        distances_sq = (116 * fy - 16 - seed_L)**2 + (500 * (fx - fy) - seed_a)**2 + (200 * (fy - fz) - seed_b)**2
        candidates[start:start + 128] = distances_sq <= tolerance**2
    # All candidates have value 1; flood fill replaces only the seed's component.
    cv2.floodFill(candidates, None, (x, y), 2, flags=8)
    return Image.fromarray((candidates == 2).astype(np.uint8) * 255)


def edge_mask(image: Image.Image, seed: tuple[int, int], *, tolerance: float = 12.0) -> Image.Image:
    """Grow a seed region across gradual shadows, but stop at strong local edges."""
    _work_image(image)
    x, y = _point(seed, image.size)
    if isinstance(tolerance, bool) or not isinstance(tolerance, Real) or not 3 <= tolerance <= 30:
        raise ImageProcessingError("invalid_tolerance", "Expected a threshold between 3 and 30.")

    lab = cv2.cvtColor(np.asarray(image).astype(np.float32) / 255, cv2.COLOR_RGB2LAB)
    blurred = cv2.GaussianBlur(lab, (3, 3), 0)
    lightness, a, b = cv2.split(blurred)
    gradient = np.zeros(lightness.shape, dtype=np.float32)
    for channel in (lightness, a, b):
        dx = cv2.Sobel(channel, cv2.CV_32F, 1, 0, scale=0.25)
        dy = cv2.Sobel(channel, cv2.CV_32F, 0, 1, scale=0.25)
        gradient += dx * dx + dy * dy

    # Gradual luminance changes are less informative than chroma or a local edge.
    distance = ((lightness - lightness[y, x]) * 0.35)**2 + (a - a[y, x])**2 + (b - b[y, x])**2
    candidates = ((distance <= tolerance**2) & (gradient <= (8 + 0.65 * tolerance)**2)).astype(np.uint8)
    if not candidates[y, x]:
        # A seed on a contour is ambiguous; prefer the original conservative proposal.
        return auto_mask(image, seed, tolerance=tolerance)
    cv2.floodFill(candidates, None, (x, y), 2, flags=8)
    return Image.fromarray((candidates == 2).astype(np.uint8) * 255)


def _real_values(value: object, count: int, lo: float, hi: float, name: str) -> tuple[float, ...]:
    try:
        values = tuple(value)  # type: ignore[arg-type]
    except TypeError:
        values = ()
    if len(values) != count or not all(isinstance(n, Real) and not isinstance(n, bool) and lo <= n <= hi for n in values):
        raise ImageProcessingError(f"invalid_{name}", f"Expected {count} {name} components between {lo} and {hi}.")
    return tuple(map(float, values))


def estimate_color(
    image: Image.Image,
    mask: Image.Image | None = None,
    *,
    point: tuple[int, int] | None = None,
    white_balance: tuple[float, float] | None = None,
) -> PhotoEstimate:
    """Estimate digital color from a mask core or a clipped 5x5 eyedropper."""
    _work_image(image)
    if (mask is None) == (point is None):
        raise ImageProcessingError("invalid_sample", "Specify exactly one sampling mask or eyedropper point.")
    r, b = (1., 1.) if white_balance is None else _real_values(white_balance, 2, 0.5, 2.0, "white_balance")
    pixels = np.asarray(image)
    if mask is not None:
        minimum = 64
        samples = pixels[_mask_pixels(image, mask) >= _CORE_ALPHA]
    else:
        minimum = 9
        x, y = _point(point, image.size)
        samples = pixels[max(0, y - 2):y + 3, max(0, x - 2):x + 3].reshape(-1, 3)

    linear = _LINEAR[samples]
    raw_y = linear @ _Y
    corrected = linear[(raw_y >= _MIN_Y) & (raw_y <= _MAX_Y)]
    corrected *= (r, 1., b)
    corrected = corrected[np.all((corrected >= 0.) & (corrected <= 1.), axis=1)]
    n = len(corrected)
    if n < minimum:
        raise ImageProcessingError("insufficient_samples", "Too few usable pixels; change the sample area or lighting.")

    order = np.argsort(corrected @ _Y, kind="stable")
    trim = n // 10
    average = tuple(map(float, corrected[order[trim:n - trim]].mean(axis=0)))
    xyz = linear_to_xyz(average)
    return PhotoEstimate(linear_to_srgb(average), xyz, xyz_to_lab(xyz, white_xyz=D65_WHITE), n)


def _smoothstep(low: float, high: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - low) / (high - low), 0., 1.)
    return t * t * (3. - 2. * t)


def recolor(image: Image.Image, mask: Image.Image, target_srgb: Triplet) -> RecolorResult:
    """Render the target paint under estimated diffuse light, then blend linearly."""
    _work_image(image)
    coverage = _mask_pixels(image, mask)
    if not np.any(coverage):
        raise ImageProcessingError("empty_mask", "A mask must contain some nonzero coverage.")
    target = np.array(srgb_to_linear(_real_values(target_srgb, 3, 0., 1., "target_srgb")))
    target_y = float(target @ _Y)
    if target_y < 0.005:
        target += 0.005 - target_y
        target_y = 0.005

    pixels = np.asarray(image)
    luminance = np.empty(pixels.shape[:2], dtype=np.float64)
    for start in range(0, image.height, 128):
        rows = slice(start, start + 128)
        luminance[rows] = _LINEAR[pixels[rows]] @ _Y
    core = (coverage >= _CORE_ALPHA) & (luminance >= _MIN_Y) & (luminance <= _MAX_Y)
    if np.count_nonzero(core) >= 64:
        reference = float(np.median(luminance[core]))
        warnings = ()
    else:
        reference = float(np.median(luminance[coverage > 0]))
        warnings = ("low_luminance_reference",)

    shoulder = max(0.85, target_y)
    output = pixels.copy()  # Pixels with zero alpha are never re-encoded.
    for start in range(0, image.height, 128):
        rows = slice(start, start + 128)
        region = coverage[rows] > 0
        if not np.any(region):
            continue
        y = luminance[rows][region]
        gain = np.minimum(4., y / max(reference, _MIN_Y))
        highlight = 0.35 * _smoothstep(1.1, 2., gain) * _smoothstep(0.75, 0.98, y)
        paint = (gain * (1. - highlight))[:, None] * target + (y * highlight)[:, None]
        paint_y = paint @ _Y
        if shoulder >= 1.:
            new_y = np.minimum(paint_y, 1.)
        else:
            above = np.maximum(paint_y - shoulder, 0.)
            compressed = shoulder - (1. - shoulder) * np.expm1(-above / (1. - shoulder))
            new_y = np.where(paint_y > shoulder, compressed, paint_y)
        scale = np.divide(new_y, paint_y, out=np.ones_like(new_y), where=paint_y > 0.)
        chroma = paint * scale[:, None] - new_y[:, None]
        positive = np.max(chroma, axis=1)
        negative = -np.min(chroma, axis=1)
        upper = np.divide(1. - new_y, positive, out=np.ones_like(new_y), where=positive > 0.)
        lower = np.divide(new_y, negative, out=np.ones_like(new_y), where=negative > 0.)
        paint = new_y[:, None] + np.minimum(1., np.minimum(upper, lower))[:, None] * chroma

        alpha = coverage[rows][region][:, None] / 255.
        original = _LINEAR[pixels[rows][region]]
        mixed = np.clip((1. - alpha) * original + alpha * paint, 0., 1.)  # Roundoff only.
        encoded = np.where(mixed <= 0.0031308, 12.92 * mixed, 1.055 * mixed**(1 / 2.4) - 0.055)
        output[rows][region] = np.floor(encoded * 255. + 0.5).astype(np.uint8)
    return RecolorResult(Image.fromarray(output), warnings)


def recolor_texture(image: Image.Image, mask: Image.Image, target_srgb: Triplet, *, finish: PaintFinish = "matte") -> RecolorResult:
    """Transfer a digital paint color while retaining photographed shading and luminance detail."""
    strength = _SPECULAR_STRENGTH[finish]
    _work_image(image)
    coverage = _mask_pixels(image, mask)
    bounds = mask.getbbox()
    if bounds is None:
        raise ImageProcessingError("empty_mask", "A mask must contain some nonzero coverage.")
    target = np.array(srgb_to_linear(_real_values(target_srgb, 3, 0., 1., "target_srgb")))
    target_y = float(target @ _Y)
    tint = (target / target_y - 1.).astype(np.float32) if target_y > 0. else np.zeros(3, dtype=np.float32)
    max_tint = float(tint.max())
    # Reserve exposure headroom for white and enough code values to shade black.
    anchor = float(np.clip(target_y, 0.004, 0.82))

    left, top, right, bottom = bounds
    output = np.array(image)  # Pixels with zero alpha are never re-encoded.
    pixels = output[top:bottom, left:right]
    coverage = coverage[top:bottom, left:right]
    luminance = np.empty(coverage.shape, dtype=np.float32)
    for start in range(0, pixels.shape[0], 64):
        rows = slice(start, start + 64)
        luminance[rows] = cv2.transform(_LINEAR_F32[pixels[rows]], _Y_F32[None, :])

    strong = coverage >= _CORE_ALPHA
    core = strong & (luminance >= _MIN_Y) & (luminance <= _MAX_Y)
    if np.count_nonzero(core) >= 64:
        reference = float(np.median(luminance[core]))
        warnings = ()
    else:
        reference = float(np.median(luminance[coverage > 0]))
        warnings = ("low_luminance_reference",)
    del core
    floor = 0.002  # Avoid unbounded log contrast in RGB8 near-black pixels.
    reference_y = max(reference, _MIN_Y) + floor
    reference_log = float(np.log2(reference_y))
    samples = luminance[strong if np.count_nonzero(strong) >= 64 else coverage > 0]
    highlight = float(np.quantile(samples, 0.95, overwrite_input=True)) + floor
    del samples
    del strong
    # Start rolling off sooner in contrasty scenes. Keep the curve independent of the
    # swatch so a lighter paint cannot render darker than a darker one.
    shoulder = float(np.clip(0.82 * reference_y / highlight, 0.5, 0.82))
    headroom = 1. - shoulder
    # Invert the shoulder at the desired diffuse highlight level to cap the uniform gain.
    highlight_y = max(shoulder, 0.80)
    diffuse_limit = shoulder + headroom * (highlight_y - shoulder) / (1. - highlight_y)
    gain = min(anchor / reference_y, max(1., diffuse_limit / highlight))
    luminance += floor
    log_y = np.log2(luminance, out=luminance)

    # Estimate the local base for specular detection using only covered pixels.
    sigma = float(np.clip(max(image.size) / 160, 2., 12.))
    weight = coverage.astype(np.float32) / 255.
    base = cv2.GaussianBlur(log_y * weight, (0, 0), sigma, borderType=cv2.BORDER_CONSTANT)
    cv2.GaussianBlur(weight, (0, 0), sigma, dst=weight, borderType=cv2.BORDER_CONSTANT)
    np.divide(base, weight, out=base, where=weight > 0.)
    del weight

    for start in range(0, pixels.shape[0], 64):
        rows = slice(start, start + 64)
        region = coverage[rows] > 0
        if not np.any(region):
            continue
        original = _LINEAR_F32[pixels[rows][region]]
        scene_log = log_y[rows][region]
        # Scale diffuse luminance by the paint without softening broad shadows.
        scene_y = np.exp2(scene_log)
        diffuse_y = gain * scene_y
        excess = np.maximum(diffuse_y - shoulder, 0.)
        paint_y = np.minimum(diffuse_y, shoulder) + headroom * excess / (headroom + excess)

        # Fit the swatch's chroma along the neutral axis instead of clipping RGB channels independently.
        chroma_y = np.minimum(paint_y, (1. - paint_y) / max_tint) if max_tint > 0. else paint_y
        paint = paint_y[:, None] + chroma_y[:, None] * tint

        # Bright, low-chroma peaks are likely reflections, not the old paint color.
        detail = scene_log - base[rows][region]
        source_y = scene_y - floor
        red, green, blue = original.T
        peak = np.maximum(np.maximum(red, green), blue)
        trough = np.minimum(np.minimum(red, green), blue)
        saturation = (peak - trough) / np.maximum(peak, floor)
        bright_excess = _smoothstep(0.88, 0.99, source_y) * (scene_log - reference_log)
        specular = strength * _smoothstep(0.35, 1.2, np.maximum(detail, bright_excess))
        specular *= _smoothstep(0.25, 0.75, source_y) * (1. - _smoothstep(0.08, 0.45, saturation))
        paint += specular[:, None] * (np.maximum(source_y, paint_y)[:, None] - paint)

        alpha = coverage[rows][region][:, None].astype(np.float32) / 255.
        mixed = np.clip(original + alpha * (paint - original), 0., 1.)
        encoded = np.where(mixed <= 0.0031308, 12.92 * mixed, 1.055 * mixed**(1 / 2.4) - 0.055)
        pixels[rows][region] = np.floor(encoded * 255. + 0.5).astype(np.uint8)
    return RecolorResult(Image.fromarray(output), warnings)
