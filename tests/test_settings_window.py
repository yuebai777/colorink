"""Smoke tests for the independent SettingsWindow.

Verifies that SettingsWindow wraps SettingsSidebar correctly,
positioning, show/hide, theme colours, and pickingThemePoint
signal integration all work.
"""

import os
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QWidget

from core import i18n
from core.config import load_hotkey_config

# ── Fixtures ────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def qapp():
    """Provide a QApplication for the test module (offscreen)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    # Pin the UI language so text assertions are deterministic regardless of
    # the machine's locale.
    from core import i18n

    i18n.set_language(i18n.LANG_ZH)

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture
def stub_main_window(qapp, tmp_path, monkeypatch):
    """Minimal stub of Colorink main window — must be a QWidget to satisfy
    QScrollArea(parent).

    Isolates the config directory to *tmp_path* so the stub (and the sidebar
    built from it) never read or write the real %APPDATA%\\Colorink config —
    whose values vary by machine (e.g. ``showTitleBar``) and would otherwise
    make assertions non-deterministic."""
    from core import config as _config
    monkeypatch.setattr(_config, "get_user_data_dir", lambda: str(tmp_path))

    from PyQt6.QtWidgets import QWidget

    class StubCompanionSync:
        _connected = False
        def _has_session(self): return False
        def _disconnect(self): pass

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

        def zoom_ui(self, *a, **k):
            pass

        def update_window_flags(self):
            pass

        def update_no_focus_policies(self):
            pass

    # These widgets hold Python references to one another. Release their Qt
    # children while the application is alive, rather than during pytest GC.
    host = StubMainWindow()
    yield host
    host.deleteLater()
    qapp.sendPostedEvents(host, QEvent.Type.DeferredDelete)


@pytest.fixture
def sidebar(stub_main_window, qapp):
    """Create a real SettingsSidebar with a stub parent.

    Mirrors main_window.init_ui: the sidebar starts explicitly hidden.
    """
    from ui.settings_sidebar import SettingsSidebar

    s = SettingsSidebar(stub_main_window)
    s.setVisible(False)
    stub_main_window.settings_sidebar = s
    return s


@pytest.fixture
def settings_window(stub_main_window, sidebar, qapp):
    """Create a SettingsWindow hosting the sidebar."""
    from ui.settings_window import SettingsWindow

    sw = SettingsWindow(stub_main_window, sidebar)
    yield sw
    sw.hide()
    sw.deleteLater()
    qapp.sendPostedEvents(sw, QEvent.Type.DeferredDelete)


# ── Tests ───────────────────────────────────────────────────────────────


class TestSettingsWindowConstruction:
    """SettingsWindow builds and contains the sidebar."""

    def test_sidebar_is_child(self, settings_window, sidebar):
        # sidebar Python attribute '_parent' is the stub main window
        assert sidebar._parent is settings_window._main_window
        assert settings_window.sidebar is sidebar

    def test_title_bar_has_settings_label(self, settings_window):
        tb = settings_window._title_bar
        assert tb._label.text() == "设置"

    def test_initial_state_is_hidden(self, settings_window):
        assert not settings_window.isVisible()

    def test_theme_and_size_are_applied_during_construction(self, settings_window):
        """Both must run in ``__init__``, before any ``settingChanged`` arrives.

        Regression guard: adding the ``cfg`` property once left
        ``_apply_window_theme()`` / ``_apply_fixed_size()`` stranded *after* its
        ``return`` — syntactically valid, silently dead. The window then had no
        stylesheet at all until the user touched a setting, so the title bar
        painted with system defaults (a pale strip in the dark themes).
        """
        assert settings_window.styleSheet(), "no theme applied during construction"
        assert settings_window._title_bar.styleSheet(), "title bar left unthemed"
        assert settings_window.height() > 0
        assert settings_window.width() == 520

    def test_cfg_is_the_main_windows_settings(self, settings_window, stub_main_window):
        """Child dialogs read ``parent().cfg``; it must be the live dict."""
        assert settings_window.cfg is stub_main_window.cfg


class TestLanguageSwitch:
    """Language changes re-apply immediately without a restart."""

    def test_retranslate_switches_nav_to_english(self, sidebar, qapp):
        i18n.set_language(i18n.LANG_EN)
        try:
            sidebar.retranslate()
            qapp.processEvents()
            assert sidebar.nav.item(0).text() == "Hotkeys"
        finally:
            i18n.set_language(i18n.LANG_ZH)

    def test_language_combo_applies_immediately(self, sidebar, qapp):
        i18n.set_language(i18n.LANG_ZH)
        try:
            with patch("ui.settings_sidebar.config.save_hotkey_config"):
                # Move to Chinese first (regardless of the persisted state),
                # then to English — both via the combo signal path.
                sidebar.cmb_language.setCurrentIndex(sidebar.cmb_language.findData("zh"))
                qapp.processEvents()
                sidebar.cmb_language.setCurrentIndex(sidebar.cmb_language.findData("en"))
                qapp.processEvents()
            assert sidebar.nav.item(0).text() == "Hotkeys"
        finally:
            i18n.set_language(i18n.LANG_ZH)


class TestShowNearMainWindow:
    """show_near_main_window() brings the window on-screen."""

    def test_show_makes_visible(self, settings_window, qapp):
        settings_window.show_near_main_window()
        qapp.processEvents()
        assert settings_window.isVisible()

    def test_sidebar_becomes_visible_with_window(self, settings_window, qapp):
        """The sidebar was setVisible(False) on the main window — hosting it in
        the settings window must restore its visibility."""
        settings_window.show_near_main_window()
        qapp.processEvents()
        assert settings_window.sidebar.isVisible()


class TestCloseButton:
    """Close button hides the window."""

    def test_close_hides_window(self, settings_window, qapp):
        settings_window.show_near_main_window()
        qapp.processEvents()
        assert settings_window.isVisible()

        settings_window._title_bar._btn_close.click()
        qapp.processEvents()
        assert not settings_window.isVisible()

    def test_close_restores_no_focus_when_enabled(
        self, settings_window, sidebar, stub_main_window, qapp
    ):
        """Closing settings must re-apply no-focus mode immediately."""
        stub_main_window.update_window_flags = MagicMock()
        stub_main_window.update_no_focus_policies = MagicMock()
        sidebar.cfg["noFocusMode"] = True
        settings_window.show_near_main_window()
        qapp.processEvents()
        stub_main_window.update_window_flags.reset_mock()
        stub_main_window.update_no_focus_policies.reset_mock()

        settings_window._title_bar._btn_close.click()
        qapp.processEvents()

        stub_main_window.update_window_flags.assert_called_once_with()
        stub_main_window.update_no_focus_policies.assert_called_once_with()


class TestThemeColors:
    """theme_colors() on the sidebar returns the expected dict shape."""

    def test_returns_four_keys(self, sidebar):
        c = sidebar.theme_colors()
        assert isinstance(c, dict)
        assert set(c.keys()) == {
            "bg", "text", "border", "bar_bg", "bar_text", "bar_muted",
            "accent", "muted", "success", "warning", "danger",
        }
        # Hex colors start with '#', alpha tokens are rgba(...) strings
        for key, v in c.items():
            assert isinstance(v, str)
            if key not in ("muted", "bar_muted"):
                assert v.startswith("#")


class TestPickingThemePoint:
    """pickingThemePoint signal hides/shows the settings window."""

    def test_true_hides_false_restores(self, settings_window, sidebar, qapp):
        # Show the window first
        settings_window.show_near_main_window()
        qapp.processEvents()
        assert settings_window.isVisible()

        # Emit True — window should hide
        sidebar.pickingThemePoint.emit(True)
        qapp.processEvents()
        assert not settings_window.isVisible()

        # Emit False — window should reappear
        sidebar.pickingThemePoint.emit(False)
        qapp.processEvents()
        assert settings_window.isVisible()

    def test_false_when_not_visible_does_not_show(self, settings_window, sidebar, qapp):
        # Start hidden — was_visible_before_pick is False
        assert not settings_window.isVisible()

        sidebar.pickingThemePoint.emit(False)
        qapp.processEvents()
        assert not settings_window.isVisible()


class TestTabStructure:
    """Verify the CSP-style rail + stacked-page structure after redesign."""

    def test_pages_exist(self, sidebar):
        assert hasattr(sidebar, "stack")
        assert sidebar.stack is not None
        assert sidebar.stack.count() == sidebar.nav.count() == 7

    def test_nav_labels(self, sidebar):
        expected = ["快捷键", "界面", "窗口", "屏幕取色", "灰度滤镜", "同步", "系统"]
        for i, text in enumerate(expected):
            assert sidebar.nav.item(i).text() == text

    def test_each_page_is_scroll_area(self, sidebar):
        from PyQt6.QtWidgets import QScrollArea
        for i in range(sidebar.stack.count()):
            assert isinstance(sidebar.stack.widget(i), QScrollArea)

    def test_workspace_controls_are_outside_the_preferences_stack(self, sidebar):
        host = QWidget()
        wheel = sidebar.workspace_properties("picker", host)
        assert wheel.isAncestorOf(wheel.combo_pos)
        assert not sidebar.stack.isAncestorOf(wheel.combo_pos)

    def test_combo_theme_in_interface_page(self, sidebar):
        # Page index 1 = "界面"
        interface_page = sidebar.stack.widget(1)
        assert interface_page.isAncestorOf(sidebar.combo_theme)

    def test_language_combo_in_system_page(self, sidebar):
        # 语言放在“系统”页
        system_page = sidebar.stack.widget(6)
        assert system_page.isAncestorOf(sidebar.cmb_language)

    def test_grayscale_in_filter_page(self, sidebar):
        # Page index 4 = "灰度滤镜"
        filter_page = sidebar.stack.widget(4)
        assert filter_page.isAncestorOf(sidebar.combo_grayscale_backend)

    def test_btn_pick_in_hotkeys_page(self, sidebar):
        # Page index 0 = "快捷键"
        hotkeys_page = sidebar.stack.widget(0)
        assert hotkeys_page.isAncestorOf(sidebar.btn_pick)

    def test_nav_selects_page(self, sidebar):
        """Rail selection switches the stacked page and is remembered."""
        sidebar.nav.setCurrentRow(3)
        assert sidebar.stack.currentIndex() == 3
        assert sidebar._last_settings_tab == 3


class TestCleanupAndHistoryOptions:
    """Verify autoFocusDrawingSoftware is fully removed and history options expanded."""

    def test_cb_auto_focus_drawing_removed(self, sidebar):
        """Sidebar no longer has cb_auto_focus_drawing attribute."""
        assert not hasattr(sidebar, "cb_auto_focus_drawing")

    def test_history_combo_options_expanded(self, sidebar):
        """combo_history_cols contains '16' and not '2'; combo_history_rows contains '8'."""
        host = QWidget()
        history = sidebar.workspace_properties("history", host)
        cols_items = [history.combo_history_cols.itemText(i)
                      for i in range(history.combo_history_cols.count())]
        assert "16" in cols_items
        assert "2" not in cols_items

        rows_items = [history.combo_history_rows.itemText(i)
                      for i in range(history.combo_history_rows.count())]
        assert "8" in rows_items

    def test_max_cols_rows_updated(self):
        """MAX_COLS == 24, MAX_ROWS == 48."""
        from ui.color_history import MAX_COLS, MAX_ROWS
        assert (MAX_COLS, MAX_ROWS) == (24, 48)

    def test_auto_focus_removed_from_main_window_source(self):
        """MainWindow source must not contain autoFocusDrawingSoftware or focus_drawing_software."""
        import inspect

        import ui.main_window as mw
        src = inspect.getsource(mw)
        assert "autoFocusDrawingSoftware" not in src
        assert "focus_drawing_software" not in src

    def test_auto_focus_removed_from_settings_sidebar_source(self):
        """SettingsSidebar source must not contain autoFocusDrawingSoftware or on_auto_focus_clicked."""
        import inspect

        import ui.settings_sidebar as ss
        src = inspect.getsource(ss)
        assert "autoFocusDrawingSoftware" not in src
        assert "on_auto_focus_clicked" not in src


class TestReorganizedSettings:
    """New grouping and interaction structure from the settings refactor."""

    def test_language_control_removed(self, sidebar):
        assert not hasattr(sidebar, "combo_lang")

    def test_follow_mouse_hotkey_and_toggle_in_same_card(self, sidebar):
        hotkeys_page = sidebar.stack.widget(0)
        assert hotkeys_page.isAncestorOf(sidebar.btn_follow)
        assert hotkeys_page.isAncestorOf(sidebar.cb_follow_mouse)

    def test_picker_zoom_in_eyedropper_page(self, sidebar):
        eyedropper_page = sidebar.stack.widget(3)
        assert eyedropper_page.isAncestorOf(sidebar.btn_zoom_dec)
        assert eyedropper_page.isAncestorOf(sidebar.combo_picker_sample_size)
        assert eyedropper_page.isAncestorOf(sidebar.cb_picker_shortcuts_hint)

    def test_picker_renderer_round_trip(self, sidebar):
        combo = sidebar.combo_picker_renderer
        assert combo.currentData() == "auto"
        for mode in ("gpu", "cpu", "auto"):
            combo.setCurrentIndex(combo.findData(mode))
            assert load_hotkey_config()["pickerRenderer"] == mode
            sidebar.refresh_ui()
            assert combo.currentData() == mode

    def test_eyedropper_settings_round_trip(self, sidebar):
        idx = sidebar.combo_picker_sample_size.findData(5)
        assert idx >= 0
        sidebar.combo_picker_sample_size.setCurrentIndex(idx)
        sidebar.cb_picker_shortcuts_hint.setChecked(False)
        sidebar.save_settings()
        assert sidebar.cfg["pickerSampleSize"] == 5
        assert sidebar.cfg["pickerShowShortcutsHint"] is False

        sidebar.cfg["pickerSampleSize"] = 3
        sidebar.cfg["pickerShowShortcutsHint"] = True
        from core import config as core_config
        core_config.save_hotkey_config(sidebar.cfg)
        sidebar.refresh_ui()
        assert sidebar.combo_picker_sample_size.currentData() == 3
        assert sidebar.cb_picker_shortcuts_hint.isChecked() is True

    def test_slider_and_layout_controls_are_separate(self, sidebar):
        host = QWidget()
        sliders = sidebar.workspace_properties("sliders.hsv", host)
        layout = sidebar.workspace_properties("layout", host)
        assert sliders.isAncestorOf(sliders.btn_scroll_dec)
        assert layout.isAncestorOf(layout.lbl_same_space)
        assert layout.isAncestorOf(layout.lbl_diff_space)
        assert not hasattr(sliders, "slider_rows")
        assert not hasattr(layout, "cb_panel_drag")

    def test_last_tab_is_remembered(self, sidebar):
        sidebar.stack.setCurrentIndex(3)
        assert sidebar._last_settings_tab == 3

    def test_title_bar_toggle_controls_exist(self, sidebar):
        hotkeys_page = sidebar.stack.widget(0)
        assert hotkeys_page.isAncestorOf(sidebar.btn_title_bar)
        window_page = sidebar.stack.widget(2)
        assert window_page.isAncestorOf(sidebar.cb_show_title_bar)
        assert sidebar.cb_show_title_bar.isChecked() is True

    def test_title_bar_hotkey_and_visibility_are_saved(self, sidebar):
        sidebar.btn_title_bar.val = "Ctrl+Alt+T"
        with patch("ui.settings_sidebar.config.save_hotkey_config"), \
             patch("ui.settings_sidebar.config.load_hotkey_config", side_effect=lambda: sidebar.cfg):
            sidebar.cb_show_title_bar.setChecked(False)
            sidebar.save_hotkeys()
            sidebar.save_settings()
        assert sidebar.cfg["toggleTitleBarKey"] == "Ctrl+Alt+T"
        assert sidebar.cfg["showTitleBar"] is False

    def test_sync_and_versions_share_one_card(self, sidebar):
        software_page = sidebar.stack.widget(5)
        assert software_page.isAncestorOf(sidebar.combo_software)
        assert software_page.isAncestorOf(sidebar.combo_csp)

    def test_config_management_buttons_exist(self, sidebar):
        assert hasattr(sidebar, "btn_export_config")
        assert hasattr(sidebar, "btn_import_config")
        assert hasattr(sidebar, "btn_reset_config")


class TestGrayscaleFilterSettings:
    """Native backend exposes screen targets and both grayscale modes."""

    def test_native_backend_lists_screens_and_both_modes(self, sidebar):
        screen_items = [
            sidebar.combo_grayscale_screen.itemText(i)
            for i in range(sidebar.combo_grayscale_screen.count())
        ]
        assert "all" in screen_items
        assert len(screen_items) >= 2
        assert sidebar.combo_grayscale_screen.isEnabled()

        mode_items = [
            sidebar.combo_grayscale_mode.itemText(i)
            for i in range(sidebar.combo_grayscale_mode.count())
        ]
        assert "OKLCh (感知均匀)" in mode_items
        assert "Luma (BT.709 标准)" in mode_items
        assert sidebar.combo_grayscale_mode.isEnabled()

    def test_mag_backend_limits_screen_and_mode(self, sidebar):
        sidebar._update_grayscale_screen_options("mag")
        sidebar._update_grayscale_mode_options("mag")

        assert sidebar.combo_grayscale_screen.count() == 1
        assert sidebar.combo_grayscale_screen.itemText(0) == "all"
        assert not sidebar.combo_grayscale_screen.isEnabled()

        assert sidebar.combo_grayscale_mode.count() == 1
        assert sidebar.combo_grayscale_mode.itemText(0) == "Luma (BT.709 标准)"
        assert not sidebar.combo_grayscale_mode.isEnabled()

    def test_dcomp_luma_config_mapping(self, sidebar):
        screen_items = [
            sidebar.combo_grayscale_screen.itemText(i)
            for i in range(sidebar.combo_grayscale_screen.count())
        ]
        target = next((item for item in screen_items if item != "all"), "all")
        for combo in (
            sidebar.combo_grayscale_screen,
            sidebar.combo_grayscale_mode,
            sidebar.combo_grayscale_backend,
        ):
            combo.blockSignals(True)
        sidebar.combo_grayscale_screen.setCurrentText(target)
        sidebar.combo_grayscale_mode.setCurrentText("Luma (BT.709 标准)")
        sidebar.combo_grayscale_backend.setCurrentText("OKLCh (DComp 显存直通)")
        for combo in (
            sidebar.combo_grayscale_screen,
            sidebar.combo_grayscale_mode,
            sidebar.combo_grayscale_backend,
        ):
            combo.blockSignals(False)

        cfg = sidebar._grayscale_filter_config()
        expected_screen = (
            target.split(":")[0].strip() if ":" in target else target
        )
        assert cfg == {
            "grayscaleFilterScreen": expected_screen,
            "grayscaleFilterMode": "luma",
            "grayscaleFilterBackend": "dcomp",
            "grayscaleDcompPresentMode": "gdi",
        }

    def test_mag_config_forces_all_screens(self, sidebar):
        sidebar.combo_grayscale_screen.blockSignals(True)
        sidebar.combo_grayscale_screen.setCurrentText(
            sidebar.combo_grayscale_screen.itemText(
                sidebar.combo_grayscale_screen.count() - 1
            )
        )
        sidebar.combo_grayscale_screen.blockSignals(False)
        sidebar.combo_grayscale_backend.blockSignals(True)
        sidebar.combo_grayscale_backend.setCurrentText("系统 Luma (Mag)")
        sidebar.combo_grayscale_backend.blockSignals(False)

        cfg = sidebar._grayscale_filter_config()
        assert cfg == {
            "grayscaleFilterScreen": "all",
            "grayscaleFilterMode": "luma",
            "grayscaleFilterBackend": "mag",
            "grayscaleDcompPresentMode": "gdi",
        }

    def test_dcomp_present_mode_combo_persists_and_disables_for_mag(self, sidebar):
        sidebar.combo_grayscale_backend.blockSignals(True)
        sidebar.combo_grayscale_present_mode.blockSignals(True)
        sidebar.combo_grayscale_backend.setCurrentIndex(
            sidebar.combo_grayscale_backend.findData("dcomp")
        )
        sidebar.combo_grayscale_present_mode.setCurrentIndex(
            sidebar.combo_grayscale_present_mode.findData("swapchain")
        )
        sidebar.combo_grayscale_backend.blockSignals(False)
        sidebar.combo_grayscale_present_mode.blockSignals(False)
        sidebar._update_grayscale_present_mode_options("dcomp")
        assert sidebar.combo_grayscale_present_mode.isEnabled() is True
        assert sidebar._grayscale_filter_config()["grayscaleDcompPresentMode"] == "swapchain"

        sidebar._update_grayscale_present_mode_options("mag")
        assert sidebar.combo_grayscale_present_mode.isEnabled() is False
        # Restore default so sibling tests see "gdi"
        sidebar.combo_grayscale_present_mode.blockSignals(True)
        sidebar.combo_grayscale_present_mode.setCurrentIndex(
            sidebar.combo_grayscale_present_mode.findData("gdi")
        )
        sidebar.combo_grayscale_present_mode.blockSignals(False)
        sidebar._update_grayscale_present_mode_options("dcomp")

    def test_dcomp_lists_all_inspection_modes_and_preserves_selection(self, sidebar):
        from core.dcomp_grayscale import INSPECTION_MODES

        sidebar._update_grayscale_mode_options("dcomp")
        keys = [
            sidebar.combo_grayscale_mode.itemData(i)
            for i in range(sidebar.combo_grayscale_mode.count())
        ]
        assert keys == [k for k, _, _ in INSPECTION_MODES]

        for mode_key in ("posterize_5", "chroma_heatmap", "mirror_h"):
            sidebar.combo_grayscale_backend.blockSignals(True)
            sidebar.combo_grayscale_mode.blockSignals(True)
            sidebar.combo_grayscale_backend.setCurrentIndex(
                sidebar.combo_grayscale_backend.findData("dcomp")
            )
            sidebar.combo_grayscale_mode.setCurrentIndex(
                sidebar.combo_grayscale_mode.findData(mode_key)
            )
            sidebar.combo_grayscale_backend.blockSignals(False)
            sidebar.combo_grayscale_mode.blockSignals(False)
            assert sidebar._grayscale_filter_config()["grayscaleFilterMode"] == mode_key

        assert sidebar.combo_region_grayscale_mode.count() == len(INSPECTION_MODES)
        sidebar._update_grayscale_mode_options("mag")
        assert sidebar.combo_region_grayscale_mode.count() == 1
        assert not sidebar.combo_region_grayscale_mode.isEnabled()


def test_lab_checkerboard_is_owned_by_workspace(sidebar):
    from core import config
    config.save_hotkey_config(dict(sidebar.cfg, showLabCheckerboard=False))
    sidebar.save_settings()
    assert not hasattr(sidebar, "cb_show_lab_checkerboard")
    assert config.load_hotkey_config()["showLabCheckerboard"] is False


def test_settings_show_hide_tolerate_a_deleted_main_window(sidebar, stub_main_window):
    """设置窗口在退出/主窗口已销毁后收尾时不得再调用已删除的主窗口。

    复现：全部滑块拖出后打开/关闭设置，进程退出时 SettingsSidebar 的
    hideEvent 会先于 MainWindow 销毁执行（或主窗口已被拖拽竞态销毁），
    任何对 update_window_flags 的调用都抛
    RuntimeError: wrapped C/C++ object of type MainWindow has been deleted。
    """
    from PyQt6.QtGui import QHideEvent, QShowEvent
    from PyQt6.QtWidgets import QApplication

    def boom(*args, **kwargs):
        raise RuntimeError("wrapped C/C++ object of type MainWindow has been deleted")

    stub_main_window.update_window_flags = boom
    stub_main_window.update_no_focus_policies = boom

    # 修复前这里把异常抛进 Qt 事件循环（闪退）。
    sidebar.hideEvent(QHideEvent())
    sidebar.showEvent(QShowEvent())


def test_window_border_toggle_control_exists_and_round_trips(sidebar):
    window_page = sidebar.stack.widget(2)
    assert window_page.isAncestorOf(sidebar.cb_show_window_border)
    assert sidebar.cb_show_window_border.isChecked() is True

    sidebar.cb_show_window_border.setChecked(False)
    sidebar.save_settings()
    assert sidebar.cfg["showWindowBorder"] is False

    sidebar.cb_show_window_border.setChecked(True)
    sidebar.save_settings()
    assert sidebar.cfg["showWindowBorder"] is True

    # Simulate external toggle (e.g. tray menu persisted to disk) followed by refresh_ui()
    from core import config as core_config

    sidebar.cfg["showWindowBorder"] = False
    core_config.save_hotkey_config(sidebar.cfg)
    sidebar.refresh_ui()
    assert sidebar.cb_show_window_border.isChecked() is False


def test_software_changed_prompts_companion_in_english_locale(sidebar, stub_main_window, monkeypatch):
    """_on_software_changed must inspect combo_software.currentData(), not translated text."""
    from PyQt6.QtCore import QTimer

    scheduled = []
    monkeypatch.setattr(QTimer, "singleShot", lambda _ms, fn: scheduled.append(fn))

    called = []
    stub_main_window.maybe_prompt_companion_connection = lambda: called.append(True)

    idx = sidebar.combo_software.findData("companion")
    assert idx >= 0
    sidebar.combo_software.blockSignals(True)
    sidebar.combo_software.setCurrentIndex(idx)
    sidebar.combo_software.blockSignals(False)

    # Pass an English-translated label to prove text comparison is no longer used.
    sidebar._on_software_changed("CSP Companion (phone)")
    assert len(scheduled) == 1
    scheduled[0]()
    assert called == [True]


def test_update_geometries_does_not_reposition_open_settings_window():
    """MainWindow resizes (e.g. toggling picker visibility) must not yank SettingsWindow."""
    import inspect
    from ui.window.layout import LayoutMixin

    src = inspect.getsource(LayoutMixin.update_geometries)
    assert "position_near_main_window" not in src


class TestHotkeyLayout:
    def test_single_visibility_option_updates_hint_and_persists(self, settings_window, sidebar, qapp):
        assert not hasattr(sidebar, 'cb_share_visibility')
        settings_window.show()
        qapp.processEvents()
        sidebar.btn_hide._finish_capture('J')
        assert not sidebar.cb_follow_mouse.isChecked()
        assert '原位' in sidebar._visibility_hint.text()
        assert 'J' in sidebar._visibility_hint.text()
        assert sidebar._visibility_hint.objectName() == 'StatusMuted'

        sidebar.cb_follow_mouse.setChecked(True)
        assert load_hotkey_config()['followMouseEnabled'] is True
        assert '按 J 隐藏' in sidebar._visibility_hint.text()
        assert sidebar._visibility_hint.objectName() == 'StatusLinked'

        sidebar.refresh_ui()
        assert sidebar.cb_follow_mouse.isChecked()
        assert '按 J 隐藏' in sidebar._visibility_hint.text()
        assert sidebar.btn_hide.isVisible() and sidebar.btn_follow.isVisible()
        settings_window.hide()

    def test_position_lock_explains_restore_in_place(self, sidebar):
        sidebar.btn_hide._finish_capture('J')
        sidebar.cb_follow_mouse.setChecked(True)
        sidebar.cb_lock_position.setChecked(True)
        assert '锁定' in sidebar._visibility_hint.text()
        assert not sidebar.cb_follow_mouse.isEnabled()
        sidebar.cb_lock_position.setChecked(False)
        assert sidebar.cb_follow_mouse.isEnabled()
        assert '鼠标处' in sidebar._visibility_hint.text()

    def test_duplicate_hide_and_follow_keys_conflict(self, settings_window, sidebar, qapp):
        settings_window.show()
        qapp.processEvents()
        with patch('PyQt6.QtWidgets.QMessageBox.exec') as prompt:
            sidebar.btn_hide._finish_capture('X1')
            sidebar.btn_follow._finish_capture('X1')
            prompt.assert_called_once()
        assert sidebar._conflict_banner.isVisible()
        assert all(b.property('hotkeyConflict') for b in (sidebar.btn_hide, sidebar.btn_follow))
        assert '移到鼠标位置' in sidebar._lbl_hotkey_conflict.text()
        sidebar.btn_follow_none.click()
        assert not sidebar._conflict_banner.isVisible()
        assert '鼠标侧键1' in sidebar._visibility_hint.text()
        settings_window.hide()

    def test_hotkey_columns_and_scopes(self, settings_window, sidebar, qapp):
        from PyQt6.QtWidgets import QLabel

        settings_window.show()
        qapp.processEvents()
        page = sidebar.stack.widget(0)
        labels = {label.text() for label in page.findChildren(QLabel)}
        assert {'翻转当前组', '主取色区翻面', '切换标签页', '指针处', '全局'} <= labels
        assert '鼠标' in sidebar.cb_follow_mouse.text()
        buttons = (sidebar.btn_hide, sidebar.btn_follow, sidebar.btn_lab_local,
                   sidebar.btn_lab_global, sidebar.btn_pick, sidebar.btn_popup_main)
        assert len({(b.mapTo(page, b.rect().topLeft()).x(), b.width()) for b in buttons}) == 1
        assert page.horizontalScrollBar().maximum() == 0
        settings_window.hide()

    def test_visibility_hint_mouse_key_is_localized(self, sidebar):
        i18n.set_language(i18n.LANG_EN)
        try:
            sidebar.retranslate()
            sidebar.btn_hide._finish_capture('X1')
            sidebar.cb_follow_mouse.setChecked(True)
            assert sidebar.btn_hide.text() == 'Mouse 4'
            assert 'Mouse 4' in sidebar._visibility_hint.text()
            assert sidebar.btn_hide_none.text() == 'Clear'
            assert sidebar.btn_lab_local.accessibleName() == 'Flip group · Hover'
        finally:
            i18n.set_language(i18n.LANG_ZH)

    def test_legacy_same_key_config_migrates_without_conflict(self, sidebar):
        from core import config

        config.save_hotkey_config(dict(sidebar.cfg, hideWindowKey='J', followMouseKey='j'))
        sidebar.reload_external_settings()
        assert sidebar.btn_hide.val == 'J'
        assert not sidebar.btn_follow.val
        assert sidebar.cb_follow_mouse.isChecked()
        assert sidebar._conflict_banner.isHidden()
        assert 'J' in sidebar._visibility_hint.text()


class TestGroupShortcutSettings:
    @pytest.fixture
    def grouped(self, sidebar, stub_main_window):
        from types import SimpleNamespace

        from core import config
        from ui.panels import flip
        from ui.window.workspace import WorkspaceMixin

        main = stub_main_window

        def group(front, back):
            return {'name': '明暗', 'front': [front], 'back': [back], 'flipped': False}

        main.cfg[flip.KEY] = [group('picker', 'lab.visualizer'), group('history', 'mixer')]
        opts = {'groups': [group('sliders.hsv', 'sliders.rgb')], 'spacing': 2, 'tabs': False}
        main.cfg[flip.FLOATS] = {'sliders.hsv': opts}
        win = SimpleNamespace(panel_id='sliders.hsv', panel_ids=['sliders.hsv', 'sliders.rgb'])
        main._unique_floating_windows = lambda: [win]
        main.floating_windows = lambda: dict.fromkeys(win.panel_ids, win)
        main._workspace_restoring = main._float_mutating = False
        main.editor_for = lambda window: None

        sidebar.settingChanged.connect(lambda: setattr(main, 'cfg', config.load_hotkey_config()))
        main._window_faces = WorkspaceMixin._window_faces.__get__(main)
        main.set_workspace_flip_hotkey = WorkspaceMixin.set_workspace_flip_hotkey.__get__(main)
        main.update_hotkey_bindings = MagicMock()
        config.save_hotkey_config(main.cfg)
        sidebar.refresh_ui()
        return sidebar, win

    def test_same_names_in_separate_windows_and_clear(self, grouped):
        sidebar, win = grouped
        first, second, floating = sidebar._group_hotkey_buttons
        assert first.accessibleName() != second.accessibleName() != floating.accessibleName()
        assert '主窗口' in first.accessibleName() and '浮窗' in floating.accessibleName()
        second._finish_capture('F6')
        floating._finish_capture('X2')
        assert win._workspace_options['groups'][0]['hotkey'] == 'X2'
        saved = load_hotkey_config()
        assert saved['floatingWorkspaces']['sliders.hsv']['groups'][0]['hotkey'] == 'X2'
        assert 'hotkey' not in saved['workspaceFlips'][0]
        assert saved['workspaceFlips'][1]['hotkey'] == 'F6'
        sidebar.refresh_ui()
        assert [b.val for b in sidebar._group_hotkey_buttons] == ['', 'F6', 'X2']
        sidebar._group_hotkey_buttons[1].unbind()
        assert 'hotkey' not in load_hotkey_config()['workspaceFlips'][1]

    def test_group_conflicts_with_hide_action(self, grouped):
        sidebar, _ = grouped
        group = sidebar._group_hotkey_buttons[-1]
        group._finish_capture(sidebar.btn_hide.val)
        assert group.property('hotkeyConflict') and sidebar.btn_hide.property('hotkeyConflict')
        assert '明暗' in sidebar._lbl_hotkey_conflict.text()
        assert '移到鼠标位置' not in sidebar._lbl_hotkey_conflict.text()
        sidebar.btn_hide.unbind()
        assert sidebar._conflict_banner.isHidden()

    def test_stale_row_never_writes_to_another_group(self, grouped):
        from core import config

        sidebar, _ = grouped
        old = sidebar._group_hotkey_buttons[0]
        current = sidebar._parent.cfg
        current['workspaceFlips'].pop(0)
        current['workspaceFlips'][0]['flipped'] = True
        config.save_hotkey_config(current)
        old._finish_capture('F7')
        assert load_hotkey_config()['workspaceFlips'] == [
            {'name': '明暗', 'front': ['history'], 'back': ['mixer'], 'flipped': True}]
        assert len(sidebar._group_hotkey_buttons) == 2

    def test_long_name_keeps_buttons_aligned(self, grouped, settings_window, qapp):
        sidebar, _ = grouped
        sidebar._parent.cfg['workspaceFlips'][0]['name'] = 'W' * 24
        settings_window.show()
        qapp.processEvents()
        page = sidebar.stack.widget(0)
        buttons = [sidebar.btn_hide, *sidebar._group_hotkey_buttons]
        assert len({(b.mapTo(page, b.rect().topLeft()).x(), b.width()) for b in buttons}) == 1
        assert page.horizontalScrollBar().maximum() == 0
        settings_window.hide()

    def test_replacing_hide_binding_from_float_and_back(self, grouped, settings_window, qapp):
        from PyQt6.QtWidgets import QMessageBox

        sidebar, _ = grouped
        settings_window.show()
        qapp.processEvents()

        def replace(box):
            next(b for b in box.buttons() if box.buttonRole(b) == QMessageBox.ButtonRole.AcceptRole).click()

        with patch.object(QMessageBox, 'exec', replace):
            key = sidebar.btn_hide.val
            sidebar._group_hotkey_buttons[-1]._finish_capture(key)
            saved = load_hotkey_config()
            assert not saved['hideWindowKey']
            assert saved['floatingWorkspaces']['sliders.hsv']['groups'][0]['hotkey'] == key
            sidebar.btn_hide._finish_capture(key)
            saved = load_hotkey_config()
            assert saved['hideWindowKey'] == key
            assert 'hotkey' not in saved['floatingWorkspaces']['sliders.hsv']['groups'][0]
            assert not sidebar._conflict_banner.isVisible()
        settings_window.hide()

    def test_group_and_hover_mouse_collision_is_visible(self, grouped):
        sidebar, _ = grouped
        sidebar.btn_lab_local._finish_capture('X1')
        sidebar._group_hotkey_buttons[0]._finish_capture('X1')
        assert sidebar.btn_lab_local.property('hotkeyConflict')
        assert sidebar._group_hotkey_buttons[0].property('hotkeyConflict')

    def test_group_remains_editable_if_its_float_has_no_visible_content(self, grouped):
        sidebar, _ = grouped
        sidebar._parent._floating_window_has_visible_content = lambda window: False
        sidebar.refresh_ui()
        assert len(sidebar._group_hotkey_buttons) == 3
        sidebar._group_hotkey_buttons[-1]._finish_capture('F10')
        assert load_hotkey_config()['floatingWorkspaces']['sliders.hsv']['groups'][0]['hotkey'] == 'F10'

    @pytest.mark.parametrize('slot', [0, 2])
    def test_edit_preserves_other_preferences_and_updates_export(self, grouped, slot):
        from core import config

        sidebar, _ = grouped
        latest = load_hotkey_config()
        latest['skippedUpdateVersion'] = '1.5.6'
        config.save_hotkey_config(latest)
        sidebar._group_hotkey_buttons[slot]._finish_capture('F10')
        saved = load_hotkey_config()
        assert saved['skippedUpdateVersion'] == '1.5.6'
        for key in ('workspaceFlips', 'floatingWorkspaces'):
            assert sidebar.cfg[key] == saved[key]
