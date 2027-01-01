import os
import sys
import threading

import keyboard
import mouse as _mouse
from PyQt6.QtCore import QObject, pyqtSignal

from core import win_hotkey_hooks as _win_hooks
from core.config import normalize_hotkey
from core.logging_utils import get_logger

_logger = get_logger("hotkeys")

# Replace keyboard/mouse's broken Win32 listen() loops (NULL LPMSG() + inverted
# GetMessage + leaked HHOOK) before any listener thread starts.
_win_hooks.install_resilient_win_hooks()

# Zone gate for mouse-button hotkeys (taskbar / tray / shell flyouts fall
# through to the system). Imported defensively: if the module or pywin32 is
# missing, the gate degrades to "never filter" (fail-open).
try:
    from core import input_zones
except Exception:
    input_zones = None


class HotkeySignals(QObject):
    # Emits the configuration key name, e.g. "pickKey", "hideWindowKey", "followMouseKey"
    triggered = pyqtSignal(str)
    # Emits canonical mouse button name ("LeftButton", "RightButton", "MiddleButton")
    # on global DOWN/DOUBLE while outside-click watching is active for CSP popups.
    mouseClicked = pyqtSignal(str)
    # Emits a core.history_commit.PointerTargetSnapshot on global LEFT
    # press/release while SAI2-style stroke-committed history is enabled.
    strokePointerEvent = pyqtSignal(object)


hotkey_signals = HotkeySignals()


def get_hotkey_signals() -> HotkeySignals:
    global hotkey_signals
    try:
        hotkey_signals.objectName()
    except (RuntimeError, AttributeError):
        hotkey_signals = HotkeySignals()
    return hotkey_signals


_bound_hotkeys = {}
_bound_hotkey_removers = {}  # hotkey_type -> remover handle returned by keyboard.add_hotkey
# Hover-scoped hotkeys are matched directly against each KeyboardEvent's
# immutable press-time chord snapshot (rather than keyboard.add_hotkey's
# dequeue-time global _pressed_events) to eliminate multi-key queue-backlog races.
# Maps hotkey_type -> (target_chord, binding_seq).
_bound_hover_hotkeys: dict[str, tuple[frozenset[str], int]] = {}
_bound_hover_lock = threading.Lock()

# Hover-scoped shortcuts only act on fresh (non-auto-repeat) presses whose
# press-time pointer coordinates belong to a Colorink window.
_HOVER_SCOPED_HOTKEYS = frozenset({"toggleLabKey", "toggleLabLocalKey"})

_current_event_tls = threading.local()
_event_context_hook_installed = False


def _get_current_keyboard_event():
    """Return the KeyboardEvent currently being dispatched on this thread, if any."""
    return getattr(_current_event_tls, "event", None)


def _dispatch_hover_hotkeys(event) -> None:
    """Match registered hover-scoped hotkeys against ``event``'s press-time snapshot."""
    if getattr(event, "event_type", None) != "down":
        return
    if getattr(event, "_colorink_is_auto_repeat", False):
        return
    with _bound_hover_lock:
        if not _bound_hover_hotkeys:
            return
        items = list(_bound_hover_hotkeys.items())

    canon_key = getattr(event, "_colorink_canonical_key", None)
    if canon_key is None:
        canon_key = _win_hooks.canonicalize_key_name(
            getattr(event, "name", None),
            scan_code=getattr(event, "scan_code", None),
        )
    if not canon_key:
        return

    snapshot = getattr(event, "_colorink_pressed_snapshot", None)
    if snapshot is None:
        snap_keys: set[str] = {canon_key}
        pressed_map = getattr(keyboard, "_pressed_events", None)
        if isinstance(pressed_map, dict):
            lock = getattr(keyboard, "_pressed_events_lock", None)
            if lock is not None:
                with lock:
                    pressed_vals = list(pressed_map.values())
            else:
                pressed_vals = list(pressed_map.values())
            for pev in pressed_vals:
                pk = getattr(pev, "_colorink_canonical_key", None)
                if pk is None:
                    pk = _win_hooks.canonicalize_key_name(
                        getattr(pev, "name", None),
                        scan_code=getattr(pev, "scan_code", None),
                    )
                if pk:
                    snap_keys.add(pk)
        snapshot = frozenset(snap_keys)

    ev_seq = getattr(event, "_colorink_event_seq", None)
    matched_types = [
        htype
        for htype, (target_chord, binding_seq) in items
        if (ev_seq is None or ev_seq > binding_seq)
        and canon_key in target_chord
        and snapshot == target_chord
    ]
    if not matched_types:
        return

    raw_pos = getattr(event, "_colorink_cursor_pos", None)
    if raw_pos is _win_hooks.CURSOR_POS_FAILED:
        return
    if not _cursor_over_own_process(raw_pos):
        return

    signals = get_hotkey_signals()
    for htype in matched_types:
        signals.triggered.emit(htype)


def _ensure_event_context_hook() -> None:
    """Wrap ``keyboard._listener.pre_process_event`` once so hover-scoped
    hotkeys are matched from press-time immutable snapshots and every
    nonblocking hotkey callback can inspect the exact ``KeyboardEvent`` being
    processed.

    Wrapping ``pre_process_event`` guarantees the wrapper runs before any
    ``add_hotkey(..., suppress=False)`` callback, cleans up in ``finally``, and
    survives ``clear_all_hotkeys()`` / ``unhook_all_hotkeys()`` / ``unhook_all()``.
    """
    global _event_context_hook_installed
    listener = getattr(keyboard, "_listener", None)
    orig_pre_process = getattr(listener, "pre_process_event", None)
    if listener is None or not callable(orig_pre_process):
        return
    if getattr(orig_pre_process, "_colorink_ctx_wrapped", False):
        _event_context_hook_installed = True
        return

    def _wrapped_pre_process_event(event):
        ev_reset_epoch = getattr(event, "_colorink_reset_epoch", None)
        if (
            ev_reset_epoch is not None
            and ev_reset_epoch != _win_hooks.current_reset_epoch()
        ):
            return False
        prev = getattr(_current_event_tls, "event", None)
        _current_event_tls.event = event if hasattr(event, "event_type") else None
        try:
            _dispatch_hover_hotkeys(event)
            return orig_pre_process(event)
        finally:
            _current_event_tls.event = prev

    _wrapped_pre_process_event._colorink_ctx_wrapped = True
    listener.pre_process_event = _wrapped_pre_process_event
    _event_context_hook_installed = True


_ensure_event_context_hook()

_cursor_user32 = None


def _get_cursor_user32():
    """Return a private user32 WinDLL with 64-bit-safe cursor hit-test prototypes."""
    global _cursor_user32
    if _cursor_user32 is not None:
        return _cursor_user32
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _cursor_user32 = user32
    return user32


def _cursor_over_own_process(pos: tuple[int, int] | None = None) -> bool:
    """Return True if the Win32 window at ``pos`` (or live cursor) belongs to this process.

    Failure semantics:
    - Non-Win32 platforms or unexpected ctypes/Win32 exceptions fail open (``True``),
      so hover shortcuts degrade to the GUI-thread hit test.
    - Normal Win32 calls that cannot confirm an own-process window (``GetCursorPos``
      failing when ``pos is None``, ``WindowFromPoint`` returning 0, or
      ``GetWindowThreadProcessId`` returning 0 / ``pid == 0``) fail closed (``False``).
    """
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes

        user32 = _get_cursor_user32()
        pt = wintypes.POINT()
        if pos is not None:
            pt.x, pt.y = int(pos[0]), int(pos[1])
        elif not user32.GetCursorPos(ctypes.byref(pt)):
            return False
        hwnd = user32.WindowFromPoint(pt)
        if not hwnd:
            return False
        pid = wintypes.DWORD(0)
        tid = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not tid or not pid.value:
            return False
        return int(pid.value) == os.getpid()
    except Exception:
        return True

# Canonical mouse-button hotkey names (ui.hotkey_button) → mouse-lib button names.
_MOUSE_BUTTON_NAMES = {
    "RightButton": _mouse.RIGHT,
    "MiddleButton": _mouse.MIDDLE,
    "X1": _mouse.X,
    "X2": _mouse.X2,
}

_bound_mouse_hotkeys = {}  # hotkey_type -> handler (for unhook)
_bound_mouse_names = {}    # hotkey_type -> canonical button name (for dup check)

_OUTSIDE_CLICK_BUTTONS = {
    _mouse.LEFT: "LeftButton",
    _mouse.RIGHT: "RightButton",
    _mouse.MIDDLE: "MiddleButton",
}
_outside_click_handler = None
_stroke_watch_handler = None

# Module-level switch for the mouse-hotkey zone gate. Written by
# HotkeyMixin.update_hotkey_bindings() on every rebind (GUI thread), read by
# the mouse-library handler thread — a plain bool swap is atomic under the
# GIL, and reading it here avoids touching the disk config from the handler.
_zone_filter_enabled = True


def set_zone_filter_enabled(flag):
    """Enable/disable the shell-zone gate for mouse-button hotkeys.

    Called from the GUI thread on every hotkey rebind. Also kicks the
    background taskbar-rect refresh so the first gated click already has a
    snapshot to test against.
    """
    global _zone_filter_enabled
    _zone_filter_enabled = bool(flag)
    if _zone_filter_enabled and input_zones is not None:
        try:
            input_zones.start_background_refresh()
        except Exception:
            pass


def _zone_gate_active():
    """True when the zone gate should filter mouse-hotkey callbacks."""
    if not _zone_filter_enabled or input_zones is None:
        return False
    try:
        return input_zones.is_available()
    except Exception:
        return False

_WIN_BACKTICK_SCAN_CODE = 41  # Physical key left of '1' (0x29 / VK_OEM_3 on US/CN)

_RELIABLE_NORMAL_KEYS = frozenset(
    list("abcdefghijklmnopqrstuvwxyz0123456789`,")
    + [f"f{i}" for i in range(1, 25)]
    + [
        "ctrl", "shift", "alt", "windows",
        "space", "enter", "tab", "backspace", "esc",
        "delete", "insert", "left", "right", "up", "down",
        "page up", "page down", "home", "end",
    ]
)


def _parse_reliable_normal_chord(hotkey_str: str, normalized: str) -> frozenset[str] | None:
    """Return canonical chord for reliably parseable single-step normal hotkeys;
    return None for multi-step sequences or ambiguous/exotic keys (fail-open)."""
    if "," in normalized and normalized != "," and not normalized.endswith("+,"):
        return None
    # Reject empty segments around '+' (e.g. "+", "shift++", "shift + +", "ctrl++")
    # so literal '+' bindings never degrade into truncated modifier-only chords.
    if any(not part.strip() for part in normalized.split("+")):
        return None
    chord = _win_hooks.parse_hotkey_chord(hotkey_str)
    if not chord or not chord.issubset(_RELIABLE_NORMAL_KEYS):
        return None
    return chord


def _to_keyboard_hotkey(normalized: str):
    """Translate keys that ``keyboard.parse_hotkey`` cannot resolve directly.

    * Literal ',' is a multi-step sequence delimiter in ``keyboard``, so
      translate it to 'comma'.
    * Backtick ('`') can be missing from ``keyboard``'s name table on dead-key
      / non-US Windows layouts; fall back to scan code 41 (0x29) when direct
      lookup raises ValueError.
    """
    if normalized == ",":
        return "comma"
    if normalized.endswith("+,"):
        return normalized[:-1] + "comma"
    if sys.platform == "win32":
        if normalized == "`":
            return _WIN_BACKTICK_SCAN_CODE
        if normalized.endswith("+`"):
            parts = [p.strip() for p in normalized[:-2].split("+") if p.strip()]
            return (*parts, _WIN_BACKTICK_SCAN_CODE)
    return normalized


def bind_hotkey(hotkey_type: str, hotkey_str: str, force: bool = False):
    if not normalize_hotkey(hotkey_str):
        return

    # Normalize shortcut (e.g. "Ctrl+Shift+2" -> "ctrl+shift+2")
    normalized = hotkey_str.lower().strip()

    # 拒绝同一组合绑定到两个功能：keyboard 库以组合名为字典键，
    # 第二次 add_hotkey 会覆盖条目，第一个回调仍挂在钩子里删不掉，
    # 按键会同时触发两个功能。
    # force=True 仅用于不占用户槽位的硬编码兜底热键（__openSettings）：
    # 即使与用户组合撞车也必须注册成功，撞车时两个回调都会触发（可接受的兜底代价）。
    for other_type, other_key in _bound_hotkeys.items():
        if other_type != hotkey_type and other_key == normalized:
            if not force:
                _logger.warning("Refusing duplicate hotkey: %s -> %s (already bound to %s)",
                                hotkey_type, normalized, other_type)
                return
            _logger.warning("Forced hotkey %s -> %s collides with %s; both callbacks may fire",
                            hotkey_type, normalized, other_type)

    _ensure_event_context_hook()
    old_key = _bound_hotkeys.get(hotkey_type)
    old_remover = _bound_hotkey_removers.get(hotkey_type)

    if hotkey_type in _HOVER_SCOPED_HOTKEYS:
        target_chord = _win_hooks.parse_hotkey_chord(hotkey_str)
        if not target_chord:
            _logger.warning(
                "Failed to parse hover-scoped hotkey %s (%s)", hotkey_type, hotkey_str
            )
            return
        binding_seq = _win_hooks.current_event_seq()
        with _bound_hover_lock:
            _bound_hover_hotkeys[hotkey_type] = (target_chord, binding_seq)
        if old_remover is not None:
            try:
                keyboard.remove_hotkey(old_remover)
            except Exception:
                pass
            _bound_hotkey_removers.pop(hotkey_type, None)
        _bound_hotkeys[hotkey_type] = normalized
        listener = getattr(keyboard, "_listener", None)
        if listener is not None and hasattr(listener, "start_if_necessary"):
            listener.start_if_necessary()
        _win_hooks.ensure_hooks_alive(check_keyboard=True, check_mouse=False)
        _logger.debug(
            "Bound hover-scoped hotkey: %s -> %s (chord=%s)",
            hotkey_type,
            normalized,
            sorted(target_chord),
        )
        return

    binding_seq = _win_hooks.current_event_seq()
    target_chord = _parse_reliable_normal_chord(hotkey_str, normalized)

    def callback():
        ev = _get_current_keyboard_event()
        ev_seq = getattr(ev, "_colorink_event_seq", None)
        if ev_seq is not None and ev_seq <= binding_seq:
            return
        if target_chord is not None and ev is not None:
            snapshot = getattr(ev, "_colorink_pressed_snapshot", None)
            if snapshot is not None:
                canon_key = getattr(ev, "_colorink_canonical_key", None)
                if not canon_key:
                    canon_key = _win_hooks.canonicalize_key_name(
                        getattr(ev, "name", None),
                        scan_code=getattr(ev, "scan_code", None),
                    )
                if canon_key and (
                    canon_key not in target_chord or snapshot != target_chord
                ):
                    return
        get_hotkey_signals().triggered.emit(hotkey_type)

    # 先注册新键、成功后再移除旧键：新组合非法/失败时用户原来的
    # 可用热键不会被先删掉（旧实现先 remove 再 add，失败即丢失）。
    registered_key = normalized
    try:
        remover = keyboard.add_hotkey(normalized, callback, suppress=False)
    except ValueError as e:
        kb_key = _to_keyboard_hotkey(normalized)
        if kb_key == normalized:
            _logger.warning("Failed to bind global hotkey %s (%s): %s", hotkey_type, hotkey_str, e)
            return
        try:
            registered_key = kb_key
            remover = keyboard.add_hotkey(kb_key, callback, suppress=False)
        except Exception as e2:
            _logger.warning("Failed to bind global hotkey %s (%s): %s", hotkey_type, hotkey_str, e2)
            return
    except Exception as e:
        _logger.warning("Failed to bind global hotkey %s (%s): %s", hotkey_type, hotkey_str, e)
        return

    if old_remover is not None:
        try:
            keyboard.remove_hotkey(old_remover)
        except KeyError:
            # keyboard.add_hotkey's remover unhooks the step handler before
            # deleting _hotkeys[hotkey], which raises KeyError if an earlier
            # same-key rebind already popped that string key.
            pass
        except Exception:
            if callable(old_remover):
                try:
                    old_remover()
                except Exception:
                    pass
        if old_key == normalized:
            kb_hotkeys = getattr(keyboard, "_hotkeys", None)
            if isinstance(kb_hotkeys, dict) and registered_key not in kb_hotkeys:
                kb_hotkeys[registered_key] = remover
    elif old_key and old_key != normalized:
        try:
            keyboard.remove_hotkey(old_key)
        except Exception:
            try:
                keyboard.remove_hotkey(_to_keyboard_hotkey(old_key))
            except Exception:
                pass
    _bound_hotkeys[hotkey_type] = normalized
    _bound_hotkey_removers[hotkey_type] = remover
    _win_hooks.ensure_hooks_alive(check_keyboard=True, check_mouse=False)
    _logger.debug("Bound global hotkey: %s -> %s", hotkey_type, normalized)

def bind_mouse_hotkey(hotkey_type: str, hotkey_str: str):
    """Register a system-wide mouse-button hotkey (e.g. "X1", "MiddleButton").

    The click is not suppressed, so the app under the cursor still receives
    it. Emits the same ``hotkey_signals.triggered`` channel as keyboard
    hotkeys, so the main window handles both uniformly.
    """
    button = _MOUSE_BUTTON_NAMES.get(hotkey_str)
    if button is None:
        return

    for other_type, other_str in _bound_mouse_names.items():
        if other_type != hotkey_type and other_str == hotkey_str:
            _logger.warning("Refusing duplicate mouse hotkey: %s -> %s (already bound to %s)",
                            hotkey_type, hotkey_str, other_type)
            return

    old_handler = _bound_mouse_hotkeys.get(hotkey_type)

    def callback(*_args):
        # Zone gate: over the taskbar / tray / shell flyouts the click falls
        # through to the system untouched (we simply don't react), so native
        # context menus are never covered by our always-on-top panel. Any
        # gate error fails open (hotkey fires as before).
        try:
            if _zone_gate_active() and input_zones.ignore_at_cursor():
                return
        except Exception:
            pass
        get_hotkey_signals().triggered.emit(hotkey_type)

    try:
        # Listen for both DOWN and DOUBLE: on Windows ``mouse._winmouse``
        # turns a button-down into DOUBLE whenever *any* prior button event
        # (such as lifting a stylus tip = LEFT UP) happened within
        # GetDoubleClickTime(), which otherwise drops the first pen-button press.
        handler = _mouse.on_button(
            callback, buttons=(button,), types=(_mouse.DOWN, _mouse.DOUBLE)
        )
    except Exception as e:
        _logger.warning("Failed to bind mouse hotkey %s (%s): %s", hotkey_type, hotkey_str, e)
        return
    if old_handler is not None:
        try:
            _mouse.unhook(old_handler)
        except Exception:
            pass
    _bound_mouse_hotkeys[hotkey_type] = handler
    _bound_mouse_names[hotkey_type] = hotkey_str
    _win_hooks.ensure_hooks_alive(check_keyboard=False, check_mouse=True)
    _logger.debug("Bound global mouse hotkey: %s -> %s", hotkey_type, hotkey_str)


def is_outside_click_button(name: str | None) -> bool:
    # A bound button must only dispatch its hotkey, not dismiss + re-open.
    return name in _OUTSIDE_CLICK_BUTTONS.values() and name not in _bound_mouse_names.values()


def _outside_click_callback(event):
    if getattr(event, "event_type", None) not in (_mouse.DOWN, _mouse.DOUBLE):
        return
    btn_name = _OUTSIDE_CLICK_BUTTONS.get(getattr(event, "button", None))
    if not is_outside_click_button(btn_name):
        return
    get_hotkey_signals().mouseClicked.emit(btn_name)


def set_outside_click_watch_enabled(enabled: bool) -> None:
    """Install/remove the temporary global click listener for CSP-style popups."""
    global _outside_click_handler
    if enabled:
        if _outside_click_handler is not None:
            return
        try:
            _outside_click_handler = _mouse.hook(_outside_click_callback)
            _win_hooks.ensure_hooks_alive(check_keyboard=False, check_mouse=True)
        except Exception as e:
            _outside_click_handler = None
            _logger.warning("Failed to install outside-click watcher: %s", e)
    else:
        handler = _outside_click_handler
        _outside_click_handler = None
        if handler is not None:
            try:
                _mouse.unhook(handler)
            except Exception:
                pass


def _stroke_watch_callback(event):
    if getattr(event, "button", None) != _mouse.LEFT:
        return
    ev_type = getattr(event, "event_type", None)
    if ev_type in (_mouse.DOWN, _mouse.DOUBLE):
        action = "down"
    elif ev_type == _mouse.UP:
        action = "up"
    else:
        return
    try:
        from core.history_commit import probe_win32_pointer_target
        snapshot = probe_win32_pointer_target(
            action,
            getattr(event, "x", None),
            getattr(event, "y", None),
        )
        get_hotkey_signals().strokePointerEvent.emit(snapshot)
    except Exception:
        pass


def set_stroke_watch_enabled(enabled: bool) -> None:
    """Install/remove the global left-button watcher for stroke-committed history.

    Runs on the shared resilient ``WH_MOUSE_LL`` transport (fast-pathing out
    all move/wheel events) and stays independent of ``unbind_all()`` so panel
    grip drag/float/dock and hotkey rebinds never interrupt stroke detection.
    """
    global _stroke_watch_handler
    if enabled:
        if _stroke_watch_handler is not None:
            return
        try:
            _stroke_watch_handler = _mouse.hook(_stroke_watch_callback)
            _win_hooks.ensure_hooks_alive(check_keyboard=False, check_mouse=True)
        except Exception as e:
            _stroke_watch_handler = None
            _logger.warning("Failed to install stroke history watcher: %s", e)
    else:
        handler = _stroke_watch_handler
        _stroke_watch_handler = None
        if handler is not None:
            try:
                _mouse.unhook(handler)
            except Exception:
                pass


def reset_input_state() -> None:
    """Clear shadow pressed-key/modifier state (e.g. on lock/suspend/resume)."""
    _win_hooks.reset_input_state()


def are_hooks_alive() -> bool:
    """Return True iff every active OS hook thread is alive."""
    return _win_hooks.are_hooks_alive()


def recover_hooks(*, reason: str = "", wait: bool = False) -> bool:
    """Reset stuck key state and atomically reinstall active OS hooks."""
    return _win_hooks.recover_hooks(reason=reason, wait=wait)


def shutdown_hooks() -> None:
    """Stop managed OS hook loops, clear watchers, and release HHOOK handles."""
    set_outside_click_watch_enabled(False)
    set_stroke_watch_enabled(False)
    _win_hooks.shutdown_hooks()


def unbind_all():
    """Unbind user keyboard and mouse hotkeys without killing OS watchers.

    Popup outside-click watching and stroke-committed history watching own
    their own lifecycle; keeping them independent prevents panel grip
    tear-off/docking (which calls ``update_hotkey_bindings``) or settings
    reloads from silently breaking active popups or stroke detection.
    """
    keyboard.unhook_all()
    for handler in list(_bound_mouse_hotkeys.values()):
        try:
            _mouse.unhook(handler)
        except Exception:
            pass
    _bound_mouse_hotkeys.clear()
    _bound_mouse_names.clear()
    _bound_hotkeys.clear()
    _bound_hotkey_removers.clear()
    with _bound_hover_lock:
        _bound_hover_hotkeys.clear()
    # Do not call _win_hooks.reset_input_state() on ordinary hotkey rebinds:
    # preserving _active_down_ts / _active_down_keys ensures keys currently held
    # by the user (e.g. Space in CSP) remain tracked as held across rebinds.
    # Full input-state resets remain on sleep/lock recovery and shutdown_hooks().
    _logger.debug("Unbound all global hotkeys")
