"""Unbinding ("清除") a hotkey from the settings UI.

The stored value for an unbound hotkey is an empty string: ``config`` keeps it
verbatim, ``global_hotkeys.bind_hotkey`` returns early on it and the local
LAB-toggle comparisons never match it, so an unbound default stays unbound
across restarts until the user binds something again.
"""

import os

import pytest
from PyQt6.QtCore import QEvent

from core import i18n
from core.config import DEFAULT_HOTKEYS, load_hotkey_config

# config key → the sidebar attribute stem holding its widgets
HOTKEY_WIDGETS = {
    "pickKey": "pick",
    "hideWindowKey": "hide",
    "followMouseKey": "follow",
    "grayscaleFilterKey": "grayscale",
    "regionGrayscaleKey": "region_grayscale",
    "toggleLabKey": "lab_toggle",
    "toggleLabGlobalKey": "lab_global",
    "toggleTitleBarKey": "title_bar",
}

#: Hard-wired, unbindable "open settings" combo. ``update_hotkey_bindings``
#: registers it on every rebind under the internal ``__openSettings`` slot, so
#: a profile with every user hotkey unbound can still reach settings.
OPEN_SETTINGS_FALLBACK = "ctrl+alt+shift+,"


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    i18n.set_language(i18n.LANG_ZH)
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture
def sidebar(qapp, tmp_path, monkeypatch):
    """Real SettingsSidebar over an isolated config dir and a stub parent."""
    from core import config

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))

    from PyQt6.QtWidgets import QWidget

    class StubCompanionSync:
        _connected = False

        def _has_session(self):
            return False

        def _disconnect(self):
            pass

    class StubSyncThread:
        def __init__(self):
            self.companion_sync = StubCompanionSync()

    class StubMainWindow(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = load_hotkey_config()
            self.cfg.setdefault("ui-theme", "auto")
            self.cfg.setdefault("fontSize", 100)
            self.sync_thread = StubSyncThread()

        def on_settings_saved(self):
            pass

        def float_panel(self, *args, **kwargs):
            return False

        def dock_panel(self, *args, **kwargs):
            return False

        def zoom_ui(self, *args, **kwargs):
            pass

        def update_window_flags(self):
            pass

        def update_no_focus_policies(self):
            pass

    from ui.settings_sidebar import SettingsSidebar

    parent = StubMainWindow()
    s = SettingsSidebar(parent)
    s.setVisible(False)
    parent.settings_sidebar = s
    yield s
    parent.deleteLater()
    qapp.sendPostedEvents(parent, QEvent.Type.DeferredDelete)


def _shown(none_btn):
    """Would the「清除」button be visible once its ancestors are on screen?

    ``isVisibleTo`` (not ``isVisible``) — the sidebar's own parent is a stub
    that is never shown, which hides every child regardless of the flag.
    """
    return none_btn.isVisibleTo(none_btn.parentWidget())


def test_every_hotkey_has_an_unbind_button(sidebar):
    for config_key, stem in HOTKEY_WIDGETS.items():
        button = getattr(sidebar, f"btn_{stem}")
        none_btn = getattr(sidebar, f"btn_{stem}_none")
        assert button.val == sidebar.cfg[config_key]
        assert none_btn.text() == i18n.tr("清除")
        assert none_btn.objectName() == "HotkeyNoneButton"
        assert none_btn.isEnabled(), f"{config_key} is bound →「清除」must be clickable"
        assert _shown(none_btn), f"{config_key} is bound →「清除」must be shown"


def test_none_button_unbinds_and_persists_empty_value(sidebar, monkeypatch):
    saved = []
    monkeypatch.setattr(
        "ui.settings_sidebar.config.save_hotkey_config",
        lambda cfg: saved.append(dict(cfg)))

    sidebar.btn_pick_none.click()

    assert sidebar.btn_pick.val == ""
    assert sidebar.cfg["pickKey"] == ""
    assert saved and saved[-1]["pickKey"] == ""
    # An unbound row shows the unbound label and has nothing left to clear.
    assert sidebar.btn_pick.text() == i18n.tr("未绑定")
    assert not sidebar.btn_pick_none.isEnabled()
    assert not _shown(sidebar.btn_pick_none)


def test_binding_again_reenables_the_none_button(sidebar, monkeypatch):
    monkeypatch.setattr("ui.settings_sidebar.config.save_hotkey_config",
                        lambda cfg: None)

    sidebar.btn_hide_none.click()
    assert sidebar.btn_hide_none.isEnabled() is False
    assert not _shown(sidebar.btn_hide_none)

    sidebar.btn_hide.val = "Ctrl+Alt+U"
    sidebar.save_hotkeys("Ctrl+Alt+U")
    assert sidebar.btn_hide_none.isEnabled() is True
    assert _shown(sidebar.btn_hide_none)
    assert sidebar.cfg["hideWindowKey"] == "Ctrl+Alt+U"


def test_refresh_ui_reflects_an_unbound_hotkey(sidebar, monkeypatch):
    cfg = dict(sidebar.cfg)
    cfg["pickKey"] = ""
    monkeypatch.setattr("ui.settings_sidebar.config.load_hotkey_config",
                        lambda: dict(cfg))
    monkeypatch.setattr("ui.settings_sidebar.config.save_hotkey_config",
                        lambda cfg: None)

    sidebar.reload_external_settings()

    assert sidebar.btn_pick.val == ""
    assert sidebar.btn_pick.text() == i18n.tr("未绑定")
    assert not sidebar.btn_pick_none.isEnabled()
    assert not _shown(sidebar.btn_pick_none)


def test_dedicated_lab_local_hotkey_defaults_unbound_and_round_trips(sidebar, monkeypatch):
    monkeypatch.setattr("ui.settings_sidebar.config.save_hotkey_config",
                        lambda cfg: None)
    assert sidebar.cfg["toggleLabLocalKey"] == ""
    assert sidebar.btn_lab_local.val == ""
    assert sidebar.btn_lab_local.text() == i18n.tr("未绑定")
    assert not sidebar.btn_lab_local_none.isEnabled()
    assert not _shown(sidebar.btn_lab_local_none)

    sidebar.btn_lab_local.val = "M"
    sidebar.save_hotkeys("M")
    assert sidebar.cfg["toggleLabLocalKey"] == "M"
    assert sidebar.btn_lab_local_none.isEnabled()
    assert _shown(sidebar.btn_lab_local_none)

    sidebar.btn_lab_local_none.click()
    assert sidebar.cfg["toggleLabLocalKey"] == ""
    assert sidebar.btn_lab_local.val == ""
    assert not _shown(sidebar.btn_lab_local_none)


def test_delete_and_backspace_unbind_during_capture(sidebar):
    """Pressing Delete/Backspace while recording is the keyboard path to "无"."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QKeyEvent

    button = sidebar.btn_pick
    changed = []
    button.hotkeyChanged.connect(changed.append)

    for key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
        button.val = "Ctrl+Alt+Q"
        button.waiting_for_key = True
        button.keyPressEvent(QKeyEvent(
            QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
        assert button.val == "", f"{key} did not unbind"
        assert button.text() == i18n.tr("未绑定")
        assert button.waiting_for_key is False
        assert changed[-1] == ""

    assert sidebar.cfg["pickKey"] == ""


def test_left_click_cancels_capture_and_side_button_still_binds(sidebar):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    from ui.hotkey_button import capture_active

    button = sidebar.btn_grayscale
    changed = []
    button.hotkeyChanged.connect(changed.append)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert capture_active()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert not capture_active() and not button.waiting_for_key
    assert not changed
    assert button.val == sidebar.cfg["grayscaleFilterKey"] == DEFAULT_HOTKEYS["grayscaleFilterKey"]

    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(button, Qt.MouseButton.XButton1)
    assert changed == ["X1"]


def test_legacy_left_click_hotkeys_are_unbound(tmp_path, monkeypatch):
    from core import config
    from ui.panels import flip

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    cfg = config.default_hotkey_config()
    cfg.update(grayscaleFilterKey="LeftButton", toggleLabKey=" leftbutton ",
               regionGrayscaleKey="MiddleButton", pickKey="Left",
               floatingWindowHotkeys={"wheel": {"tab_key": "LeftButton", "popup_key": "X2"}})
    config.save_hotkey_config(cfg)
    for loaded in (config.load_startup_config(), config.load_hotkey_config(),
                   config.import_settings(config.export_settings(cfg))):
        assert loaded["grayscaleFilterKey"] == loaded["toggleLabKey"] == ""
        assert loaded["regionGrayscaleKey"] == "MiddleButton"
        assert loaded["pickKey"] == "Left"
        prefs = config.get_floating_window_hotkeys(loaded, "wheel")
        assert prefs["tab_key"] == "" and prefs["popup_key"] == "X2"
    group = {"front": ["wheel"], "back": [], "hotkey": "LeftButton"}
    assert flip.hotkey_target(group) is None
    flip.clean_group_options([group])
    assert "hotkey" not in group


def test_left_button_never_registers_but_still_dismisses_popups(monkeypatch):
    from core import global_hotkeys
    from ui.window.hotkey_mixin import HotkeyMixin

    calls = []
    monkeypatch.setattr(global_hotkeys, "_bound_mouse_names", {})
    monkeypatch.setattr(global_hotkeys, "_bound_mouse_hotkeys", {})
    monkeypatch.setattr(global_hotkeys._win_hooks, "ensure_hooks_alive", lambda **kw: None)
    monkeypatch.setattr(global_hotkeys._mouse, "on_button", lambda *a, **kw: calls.append(kw))
    monkeypatch.setattr(global_hotkeys.keyboard, "add_hotkey", lambda *a, **kw: calls.append(a))
    HotkeyMixin._bind_global_slot("grayscaleFilterKey", "LeftButton")
    global_hotkeys.bind_mouse_hotkey("regionGrayscaleKey", "LeftButton")
    assert not calls
    assert global_hotkeys.is_outside_click_button("LeftButton")


def test_escape_cancels_capture_without_unbinding(sidebar):
    """Escape must never destroy a binding — it only cancels the recording."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QKeyEvent

    button = sidebar.btn_pick
    button.waiting_for_key = True
    button.keyPressEvent(QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape,
        Qt.KeyboardModifier.NoModifier))

    assert button.val == DEFAULT_HOTKEYS["pickKey"]
    assert button.waiting_for_key is False


def test_shifted_digit_capture_uses_windows_number_key(sidebar):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent

    button = sidebar.btn_grayscale
    button.waiting_for_key = True
    mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
    button.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Home, mods))
    assert button.waiting_for_key
    button.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Percent, mods, 6, 0x35, 0, "%"))
    assert not button.waiting_for_key
    assert button.val == sidebar.cfg["grayscaleFilterKey"] == "Ctrl+Shift+5"


def test_unbound_values_survive_a_real_disk_round_trip(tmp_path, monkeypatch):
    """The empty string must survive JSON save + load, not just the save call.

    ``_merge_with_defaults`` back-fills *missing* keys from the defaults, so an
    unbound key that got dropped or coerced on the way to disk would silently
    re-bind itself on the next start.
    """
    from core import config

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    cfg = config.load_hotkey_config()
    for key in HOTKEY_WIDGETS:
        cfg[key] = ""
    config.save_hotkey_config(dict(cfg))

    reloaded = config.load_hotkey_config()

    assert {key: reloaded[key] for key in HOTKEY_WIDGETS} == {
        key: "" for key in HOTKEY_WIDGETS}


def test_update_hotkey_bindings_skips_unbound_values(monkeypatch):
    """An unbound hotkey must never reach keyboard/mouse registration."""
    from ui.window.hotkey_mixin import HotkeyMixin

    keyboard_binds, mouse_binds = [], []
    # Stub the OS hooks, not bind_hotkey itself: the empty-string guard inside
    # bind_hotkey is exactly what this test exercises.
    monkeypatch.setattr("core.global_hotkeys.keyboard.add_hotkey",
                        lambda name, cb, suppress=False: keyboard_binds.append(name))
    monkeypatch.setattr("core.global_hotkeys.keyboard.remove_hotkey",
                        lambda name: None)
    monkeypatch.setattr("core.global_hotkeys.unbind_all", lambda: None)
    monkeypatch.setattr("core.global_hotkeys.bind_mouse_hotkey",
                        lambda htype, value: mouse_binds.append((htype, value)))

    class FakeWindow(HotkeyMixin):
        def __init__(self, cfg):
            self.cfg = cfg

    cfg = {key: "" for key in HOTKEY_WIDGETS}
    cfg["pickKey"] = "Ctrl+Alt+Q"
    FakeWindow(cfg).update_hotkey_bindings()

    # The hard-wired settings escape hatch is always registered: it owns no
    # user-configurable slot, so an all-unbound profile can never silence it.
    assert OPEN_SETTINGS_FALLBACK in keyboard_binds
    # Everything else comes from the config — and an unbound value must vanish.
    assert [name for name in keyboard_binds
            if name != OPEN_SETTINGS_FALLBACK] == ["ctrl+alt+q"]
    assert mouse_binds == []


def test_global_tab_hotkeys_default_unbound_and_round_trip(sidebar, tmp_path, monkeypatch):
    """Global wheel/slider tab hotkeys default to unbound and persist across save/load."""
    from core import config

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    assert sidebar.cfg["toggleWheelTabGlobalKey"] == ""
    assert sidebar.cfg["toggleSliderTabGlobalKey"] == ""
    assert sidebar.btn_wheel_tab_global.val == ""
    assert sidebar.btn_slider_tab_global.val == ""
    assert not _shown(sidebar.btn_wheel_tab_global_none)
    assert not _shown(sidebar.btn_slider_tab_global_none)

    sidebar.btn_wheel_tab_global.val = "Ctrl+Alt+1"
    sidebar.btn_slider_tab_global.val = "Ctrl+Alt+2"
    sidebar.save_hotkeys()
    assert _shown(sidebar.btn_wheel_tab_global_none)
    assert _shown(sidebar.btn_slider_tab_global_none)

    reloaded = config.load_hotkey_config()
    assert reloaded["toggleWheelTabGlobalKey"] == "Ctrl+Alt+1"
    assert reloaded["toggleSliderTabGlobalKey"] == "Ctrl+Alt+2"

    sidebar.btn_wheel_tab_global_none.click()
    sidebar.btn_slider_tab_global_none.click()
    assert sidebar.cfg["toggleWheelTabGlobalKey"] == ""
    assert sidebar.cfg["toggleSliderTabGlobalKey"] == ""
    assert not _shown(sidebar.btn_wheel_tab_global_none)
    assert not _shown(sidebar.btn_slider_tab_global_none)
