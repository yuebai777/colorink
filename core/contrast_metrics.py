"""Pure WCAG 2.1 and APCA contrast metrics (zero Qt / ui imports)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ContrastReport:
    """Combined WCAG 2.1 and APCA contrast evaluation for a color pair."""

    wcag_ratio: float
    wcag_grade: str
    apca_lc: float
    fg_rgb: tuple[int, int, int]
    bg_rgb: tuple[int, int, int]


def _clamp_rgb_tuple(rgb: tuple[float, float, float]) -> tuple[int, int, int]:
    return (
        max(0, min(255, round(rgb[0]))),
        max(0, min(255, round(rgb[1]))),
        max(0, min(255, round(rgb[2]))),
    )


def _srgb_channel_to_linear(c_255: float) -> float:
    c = max(0.0, min(1.0, float(c_255) / 255.0))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[float, float, float]) -> float:
    """WCAG 2.1 relative luminance in [0.0, 1.0]."""
    rl = _srgb_channel_to_linear(rgb[0])
    gl = _srgb_channel_to_linear(rgb[1])
    bl = _srgb_channel_to_linear(rgb[2])
    return 0.2126 * rl + 0.7152 * gl + 0.0722 * bl


def wcag_contrast_ratio(
    fg_rgb: tuple[float, float, float],
    bg_rgb: tuple[float, float, float],
) -> float:
    """WCAG 2.1 symmetric contrast ratio in [1.0, 21.0]."""
    l1 = relative_luminance(fg_rgb)
    l2 = relative_luminance(bg_rgb)
    hi = max(l1, l2)
    lo = min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def wcag_grade(ratio: float) -> str:
    """Return AAA / AA / AA-L / Fail grade for a WCAG 2.1 contrast ratio."""
    if ratio >= 7.0:
        return "AAA"
    if ratio >= 4.5:
        return "AA"
    if ratio >= 3.0:
        return "AA-L"
    return "Fail"


def _apca_luminance(rgb: tuple[float, float, float]) -> float:
    r = (max(0.0, min(255.0, float(rgb[0]))) / 255.0) ** 2.4
    g = (max(0.0, min(255.0, float(rgb[1]))) / 255.0) ** 2.4
    b = (max(0.0, min(255.0, float(rgb[2]))) / 255.0) ** 2.4
    return 0.2126729 * r + 0.7151522 * g + 0.0721750 * b


def apca_contrast(
    text_rgb: tuple[float, float, float],
    bg_rgb: tuple[float, float, float],
) -> float:
    """APCA W3 0.0.98G-4g signed lightness contrast (Lc)."""
    y_txt = _apca_luminance(text_rgb)
    y_bg = _apca_luminance(bg_rgb)

    blk_thrs = 0.022
    blk_clmp = 1.414
    if y_txt < blk_thrs:
        y_txt += (blk_thrs - y_txt) ** blk_clmp
    if y_bg < blk_thrs:
        y_bg += (blk_thrs - y_bg) ** blk_clmp

    if abs(y_bg - y_txt) < 0.0005:
        return 0.0

    scale = 1.14
    lo_clip = 0.1
    lo_offset = 0.027

    if y_bg > y_txt:
        sapc = ((y_bg ** 0.56) - (y_txt ** 0.57)) * scale
        out = 0.0 if sapc < lo_clip else sapc - lo_offset
    else:
        sapc = ((y_bg ** 0.65) - (y_txt ** 0.62)) * scale
        out = 0.0 if sapc > -lo_clip else sapc + lo_offset

    lc = out * 100.0
    return 0.0 if lc == 0.0 else lc


def evaluate_contrast(
    fg_rgb: tuple[float, float, float],
    bg_rgb: tuple[float, float, float],
) -> ContrastReport:
    """Evaluate both WCAG 2.1 and APCA contrast metrics for *fg_rgb* on *bg_rgb*."""
    fg = _clamp_rgb_tuple(fg_rgb)
    bg = _clamp_rgb_tuple(bg_rgb)
    ratio = wcag_contrast_ratio(fg, bg)
    return ContrastReport(
        wcag_ratio=ratio,
        wcag_grade=wcag_grade(ratio),
        apca_lc=apca_contrast(fg, bg),
        fg_rgb=fg,
        bg_rgb=bg,
    )
