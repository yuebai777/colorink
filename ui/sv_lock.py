"""Luminance / Saturation lock model (pure Python, no Qt imports).

Provides a unified, space-agnostic lock engine that works identically across
every colour wheel mode, every slider group (RGB / HSV / VHSV / HSL / LAB /
OKLab / OKLCh), and the 2D LAB/OKLab plane:

* **Hue edits** (outer hue ring in any wheel mode, or H/h sliders in HSV,
  VHSV, HSL, OKLCh): keep BOTH lightness/value AND anchored saturation/chroma
  locked in ``self.space``.  For wide-gamut perceptual spaces (OKLCh / CIE
  LCh), the anchor remembers the un-clamped target ``(L, C)`` so sweeping
  across narrow-gamut hues (e.g. blue or yellow) reduces chroma cleanly to
  the sRGB boundary without shifting lightness or permanently desaturating
  the colour when returning to wider-gamut hues.
* **Saturation / chroma edits** (``S_hsv``, ``S_vhsv``, ``S_hsl``,
  ``C_oklch``): keep lightness/value strictly locked in ``self.space`` while
  solving along the constant-lightness ray for the requested saturation or
  chroma, updating only the chroma/saturation half of the anchor.
* **Chromaticity plane edits** (``a_lab``, ``b_lab``, ``a_oklab``,
  ``b_oklab``, ``LabSquare``): keep lightness/value strictly locked in
  ``self.space`` while adopting the candidate colour's hue and chroma,
  updating only the chroma/saturation half of the anchor.
* **Explicit lightness edits** (``V_hsv``, ``V_vhsv``, ``L_hsl``, ``L_lab``,
  ``L_oklab``, ``L_oklch``, ``LabSlider``) and **free edits** (inner wheel
  slice, RGB sliders, eyedropper, history, mixer, slot switch, external
  sync): allow the edit freely and refresh the anchor.
"""

from __future__ import annotations

import math

from core import i18n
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

# Canonical classification of every slider channel across all 7 colour groups.
# Edit kinds:
#   "hue"          -> lock lightness + anchored saturation/chroma
#   "saturation"   -> lock lightness, adjust saturation/chroma & update chroma anchor
#   "chromaticity" -> lock lightness, adjust hue+chroma & update chroma anchor
#   "lightness"    -> explicit lightness change (refresh full anchor)
#   "free"         -> direct channel edit (refresh full anchor)
SLIDER_CHANNEL_EDIT_KINDS: dict[str, str] = {
    # RGB
    "R": "free",
    "G": "free",
    "B": "free",
    # HSV
    "H_hsv": "hue",
    "S_hsv": "saturation",
    "V_hsv": "lightness",
    # VHSV
    "H_vhsv": "hue",
    "S_vhsv": "saturation",
    "V_vhsv": "lightness",
    # HSL
    "H_hsl": "hue",
    "L_hsl": "lightness",
    "S_hsl": "saturation",
    # CIE LAB
    "L_lab": "lightness",
    "a_lab": "chromaticity",
    "b_lab": "chromaticity",
    # OKLab
    "L_oklab": "lightness",
    "a_oklab": "chromaticity",
    "b_oklab": "chromaticity",
    # OKLCh
    "L_oklch": "lightness",
    "C_oklch": "saturation",
    "h_oklch": "hue",
}

_CHROMA_EPS_OKLCH = 0.002
_CHROMA_EPS_LCH = 0.5
_SAT_EPS_HSV = 0.5


def channel_edit_kind(channel: str) -> str:
    """Return the lock edit intent for a slider channel name."""
    return SLIDER_CHANNEL_EDIT_KINDS.get(channel, "free")


def normalize_sv_lock_space(raw: object) -> str:
    """Return a valid SV-lock space key, falling back to ``oklch``."""
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key == "hsl":
            return "hls"
        if key in SV_LOCK_SPACES:
            return key
    return DEFAULT_SV_LOCK_SPACE


def sun_lock_hint(space: str) -> str:
    """Describe the two channels kept steady during a hue edit."""
    key = normalize_sv_lock_space(space)
    if key in ("hsv", "vhsv"):
        return i18n.tr("换色相时保持亮度和饱和度不变。")
    if key == "hls":
        return i18n.tr("换色相时保持明度和饱和度不变。")
    return i18n.tr("换色相时尽量保持明度和色度不变。")


def extract_sv_components(color: Color, space: str) -> tuple[float, float]:
    """Extract the two non-hue components ``(comp1, comp2)`` from *color*.

    Tuple order matches each space's native convention:
    * ``hsv`` / ``vhsv``: ``(S, V)``
    * ``hls``: ``(L, S)``
    * ``oklch``: ``(L, C)``
    * ``lch``: ``(L*, C*)``
    """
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


def lightness_of(color: Color, space: str) -> float:
    """Return the lightness/value component of *color* in *space*."""
    key = normalize_sv_lock_space(space)
    c1, c2 = extract_sv_components(color, key)
    if key in ("hsv", "vhsv"):
        return c2  # V
    return c1  # L (hls / oklch / lch)


def chroma_of(color: Color, space: str) -> float:
    """Return the saturation/chroma component of *color* in *space*."""
    key = normalize_sv_lock_space(space)
    c1, c2 = extract_sv_components(color, key)
    if key in ("hsv", "vhsv"):
        return c1  # S
    return c2  # S (hls) or C (oklch / lch)


def hue_of(color: Color, space: str) -> float:
    """Return the hue angle (degrees, 0..360) of *color* in *space*."""
    key = normalize_sv_lock_space(space)
    if key == "hsv":
        return float(color.hsv[0]) % 360.0
    if key == "vhsv":
        return float(color.vhsv[0]) % 360.0
    if key == "hls":
        return float(color.hls[0]) % 360.0
    if key == "oklch":
        return float(color.oklch[2]) % 360.0
    # CIE LCh
    _, a, b = color.lab
    if math.hypot(a, b) < _CHROMA_EPS_LCH:
        return convert_hue(color.oklch[2], "oklch", "lch")
    return float(math.degrees(math.atan2(b, a))) % 360.0


def _is_achromatic_in_space(color: Color, space: str) -> bool:
    key = normalize_sv_lock_space(space)
    if key == "oklch":
        return color.oklch[1] < _CHROMA_EPS_OKLCH
    if key == "lch":
        _, a, b = color.lab
        return math.hypot(a, b) < _CHROMA_EPS_LCH
    if key == "vhsv":
        return color.vhsv[1] < _SAT_EPS_HSV
    if key == "hls":
        return color.hls[2] < _SAT_EPS_HSV
    return color.hsv[1] < _SAT_EPS_HSV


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


def _build_color_in_space(
    space: str,
    target_h: float,
    c1: float,
    c2: float,
    *,
    hue_hsv: float | None = None,
    hue_oklch: float | None = None,
) -> Color:
    """Construct an in-gamut :class:`Color` in *space* from ``(target_h, c1, c2)``."""
    h = float(target_h) % 360.0
    if space in ("hsv", "vhsv"):
        resolved_oklch = (
            float(hue_oklch) % 360.0
            if hue_oklch is not None
            else convert_hue(h, space, "oklch")
        )
        return Color.from_space(
            space,
            (h, c1, c2),
            hue_hsv=h,
            hue_oklch=resolved_oklch,
        )
    if space == "hls":
        resolved_oklch = (
            float(hue_oklch) % 360.0
            if hue_oklch is not None
            else convert_hue(h, "hls", "oklch")
        )
        return Color.from_space(
            "hls",
            (h, c1, c2),
            hue_hsv=h,
            hue_oklch=resolved_oklch,
        )
    if space == "oklch":
        resolved_hsv = (
            float(hue_hsv) % 360.0
            if hue_hsv is not None
            else convert_hue(h, "oklch", "hsv")
        )
        return Color.from_space(
            "oklch",
            (c1, c2, h),
            hue_hsv=resolved_hsv,
            hue_oklch=h,
        )
    # CIE LCh -> build via Color's native CIELAB space so L* and hue are
    # gamut-mapped with chroma reduction without shifting L*.
    resolved_hsv = (
        float(hue_hsv) % 360.0
        if hue_hsv is not None
        else convert_hue(h, "lch", "hsv")
    )
    resolved_oklch = (
        float(hue_oklch) % 360.0
        if hue_oklch is not None
        else convert_hue(h, "lch", "oklch")
    )
    h_rad = math.radians(h)
    a_lab = c2 * math.cos(h_rad)
    b_lab = c2 * math.sin(h_rad)
    return Color.from_space(
        "lab",
        (c1, a_lab, b_lab),
        hue_hsv=resolved_hsv,
        hue_oklch=resolved_oklch,
    )


def _measure_sat_in_space(rgb_f: tuple[float, float, float], sat_space: str) -> float:
    """Measure the saturation/chroma coordinate of *rgb_f* in *sat_space*."""
    r, g, b = rgb_f
    if sat_space == "hsv":
        return float(cc.rgb_to_hsv(r, g, b)[1])
    if sat_space == "vhsv":
        return float(cc.rgb_to_vhsv(r, g, b)[1])
    if sat_space == "hls":
        return float(cc.rgb_to_hsl(r, g, b)[2])
    if sat_space == "oklch":
        return float(cc.rgb_to_oklch(r, g, b)[1])
    # lch
    return float(cc.rgb_to_lch(r, g, b)[1])


def _rgb_at_lock_chroma(lock_space: str, lightness: float, chroma: float, h: float) -> tuple[float, float, float]:
    """Evaluate clamped sRGB at ``(lightness, chroma, h)`` in *lock_space*."""
    if lock_space == "hsv":
        return cc.clamp_rgb(*cc.hsv_to_rgb(h, chroma, lightness))
    if lock_space == "vhsv":
        return cc.clamp_rgb(*cc.vhsv_to_rgb(h, chroma, lightness))
    if lock_space == "hls":
        return cc.clamp_rgb(*cc.hsl_to_rgb(h, lightness, chroma))
    if lock_space == "oklch":
        return cc.clamp_rgb(*cc.oklch_to_rgb(lightness, chroma, h))
    # lch
    return cc.clamp_rgb(*cc.lch_to_rgb(lightness, chroma, h))


def _max_chroma_in_lock_space(lock_space: str, lightness: float, h: float) -> float:
    """Return the maximum in-gamut saturation/chroma at ``(lightness, h)``."""
    if lock_space in ("hsv", "vhsv", "hls"):
        return 100.0
    if lock_space == "oklch":
        return float(cc.find_max_oklch_c(lightness, h))
    # lch
    h_rad = math.radians(h)
    return float(cc.find_max_lab_c(lightness, math.cos(h_rad), math.sin(h_rad)))


def _solve_chroma_for_target_saturation(
    lock_space: str,
    lightness: float,
    h: float,
    sat_space: str,
    target_sat: float,
) -> float:
    """Solve for the chroma in *lock_space* along constant ``(lightness, h)``
    whose saturation/chroma in *sat_space* matches *target_sat*.

    Because saturation/chroma grows monotonically from the achromatic axis
    (``chroma = 0``) to the sRGB boundary (``chroma = max_chroma``) at fixed
    lightness and hue, a 18-step binary search converges to <1e-5 relative
    error in microseconds.  If *target_sat* exceeds what is reachable at this
    lightness inside sRGB, it cleanly clamps to ``max_chroma`` while keeping
    lightness strictly unchanged.
    """
    if target_sat <= 0.0:
        return 0.0
    max_c = _max_chroma_in_lock_space(lock_space, lightness, h)
    if max_c <= 1e-9:
        return 0.0

    max_sat = _measure_sat_in_space(
        _rgb_at_lock_chroma(lock_space, lightness, max_c, h),
        sat_space,
    )
    if target_sat >= max_sat:
        return max_c

    lo = 0.0
    hi = max_c
    for _ in range(18):
        mid = 0.5 * (lo + hi)
        val = _measure_sat_in_space(
            _rgb_at_lock_chroma(lock_space, lightness, mid, h),
            sat_space,
        )
        if val < target_sat:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


class SvLockState:
    """Mutable session state for luminance + saturation/chroma lock."""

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

    def _ensure_anchor(self, fallback_color: Color | None) -> tuple[float, float]:
        if self._anchor is None or self._anchor[0] != self.space:
            self.capture(fallback_color)
        if self._anchor is None:
            if self.space in _HSV_FAMILY:
                return 70.0, 70.0
            if self.space == "oklch":
                return 0.65, 0.14
            return 65.0, 45.0
        return self._anchor[1], self._anchor[2]

    def _anchor_lightness(self, fallback_color: Color | None) -> float:
        c1, c2 = self._ensure_anchor(fallback_color)
        if self.space in ("hsv", "vhsv"):
            return c2
        return c1

    def _update_anchor_chroma(self, new_chroma: float, fallback_color: Color | None) -> tuple[float, float]:
        """Update only the saturation/chroma component of the anchor, preserving lightness."""
        c1, c2 = self._ensure_anchor(fallback_color)
        if self.space in ("hsv", "vhsv"):
            c1 = max(0.0, min(100.0, float(new_chroma)))
        elif self.space == "hls":
            c2 = max(0.0, min(100.0, float(new_chroma)))
        else:
            c2 = max(0.0, float(new_chroma))
        self._anchor = (self.space, c1, c2)
        return c1, c2

    def _current_hue_in_lock_space(
        self,
        fallback_color: Color | None,
        hue_hsv: float | None,
        hue_oklch: float | None,
    ) -> float:
        """Resolve the active hue in ``self.space``, honouring hue memory on grays."""
        if fallback_color is not None and not _is_achromatic_in_space(fallback_color, self.space):
            return hue_of(fallback_color, self.space)
        if self.space in _HSV_FAMILY:
            if hue_hsv is not None:
                return float(hue_hsv) % 360.0
            if hue_oklch is not None:
                return convert_hue(hue_oklch, "oklch", self.space)
        elif self.space == "oklch":
            if hue_oklch is not None:
                return float(hue_oklch) % 360.0
            if hue_hsv is not None:
                return convert_hue(hue_hsv, "hsv", "oklch")
        else:  # lch
            if hue_oklch is not None:
                return convert_hue(hue_oklch, "oklch", "lch")
            if hue_hsv is not None:
                return convert_hue(hue_hsv, "hsv", "lch")
        if fallback_color is not None:
            return hue_of(fallback_color, self.space)
        return 0.0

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
        Even for achromatic (gray) colours, the returned Color carries the
        updated ``hue_hsv`` and ``hue_oklch`` so hue rings and sliders stay
        responsive.
        """
        c1, c2 = self._ensure_anchor(fallback_color)
        src = normalize_sv_lock_space(hue_space)
        h_in = float(hue_deg) % 360.0
        target_h = convert_hue(h_in, src, self.space)

        # Always derive fresh hue memory from the user's dragged hue rather
        # than stale pre-drag hue_hsv/hue_oklch (fixes gray hue-slider freeze).
        resolved_hsv = h_in if src in _HSV_FAMILY else convert_hue(h_in, src, "hsv")
        resolved_oklch = h_in if src == "oklch" else convert_hue(h_in, src, "oklch")

        return _build_color_in_space(
            self.space,
            target_h,
            c1,
            c2,
            hue_hsv=resolved_hsv,
            hue_oklch=resolved_oklch,
        )

    def apply_saturation(
        self,
        sat_val: float,
        sat_space: str,
        *,
        fallback_color: Color | None = None,
        hue_hsv: float | None = None,
        hue_oklch: float | None = None,
    ) -> Color:
        """Adjust saturation/chroma from *sat_space* while locking lightness in ``self.space``.

        Updates only the chroma/saturation half of the anchor so the locked
        lightness remains invariant across subsequent hue/saturation edits.
        """
        src = normalize_sv_lock_space(sat_space)
        lightness = self._anchor_lightness(fallback_color)
        target_h = self._current_hue_in_lock_space(fallback_color, hue_hsv, hue_oklch)

        if src == self.space:
            new_chroma = max(0.0, float(sat_val))
            if self.space in _HSV_FAMILY:
                new_chroma = min(100.0, new_chroma)
        else:
            new_chroma = _solve_chroma_for_target_saturation(
                self.space,
                lightness,
                target_h,
                src,
                float(sat_val),
            )

        c1, c2 = self._update_anchor_chroma(new_chroma, fallback_color)
        color = _build_color_in_space(
            self.space,
            target_h,
            c1,
            c2,
            hue_hsv=hue_hsv,
            hue_oklch=hue_oklch,
        )
        # For wide-gamut spaces where user explicitly dragged C_oklch past the
        # sRGB boundary, keep the in-gamut chroma as the new anchor so the
        # slider and anchor stay honest.
        if src == self.space and self.space in ("oklch", "lch"):
            self._update_anchor_chroma(chroma_of(color, self.space), fallback_color)
        return color

    def apply_chromaticity(
        self,
        candidate_color: Color,
        *,
        fallback_color: Color | None = None,
        hue_hsv: float | None = None,
        hue_oklch: float | None = None,
    ) -> Color:
        """Project a 2D chromaticity edit (LAB/OKLab a/b) onto the locked lightness plane.

        Takes hue and chroma from *candidate_color* (falling back to remembered
        hue if achromatic), keeps lightness strictly locked to the anchor, and
        updates only the chroma/saturation half of the anchor.
        """
        if _is_achromatic_in_space(candidate_color, self.space):
            target_h = self._current_hue_in_lock_space(fallback_color, hue_hsv, hue_oklch)
            new_chroma = 0.0
            resolved_hsv = hue_hsv
            resolved_oklch = hue_oklch
        else:
            target_h = hue_of(candidate_color, self.space)
            new_chroma = chroma_of(candidate_color, self.space)
            resolved_hsv = candidate_color.hsv[0] if candidate_color.hsv[1] >= _SAT_EPS_HSV else hue_hsv
            resolved_oklch = candidate_color.oklch[2] if candidate_color.oklch[1] >= _CHROMA_EPS_OKLCH else hue_oklch

        c1, c2 = self._update_anchor_chroma(new_chroma, fallback_color)
        color = _build_color_in_space(
            self.space,
            target_h,
            c1,
            c2,
            hue_hsv=resolved_hsv,
            hue_oklch=resolved_oklch,
        )
        # Keep anchor chroma in sync with the gamut-mapped result for explicit
        # 2D plane drags so returning to other hues feels predictable.
        self._update_anchor_chroma(chroma_of(color, self.space), fallback_color)
        return color
