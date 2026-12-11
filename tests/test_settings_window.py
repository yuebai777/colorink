"""Smoke tests for the independent SettingsWindow.

Verifies that SettingsWindow wraps SettingsSidebar correctly,
positioning, show/hide, theme colours, and pickingThemePoint
signal integration all work.
"""

import os
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QPushButton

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

    return StubMainWindow()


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
    return sw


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
        assert sidebar.stack.count() == 11

    def test_nav_labels(self, sidebar):
        expected = ["快捷键", "界面", "窗口", "色环", "LAB", "滑块", "面板", "屏幕取色", "灰度滤镜", "同步", "系统"]
        for i, text in enumerate(expected):
            assert sidebar.nav.item(i).text() == text

    def test_each_page_is_scroll_area(self, sidebar):
        from PyQt6.QtWidgets import QScrollArea
        for i in range(sidebar.stack.count()):
            assert isinstance(sidebar.stack.widget(i), QScrollArea)

    def test_combo_module_in_picker_page(self, sidebar):
        # Page index 3 = "取色器"
        picker_page = sidebar.stack.widget(3)
        assert picker_page.isAncestorOf(sidebar.combo_module)

    def test_combo_theme_in_interface_page(self, sidebar):
        # Page index 1 = "界面"
        interface_page = sidebar.stack.widget(1)
        assert interface_page.isAncestorOf(sidebar.combo_theme)

    def test_language_combo_in_system_page(self, sidebar):
        # 语言放在“系统”页
        system_page = sidebar.stack.widget(10)
        assert system_page.isAncestorOf(sidebar.cmb_language)

    def test_grayscale_in_filter_page(self, sidebar):
        # Page index 8 = "灰度滤镜"
        filter_page = sidebar.stack.widget(8)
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
        cols_items = [sidebar.combo_history_cols.itemText(i)
                      for i in range(sidebar.combo_history_cols.count())]
        assert "16" in cols_items
        assert "2" not in cols_items

        rows_items = [sidebar.combo_history_rows.itemText(i)
                      for i in range(sidebar.combo_history_rows.count())]
        assert "8" in rows_items

    def test_max_cols_rows_updated(self):
        """MAX_COLS == 16, MAX_ROWS == 8."""
        from ui.color_history import MAX_COLS, MAX_ROWS
        assert (MAX_COLS, MAX_ROWS) == (16, 8)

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
        wheel_page = sidebar.stack.widget(3)
        eyedropper_page = sidebar.stack.widget(7)
        assert not wheel_page.isAncestorOf(sidebar.btn_zoom_dec)
        assert eyedropper_page.isAncestorOf(sidebar.btn_zoom_dec)
        assert eyedropper_page.isAncestorOf(sidebar.combo_picker_sample_size)
        assert eyedropper_page.isAncestorOf(sidebar.cb_picker_shortcuts_hint)

    def test_wheel_page_is_grouped_into_five_cards(self, sidebar):
        from PyQt6.QtWidgets import QLabel
        wheel_page = sidebar.stack.widget(3)
        headers = [
            lbl.text() for lbl in wheel_page.findChildren(QLabel)
            if lbl.objectName() == "SectionHeader"
        ]
        assert headers == ["取色区显示", "基础与布局", "取色辅助",
                           "模块标签栏", "浮出色图窗口"]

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

    def test_history_settings_merged(self, sidebar):
        assert "History" not in sidebar.slider_rows
        assert hasattr(sidebar, "cb_history")
        sliders_page = sidebar.stack.widget(5)
        assert sliders_page.isAncestorOf(sidebar.cb_history)
        assert sliders_page.isAncestorOf(sidebar.combo_history_cols)
        assert sliders_page.isAncestorOf(sidebar.combo_history_rows)

    def test_slider_rows_are_show_switches_only(self, sidebar):
        """顺序改成拖面板了，这里只剩"显示/隐藏"。"""
        cb, row = sidebar.slider_rows["HSV"]
        assert cb.isCheckable()
        assert not sidebar.findChildren(QPushButton, "OrderButton")
        assert not hasattr(sidebar, "btn_hist_up")

    def test_advanced_is_regular_section(self, sidebar):
        """高级 is a plain section (no collapse toggle) with its controls."""
        from PyQt6.QtWidgets import QLabel
        sliders_page = sidebar.stack.widget(5)
        panels_page = sidebar.stack.widget(6)
        headers = [
            lbl.text() for lbl in sliders_page.findChildren(QLabel)
            if lbl.objectName() == "SectionHeader"
        ]
        assert "高级" in headers
        assert sliders_page.isAncestorOf(sidebar.btn_scroll_dec)
        assert panels_page.isAncestorOf(sidebar.lbl_same_space)
        assert panels_page.isAncestorOf(sidebar.lbl_diff_space)
        # No collapsible headers remain anywhere
        assert not sliders_page.findChildren(QPushButton, "CollapseHeader")
        assert not panels_page.findChildren(QPushButton, "CollapseHeader")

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

    def test_slider_rows_follow_the_configured_order(self, sidebar):
        """行的先后要跟窗口里一致——这是这张卡现在唯一的顺序职责。"""
        sidebar.cfg["orderSlidersRGB"] = 6
        sidebar.cfg["orderSlidersOKLCh"] = 1
        sidebar._reorder_slider_rows_ui()
        layout = sidebar._sl_order_layout
        rows = [layout.itemAt(i) for i in range(layout.count())]
        order = [key for key, (_cb, row) in sidebar.slider_rows.items()
                 if row in rows]
        placed = [key for key, (_cb, row) in sidebar.slider_rows.items()]
        assert set(order) == set(placed)
        first = rows.index(sidebar.slider_rows["OKLCh"][1])
        last = rows.index(sidebar.slider_rows["RGB"][1])
        assert first < last
        # 顺序按钮(btn_hist_up/down)已随"拖面板来排顺序"移除;
        # test_slider_rows_are_show_switches_only 负责断言没有任何残留。
        assert not hasattr(sidebar, "btn_hist_down")

    def test_sync_and_versions_share_one_card(self, sidebar):
        software_page = sidebar.stack.widget(9)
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
        }


def test_lab_checkerboard_setting_round_trip(sidebar):
    sidebar.cb_show_lab_checkerboard.setChecked(False)
    sidebar.save_settings()
    assert sidebar.cfg["showLabCheckerboard"] is False

    sidebar.cb_show_lab_checkerboard.setChecked(True)
    sidebar.save_settings()
    assert sidebar.cfg["showLabCheckerboard"] is True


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




