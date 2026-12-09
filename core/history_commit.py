"""SAI2-style stroke-committed color history state machine & pointer qualifier.

When ``historyRecordOnStroke`` is enabled, selecting or adjusting colors
(wheel, sliders, LAB plane, mixer, global eyedropper, external color wheel,
or clicking an older history swatch) updates the active brush color without
immediately mutating the Color History grid.  The active color is committed
to history only after the user actually draws a stroke on a drawing-app
canvas.

Design invariants
-----------------
1. Pure state machine (:class:`HistoryCommitController`) with zero Qt widget
   dependencies and injectable clock, so every edge case is unit-testable
   deterministically without a live Windows desktop.
2. OS probing (:func:`probe_win32_pointer_target` and
   :func:`probe_win32_capture_stroke`) is strictly read-only and non-blocking:
   never runs inside ``WH_MOUSE_LL``, never calls cross-process ``SendMessage``
   or ``AttachThreadInput``, and never touches focus or Wintab contexts.
3. Multi-layer false-positive rejection:
   - Own-process windows (MainWindow, FloatingPanelWindow, panel grip drags,
     Settings, QMenu, PickerOverlay) are rejected at press time so dragging a
     grip or tearing off a floating panel onto the canvas never triggers a
     stroke commit.
   - Shell/taskbar/desktop, known non-drawing apps (browsers/chat/editors),
     popup menus, modal dialogs, non-client borders/title bars, and small
     Win32 child controls (SAI2 buttons/swatches/sliders) are rejected.
   - Disqualifying modifiers (Alt eyedropper, Ctrl move/zoom, Space pan,
     Win key) are rejected, while Shift (straight-line brush stroke) is
     allowed.
   - External color changes arriving during a press or short post-release
     settle window cancel the candidate, preventing drawing-app built-in
     color wheels / swatches / eyedropper tools from false-committing.
4. Wintab-only fallback: for tablet drivers that suppress ``WM_LBUTTONDOWN`` /
   ``VK_LBUTTON`` over Wintab canvases, ``GetGUIThreadInfo().hwndCapture``
   transitions (only while ``VK_LBUTTON`` is UP and no ``WH_MOUSE_LL`` press
   is active) catch canvas strokes without duplicating normal clicks.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
import sys
import time
from typing import Callable

from core import foreground

try:
    from core import input_zones
except Exception:
    input_zones = None


# Standalone painting apps recognized for stroke commits when not connected to
# one of Colorink's built-in sync channels. Kept strictly local to stroke
# qualification so ``core.foreground._DRAWING_APP_MODES`` (which drives auto
# sync switching and ``onlyShowInCsp``) stays untouched.
_EXTRA_CANVAS_APP_MARKERS = (
    "krita",
    "medibangpaint",
    "firealpaca",
    "rebelle",
    "aseprite",
    "sketchbook",
    "opencanvas",
    "gimp",
    "painter",
    "affinityphoto",
    "affinitydesigner",
    "mypaint",
    "paintstudio",
    "artrage",
    "procreate",
    "ibispaint",
    "blender",
)

# Standard Win32 UI chrome child-window classes that are never a drawing canvas.
_UI_CONTROL_CLASSES = frozenset({
    "button",
    "edit",
    "richedit",
    "richedit20w",
    "richedit50w",
    "combobox",
    "combolbox",
    "listbox",
    "scrollbar",
    "static",
    "systabcontrol32",
    "toolbarwindow32",
    "msctls_trackbar32",
    "msctls_updown32",
    "msctls_statusbar32",
    "sysheader32",
    "systreeview32",
    "syslistview32",
    "rebarwindow32",
    "mdiclient",
    "tooltips_class32",
})

# Window classes representing popup menus or modal dialogs.
_MENU_OR_DIALOG_CLASSES = frozenset({
    "#32768",  # Win32 standard menu
    "#32770",  # Win32 modal dialog (File Open/Save, Color dialog, etc.)
    "#32769",  # Desktop window
    "#32771",  # Task switch window
    "#32772",  # Icon title
})

# Child Win32 controls smaller than this on either axis are treated as UI
# widgets (buttons, swatches, sliders, tabs) rather than a drawing canvas.
MIN_CHILD_CANVAS_SIDE_PX = 80

# Travel distance (px) and press duration (s) thresholds separating a quick
# stationary tap (could be a single-click swatch/eyedropper) from an
# unmistakable brush drag stroke.
DRAG_TRAVEL_THRESHOLD_PX = 6.0
DRAG_DURATION_THRESHOLD_SEC = 0.12

# Post-release settle windows (ms) giving external sync polling time to report
# a color change if the click actually hit the drawing app's own color picker
# or Eyedropper tool.
# - SAI2 / CSP / UDM / Companion keep polling while the mouse button is down,
#   so a drag already saw any color change before release; only short taps wait.
# - Photoshop / PhotoCraft deliberately pause read-back while VK_LBUTTON is
#   pressed (painting protection in core.memory_sync), so even drags wait
#   briefly after button-up.
TAP_SETTLE_DELAY_MS = 180
PAUSED_POLL_SETTLE_DELAY_MS = 240

_PAUSED_POLL_SYNC_MODES = frozenset({"ps", "photocraft"})

# Virtual-key codes for modifier probing.
_VK_LBUTTON = 0x01
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_MENU = 0x12      # Alt
_VK_SPACE = 0x20
_VK_LWIN = 0x5B
_VK_RWIN = 0x5C

# GUITHREADINFO flags matching Win32 modal/menu/move-size states.
_GUI_INMOVESIZE = 0x0002
_GUI_INMENUMODE = 0x0004
_GUI_POPUPMENUMODE = 0x0010
_GUI_SYSTEMMENUMODE = 0x0008
_GUI_BUSY_FLAGS = (
    _GUI_INMOVESIZE | _GUI_INMENUMODE | _GUI_POPUPMENUMODE | _GUI_SYSTEMMENUMODE
)

# Small process-exe cache keyed by PID to keep pointer-target probing fast.
_EXE_CACHE_MAX = 64
_pid_exe_cache: dict[int, str] = {}


@dataclass(frozen=True)
class PointerTargetSnapshot:
    """Immutable OS snapshot captured at the instant of a left-button event."""

    action: str                      # "down" | "up"
    x: int | None = None             # physical screen X (from MSLLHOOKSTRUCT.pt)
    y: int | None = None             # physical screen Y (from MSLLHOOKSTRUCT.pt)
    mono_ts: float = 0.0
    alt_down: bool = False
    ctrl_down: bool = False
    space_down: bool = False
    win_down: bool = False
    shift_down: bool = False
    is_own_process: bool = False
    is_shell: bool = False
    is_menu_or_dialog: bool = False
    in_client_area: bool = True
    is_small_child_control: bool = False
    is_ui_control_class: bool = False
    root_pid: int = 0
    root_hwnd: int = 0
    child_hwnd: int = 0
    exe_name: str = ""
    title: str = ""
    win_class: str = ""


@dataclass(frozen=True)
class CommitDecision:
    """Outcome returned by :class:`HistoryCommitController` to the GUI host."""

    action: str                      # "none" | "commit" | "defer" | "cancel_defer"
    rgb: tuple[int, int, int] | None = None
    delay_ms: int = 0
    reason: str = ""


@dataclass
class _ArmedPress:
    color_at_press: tuple[int, int, int]
    down_x: int | None
    down_y: int | None
    down_mono: float
    root_pid: int
    color_changed: bool = False


@dataclass
class _DeferredCommit:
    rgb: tuple[int, int, int]
    created_mono: float
    was_drag: bool


def _is_extra_canvas_app(exe_name: str) -> bool:
    """True when *exe_name* matches a known standalone painting application."""
    if not exe_name:
        return False
    base = os.path.basename(exe_name).lower()
    stem = base[:-4] if base.endswith(".exe") else base
    return any(marker in stem for marker in _EXTRA_CANVAS_APP_MARKERS)


def _has_disqualifying_modifier(snapshot: PointerTargetSnapshot) -> bool:
    """Modifiers that repurpose left-click away from painting.

    Alt = eyedropper, Ctrl = layer move/zoom/select, Space = canvas pan,
    Win = OS shortcut.  Shift is intentionally ALLOWED because Shift+Click
    draws straight brush lines in SAI2, CSP, and Photoshop.
    """
    return bool(
        snapshot.alt_down
        or snapshot.ctrl_down
        or snapshot.space_down
        or snapshot.win_down
    )


def qualify_canvas_target(
    snapshot: PointerTargetSnapshot,
    *,
    active_sync_pid: int | None = None,
) -> bool:
    """Return True iff *snapshot* looks like a valid drawing-canvas target."""
    if _has_disqualifying_modifier(snapshot):
        return False
    if snapshot.is_own_process:
        return False
    if snapshot.is_shell:
        return False
    if snapshot.is_menu_or_dialog:
        return False
    if not snapshot.in_client_area:
        return False
    if snapshot.is_small_child_control or snapshot.is_ui_control_class:
        return False

    # 1. Explicit connected sync target PID is authoritative.
    if active_sync_pid and snapshot.root_pid and int(snapshot.root_pid) == int(active_sync_pid):
        return True

    # 2. Recognized drawing applications (SAI/SAI2, CSP, UDM, PS, PhotoCraft).
    if foreground.identify_drawing_app(
        exe_name=snapshot.exe_name,
        title=snapshot.title,
        win_class=snapshot.win_class,
    ) is not None:
        return True

    # 3. Never accept known non-drawing apps (browsers, shells, editors, chat).
    if foreground.is_known_non_drawing_exe(snapshot.exe_name):
        return False
    if foreground.is_known_non_drawing_class(snapshot.win_class):
        return False

    # 4. Standalone painting apps (Krita, Rebelle, MediBang, Aseprite, etc.)
    #    are accepted when they aren't shadowed by an active sync connection.
    if _is_extra_canvas_app(snapshot.exe_name):
        return True

    return False


def _resolve_exe_cached(pid: int) -> str:
    if not pid:
        return ""
    cached = _pid_exe_cache.get(pid)
    if cached is not None:
        return cached
    exe = foreground._resolve_process_exe(int(pid))
    if exe:
        if len(_pid_exe_cache) >= _EXE_CACHE_MAX:
            _pid_exe_cache.clear()
        _pid_exe_cache[pid] = exe
    return exe


def _key_down_win32(user32, vk: int) -> bool:
    try:
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)
    except Exception:
        return False


def probe_win32_pointer_target(
    action: str,
    x: int | None,
    y: int | None,
    *,
    own_pid: int | None = None,
) -> PointerTargetSnapshot:
    """Inspect the OS window & modifier state at physical screen ``(x, y)``.

    Safe to call on the ``mouse`` library's worker thread (outside
    ``WH_MOUSE_LL``).  Uses strictly non-blocking Win32 geometry/metadata
    queries; never sends cross-process messages or touches focus/Wintab.
    """
    mono_now = time.monotonic()
    if sys.platform != "win32":
        return PointerTargetSnapshot(action=action, x=x, y=y, mono_ts=mono_now)

    try:
        import ctypes
        from ctypes import wintypes
        import win32gui
        import win32process
    except Exception:
        return PointerTargetSnapshot(action=action, x=x, y=y, mono_ts=mono_now)

    user32 = ctypes.windll.user32
    alt_down = _key_down_win32(user32, _VK_MENU)
    ctrl_down = _key_down_win32(user32, _VK_CONTROL)
    space_down = _key_down_win32(user32, _VK_SPACE)
    win_down = _key_down_win32(user32, _VK_LWIN) or _key_down_win32(user32, _VK_RWIN)
    shift_down = _key_down_win32(user32, _VK_SHIFT)

    if x is None or y is None:
        try:
            pt = wintypes.POINT()
            if user32.GetCursorPos(ctypes.byref(pt)):
                x, y = int(pt.x), int(pt.y)
        except Exception:
            pass

    if x is None or y is None:
        return PointerTargetSnapshot(
            action=action,
            x=None,
            y=None,
            mono_ts=mono_now,
            alt_down=alt_down,
            ctrl_down=ctrl_down,
            space_down=space_down,
            win_down=win_down,
            shift_down=shift_down,
        )

    px, py = int(x), int(y)
    my_pid = os.getpid() if own_pid is None else int(own_pid)

    # Shell / taskbar / tray check (reuses Colorink's cached taskbar rects).
    is_shell = False
    if input_zones is not None:
        try:
            if input_zones.is_available() and input_zones.should_ignore(px, py):
                is_shell = True
        except Exception:
            pass

    hwnd = 0
    try:
        hwnd = int(win32gui.WindowFromPoint((px, py)) or 0)
    except Exception:
        hwnd = 0

    if not hwnd:
        return PointerTargetSnapshot(
            action=action,
            x=px,
            y=py,
            mono_ts=mono_now,
            alt_down=alt_down,
            ctrl_down=ctrl_down,
            space_down=space_down,
            win_down=win_down,
            shift_down=shift_down,
            is_shell=True,
            in_client_area=False,
        )

    GA_ROOT = 2
    try:
        root_hwnd = int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)
    except Exception:
        root_hwnd = hwnd

    try:
        root_tid, root_pid = win32process.GetWindowThreadProcessId(root_hwnd)
        root_tid = int(root_tid or 0)
        root_pid = int(root_pid or 0)
    except Exception:
        root_tid, root_pid = 0, 0

    is_own = bool(root_pid and root_pid == my_pid)
    if is_own:
        return PointerTargetSnapshot(
            action=action,
            x=px,
            y=py,
            mono_ts=mono_now,
            alt_down=alt_down,
            ctrl_down=ctrl_down,
            space_down=space_down,
            win_down=win_down,
            shift_down=shift_down,
            is_own_process=True,
            root_pid=root_pid,
            root_hwnd=root_hwnd,
            child_hwnd=hwnd,
        )

    try:
        child_cls = (win32gui.GetClassName(hwnd) or "").strip()
    except Exception:
        child_cls = ""
    try:
        root_cls = child_cls if root_hwnd == hwnd else (win32gui.GetClassName(root_hwnd) or "").strip()
    except Exception:
        root_cls = child_cls
    try:
        title = win32gui.GetWindowText(root_hwnd) or ""
    except Exception:
        title = ""

    child_cls_lower = child_cls.lower()
    root_cls_lower = root_cls.lower()

    is_menu_or_dialog = bool(
        child_cls_lower in _MENU_OR_DIALOG_CLASSES
        or root_cls_lower in _MENU_OR_DIALOG_CLASSES
        or foreground._is_popup_menu_class(child_cls, same_process=True)
        or foreground._is_popup_menu_class(root_cls, same_process=True)
    )
    if not is_menu_or_dialog and root_tid:
        try:
            if foreground.is_drawing_app_menu_open(
                root_hwnd,
                tid=root_tid,
                pid=root_pid,
                win32gui_module=win32gui,
                win32process_module=win32process,
            ):
                is_menu_or_dialog = True
        except Exception:
            pass

    # Client-area bounds check on root window (excludes title bar / resize
    # frame / native menu bar without sending cross-process WM_NCHITTEST).
    in_client_area = True
    try:
        cl, ct, cr, cb = win32gui.GetClientRect(root_hwnd)
        sl, st = win32gui.ClientToScreen(root_hwnd, (cl, ct))
        sr, sb = win32gui.ClientToScreen(root_hwnd, (cr, cb))
        in_client_area = (sl <= px < sr) and (st <= py < sb)
    except Exception:
        in_client_area = True

    # Child control filtering: tiny child windows (SAI2 swatches/buttons/
    # sliders/tabs) and standard Win32 UI classes are never a drawing canvas.
    is_small_child = False
    is_ui_cls = False
    if hwnd != root_hwnd:
        if child_cls_lower in _UI_CONTROL_CLASSES:
            is_ui_cls = True
        try:
            cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
            cw, ch = int(cr - cl), int(cb - ct)
            if cw < MIN_CHILD_CANVAS_SIDE_PX or ch < MIN_CHILD_CANVAS_SIDE_PX:
                is_small_child = True
        except Exception:
            pass

    exe_name = _resolve_exe_cached(root_pid)

    return PointerTargetSnapshot(
        action=action,
        x=px,
        y=py,
        mono_ts=mono_now,
        alt_down=alt_down,
        ctrl_down=ctrl_down,
        space_down=space_down,
        win_down=win_down,
        shift_down=shift_down,
        is_own_process=False,
        is_shell=is_shell,
        is_menu_or_dialog=is_menu_or_dialog,
        in_client_area=in_client_area,
        is_small_child_control=is_small_child,
        is_ui_control_class=is_ui_cls,
        root_pid=root_pid,
        root_hwnd=root_hwnd,
        child_hwnd=hwnd,
        exe_name=exe_name,
        title=title,
        win_class=root_cls,
    )


def probe_win32_capture_stroke(
    *,
    own_pid: int | None = None,
    active_sync_pid: int | None = None,
) -> tuple[bool, int]:
    """Read-only Wintab-only fallback probe via ``GetGUIThreadInfo``.

    Returns ``(capturing, capture_hwnd)``.  Deliberately returns ``(False, 0)``
    whenever ``VK_LBUTTON`` is physically pressed so it NEVER overlaps or
    duplicates strokes already observed by the ``WH_MOUSE_LL`` path.
    """
    if sys.platform != "win32":
        return (False, 0)
    try:
        import ctypes
        import win32gui
        import win32process
    except Exception:
        return (False, 0)

    user32 = ctypes.windll.user32
    # If VK_LBUTTON is down, the low-level mouse hook handles this gesture.
    if _key_down_win32(user32, _VK_LBUTTON):
        return (False, 0)
    if (
        _key_down_win32(user32, _VK_MENU)
        or _key_down_win32(user32, _VK_CONTROL)
        or _key_down_win32(user32, _VK_SPACE)
        or _key_down_win32(user32, _VK_LWIN)
        or _key_down_win32(user32, _VK_RWIN)
    ):
        return (False, 0)

    try:
        fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
        if not fg_hwnd:
            return (False, 0)
        tid, pid = win32process.GetWindowThreadProcessId(fg_hwnd)
        tid, pid = int(tid or 0), int(pid or 0)
    except Exception:
        return (False, 0)

    my_pid = os.getpid() if own_pid is None else int(own_pid)
    if not pid or pid == my_pid or not tid:
        return (False, 0)

    exe_name = _resolve_exe_cached(pid)
    try:
        title = win32gui.GetWindowText(fg_hwnd) or ""
        win_class = (win32gui.GetClassName(fg_hwnd) or "").strip()
    except Exception:
        title, win_class = "", ""

    is_target = bool(
        (active_sync_pid and pid == int(active_sync_pid))
        or foreground.identify_drawing_app(exe_name=exe_name, title=title, win_class=win_class) is not None
        or _is_extra_canvas_app(exe_name)
    )
    if not is_target:
        return (False, 0)

    info = foreground._GUITHREADINFO()
    info.cbSize = ctypes.sizeof(foreground._GUITHREADINFO)
    if not user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
        return (False, 0)
    if int(info.flags) & _GUI_BUSY_FLAGS:
        return (False, 0)
    cap = int(info.hwndCapture or 0)
    if not cap:
        return (False, 0)

    # Reject small Win32 child controls (sliders/buttons/scrollbars).
    if cap != fg_hwnd:
        try:
            cap_cls = (win32gui.GetClassName(cap) or "").strip().lower()
            if cap_cls in _UI_CONTROL_CLASSES or cap_cls in _MENU_OR_DIALOG_CLASSES:
                return (False, 0)
            cl, ct, cr, cb = win32gui.GetClientRect(cap)
            if (cr - cl) < MIN_CHILD_CANVAS_SIDE_PX or (cb - ct) < MIN_CHILD_CANVAS_SIDE_PX:
                return (False, 0)
        except Exception:
            return (False, 0)

    return (True, cap)


class HistoryCommitController:
    """Pure state machine deciding when a color should commit to Color History."""

    def __init__(
        self,
        *,
        record_on_stroke: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._record_on_stroke: bool = bool(record_on_stroke)
        self._clock = clock
        self._armed: _ArmedPress | None = None
        self._deferred: _DeferredCommit | None = None
        self._capture_armed_rgb: tuple[int, int, int] | None = None
        self._capture_hwnd: int = 0
        self._capture_color_changed: bool = False

    @property
    def record_on_stroke(self) -> bool:
        return self._record_on_stroke

    @property
    def press_armed(self) -> bool:
        return self._armed is not None

    @property
    def has_deferred_commit(self) -> bool:
        return self._deferred is not None

    def set_record_on_stroke(self, enabled: bool) -> bool:
        """Toggle mode. Returns True if any pending deferred timer should cancel."""
        flag = bool(enabled)
        if flag == self._record_on_stroke:
            return False
        self._record_on_stroke = flag
        return self.reset_gesture_state()

    def should_record_immediately(self) -> bool:
        return not self._record_on_stroke

    def reset_gesture_state(self) -> bool:
        """Clear in-flight press, capture, and deferred settle state.

        Returns True iff a deferred commit timer was active and should be stopped.
        """
        had_deferred = self._deferred is not None
        self._armed = None
        self._deferred = None
        self._capture_armed_rgb = None
        self._capture_hwnd = 0
        self._capture_color_changed = False
        return had_deferred

    def note_external_color_changed(self, rgb: tuple[int, int, int] | None = None) -> CommitDecision:
        """The drawing app changed its color (wheel, swatch, Alt/tool eyedropper).

        Cancels any active press candidate or post-release settle timer so
        picking a color inside the drawing app is never misclassified as a
        brush stroke.
        """
        _ = rgb
        if self._armed is not None:
            self._armed.color_changed = True
        if self._capture_armed_rgb is not None:
            self._capture_color_changed = True
        if self._deferred is not None:
            self._deferred = None
            return CommitDecision(action="cancel_defer", reason="external_color_changed")
        return CommitDecision(action="none")

    def note_local_color_change_started(self) -> CommitDecision:
        """User began picking a new color inside Colorink.

        If a genuine canvas stroke just completed and is waiting in its brief
        settle window, flush it immediately *before* Colorink overwrites the
        active slot with the newly picked color so the just-drawn color is not
        lost.
        """
        self._armed = None
        self._capture_armed_rgb = None
        self._capture_hwnd = 0
        self._capture_color_changed = False
        if self._deferred is not None:
            pending = self._deferred
            self._deferred = None
            return CommitDecision(
                action="commit",
                rgb=pending.rgb,
                reason="flush_before_local_edit",
            )
        return CommitDecision(action="none")

    def on_settle_timeout(self, *, transparent: bool = False) -> CommitDecision:
        """Settle timer expired without an external color change → commit."""
        pending = self._deferred
        self._deferred = None
        if pending is None or not self._record_on_stroke or transparent:
            return CommitDecision(action="none")
        return CommitDecision(action="commit", rgb=pending.rgb, reason="settled")

    def on_pointer_event(
        self,
        snapshot: PointerTargetSnapshot,
        *,
        current_rgb: tuple[int, int, int],
        active_sync_pid: int | None = None,
        sync_mode: str = "",
        sync_connected: bool = False,
        busy: bool = False,
        transparent: bool = False,
    ) -> CommitDecision:
        """Process a global left-button press or release snapshot."""
        if not self._record_on_stroke:
            return CommitDecision(action="none")

        now = snapshot.mono_ts if snapshot.mono_ts > 0.0 else self._clock()

        if snapshot.action == "down":
            # A real WH_MOUSE_LL press supersedes any capture-fallback gesture.
            self._capture_armed_rgb = None
            self._capture_hwnd = 0
            self._capture_color_changed = False

            # If a prior stroke is in its settle timer and the user starts a
            # brand-new gesture, commit the prior stroke only if the new press
            # is clearly an independent gesture (e.g. clicking inside Colorink
            # or starting a new canvas stroke); if a new press is an Alt-pick,
            # flushing a prior completed drag preserves the drag color!
            flushed: CommitDecision | None = None
            if self._deferred is not None:
                prev = self._deferred
                self._deferred = None
                if (prev.was_drag or snapshot.is_own_process) and not transparent:
                    flushed = CommitDecision(
                        action="commit",
                        rgb=prev.rgb,
                        reason="flush_prior_stroke_on_next_down",
                    )
                else:
                    flushed = CommitDecision(action="cancel_defer", reason="superseded_by_down")

            self._armed = None
            if busy or transparent:
                return flushed or CommitDecision(action="none")
            if qualify_canvas_target(snapshot, active_sync_pid=active_sync_pid):
                self._armed = _ArmedPress(
                    color_at_press=(int(current_rgb[0]), int(current_rgb[1]), int(current_rgb[2])),
                    down_x=snapshot.x,
                    down_y=snapshot.y,
                    down_mono=now,
                    root_pid=snapshot.root_pid,
                )
            return flushed or CommitDecision(action="none")

        if snapshot.action == "up":
            armed = self._armed
            self._armed = None
            if armed is None:
                return CommitDecision(action="none")
            if armed.color_changed or busy or transparent:
                return CommitDecision(action="none", reason="cancelled")
            if _has_disqualifying_modifier(snapshot):
                return CommitDecision(action="none", reason="modifier_held_at_up")

            travel = 0.0
            if (
                armed.down_x is not None
                and armed.down_y is not None
                and snapshot.x is not None
                and snapshot.y is not None
            ):
                travel = math.hypot(snapshot.x - armed.down_x, snapshot.y - armed.down_y)
            duration = max(0.0, now - armed.down_mono)
            was_drag = (
                travel >= DRAG_TRAVEL_THRESHOLD_PX
                and duration >= DRAG_DURATION_THRESHOLD_SEC
            )

            # Decide whether to commit immediately or wait briefly for sync
            # read-back to rule out drawing-app color picker / eyedropper clicks.
            delay_ms = 0
            if sync_connected:
                if sync_mode in _PAUSED_POLL_SYNC_MODES:
                    delay_ms = PAUSED_POLL_SETTLE_DELAY_MS
                elif not was_drag:
                    delay_ms = TAP_SETTLE_DELAY_MS

            if delay_ms > 0:
                self._deferred = _DeferredCommit(
                    rgb=armed.color_at_press,
                    created_mono=now,
                    was_drag=was_drag,
                )
                return CommitDecision(
                    action="defer",
                    rgb=armed.color_at_press,
                    delay_ms=delay_ms,
                    reason="settle_sync_readback",
                )

            return CommitDecision(
                action="commit",
                rgb=armed.color_at_press,
                reason="stroke_complete",
            )

        return CommitDecision(action="none")

    def on_capture_poll(
        self,
        capturing: bool,
        capture_hwnd: int,
        *,
        current_rgb: tuple[int, int, int],
        sync_mode: str = "",
        sync_connected: bool = False,
        busy: bool = False,
        transparent: bool = False,
    ) -> CommitDecision:
        """Process a Wintab-only ``hwndCapture`` poll sample.

        Ignored whenever a ``WH_MOUSE_LL`` press is already armed.
        """
        if not self._record_on_stroke or self._armed is not None:
            self._capture_armed_rgb = None
            self._capture_hwnd = 0
            self._capture_color_changed = False
            return CommitDecision(action="none")

        if capturing:
            if self._capture_armed_rgb is None and not busy and not transparent:
                self._capture_armed_rgb = (
                    int(current_rgb[0]),
                    int(current_rgb[1]),
                    int(current_rgb[2]),
                )
                self._capture_hwnd = int(capture_hwnd)
                self._capture_color_changed = False
            return CommitDecision(action="none")

        # Capture released: commit if armed and color stayed stable.
        armed_rgb = self._capture_armed_rgb
        changed = self._capture_color_changed
        self._capture_armed_rgb = None
        self._capture_hwnd = 0
        self._capture_color_changed = False
        if armed_rgb is None or changed or busy or transparent:
            return CommitDecision(action="none")

        if sync_connected:
            delay_ms = (
                PAUSED_POLL_SETTLE_DELAY_MS
                if sync_mode in _PAUSED_POLL_SYNC_MODES
                else TAP_SETTLE_DELAY_MS
            )
            self._deferred = _DeferredCommit(
                rgb=armed_rgb,
                created_mono=self._clock(),
                was_drag=True,
            )
            return CommitDecision(
                action="defer",
                rgb=armed_rgb,
                delay_ms=delay_ms,
                reason="wintab_capture_settle",
            )

        return CommitDecision(action="commit", rgb=armed_rgb, reason="wintab_capture_complete")
