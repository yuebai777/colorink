#!/usr/bin/env python3

"""SAI2 colour-panel UI synchronisation (wheel + track gradients) via memory.

Background — all measured against a live SAI Ver.2 (Preview.2024.08.14,
150% DPI); full evidence in ``docs/sync/sai2-color-wheel-sync-analysis.md``:

* The brush colour slot (image offset ``0x321700``, BGR) drives what SAI
  paints with.  Writing it does **not** update SAI's own colour panel.
* The colour panel is driven by a separate *picker state*: three float fields
  at image offsets ``0x3216E0`` / ``0x3216E4`` / ``0x3216E8``.  Writing them
  moves the wheel (hue ring content, inner-square content, both markers) and
  the slider *track gradients*.
* They do **not** move the slider thumbs or the numeric read-outs beside them
  (measured on a live build, 2026-09: the six tracks and the six read-outs are
  pixel-identical before and after a field write, in any order, even after a
  forced ``RedrawWindow(..., RDW_ALLCHILDREN)``).  Those two are driven by
  SAI's own widget state, which only SAI's input path updates — the read-outs
  are also never refreshed by a repaint.  Mirror-writing therefore syncs the
  wheel and the track gradients only; the thumbs/read-outs keep SAI's last
  self-set colour, which is exactly what makes them usable as a mode signal
  (see :func:`detect_mode_from_labels`) and why clicking a track remains the
  only way to move them.
* Field meaning depends on SAI's panel mode:

  =====  ================  ==========================  ==========
  mode   field 1 (+0x40)   field 2 (+0x44)             field 3
  =====  ================  ==========================  ==========
  vhsv   v/100             s/100                       h/60
  hsv    max/255           (max-min)/max               h/60
  hsl    (max+min)/510     HSL saturation              h/60
  =====  ================  ==========================  ==========

  ``vhsv`` is SAI's own conversion; colorink already implements it exactly
  (``ui.color_conversions.rgb_to_vhsv``), so no new colour maths is needed.
* Grey RGB alone has no hue. Keep SAI's previous hue unless Colorink supplied
  an explicit selection (including a pending saturation at black).
* SAI only repaints the panel when it observes a *changed* mouse position.
  Two ``WM_MOUSEMOVE`` messages (wheel -> R track) are therefore posted.
  **No click is ever sent**, so nothing in SAI can be activated by accident.

Design rules (why this is safe to bolt onto a working app):

* ``sync()`` never raises: any failure returns ``False`` and leaves the
  already-written colour slot untouched, so the brush colour is never wrong.
* Panel mode (``auto`` / ``vhsv`` / ``hsv`` / ``hsl``) is controlled via the
  ``sai2PanelMode`` config key.
* No hard-coded window handles: controls are discovered at runtime by class,
  size and vertical order, and re-discovered when they go stale.
* Whitelist writes only: the colour slot plus the three picker fields.
"""

from __future__ import annotations

import colorsys
import ctypes
import math
import struct
import sys
import time
from ctypes import wintypes
from typing import Iterable, Sequence

from core import sai2_brush_link

# ── memory layout (offsets relative to the sai2.exe image base) ───────────
ZONE_BASE = 0x3216A0
F_V = 0x40
F_S = 0x44
F_H = 0x48
ZONE_LEN = 0xA0

# ── panel modes ───────────────────────────────────────────────────────────
MODES = ("vhsv", "hsv", "hsl")
VALUE_MODES = ("vhsv", "hsv")
DEFAULT_MODE = "auto"
_MODE_ALIASES = {
    "": DEFAULT_MODE,
    "auto": DEFAULT_MODE,
    "vhsv": "vhsv",
    "hsv": "hsv",
    "hsl": "hsl",
    "hls": "hsl",          # colorink spells its module "HLS"
}

MATCH_TOL = 1e-4           # tolerance when comparing two raw field values

# Mode-detection tolerances, in **8-bit colour levels** rather than raw field
# units.  The colour slot is an 8-bit rounding of SAI's own float colour, so no
# mode formula can reproduce the stored fields exactly; worse, the saturation
# field is violently sensitive near black (residuals up to 0.15 there), which
# makes any fixed field-unit threshold either blind or deaf.  Reconstructing the
# colour instead gives an error whose unit has physical meaning: the correct
# mode reproduces the slot to ≈0.5 level, a wrong mode misses by 16 levels or
# more (measured over 6000 colours, see tests/test_sai2_ui_sync.py).
MODE_TOL_LEVELS = 2.5      # memory signal (slot + picker fields)
LABEL_TOL_LEVELS = 5.0     # SAI's numeric read-outs are integers: coarser
LABEL_MARGIN_LEVELS = 3.0  # ...so only trust them when the runner-up is far off

from core.logging_utils import get_logger

_logger = get_logger("sai2_ui_sync")
DEBUG = False


def _log(msg: str) -> None:
    if DEBUG:
        _logger.info("[SAI2UiSync] %s", msg)


# ── pure helpers (unit-tested without SAI) ────────────────────────────────
def normalize_mode(value: object) -> str:
    """Map config/env spellings onto ``auto``/``vhsv``/``hsv``/``hsl``."""
    if value is None or isinstance(value, bool):
        return DEFAULT_MODE
    return _MODE_ALIASES.get(str(value).strip().lower(), DEFAULT_MODE)


def is_grey(rgb: Sequence[int]) -> bool:
    """True when the colour has no hue (max == min)."""
    return max(rgb) == min(rgb)


def _vhsv_converter():
    """colorink's exact SAI2 VHSV conversion, imported lazily.

    Imported inside the function so this core module never hard-depends on
    the UI package (and so a missing PyQt install cannot break SAI sync).
    """
    try:
        from ui.color_conversions import rgb_to_vhsv  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - optional dependency
        return None
    return rgb_to_vhsv


def _vhsv_rgb_converter():
    """The inverse (``vhsv_to_rgb``), imported lazily for the same reason."""
    try:
        from ui.color_conversions import vhsv_to_rgb  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - optional dependency
        return None
    return vhsv_to_rgb


def fields_for(mode: str, rgb: Sequence[int]) -> tuple[float, float, float] | None:
    """Picker field values for *rgb* under *mode*; ``None`` when unavailable.

    Returns ``(field1, field2, field3)`` in the units SAI stores (0..1 for the
    first two, 0..6 for the hue sector).
    """
    r, g, b = [max(0, min(255, int(c))) / 255.0 for c in rgb]
    if mode == "hsv":
        h, s, v = colorsys.rgb_to_hsv(r, g, b)
        return v, s, h * 6.0
    if mode == "hsl":
        h, l, s = colorsys.rgb_to_hls(r, g, b)
        return l, s, h * 6.0
    if mode == "vhsv":
        converter = _vhsv_converter()
        if converter is None:
            return None
        h, s, v = converter(int(rgb[0]), int(rgb[1]), int(rgb[2]))
        return v / 100.0, s / 100.0, h / 60.0
    return None


def rgb_from_fields(mode: str, fields: Sequence[float] | None
                    ) -> tuple[float, float, float] | None:
    """The sRGB colour (0–255 floats) SAI derives from *fields* in *mode*.

    Exact inverse of :func:`fields_for`; ``None`` for an unknown mode, missing
    fields, or when the VHSV implementation is unavailable.
    """
    if fields is None or len(fields) < 3:
        return None
    f1, f2, f3 = (float(v) for v in fields[:3])

    def _c(x: float) -> float:
        return max(0.0, min(1.0, x))

    if mode == "hsv":
        r, g, b = colorsys.hsv_to_rgb((f3 / 6.0) % 1.0, _c(f2), _c(f1))
        return r * 255.0, g * 255.0, b * 255.0
    if mode == "hsl":
        r, g, b = colorsys.hls_to_rgb((f3 / 6.0) % 1.0, _c(f1), _c(f2))
        return r * 255.0, g * 255.0, b * 255.0
    if mode == "vhsv":
        converter = _vhsv_rgb_converter()
        if converter is None:
            return None
        return tuple(converter((f3 * 60.0) % 360.0, _c(f2) * 100.0, _c(f1) * 100.0))
    return None


def _source_color(source):
    """Rebuild a selection from the existing sync payload, if present."""
    if source is None:
        return None
    try:
        from ui.color_model import Color

        space, values = source
        keys = {"hsv": "hsv", "vhsv": "hsv", "hls": "hls", "rgb": "rgb"}[space]
        coords = tuple(float(values[key]) for key in keys)
        if not all(math.isfinite(v) for v in coords):
            return None
        return Color.from_space(space, coords)
    except (ImportError, KeyError, TypeError, ValueError, OverflowError):
        return None


def picker_fields(mode: str, rgb: Sequence[int], source=None):
    """Return (panel coordinates, keep previous hue) for the brush colour.

    The mode belongs to SAI. The immutable Color retains the exact native
    coordinates and converts across modes before 8-bit rounding. Ignore stale
    slot metadata and never infer a hue from plain grey RGB.
    """
    color = _source_color(source)
    if (color is None or mode not in MODES or color.rgb != tuple(rgb)
            or (color.source_space == "rgb" and is_grey(rgb))):
        return fields_for(mode, rgb), is_grey(rgb)
    if mode == "hsl":
        h, level, s = color.hls
    else:
        h, s, level = color.to(mode)
    return (level / 100, s / 100, h / 60), False


def detect_mode_from(slot: Sequence[int] | None, fields: Sequence[float] | None,
                     tol_levels: float = MODE_TOL_LEVELS,
                     prefer: str | None = None, *, modes=MODES) -> str | None:
    """Infer the panel mode from a slot colour and the three picker fields.

    Each candidate mode *interprets* the fields and is scored by how far the
    colour it produces is from SAI's own 8-bit slot — so the residual is in
    colour levels, which is the only unit in which "this mode is wrong" means
    something.  Comparing raw field deltas instead is what made the old
    detector miss a panel that was plainly in HSV mode: the 8-bit slot is a
    rounding of SAI's float colour, worth up to 0.0034 in the hue field, while
    the old tolerance was 1e-4.

    A tie is not evidence for a mode. Return the preferred mode if it is
    one of the plausible candidates, otherwise leave it unresolved.
    """
    if slot is None or fields is None:
        return None
    slot = tuple(float(c) for c in slot[:3])
    if len(slot) < 3 or is_grey(slot):
        return None
    scored = []
    for mode in modes:
        back = rgb_from_fields(mode, fields)
        if back is None:
            continue
        scored.append((max(abs(a - b) for a, b in zip(back, slot)), mode))
    if not scored:
        return None
    scored.sort()
    best_err, best_mode = scored[0]
    if best_err > tol_levels:
        return None
    # Two modes can round to the exact same 8-bit colour. In particular,
    # HSV and VHSV coincide at V=100. Don't break ties alphabetically.
    plausible = [m for err, m in scored if err <= max(best_err, .5001)]
    if len(plausible) > 1:
        return prefer if prefer in plausible else None
    return best_mode


def pack_field(value: float) -> bytes:
    """Serialise one picker field as a little-endian float32."""
    return struct.pack("<f", float(value))


# ── window discovery ──────────────────────────────────────────────────────
_user32 = ctypes.WinDLL("user32", use_last_error=True)
try:
    _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except (AttributeError, OSError):
    pass

_user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM)
_user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_user32.IsWindowVisible.argtypes = (wintypes.HWND,)
_user32.GetWindowTextA.argtypes = (wintypes.HWND, ctypes.c_char_p, ctypes.c_int)
_user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND,
                                             ctypes.POINTER(wintypes.DWORD))
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = (_WNDENUMPROC, wintypes.LPARAM)
_user32.EnumChildWindows.argtypes = (wintypes.HWND, _WNDENUMPROC, wintypes.LPARAM)

WM_MOUSEMOVE = 0x0200
TRACK_SIZE = (239, 36)      # physical px: all six slider tracks (pre-2026 default)
LABEL_SIZE = (33, 23)       # physical px: the numeric read-out beside a track (pre-2026 default)
WHEEL_SIZE = (250, 250)     # physical px: color wheel (pre-2026 default)

KNOWN_TRACK_SIZES = ((239, 36), (244, 34))
KNOWN_LABEL_SIZES = ((33, 23), (30, 22))
KNOWN_WHEEL_SIZES = ((250, 250), (296, 249))
TRACK_ORDER = ("r", "g", "b", "h", "s", "v")


def _is_track_size(w: int, h: int) -> bool:
    if h <= 0:
        return False
    for tw, th in KNOWN_TRACK_SIZES:
        if abs(w - tw) <= 2 and abs(h - th) <= 2:
            return True
    ratio = w / h
    return 140 <= w <= 400 and 20 <= h <= 60 and 5.5 <= ratio <= 8.2


def _is_label_size(w: int, h: int) -> bool:
    if h <= 0:
        return False
    for lw, lh in KNOWN_LABEL_SIZES:
        if abs(w - lw) <= 2 and abs(h - lh) <= 2:
            return True
    ratio = w / h
    return 18 <= w <= 55 and 13 <= h <= 38 and 1.1 <= ratio <= 1.8


def _is_wheel_size(w: int, h: int) -> bool:
    if h <= 0:
        return False
    for ww, wh in KNOWN_WHEEL_SIZES:
        if abs(w - ww) <= 4 and abs(h - wh) <= 4:
            return True
    ratio = w / h
    return 150 <= w <= 450 and 150 <= h <= 450 and 0.9 <= ratio <= 1.3


def _class_of(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _rect_of(hwnd: int):
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _text_of(hwnd: int) -> str:
    """Window text; SAI is an ANSI app, so titles arrive as cp936/GBK bytes."""
    buf = ctypes.create_string_buffer(256)
    _user32.GetWindowTextA(hwnd, buf, 256)
    raw = buf.value
    for enc in ("gbk", "utf-8", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


def _all_child_windows(pid: int) -> list[int]:
    """Every descendant window of the process (top-levels plus children)."""
    tops: list[int] = []

    @_WNDENUMPROC
    def cb(hwnd, _lparam):
        if _pid_of(hwnd) == pid:
            tops.append(hwnd)
        return True

    _user32.EnumWindows(cb, 0)

    out: list[int] = []
    for top in tops:
        kids: list[int] = []

        @_WNDENUMPROC
        def kid_cb(hwnd, _lparam, _kids=kids):
            _kids.append(hwnd)
            return True

        _user32.EnumChildWindows(top, kid_cb, 0)
        out.extend(kids)
    return out


def detect_mode_by_labels(pid: int) -> str | None:
    """Tell the panel mode from SAI's own slider labels.

    The bottom row of the colour panel is labelled ``L`` in HSL mode and ``V``
    in HSV/VHSV mode.  SAI draws those labels itself, so the result is immune
    to our own picker-field writes (which would otherwise make the fields
    self-consistently match whatever mode we last wrote).

    Returns ``"hsl"``, ``"hsv_or_vhsv"`` or ``None`` when undecidable.
    """
    saw_l = saw_v = False
    for _hwnd, _rect, text in _visible_sfl_windows(pid):
        text = text.strip().upper()
        if text == "L":
            saw_l = True
        elif text == "V":
            saw_v = True
    if saw_l and not saw_v:
        return "hsl"
    if saw_v and not saw_l:
        return "hsv_or_vhsv"
    return None


def read_panel_labels(pid: int) -> tuple[str, ...] | None:
    """SAI's six numeric read-outs (R, G, B, H, S, V) as currently displayed.

    Each read-out is its own window, sitting on the same row as the track it
    belongs to, so the six are matched to the tracks by class, size and
    vertical order — no hard-coded handles.

    These numbers are written by SAI itself and are **never** refreshed by our
    picker-field mirror writes (measured: writing the fields repaints the wheel
    and the track gradients, but leaves both the thumbs and these labels
    untouched).  They therefore still describe the last colour SAI set on its
    own, which makes them the one mode signal our own writes cannot fool.
    """
    raw_tracks: list[tuple[int, int, int, int]] = []
    labels: list[tuple[int, int, str]] = []
    for _hwnd, (left, top, right, bottom), text in _visible_sfl_windows(pid):
        w, h = right - left, bottom - top
        if _is_track_size(w, h):
            raw_tracks.append((top, left, right, bottom))
        elif _is_label_size(w, h):
            labels.append((top, left, text))

    from collections import defaultdict
    groups = defaultdict(list)
    for t in raw_tracks:
        top, l, r, b = t
        th = b - top
        matched_k = None
        for k in groups:
            if abs(k[0] - l) <= 4 and abs(k[1] - r) <= 4 and abs(k[2] - th) <= 2:
                matched_k = k
                break
        if matched_k is None:
            matched_k = (l, r, th)
        groups[matched_k].append(t)

    tracks: list[tuple[int, int, int, int]] = []
    for g in groups.values():
        if len(g) == len(TRACK_ORDER):
            tracks = sorted(g)
            break
    if not tracks:
        for g in groups.values():
            if len(g) >= len(TRACK_ORDER):
                tracks = sorted(g)[:len(TRACK_ORDER)]
                break
    if not tracks and raw_tracks:
        tracks = sorted(raw_tracks)

    if len(tracks) < len(TRACK_ORDER):
        return None
    out: list[str] = []
    for (top, _left, right, _bottom), _name in zip(tracks, TRACK_ORDER):
        row = [text for (ltop, lleft, text) in labels
               if abs(ltop - top) <= 6 and lleft >= right - 10]
        if not row:
            return None
        out.append(row[0])
    return tuple(out)


def detect_mode_from_labels(labels: Sequence[str] | None,
                            tol_levels: float = LABEL_TOL_LEVELS,
                            margin: float = LABEL_MARGIN_LEVELS) -> str | None:
    """Infer the panel mode from SAI's own numeric read-outs.

    ``labels`` is ``(R, G, B, H, S, third)`` as displayed.  Interpreting the
    third read-out as V (HSV/VHSV) or as L (HSL) turns it back into picker
    fields, and the mode whose colour matches the displayed RGB is the mode the
    panel is in.  The integers are coarse, so the winner must also beat the
    runner-up by *margin* — otherwise this source says nothing rather than
    something wrong.
    """
    if labels is None or len(labels) < 6:
        return None
    try:
        r, g, b, hue, sat, third = (int(str(v).strip()) for v in labels[:6])
    except (TypeError, ValueError):
        return None
    slot = (r, g, b)
    if is_grey(slot):
        return None
    fields = (third / 100.0, sat / 100.0, hue / 60.0)
    scored = []
    for mode in MODES:
        back = rgb_from_fields(mode, fields)
        if back is None:
            continue
        scored.append((max(abs(a - b) for a, b in zip(back, slot)), mode))
    if not scored:
        return None
    scored.sort()
    best_err, best_mode = scored[0]
    if best_err > tol_levels:
        return None
    if len(scored) > 1 and scored[1][0] - best_err < margin:
        return None
    return best_mode


def _visible_sfl_windows(pid: int) -> list[tuple[int, tuple[int, int, int, int], str]]:
    """Every visible SAI child window as ``(hwnd, rect, text)``.

    SAI draws its whole UI with one window class (``sflChildWindow``), so
    controls are identified by their geometry instead of their class.
    """
    out: list[tuple[int, tuple[int, int, int, int], str]] = []
    for hwnd in _all_child_windows(pid):
        if _class_of(hwnd).lower() != "sflchildwindow":
            continue
        if not _user32.IsWindowVisible(hwnd):
            continue
        left, top, right, bottom = _rect_of(hwnd)
        out.append((hwnd, (left, top, right, bottom), _text_of(hwnd)))
    return out


def discover_controls(pid: int) -> dict:
    """Find the wheel and the six slider tracks of the colour panel.

    Located purely by class + size + vertical order so that window moves,
    DPI changes and SAI restarts need no hard-coded handles.
    """
    raw_tracks: list[tuple[int, int, int, int, int]] = []
    wheels: list[tuple[int, int, int, int, int]] = []
    for hwnd, (left, top, right, bottom), _text in _visible_sfl_windows(pid):
        w, h = right - left, bottom - top
        if _is_track_size(w, h):
            raw_tracks.append((top, left, right, bottom, hwnd))
        elif _is_wheel_size(w, h):
            wheels.append((top, left, right, bottom, hwnd))

    from collections import defaultdict
    groups = defaultdict(list)
    for t in raw_tracks:
        top, l, r, b, hwnd = t
        th = b - top
        matched_k = None
        for k in groups:
            if abs(k[0] - l) <= 4 and abs(k[1] - r) <= 4 and abs(k[2] - th) <= 2:
                matched_k = k
                break
        if matched_k is None:
            matched_k = (l, r, th)
        groups[matched_k].append((top, l, hwnd))

    tracks: list[tuple[int, int, int]] = []
    for g in groups.values():
        if len(g) == len(TRACK_ORDER):
            tracks = sorted(g)
            break
    if not tracks:
        for g in groups.values():
            if len(g) >= len(TRACK_ORDER):
                tracks = sorted(g)[:len(TRACK_ORDER)]
                break
    if not tracks and raw_tracks:
        tracks = sorted((top, l, hwnd) for (top, l, r, b, hwnd) in raw_tracks)

    wheel = wheels[0][4] if wheels else None
    if len(wheels) > 1 and tracks:
        track_left = tracks[0][1]
        best = min(wheels, key=lambda item: abs(item[1] - track_left))
        wheel = best[4]

    out = {"wheel": wheel, "tracks": {}, "origins": {}}
    for (top_y, left, hwnd), name in zip(tracks, TRACK_ORDER):
        out["tracks"][name] = hwnd
        out["origins"][name] = (left, top_y)
    return out


# ── the synchroniser ──────────────────────────────────────────────────────
class SAI2UiSync:
    """Mirror-write SAI2's picker fields so its colour panel follows colorink.

    The class is deliberately forgiving: :meth:`sync` swallows every error and
    reports ``False`` so a failure can never affect the brush colour itself.
    """

    def __init__(self, mode: object = None) -> None:
        self._mode = normalize_mode(mode)
        self._resolved: str | None = None      # last successfully detected mode
        self._candidates = MODES
        self._controls: dict | None = None
        self._controls_pid: int | None = None
        self._fail_streak = 0
        self.max_fail_streak = 5               # give up quietly after this many
        self._last_observe = 0.0
        # The last panel position we observed or wrote. An unchanged dot
        # cannot tell us anything new about a subsequently changed brush.
        self._last_fields: tuple[float, float, float | None] | None = None
        # Re-checking SAI's labels walks the whole window tree; once the mode
        # is known there is no need to do that on every colour change.
        self.observe_interval = 2.0            # seconds

    # -- configuration ----------------------------------------------------
    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: object) -> bool:
        """Set the panel mode; returns True when the value changed."""
        normalized = normalize_mode(mode)
        changed = normalized != self._mode
        self._mode = normalized
        if changed:
            self._resolved = None
            self._candidates = MODES
            self._fail_streak = 0
            self._last_observe = 0.0
        return changed

    @property
    def fail_streak(self) -> int:
        return self._fail_streak

    # -- public API -------------------------------------------------------
    def sync(self, sync, rgb: Iterable[int], *, picker_source=None) -> bool:
        """Make SAI's colour panel show *rgb*.

        ``sync`` is a connected :class:`core.sai2_brush_link.SAI2Sync`; the
        colour slot is assumed to be written already (that is the caller's
        job and stays the authoritative brush colour).  Returns True when the
        picker fields were written and a repaint was requested.
        """
        try:
            rgb = tuple(int(c) for c in rgb)[:3]
            if len(rgb) != 3:
                return False
            if self._fail_streak >= self.max_fail_streak:
                return False
            fields, keep_hue = self._target_fields(sync, rgb, picker_source)
            if fields is None:
                # Waiting for SAI to identify its mode is not a write failure.
                return False
            controls = self._get_controls(sync)
            if not controls or (not controls.get("tracks") and not controls.get("wheel")):
                return self._fail("colour panel controls not found")
            if not self._write_fields(sync, fields, grey=keep_hue):
                return self._fail("field write failed")
            self._last_fields = (fields[0], fields[1], None if keep_hue else fields[2])
            self._trigger_repaint(controls)
            self._fail_streak = 0
            return True
        except Exception as exc:  # noqa: BLE001 - must never propagate
            return self._fail("exception: %r" % (exc,))

    def reset(self) -> None:
        """Forget cached mode/controls (e.g. after a SAI restart)."""
        self._resolved = None
        self._candidates = MODES
        self._last_fields = None
        self._last_observe = 0.0
        self._controls = None
        self._controls_pid = None
        self._fail_streak = 0

    # -- dual-slot / transparent picker helpers --------------------------
    @staticmethod
    def _sync_layout(sync):
        return getattr(sync, "_layout", None)

    def write_picker_alpha(self, sync, transparent: bool) -> bool:
        """Write the main picker alpha float (``-0x14``).

        The native transparent flag has two mirrors: the colour slot's alpha
        byte and this float.  Unlike :meth:`sync` this helper never raises and
        never touches the panel mode.
        """
        layout = self._sync_layout(sync)
        addr = getattr(layout, "main_picker_alpha_addr", None)
        if not addr:
            return False
        try:
            return bool(sai2_brush_link._write_memory(
                sync._handle, addr,
                pack_field(0.0 if transparent else 1.0),
            ))
        except Exception:  # noqa: BLE001 - a UI mirror must never break a write
            return False

    def read_main_picker_raw(self, sync) -> bytes | None:
        """Read SAI's 16-byte main picker block (``None`` when unavailable)."""
        layout = self._sync_layout(sync)
        addr = getattr(layout, "main_picker_addr", None)
        if not addr:
            return None
        try:
            raw = sai2_brush_link._read_memory(sync._handle, addr, 16)
        except Exception:  # noqa: BLE001
            return None
        if raw is None or len(raw) != 16:
            return None
        return bytes(raw)

    def write_sub_picker_raw(self, sync, raw16: bytes) -> bool:
        """Park a previously-read main picker block into the sub picker.

        The trailing alpha float is forced to ``1.0``: physically swapping
        pickers must not leave a transparent ghost on the parked slot.
        """
        layout = self._sync_layout(sync)
        addr = getattr(layout, "sub_picker_addr", None)
        if not addr:
            return False
        try:
            raw = bytes(raw16)
            if len(raw) < 16:
                raw = raw.ljust(16, b"\x00")
            payload = raw[:12] + pack_field(1.0)
            return bool(sai2_brush_link._write_memory(
                sync._handle, addr, payload))
        except Exception:  # noqa: BLE001
            return False

    def sync_sub_picker(self, sync, rgb: Iterable[int], *, picker_source=None) -> bool:
        """Write picker fields for the parked (sub) colour, alpha opaque."""
        layout = self._sync_layout(sync)
        addr = getattr(layout, "sub_picker_addr", None)
        if not addr:
            return False
        try:
            rgb = tuple(int(c) for c in rgb)[:3]
            if len(rgb) != 3:
                return False
            fields, _ = self._target_fields(sync, rgb, picker_source)
            if fields is None:
                return False
            payload = b"".join(pack_field(value) for value in fields)
            payload += pack_field(1.0)
            return bool(sai2_brush_link._write_memory(
                sync._handle, addr, payload))
        except Exception:  # noqa: BLE001
            return False

    # -- internals --------------------------------------------------------
    def _fail(self, why: str) -> bool:
        self._fail_streak += 1
        _log("skip: %s (streak %d)" % (why, self._fail_streak))
        return False

    def observe(self, sync, *, external_rgb=None) -> str | None:
        """Learn from SAI before a write or from an initial native colour."""
        if self._mode in MODES:
            return self._mode
        now = time.monotonic()
        if external_rgb is not None and (
                self._resolved or is_grey(external_rgb)
                or now - self._last_observe < self.observe_interval):
            return self._resolved
        try:
            fields = self._read_fields(sync)
        except Exception:  # UI observation must never block the brush
            fields = None
        changed = self._fields_changed_externally(fields)
        if (self._resolved is not None and not changed
                and now - self._last_observe < self.observe_interval):
            return self._resolved
        fresh = fields is not None and (self._last_fields is None or changed)
        if fresh:
            self._last_fields = fields
        self._last_observe = now
        pid = getattr(sync, "_pid", None)
        try:
            label = detect_mode_by_labels(pid) if pid else None
        except Exception:
            label = None
        if label == "hsl":
            self._resolved = "hsl"
            return "hsl"
        self._candidates = VALUE_MODES if label == "hsv_or_vhsv" else MODES
        if self._resolved not in self._candidates:
            self._resolved = None

        # Reinterpreting our own coordinates would always confirm whatever
        # mode we just used. Only SAI's own changes can identify a new mode.
        detected = None
        if fresh:
            try:
                slot = external_rgb if external_rgb is not None else self._read_slot(sync)
                detected = detect_mode_from(slot, fields, modes=self._candidates)
            except Exception:
                pass
        if detected is None and pid:
            # SAI's numeric labels are independent of our wheel updates.
            try:
                detected = detect_mode_from_labels(read_panel_labels(pid))
            except Exception:
                pass
        if detected in self._candidates:
            self._resolved = detected
        return self._resolved

    def _fields_changed_externally(self, current) -> bool:
        """Ignore the untouched hue when we last sent a plain grey RGB."""
        if self._last_fields is None or current is None:
            return False
        return any(old is not None and abs(old - new) > MATCH_TOL
                   for old, new in zip(self._last_fields, current))

    def _resolve_mode(self, sync) -> str | None:
        return self._mode if self._mode in MODES else self._resolved

    def _target_fields(self, sync, rgb, source):
        """When undecided, only move the dot if all possible modes agree."""
        mode = self._resolve_mode(sync)
        if mode is not None:
            return picker_fields(mode, rgb, source)
        fields, keep_hue = picker_fields(self._candidates[0], rgb, source)
        for candidate in self._candidates[1:]:
            other, _ = picker_fields(candidate, rgb, source)
            if (fields is None or other is None
                    or any(abs(a - b) > MATCH_TOL for a, b in zip(fields, other))):
                return None, False
        return fields, keep_hue

    def _get_controls(self, sync) -> dict | None:
        pid = getattr(sync, "_pid", None)
        if pid is None:
            return None
        if self._controls is not None and self._controls_pid == pid:
            return self._controls
        self._controls = discover_controls(pid)
        self._controls_pid = pid
        _log("controls: wheel=%s tracks=%s"
             % (self._controls.get("wheel"),
                sorted(self._controls["tracks"])))
        return self._controls

    @staticmethod
    def _read_slot(sync) -> tuple[int, int, int] | None:
        data = sai2_brush_link._read_memory(sync._handle, sync._color_addr, 3)
        if not data or len(data) != 3:
            return None
        return data[2], data[1], data[0]

    @staticmethod
    def _field_addresses(sync) -> tuple[int, int, int]:
        """Return (addr_v, addr_s, addr_h) for the picker state fields.

        In both pre-2024 and 2026+ builds, SAI2's internal PickerState structure
        places the float fields (V, S, H) at -0x20, -0x1C, -0x18 relative to
        the active brush color slot. If color_addr is unavailable, falls back to
        the image base + ZONE_BASE for backwards compatibility.
        """
        # Prefer the picker address verified from SAI2's own swap routine;
        # fall back to the historical fixed offset for older / minimal
        # layouts where only the colour slot itself is known.
        layout = getattr(sync, "_layout", None)
        picker_addr = getattr(layout, "main_picker_addr", None)
        if picker_addr:
            return picker_addr, picker_addr + 4, picker_addr + 8
        color_addr = getattr(sync, "_color_addr", None)
        if color_addr:
            return color_addr - 0x20, color_addr - 0x1C, color_addr - 0x18
        base = getattr(sync, "_base", 0) or 0
        return base + ZONE_BASE + F_V, base + ZONE_BASE + F_S, base + ZONE_BASE + F_H

    @classmethod
    def _read_fields(cls, sync) -> tuple[float, float, float] | None:
        addr_v, addr_s, addr_h = cls._field_addresses(sync)
        if addr_s == addr_v + 4 and addr_h == addr_s + 4:
            data = sai2_brush_link._read_memory(sync._handle, addr_v, 12)
            if data and len(data) >= 12:
                return (struct.unpack_from("<f", data, 0)[0],
                        struct.unpack_from("<f", data, 4)[0],
                        struct.unpack_from("<f", data, 8)[0])
        data_v = sai2_brush_link._read_memory(sync._handle, addr_v, 4)
        data_s = sai2_brush_link._read_memory(sync._handle, addr_s, 4)
        data_h = sai2_brush_link._read_memory(sync._handle, addr_h, 4)
        if not (data_v and data_s and data_h):
            return None
        return (struct.unpack("<f", data_v)[0],
                struct.unpack("<f", data_s)[0],
                struct.unpack("<f", data_h)[0])

    @classmethod
    def _write_fields(cls, sync, fields: Sequence[float], grey: bool) -> bool:
        """Keep SAI's previous hue for grey targets without an explicit hue."""
        addr_v, addr_s, addr_h = cls._field_addresses(sync)
        ok = sai2_brush_link._write_memory(
            sync._handle, addr_v, pack_field(fields[0]))
        ok = sai2_brush_link._write_memory(
            sync._handle, addr_s, pack_field(fields[1])) and ok
        if not grey:
            ok = sai2_brush_link._write_memory(
                sync._handle, addr_h,
                pack_field(fields[2])) and ok
        return ok

    @staticmethod
    def _trigger_repaint(controls: dict) -> None:
        """Two cross-control moves: SAI repaints only on a *changed* position."""
        wheel = controls.get("wheel")
        tracks = controls.get("tracks") or {}
        track = tracks.get("r") or next(iter(tracks.values()), None)
        if wheel:
            _user32.PostMessageW(wheel, WM_MOUSEMOVE, 0, ((100 << 16) | 100))
            time.sleep(0.05)
            if not track:
                _user32.PostMessageW(wheel, WM_MOUSEMOVE, 0, ((100 << 16) | 101))
        if track:
            _user32.PostMessageW(track, WM_MOUSEMOVE, 0, ((18 << 16) | 100))
