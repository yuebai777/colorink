"""Run the guide offscreen against a disposable profile."""
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QCursor, QEnterEvent, QFontDatabase
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QWidget,
)

from core import autostart, config, drawing_startup, i18n, onboarding
from ui import onboarding as guide
from ui.hotkey_button import HotkeyButton, capture_active


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    application = QApplication.instance() or QApplication([])
    fonts = []
    directory = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for f in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "segoeuib.ttf"):
        if (directory / f).is_file():
            fonts.append(QFontDatabase.addApplicationFont(str(directory / f)))
    yield application
    for handle in fonts:
        if handle >= 0:
            QFontDatabase.removeApplicationFont(handle)


@pytest.fixture
def make(app, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(drawing_startup, "support_error", lambda: None)
    monkeypatch.setattr(autostart, "apply_autostart", lambda *a, **kw: pytest.fail("real startup"))
    monkeypatch.setattr(i18n, "_current_language", "zh")
    for method in ("grabMouse", "releaseMouse", "grabKeyboard", "releaseKeyboard"):
        monkeypatch.setattr(HotkeyButton, method, lambda self: None)
    dialogs = []

    def create(first_run=True, parent=None, size=(910, 594), **cfg):
        dlg = guide.OnboardingDialog(dict(config.load_startup_config(), **cfg), parent, first_run=first_run)
        dialogs.append((dlg, parent))
        if size:
            dlg.resize(*size)
        dlg.show()
        app.processEvents()
        return dlg

    yield create
    for dlg, parent in dialogs:
        dlg.hide()
        dlg.deleteLater()
        app.sendPostedEvents(dlg, QEvent.Type.DeferredDelete)
        if parent is not None:
            parent.close()


@pytest.mark.parametrize("first_run", [True, False])
def test_guide_centers_on_open_and_stays_put_when_navigating(make, app, first_run):
    owner = None
    if first_run:
        screen = app.screenAt(QCursor.pos()) or app.primaryScreen()
    else:
        owner = QWidget()
        screen = app.screens()[-1]
        owner.setGeometry(screen.availableGeometry().x() + 20, screen.availableGeometry().y(), 390, 510)
        owner.show()
        app.processEvents()
    dlg = make(first_run=first_run, parent=owner, size=None)
    bounds = screen.availableGeometry()
    assert dlg.screen() == screen
    assert bounds.contains(dlg.frameGeometry())
    assert (dlg.frameGeometry().center() - bounds.center()).manhattanLength() <= 2
    dlg.move(bounds.topLeft())
    dlg.steps[2].click()
    app.processEvents()
    assert dlg.pos() == bounds.topLeft()


@pytest.mark.parametrize("first_run", [True, False])
def test_frameless_guide_can_move_and_escape_without_changing_title_bar(make, first_run, monkeypatch):
    dlg = make(first_run=first_run)
    assert dlg.windowFlags() & Qt.WindowType.FramelessWindowHint
    move = Mock(return_value=True)
    monkeypatch.setattr(dlg.windowHandle(), "startSystemMove", move)
    brand = dlg.findChild(QLabel, "Brand")
    QTest.mouseClick(brand, Qt.MouseButton.LeftButton)
    move.assert_called_once()
    QTest.keyClick(dlg, Qt.Key.Key_Escape)
    assert not dlg.isVisible()
    assert dlg.result() == QDialog.DialogCode.Rejected
    assert dlg.draft["showTitleBar"] == dlg.initial["showTitleBar"]


@pytest.mark.parametrize("first_run", [True, False])
def test_header_jumps_preserve_edits_without_dragging_or_saving(make, first_run, tmp_path, monkeypatch):
    dlg = make(first_run=first_run)
    move = Mock(return_value=True)
    monkeypatch.setattr(dlg.windowHandle(), "startSystemMove", move)
    dlg.rows["follow"].click()
    for index in (2, 1, 0, 1, 2, 2, 0):
        QTest.mouseClick(dlg.steps[index], Qt.MouseButton.LeftButton)
        assert dlg.pages.currentIndex() == index
        assert [s.isChecked() for s in dlg.steps] == [i == index for i in range(3)]
        assert dlg.back.isVisible() == (index != 0)
        assert dlg.preview._key == ("startup", "pick", "workspace")[index]
        assert dlg.draft["followMouseEnabled"]
        assert dlg.isVisible() and not list(tmp_path.iterdir())
    move.assert_not_called()
    dlg.steps[1].setFocus()
    QTest.keyClick(dlg.steps[1], Qt.Key.Key_Space)
    assert dlg.pages.currentIndex() == 1
    dlg.next.click()
    assert dlg.steps[2].isChecked()
    dlg.back.click()
    assert dlg.steps[1].isChecked()


def test_jumping_to_last_page_cannot_save_duplicate_bindings(make, tmp_path):
    dlg = make()
    dlg.steps[1].click()
    popup = dlg.hotkeys._controls["popupMainWindowKey"][0]
    QTest.mouseClick(popup, Qt.MouseButton.LeftButton)
    QTest.keyClick(popup, Qt.Key.Key_5, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert dlg.hotkeys._warning.isVisible()
    dlg.steps[2].click()
    assert dlg.pages.currentIndex() == 2
    dlg.next.click()
    assert dlg.pages.currentIndex() == 1
    assert dlg.steps[1].isChecked() and dlg.hotkeys._warning.isVisible()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_layout_and_tour(make, app, lang, monkeypatch):
    monkeypatch.setattr(i18n, "_current_language", lang)
    dlg = make(drawingStartupPaths=["C:/selected.exe"], **{"ui-theme": "white" if lang == "zh" else "black"})
    assert dlg.manage.isVisible()
    assert len(dlg.rows) == 8
    assert set(dlg.rows) == {"startup", "foreground", "focus", "menu", "follow", "workspace", "settings", "tray"}
    for i in range(3):
        dlg._page(i)
        app.processEvents()
        image = dlg.grab().toImage()
        for x in (0, image.width() - 1):
            for y in (0, image.height() - 1):
                assert image.pixelColor(x, y).alpha() == 0
        assert image.pixelColor(image.width() // 2, 4).alpha() == 255
        if dlg.fontInfo().family().lower().startswith("microsoft yahei"):
            assert dlg.scroll.verticalScrollBar().maximum() == 0
            assert dlg.scroll.horizontalScrollBar().maximum() == 0
        assert dlg.preview.isVisible()
        labels = (w.text() for w in dlg.findChildren(QLabel) if w.isVisible())
        for label in labels:
            assert "颜色同步" not in label
            if lang == "en":
                assert not any("\u4e00" <= c <= "\u9fff" for c in label)
    for key in ("tray", "workspace", "settings"):
        dlg.rows[key].click()
        assert dlg.preview._key == key
    dlg.resize(800, 430)
    app.processEvents()
    assert dlg.scroll.verticalScrollBar().maximum() > 0
    assert dlg.next.isVisible() and dlg.cancel.isVisible()


def test_reject_does_not_apply_choices(make, tmp_path, monkeypatch):
    picker = Mock()
    picker.exec.return_value = QDialog.DialogCode.Accepted
    picker.selected_paths.return_value = ["C:/drawing.exe"]
    monkeypatch.setattr(guide, "DrawingPicker", Mock(return_value=picker))
    dlg = make()
    dlg.rows["startup"].click()
    assert dlg.manage.isVisible()
    dlg.rows["follow"].click()
    dlg.next.click()
    assert dlg.draft["followMouseEnabled"] and not dlg.initial["followMouseEnabled"]
    assert not list(tmp_path.iterdir())
    dlg.cancel.click()
    assert not onboarding.should_offer(automatic=False)
    assert not (tmp_path / config.HOTKEY_CFG_NAME).exists()
    assert not config.load_hotkey_config()["followMouseEnabled"]


def test_cancel_picker_and_reopen_preserve_login(make, tmp_path, monkeypatch):
    picker = Mock()
    picker.exec.return_value = QDialog.DialogCode.Rejected
    choose = Mock(return_value=picker)
    monkeypatch.setattr(guide, "DrawingPicker", choose)
    dlg = make(first_run=False, openAtLogin=True)
    dlg.rows["startup"].click()
    assert choose.call_args.kwargs["login"]
    assert not dlg.rows["startup"].isChecked()
    assert not dlg.manage.isVisible()
    assert dlg.initial == dlg.draft
    dlg.reject()
    assert not list(tmp_path.iterdir())


def test_shortcuts_demos_conflicts_and_save(make, tmp_path):
    dlg = make()
    for key in ("menu", "follow", "focus", "foreground"):
        dlg.rows[key].click()
        assert dlg.preview._key == key
    dlg.next.click()
    before = dlg.draft.copy()
    assert not dlg.findChildren(QPushButton, "DemoButton")
    assert not any(w.text() == "演示" for w in dlg.findChildren(QLabel))
    for field, key in [("grayscaleFilterKey", "grayscale"), ("regionGrayscaleKey", "region"),
                       ("popupMainWindowKey", "popup")]:
        button = dlg.hotkeys._controls[field][0]
        point = QPointF(1, 1)
        QApplication.sendEvent(button.parentWidget(), QEnterEvent(point, point, point))
        assert dlg.preview._key == key
        assert not capture_active()
        assert dlg.draft == before
    region = dlg.hotkeys._controls["regionGrayscaleKey"][0]
    assert region.text() == "Ctrl+Shift+6"
    QTest.mouseClick(region, Qt.MouseButton.LeftButton)
    QTest.keyClick(region, Qt.Key.Key_F9)
    popup = dlg.hotkeys._controls["popupMainWindowKey"][0]
    QTest.keyClick(popup, Qt.Key.Key_Space)
    assert capture_active()
    QTest.keyClick(popup, Qt.Key.Key_F8)
    assert not capture_active()
    pick = dlg.hotkeys._controls["pickKey"][0]
    QTest.mouseClick(pick, Qt.MouseButton.LeftButton)
    QTest.keyClick(pick, Qt.Key.Key_F8)
    dlg.next.click()
    assert dlg.pages.currentIndex() == 1
    assert dlg.hotkeys._warning.isVisible()
    QTest.mouseClick(pick, Qt.MouseButton.LeftButton)
    QTest.keyClick(pick, Qt.Key.Key_F7)
    dlg.next.click()
    assert dlg.pages.currentIndex() == 2
    dlg.back.click()
    assert pick.text() == "F7"
    dlg.next.click()
    assert not list(tmp_path.iterdir())
    dlg.next.click()
    assert dlg.result() == QDialog.DialogCode.Accepted
    cfg = config.load_startup_config()
    assert cfg["followMouseEnabled"] and cfg["hideOnPopupMenu"]
    assert not cfg["onlyShowInCsp"] and not cfg["noFocusMode"]
    assert cfg["pickKey"] == "F7" and cfg["popupMainWindowKey"] == "F8"
    assert cfg["regionGrayscaleKey"] == "F9"


def test_save_failure_retries_without_losing_draft(make, monkeypatch):
    dlg = make()
    dlg.rows["menu"].click()
    dlg.next.click()
    dlg.next.click()
    with monkeypatch.context() as patch:
        patch.setattr(config, "save_hotkey_config_checked", Mock(side_effect=OSError))
        warning = Mock()
        patch.setattr(QMessageBox, "warning", warning)
        dlg.next.click()
        warning.assert_called_once()
    assert dlg.isVisible() and dlg.draft["hideOnPopupMenu"]
    assert onboarding.should_offer(automatic=False)
    dlg.next.click()
    assert not dlg.isVisible()
    assert config.load_hotkey_config()["hideOnPopupMenu"]


def test_unsupported_startup_still_allows_panel_preferences(make, monkeypatch):
    monkeypatch.setattr(drawing_startup, "support_error", lambda: "unsupported")
    dlg = make()
    assert not dlg.rows["startup"].isEnabled()
    assert "Windows" in dlg.rows["startup"].hint.text()
    dlg.rows["menu"].click()
    dlg.accept()
    assert config.load_hotkey_config()["hideOnPopupMenu"]
