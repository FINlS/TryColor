"""Conservative reflection estimates for aligned photographs of a planar wall."""

from dataclasses import dataclass
from typing import Literal, Protocol

import cv2
import numpy as np
from PIL import Image

from app.color_science.conversion import Triplet, srgb_to_linear

from .core import (
    _CORE_ALPHA, _LINEAR_F32, _MAX_Y, _MIN_Y, _Y_F32, _mask_pixels, _real_values, _work_image, PaintFinish,
)
from .raster import ImageProcessingError


EnhancedMode = Literal["views", "iid", "simulation"]
LIGHTING_VERSION = "lighting-v3"
_ANALYSIS_SIDE = 1024
_FLOOR = 0.002
_FINISH = {"matte": (0.12, 0.), "satin": (0.48, 0.), "gloss": (1.08, 0.45)}


class LightModel(Protocol):
    def predict(self, image: Image.Image) -> tuple[np.ndarray, np.ndarray, np.ndarray]: ...


@dataclass(frozen=True, slots=True)
class LightingRender:
    image: Image.Image
    accepted: tuple[int, ...]
    status: Literal["reflections_detected", "no_reflection_evidence"]
    warnings: tuple[str, ...]


def _y(rgb: np.ndarray) -> np.ndarray:
    return cv2.transform(rgb, _Y_F32[None, :])


def _analysis_pixels(image: Image.Image) -> np.ndarray:
    pixels = np.asarray(image)
    ratio = _ANALYSIS_SIDE / max(image.size)
    if ratio < 1.:
        size = tuple(max(1, round(side * ratio)) for side in image.size)
        return cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
    return pixels


def _features(detector, pixels, mask=None):
    if min(pixels.shape[:2]) < 16:
        return np.empty((0, 2), dtype=np.float32), None
    points, descriptors = detector.detectAndCompute(cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY), mask)
    return np.asarray([point.pt for point in points], dtype=np.float32), descriptors


def _homography(main, reference, mask):
    main_points, main_descriptors = main
    ref_points, ref_descriptors = reference
    if min(len(main_points), len(ref_points)) < 20:
        return None
    matcher = cv2.BFMatcher(cv2.NORM_L2)

    def unambiguous(first, second):
        return {a.queryIdx: a.trainIdx for a, b in matcher.knnMatch(first, second, k=2) if a.distance < 0.74 * b.distance}

    forward = unambiguous(main_descriptors, ref_descriptors)
    reverse = unambiguous(ref_descriptors, main_descriptors)
    pairs = [(a, b) for a, b in sorted(forward.items()) if reverse.get(b) == a]
    if len(pairs) < 20:
        return None
    index_a, index_b = zip(*pairs)
    dest, source = main_points[list(index_a)], ref_points[list(index_b)]
    matrix, flags = cv2.findHomography(source, dest, cv2.RANSAC, 2., maxIters=2000, confidence=0.995)
    if matrix is None or not np.isfinite(matrix).all():
        return None
    inliers = flags.ravel() != 0
    count = np.count_nonzero(inliers)
    if count < 20 or count < 0.6 * len(pairs):
        return None
    dest, source = dest[inliers], source[inliers]
    projected = cv2.perspectiveTransform(source[None, :, :], matrix)[0]
    if np.median(np.linalg.norm(projected - dest, axis=1)) > 2.:
        return None
    x, y, width, height = cv2.boundingRect(mask)
    if (np.any(np.ptp(dest, axis=0) < 0.45 * np.array([width, height]))
            or cv2.contourArea(cv2.convexHull(dest)) < 0.14 * width * height):
        return None
    # Reject folds, flips, and extreme local warps before treating the match as a wall plane.
    h, w = mask.shape
    corners = np.float32([[x, y], [x + width, y], [x + width, y + height], [x, y + height]])
    inverse = np.linalg.inv(matrix) if abs(np.linalg.det(matrix)) > 1e-8 else None
    if inverse is None:
        return None
    z = (corners @ inverse[2, :2]) + inverse[2, 2]
    if np.any(z * z[0] <= 0.):
        return None
    footprint = cv2.perspectiveTransform(corners[None, :, :], inverse)[0]
    area = cv2.contourArea(footprint, oriented=True)
    if not 0.09 * width * height < area < 12. * w * h or not cv2.isContourConvex(footprint):
        return None
    return matrix


def _unclipped(pixels):
    return np.max(pixels, axis=-1) < 250


def _coherent_peaks(signal):
    # Ignore isolated pore/registration noise; do not blur a peak beyond its support.
    active = (signal > 0.015).astype(np.uint8)
    density = cv2.boxFilter(active, cv2.CV_8U, (5, 5), normalize=False, borderType=cv2.BORDER_CONSTANT)
    return np.where(density >= 13, signal, 0.)


def _compare_view(pixels, primary, unclipped, wall, feature_sets, reference):
    other = _analysis_pixels(reference)
    if np.array_equal(pixels, other):
        return None
    mask = wall.astype(np.uint8)
    transform = None
    for detector, main_features, edge_features in feature_sets():
        reference_features = _features(detector, other)
        transform = _homography(main_features, reference_features, mask)
        if transform is None:
            transform = _homography(edge_features, reference_features, mask)
        if transform is not None:
            break
    if transform is None:
        return None
    size = pixels.shape[1], pixels.shape[0]
    overlap = cv2.warpPerspective(np.ones(other.shape[:2], dtype=np.uint8), transform, size, flags=cv2.INTER_NEAREST) != 0
    count = np.count_nonzero(wall)
    if np.count_nonzero(overlap & wall) < 0.60 * count:
        return None
    clean = cv2.warpPerspective(_unclipped(other).astype(np.float32), transform, size) >= 0.999
    aligned = cv2.warpPerspective(_LINEAR_F32[other], transform, size)
    ya, yb = _y(primary), _y(aligned)
    valid = wall & overlap & unclipped & clean & (ya > 0.018) & (yb > 0.018)
    if np.count_nonzero(valid) < max(64, 0.45 * count):
        return None
    # The median ratio is robust to sparse specular highlights and small calibration differences.
    exposure = float(np.median(ya[valid] / yb[valid]))
    if not 0.80 <= exposure <= 1.25:
        return None
    aligned *= exposure
    yb *= exposure
    difference = primary - aligned
    rgb_error = np.max(np.abs(difference), axis=-1)
    agrees = valid & (rgb_error <= 0.022 + 0.12 * ya)
    if np.count_nonzero(agrees) < 0.70 * np.count_nonzero(valid):
        return None

    delta = ya - yb
    # A change at a strong shadow edge, or in a locally dark reference patch, is not evidence of gloss.
    base = cv2.GaussianBlur(yb, (0, 0), 2.)
    envelope = cv2.dilate(base, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17)))
    change = cv2.GaussianBlur(delta, (0, 0), 1.5)
    edge = np.maximum(np.abs(cv2.Sobel(change, -1, 1, 0, scale=0.125)),
                      np.abs(cv2.Sobel(change, -1, 0, 1, scale=0.125)))
    opposite = cv2.dilate((change < -(0.035 + 0.16 * ya)).astype(np.uint8), np.ones((13, 13), np.uint8)) != 0
    coherent = (np.min(difference, axis=-1) > -0.008) & (np.ptp(difference, axis=-1) < 0.05 + 0.55 * delta)
    # More light on the brick scales its texture, while a reflection adds light on top of it.
    def local_mean(values):
        return cv2.GaussianBlur(values, (0, 0), 3.)

    a_detail = ya - cv2.GaussianBlur(ya, (0, 0), 1.2)
    b_detail = yb - cv2.GaussianBlur(yb, (0, 0), 1.2)
    a_energy, b_energy = local_mean(a_detail ** 2), local_mean(b_detail ** 2)
    covariance = local_mean(a_detail * b_detail)
    multiplicative = np.maximum(ya, 0.018) / np.maximum(yb, 0.018)
    same_texture = (covariance > 0.45 * np.sqrt(a_energy * b_energy)) & (b_energy > 1.e-5)
    not_shifted_light = covariance < b_energy * (0.64 * multiplicative + 0.55)
    texture_support = cv2.morphologyEx(
        (same_texture & not_shifted_light).astype(np.uint8), cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)),
    ) != 0
    support = valid & coherent & texture_support & (yb > 0.055) & (base > 0.72 * envelope) & (edge < 0.06) & ~opposite
    signal = np.where(support, np.clip(np.minimum(delta, change) - (0.012 + 0.055 * yb), 0., 0.30), 0.)
    return _coherent_peaks(signal)


def _intrinsics(model, image, primary, wall, unclipped):
    def bad_fit():
        return ImageProcessingError("lighting_reconstruction_failed", "The lighting maps do not explain this photo.")

    maps = model.predict(image)
    if len(maps) != 3 or any(
        field.ndim != 3 or field.shape != maps[0].shape or field.shape[2] != 3
        or not 1 <= min(field.shape[:2]) <= max(field.shape[:2]) <= 768
        or not np.isfinite(field).all() or field.min() < 0. or field.max() > 1.
        for field in maps
    ):
        raise bad_fit()
    h, w = primary.shape[:2]
    mh, mw = maps[0].shape[:2]
    if abs(mh * w / h - mw) > 2. * max(1., w / h):
        raise bad_fit()
    albedo, shade, residual = (cv2.resize(field.astype(np.float32, copy=False), (w, h)) for field in maps)
    diffuse = albedo * shade
    ya = _y(primary)
    chosen = np.flatnonzero(wall & unclipped & (ya > 0.018))
    if chosen.size < 128:
        raise bad_fit()
    chosen = chosen[::max(1, (chosen.size + 16383) // 16384)]
    values = primary.reshape(-1, 3)[chosen]
    ds = diffuse.reshape(-1, 3)[chosen]
    rs = residual.reshape(-1, 3)[chosen]
    basis = np.stack((ds, rs), axis=-1).reshape(-1, 2).astype(np.float64)
    intensity = values.reshape(-1)
    # Both predicted light magnitudes are scale-ambiguous. Fit robust, nonnegative gains in linear RGB.
    scale = np.hypot(values, 0.055).reshape(-1)
    weights = 1. / scale
    for _ in range(3):
        fitted, _, rank, _ = np.linalg.lstsq(basis * weights[:, None], intensity * weights, rcond=1e-4)
        if rank < 2 or fitted.min() < 0.:
            column = basis[:, 0] * weights
            fitted = np.array([(column @ (intensity * weights)) / max(column @ column, 1.e-10), 0.])
        relative = np.abs(basis @ fitted - intensity) / scale
        weights = np.sqrt(1. / np.maximum(1., relative / 0.12)) / scale
    errors = relative.reshape(-1, 3).mean(axis=1)
    if (not np.isfinite(fitted).all() or fitted[0] <= 0. or np.median(errors) > 0.15
            or np.quantile(errors, 0.90) > 0.38 or np.median(_y(ds.reshape(1, -1, 3))) * fitted[0] < 0.4 * np.median(ya.flat[chosen])):
        raise bad_fit()

    positive = np.clip(_y(residual) * float(fitted[1]), 0., 0.30)
    # A neural residual alone is insufficient: require a photographed, relatively neutral local peak.
    fine = cv2.GaussianBlur(ya, (0, 0), 4.)
    broad = cv2.GaussianBlur(ya, (0, 0), max(8., max(w, h) / 48.))
    peak = np.maximum(ya - np.minimum(fine, broad) - 0.025, 0.)
    neutral = np.ptp(primary, axis=-1) < 0.06 + 0.22 * ya
    observed = _coherent_peaks(np.where(wall & unclipped & neutral & (ya > 0.10), np.minimum(positive, peak), 0.))
    old_pigment = cv2.GaussianBlur(_y(albedo), (0, 0), 2.)
    relative_pigment = np.clip(np.median(old_pigment.flat[chosen]) / np.maximum(old_pigment, 0.02), 0.60, 1.65)
    lighting_tint = np.clip(shade / np.maximum(_y(shade), 0.025)[..., None], 0.75, 1.25)
    return observed, relative_pigment, lighting_tint


def _render(image, coverage, diffuse, reflection, lighting_tint, target_srgb, finish):
    output = np.array(image)
    h, w = coverage.shape
    if lighting_tint is not None and lighting_tint.shape[:2] != coverage.shape:
        lighting_tint = cv2.resize(lighting_tint, (w, h))

    target = np.asarray(srgb_to_linear(_real_values(target_srgb, 3, 0., 1., "target_srgb")), dtype=np.float32)
    target_y = float(target @ _Y_F32)
    anchor = float(np.clip(target_y, 0.004, 0.82))
    strong = coverage >= _CORE_ALPHA
    core = strong & (diffuse >= _MIN_Y) & (diffuse <= _MAX_Y)
    enough = np.count_nonzero(core) >= 64
    reference = float(np.median(diffuse[core if enough else coverage > 0]))
    reference_y = max(reference, _MIN_Y) + _FLOOR
    highlight = float(np.quantile(diffuse[strong if np.count_nonzero(strong) >= 64 else coverage > 0], 0.95)) + _FLOOR
    shoulder = float(np.clip(0.82 * reference_y / highlight, 0.50, 0.82))
    headroom = 1. - shoulder
    highlight_y = max(shoulder, 0.80)
    limit = shoulder + headroom * (highlight_y - shoulder) / (1. - highlight_y)
    gain = min(anchor / reference_y, max(1., limit / highlight))
    strength, narrow = _FINISH[finish]
    crest = max(0.08, float(reflection.max()))
    for start in range(0, h, 64):
        rows = slice(start, start + 64)
        inside = coverage[rows] > 0
        if not np.any(inside):
            continue
        original = _LINEAR_F32[output[rows][inside]]
        yd = gain * (diffuse[rows][inside] + _FLOOR)
        above = np.maximum(yd - shoulder, 0.)
        yd = np.minimum(yd, shoulder) + headroom * above / (headroom + above)
        spec = reflection[rows][inside]
        spec = strength * spec * (1. - narrow + narrow * np.minimum(spec / crest, 1.))
        painted_y = yd + np.minimum(spec, np.maximum(0.94 - yd, 0.))

        swatch = target if lighting_tint is None else lighting_tint[rows][inside] * target
        swatch_y = swatch @ _Y_F32
        tint = swatch / np.maximum(np.asarray(swatch_y)[..., None], 1.e-8) - 1. if target_y > 0. else np.zeros(3)
        positive = np.maximum(np.max(tint, axis=-1), 1.e-8)
        paint = painted_y[:, None] + np.minimum(yd, (1. - painted_y) / positive)[:, None] * tint
        alpha = coverage[rows][inside, None].astype(np.float32) / 255.
        mixed = np.clip(original + alpha * (paint - original), 0., 1.)
        encoded = np.where(mixed <= 0.0031308, 12.92 * mixed, 1.055 * mixed**(1 / 2.4) - 0.055)
        output[rows][inside] = np.floor(encoded * 255. + 0.5).astype(np.uint8)
    return Image.fromarray(output), () if enough else ("low_luminance_reference",)


def simulate_finish(image, mask, target, *, finish: PaintFinish, light_point=None, glare=None) -> LightingRender:
    _work_image(image)
    coverage = _mask_pixels(image, mask)
    ys, xs = np.nonzero(coverage >= _CORE_ALPHA)
    if not xs.size:
        ys, xs = np.nonzero(coverage)
    if not xs.size:
        raise ImageProcessingError("empty_mask", "A mask must contain some nonzero coverage.")
    x0, y0 = xs.min(), ys.min()
    width, height = xs.max() - x0 + 1, ys.max() - y0 + 1
    spread = {"matte": 0.35, "satin": 0.23, "gloss": 0.15}[finish]
    strength = 1.
    if glare is None:
        x, y = light_point
        cx, cy = x0 + width * (0.15 + 0.70 * x / 1000), y0 + height * (0.15 + 0.70 * y / 1000)
    else:
        x, y, spread_percent, strength_percent = glare
        cx, cy = (image.width - 1) * x / 1000, (image.height - 1) * y / 1000
        spread *= spread_percent / 100
        strength = strength_percent / 100
    xx = (np.arange(image.width, dtype=np.float32) - cx) / max(width * spread, 1.)
    yy = (np.arange(image.height, dtype=np.float32) - cy) / max(height * spread, 1.)
    lobe = 0.22 * strength * np.exp(-0.5 * (yy[:, None] ** 2 + xx ** 2))
    diffuse = _y(_LINEAR_F32[np.asarray(image)])
    lobe *= np.clip(diffuse / 0.12, 0., 1.)
    rendered, warnings = _render(image, coverage, diffuse, lobe, None, target, finish)
    return LightingRender(rendered, (), "no_reflection_evidence", warnings + ("simulated_lighting",))


def recolor_with_lighting(
    image: Image.Image, mask: Image.Image, target: Triplet, *, finish: PaintFinish,
    references: tuple[Image.Image, ...] = (), model: LightModel | None = None,
) -> LightingRender:
    _work_image(image)
    coverage = _mask_pixels(image, mask)
    if not np.any(coverage):
        raise ImageProcessingError("empty_mask", "A mask must contain some nonzero coverage.")
    pixels = _analysis_pixels(image)
    size = pixels.shape[1], pixels.shape[0]
    # Downsample evidence, never the output texture. Keep all photographed fine detail in views mode.
    sampled = cv2.resize(coverage, size, interpolation=cv2.INTER_AREA)
    wall = sampled >= _CORE_ALPHA
    if np.count_nonzero(wall) < 64:
        wall = sampled > 0
    primary = _LINEAR_F32[pixels]
    clear = _unclipped(pixels)
    observed = np.zeros(pixels.shape[:2], dtype=np.float32)
    accepted = []
    if references:
        mask = wall.astype(np.uint8)
        # Use a narrow band of nearby detail when the surface itself lacks features.
        radius = int(np.clip(round(max(size) * 0.025), 4, 24))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
        expanded = cv2.dilate(mask, kernel)
        feature_cache = []

        def feature_sets():
            # The second pass picks up faint plaster texture without weakening match validation.
            for i, (limit, contrast) in enumerate(((2600, 0.04), (5000, 0.008))):
                if i == len(feature_cache):
                    detector = cv2.SIFT_create(nfeatures=limit, contrastThreshold=contrast)
                    feature_cache.append((detector, _features(detector, pixels, mask),
                                          _features(detector, pixels, expanded)))
                yield feature_cache[i]

        for index, reference in enumerate(references):
            _work_image(reference)
            signal = _compare_view(pixels, primary, clear, wall, feature_sets, reference)
            if signal is not None:
                accepted.append(index)
                np.maximum(observed, signal, out=observed)
        if not accepted and model is None:
            raise ImageProcessingError("lighting_alignment_failed", "No reference reliably matched the wall in unchanged light.")

    pigment, tint = None, None
    if model is not None:
        predicted, pigment, tint = _intrinsics(model, image, primary, wall, clear)
        if accepted:
            # For multiple views the model can corroborate an observed change, not place a new reflection.
            observed = np.minimum(observed, 0.72 * observed + predicted)
        else:
            observed = predicted
    detected = np.count_nonzero(observed >= 0.025) >= max(8, 0.0002 * np.count_nonzero(wall))
    if not detected:
        observed.fill(0.)

    # Keep shadow edges on the original pixel grid; only the material correction is resampled.
    diffuse = np.empty(coverage.shape, dtype=np.float32)
    source = np.asarray(image)
    for start in range(0, image.height, 64):
        rows = slice(start, start + 64)
        diffuse[rows] = _y(_LINEAR_F32[source[rows]])
    h, w = diffuse.shape
    if observed.shape != coverage.shape:
        support = cv2.resize((observed > 0.).astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST)
        observed = cv2.resize(observed, (w, h)) * support
    # Clipped source pixels cannot carry reflection evidence.
    observed[~_unclipped(source)] = 0.
    np.minimum(observed, 0.8 * diffuse, out=observed)
    diffuse -= observed
    if pigment is not None:
        diffuse *= cv2.resize(pigment, (w, h)) if pigment.shape != coverage.shape else pigment
        # Suppress excess grain/sharpening from the source without moving its cast-shadow boundaries.
        base = cv2.GaussianBlur(diffuse, (0, 0), 1.2)
        detail = diffuse - base
        calm = cv2.absdiff(cv2.dilate(base, None), cv2.erode(base, None)) < 0.08 * base + 0.017
        bound = 0.22 * base + 0.012
        diffuse = np.where(calm, base + np.clip(detail, -bound, bound), diffuse)
    rendered, warnings = _render(image, coverage, diffuse, observed, tint, target, finish)
    return LightingRender(rendered, tuple(accepted), "reflections_detected" if detected else "no_reflection_evidence", warnings)
