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

    _LINGER_IDLE_MS = 15_000
    _LINGER_MAX_MS = 30_000

    def __init__(self, host, target):
        super().__init__(host)
        self._target = target
        self._idle = None
        self._hard_cap = None
        self._pending_release = None
        self._disposed = False
        self._app_filter_installed = False
        self._topology_connections = []
        self.windows = []
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        screens = list(QApplication.screens())
        spare = vars(host).pop('_spare_shields', [])
        available = [w for w in spare if not sip.isdeleted(w)]
        for screen in screens:
            window = available.pop(0) if available else _ShieldWindow(host, flags)
            # Input-only windows have no paint content. Do not allocate and
            # flush a full monitor of empty backing pixels on each show.
            window.setUpdatesEnabled(False)
            window.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            window.setWindowOpacity(CHROME_ALPHA_FLOOR)
            window.setScreen(screen)
            window.setGeometry(_shield_screen_rect(screen))
            window.installEventFilter(self)
            self.windows.append(window)
        for window in available:
            window.deleteLater()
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
        self._connect_topology_signals(screens)
        self.refresh()

    def _connect_topology_signals(self, screens):
        app = QApplication.instance()
        signals = []
        if app is not None:
            for sig_name in ("screenAdded", "screenRemoved"):
                sig = getattr(app, sig_name, None)
                if sig is not None:
                    signals.append(sig)
        seen_screens: set[int] = set()
        for screen in screens:
            if screen is None:
                continue
            ident = id(screen)
            if ident in seen_screens:
                continue
            seen_screens.add(ident)
            for sig_name in ("geometryChanged", "availableGeometryChanged"):
                sig = getattr(screen, sig_name, None)
                if sig is not None:
                    signals.append(sig)
        for sig in signals:
            try:
                conn = sig.connect(self._on_display_topology_changed)
                self._topology_connections.append((sig, conn))
            except (TypeError, RuntimeError):
                pass

    def _disconnect_topology_signals(self):
        conns = self._topology_connections
        self._topology_connections = []
        for sig, conn in conns:
            disconnected = False
            if conn is not None:
                try:
                    disconnected = bool(QObject.disconnect(conn))
                except (TypeError, RuntimeError):
                    disconnected = False
            if not disconnected:
                try:
                    sig.disconnect(self._on_display_topology_changed)
                except (TypeError, RuntimeError):
                    pass

    def _on_display_topology_changed(self, *_args):
        if self._disposed:
            return
        if self._target is not None:
            host = self.parent()
            dismiss = (
                getattr(host, "dismiss_active_popup", None)
                if host is not None and not sip.isdeleted(host)
                else None
            )
            if callable(dismiss):
                dismiss(restore_pos=True, force_dispose_shield=True)
                if not self._disposed:
                    self.dispose()
                return
        self.dispose()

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
        from ui.lazy_views import mounted
        picker = mounted(self.parent(), "picker_overlay")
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
        if self._disposed or self._idle is not None:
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
        # restarts _idle so normal drags are not cut off mid-stroke, while
        # _hard_cap guarantees stuck button flags cannot keep the shield forever.
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._dispose)
        self._idle.start(self._LINGER_IDLE_MS)

        self._hard_cap = QTimer(self)
        self._hard_cap.setSingleShot(True)
        self._hard_cap.timeout.connect(self._dispose)
        self._hard_cap.start(self._LINGER_MAX_MS)

    def dispose(self):
        """Force immediate teardown (e.g. tray menu opening or new pop-up)."""
        self._pending_release = None
        self._dispose()

    def _dispose(self):
        if self._disposed:
            return
        self._disposed = True
        self._disconnect_topology_signals()
        self._remove_app_filter()
        if self._target is not None and not sip.isdeleted(self._target):
            self._target.removeEventFilter(self)
        self._target = None
        for timer_attr in ("_idle", "_hard_cap"):
            timer = getattr(self, timer_attr, None)
            if timer is not None:
                try:
                    timer.stop()
                    timer.deleteLater()
                except RuntimeError:
                    pass
                setattr(self, timer_attr, None)
        host = self.parent()
        if host is not None and not sip.isdeleted(host):
            lingering = getattr(host, "_lingering_shields", None)
            if isinstance(lingering, set):
                lingering.discard(self)
        # Recycle only after the paired release (or explicit disposal). Never
        # re-arm a lingering shield, which still owns another pen sequence.
        recycle = host is not None and not sip.isdeleted(host) and not vars(host).get('_spare_shields')
        if recycle:
            host._spare_shields = []
        for window in self.windows:
            if sip.isdeleted(window):
                continue
            window.removeEventFilter(self)
            window.hide()
            window.clearMask()
            if recycle:
                host._spare_shields.append(window)
            else:
                window.deleteLater()
        self.windows.clear()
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
            if self._target is None and self._pending_release is not None:
                pending_kind, pending_btn = self._pending_release
                if kind == QEvent.Type.TabletPress and pending_kind == QEvent.Type.TabletRelease:
                    self._dispose()
                    return False
                if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                    held_buttons = event.buttons()
                    pending_still_held = bool(held_buttons & pending_btn)
                    if button == pending_btn or not pending_still_held:
                        self._dispose()
                        return False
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
