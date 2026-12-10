"""Behavioral tests for per-app appearance (schema v8).

Covers the foreground debounce state machine, graded theme refresh, tracker
gating, and the settings UI's toggle / editing / preview lifecycle.
"""

import os
import sys
from typing import cast

import pytest

from core import config
from core.config import (
    get_app_appearance_override,
    has_active_app_appearance_overrides,
)


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    from core import i18n

    i18n.set_language(i18n.LANG_ZH)
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# ── Debounce / sticky foreground state ────────────────────────────────────


def _make_tracker_host(qapp, active_app="ps"):
    from PyQt6.QtWidgets import QWidget

    from ui.window.picker_actions import PickerActionsMixin

    class _TrackerHost(PickerActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"syncSoftware": "ps"}
            self.sync_thread = type("Sync", (), {"software_mode": active_app})()
            self.refresh_calls = 0

        def refresh_effective_appearance(self, *, force=False):
            self.refresh_calls += 1
            return "style"

    host = _TrackerHost()
    host.init_foreground_tracker()
    return host


def test_foreground_switch_is_debounced_by_180ms(qapp):
    from PyQt6.QtTest import QTest

    host = _make_tracker_host(qapp, active_app="ps")
    try:
        host._schedule_theme_app_switch("csp")
        assert host._pending_theme_app == "csp"
        assert host._theme_switch_timer.isActive()
        assert host._theme_switch_timer.interval() == 180

        QTest.qWait(230)
        assert host._active_theme_app == "csp"
        assert host._pending_theme_app is None
        assert host.refresh_calls == 1
    finally:
        host.deleteLater()


def test_rapid_switch_back_cancels_the_pending_switch(qapp):
    from PyQt6.QtTest import QTest

    host = _make_tracker_host(qapp, active_app="ps")
    try:
        host._schedule_theme_app_switch("csp")
        host._schedule_theme_app_switch("ps")

        assert host._pending_theme_app is None
        assert not host._theme_switch_timer.isActive()
        QTest.qWait(230)
        assert host._active_theme_app == "ps"
        assert host.refresh_calls == 0
    finally:
        host.deleteLater()


def test_none_and_unknown_apps_are_sticky(qapp):
    from PyQt6.QtTest import QTest

    host = _make_tracker_host(qapp, active_app="ps")
    try:
        host._schedule_theme_app_switch(None)
        host._schedule_theme_app_switch("notepadd")
        host._schedule_theme_app_switch("")

        assert host._pending_theme_app is None
        QTest.qWait(30)
        assert host._active_theme_app == "ps"
        assert host.refresh_calls == 0
    finally:
        host.deleteLater()


class _ForegroundSelf:
    cfg = {"onlyShowInCsp": True}
    _fg_exe_cache_pid = None
    _fg_exe_cache = ""
    settings_window = None
    settings_sidebar = None
    picker_overlay = None
    follow_mouse_active = False
    auto_hidden = True
    visible = False

    def __init__(self):
        self.scheduled = []

    def _schedule_theme_app_switch(self, app):
        self.scheduled.append(app)

    def isActiveWindow(self):
        return False

    def isVisible(self):
        return self.visible

    def show(self):
        self.visible = True

    def raise_(self):
        pass

    def hide(self):
        self.visible = False


def _stub_win32(monkeypatch, title, pid):
    import ui.main_window as mw
    import ui.window.picker_actions as pa

    class FakeWin:
        @staticmethod
        def GetForegroundWindow():
            return 777

        @staticmethod
        def GetWindowText(hwnd):
            return title

    class FakeProc:
        @staticmethod
        def GetWindowThreadProcessId(hwnd):
            return (0, pid)

    monkeypatch.setitem(sys.modules, "win32gui", FakeWin)
    monkeypatch.setitem(sys.modules, "win32process", FakeProc)
    # check_foreground_window resolves this name from picker_actions' module
    # globals, not from ui.main_window's re-export.
    monkeypatch.setattr(pa, "_resolve_process_exe", lambda pid: "python.exe")
    monkeypatch.setattr(mw, "_resolve_process_exe", lambda pid: "python.exe")


def test_non_drawing_foreground_does_not_schedule(qapp, monkeypatch):
    import ui.main_window as mw

    _stub_win32(monkeypatch, "chrome - google chrome", 424242)
    fake = _ForegroundSelf()
    mw.MainWindow.check_foreground_window(cast(mw.MainWindow, fake))
    assert fake.scheduled == []


def test_own_window_foreground_does_not_schedule(qapp, monkeypatch):
    import ui.main_window as mw

    _stub_win32(monkeypatch, "clip studio paint", os.getpid())
    fake = _ForegroundSelf()
    mw.MainWindow.check_foreground_window(cast(mw.MainWindow, fake))
    assert fake.scheduled == []


def test_other_drawing_app_foreground_schedules(qapp, monkeypatch):
    import ui.main_window as mw

    _stub_win32(monkeypatch, "clip studio paint", 424242)
    fake = _ForegroundSelf()
    mw.MainWindow.check_foreground_window(cast(mw.MainWindow, fake))
    assert fake.scheduled == ["csp"]


def test_active_per_app_overrides_keep_the_foreground_tracker_alive(
        qapp, monkeypatch):
    """Per-app overrides alone must defeat the early-return guard."""
    import ui.main_window as mw

    _stub_win32(monkeypatch, "clip studio paint", 424242)
    fake = _ForegroundSelf()
    fake.cfg = {
        "onlyShowInCsp": False,
        "hideOnPopupMenu": False,
        "syncSoftware": "sai",
        "perAppAppearanceEnabled": True,
        "appAppearanceOverrides": {"csp": {"ui-theme": "black"}},
    }
    mw.MainWindow.check_foreground_window(cast(mw.MainWindow, fake))
    assert fake.scheduled == ["csp"]


# ── Graded refresh ────────────────────────────────────────────────────────


class _RefreshHost:
    def __init__(self, cfg):
        from ui.theme_resolver import resolve_effective_appearance

        self.cfg = cfg
        self._resolve = resolve_effective_appearance
        self._last_applied_style_fp = None
        self._last_applied_layout_fp = None
        self.actions = []

    def effective_appearance(self):
        return self._resolve(self.cfg)

    def apply_style(self, scale=None):
        eff = self.effective_appearance()
        self.actions.append("style")
        self._last_applied_style_fp = eff.style_fingerprint
        self._last_applied_layout_fp = eff.layout_fingerprint

    def apply_theme(self, scale=None, is_resize_event=False):
        eff = self.effective_appearance()
        self.actions.append("theme")
        self._last_applied_style_fp = eff.style_fingerprint
        self._last_applied_layout_fp = eff.layout_fingerprint


def test_refresh_is_graded_noop_style_then_theme(qapp):
    from ui.window.theme import ThemeMixin

    cfg = dict(config.default_hotkey_config())
    cfg.update({"ui-theme": "gray", "sliderStyle": "default",
                "borderStyle": "auto"})
    host = _RefreshHost(cfg)

    assert ThemeMixin.refresh_effective_appearance(host) == "theme"
    assert ThemeMixin.refresh_effective_appearance(host) == "noop"

    cfg["ui-theme"] = "black"          # colour-only change
    assert ThemeMixin.refresh_effective_appearance(host) == "style"

    cfg["sliderStyle"] = "sai"         # layout change
    assert ThemeMixin.refresh_effective_appearance(host) == "theme"

    cfg["borderStyle"] = "csp"         # border-only layout change
    assert ThemeMixin.refresh_effective_appearance(host) == "theme"

    assert host.actions == ["theme", "style", "theme", "theme"]

    assert ThemeMixin.refresh_effective_appearance(host, force=True) == "theme"


# ── Tracker gating ────────────────────────────────────────────────────────


def test_needs_foreground_tracker_gating(qapp):
    from ui.window.picker_actions import PickerActionsMixin

    class Host:
        sync_thread = None

    host = Host()
    base = {"syncSoftware": "sai"}
    host.cfg = dict(base)
    assert PickerActionsMixin._needs_foreground_tracker(host) is False

    host.cfg = {**base, "perAppAppearanceEnabled": True,
                "appAppearanceOverrides": {}}
    assert PickerActionsMixin._needs_foreground_tracker(host) is False

    host.cfg = {**base, "perAppAppearanceEnabled": True,
                "appAppearanceOverrides": {"csp": {"ui-theme": "black"}}}
    assert PickerActionsMixin._needs_foreground_tracker(host) is True

    host.cfg = {**base, "perAppAppearanceEnabled": False,
                "appAppearanceOverrides": {"csp": {"ui-theme": "black"}}}
    assert PickerActionsMixin._needs_foreground_tracker(host) is False

    host.cfg = {**base, "perAppAppearanceEnabled": True,
                "appAppearanceOverrides": {"csp": {"dropperPointBar": {"x": 1, "y": 2}}}}
    assert PickerActionsMixin._needs_foreground_tracker(host) is False


# ── Settings UI ───────────────────────────────────────────────────────────


@pytest.fixture
def stub_main_window(qapp, tmp_path, monkeypatch):
    from core import config as _config
    from PyQt6.QtWidgets import QWidget

    monkeypatch.setattr(_config, "get_user_data_dir", lambda: str(tmp_path))

    class StubCompanionSync:
        _connected = False

        def _has_session(self):
            return False

        def _disconnect(self):
            pass

    class StubSyncThread:
        def __init__(self):
            self.software_mode = "csp"
            self.companion_sync = StubCompanionSync()

    class StubMainWindow(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.load_hotkey_config()
            self.cfg.setdefault("ui-theme", "auto")
            self.cfg.setdefault("fontSize", 100)
            self.sync_thread = StubSyncThread()
            self._active_theme_app = None
            self._appearance_preview_app = None
            self.preview_calls = []
            self.actions = []

        def set_appearance_preview_app(self, app_id):
            from core.config import normalize_app_appearance_id

            self._appearance_preview_app = normalize_app_appearance_id(app_id)
            self.preview_calls.append(self._appearance_preview_app)
            self.actions.append(("preview", self._appearance_preview_app))

        def apply_style(self, scale=None):
            self.actions.append("style")

        def apply_theme(self, scale=None, is_resize_event=False):
            self.actions.append("theme")

        def on_settings_saved(self):
            pass

        def zoom_ui(self, *a, **k):
            pass

        def update_window_flags(self):
            pass

        def update_no_focus_policies(self):
            pass

    return StubMainWindow()


@pytest.fixture
def sidebar(stub_main_window, qapp):
    from ui.settings_sidebar import SettingsSidebar

    s = SettingsSidebar(stub_main_window)
    s.setVisible(False)
    stub_main_window.settings_sidebar = s
    return s


def _select_target(sidebar, app_id):
    idx = sidebar.combo_appearance_target.findData(app_id)
    assert idx >= 0
    sidebar.combo_appearance_target.setCurrentIndex(idx)


def test_settings_controls_exist_and_default_off(sidebar):
    assert sidebar.cb_per_app_appearance.text() == "按绘画软件独立外观"
    assert sidebar.cb_per_app_appearance.isChecked() is False
    assert sidebar.row_app_appearance_scope.isHidden()

    targets = [sidebar.combo_appearance_target.itemData(i)
               for i in range(sidebar.combo_appearance_target.count())]
    assert targets == ["", "csp", "ps", "sai", "udm", "photocraft"]


def test_toggle_persists_and_shows_scope_row(sidebar, qapp, stub_main_window):
    sidebar.cb_per_app_appearance.setChecked(True)
    qapp.processEvents()

    assert sidebar.cfg["perAppAppearanceEnabled"] is True
    assert sidebar.row_app_appearance_scope.isHidden() is False
    assert sidebar._current_appearance_target() is None


def test_selecting_app_previews_and_shows_inherit_entries(
        sidebar, qapp, stub_main_window):
    sidebar.cb_per_app_appearance.setChecked(True)
    _select_target(sidebar, "csp")
    qapp.processEvents()

    assert stub_main_window._appearance_preview_app == "csp"
    assert stub_main_window.preview_calls[-1] == "csp"
    assert sidebar.combo_theme.itemData(0) == "inherit"
    assert sidebar.combo_slider_style.itemData(0) == "inherit"
    assert sidebar.combo_border_style.itemData(0) == "inherit"


def test_per_app_editing_writes_override_and_marks_target(
        sidebar, qapp, stub_main_window):
    sidebar.cb_per_app_appearance.setChecked(True)
    _select_target(sidebar, "csp")

    for combo in (sidebar.combo_theme, sidebar.combo_slider_style,
                  sidebar.combo_border_style):
        combo.blockSignals(True)
    sidebar.combo_theme.setCurrentIndex(
        sidebar.combo_theme.findData("black"))
    sidebar.combo_slider_style.setCurrentIndex(
        sidebar.combo_slider_style.findData("ps"))
    # border stays "inherit"
    sidebar.save_settings()
    qapp.processEvents()

    override = get_app_appearance_override(sidebar.cfg, "csp")
    assert override["ui-theme"] == "black"
    assert override["sliderStyle"] == "ps"
    assert "borderStyle" not in override

    idx = sidebar.combo_appearance_target.findData("csp")
    assert "●" in sidebar.combo_appearance_target.itemText(idx)
    assert " ●" in sidebar.combo_appearance_target.itemText(idx)

    # Global values were not overwritten.
    assert sidebar.cfg["ui-theme"] != "black"
    assert sidebar.cfg["sliderStyle"] != "ps"


def test_reset_clears_override_and_rebuilds_inherit(
        sidebar, qapp, stub_main_window):
    sidebar.cb_per_app_appearance.setChecked(True)
    _select_target(sidebar, "csp")
    sidebar.cfg["appAppearanceOverrides"] = {
        "csp": {"ui-theme": "black", "sliderStyle": "sai",
                "dropperColorBar": "#112233"}}
    sidebar._rebuild_appearance_combos_for_target("csp")

    assert sidebar.btn_reset_app_appearance.isHidden() is False
    sidebar._on_reset_app_appearance()
    qapp.processEvents()

    assert get_app_appearance_override(sidebar.cfg, "csp") == {}
    assert sidebar.cfg["appAppearanceOverrides"] == {}
    assert sidebar.combo_theme.currentData() == "inherit"
    assert sidebar.btn_reset_app_appearance.isHidden() is True


def test_save_per_app_partial_field_removes_only_that_field(
        sidebar, qapp, stub_main_window):
    sidebar.cb_per_app_appearance.setChecked(True)
    _select_target(sidebar, "csp")
    sidebar.cfg["appAppearanceOverrides"] = {
        "csp": {"ui-theme": "black", "sliderStyle": "ps"}}
    sidebar._rebuild_appearance_combos_for_target("csp")

    for combo in (sidebar.combo_theme, sidebar.combo_slider_style,
                  sidebar.combo_border_style):
        combo.blockSignals(True)
    sidebar.combo_theme.setCurrentIndex(
        sidebar.combo_theme.findData("inherit"))
    sidebar.save_settings()

    override = get_app_appearance_override(sidebar.cfg, "csp")
    assert "ui-theme" not in override
    assert override["sliderStyle"] == "ps"


def test_per_app_border_style_is_saved(sidebar, qapp, stub_main_window):
    sidebar.cb_per_app_appearance.setChecked(True)
    _select_target(sidebar, "csp")
    for combo in (sidebar.combo_theme, sidebar.combo_slider_style,
                  sidebar.combo_border_style):
        combo.blockSignals(True)
    sidebar.combo_border_style.setCurrentIndex(
        sidebar.combo_border_style.findData("csp"))
    sidebar.save_settings()

    override = get_app_appearance_override(sidebar.cfg, "csp")
    assert override["borderStyle"] == "csp"
    assert "ui-theme" not in override
    assert "sliderStyle" not in override


def test_per_app_eyedropper_writes_override_not_global(
        sidebar, qapp, stub_main_window, monkeypatch):
    sidebar.cb_per_app_appearance.setChecked(True)
    _select_target(sidebar, "csp")
    for combo in (sidebar.combo_theme, sidebar.combo_slider_style,
                  sidebar.combo_border_style):
        combo.blockSignals(True)
    sidebar.combo_theme.setCurrentIndex(
        sidebar.combo_theme.findData("eyedropper"))
    sidebar.save_settings()

    monkeypatch.setattr(
        sidebar, "_grab_pixel_color", lambda x, y: "#336699")
    sidebar._eye_target = "bar"
    sidebar._on_eyedropper_point_picked(10, 20)

    override = get_app_appearance_override(sidebar.cfg, "csp")
    assert override["ui-theme"] == "eyedropper"
    assert override["dropperPointBar"] == {"x": 10, "y": 20}
    assert override["dropperColorBar"] == "#336699"
    assert "uiThemeDropperPointBar" not in sidebar.cfg
    assert "uiThemeDropperColorBar" not in sidebar.cfg


def test_theme_colors_uses_per_app_override(sidebar, qapp, stub_main_window):
    for cfg in (sidebar.cfg, stub_main_window.cfg):
        cfg["perAppAppearanceEnabled"] = True
        cfg["appAppearanceOverrides"] = {"csp": {"ui-theme": "black"}}
    stub_main_window._active_theme_app = "csp"
    stub_main_window._appearance_preview_app = None

    colors = sidebar.theme_colors()

    assert colors["bg"] == "#1e1e1e"
    assert colors["bar_bg"] == "#2d2d2d"


def test_settings_window_close_restores_live_appearance(
        sidebar, qapp, stub_main_window):
    from ui.settings_window import SettingsWindow

    window = SettingsWindow(stub_main_window, sidebar)
    try:
        window.show_near_main_window()
        qapp.processEvents()

        sidebar.cb_per_app_appearance.setChecked(True)
        _select_target(sidebar, "csp")
        qapp.processEvents()
        assert stub_main_window._appearance_preview_app == "csp"

        window.hide()
        qapp.processEvents()

        assert stub_main_window._appearance_preview_app is None
        assert sidebar.combo_appearance_target.currentData() == ""
        assert sidebar.combo_theme.currentData() == sidebar.cfg.get("ui-theme")
    finally:
        window.hide()
        window.deleteLater()


def test_settings_window_close_event_restores_live_appearance(
        sidebar, qapp, stub_main_window):
    from ui.settings_window import SettingsWindow

    window = SettingsWindow(stub_main_window, sidebar)
    try:
        window.show_near_main_window()
        qapp.processEvents()
        sidebar.cb_per_app_appearance.setChecked(True)
        _select_target(sidebar, "csp")
        qapp.processEvents()
        assert stub_main_window._appearance_preview_app == "csp"

        window.close()
        qapp.processEvents()

        assert not window.isVisible()
        assert stub_main_window._appearance_preview_app is None
        assert sidebar.combo_appearance_target.currentData() == ""
    finally:
        window.hide()
        window.deleteLater()


def test_internal_hide_keeps_target_and_preview(
        sidebar, qapp, stub_main_window):
    from ui.settings_window import SettingsWindow

    window = SettingsWindow(stub_main_window, sidebar)
    try:
        window.show_near_main_window()
        qapp.processEvents()
        sidebar.cb_per_app_appearance.setChecked(True)
        _select_target(sidebar, "csp")
        qapp.processEvents()

        stub_main_window._qr_scan_hiding = True
        window.hide()
        qapp.processEvents()

        assert stub_main_window._appearance_preview_app == "csp"
        assert sidebar.combo_appearance_target.currentData() == "csp"
    finally:
        stub_main_window._qr_scan_hiding = False
        window.hide()
        window.deleteLater()


def test_retranslate_preserves_the_edited_app(
        sidebar, qapp, stub_main_window):
    sidebar.cb_per_app_appearance.setChecked(True)
    _select_target(sidebar, "csp")
    qapp.processEvents()

    sidebar.retranslate()
    qapp.processEvents()

    assert sidebar.combo_appearance_target.currentData() == "csp"
    assert stub_main_window._appearance_preview_app == "csp"
    assert sidebar.combo_theme.itemData(0) == "inherit"


def test_eyedropper_pick_does_not_clear_preview(
        sidebar, qapp, stub_main_window):
    from ui.settings_window import SettingsWindow

    window = SettingsWindow(stub_main_window, sidebar)
    try:
        window.show_near_main_window()
        qapp.processEvents()
        sidebar.cb_per_app_appearance.setChecked(True)
        _select_target(sidebar, "csp")
        qapp.processEvents()

        sidebar.pickingThemePoint.emit(True)
        qapp.processEvents()
        assert window.isVisible() is False
        assert stub_main_window._appearance_preview_app == "csp"

        sidebar.pickingThemePoint.emit(False)
        qapp.processEvents()
        assert window.isVisible() is True
        assert stub_main_window._appearance_preview_app == "csp"
    finally:
        window.hide()
        window.deleteLater()


def test_has_active_overrides_helper():
    assert has_active_app_appearance_overrides({}) is False
    assert has_active_app_appearance_overrides({
        "perAppAppearanceEnabled": True,
        "appAppearanceOverrides": {"csp": {"dropperColorBar": "#112233"}},
    }) is False
    assert has_active_app_appearance_overrides({
        "perAppAppearanceEnabled": True,
        "appAppearanceOverrides": {"csp": {"borderStyle": "csp"}},
    }) is True
