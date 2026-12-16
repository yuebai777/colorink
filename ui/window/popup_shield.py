"""Non-activating input surfaces for CSP-style pop-ups."""

import sys

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, Qt, QTimer
from PyQt6.QtGui import QRegion
from PyQt6.QtWidgets import QApplication, QWidget

from core import global_hotkeys
from ui.chrome_opacity import CHROME_ALPHA_FLOOR
from ui.hotkey_button import MOUSE_BUTTON_NAME_BY_QT
from ui.panels.floating import apply_no_activate


class _ShieldWindow(QWidget):
    """Non-activating full-screen shield surface (answers WM_MOUSEACTIVATE with MA_NOACTIVATE)."""

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32" and eventType == b"windows_generic_MSG":
            try:
                import ctypes.wintypes
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == 0x0021:  # WM_MOUSEACTIVATE
                    return True, 3  # MA_NOACTIVATE
            except Exception:
                pass
        return False, 0


class PopupClickShield(QObject):
    """Own the outside gesture before the canvas can receive its first press.

    Mouse-hook notifications arrive too late to cancel a press, and tablets
    can deliver pen events instead. Give each screen its own native hit target
    (different DPI scales), but share one gesture across all screens.
    """

    def __init__(self, host, target):
        super().__init__(host)
        self._target = target
        self._idle = None
        self._pending_release = None
        self.windows = []
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        for screen in QApplication.screens():
            window = _ShieldWindow(host, flags)
            window.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            window.setWindowOpacity(CHROME_ALPHA_FLOOR)
            window.setScreen(screen)
            window.setGeometry(screen.geometry())
            window.installEventFilter(self)
            self.windows.append(window)
        target.installEventFilter(self)
        self.refresh()

    def hide(self):
        for window in self.windows:
            window.hide()

    def refresh(self):
        picker = getattr(self.parent(), "picker_overlay", None)
        if getattr(picker, "is_active", False):
            self.hide()
            return
        for window in self.windows:
            hole = self._target.frameGeometry().translated(-window.pos())
            outside = QRegion(window.rect()).subtracted(QRegion(hole))
            popup_w = QApplication.activePopupWidget()
            if popup_w is not None and popup_w.isVisible():
                popup = popup_w.frameGeometry().translated(-window.pos())
                outside = outside.subtracted(QRegion(popup))
            if outside.isEmpty():  # An empty mask would accept input everywhere.
                window.hide()
            else:
                window.setMask(outside)
                if not window.isVisible():
                    window.show()
                    apply_no_activate(window, True)

    def disarm(self):
        if self._target is not None and not sip.isdeleted(self._target):
            self._target.removeEventFilter(self)
        self._target = None
        if self._pending_release is None:
            self._dispose()
            return
        # The panel moves home immediately. Keep the surfaces through release,
        # including a drag back through the former panel or onto another screen.
        for window in self.windows:
            window.clearMask()
        # Fail open if a driver disappears without sending a release. Movement
        # restarts the watchdog so long drags are not cut off mid-stroke.
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._dispose)
        self._idle.start(30_000)

    def _dispose(self):
        for window in self.windows:
            window.removeEventFilter(self)
            window.hide()
            window.deleteLater()
        self.deleteLater()

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self._target:
            if kind in (QEvent.Type.Move, QEvent.Type.Resize):
                self.refresh()
            elif kind == QEvent.Type.Hide:
                self.parent().dismiss_active_popup()
            return False

        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                    QEvent.Type.TabletPress):
            popup_w = QApplication.activePopupWidget()
            if (popup_w is not None and popup_w.isVisible()
                    and popup_w.frameGeometry().contains(event.globalPosition().toPoint())):
                return False
            button = event.button() or Qt.MouseButton.LeftButton
            # Left click dismisses popups even though it cannot be a shortcut.
            name = "LeftButton" if button == Qt.MouseButton.LeftButton else MOUSE_BUTTON_NAME_BY_QT.get(button)
            if self._target is not None and global_hotkeys.is_outside_click_button(name):
                # A pen driver can send a compatibility mouse up before pen up.
                release = (QEvent.Type.TabletRelease if kind == QEvent.Type.TabletPress
                           else QEvent.Type.MouseButtonRelease)
                self._pending_release = (release, button)
                self.parent()._dismiss_on_outside_press(event.globalPosition().toPoint())
                if self._target is not None:  # Active picker or menu; no dismissal.
                    self._pending_release = None
        elif kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.TabletRelease):
            if self._pending_release == (kind, event.button() or Qt.MouseButton.LeftButton):
                self._dispose()
        elif kind in (QEvent.Type.TabletMove, QEvent.Type.MouseMove):
            if self._target is None and event.buttons():
                if self._idle is not None:
                    self._idle.start()
        else:
            return False
        # Accept tablet events too, so Qt won't synthesize a second mouse click.
        event.accept()
        return True
