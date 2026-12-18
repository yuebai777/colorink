"""Regressions for single-key hide/show-at-cursor and legacy shared-key migration."""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication, QWidget

from core import config
from ui.panels.floating import FloatingPanelWindow
from ui.window import hotkey_mixin
from ui.window.floating_mixin import FloatingPanelsMixin
from ui.window.hotkey_mixin import HotkeyMixin
from ui.window.picker_actions import PickerActionsMixin
from ui.window.tray_mixin import TrayMixin


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_alt_drag_only_moves_unlocked_titleless_main(qapp):
    from PyQt6.QtCore import QPointF
    from PyQt6.QtGui import QMouseEvent
    from ui.window.layout import LayoutMixin

    class Host(LayoutMixin, QWidget):
        pass

    host = Host()
    host.cfg = {}
    host.title_bar = QWidget(host)
    host.title_bar.start_native_drag = Mock(return_value=True)
    child = QWidget(host)
    alt = Qt.KeyboardModifier.AltModifier

    def press(target, modifiers=alt):
        left = Qt.MouseButton.LeftButton
        event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(), QPointF(),
                            left, left, modifiers)
        return host.eventFilter(target, event)

    assert not press(child)
    host.title_bar.hide()
    assert not press(child, Qt.KeyboardModifier.NoModifier)
    assert not press(QWidget())
    host.cfg["lockWindowPosition"] = True
    assert not press(child)
    host.cfg["lockWindowPosition"] = False
    host._active_popup = SimpleNamespace(window=host)
    assert not press(child)
    host._active_popup = None
    assert press(child)
    host.title_bar.start_native_drag.assert_called_once_with()


def test_legacy_shared_keys_migrate_to_follow_mouse_enabled():
    migrated = config.merge_imported_config({
        "hideWindowKey": "J",
        "followMouseKey": " j ",
        "followMouseEnabled": False,
        "separateWindowKeys": ["Ctrl+Alt+Y", "Ctrl+Alt+J"],
    })
    assert migrated["hideWindowKey"] == "J"
    assert migrated["followMouseKey"] == ""
    assert migrated["followMouseEnabled"] is True
    assert "separateWindowKeys" not in migrated


def test_distinct_window_keys_stay_untouched_on_merge():
    migrated = config.merge_imported_config({
        "hideWindowKey": "F7",
        "followMouseKey": "F8",
        "followMouseEnabled": False,
    })
    assert migrated["hideWindowKey"] == "F7"
    assert migrated["followMouseKey"] == "F8"
    assert migrated["followMouseEnabled"] is False


class _Window(HotkeyMixin, TrayMixin, PickerActionsMixin, FloatingPanelsMixin, QWidget):
    pass


@pytest.fixture
def window(qapp, monkeypatch):
    win = _Window()
    win.cfg = {"hideWindowKey": "F7", "followMouseKey": "F8",
               "followMouseEnabled": True, "noFocusMode": True}
    win.follow_mouse_active = True
    win.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowDoesNotAcceptFocus)
    win.update_no_focus_policies()
    win.resize(120, 100)
    cursor = qapp.primaryScreen().availableGeometry().center()
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: cursor))
    monkeypatch.setattr(config, "save_hotkey_config", Mock())
    yield win
    win.hide()
    win.deleteLater()
    qapp.sendPostedEvents(win, QEvent.Type.DeferredDelete)


def test_hide_key_with_follow_enabled_hides_then_summons_at_cursor(window):
    floater = FloatingPanelWindow("rgb", "RGB", window, no_focus=True)
    window.floating_windows()["rgb"] = floater
    window.show()
    window.move(10, 10)
    assert floater.isVisible()

    window.on_hotkey_triggered("hideWindowKey")
    assert window.isHidden() and window._user_hidden
    assert floater.isHidden()

    window.on_hotkey_triggered("hideWindowKey")
    assert window.isVisible() and not window._user_hidden
    assert window.pos() == QCursor.pos() - QPoint(60, 50)
    assert floater.isVisible()
    assert all(w.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
               for w in (window, floater))
    config.save_hotkey_config.assert_not_called()


def test_hide_key_restores_minimized_main_popup_at_cursor(window):
    window.showMinimized()
    assert window.isVisible() and window.isMinimized()
    window._active_popup = SimpleNamespace(window=window)
    window.dismiss_active_popup = Mock()

    window.on_hotkey_triggered("hideWindowKey")
    assert window.isVisible() and not window.isMinimized()
    assert window.pos() == QCursor.pos() - QPoint(60, 50)
    window.dismiss_active_popup.assert_called_once_with(restore_pos=False)
    config.save_hotkey_config.assert_not_called()


def test_hide_key_with_follow_disabled_restores_in_place_then_follow_key_moves(window):
    window.cfg["followMouseEnabled"] = window.follow_mouse_active = False
    home = QPoint(10, 10)
    window.move(home)

    window.on_hotkey_triggered("hideWindowKey")
    assert window.isVisible() and window.pos() == home
    assert not window.follow_mouse_active

    window.on_hotkey_triggered("followMouseKey")
    assert window.pos() == QCursor.pos() - QPoint(60, 50)
    assert window.follow_mouse_active and window.cfg["followMouseEnabled"]
    config.save_hotkey_config.assert_called_once_with(window.cfg)


@pytest.mark.parametrize('action', ['hideWindowKey', 'followMouseKey'])
def test_recording_a_key_does_not_hide_or_move_the_window(window, monkeypatch, action):
    window.show()
    window.move(10, 10)
    monkeypatch.setattr(hotkey_mixin, 'capture_active', lambda: True)
    window.on_hotkey_triggered(action)
    assert window.isVisible() and window.pos() == QPoint(10, 10)
    config.save_hotkey_config.assert_not_called()
