"""Saturation + Lightness/Value lock model (pure Python, no Qt imports).

Keeps lightness/value and saturation/chroma anchored in the user's chosen
colour space (HSV, VHSV, HSL, OKLCh, or CIE LCh) while changing hue via the
outer hue ring or hue sliders.  Other colour edits (slice/square drags,
non-hue sliders, eyedropper, history, external sync, slot switch) refresh
the anchor rather than blocking the user.

For wide-gamut perceptual spaces (OKLCh / CIE LCh), the anchor remembers the
un-clamped target (L, C) so sweeping across narrow-gamut hues (e.g. blue or
yellow) maps chroma cleanly to the sRGB boundary without permanently
desaturating the colour when returning to wider-gamut hues.
"""

from __future__ import annotations

import math

from ui import color_conversions as cc
from ui.color_model import Color

SV_LOCK_SPACES: tuple[str, ...] = ("hsv", "vhsv", "hls", "oklch", "lch")
DEFAULT_SV_LOCK_SPACE = "oklch"

SV_LOCK_SPACE_LABELS: dict[str, str] = {
    "hsv": "HSV",
    "vhsv": "VHSV",
    "hls": "HSL",
    "oklch": "OKLCh",
    "lch": "CIE LCh",
}

_HSV_FAMILY = frozenset({"hsv", "vhsv", "hls"})


def normalize_sv_lock_space(raw: object) -> str:
    """Return a valid SV-lock space key, falling back to ``oklch``."""
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key == "hsl":
            return "hls"
        if key in SV_LOCK_SPACES:
            return key
    return DEFAULT_SV_LOCK_SPACE


def extract_sv_components(color: Color, space: str) -> tuple[float, float]:
    """Extract the two non-hue components ``(comp1, comp2)`` from *color*."""
    key = normalize_sv_lock_space(space)
    if key == "hsv":
        return float(color.hsv[1]), float(color.hsv[2])
    if key == "vhsv":
        return float(color.vhsv[1]), float(color.vhsv[2])
    if key == "hls":
        # Color.hls is (h, l, s)
        return float(color.hls[1]), float(color.hls[2])
    if key == "oklch":
        return float(color.oklch[0]), float(color.oklch[1])
    # CIE LCh from CIELAB (L*, C*)
    L, a, b = color.lab
    return float(L), float(math.hypot(a, b))


def convert_hue(hue_deg: float, from_space: str, to_space: str) -> float:
    """Map a hue angle from *from_space* to *to_space* using a chromatic reference.

    HSV, VHSV, and HSL share the same sRGB hue circle.  Cross-space mapping
    to/from OKLCh or CIE LCh projects a vivid reference colour at *hue_deg* so
    the perceived colour family on the ring/slider matches across spaces.
    """
    src = normalize_sv_lock_space(from_space)
    dst = normalize_sv_lock_space(to_space)
    h = float(hue_deg) % 360.0
    if src == dst or (src in _HSV_FAMILY and dst in _HSV_FAMILY):
        return h

    if src in _HSV_FAMILY:
        ref_rgb = cc.hsv_to_rgb(h, 100.0, 100.0)
    elif src == "oklch":
        L_m, C_m, h_m = cc.map_oklch_to_gamut(0.68, 0.22, h)
        ref_rgb = cc.clamp_rgb(*cc.oklch_to_rgb(L_m, C_m, h_m))
    else:  # lch
        L_m, C_m, h_m = cc.map_lch_to_gamut(65.0, 75.0, h)
        ref_rgb = cc.clamp_rgb(*cc.lch_to_rgb(L_m, C_m, h_m))

    if dst in _HSV_FAMILY:
        return float(cc.rgb_to_hsv(*ref_rgb)[0]) % 360.0
    if dst == "oklch":
        return float(cc.rgb_to_oklch(*ref_rgb)[2]) % 360.0
    return float(cc.rgb_to_lch(*ref_rgb)[2]) % 360.0


class SvLockState:
    """Mutable session state for saturation + lightness/value lock."""

    def __init__(self, enabled: bool = False, space: str = DEFAULT_SV_LOCK_SPACE) -> None:
        self.enabled = bool(enabled)
        self.space = normalize_sv_lock_space(space)
        self._anchor: tuple[str, float, float] | None = None

    @property
    def anchor(self) -> tuple[str, float, float] | None:
        return self._anchor

    def set_enabled(self, enabled: bool, current_color: Color | None = None) -> None:
        self.enabled = bool(enabled)
        if self.enabled:
            self.capture(current_color)
        else:
            self._anchor = None

    def set_space(self, space: str, current_color: Color | None = None) -> None:
        normalized = normalize_sv_lock_space(space)
        if normalized == self.space:
            return
        self.space = normalized
        if self.enabled:
            self.capture(current_color)

    def capture(self, color: Color | None) -> None:
        """Record the non-hue anchor from *color* in ``self.space``."""
        if not self.enabled or color is None:
            self._anchor = None
            return
        c1, c2 = extract_sv_components(color, self.space)
        self._anchor = (self.space, c1, c2)

    def apply_hue(
        self,
        hue_deg: float,
        hue_space: str,
        *,
        fallback_color: Color | None = None,
        hue_hsv: float | None = None,
        hue_oklch: float | None = None,
    ) -> Color:
        """Build a new in-gamut Color at *hue_deg* while keeping anchored S/V (or L/C).

        The anchor itself is never overwritten by gamut-clamped output values.
        """
        if self._anchor is None or self._anchor[0] != self.space:
            self.capture(fallback_color)

        target_h = convert_hue(hue_deg, hue_space, self.space)
        if self._anchor is None:
            # No fallback color yet: build a sensible mid-tone in target space.
            c1, c2 = (70.0, 70.0) if self.space in _HSV_FAMILY else (0.65, 0.14) if self.space == "oklch" else (65.0, 45.0)
        else:
            _, c1, c2 = self._anchor

        if self.space in ("hsv", "vhsv"):
            return Color.from_space(
                self.space, (target_h, c1, c2),
                hue_hsv=target_h, hue_oklch=hue_oklch,
            )
        if self.space == "hls":
            return Color.from_space(
                "hls", (target_h, c1, c2),
                hue_hsv=target_h, hue_oklch=hue_oklch,
            )
        if self.space == "oklch":
            return Color.from_space(
                "oklch", (c1, c2, target_h),
                hue_hsv=hue_hsv, hue_oklch=target_h,
            )
        # CIE LCh -> build via Color's native CIELAB space so L* and hue are
        # gamut-mapped with chroma reduction without shifting L*.
        h_rad = math.radians(target_h)
        a_lab = c2 * math.cos(h_rad)
        b_lab = c2 * math.sin(h_rad)
        return Color.from_space(
            "lab", (c1, a_lab, b_lab),
            hue_hsv=hue_hsv, hue_oklch=hue_oklch,
        )
