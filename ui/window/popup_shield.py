"""Non-activating input surfaces for CSP-style pop-ups."""

import sys

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, Qt, QTimer
from PyQt6.QtGui import QRegion
from PyQt6.QtWidgets import QApplication, QMenu, QWidget

from core import global_hotkeys, input_zones
from ui.chrome_opacity import CHROME_ALPHA_FLOOR
from ui.hotkey_button import MOUSE_BUTTON_NAME_BY_QT
from ui.panels.floating import apply_no_activate

_APP_POPUP_EVENTS = (
    QEvent.Type.Show,
    QEvent.Type.Hide,
    QEvent.Type.Resize,
    QEvent.Type.Move,
)


def _shield_screen_rect(screen):
    """Cover the work area so docked taskbars / system tray icons stay reachable."""
    avail = screen.availableGeometry()
    if avail.isValid() and not avail.isEmpty():
        return avail
    return screen.geometry()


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
        self._disposed = False
        self._app_filter_installed = False
        self.windows = []
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        for screen in QApplication.screens():
            window = _ShieldWindow(host, flags)
            window.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            window.setWindowOpacity(CHROME_ALPHA_FLOOR)
            window.setScreen(screen)
            window.setGeometry(_shield_screen_rect(screen))
            window.installEventFilter(self)
            self.windows.append(window)
        target.installEventFilter(self)
        # MainWindow already owns a persistent app-level eventFilter that
        # forwards QMenu open/close events to active shields; only install a
        # short-lived filter on QApplication when no host filter is present
        # (and always uninstall it on disarm / dispose).
        if not getattr(host, "_has_app_event_filter", False):
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
                self._app_filter_installed = True
        self.refresh()

    def _remove_app_filter(self):
        if not self._app_filter_installed:
            return
        self._app_filter_installed = False
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass

    def hide(self):
        for window in self.windows:
            if not sip.isdeleted(window):
                window.hide()

    def _visible_popups(self, *, active_popup=None, exclude_popup=None) -> list[QWidget]:
        popups: list[QWidget] = []
        seen: set[int] = set()
        for candidate in (active_popup, QApplication.activePopupWidget()):
            if candidate is None or candidate is exclude_popup:
                continue
            ident = id(candidate)
            if ident in seen:
                continue
            seen.add(ident)
            if not sip.isdeleted(candidate) and candidate.isVisible():
                popups.append(candidate)
        return popups

    def refresh(self, *, active_popup=None, exclude_popup=None):
        if self._disposed or self._target is None or sip.isdeleted(self._target):
            return
        picker = getattr(self.parent(), "picker_overlay", None)
        if getattr(picker, "is_active", False):
            self.hide()
            return
        popups = self._visible_popups(
            active_popup=active_popup, exclude_popup=exclude_popup
        )
        for window in self.windows:
            if sip.isdeleted(window):
                continue
            hole = self._target.frameGeometry().translated(-window.pos())
            outside = QRegion(window.rect()).subtracted(QRegion(hole))
            for popup_w in popups:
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
        if self._disposed:
            return
        self._remove_app_filter()
        if self._target is not None and not sip.isdeleted(self._target):
            self._target.removeEventFilter(self)
        self._target = None
        if self._pending_release is None:
            self._dispose()
            return
        host = self.parent()
        if host is not None and not sip.isdeleted(host):
            lingering = getattr(host, "_lingering_shields", None)
            if lingering is None:
                lingering = set()
                host._lingering_shields = lingering
            lingering.add(self)
        # The panel moves home immediately. Keep the surfaces through release,
        # including a drag back through the former panel or onto another screen.
        for window in self.windows:
            if not sip.isdeleted(window):
                window.clearMask()
        # Fail open if a driver disappears without sending a release. Movement
        # restarts the watchdog so long drags are not cut off mid-stroke.
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._dispose)
        self._idle.start(30_000)

    def dispose(self):
        """Force immediate teardown (e.g. tray menu opening or new pop-up)."""
        self._pending_release = None
        self._dispose()

    def _dispose(self):
        if self._disposed:
            return
        self._disposed = True
        self._remove_app_filter()
        if self._target is not None and not sip.isdeleted(self._target):
            self._target.removeEventFilter(self)
        self._target = None
        if self._idle is not None:
            try:
                self._idle.stop()
                self._idle.deleteLater()
            except RuntimeError:
                pass
            self._idle = None
        host = self.parent()
        if host is not None and not sip.isdeleted(host):
            lingering = getattr(host, "_lingering_shields", None)
            if isinstance(lingering, set):
                lingering.discard(self)
        for window in self.windows:
            if sip.isdeleted(window):
                continue
            window.removeEventFilter(self)
            window.hide()
            window.deleteLater()
        self.deleteLater()

    def _matches_pending_release(self, kind, event) -> bool:
        pending = self._pending_release
        if pending is None or pending[0] != kind:
            return False
        raw_btn = event.button()
        # Qt6 on Windows frequently reports NoButton on TabletRelease even when
        # TabletPress carried RightButton/MiddleButton (pen barrel buttons).
        if kind == QEvent.Type.TabletRelease and raw_btn == Qt.MouseButton.NoButton:
            return True
        return pending[1] == (raw_btn or Qt.MouseButton.LeftButton)

    def eventFilter(self, watched, event):
        if self._disposed:
            return False
        kind = event.type()
        if watched is self._target:
            if kind in (QEvent.Type.Move, QEvent.Type.Resize):
                self.refresh()
            elif kind == QEvent.Type.Hide:
                self.parent().dismiss_active_popup()
            return False

        if not any(watched is w for w in self.windows):
            if (self._target is not None
                    and kind in _APP_POPUP_EVENTS
                    and isinstance(watched, QMenu)):
                is_hide = kind == QEvent.Type.Hide
                self.refresh(
                    active_popup=None if is_hide else watched,
                    exclude_popup=watched if is_hide else None,
                )
            return False

        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                    QEvent.Type.TabletPress):
            pos = event.globalPosition().toPoint()
            for popup_w in self._visible_popups():
                if popup_w.frameGeometry().contains(pos):
                    return False
            if (self._target is None
                    and input_zones.is_available()
                    and input_zones.ignore_at_cursor()):
                self._dispose()
                return False
            button = event.button() or Qt.MouseButton.LeftButton
            # Left click dismisses popups even though it cannot be a shortcut.
            name = "LeftButton" if button == Qt.MouseButton.LeftButton else MOUSE_BUTTON_NAME_BY_QT.get(button)
            if self._target is not None and global_hotkeys.is_outside_click_button(name):
                # A pen driver can send a compatibility mouse up before pen up.
                release = (QEvent.Type.TabletRelease if kind == QEvent.Type.TabletPress
                           else QEvent.Type.MouseButtonRelease)
                self._pending_release = (release, button)
                self.parent()._dismiss_on_outside_press(pos)
                if self._target is not None:  # Active picker or menu; no dismissal.
                    self._pending_release = None
        elif kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.TabletRelease):
            if self._matches_pending_release(kind, event):
                self._dispose()
        elif kind == QEvent.Type.TabletLeaveProximity:
            if (self._target is None
                    and self._pending_release is not None
                    and self._pending_release[0] == QEvent.Type.TabletRelease):
                self._dispose()
            return False
        elif kind in (QEvent.Type.TabletMove, QEvent.Type.MouseMove):
            if self._target is None and event.buttons():
                if self._idle is not None:
                    self._idle.start()
        else:
            return False
        # Accept tablet events too, so Qt won't synthesize a second mouse click.
        event.accept()
        return True
