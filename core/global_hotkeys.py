import sys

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

    old_key = _bound_hotkeys.get(hotkey_type)
    old_remover = _bound_hotkey_removers.get(hotkey_type)

    def callback():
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
    _win_hooks.reset_input_state()
    _logger.debug("Unbound all global hotkeys")
