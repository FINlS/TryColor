import numpy as np
from PIL import Image
import pytest

from app.color_science.conversion import linear_to_srgb, linear_to_xyz, srgb_to_linear
from app.image_processing.core import ImageProcessingError, recolor, recolor_texture


def _textured_gradient() -> Image.Image:
    y, x = np.indices((66, 144))
    gray = np.rint(45 + 1.36 * x + 4 * (-1.) ** y).astype(np.uint8)
    return Image.fromarray(gray).convert("RGB")


def _luminance(image: Image.Image, point: tuple[int, int]) -> float:
    return linear_to_xyz(srgb_to_linear(tuple(channel / 255 for channel in image.getpixel(point))))[1]


def test_repainting_preserves_broad_shadow_to_lit_luminance_ratio():
    image = Image.new("RGB", (120, 64), (128, 128, 128))
    image.paste((64, 64, 64), (0, 0, 40, image.height))
    mask = Image.new("L", image.size, 255)
    painted = recolor_texture(image, mask, (.6, .6, .6)).image  # #999999

    source_shadow, source_lit = (srgb_to_linear((gray / 255,) * 3)[0] for gray in (64, 128))
    shadow, lit = (_luminance(painted, point) for point in ((20, 32), (80, 32)))
    assert shadow / lit == pytest.approx((source_shadow + 0.002) / (source_lit + 0.002), abs=0.01)


def test_light_paint_reserves_highlight_headroom_without_lifting_shadows():
    image = Image.new("RGB", (144, 64), (140, 140, 140))
    image.paste((64, 64, 64), (0, 0, 24, 64))
    image.paste((200, 200, 200), (96, 0, 120, 64))
    image.paste((211, 211, 211), (120, 0, 144, 64))
    target = tuple(channel / 255 for channel in (243, 236, 225))  # #F3ECE1
    mask = Image.new("L", image.size, 255)
    painted = recolor_texture(image, mask, target).image
    sand = recolor_texture(image, mask, tuple(channel / 255 for channel in (213, 185, 150))).image

    points = ((12, 32), (60, 32), (108, 32), (132, 32))
    shadow, lit, highlight, peak = (_luminance(painted, point) for point in points)
    source_shadow, source_lit, _, source_peak = (_luminance(image, point) for point in points)
    assert source_peak < peak < 0.84
    assert peak - highlight > 0.01  # Do not trade overexposure for a flat highlight clamp.
    assert lit > _luminance(sand, points[1]) > source_lit
    assert shadow / lit == pytest.approx((source_shadow + 0.002) / (source_lit + 0.002), abs=0.01)
    r, g, b = painted.getpixel(points[-1])
    assert r > g > b  # Keep the milk swatch tint even on the brightest brick.


def test_white_paint_keeps_a_gradient_and_texture_where_v1_was_flat():
    image = _textured_gradient()
    mask = Image.new("L", image.size, 255)
    target = (1., 1., 1.)
    old = np.asarray(recolor(image, mask, target).image, dtype=int)
    rendered = recolor_texture(image, mask, target)
    assert rendered.warnings == ()
    gray = np.asarray(rendered.image, dtype=int)[..., 0]
    assert gray[21, 20] < gray[21, 72] < gray[21, 100] < gray[21, 135] < 255
    assert np.all(np.diff(gray[21, 8:-8]) >= 0)
    assert np.all(old[20:22, 85:110] == 255)
    assert np.median(gray[20, 85:110] - gray[21, 85:110]) >= 1
    assert np.median(gray[20, 15:45] - gray[21, 15:45]) >= 8


def test_saturated_paint_varies_in_shadow_and_keeps_hue_when_gamut_limited():
    image = _textured_gradient()
    mask = Image.new("L", image.size, 255)
    pixels = np.asarray(recolor_texture(image, mask, (0., 0., 1.)).image)
    shades = pixels[21, [20, 44, 72, 99, 119]]
    r, g, b = shades.T
    assert np.all(b > g) and np.all(r == g)
    assert np.all(np.diff(b[:3].astype(int)) > 20)
    assert g[0] == 0 and 0 < g[3] < g[4] < 100  # Gamut compression, not independent channel clipping.
    assert pixels[20, 44, 2] > pixels[21, 44, 2] + 8
    assert pixels[20, 99, 1] > pixels[21, 99, 1] + 4


def test_bright_neutral_peaks_survive_without_retaining_bright_old_pigment():
    image = Image.new("RGB", (80, 80), (112, 98, 90))
    image.paste((246, 242, 239), (24, 24, 28, 28))
    image.paste((250, 225, 40), (49, 49, 53, 53))
    image.paste((220, 217, 214), (62, 62, 66, 66))
    image.paste((220, 217, 214), (2, 50, 20, 68))
    mask = Image.new("L", image.size, 255)
    target = (.02, .10, .35)
    matte, satin, rendered = (
        recolor_texture(image, mask, target, finish=finish).image for finish in ("matte", "satin", "gloss")
    )
    bright = rendered.getpixel((25, 25))
    dimmer = rendered.getpixel((63, 63))
    assert min(bright) > min(dimmer) > 185
    assert max(bright) - min(bright) <= 20
    r, g, b = rendered.getpixel((50, 50))
    assert r < g < b and b - r > 60
    # An equally bright pixel deep in an evenly lit patch is not a local specular peak.
    r, g, b = rendered.getpixel((11, 59))
    assert r < g < b and b - r > 60

    reflection = (25, 25)
    assert _luminance(matte, reflection) < _luminance(satin, reflection) < _luminance(rendered, reflection)
    assert _luminance(rendered, reflection) <= _luminance(image, reflection)
    for point in ((40, 40), (50, 50), (11, 59)):
        assert matte.getpixel(point) == satin.getpixel(point) == rendered.getpixel(point)

    white = Image.new("RGB", image.size, (255, 255, 255))
    repainted = recolor_texture(white, Image.new("L", white.size, 255), (1., 0., 0.)).image
    assert repainted.getpixel((40, 40)) == (255, 0, 0)


def test_mask_holes_never_change_or_influence_paint_and_alpha_blends_linearly():
    pixels = np.random.default_rng(7).integers(0, 256, size=(130, 80, 3), dtype=np.uint8)
    coverage = np.zeros(pixels.shape[:2], dtype=np.uint8)
    coverage[3:128, 5:73] = 255
    coverage[6:22, 7:25] = 0  # Uncovered pixels within the blur footprint and bounding box.
    coverage[126:129, 5:73] = 128
    pixels[coverage > 0] = (90, 135, 75)
    image, mask = Image.fromarray(pixels), Image.fromarray(coverage)
    target = (.68, .41, .26)
    rendered = np.asarray(recolor_texture(image, mask, target).image)
    np.testing.assert_array_equal(rendered[coverage == 0], pixels[coverage == 0])
    other = pixels.copy()
    other[coverage == 0] = 255 - other[coverage == 0]
    rerendered = np.asarray(recolor_texture(Image.fromarray(other), mask, target).image)
    np.testing.assert_array_equal(rendered[coverage > 0], rerendered[coverage > 0])

    original_linear = np.array(srgb_to_linear(tuple(channel / 255 for channel in (90, 135, 75))))
    target_linear = np.array(srgb_to_linear(target))
    expected = tuple(round(255 * c) for c in linear_to_srgb((127 * original_linear + 128 * target_linear) / 255))
    assert tuple(rendered[128, 15]) == expected


def test_tiny_soft_mask_has_a_fallback_and_empty_mask_is_rejected():
    image = Image.new("RGB", (1, 1), (128, 128, 128))
    rendered = recolor_texture(image, Image.new("L", image.size, 128), (.5, .5, .5))
    assert rendered.warnings == ("low_luminance_reference",)
    assert rendered.image.getpixel((0, 0)) == (128, 128, 128)
    with pytest.raises(ImageProcessingError) as error:
        recolor_texture(image, Image.new("L", image.size, 0), (.5, .5, .5))
    assert error.value.code == "empty_mask"
