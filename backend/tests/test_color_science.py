from pathlib import Path

import numpy as np
import pytest

from app.color_science.conversion import (
    D65_WHITE,
    DIGITAL_PROFILE,
    hex_to_srgb,
    hsv_to_srgb,
    lab_to_xyz,
    linear_to_srgb,
    resolve_color,
    srgb_to_hex,
    srgb_to_hsv,
    srgb_to_linear,
    srgb_to_xyz,
    xyz_to_lab,
    xyz_to_linear,
    xyz_to_srgb,
)
from app.color_science.difference import delta_e00, delta_e76

SHARMA_PAIRS = np.loadtxt(Path(__file__).with_name("data") / "ciede2000_sharma.txt")


@pytest.mark.parametrize("row", range(34))
def test_ciede2000_against_sharma_table_in_both_directions(row):
    first, second, expected = SHARMA_PAIRS[row, :3], SHARMA_PAIRS[row, 3:6], SHARMA_PAIRS[row, 6]
    measured = delta_e00(first, second)
    assert measured == pytest.approx(expected, abs=5e-5, rel=0)
    assert delta_e00(second, first) == pytest.approx(measured, abs=1e-12, rel=0)


def test_batch_distances_and_broadcasting():
    first, second = SHARMA_PAIRS[:, :3], SHARMA_PAIRS[:, 3:6]
    np.testing.assert_allclose(delta_e00(first, second), SHARMA_PAIRS[:, 6], atol=5e-5, rtol=0)
    np.testing.assert_array_equal(delta_e00(first, first), np.zeros(34))
    assert delta_e00((50, 0, 0), (50, 0, 0)) == 0
    assert delta_e76((50, 0, 0), (50, 3, 4)) == 5
    np.testing.assert_allclose(delta_e76((50, 0, 0), [(50, 0, 0), (50, 3, 4)]), [0, 5])
    matrix = delta_e00(first[:2, None, :], second[None, :3, :])
    assert matrix.shape == (2, 3)
    assert matrix[1, 2] == pytest.approx(delta_e00(first[1], second[2]))


@pytest.mark.parametrize("fn", [delta_e00, delta_e76])
@pytest.mark.parametrize("bad", [(0, 0), (0, "0", 0), (0, None, 0), (0, np.nan, 0), (0, 0, np.inf), (1j, 0, 0)])
def test_invalid_delta_e_inputs(fn, bad):
    with pytest.raises(ValueError):
        fn((50, 0, 0), bad)


@pytest.mark.parametrize(
    "rgb,xyz,lab",
    [
        ((0, 0, 0), (0, 0, 0), (0, 0, 0)),
        ((1, 1, 1), (0.9504559270516716, 1, 1.0890577507598784), (100, 0, 0)),
        ((1, 0, 0), (0.4123907992659595, 0.2126390058715104, 0.01933081871559185), (53.23711560, 80.09011352, 67.20326351)),
        ((0, 1, 0), (0.35758433938387796, 0.7151686787677559, 0.11919477979462599), (87.73551911, -86.18159689, 83.18662027)),
        ((0, 0, 1), (0.1804807884018343, 0.07219231536073371, 0.9505321522496607), (32.30087290, 79.19527031, -107.85546554)),
    ],
)
def test_w3c_d65_reference_primaries_and_neutrals(rgb, xyz, lab):
    assert srgb_to_xyz(rgb) == pytest.approx(xyz, abs=1e-14)
    assert xyz_to_srgb(xyz) == pytest.approx(rgb, abs=1e-14)
    assert xyz_to_lab(xyz, white_xyz=D65_WHITE) == pytest.approx(lab, abs=2e-8)
    assert resolve_color("xyz", xyz, profile=DIGITAL_PROFILE).in_srgb_gamut


def test_w3c_transfer_functions_and_no_hidden_clip():
    assert srgb_to_linear((0.04045, 0.5, -0.5)) == pytest.approx(
        (0.0031308049535603713, 0.21404114048223255, -0.21404114048223255), abs=1e-15
    )
    assert linear_to_srgb((0.0031308, 0.18, -0.18)) == pytest.approx(
        (0.040449936, 0.46135612950044164, -0.46135612950044164), abs=1e-15
    )
    outside = (1.13, -0.08, 0.43)
    assert xyz_to_srgb(srgb_to_xyz(outside)) == pytest.approx(outside, abs=1e-12)


def test_lab_uses_explicit_white_and_round_trips_below_knee():
    d50 = (0.9643, 1.0, 0.8251)
    assert xyz_to_lab(d50, white_xyz=d50) == pytest.approx((100, 0, 0))
    assert xyz_to_lab(d50, white_xyz=D65_WHITE)[2] > 10
    near_black = (0.001, 0.002, 0.003)
    for white in (d50, D65_WHITE):
        lab = xyz_to_lab(near_black, white_xyz=white)
        assert lab_to_xyz(lab, white_xyz=white) == pytest.approx(near_black, abs=1e-15)
    with pytest.raises(ValueError, match="positive"):
        xyz_to_lab(near_black, white_xyz=(1, 0, 1))


def test_round_trip_does_not_require_hex_quantization():
    rng = np.random.default_rng(1234)
    for rgb in rng.random((100, 3)):
        direct = resolve_color("srgb", rgb)
        xyz_value = resolve_color("xyz", direct.xyz, profile=DIGITAL_PROFILE)
        lab_value = resolve_color("lab", direct.effective_lab, profile=DIGITAL_PROFILE)
        assert xyz_value.in_srgb_gamut and lab_value.in_srgb_gamut
        assert xyz_value.srgb == pytest.approx(rgb, abs=1e-12)
        assert lab_value.srgb == pytest.approx(rgb, abs=1e-12)
        assert hsv_to_srgb(srgb_to_hsv(rgb)) == pytest.approx(rgb, abs=1e-12)
    color = resolve_color("srgb", (0.001, 0.5, 0.999))
    assert color.srgb == (0.001, 0.5, 0.999)
    assert color.hex == "#0080FF"
    assert hex_to_srgb(color.hex) != color.srgb


def test_hex_and_hsv_conventions():
    assert srgb_to_hex(hex_to_srgb("#aBcD01")) == "#ABCD01"
    assert srgb_to_hsv((0.4, 0.4, 0.4)) == (0, 0, 0.4)
    assert hsv_to_srgb((240, 1, 1)) == (0, 0, 1)


@pytest.mark.parametrize("space,requested", [("lab", (60, 130, 90)), ("xyz", (0.5, 0.25, 0.01))])
def test_gamut_mapping_preserves_lightness_and_hue_and_hits_boundary(space, requested):
    color = resolve_color(space, requested, profile=DIGITAL_PROFILE)
    assert not color.in_srgb_gamut
    assert color.requested_space == space and color.requested_value == requested
    original_lab = requested if space == "lab" else xyz_to_lab(requested, white_xyz=D65_WHITE)
    l, a, b = color.effective_lab
    assert l == pytest.approx(original_lab[0], abs=1e-12)
    assert a / original_lab[1] == pytest.approx(b / original_lab[2], abs=1e-12)
    assert 0 < a / original_lab[1] < 1
    assert all(0 <= channel <= 1 for channel in color.srgb)
    linear = xyz_to_linear(color.xyz)
    assert min(min(linear), 1 - max(linear)) == pytest.approx(0, abs=2e-11)
    beyond = (l, a * 1.000001, b * 1.000001)
    assert not resolve_color("lab", beyond, profile=DIGITAL_PROFILE).in_srgb_gamut
    assert srgb_to_xyz(color.srgb) == pytest.approx(color.xyz, abs=1e-12)


@pytest.mark.parametrize("lightness,hex_value", [(0, "#000000"), (100, "#FFFFFF")])
def test_gamut_mapping_at_lightness_endpoints(lightness, hex_value):
    color = resolve_color("lab", (lightness, 25, 25), profile=DIGITAL_PROFILE)
    assert not color.in_srgb_gamut
    assert color.effective_lab == (lightness, 0, 0)
    assert color.hex == hex_value


@pytest.mark.parametrize(
    "space,value,profile",
    [
        ("hex", "#FF0055FF", None), ("hex", "#FFF", None), ("hex", "ffffff", None),
        ("srgb", (0, 1, 1.1), None), ("srgb", (0, 0, np.nan), None),
        ("srgb", (0, 0, np.inf), None), ("srgb", (0, True, 1), None),
        ("srgb", (0, "0", 1), None), ("srgb", (0, 1), None),
        ("hsv", (360, 1, 1), None), ("hsv", (-1, 1, 1), None),
        ("hsv", (0, 1.1, 1), None), ("hsv", (0, 1, -0.1), None),
        ("xyz", (0.5, 1.1, 1), DIGITAL_PROFILE), ("xyz", (2.1, 1, 1), DIGITAL_PROFILE),
        ("xyz", (0.5, 0.5, -0.1), DIGITAL_PROFILE), ("xyz", D65_WHITE, None),
        ("lab", (101, 0, 0), DIGITAL_PROFILE), ("lab", (40, -201, 0), DIGITAL_PROFILE),
        ("lab", (40, 0, 201), DIGITAL_PROFILE), ("lab", (40, 0, 0), "css_lab_d50"),
    ],
)
def test_resolve_color_rejects_invalid_fields(space, value, profile):
    with pytest.raises(ValueError):
        resolve_color(space, value, profile=profile)
