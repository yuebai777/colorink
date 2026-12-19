"""No-focus mode must survive the settings window being open.

The main window used to drop ``WindowDoesNotAcceptFocus`` / ``WA_ShowWithout-
Activating`` / ``WS_EX_NOACTIVATE`` while the settings sidebar was visible, so
the settings UI could take focus.  Settings now live in their own top-level
``SettingsWindow``, so dropping them is unnecessary — and harmful: the main
window could then grab the foreground from Photoshop, whose Wintab context is
reopened on activation, making the next stylus stroke start without pressure.
"""

import pytest
from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtWidgets import QApplication


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    return app


@pytest.fixture(scope="module")
def win(qapp):
    from core import global_hotkeys
    from ui.main_window import MainWindow
    w = MainWindow()
    w.sync_thread.sync_enabled = False
    yield w
    for timer in w.findChildren(QTimer):
        timer.stop()
    w.sync_thread.stop()
    w.sync_thread.wait(500)
    w.hide()
    w.deleteLater()
    qapp.sendPostedEvents(w, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    global_hotkeys.unbind_all()


def test_no_focus_flags_kept_while_settings_are_open(win, monkeypatch):
    """Simulate the settings sidebar being visible: the old code keyed the
    no-focus flags on exactly this condition and dropped them."""
    monkeypatch.setattr(win.settings_sidebar, "isVisible", lambda: True)
    win.cfg["noFocusMode"] = True
    win.update_window_flags()
    win.update_no_focus_policies()

    assert win.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert win.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert win.focusPolicy() == Qt.FocusPolicy.NoFocus


def test_no_focus_flags_present_when_mode_enabled(win):
    win.cfg["noFocusMode"] = True
    win.update_window_flags()
    win.update_no_focus_policies()
    assert win.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert win.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


def test_no_focus_flags_cleared_when_mode_disabled(win):
    """Disabling the mode must really restore normal activation."""
    win.cfg["noFocusMode"] = False
    win.update_window_flags()
    win.update_no_focus_policies()
    assert not (win.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
    assert not win.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert win.focusPolicy() == Qt.FocusPolicy.StrongFocus


def test_title_bar_toggle_updates_tracker_in_manual_mode(win, monkeypatch):
    from core import config

    monkeypatch.setattr(config, "save_hotkey_config", lambda cfg: None)
    monkeypatch.setattr(win, "cfg", {"syncSoftware": "ps", "noFocusMode": False})
    monkeypatch.setattr(win.sync_thread, "software_mode", "ps")
    win.foreground_timer.stop()
    win.title_bar._toggle_no_focus(True)
    assert win.foreground_timer.isActive()
    win.title_bar._toggle_no_focus(False)
    assert not win.foreground_timer.isActive()
