"""Hotkey capture button shared by the settings UI.

Supports keyboard keys and (optionally) mouse buttons as shortcut values, and
can be unbound ("无") so a default hotkey stops firing — see ``unbind()``.
Canonical mouse-button names live in ``MOUSE_BUTTON_NAME_BY_QT`` — the
single source of truth shared by the capture button (ui.settings_sidebar),
the in-app LAB-toggle shortcut (ui.main_window), and the hotkey-binding
guard in ``update_hotkey_bindings``.
"""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QPushButton

from core import i18n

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
    elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        key_str = chr(key)
    elif modifiers & Qt.KeyboardModifier.ShiftModifier and 0x30 <= event.nativeVirtualKey() <= 0x39:
        # On Windows Qt may report "!" for Shift+1. Bind the underlying
        # number-row key so the keyboard hook and settings agree.
        key_str = chr(event.nativeVirtualKey())

    if not key_str:
        return ""

    parts.append(key_str)
    return "+".join(parts)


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
        self.waiting_for_key = True
        _set_capture_active(True)
        self.setText(i18n.tr("请按键，左键取消") if self.allow_mouse
                     else i18n.tr("请按键盘..."))
        self.grabKeyboard()
        self.grabMouse()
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
        # Delete / Backspace clear a binding. Escape only cancels recording.
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.unbind()
            return

        hotkey = parse_key_event(event)
        # 独立修饰键 / 不支持的键（Insert/Home/End/PrtSc/F13+ 等）：
        # 继续等待下一个按键，绝不 _finish_capture("")——否则会把已绑定的
        # 热键静默清空并写进配置，重启后热键丢失。
        if not hotkey:
            return

        self._finish_capture(hotkey)

    def _finish_capture(self, hotkey: str):
        self.val = hotkey
        self.setText(i18n.tr(display_hotkey(hotkey)))
        self.waiting_for_key = False
        _set_capture_active(False)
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
        self.waiting_for_key = False
        _set_capture_active(False)
        self.setText(i18n.tr(display_hotkey(self.val)) if self.val else i18n.tr("未绑定"))
        self.releaseKeyboard()
        self.releaseMouse()
