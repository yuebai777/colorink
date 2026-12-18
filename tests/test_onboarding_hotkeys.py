"""The guide edits a detached draft, never the active shortcuts."""
import os
from copy import deepcopy
from pathlib import Path

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QEnterEvent, QFontDatabase
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from core import config, i18n
from ui.hotkey_button import HotkeyButton, capture_active


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make_guide(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(i18n, "_current_language", i18n.LANG_ZH)
    # Send Qt events directly. Do not grab input from the test runner's desktop.
    for method in ("grabMouse", "grabKeyboard", "releaseMouse", "releaseKeyboard"):
        monkeypatch.setattr(HotkeyButton, method, lambda self: None)
    guides = []

    def make(**overrides):
        from ui.onboarding_hotkeys import GuideHotkeys

        draft = dict(config.default_hotkey_config(), **overrides)
        before = deepcopy(draft)
        guide = GuideHotkeys(draft)
        guides.append(guide)
        guide.resize(390, 340)
        guide.show()
        qapp.processEvents()
        assert draft == before
        return guide, draft

    yield make
    for guide in guides:
        guide.close()
        guide.deleteLater()
        qapp.sendPostedEvents(guide, QEvent.Type.DeferredDelete)
    assert not list(tmp_path.iterdir())


def _buttons(guide):
    ordered = sorted(guide.findChildren(HotkeyButton), key=lambda b: b.mapTo(guide, QPoint()).y())
    return {b.hotkey_type: b for b in ordered}


def test_each_row_previews_on_hover_and_recording_start(make_guide):
    guide, draft = make_guide()
    before = deepcopy(draft)
    previews = []
    guide.previewRequested.connect(previews.append)
    buttons = _buttons(guide)
    assert list(buttons) == [
        "pickKey", "followMouseKey", "hideWindowKey", "grayscaleFilterKey", "regionGrayscaleKey",
        "popupMainWindowKey",
    ]
    for button, preview in zip(buttons.values(), ["pick", "move", "hide", "grayscale", "region", "popup"], strict=True):
        point = QPointF(1, 1)
        QApplication.sendEvent(button.parentWidget(), QEnterEvent(point, point, point))
        assert previews == [preview]
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert previews == [preview, preview]
        assert capture_active() and button.waiting_for_key
        QTest.keyClick(button, Qt.Key.Key_Escape)
        assert not capture_active()
        previews.clear()
    assert draft == before


def test_record_clear_and_reset_only_edit_the_guide_shortcuts(make_guide):
    guide, draft = make_guide(pickKey="F6", followMouseKey="F7", hideWindowKey="",
                              grayscaleFilterKey="X2", regionGrayscaleKey="F10", popupMainWindowKey="F9",
                              toggleTitleBarKey="F4", followMouseEnabled=True)
    before = deepcopy(draft)
    buttons = _buttons(guide)
    pick = buttons["pickKey"]
    popup = buttons["popupMainWindowKey"]
    QTest.mouseClick(pick, Qt.MouseButton.LeftButton)
    QTest.keyClick(pick, Qt.Key.Key_F8, Qt.KeyboardModifier.ControlModifier)
    QTest.mouseClick(popup, Qt.MouseButton.LeftButton)
    QTest.mouseClick(popup, Qt.MouseButton.XButton1)
    assert draft == dict(before, pickKey="Ctrl+F8", popupMainWindowKey="X1")
    assert popup.text() == i18n.tr("鼠标侧键1")
    clear = popup.parentWidget().findChild(QPushButton, "HotkeyNoneButton")
    clear.click()
    assert draft["popupMainWindowKey"] == "" and clear.isHidden()
    assert guide.validate()
    next(b for b in guide.findChildren(QPushButton) if b.text() == i18n.tr("恢复默认")).click()
    assert draft == {**before, **{key: config.DEFAULT_HOTKEYS[key] for key in buttons}}
    assert all(button.val == draft[key] for key, button in buttons.items())
    assert guide.validate()


def test_duplicates_highlight_and_recover_without_unbinding_the_owner(make_guide):
    guide, draft = make_guide(pickKey=" f8 ", hideWindowKey="", followMouseKey="")
    buttons = _buttons(guide)
    popup = buttons["popupMainWindowKey"]
    QTest.mouseClick(popup, Qt.MouseButton.LeftButton)
    QTest.keyClick(popup, Qt.Key.Key_F8)
    warning = guide.findChild(QLabel, "StatusDanger")
    assert warning.isVisible() and "f8" in warning.text().lower()
    assert not guide.validate()
    assert {key for key, b in buttons.items() if b.property("hotkeyConflict")} == {
        "pickKey", "popupMainWindowKey",
    }
    QTest.mouseClick(popup, Qt.MouseButton.LeftButton)
    QTest.keyClick(popup, Qt.Key.Key_Delete)
    assert draft["popupMainWindowKey"] == "" and draft["pickKey"] == " f8 "
    assert guide.validate() and warning.isHidden()
    assert not any(b.property("hotkeyConflict") for b in buttons.values())


@pytest.mark.parametrize("occupied", [
    {"toggleTitleBarKey": "F8"},
    {"toggleLabKey": "F8"},
    {"floatingWindowHotkeys": {"history": {"popup_key": "F8"}}},
    {"workspaceFlips": [{"name": "A", "front": ["history"], "back": [], "flipped": False, "hotkey": "F8"}]},
    {"floatingWorkspaces": {"mixer": {"groups": [
        {"name": "B", "front": ["mixer"], "back": [], "flipped": False, "hotkey": "F8"},
    ]}}},
])
def test_conflicts_with_other_actions_can_be_resolved_in_the_guide(make_guide, occupied):
    guide, draft = make_guide(pickKey="F8", **occupied)
    assert not guide.validate()
    _buttons(guide)["pickKey"].unbind()
    assert guide.validate()
    assert all(draft[key] == value for key, value in occupied.items())


def test_unrelated_conflicts_and_hover_only_mouse_keys_do_not_block_completion(make_guide):
    guide, _ = make_guide(pickKey="RightButton", toggleLabLocalKey="RightButton",
                          toggleTitleBarKey="F8", toggleLabGlobalKey="F8")
    assert guide.validate()


def test_mouse_shortcut_reports_hover_action_when_a_group_also_uses_it(make_guide):
    group = {"name": "明暗", "front": ["history"], "back": [], "flipped": False, "hotkey": "X1"}
    guide, _ = make_guide(pickKey="X1", toggleLabLocalKey="X1", workspaceFlips=[group])
    assert not guide.validate()
    warning = guide.findChild(QLabel, "StatusDanger").text()
    assert "明暗" in warning and i18n.tr("翻转当前组") in warning


def test_validate_reads_the_current_draft_when_revisiting_the_page(make_guide):
    guide, draft = make_guide()
    draft["popupMainWindowKey"] = draft["pickKey"]
    assert not guide.validate()
    popup = _buttons(guide)["popupMainWindowKey"]
    assert popup.text() == draft["pickKey"]
    assert popup.parentWidget().findChild(QPushButton, "HotkeyNoneButton").isVisible()


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_long_shortcuts_and_warnings_fit_the_guide(qapp, make_guide, monkeypatch, lang):
    # Offscreen Qt otherwise substitutes a synthetic square glyph for every character.
    font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc"
    handle = QFontDatabase.addApplicationFont(str(font)) if font.is_file() else -1
    if handle < 0:
        pytest.skip("The Windows UI font is unavailable")
    try:
        monkeypatch.setattr(i18n, "_current_language", lang)
        key = "Ctrl+Alt+Shift+Space"
        guide, _ = make_guide(pickKey=key, followMouseKey=key, hideWindowKey=key,
                              grayscaleFilterKey=key, regionGrayscaleKey=key, popupMainWindowKey=key)
        guide.setStyleSheet("QWidget { font: 14px 'Microsoft YaHei UI'; }"
                            "QPushButton { border: 1px solid gray; padding: 6px; }")
        guide.setFixedSize(390, 400)
        qapp.processEvents()
        for button in _buttons(guide).values():
            assert button.fontMetrics().horizontalAdvance(button.text()) + 14 <= button.width()
        for label in guide.findChildren(QLabel):
            assert label.heightForWidth(label.width()) <= label.height()
    finally:
        QFontDatabase.removeApplicationFont(handle)


@pytest.mark.parametrize("leave", ["stop_recording", "hide"])
def test_leaving_the_page_cancels_capture_and_keeps_the_old_binding(make_guide, leave):
    guide, draft = make_guide(grayscaleFilterKey="F9")
    button = _buttons(guide)["grayscaleFilterKey"]
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert capture_active()
    getattr(guide, leave)()
    assert not capture_active() and not button.waiting_for_key
    assert draft["grayscaleFilterKey"] == button.text() == "F9"
