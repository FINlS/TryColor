from io import BytesIO
from struct import pack
from zlib import crc32

import numpy as np
import pillow_heif
import pytest
from PIL import Image, ImageCms, PngImagePlugin

from app.color_science.conversion import linear_to_srgb, srgb_to_linear
from app.image_processing import raster
from app.image_processing.core import (
    ImageProcessingError,
    auto_mask,
    decode_image,
    decode_mask,
    edge_mask,
    encode_png,
    estimate_color,
    recolor,
    transform_image,
)


def _save(image, format="PNG", **options):
    output = BytesIO()
    image.save(output, format, **options)
    return output.getvalue()


def _png_tag(data, tag, payload):
    chunk = pack(">I", len(payload)) + tag + payload + pack(">I", crc32(tag + payload))
    return data[:33] + chunk + data[33:]


def _assert_code(code, fn, *args, **kwargs):
    with pytest.raises(ImageProcessingError) as info:
        fn(*args, **kwargs)
    assert info.value.code == code


def _icc():
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def test_jpeg_orientation_applied_once_and_png_has_only_trusted_profile():
    source = Image.new("RGB", (28, 16), (200, 15, 17))
    source.paste((12, 22, 230), (0, 0, 28, 8))
    exif = Image.Exif()
    exif[274] = 6
    exif[42033] = "private serial number"
    blob = _save(source, "JPEG", quality=100, subsampling=0, exif=exif, icc_profile=_icc(), comment=b"private")

    decoded = decode_image(blob, " application/octet-stream ")
    assert decoded.mime == "image/jpeg" and decoded.warnings == ()
    assert decoded.image.size == (16, 28) and decoded.image.mode == "RGB"
    assert decoded.image.getpixel((1, 15)) == pytest.approx((200, 15, 17), abs=2)
    assert decoded.image.getpixel((14, 15)) == pytest.approx((12, 22, 230), abs=2)
    assert not decoded.image.info and not decoded.image.getexif()
    decoded.image.info.update(exif=exif.tobytes(), icc_profile=b"untrusted", xmp=b"private")
    encoded = encode_png(decoded.image)
    with Image.open(BytesIO(encoded)) as result:
        assert result.info.keys() == {"icc_profile"}
        assert result.info["icc_profile"] != b"untrusted"
        assert "sRGB" in ImageCms.getProfileName(BytesIO(result.info["icc_profile"]))
    np.testing.assert_array_equal(decode_image(encoded).image, decoded.image)


def test_png_resize_no_upscale_and_strip_text():
    private = PngImagePlugin.PngInfo()
    private.add_text("Comment", "private")
    source = Image.new("RGB", (3072, 12), (17, 22, 33))
    decoded = decode_image(_save(source, pnginfo=private), "image/png; charset=binary")
    assert decoded.image.size == (2048, 8)
    assert decoded.image.getpixel((100, 0)) == (17, 22, 33)
    assert decoded.warnings == ("assumed_srgb",) and not decoded.image.info
    assert decode_image(_save(Image.new("L", (9, 1)))).image.size == (9, 1)


def test_decode_rejects_mime_limits_corruption_and_non_opaque(monkeypatch):
    image = Image.new("RGB", (12, 8))
    png = _save(image)
    _assert_code("mime_mismatch", decode_image, png, "image/jpeg")
    _assert_code("unsupported_image_type", decode_image, _save(image, "BMP"))
    _assert_code("invalid_image", decode_image, png[:-1])
    _assert_code("invalid_image", decode_image, _save(image, "JPEG")[:-2])
    rgba = Image.new("RGBA", (9, 9), (15, 32, 81, 255))
    assert decode_image(_save(rgba)).image.getpixel((0, 0)) == (15, 32, 81)
    rgba.putpixel((0, 0), (15, 32, 81, 254))
    _assert_code("transparent_image", decode_image, _save(rgba))
    _assert_code("image_dimensions_exceeded", decode_image, _save(Image.new("L", (8193, 1))))
    # A small header is sufficient to reject the excess area before pixel decode.
    oversized = png[:16] + pack(">II", 6000, 6000) + png[24:]
    _assert_code("image_dimensions_exceeded", decode_image, oversized)
    monkeypatch.setattr(raster, "MAX_IMAGE_BYTES", len(png) - 1)
    _assert_code("image_too_large", decode_image, png)


def test_single_frame_apng_is_not_accepted_as_a_still():
    image = Image.new("RGB", (12, 8))
    sequence = _png_tag(_save(image), b"fcTL", pack(">5I2H2B", 0, 12, 8, 0, 0, 1, 10, 0, 0))
    sequence = _png_tag(sequence, b"acTL", pack(">II", 1, 0))
    _assert_code("image_sequence", decode_image, sequence)


def test_valid_color_tags_are_used_and_explicit_unknown_profiles_rejected():
    image = Image.new("RGB", (5, 4), (200, 100, 80))
    png = _save(image)
    assert decode_image(_png_tag(png, b"sRGB", b"\0")).warnings == ()
    assert decode_image(_png_tag(png, b"cICP", bytes((1, 13, 0, 1)))).image.getpixel((0, 0)) == (200, 100, 80)
    p3 = decode_image(_png_tag(png, b"cICP", bytes((12, 13, 0, 1))))
    assert p3.warnings == () and p3.image.getpixel((0, 0)) == (215, 93, 73)
    for transfer in (16, 18):
        _assert_code("unsupported_hdr", decode_image, _png_tag(png, b"cICP", bytes((9, transfer, 0, 1))))
    _assert_code("unsupported_profile", decode_image, _png_tag(png, b"cICP", bytes((9, 13, 0, 1))))
    _assert_code("unsupported_profile", decode_image, _png_tag(png, b"cICP", b"bad"))
    _assert_code("unsupported_profile", decode_image, _save(image, icc_profile=b"bad profile"))
    _assert_code("unsupported_profile", decode_image, _save(image, "JPEG", icc_profile=b"bad profile"))
    assert decode_image(_save(image, icc_profile=_icc())).warnings == ()


def test_known_jpeg_gain_map_uses_sdr_base_only():
    base = Image.new("RGB", (24, 16), (70, 100, 180))
    gain = Image.new("L", (12, 8), 60)

    def xmp(hdr):
        return (b'<rdf:Description xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
                b'xmlns:hdrgm="http://ns.adobe.com/hdr-gain-map/1.0/" hdrgm:Version="1.0" '
                b'hdrgm:BaseRenditionIsHDR="' + hdr + b'"/>')

    options = dict(save_all=True, append_images=[gain], icc_profile=_icc())
    result = decode_image(_save(base, "MPO", xmp=xmp(b"False"), **options))
    assert result.warnings == ("hdr_gain_map_ignored",) and result.image.size == base.size
    assert result.image.getpixel((0, 0)) == pytest.approx((70, 100, 180), abs=2)
    _assert_code("unsupported_hdr", decode_image, _save(base, "MPO", xmp=xmp(b"True"), **options))
    _assert_code("unsupported_hdr", decode_image, _save(base, "JPEG", xmp=xmp(b"False")))
    _assert_code("image_sequence", decode_image, _save(base, "MPO", **options))


def _heif(image, **options):
    encoded = BytesIO()
    pillow_heif.from_bytes(image.mode, image.size, image.tobytes()).save(encoded, quality=-1, chroma="444", **options)
    return encoded.getvalue()


def test_heif_container_orientation_does_not_reapply_duplicate_exif():
    source = Image.new("RGB", (28, 16), (220, 15, 20))
    source.paste((20, 10, 220), (0, 0, 28, 8))
    exif = Image.Exif()
    exif[274] = 6
    data = _heif(source, exif=exif.tobytes())
    decoded = decode_image(data, "image/heif")
    assert decoded.mime == "image/heic" and decoded.warnings == ()
    assert decoded.image.size == (16, 28)
    assert decoded.image.getpixel((1, 14)) == pytest.approx((220, 15, 20), abs=2)
    assert decoded.image.getpixel((14, 14)) == pytest.approx((20, 10, 220), abs=2)
    assert not decoded.image.info and not decoded.image.getexif()


def test_heif_sdr_primaries_hdr_and_multiple_images():
    image = Image.new("RGB", (20, 16), (200, 100, 80))
    p3 = _heif(image, color_primaries=12, transfer_characteristic=13, matrix_coefficients=6, full_range_flag=1)
    result = decode_image(p3)
    assert not result.warnings
    assert result.image.getpixel((4, 4)) == pytest.approx((215, 93, 73), abs=2)
    # x265 normalizes transfer metadata from its RGB input; inject an explicit PQ NCLX.
    nclx_position = p3.index(b"nclx") + 4
    pq = p3[:nclx_position] + pack(">HHHB", 9, 16, 9, 0x80) + p3[nclx_position + 7:]
    _assert_code("unsupported_hdr", decode_image, pq)
    multi = pillow_heif.from_pillow(image)
    multi.add_from_pillow(image)
    output = BytesIO()
    multi.save(output)
    _assert_code("image_sequence", decode_image, output.getvalue())


def test_crop_before_clockwise_rotation_and_strict_coordinates():
    source = np.arange(3 * 4 * 3, dtype=np.uint8).reshape(3, 4, 3)
    image = Image.fromarray(source)
    image.info["private"] = "ignored"
    for degrees in (0, 90, 180, 270):
        result = transform_image(image, crop=(1, 1, 3, 2), rotation=degrees)
        np.testing.assert_array_equal(result, np.rot90(source[1:3, 1:4], -(degrees // 90)))
        assert not result.info
    for crop in ((0, 0, 0, 1), (2, 2, 3, 1), (-1, 0, 1, 1), (0, True, 1, 1)):
        _assert_code("invalid_crop", transform_image, image, crop=crop)
    _assert_code("invalid_rotation", transform_image, image, rotation=90.)


def test_manual_mask_exact_shape_alpha_channel_and_no_empty_masks(monkeypatch):
    alpha = Image.fromarray(np.array([[0, 1, 128], [230, 255, 7]], dtype=np.uint8))
    rgba = Image.new("RGBA", alpha.size, (255, 250, 11, 0))
    rgba.putalpha(alpha)
    for source in (alpha, rgba):
        result = decode_mask(_save(source), source.size)
        assert result.mode == "L" and not result.info
        np.testing.assert_array_equal(result, alpha)
        assert not Image.open(BytesIO(encode_png(result))).info
    _assert_code("invalid_mask", decode_mask, _save(rgba.convert("RGB")), alpha.size)
    _assert_code("invalid_mask", decode_mask, _save(alpha.convert("1")), alpha.size)
    _assert_code("invalid_mask", decode_mask, _save(alpha.convert("I;16")), alpha.size)
    _assert_code("empty_mask", decode_mask, _save(Image.new("L", alpha.size)), alpha.size)
    data = _save(alpha)
    _assert_code("mask_size_mismatch", decode_mask, data, (2, 3))
    monkeypatch.setattr(raster, "MAX_MASK_BYTES", len(data) - 1)
    _assert_code("image_too_large", decode_mask, data, alpha.size)


def _gray(values):
    return Image.fromarray(np.array(values, dtype=np.uint8)).convert("RGB")


def test_automask_is_eight_connected_and_compares_to_seed_not_neighbor():
    image = _gray([[50, 250, 250, 50], [250, 58, 66, 50], [250, 250, 250, 250]])
    mask = auto_mask(image, (0, 0), tolerance=5)
    np.testing.assert_array_equal(mask, [[255, 0, 0, 0], [0, 255, 0, 0], [0, 0, 0, 0]])
    _assert_code("invalid_point", auto_mask, image, (4, 0))
    _assert_code("invalid_tolerance", auto_mask, image, (0, 0), tolerance=float("nan"))


def test_edge_mask_crosses_gradual_shadow_without_crossing_a_sharp_boundary():
    wall = np.linspace(85, 168, 72, dtype=np.uint8)
    row = np.concatenate((wall, np.full(24, 90, dtype=np.uint8)))
    image = _gray(np.tile(row, (48, 1)))
    strict = auto_mask(image, (8, 24))
    refined = edge_mask(image, (8, 24))
    assert refined.size == image.size and refined.mode == "L"
    assert strict.getpixel((50, 24)) == 0
    assert refined.getpixel((50, 24)) == 255
    assert refined.getpixel((84, 24)) == 0  # Similar to the seed, but across a strong edge.
    _assert_code("invalid_point", edge_mask, image, (96, 0))


def test_estimate_trims_both_tails_of_linear_luminance_and_respects_core():
    image = _gray(np.array([70] * 6 + [120] * 52 + [220] * 6 + [240] * 8).reshape(9, 8))
    mask = Image.new("L", image.size, 230)
    mask.paste(229, (0, 8, 8, 9))
    estimate = estimate_color(image, mask)
    assert estimate.status == "estimated" and estimate.sample_count == 64
    assert estimate.srgb == pytest.approx((120 / 255,) * 3)
    assert estimate.lab[1:] == pytest.approx((0, 0), abs=1e-12)
    mask.putpixel((0, 0), 229)
    _assert_code("insufficient_samples", estimate_color, image, mask)


def test_estimate_eyedropper_white_balance_and_clipping():
    image = Image.new("RGB", (8, 8), (120, 128, 132))
    before = image.tobytes()
    result = estimate_color(image, point=(0, 0), white_balance=(1.4, 0.8))
    linear = srgb_to_linear((120 / 255, 128 / 255, 132 / 255))
    assert result.srgb == pytest.approx(linear_to_srgb((linear[0] * 1.4, linear[1], linear[2] * 0.8)))
    assert result.sample_count == 9 and image.tobytes() == before
    assert estimate_color(image, point=(3, 3)).sample_count == 25
    image.putpixel((2, 2), (250, 50, 50))
    _assert_code("insufficient_samples", estimate_color, image, point=(0, 0), white_balance=(2, 1))
    image.putpixel((2, 2), (12, 12, 12))
    _assert_code("insufficient_samples", estimate_color, image, point=(0, 0))
    _assert_code("invalid_white_balance", estimate_color, image, point=(0, 0), white_balance=(1.1, 1.0, 1.1))


def test_recolor_preserves_texture_and_blends_mask_edges_in_linear_light():
    image = _gray([[60, 120, 180, 100]])
    mask = Image.fromarray(np.array([[255, 255, 255, 0]], dtype=np.uint8))
    result = recolor(image, mask, (0.50, 0.30, 0.20))
    assert result.warnings == ("low_luminance_reference",)
    assert result.image.getpixel((3, 0)) == (100, 100, 100)
    target = np.array(srgb_to_linear((0.50, 0.30, 0.20)))
    reference = srgb_to_linear((120 / 255,) * 3)[0]
    for x, gray in enumerate((60, 120, 180)):
        gain = srgb_to_linear((gray / 255,) * 3)[0] / reference
        expected = tuple(int(c * 255 + 0.5) for c in linear_to_srgb(target * gain))
        assert result.image.getpixel((x, 0)) == expected

    soft = recolor(_gray([[120]]), Image.new("L", (1, 1), 128), (1., 1., 1.)).image.getpixel((0, 0))
    expected = int(255 * linear_to_srgb((reference * (127 / 255) + 128 / 255,) * 3)[0] + .5)
    assert soft == (expected,) * 3


def test_recolor_white_black_highlights_and_saturated_gamut():
    image = _gray(np.array([128] * 64 + [250, 255]).reshape(6, 11))
    full = Image.new("L", image.size, 255)
    white = recolor(image, full, (1., 1., 1.))
    assert not white.warnings and white.image.getextrema() == ((255, 255),) * 3
    black = recolor(image, full, (0., 0., 0.))
    assert black.image.getpixel((0, 0)) == (16, 16, 16)
    assert black.image.getpixel((10, 5))[0] > 16

    red = recolor(image, full, (1., 0., 0.)).image
    assert red.getpixel((0, 0)) == (255, 0, 0)
    r, g, b = red.getpixel((10, 5))
    assert r == 255 and g == b and 180 < g < 255

    smooth = recolor(image, full, (0.95, 0.95, 0.95)).image
    assert smooth.getpixel((0, 0)) == (242, 242, 242)
    assert smooth.getpixel((10, 5))[0] > 242
    _assert_code("empty_mask", recolor, image, Image.new("L", image.size), (1., 1., 1.))


def test_recolor_outside_mask_is_bit_identical():
    pixels = np.random.default_rng(7).integers(0, 256, size=(130, 80, 3), dtype=np.uint8)
    coverage = np.zeros((130, 80), dtype=np.uint8)
    coverage[128, :70] = 255
    result = recolor(Image.fromarray(pixels), Image.fromarray(coverage), (0.1, 0.8, 1.)).image
    np.testing.assert_array_equal(np.asarray(result)[coverage == 0], pixels[coverage == 0])
