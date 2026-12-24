"""Pure OKLCh shading / hue-shift ramp generator (zero Qt / ui imports)."""

from __future__ import annotations

import math
from dataclasses import dataclass

SHADING_PRESETS: tuple[str, ...] = ("warm_light", "cool_light", "neutral", "custom")
VALID_SHADING_STEPS: tuple[int, ...] = (5, 7, 9)


@dataclass(frozen=True, slots=True)
class ShadingStep:
    """One color step in an OKLCh shading ramp."""

    rgb: tuple[int, int, int]
    oklch: tuple[float, float, float]
    offset: float
    is_anchor: bool


def _srgb_decode(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _srgb_encode(c: float) -> float:
    if c <= 0.0:
        return 0.0
    if c >= 1.0:
        return 1.0
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def _cbrt(x: float) -> float:
    return math.copysign(abs(x) ** (1.0 / 3.0), x) if x != 0.0 else 0.0


def rgb_to_oklab(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Convert 0..255 sRGB to OKLab (L in 0..1, a/b roughly -0.4..0.4)."""
    rl = _srgb_decode(max(0.0, min(1.0, r / 255.0)))
    gl = _srgb_decode(max(0.0, min(1.0, g / 255.0)))
    bl = _srgb_decode(max(0.0, min(1.0, b / 255.0)))

    l_ = 0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl
    m_ = 0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl
    s_ = 0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl

    l_c = _cbrt(l_)
    m_c = _cbrt(m_)
    s_c = _cbrt(s_)

    L = 0.2104542553 * l_c + 0.7936177850 * m_c - 0.0040720468 * s_c
    a = 1.9779984951 * l_c - 2.4285922050 * m_c + 0.4505937099 * s_c
    b_ = 0.0259040371 * l_c + 0.7827717662 * m_c - 0.8086757660 * s_c
    return (L, a, b_)


def _oklab_to_linear(L: float, a: float, b: float) -> tuple[float, float, float]:
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b

    l3 = l_ * l_ * l_
    m3 = m_ * m_ * m_
    s3 = s_ * s_ * s_

    rl = +4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
    gl = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
    bl = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3
    return (rl, gl, bl)


def rgb_to_oklch(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Convert 0..255 sRGB to OKLCh (L in 0..1, C >= 0, h in 0..360)."""
    L, a, b_ = rgb_to_oklab(r, g, b)
    C = math.hypot(a, b_)
    h = (math.degrees(math.atan2(b_, a)) + 360.0) % 360.0 if C > 1e-6 else 0.0
    return (L, C, h)


def map_oklch_to_gamut(L: float, C: float, h: float) -> tuple[float, float, float]:
    """Map OKLCh (L, C, h) into in-gamut 0..255 sRGB via chroma binary search."""
    L = max(0.0, min(1.0, float(L)))
    C = max(0.0, float(C))
    if L <= 0.0:
        return (0.0, 0.0, 0.0)
    if L >= 1.0:
        return (255.0, 255.0, 255.0)

    rad = math.radians(h)
    cos_h = math.cos(rad)
    sin_h = math.sin(rad)

    def _in_gamut(chroma: float) -> bool:
        rl, gl, bl = _oklab_to_linear(L, chroma * cos_h, chroma * sin_h)
        eps = 1e-4
        return (-eps <= rl <= 1.0 + eps) and (-eps <= gl <= 1.0 + eps) and (-eps <= bl <= 1.0 + eps)

    if _in_gamut(C):
        rl, gl, bl = _oklab_to_linear(L, C * cos_h, C * sin_h)
    else:
        lo = 0.0
        hi = C
        for _ in range(14):
            mid = 0.5 * (lo + hi)
            if _in_gamut(mid):
                lo = mid
            else:
                hi = mid
        rl, gl, bl = _oklab_to_linear(L, lo * cos_h, lo * sin_h)

    return (
        _srgb_encode(rl) * 255.0,
        _srgb_encode(gl) * 255.0,
        _srgb_encode(bl) * 255.0,
    )


def _shortest_arc(src_deg: float, dst_deg: float) -> float:
    return ((dst_deg - src_deg + 180.0) % 360.0) - 180.0


def _sanitize_steps(steps: int) -> int:
    try:
        val = int(steps)
    except (TypeError, ValueError):
        return 7
    if val in VALID_SHADING_STEPS:
        return val
    return min(VALID_SHADING_STEPS, key=lambda s: abs(s - val))


def _shift_hue(h0: float, t: float, preset: str, hue_shift_deg: float) -> float:
    if preset == "neutral" or t == 0.0:
        return h0
    if preset == "custom":
        return (h0 + t * hue_shift_deg) % 360.0
    mag = abs(hue_shift_deg)
    if preset == "warm_light":
        target = 85.0 if t > 0.0 else 265.0
    else:  # cool_light
        target = 240.0 if t > 0.0 else 30.0
    arc = _shortest_arc(h0, target)
    step = math.copysign(min(abs(arc), mag), arc) * abs(t)
    return (h0 + step) % 360.0


def generate_shading_ramp(
    rgb: tuple[float, float, float],
    *,
    steps: int = 7,
    preset: str = "warm_light",
    hue_shift_deg: float = 28.0,
    lightness_span: float = 0.36,
    chroma_curve: float = 0.15,
) -> list[ShadingStep]:
    """Generate a shadow-to-highlight OKLCh ramp anchored at *rgb*."""
    n = _sanitize_steps(steps)
    norm_preset = str(preset).lower() if isinstance(preset, str) else "warm_light"
    if norm_preset not in SHADING_PRESETS:
        norm_preset = "warm_light"
    shift = max(-90.0, min(90.0, float(hue_shift_deg)))
    span = max(0.12, min(0.55, float(lightness_span)))
    curve = max(0.0, min(0.4, float(chroma_curve)))

    anchor_rgb = (
        max(0, min(255, round(rgb[0]))),
        max(0, min(255, round(rgb[1]))),
        max(0, min(255, round(rgb[2]))),
    )
    L0, C0, h0 = rgb_to_oklch(*anchor_rgb)
    achromatic = C0 < 0.008
    hi_span = min(span, max(0.02, 0.97 - L0)) if L0 < 0.97 else 0.0
    lo_span = min(span, max(0.02, L0 - 0.05)) if L0 > 0.05 else 0.0

    mid = n // 2
    ramp: list[ShadingStep] = []
    for i in range(n):
        t = (i - mid) / mid
        if i == mid:
            ramp.append(
                ShadingStep(
                    rgb=anchor_rgb,
                    oklch=(L0, C0, h0),
                    offset=0.0,
                    is_anchor=True,
                )
            )
            continue

        L_i = max(0.0, min(1.0, L0 + t * (hi_span if t > 0.0 else lo_span)))
        h_i = h0 if achromatic else _shift_hue(h0, t, norm_preset, shift)
        if achromatic:
            C_i = 0.0
        else:
            C_i = max(0.0, C0 * (1.0 + curve * (1.0 - t * t) - 0.25 * (t * t)))

        rf, gf, bf = map_oklch_to_gamut(L_i, C_i, h_i)
        out_rgb = (
            max(0, min(255, round(rf))),
            max(0, min(255, round(gf))),
            max(0, min(255, round(bf))),
        )
        ramp.append(
            ShadingStep(
                rgb=out_rgb,
                oklch=rgb_to_oklch(*out_rgb),
                offset=t,
                is_anchor=False,
            )
        )
    return ramp
