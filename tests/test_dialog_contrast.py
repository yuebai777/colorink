"""Regression tests for readable text contrast in QMessageBox, QInputDialog, and PaletteExtractorDialog."""

from __future__ import annotations

import os

import pytest
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QApplication,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QWidget,
)

from core import config, i18n
from core.palette_extractor import ExtractedSwatch
from ui.onboarding import OnboardingDialog
from ui.palette_extractor_dialog import PaletteExtractorDialog, _SwatchButton
from ui.settings_sidebar import SettingsSidebar
from ui.theme_contrast import relative_luma


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    i18n.set_language(i18n.LANG_ZH)
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _luma_diff(c1: str, c2: str) -> float:
    return abs(relative_luma(c1) - relative_luma(c2))


def _assert_readable_message_box(parent: QWidget, label: str) -> None:
    box = QMessageBox(
        QMessageBox.Icon.Warning,
        "Colorink",
        i18n.tr(
            "助手未能启动，Colorink 将继续运行。请检查「随绘画软件启动」设置，"
            "或在托盘菜单中选择「完全退出（暂停联动）」。"
        ),
        QMessageBox.StandardButton.Ok,
        parent,
    )
    box.setInformativeText("Extra details")
    box.ensurePolished()
    box_bg = box.palette().color(QPalette.ColorRole.Window).name()
    lbl = box.findChild(QLabel, "qt_msgbox_label")
    info = box.findChild(QLabel, "qt_msgbox_informativelabel")
    btn = box.button(QMessageBox.StandardButton.Ok)
    assert lbl is not None and btn is not None
    lbl.ensurePolished()
    btn.ensurePolished()
    lbl_fg = lbl.palette().color(QPalette.ColorRole.WindowText).name()
    btn_bg = btn.palette().color(QPalette.ColorRole.Button).name()
    btn_fg = btn.palette().color(QPalette.ColorRole.ButtonText).name()
    assert _luma_diff(box_bg, lbl_fg) >= 110, (
        f"[{label}] Unreadable QMessageBox text: fg={lbl_fg} on bg={box_bg}"
    )
    if info is not None:
        info.ensurePolished()
        info_fg = info.palette().color(QPalette.ColorRole.WindowText).name()
        assert _luma_diff(box_bg, info_fg) >= 90, (
            f"[{label}] Unreadable QMessageBox info text: fg={info_fg} on bg={box_bg}"
        )
    assert _luma_diff(btn_bg, btn_fg) >= 90, (
        f"[{label}] Unreadable QMessageBox button: fg={btn_fg} on bg={btn_bg}"
    )
    box.deleteLater()


def _assert_readable_input_dialog(parent: QWidget, label: str) -> None:
    dlg = QInputDialog(parent)
    dlg.setLabelText("名称")
    dlg.sizeHint()
    dlg.ensurePolished()
    bg = dlg.palette().color(QPalette.ColorRole.Window).name()
    lbl = dlg.findChild(QLabel)
    edit = dlg.findChild(QLineEdit)
    btn = dlg.findChild(QPushButton)
    assert lbl is not None and edit is not None and btn is not None
    lbl.ensurePolished()
    edit.ensurePolished()
    btn.ensurePolished()
    lbl_fg = lbl.palette().color(QPalette.ColorRole.WindowText).name()
    edit_bg = edit.palette().color(QPalette.ColorRole.Base).name()
    edit_fg = edit.palette().color(QPalette.ColorRole.Text).name()
    btn_bg = btn.palette().color(QPalette.ColorRole.Button).name()
    btn_fg = btn.palette().color(QPalette.ColorRole.ButtonText).name()
    assert _luma_diff(bg, lbl_fg) >= 110, (
        f"[{label}] Unreadable QInputDialog label: fg={lbl_fg} on bg={bg}"
    )
    assert _luma_diff(edit_bg, edit_fg) >= 110, (
        f"[{label}] Unreadable QInputDialog edit: fg={edit_fg} on bg={edit_bg}"
    )
    assert _luma_diff(btn_bg, btn_fg) >= 90, (
        f"[{label}] Unreadable QInputDialog button: fg={btn_fg} on bg={btn_bg}"
    )
    dlg.deleteLater()


@pytest.mark.parametrize("theme_name,bg,bar_bg,text", [
    ("black", "#1e1e1e", "#141414", "#ffffff"),
    ("gray", "#b2b2b2", "#787878", "#222222"),
    ("white", "#f5f5f5", "#e4e4e4", "#222222"),
    ("eyedropper_dark", "#252528", "#18181b", "#ffffff"),
])
def test_dialogs_stay_readable_under_main_window_and_settings_qss(
    qapp, theme_name, bg, bar_bg, text
):
    from ui.dialog_theme import dialog_qss

    dcss = dialog_qss(bg=bg, bar_bg=bar_bg, font_size=12)

    # 1) MainWindow dark QLabel cascade + theme dialog_qss (reproduces user screenshot)
    mw_parent = QWidget()
    mw_parent.setStyleSheet(f'QLabel {{ color: {text}; font-size: 11px; }}\n{dcss}')
    _assert_readable_message_box(mw_parent, f"MainWindow/{theme_name}")
    _assert_readable_input_dialog(mw_parent, f"MainWindow/{theme_name}")

    # 2) PaletteExtractorDialog parented to MainWindow
    extractor = PaletteExtractorDialog(mw_parent)
    extractor.ensurePolished()
    ext_bg = extractor.palette().color(QPalette.ColorRole.Window).name()
    for child_lbl in extractor.findChildren(QLabel):
        if child_lbl is extractor.lbl_preview:
            continue
        child_lbl.ensurePolished()
        fg = child_lbl.palette().color(QPalette.ColorRole.WindowText).name()
        assert _luma_diff(ext_bg, fg) >= 110, (
            f"[PaletteExtractor/{theme_name}] Unreadable label {child_lbl.text()!r}: fg={fg} on bg={ext_bg}"
        )
    # Swatch button must preserve its own RGB fill.
    sw = _SwatchButton(
        ExtractedSwatch(rgb=(220, 40, 40), oklch=(0.56, 0.2, 28.0), hex_code="#dc2828", weight=0.5),
        extractor,
    )
    sw.ensurePolished()
    assert sw.palette().color(QPalette.ColorRole.Button).name() == "#dc2828"
    extractor.deleteLater()
    mw_parent.deleteLater()

    # 3) Real SettingsSidebar stylesheet (even default gray theme has white bar_text!)
    cfg = config.load_hotkey_config()
    cfg["ui-theme"] = "black" if theme_name == "black" else ("white" if theme_name == "white" else "gray")
    sidebar = SettingsSidebar()
    sidebar.cfg = cfg
    sidebar.apply_theme()
    _assert_readable_message_box(sidebar, f"SettingsSidebar/{theme_name}")
    _assert_readable_input_dialog(sidebar, f"SettingsSidebar/{theme_name}")
    sidebar.deleteLater()

    # 4) WorkspaceFlips transparent/borderless QPushButton + white QLabel cascade + dialog_qss
    flips_parent = QWidget()
    flips_parent.setStyleSheet(
        f"QLabel, QPushButton {{ color: {text}; background: transparent; border: none; }}\n{dcss}"
    )
    _assert_readable_message_box(flips_parent, f"WorkspaceFlips/{theme_name}")
    _assert_readable_input_dialog(flips_parent, f"WorkspaceFlips/{theme_name}")
    flips_parent.deleteLater()

    # 5) Real ColorGroupsWidget stylesheet
    from ui.color_groups import ColorGroupsWidget
    from core.color_groups import ColorGroupsStore

    cg_widget = ColorGroupsWidget(ColorGroupsStore())
    cg_widget.apply_theme(bg=bg, border_color="#555555", text=text)
    _assert_readable_message_box(cg_widget, f"ColorGroups/{theme_name}")
    cg_widget.deleteLater()


@pytest.mark.parametrize("dark", [True, False])
def test_onboarding_message_box_readable_before_main_window(qapp, dark):
    cfg = config.load_hotkey_config()
    cfg["ui-theme"] = "black" if dark else "white"
    dlg = OnboardingDialog(cfg, first_run=False)
    _assert_readable_message_box(dlg, f"Onboarding/dark={dark}")
    dlg.deleteLater()


@pytest.mark.parametrize("ui_theme", ["black", "gray", "white"])
def test_main_window_chrome_styles_make_child_dialogs_readable(qapp, ui_theme):
    """Real ui.window.theme._apply_window_chrome_styles must style child QMessageBox/QInputDialog."""
    from types import SimpleNamespace
    from ui.theme_resolver import resolve_effective_appearance
    from ui.window.theme import _apply_window_chrome_styles, resolve_style_tokens

    cfg = config.load_hotkey_config()
    cfg["ui-theme"] = ui_theme

    class _ChromeOwner(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = cfg
            self.title_bar = SimpleNamespace(isVisible=lambda: True)

        def effective_appearance(self):
            return resolve_effective_appearance(self.cfg)

        def _theme_presets(self):
            from ui.border_themes import get_border_theme
            from ui.slider_themes import get_slider_theme

            eff = self.effective_appearance()
            return get_slider_theme(eff.slider_style), get_border_theme(eff.border_style)

        def _device_ratio(self):
            return 1.0

    owner = _ChromeOwner()
    tokens = resolve_style_tokens(owner, scale=1.0)
    _apply_window_chrome_styles(owner, tokens)

    _assert_readable_message_box(owner, f"ThemeChrome/{ui_theme}")
    _assert_readable_input_dialog(owner, f"ThemeChrome/{ui_theme}")
    extractor = PaletteExtractorDialog(owner)
    extractor.ensurePolished()
    ext_bg = extractor.palette().color(QPalette.ColorRole.Window).name()
    for lbl in extractor.findChildren(QLabel):
        if lbl is extractor.lbl_preview:
            continue
        lbl.ensurePolished()
        fg = lbl.palette().color(QPalette.ColorRole.WindowText).name()
        assert _luma_diff(ext_bg, fg) >= 110, (
            f"[ThemeChrome/PaletteExtractor/{ui_theme}] fg={fg} on bg={ext_bg}"
        )
    extractor.deleteLater()
    owner.deleteLater()

