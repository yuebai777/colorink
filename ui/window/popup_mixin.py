"""CSP-style temporary pop-up controller for MainWindow and floating panels."""

from __future__ import annotations

from ui.lazy_views import mounted
from dataclasses import dataclass

from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication, QWidget

from core import global_hotkeys
from ui.window.popup_shield import PopupClickShield

MAIN_POPUP_TARGET = "__main__"


@dataclass
class _PopupState:
    target_id: str
    window: QWidget
    orig_pos: QPoint
    shield: PopupClickShield | None = None


class PopupPanelMixin:
    """Summon a window centered at the cursor and snap it back on dismiss."""

    @staticmethod
    def _is_popup_window_dead(window) -> bool:
        if window is None:
            return True
        try:
            from PyQt6 import sip
            return bool(sip.isdeleted(window))
        except Exception:
            return False

    @staticmethod
    def _window_contains_global_pos(win: QWidget, pos: QPoint) -> bool:
        try:
            rect = win.frameGeometry()
            if not rect.isValid() or rect.isEmpty():
                rect = QRect(win.pos(), win.size())
            return bool(rect.contains(pos))
        except RuntimeError:
            return False

    @staticmethod
    def _centered_popup_pos(window: QWidget, cursor_pos: QPoint | None = None) -> QPoint | None:
        pos = cursor_pos if cursor_pos is not None else QCursor.pos()
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        if screen is None:
            return None
        geom = screen.availableGeometry()
        w, h = window.width(), window.height()
        if w <= 1 or h <= 1:
            hint = window.sizeHint()
            w = max(w, hint.width())
            h = max(h, hint.height())
        x = pos.x() - w // 2
        y = pos.y() - h // 2
        max_x = max(geom.x(), geom.x() + geom.width() - w)
        max_y = max(geom.y(), geom.y() + geom.height() - h)
        x = max(geom.x(), min(x, max_x))
        y = max(geom.y(), min(y, max_y))
        return QPoint(x, y)

    def _resolve_popup_window(self, target_id: str):
        if target_id == MAIN_POPUP_TARGET:
            return self
        resolver = getattr(self, "_floating_hotkey_window_for", None)
        if callable(resolver):
            win = resolver(target_id)
            if win is None:
                return None
            if getattr(win, "_visibility_suppressed", False) is True:
                return None
            has_content = getattr(self, "_floating_window_has_visible_content", None)
            if callable(has_content) and not has_content(win):
                return None
            return win
        return None

    def _popup_home_pos_for(self, window) -> QPoint | None:
        """Return the original home position if *window* is currently popped up."""
        active = getattr(self, "_active_popup", None)
        if active is not None and active.window is window:
            return QPoint(active.orig_pos)
        return None

    def _dispose_lingering_popup_shields(self) -> None:
        """Immediately tear down any disarming click-shields awaiting release."""
        lingering = getattr(self, "_lingering_shields", None)
        if not lingering:
            return
        for shield in list(lingering):
            try:
                shield.dispose()
            except Exception:
                pass
        lingering.clear()

    def toggle_popup_target(self, target_id: str, cursor_pos: QPoint | None = None) -> bool:
        """Toggle CSP-style pop-up at cursor for *target_id*."""
        win = self._resolve_popup_window(target_id)
        if self._is_popup_window_dead(win):
            return False

        self._dispose_lingering_popup_shields()
        active = getattr(self, "_active_popup", None)
        if active is not None:
            if active.window is win:
                self.dismiss_active_popup(restore_pos=True)
                return True
            self.dismiss_active_popup(restore_pos=True)

        # A temporary summon must not change the user's persistent visibility
        # choice (also used by foreground and floating-window tracking).
        if callable(getattr(win, "isMinimized", None)) and win.isMinimized():
            win.setWindowState(win.windowState() & ~Qt.WindowState.WindowMinimized)

        orig_pos = QPoint(win.pos())
        target_pos = self._centered_popup_pos(win, cursor_pos=cursor_pos)
        if target_pos is None:
            return False

        self._active_popup = _PopupState(
            target_id=target_id,
            window=win,
            orig_pos=orig_pos,
        )
        from ui.panels.transitions import cancel_window_animations, reveal_floating_window

        cancel_window_animations(win, restore_opacity=1.0)
        win.move(target_pos)

        def _show_popup() -> None:
            if hasattr(win, "show_without_stealing_focus"):
                win.show_without_stealing_focus()
            else:
                win.show()
            if callable(getattr(win, "raise_", None)):
                win.raise_()

        reveal_floating_window(win, _show_popup, duration_ms=75)
        if self.cfg.get("popupBlockOutsideClick", False):
            # Don't race the native press with an asynchronous mouse-hook signal.
            self._active_popup.shield = PopupClickShield(self, win)
        else:
            global_hotkeys.set_outside_click_watch_enabled(True)
        return True

    def dismiss_active_popup(
        self, *, restore_pos: bool = True, force_dispose_shield: bool = False
    ) -> bool:
        """Dismiss the active pop-up, optionally snapping it back to its home pos."""
        if force_dispose_shield:
            self._dispose_lingering_popup_shields()
        active = getattr(self, "_active_popup", None)
        self._active_popup = None
        quick = getattr(self, "_inspection_quick_picker", None)
        quick_visible = bool(quick is not None and not self._is_popup_window_dead(quick) and quick.isVisible())
        if not quick_visible:
            global_hotkeys.set_outside_click_watch_enabled(False)
        if active is None:
            return False
        if active.shield is not None:
            if force_dispose_shield:
                active.shield.dispose()
            else:
                active.shield.disarm()
        win = active.window
        if restore_pos and not self._is_popup_window_dead(win):
            from ui.panels.transitions import (
                cancel_window_animations,
                reveal_floating_window,
                spawn_fade_out_ghost,
            )

            cancel_window_animations(win, restore_opacity=1.0)
            was_visible = bool(callable(getattr(win, "isVisible", None)) and win.isVisible())
            hiding_self = win is self and bool(getattr(self, "_user_hidden", False))
            moved = win.pos() != active.orig_pos
            if was_visible and (moved or hiding_self):
                spawn_fade_out_ghost(win, duration_ms=65)
            if hiding_self:
                # Hide before moving so the home position never flashes.
                win.hide()
            win.move(active.orig_pos)
            if was_visible and not hiding_self and moved and win.isVisible():
                reveal_floating_window(win, lambda: None, duration_ms=75)
        return True

    def _on_global_mouse_clicked(self, _button: str, cursor_pos: QPoint | None = None) -> None:
        """Snap back when the user clicks outside the active popped-up window."""
        pos = cursor_pos if cursor_pos is not None else QCursor.pos()
        quick = getattr(self, "_inspection_quick_picker", None)
        if quick is not None and not self._is_popup_window_dead(quick) and quick.isVisible():
            if not self._window_contains_global_pos(quick, pos):
                dismiss_quick = getattr(self, "dismiss_inspection_quick_picker", None)
                if callable(dismiss_quick):
                    dismiss_quick()
            else:
                return
        active = getattr(self, "_active_popup", None)
        if active is None:
            global_hotkeys.set_outside_click_watch_enabled(False)
            return
        if active.shield is None:
            self._dismiss_on_outside_press(pos)

    def _dismiss_on_outside_press(self, pos: QPoint) -> None:
        win = self._active_popup.window
        if self._is_popup_window_dead(win) or not win.isVisible():
            self.dismiss_active_popup(restore_pos=False)
            return
        picker = mounted(self, 'picker_overlay')
        if picker is not None and getattr(picker, "is_active", False):
            return
        if self._window_contains_global_pos(win, pos):
            return
        popup_w = QApplication.activePopupWidget()
        if popup_w is not None and popup_w.isVisible():
            if self._window_contains_global_pos(popup_w, pos):
                return
        self.dismiss_active_popup(restore_pos=True)
