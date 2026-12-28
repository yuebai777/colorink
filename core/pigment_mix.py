"""Pure spectral Kubelka-Munk pigment mixing and 2D mixing pad rendering.

Uses an 8-band visible reflectance basis with overlapping green/yellow and
green/blue sensitivity so subtractive mixes like yellow + blue produce vivid
green, plus a linear residual term so t=0 and t=1 endpoints match exactly.
Zero Qt / ui imports.
"""

from __future__ import annotations

import numpy as np

# 8 visible wavelength band centers (nm): 420..700
_BANDS = np.linspace(420.0, 700.0, 8, dtype=np.float64)


def _gauss(x: np.ndarray, center: float, sigma: float) -> np.ndarray:
    return np.exp(-0.5 * ((x - center) / sigma) ** 2)


# Basis reflectance spectra for linear R, G, B primaries with realistic
# spectral overlap around ~515-555 nm so yellow (R+G) and blue (G+B overlap)
# both retain green reflectance during Kubelka-Munk K/S mixing.
_BASIS_R = np.array([0.00, 0.00, 0.01, 0.03, 0.14, 0.65, 1.00, 1.00], dtype=np.float64)
_BASIS_G = np.array([0.01, 0.05, 0.28, 0.86, 1.00, 0.72, 0.16, 0.02], dtype=np.float64)
_BASIS_B = np.array([1.00, 1.00, 0.72, 0.26, 0.04, 0.00, 0.00, 0.00], dtype=np.float64)

# Smooth RGB spectral weights summing to 1 across every band so white maps to ones(8).
_BASIS_SUM = _BASIS_R + _BASIS_G + _BASIS_B
_BASIS_MAT = np.stack([_BASIS_R / _BASIS_SUM, _BASIS_G / _BASIS_SUM, _BASIS_B / _BASIS_SUM], axis=0)  # (3, 8)

# Projection matrix M (3, 8) mapping flat spectrum ones(8) -> linear (1, 1, 1).
# Sensor curves slightly emphasize pure channels while remaining exact on white.
_SENSOR_RAW = np.stack(
    [
        _gauss(_BANDS, 625.0, 48.0),
        _gauss(_BANDS, 535.0, 42.0),
        _gauss(_BANDS, 450.0, 42.0),
    ],
    axis=0,
)
_PROJ_MAT = _SENSOR_RAW / _SENSOR_RAW.sum(axis=1, keepdims=True)  # (3, 8)

_R_MIN = 0.002
_R_MAX = 0.998


def _srgb_to_linear_arr(rgb_01: np.ndarray) -> np.ndarray:
    c = np.clip(rgb_01, 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb_arr(lin: np.ndarray) -> np.ndarray:
    c = np.clip(lin, 0.0, 1.0)
    return np.where(c <= 0.0031308, 12.92 * c, 1.055 * np.power(c, 1.0 / 2.4) - 0.055)


def _rgb_lin_to_spectrum_and_residual(c_lin: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Lift linear RGB (..., 3) to reflectance spectrum (..., 8) and residual (..., 3)."""
    spec = np.clip(c_lin @ _BASIS_MAT, _R_MIN, _R_MAX)
    recon = spec @ _PROJ_MAT.T
    residual = c_lin - recon
    return spec, residual


def _reflectance_to_ks(R: np.ndarray) -> np.ndarray:
    Rc = np.clip(R, _R_MIN, _R_MAX)
    return ((1.0 - Rc) ** 2) / (2.0 * Rc)


def _ks_to_reflectance(KS: np.ndarray) -> np.ndarray:
    k = np.maximum(0.0, KS)
    return 1.0 + k - np.sqrt(k * k + 2.0 * k)


def _rgb_lin_to_oklab_arr(lin: np.ndarray) -> np.ndarray:
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    l_ = np.cbrt(np.maximum(0.0, 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b))
    m_ = np.cbrt(np.maximum(0.0, 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b))
    s_ = np.cbrt(np.maximum(0.0, 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b))
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    b_ = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return np.stack([L, a, b_], axis=-1)


def _oklab_to_rgb_lin_arr(lab: np.ndarray) -> np.ndarray:
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l3, m3, s3 = l_ * l_ * l_, m_ * m_ * m_, s_ * s_ * s_
    r = +4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
    g = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
    b_ = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3
    return np.clip(np.stack([r, g, b_], axis=-1), 0.0, 1.0)


def mix_pigment_rgb_float(
    c1: tuple[float, float, float],
    c2: tuple[float, float, float],
    t: float,
) -> tuple[float, float, float]:
    """Mix two 0..255 sRGB colors via subtractive Kubelka-Munk spectral blending."""
    t_c = max(0.0, min(1.0, float(t)))
    if t_c <= 0.0:
        return (
            max(0.0, min(255.0, float(c1[0]))),
            max(0.0, min(255.0, float(c1[1]))),
            max(0.0, min(255.0, float(c1[2]))),
        )
    if t_c >= 1.0:
        return (
            max(0.0, min(255.0, float(c2[0]))),
            max(0.0, min(255.0, float(c2[1]))),
            max(0.0, min(255.0, float(c2[2]))),
        )

    lin1 = _srgb_to_linear_arr(np.array(c1, dtype=np.float64) / 255.0)
    lin2 = _srgb_to_linear_arr(np.array(c2, dtype=np.float64) / 255.0)
    spec1, res1 = _rgb_lin_to_spectrum_and_residual(lin1)
    spec2, res2 = _rgb_lin_to_spectrum_and_residual(lin2)

    ks_mix = (1.0 - t_c) * _reflectance_to_ks(spec1) + t_c * _reflectance_to_ks(spec2)
    r_mix = _ks_to_reflectance(ks_mix)
    lin_mix = np.clip(r_mix @ _PROJ_MAT.T + (1.0 - t_c) * res1 + t_c * res2, 0.0, 1.0)
    out = _linear_to_srgb_arr(lin_mix) * 255.0
    return (float(out[0]), float(out[1]), float(out[2]))


def mix_pigment_four_corners(
    tl: tuple[float, float, float],
    tr: tuple[float, float, float],
    bl: tuple[float, float, float],
    br: tuple[float, float, float],
    u: float,
    v: float,
) -> tuple[float, float, float]:
    """Bilinearly mix four 0..255 sRGB corners in Kubelka-Munk spectral space."""
    uc = max(0.0, min(1.0, float(u)))
    vc = max(0.0, min(1.0, float(v)))
    w_tl = (1.0 - uc) * (1.0 - vc)
    w_tr = uc * (1.0 - vc)
    w_bl = (1.0 - uc) * vc
    w_br = uc * vc

    corners = np.array([tl, tr, bl, br], dtype=np.float64) / 255.0
    lin = _srgb_to_linear_arr(corners)
    specs, residuals = _rgb_lin_to_spectrum_and_residual(lin)
    ks = _reflectance_to_ks(specs)

    weights = np.array([w_tl, w_tr, w_bl, w_br], dtype=np.float64)
    ks_mix = weights @ ks
    r_mix = _ks_to_reflectance(ks_mix)
    res_mix = weights @ residuals
    lin_mix = np.clip(r_mix @ _PROJ_MAT.T + res_mix, 0.0, 1.0)
    out = _linear_to_srgb_arr(lin_mix) * 255.0
    return (float(out[0]), float(out[1]), float(out[2]))


def sample_four_corners(
    corners: tuple[tuple[int, int, int], ...],
    u: float,
    v: float,
    *,
    space: str = "pigment",
    grid_size: int = 0,
) -> tuple[float, float, float]:
    """Sample one color from a 4-corner pad (TL, TR, BL, BR)."""
    uc = max(0.0, min(1.0, float(u)))
    vc = max(0.0, min(1.0, float(v)))
    if grid_size >= 2:
        g = int(grid_size)
        uc = min(g - 1, int(uc * g)) / (g - 1)
        vc = min(g - 1, int(vc * g)) / (g - 1)
    tl, tr, bl, br = corners[0], corners[1], corners[2], corners[3]
    mode = str(space).lower()
    if mode == "pigment":
        return mix_pigment_four_corners(tl, tr, bl, br, uc, vc)
    if mode == "oklab":
        lin = _srgb_to_linear_arr(np.array([tl, tr, bl, br], dtype=np.float64) / 255.0)
        labs = _rgb_lin_to_oklab_arr(lin)
        w = np.array([(1.0 - uc) * (1.0 - vc), uc * (1.0 - vc), (1.0 - uc) * vc, uc * vc])
        out = _linear_to_srgb_arr(_oklab_to_rgb_lin_arr(w @ labs)) * 255.0
        return (float(out[0]), float(out[1]), float(out[2]))
    # sRGB
    w_tl = (1.0 - uc) * (1.0 - vc)
    w_tr = uc * (1.0 - vc)
    w_bl = (1.0 - uc) * vc
    w_br = uc * vc
    return (
        w_tl * tl[0] + w_tr * tr[0] + w_bl * bl[0] + w_br * br[0],
        w_tl * tl[1] + w_tr * tr[1] + w_bl * bl[1] + w_br * br[1],
        w_tl * tl[2] + w_tr * tr[2] + w_bl * bl[2] + w_br * br[2],
    )


def render_mixing_pad_rgb(
    corners: tuple[tuple[int, int, int], ...],
    width: int,
    height: int,
    *,
    space: str = "pigment",
    grid_size: int = 0,
) -> np.ndarray:
    """Vectorized (height, width, 3) uint8 render of a 4-corner mixing pad."""
    w = max(1, int(width))
    h = max(1, int(height))
    xs = np.linspace(0.0, 1.0, w, dtype=np.float64)
    ys = np.linspace(0.0, 1.0, h, dtype=np.float64)
    if grid_size >= 2:
        g = int(grid_size)
        ix = np.minimum(g - 1, np.floor(np.linspace(0.0, float(g), w, endpoint=False)).astype(np.int32))
        iy = np.minimum(g - 1, np.floor(np.linspace(0.0, float(g), h, endpoint=False)).astype(np.int32))
        xs = ix.astype(np.float64) / (g - 1)
        ys = iy.astype(np.float64) / (g - 1)

    u = xs[None, :]  # (1, W)
    v = ys[:, None]  # (H, 1)
    w_tl = (1.0 - u) * (1.0 - v)
    w_tr = u * (1.0 - v)
    w_bl = (1.0 - u) * v
    w_br = u * v
    weights = np.stack([w_tl, w_tr, w_bl, w_br], axis=-1)  # (H, W, 4)

    arr_corners = np.array(corners[:4], dtype=np.float64)
    mode = str(space).lower()
    if mode == "pigment":
        lin = _srgb_to_linear_arr(arr_corners / 255.0)
        specs, residuals = _rgb_lin_to_spectrum_and_residual(lin)
        ks = _reflectance_to_ks(specs)
        ks_mix = weights @ ks  # (H, W, 8)
        r_mix = _ks_to_reflectance(ks_mix)
        res_mix = weights @ residuals  # (H, W, 3)
        lin_mix = np.clip(r_mix @ _PROJ_MAT.T + res_mix, 0.0, 1.0)
        out = _linear_to_srgb_arr(lin_mix) * 255.0
    elif mode == "oklab":
        lin = _srgb_to_linear_arr(arr_corners / 255.0)
        labs = _rgb_lin_to_oklab_arr(lin)
        lab_mix = weights @ labs
        out = _linear_to_srgb_arr(_oklab_to_rgb_lin_arr(lab_mix)) * 255.0
    else:
        out = np.clip(weights @ arr_corners, 0.0, 255.0)

    return np.ascontiguousarray(np.clip(np.rint(out), 0, 255).astype(np.uint8))
