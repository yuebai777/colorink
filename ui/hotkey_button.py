"""Hotkey capture button shared by the settings UI.

Supports keyboard keys and (optionally) mouse buttons as shortcut values, and
can be unbound ("无") so a default hotkey stops firing — see ``unbind()``.
Canonical mouse-button names live in ``MOUSE_BUTTON_NAME_BY_QT`` — the
single source of truth shared by the capture button (ui.settings_sidebar),
the in-app LAB-toggle shortcut (ui.main_window), and the hotkey-binding
guard in ``update_hotkey_bindings``.
"""

import sys
import weakref

from PyQt6 import sip
from PyQt6.QtCore import QAbstractNativeEventFilter, QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QPushButton

from core import i18n

if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as _wintypes
else:  # pragma: no cover - non-Windows platforms
    ctypes = None
    _wintypes = None

# UI name → (stored key, action, scope). Keep the existing config keys
# even though a local flip now works on groups of arbitrary modules.
HOTKEY_ACTIONS = {
    'hide': ('hideWindowKey', '显示 / 隐藏窗口', ''),
    'follow': ('followMouseKey', '移到鼠标位置', ''),
    'title_bar': ('toggleTitleBarKey', '标题栏显示/隐藏', ''),
    'lab_local': ('toggleLabLocalKey', '翻转当前组', '指针处'),
    'lab_toggle': ('toggleLabKey', '切换标签页', '指针处'),
    'lab_global': ('toggleLabGlobalKey', '主取色区翻面', '全局'),
    'wheel_tab_global': ('toggleWheelTabGlobalKey', '切换色轮标签', '全局'),
    'slider_tab_global': ('toggleSliderTabGlobalKey', '切换滑条标签', '全局'),
    'pick': ('pickKey', '全局取色', ''),
    'grayscale': ('grayscaleFilterKey', '全屏灰度滤镜', ''),
    'region_grayscale': ('regionGrayscaleKey', '区域灰度滤镜', ''),
    'inspection_picker': ('inspectionQuickPickerKey', '笔尖检视快选盘', ''),
    'color_undo': ('colorUndoKey', '撤销颜色编辑', ''),
    'color_redo': ('colorRedoKey', '重做颜色编辑', ''),
    'popup_main': ('popupMainWindowKey', '主窗口', ''),
}

# ── Canonical mouse-button hotkey names ────────────────────────────────

MOUSE_BUTTON_NAME_BY_QT = {
    Qt.MouseButton.RightButton: "RightButton",
    Qt.MouseButton.MiddleButton: "MiddleButton",
    Qt.MouseButton.XButton1: "X1",
    Qt.MouseButton.XButton2: "X2",
}

MOUSE_BUTTON_DISPLAY = {
    "RightButton": "鼠标右键",
    "MiddleButton": "鼠标中键",
    "X1": "鼠标侧键1",
    "X2": "鼠标侧键2",
}


def is_mouse_hotkey(hotkey: str) -> bool:
    """True when the value is a canonical mouse-button hotkey name."""
    return hotkey in MOUSE_BUTTON_DISPLAY


def display_hotkey(hotkey: str) -> str:
    """Human-readable label for a stored hotkey value."""
    return MOUSE_BUTTON_DISPLAY.get(hotkey, hotkey)


def refresh_hotkey_conflicts(slots: list[tuple[str, str, object]]) -> list[str]:
    """Highlight duplicates and report only conflicts editable on this page.

    A slot without a button reserves its binding for another settings page.
    """
    by_key = {}
    for name, raw, button in slots:
        if norm := raw.lower().strip():
            by_key.setdefault(norm, (display_hotkey(raw), []))[1].append((name, button))

    conflicts = []
    conflicting_buttons = set()
    for display, entries in by_key.values():
        if len(entries) < 2 or not any(button is not None for _, button in entries):
            continue
        conflicting_buttons.update(id(button) for _, button in entries if button is not None)
        conflicts.append(i18n.tr(
            "快捷键冲突：{key} 已用于 {slots}。请清除或更换重复的按键。",
            key=i18n.tr(display), slots=" / ".join(name for name, _ in entries),
        ))

    for _, _, button in slots:
        if button is None:
            continue
        conflict = id(button) in conflicting_buttons
        if bool(button.property("hotkeyConflict")) != conflict:
            button.setProperty("hotkeyConflict", conflict)
            style = button.style()
            style.unpolish(button)
            style.polish(button)
    return conflicts


# ── Global capture state ───────────────────────────────────────────────

_capture_active = False
_active_capture_refs: list[weakref.ref] = []


def capture_active() -> bool:
    """True while any HotkeyButton is waiting for a key/button press.

    The main-window event filter skips its LAB-toggle handling during
    capture, so a mouse press over the color wheel gets recorded instead of
    toggling the view (grabMouse redirects presses from anywhere).
    """
    return _capture_active


def _set_capture_active(active: bool):
    global _capture_active
    _capture_active = active


def _register_active_capture(button: "HotkeyButton") -> None:
    _unregister_active_capture(button)
    slot = getattr(button, "_native_filter_slot", None)

    def _on_ref_dead(dead_ref: weakref.ref) -> None:
        _on_button_destroyed(slot if isinstance(slot, list) else [None], dead_ref)

    _active_capture_refs.append(weakref.ref(button, _on_ref_dead))
    _set_capture_active(True)


def _unregister_active_capture(button: "HotkeyButton") -> None:
    alive: list[weakref.ref] = []
    for ref in _active_capture_refs:
        obj = ref()
        if obj is None or obj is button:
            continue
        try:
            if not sip.isdeleted(obj) and obj.waiting_for_key:
                alive.append(ref)
        except RuntimeError:
            pass
    _active_capture_refs[:] = alive
    _set_capture_active(bool(alive))


def _on_button_destroyed(slot: list, btn_ref: weakref.ref) -> None:
    _detach_native_filter(slot)
    alive: list[weakref.ref] = []
    removed = False
    for ref in _active_capture_refs:
        if ref is btn_ref:
            removed = True
            continue
        obj = ref()
        if obj is None:
            removed = True
            continue
        try:
            if not sip.isdeleted(obj) and obj.waiting_for_key:
                alive.append(ref)
            else:
                removed = True
        except RuntimeError:
            removed = True
    _active_capture_refs[:] = alive
    if removed and not alive:
        _set_capture_active(False)


def cancel_active_capture() -> bool:
    """Cancel any HotkeyButton currently holding mouse/keyboard grabs.

    Intended for sleep/lock/session-change or window-deactivation hooks so an
    active capture grab can never survive across desktop transitions. Returns
    True if at least one capturing button was cancelled.
    """
    cancelled = False
    refs = list(_active_capture_refs)
    _active_capture_refs.clear()
    for ref in refs:
        btn = ref()
        if btn is None:
            continue
        try:
            if not sip.isdeleted(btn) and btn.waiting_for_key:
                btn._cancel_capture()
                cancelled = True
        except RuntimeError:
            pass
    if _capture_active:
        _set_capture_active(False)
    return cancelled


_WM_SYSKEYDOWN = 0x0104
_WM_SYSCHAR = 0x0106
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_SPACE = 0x20
_VK_OEM_3 = 0xC0
_SCAN_BACKTICK = 41
_KF_REPEAT = 0x40000000

_HOTKEY_MODIFIER_MASK = (
    Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.AltModifier
    | Qt.KeyboardModifier.ShiftModifier
)


def format_win_alt_space_hotkey(get_key_state=None) -> str:
    """Build the canonical hotkey string for a Win32 WM_SYSKEYDOWN Space press.

    Windows routes Alt+Space (and Alt+Shift+Space) through WM_SYSKEYDOWN ->
    DefWindowProc(SC_KEYMENU) to open the system menu, bypassing Qt's
    keyPressEvent. Reading the synchronized thread key state preserves Ctrl
    and Shift alongside Alt in the same canonical order as ``parse_key_event``.
    """
    if get_key_state is None:
        if sys.platform != "win32" or ctypes is None:
            return "Alt+Space"
        get_key_state = ctypes.windll.user32.GetKeyState

    parts = []
    try:
        if get_key_state(_VK_CONTROL) & 0x8000:
            parts.append("Ctrl")
    except Exception:
        pass
    parts.append("Alt")
    try:
        if get_key_state(_VK_SHIFT) & 0x8000:
            parts.append("Shift")
    except Exception:
        pass
    parts.append("Space")
    return "+".join(parts)


def parse_key_event(event: QKeyEvent) -> str:
    """Convert a QKeyEvent into a hotkey string like "Ctrl+Shift+F5".

    Returns "" for a standalone modifier press or an unhandled key — nothing
    to bind. Shared by the settings capture button and the in-app LAB
    toggle shortcut (ui.main_window).
    """
    key = event.key()
    modifiers = event.modifiers()
    parts = []
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        parts.append("Ctrl")
    if modifiers & Qt.KeyboardModifier.AltModifier:
        parts.append("Alt")
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        parts.append("Shift")

    # Parse main key
    key_str = ""
    if Qt.Key.Key_F1 <= key <= Qt.Key.Key_F12:
        key_str = f"F{key - Qt.Key.Key_F1 + 1}"
    elif Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        key_str = chr(key)
    elif key == Qt.Key.Key_Space:
        key_str = "Space"
    elif key == Qt.Key.Key_Tab:
        key_str = "Tab"
    elif key == Qt.Key.Key_Return or key == Qt.Key.Key_Enter:
        key_str = "Enter"
    elif key == Qt.Key.Key_Backspace:
        key_str = "Backspace"
    elif key == Qt.Key.Key_Delete:
        key_str = "Delete"
    elif key == Qt.Key.Key_Left:
        key_str = "Left"
    elif key == Qt.Key.Key_Right:
        key_str = "Right"
    elif key == Qt.Key.Key_Up:
        key_str = "Up"
    elif key == Qt.Key.Key_Down:
        key_str = "Down"
    elif key in (Qt.Key.Key_QuoteLeft, Qt.Key.Key_AsciiTilde, Qt.Key.Key_Dead_Grave):
        # Backtick key: Qt reports Key_QuoteLeft unshifted, Key_AsciiTilde with
        # Shift, and Key_Dead_Grave on dead-key layouts. Store "`" so "Shift+`"
        # matches the keyboard hook's physical backtick key consistently.
        key_str = "`"
    elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        key_str = chr(key)
    elif modifiers & Qt.KeyboardModifier.ShiftModifier and 0x30 <= event.nativeVirtualKey() <= 0x39:
        # On Windows Qt may report "!" for Shift+1. Bind the underlying
        # number-row key so the keyboard hook and settings agree.
        key_str = chr(event.nativeVirtualKey())
    elif (sys.platform == "win32"
          and event.nativeVirtualKey() == _VK_OEM_3
          and event.nativeScanCode() in (0, _SCAN_BACKTICK)):
        # Windows VK_OEM_3 (the `/~ key): some layouts / IME states report a
        # different Qt key (e.g. shifted symbol or middle dot). Requiring scan
        # code 41 (0x29, or 0 for synthetic events) avoids matching UK's
        # apostrophe key, which also uses VK_OEM_3 on scan code 40.
        key_str = "`"

    if not key_str:
        return ""

    parts.append(key_str)
    return "+".join(parts)


def _detach_native_filter(slot: list) -> None:
    flt = slot[0]
    if flt is None:
        return
    slot[0] = None
    app = QApplication.instance()
    if app is not None:
        try:
            app.removeNativeEventFilter(flt)
        except Exception:
            pass


class _AltSpaceCaptureFilter(QAbstractNativeEventFilter):
    """Record Alt+Space combos while a HotkeyButton is capturing on Windows.

    Windows delivers Alt+Space (and Alt+Shift+Space) as WM_SYSKEYDOWN and lets
    DefWindowProc turn it into the window's system menu (SC_KEYMENU), so Qt
    never sends a keyPressEvent for it. Swallowing WM_SYSKEYDOWN before
    TranslateMessage blocks the system menu and binds the full combo directly.
    """

    def __init__(self, button: "HotkeyButton"):
        super().__init__()
        self._button_ref = weakref.ref(button)
        self._pending = False

    def nativeEventFilter(self, eventType, message):
        button = self._button_ref()
        if button is None or sip.isdeleted(button):
            return False, 0
        try:
            if not button.waiting_for_key:
                return False, 0
        except RuntimeError:
            return False, 0
        if bytes(eventType) != b"windows_generic_MSG" or not message or _wintypes is None:
            return False, 0
        try:
            msg = _wintypes.MSG.from_address(int(message))
            msg_id = int(msg.message)
            wparam = int(msg.wParam)
            if msg_id == _WM_SYSKEYDOWN and wparam == _VK_SPACE:
                # Swallow repeats too so holding Alt+Space never leaks into
                # DefWindowProc before the deferred capture callback runs.
                if not self._pending and not (int(msg.lParam) & _KF_REPEAT):
                    self._pending = True
                    hotkey = format_win_alt_space_hotkey()
                    btn_ref = weakref.ref(button)

                    def _deliver(hk=hotkey, ref=btn_ref):
                        btn = ref()
                        if btn is None:
                            return
                        try:
                            btn._finish_native_capture(hk)
                        except RuntimeError:
                            pass

                    # Finish on the next loop turn: releasing keyboard/mouse
                    # grabs inside native message dispatch is unsafe.
                    QTimer.singleShot(0, _deliver)
                return True, 0
            if msg_id == _WM_SYSCHAR and wparam == _VK_SPACE:
                return True, 0
        except Exception:
            pass
        return False, 0


class HotkeyButton(QPushButton):
    """Push button that captures the next key/button press as a hotkey string."""

    hotkeyChanged = pyqtSignal(str)
    recordingStarted = pyqtSignal()

    def __init__(self, hotkey_type, initial_val, parent=None, allow_mouse=False):
        super().__init__(parent)
        self.hotkey_type = hotkey_type
        self.allow_mouse = allow_mouse
        self.val = initial_val
        self.setText(i18n.tr(display_hotkey(initial_val)) if initial_val else i18n.tr("未绑定"))
        self.waiting_for_key = False
        self._native_filter_slot = [None]
        fin = weakref.finalize(self, _detach_native_filter, self._native_filter_slot)
        fin.atexit = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # Keep a comfortable minimum width for hotkey labels.
        self.setMinimumWidth(90)

    def mousePressEvent(self, event):
        if self.waiting_for_key:
            # Mouse capture redirects even clicks outside this button here.
            if event.button() == Qt.MouseButton.LeftButton:
                self._cancel_capture()
                return
            # Capturing: record the pressed mouse button (when allowed) or
            # keep waiting for a keyboard key.
            if self.allow_mouse:
                name = MOUSE_BUTTON_NAME_BY_QT.get(event.button())
                if name:
                    self._finish_capture(name)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._start_capture()
        else:
            super().mousePressEvent(event)

    def _start_capture(self):
        for ref in list(_active_capture_refs):
            other = ref()
            if other is not None and other is not self:
                try:
                    if not sip.isdeleted(other) and other.waiting_for_key:
                        other._cancel_capture()
                except RuntimeError:
                    pass
        self.waiting_for_key = True
        _register_active_capture(self)
        self.setText(i18n.tr("请按键，左键取消") if self.allow_mouse
                     else i18n.tr("请按键盘..."))
        self.grabKeyboard()
        self.grabMouse()
        if sys.platform == "win32":
            self._remove_native_filter()
            app = QApplication.instance()
            if app is not None:
                flt = _AltSpaceCaptureFilter(self)
                self._native_filter_slot[0] = flt
                app.installNativeEventFilter(flt)
        self.recordingStarted.emit()

    def keyPressEvent(self, event: QKeyEvent):
        if not self.waiting_for_key:
            if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if not event.isAutoRepeat():
                    self._start_capture()
                return
            super().keyPressEvent(event)
            return

        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._cancel_capture()
            return
        # Bare Delete / Backspace clear a binding; modified combos (e.g.
        # Alt+Backspace, Ctrl+Delete) fall through to parse_key_event.
        if (key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
                and not (event.modifiers() & _HOTKEY_MODIFIER_MASK)):
            self.unbind()
            return

        hotkey = parse_key_event(event)
        # 独立修饰键 / 不支持的键（Insert/Home/End/PrtSc/F13+ 等）：
        # 继续等待下一个按键，绝不 _finish_capture("")——否则会把已绑定的
        # 热键静默清空并写进配置，重启后热键丢失。
        if not hotkey:
            return

        self._finish_capture(hotkey)

    def _finish_native_capture(self, hotkey: str):
        if self.waiting_for_key and hotkey:
            self._finish_capture(hotkey)

    def _remove_native_filter(self):
        _detach_native_filter(self._native_filter_slot)

    def _finish_capture(self, hotkey: str):
        self._remove_native_filter()
        self.val = hotkey
        self.setText(i18n.tr(display_hotkey(hotkey)))
        self.waiting_for_key = False
        _unregister_active_capture(self)
        self.releaseKeyboard()
        self.releaseMouse()
        self.hotkeyChanged.emit(hotkey)

    def unbind(self):
        """Clear the binding so the action has no global hotkey.

        Empty is a first-class stored value: ``config`` keeps it verbatim,
        ``global_hotkeys.bind_hotkey`` returns early on it, and every local
        shortcut comparison fails to match — so the hotkey stays unbound
        across restarts until the user binds something again. Emits
        ``hotkeyChanged("")``, which is how the settings row persists it and
        hides its Clear button. Escape / an unsupported key still only cancels a
        capture and never lands here.
        """
        if self.waiting_for_key:
            self._cancel_capture()
        if not self.val:
            return
        self.val = ""
        self.setText(i18n.tr("未绑定"))
        self.hotkeyChanged.emit("")

    def _cancel_capture(self):
        self._remove_native_filter()
        self.waiting_for_key = False
        _unregister_active_capture(self)
        self.setText(i18n.tr(display_hotkey(self.val)) if self.val else i18n.tr("未绑定"))
        self.releaseKeyboard()
        self.releaseMouse()

    def focusOutEvent(self, event):
        if self.waiting_for_key:
            self._cancel_capture()
        super().focusOutEvent(event)

    def changeEvent(self, event):
        if self.waiting_for_key:
            ev_type = event.type()
            if (
                ev_type == QEvent.Type.WindowDeactivate
                or (ev_type == QEvent.Type.ActivationChange and not self.isActiveWindow())
                or (ev_type == QEvent.Type.EnabledChange and not self.isEnabled())
            ):
                self._cancel_capture()
        super().changeEvent(event)

    def event(self, event):
        if self.waiting_for_key and event.type() == QEvent.Type.WindowDeactivate:
            self._cancel_capture()
        return super().event(event)

    def hideEvent(self, event):
        if self.waiting_for_key:
            self._cancel_capture()
        super().hideEvent(event)
