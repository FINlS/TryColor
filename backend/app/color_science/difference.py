import numpy as np
from numpy.typing import ArrayLike, NDArray


def _lab(values: ArrayLike) -> NDArray[np.float64]:
    data = np.asarray(values)
    if data.ndim == 0 or data.shape[-1] != 3 or data.dtype.kind not in "iuf":
        raise ValueError("Expected real Lab triples with shape (..., 3)")
    lab = data.astype(np.float64, copy=False)
    if not np.isfinite(lab).all():
        raise ValueError("Lab components must be finite")
    return lab


def delta_e76(reference: ArrayLike, sample: ArrayLike) -> np.float64 | NDArray[np.float64]:
    """Euclidean distance between comparable Lab triples; broadcasts over pairs."""
    return np.linalg.norm(_lab(reference) - _lab(sample), axis=-1)


def delta_e00(reference: ArrayLike, sample: ArrayLike) -> np.float64 | NDArray[np.float64]:
    """CIEDE2000 with all parametric factors set to 1; broadcasts over pairs."""
    l1, a1, b1 = np.moveaxis(_lab(reference), -1, 0)
    l2, a2, b2 = np.moveaxis(_lab(sample), -1, 0)

    c_mean = (np.hypot(a1, b1) + np.hypot(a2, b2)) / 2
    g = 0.5 * (1 - _chroma_factor(c_mean))
    a1p, a2p = (1 + g) * a1, (1 + g) * a2
    c1p, c2p = np.hypot(a1p, b1), np.hypot(a2p, b2)
    h1p = np.where(c1p == 0, 0, np.degrees(np.arctan2(b1, a1p)) % 360)
    h2p = np.where(c2p == 0, 0, np.degrees(np.arctan2(b2, a2p)) % 360)

    # At exactly 180 degrees take the unwrapped branch despite roundoff in atan2.
    h_diff = h2p - h1p
    opposite = np.abs(h_diff) > 180 + 1e-12
    achromatic = (c1p == 0) | (c2p == 0)
    dh = np.where(achromatic, 0, np.where(opposite, h_diff - np.sign(h_diff) * 360, h_diff))
    d_h = 2 * np.sqrt(c1p * c2p) * np.sin(np.radians(dh / 2))

    l_mean = (l1 + l2) / 2
    c_mean_p = (c1p + c2p) / 2
    h_sum = h1p + h2p
    h_mean = np.where(
        achromatic,
        h_sum,
        (h_sum + np.where(opposite, np.where(h_sum < 360, 360.0, -360.0), 0)) / 2,
    )
    t = (
        1
        - 0.17 * np.cos(np.radians(h_mean - 30))
        + 0.24 * np.cos(np.radians(2 * h_mean))
        + 0.32 * np.cos(np.radians(3 * h_mean + 6))
        - 0.20 * np.cos(np.radians(4 * h_mean - 63))
    )
    l_offset_sq = (l_mean - 50) ** 2
    s_l = 1 + 0.015 * l_offset_sq / np.sqrt(20 + l_offset_sq)
    s_c = 1 + 0.045 * c_mean_p
    s_h = 1 + 0.015 * c_mean_p * t
    theta = 30 * np.exp(-((h_mean - 275) / 25) ** 2)
    r_t = -2 * _chroma_factor(c_mean_p) * np.sin(np.radians(2 * theta))

    dl_scaled, dc_scaled, dh_scaled = (l2 - l1) / s_l, (c2p - c1p) / s_c, d_h / s_h
    return np.sqrt(dl_scaled**2 + dc_scaled**2 + dh_scaled**2 + r_t * dc_scaled * dh_scaled)


def _chroma_factor(chroma: np.float64 | NDArray[np.float64]) -> np.float64 | NDArray[np.float64]:
    c7 = chroma**7
    return np.sqrt(c7 / (c7 + 25.0**7))
