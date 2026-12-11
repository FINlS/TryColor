from collections.abc import Iterable, Mapping
from colorsys import hsv_to_rgb, rgb_to_hsv
from dataclasses import dataclass
from math import cbrt, copysign, floor, isfinite
from numbers import Real
import re
from typing import Literal, TypeAlias

Triplet: TypeAlias = tuple[float, float, float]
ColorSpace: TypeAlias = Literal["hex", "srgb", "hsv", "xyz", "lab"]

DIGITAL_PROFILE = "digital_srgb_d65_2"
_D65_X, _D65_Y = 0.3127, 0.3290
D65_WHITE: Triplet = (_D65_X / _D65_Y, 1.0, (1 - _D65_X - _D65_Y) / _D65_Y)

# CSS Color 4 reference matrices for relative XYZ under D65.
_RGB_TO_XYZ = (
    (506752 / 1228815, 87881 / 245763, 12673 / 70218),
    (87098 / 409605, 175762 / 245763, 12673 / 175545),
    (7918 / 409605, 87881 / 737289, 1001167 / 1053270),
)
_XYZ_TO_RGB = (
    (12831 / 3959, -329 / 214, -1974 / 3959),
    (-851781 / 878810, 1648619 / 878810, 36519 / 878810),
    (705 / 12673, -2585 / 12673, 705 / 667),
)
_LAB_DELTA = 6 / 29
_GAMUT_EPS = 1e-12


@dataclass(frozen=True, slots=True)
class DigitalColor:
    requested_space: ColorSpace
    requested_value: str | Triplet
    srgb: Triplet
    xyz: Triplet
    effective_lab: Triplet
    in_srgb_gamut: bool
    profile: str = DIGITAL_PROFILE

    @property
    def hex(self) -> str:
        return srgb_to_hex(self.srgb)


def _triplet(value: object) -> Triplet:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes, Mapping)):
        raise ValueError("Expected exactly three real color components")
    try:
        r, g, b = value
    except (TypeError, ValueError):
        raise ValueError("Expected exactly three real color components") from None
    values = (r, g, b)
    if not all(isinstance(x, Real) and not isinstance(x, bool) for x in values):
        raise ValueError("Color components must be real numbers")
    try:
        result = (float(r), float(g), float(b))
    except OverflowError:
        raise ValueError("Color components must be finite") from None
    if not all(map(isfinite, result)):
        raise ValueError("Color components must be finite")
    return result


def _within(value: Triplet, low: Triplet, high: Triplet) -> Triplet:
    if not all(a <= x <= b for x, a, b in zip(value, low, high, strict=True)):
        raise ValueError(f"Color components must be within {low} and {high}")
    return value


def _srgb(value: object) -> Triplet:
    return _within(_triplet(value), (0, 0, 0), (1, 1, 1))


def hex_to_srgb(value: str) -> Triplet:
    if not isinstance(value, str) or re.fullmatch(r"#[0-9A-Fa-f]{6}", value) is None:
        raise ValueError("Expected HEX in #RRGGBB format")
    return (int(value[1:3], 16) / 255, int(value[3:5], 16) / 255, int(value[5:7], 16) / 255)


def srgb_to_hex(value: Triplet) -> str:
    return "#" + "".join(f"{floor(channel * 255 + 0.5):02X}" for channel in _srgb(value))


def hsv_to_srgb(value: Triplet) -> Triplet:
    h, s, v = _within(_triplet(value), (0, 0, 0), (360, 1, 1))
    if h == 360:
        raise ValueError("HSV hue must be less than 360 degrees")
    return hsv_to_rgb(h / 360, s, v)


def srgb_to_hsv(value: Triplet) -> Triplet:
    h, s, v = rgb_to_hsv(*_srgb(value))
    return ((h * 360) % 360, s, v)


def srgb_to_linear(value: Triplet) -> Triplet:
    """Decode sRGB using an odd extension for out-of-gamut channels."""
    def decode(x: float) -> float:
        magnitude = abs(x)
        if magnitude <= 0.04045:
            return x / 12.92
        return copysign(((magnitude + 0.055) / 1.055) ** 2.4, x)

    r, g, b = _triplet(value)
    return (decode(r), decode(g), decode(b))


def linear_to_srgb(value: Triplet) -> Triplet:
    """Encode linear sRGB without clipping out-of-gamut channels."""
    def encode(x: float) -> float:
        magnitude = abs(x)
        if magnitude <= 0.0031308:
            return 12.92 * x
        return copysign(1.055 * magnitude ** (1 / 2.4) - 0.055, x)

    r, g, b = _triplet(value)
    return (encode(r), encode(g), encode(b))


def _transform(rows: tuple[Triplet, Triplet, Triplet], value: Triplet) -> Triplet:
    r, g, b = value
    first, second, third = (x * r + y * g + z * b for x, y, z in rows)
    return (first, second, third)


def linear_to_xyz(value: Triplet) -> Triplet:
    return _transform(_RGB_TO_XYZ, _triplet(value))


def xyz_to_linear(value: Triplet) -> Triplet:
    return _transform(_XYZ_TO_RGB, _triplet(value))


def srgb_to_xyz(value: Triplet) -> Triplet:
    return linear_to_xyz(srgb_to_linear(value))


def xyz_to_srgb(value: Triplet) -> Triplet:
    return linear_to_srgb(xyz_to_linear(value))


def _white(white_xyz: Triplet) -> Triplet:
    white = _triplet(white_xyz)
    if min(white) <= 0:
        raise ValueError("White point components must be positive")
    return white


def xyz_to_lab(value: Triplet, *, white_xyz: Triplet) -> Triplet:
    def f(t: float) -> float:
        return cbrt(t) if t > _LAB_DELTA**3 else t / (3 * _LAB_DELTA**2) + 4 / 29

    x, y, z = (f(n / w) for n, w in zip(_triplet(value), _white(white_xyz), strict=True))
    return (116 * y - 16, 500 * (x - y), 200 * (y - z))


def lab_to_xyz(value: Triplet, *, white_xyz: Triplet) -> Triplet:
    def inverse_f(t: float) -> float:
        return t**3 if t > _LAB_DELTA else 3 * _LAB_DELTA**2 * (t - 4 / 29)

    lightness, a, b = _triplet(value)
    y = (lightness + 16) / 116
    x, z = y + a / 500, y - b / 200
    wx, wy, wz = _white(white_xyz)
    return (wx * inverse_f(x), wy * inverse_f(y), wz * inverse_f(z))


def _in_gamut(linear: Triplet, tolerance: float = 0.0) -> bool:
    return all(-tolerance <= x <= 1 + tolerance for x in linear)


def _map_chroma(lab: Triplet) -> Triplet:
    lightness, a, b = lab
    if lightness == 0 or lightness == 100:
        return (lightness, 0, 0)

    low, high = 0.0, 1.0
    for _ in range(42):
        middle = (low + high) / 2
        candidate = (lightness, a * middle, b * middle)
        if _in_gamut(xyz_to_linear(lab_to_xyz(candidate, white_xyz=D65_WHITE))):
            low = middle
        else:
            high = middle
    return (lightness, a * low, b * low)


def resolve_color(
    space: ColorSpace, value: str | Triplet, *, profile: str | None = None
) -> DigitalColor:
    """Validate the MVP input contract and resolve its displayable sRGB color."""
    if profile != DIGITAL_PROFILE and (profile is not None or space in ("xyz", "lab")):
        raise ValueError(f"Expected digital profile {DIGITAL_PROFILE}")

    if space == "hex":
        if not isinstance(value, str):
            raise ValueError("Expected HEX in #RRGGBB format")
        srgb = hex_to_srgb(value)
        requested = value
    else:
        requested = _triplet(value)
        if space == "srgb":
            srgb = _srgb(requested)
        elif space == "hsv":
            srgb = hsv_to_srgb(requested)
        elif space not in ("lab", "xyz"):
            raise ValueError("Unsupported color space")

    if space not in ("lab", "xyz"):
        xyz = srgb_to_xyz(srgb)
        lab = xyz_to_lab(xyz, white_xyz=D65_WHITE)
        return DigitalColor(space, requested, srgb, xyz, lab, True)

    if space == "xyz":
        xyz = _within(requested, (0, 0, 0), (2, 1, 2))
        lab = xyz_to_lab(xyz, white_xyz=D65_WHITE)
    else:
        lab = _within(requested, (0, -200, -200), (100, 200, 200))
        xyz = lab_to_xyz(lab, white_xyz=D65_WHITE)

    linear = xyz_to_linear(xyz)
    in_gamut = _in_gamut(linear, _GAMUT_EPS)
    if not in_gamut:
        lab = _map_chroma(lab)
        xyz = lab_to_xyz(lab, white_xyz=D65_WHITE)
        linear = xyz_to_linear(xyz)
    # Gamut mapping above handles real excursions; remove floating-point noise only.
    r, g, b = linear_to_srgb(linear)
    srgb = (min(1.0, max(0.0, r)), min(1.0, max(0.0, g)), min(1.0, max(0.0, b)))
    return DigitalColor(space, requested, srgb, xyz, lab, in_gamut)
