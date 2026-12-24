"""Settings hover-tooltip coverage.

Verifies that every control in the settings tooltip catalog gets a non-empty
tooltip when the sidebar is built, and that each newly added Chinese tip has an
English translation (so English mode never silently falls back to Chinese).
"""

import os
import tempfile

import pytest

from core import i18n
from core.config import load_hotkey_config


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
def sidebar(qapp, monkeypatch):
    from core import config

    tmp = tempfile.mkdtemp(prefix="colorink-tooltips-")
    monkeypatch.setattr(config, "get_user_data_dir", lambda: tmp)

    from PyQt6.QtWidgets import QWidget

    class StubCompanionSync:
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
    return s


def test_catalog_tooltips_are_applied(sidebar):
    from ui.settings.tooltips import _SETTINGS_TOOLTIPS

    for name, tip in _SETTINGS_TOOLTIPS.items():
        widget = getattr(sidebar, name, None)
        assert widget is not None, f"settings control missing: {name}"
        assert widget.toolTip() == tip, f"tooltip mismatch on {name}"


@pytest.mark.parametrize("lang, main_only, main, tabs", [
    (i18n.LANG_ZH, "只切换主窗口", "主窗口", "标签"),
    (i18n.LANG_EN, "main window only", "main window", "tab"),
])
def test_picker_shortcuts_distinguish_main_view_from_floating_tabs(sidebar, lang, main_only, main, tabs):
    from PyQt6.QtWidgets import QLabel

    previous = i18n.get_language()
    try:
        i18n.set_language(lang)
        sidebar.retranslate()
        assert main_only in sidebar.btn_lab_global.toolTip()
        assert main in sidebar.btn_lab_local.toolTip()
        hint = sidebar.card_floating_hotkeys.findChild(QLabel, "StatusHint")
        assert tabs in hint.text()
    finally:
        i18n.set_language(previous)


def test_workspace_tooltips_are_applied(sidebar):
    from PyQt6.QtWidgets import QWidget
    from ui.settings.tooltips import _WORKSPACE_TOOLTIPS
    from ui.panels import registry

    host = QWidget()
    pages = [sidebar.workspace_properties(pid, host) for pid in (
        registry.PICKER, registry.LAB_FLOAT_ID, registry.SWATCH_BAR,
        registry.HISTORY, registry.COLOR_GROUPS, registry.MIXER, "sliders.hsv", "layout")]
    for name, tip in _WORKSPACE_TOOLTIPS.items():
        widgets = [getattr(page, name) for page in pages if hasattr(page, name)]
        assert widgets and all(widget.toolTip() == tip for widget in widgets), name


def test_ringless_tooltips_are_applied(sidebar):
    from PyQt6.QtWidgets import QWidget
    host = QWidget()
    rs = sidebar.workspace_properties("picker", host).ringless_settings
    assert rs.enabled_checkbox.toolTip()
    assert rs.control_bar_position_combo.toolTip()
    assert rs.side_combo.toolTip()


def test_all_new_tips_have_english_translations(qapp):
    from ui.settings.tooltips import _SETTINGS_TOOLTIPS, _WORKSPACE_TOOLTIPS

    tips = (
        list(_SETTINGS_TOOLTIPS.values())
        + list(_WORKSPACE_TOOLTIPS.values())
        + [
            "隐藏色环并放大取色切片，界面更紧凑；可继续选择控制栏位置和前景/背景色位置",
            "隐藏色环后控制栏显示在上方还是下方",
            "控制栏中前景/背景色块放在左侧还是右侧",
            "关闭设置窗口",
        ]
    )
    i18n.set_language(i18n.LANG_EN)
    try:
        missing = [tip for tip in tips if i18n.tr(tip) == tip]
    finally:
        i18n.set_language(i18n.LANG_ZH)
    assert not missing, f"untranslated tooltips: {missing}"


def test_hide_on_menu_checkbox_persists_to_config(sidebar):
    assert sidebar.cb_hide_on_menu.isChecked() is False
    sidebar.cb_hide_on_menu.setChecked(True)
    reloaded = load_hotkey_config()
    assert reloaded.get("hideOnPopupMenu") is True
    sidebar.cb_hide_on_menu.setChecked(False)
    assert load_hotkey_config().get("hideOnPopupMenu") is False

