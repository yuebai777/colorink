"""Settings and chooser integration. No real startup registration or processes."""
import json
import os
from pathlib import Path
from threading import Event, get_ident

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QThreadPool
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from core import autostart, config, drawing_targets, i18n
from core import drawing_startup as startup


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    # Offscreen Qt defaults to a synthetic fixed-width font on Windows.
    # Use the app's real fonts for layout assertions and screenshots alike.
    from PyQt6.QtGui import QFontDatabase
    fonts = []
    if app.platformName() == "offscreen":
        directory = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for font in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "segoeuib.ttf"):
            if (directory / font).is_file():
                fonts.append(QFontDatabase.addApplicationFont(str(directory / font)))
    yield app
    for handle in fonts:
        if handle >= 0:
            QFontDatabase.removeApplicationFont(handle)


@pytest.fixture
def sidebar(qapp, tmp_path, monkeypatch, request):
    from ui.settings_sidebar import SettingsSidebar
    from ui.settings_window import SettingsWindow

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(autostart, "is_autostart_supported", lambda: True)
    monkeypatch.setattr(autostart, "is_autostart_blocked_by_windows", lambda: False)
    monkeypatch.setattr(autostart, "apply_autostart", lambda *a, **kw: True)
    monkeypatch.setattr(drawing_targets, "running_targets", list)
    old_language = i18n.get_language()
    language = request.getfixturevalue("lang") if "lang" in request.fixturenames else "zh"
    i18n.set_language(language)
    owner = QWidget()
    owner.cfg = config.load_hotkey_config()
    owner.exit_and_wait_for_drawing_app = lambda: setattr(owner, "waiting", True)
    panel = SettingsSidebar(owner)
    panel.settingChanged.connect(lambda: setattr(owner, "cfg", config.load_hotkey_config()))
    window = SettingsWindow(owner, panel)
    panel.nav.setCurrentRow(panel.nav.count() - 1)
    window.show()
    qapp.processEvents()
    yield panel
    window.hide()
    for obj in (window, owner):
        obj.deleteLater()
        qapp.sendPostedEvents(obj, QEvent.Type.DeferredDelete)
    i18n.set_language(old_language)


def screenshot(widget, name):
    if os.environ.get("COLORINK_CAPTURE_UI") == "1":
        folder = Path("test-reports/drawing-startup")
        folder.mkdir(parents=True, exist_ok=True)
        QTest.qWait(40)
        assert widget.grab().save(str(folder / f"{name}.png"))


def test_startup_controls_default_to_manual(sidebar):
    assert not sidebar.cb_autostart.isChecked()
    assert not sidebar.cb_drawing_startup.isChecked()
    assert sidebar.btn_wait_drawing.isHidden()


@pytest.mark.parametrize("save", [False, True])
def test_reopen_guide_applies_only_confirmed_edits(sidebar, save, monkeypatch):
    from ui.onboarding import OnboardingDialog

    states = []

    def interact(guide):
        states.append(sidebar._parent._onboarding_open)
        assert not guide.first_run
        guide.rows["follow"].click()
        guide.rows["focus"].click()
        guide.accept() if save else guide.reject()
        return guide.result()

    monkeypatch.setattr(OnboardingDialog, "exec", interact)
    sidebar.btn_onboarding.click()
    assert states == [True] and not sidebar._parent._onboarding_open
    assert sidebar.cb_follow_mouse.isChecked() == save
    assert sidebar.cb_no_focus.isChecked() != save
    assert sidebar._parent.cfg["followMouseEnabled"] == save
    assert config.load_hotkey_config()["noFocusMode"] != save


def test_waiting_and_conflict_messages_have_english_translations(qapp):
    previous = i18n.get_language()
    i18n.set_language("en")
    try:
        for key in (
            "退出并等待绘画软件",
            "完全退出（暂停联动）",
            "助手未能启动，Colorink 将继续运行。请检查「随绘画软件启动」设置，或在托盘菜单中选择「完全退出（暂停联动）」。",
            "开机自启动和随绘画软件启动设置冲突，已保留开机自启动。",
            "无法同步 Windows 启动设置，请在设置中检查自启动选项。",
        ):
            assert i18n.tr(key).isascii()
    finally:
        i18n.set_language(previous)


def until(condition):
    for _ in range(100):
        if condition():
            return
        QTest.qWait(20)
    pytest.fail("Qt event timed out")


@pytest.fixture
def apps(monkeypatch):
    paths = [r"D:\PaintTool SAI\sai2.exe", r"D:\绘画 工具\sai2.exe", r"D:\绘画 工具\自定义.exe"]
    monkeypatch.setattr(drawing_targets, "running_targets", lambda: paths[:2])

    def validate(path):
        for valid in paths:
            if path.lower() == valid.lower():
                return valid
        raise ValueError

    monkeypatch.setattr(drawing_targets, "validate_target", validate)
    return paths


def chooser(panel, paths=(), login=False):
    from ui.settings.drawing_picker import DrawingPicker

    dialog = DrawingPicker(panel, list(paths), login=login, onefile=True)
    dialog.open()
    until(dialog.refresh.isEnabled)
    return dialog


def test_candidate_scan_is_async_and_cancel_discards_late_result(sidebar, monkeypatch):
    from ui.settings.drawing_picker import DrawingPicker

    thread_ids = []
    release = Event()

    def slow():
        thread_ids.append(get_ident())
        release.wait(2)
        return [r"D:\paint\sai2.exe"]

    monkeypatch.setattr(drawing_targets, "running_targets", slow)
    dialog = DrawingPicker(sidebar, [], login=False, onefile=False)
    dialog.open()
    try:
        until(lambda: thread_ids)
        assert thread_ids != [get_ident()]
        assert not dialog.refresh.isEnabled()
        dialog.reject()
    finally:
        release.set()
    assert QThreadPool.globalInstance().waitForDone(3000)
    QApplication.processEvents()
    assert not dialog.checks


def test_destroyed_picker_cannot_populate_the_next_dialog(sidebar, system, apps, monkeypatch):
    release = Event()
    started = Event()

    def delayed():
        started.set()
        release.wait(3)
        return apps[:1]

    monkeypatch.setattr(drawing_targets, "running_targets", delayed)
    sidebar.cb_drawing_startup.click()
    first = QApplication.activeModalWidget()
    try:
        until(started.is_set)
        first.reject()
        QApplication.sendPostedEvents(first, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(first)
        monkeypatch.setattr(drawing_targets, "running_targets", lambda: apps[1:])
        current = open_picker(sidebar.cb_drawing_startup)
    finally:
        release.set()
    assert QThreadPool.globalInstance().waitForDone(3000)
    QApplication.processEvents()
    assert list(current.checks) == apps[1:]
    current.reject()


def test_same_name_disambiguation_browse_duplicates_and_last_removal(sidebar, apps, monkeypatch):
    dialog = chooser(sidebar, login=True)
    assert list(dialog.checks) == apps[:2]
    assert not dialog.confirm.isEnabled()
    dialog.checks[apps[1]].click()
    for path in (apps[1].upper(), apps[2], r"D:\bad.lnk"):
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, path=path: (path, ""))
        dialog.browse.click()
    assert dialog.selected_paths() == apps[1:]
    assert dialog.error.isVisible()
    dialog.confirm.click()
    assert dialog.result() == dialog.DialogCode.Accepted
    dialog = chooser(sidebar, [apps[0]])
    dialog.checks[apps[0]].click()
    assert dialog.confirm.isEnabled()
    assert "关闭" in dialog.confirm.text()
    dialog.confirm.click()
    assert dialog.selected_paths() == []


def test_missing_targets_are_never_implicitly_dropped(sidebar, apps):
    old = r"D:\旧目录\sai2.exe"
    dialog = chooser(sidebar, [old])
    assert dialog.selected_paths() == [old]
    assert "位置已变更" in dialog.checks[old].text()
    dialog.checks[apps[1]].click()
    dialog.refresh.click()
    until(dialog.refresh.isEnabled)
    assert dialog.selected_paths() == [old, apps[1]]
    screenshot(dialog, "zh-missing")
    dialog.reject()


def test_browse_rechecks_saved_path_with_different_case(sidebar, apps, monkeypatch):
    saved = apps[0].upper()
    dialog = chooser(sidebar, [saved])
    dialog.checks[saved].click()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (apps[0], ""))
    dialog._browse()
    assert dialog.selected_paths() == [saved]
    dialog.reject()


def test_english_empty_scan_and_renamed_program_hint(sidebar, monkeypatch):
    i18n.set_language("en")
    sidebar.retranslate()
    dialog = chooser(sidebar)
    assert "renamed" in dialog.status.text()
    assert dialog.browse.isEnabled()
    assert dialog.confirm.text().isascii()
    screenshot(dialog, "en-empty")
    dialog.reject()


def test_long_custom_path_and_literal_ampersand(sidebar, apps, monkeypatch):
    path = "D:\\" + ("工具 & SAI\\" * 40) + "画布 & 颜色.exe"
    apps.append(path)
    dialog = chooser(sidebar)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (path, ""))
    dialog.browse.click()
    QTest.qWait(30)
    assert dialog.selected_paths() == [path]
    assert dialog.checks[path].toolTip() == path
    assert dialog.scroll.horizontalScrollBar().maximum() == 0
    screenshot(dialog, "zh-long")
    dialog.reject()


@pytest.fixture
def system(sidebar, apps, monkeypatch, tmp_path):
    state = {"error": None, "blocked": False, "support": None}

    def prepare(mode, undo):
        if state["error"]:
            raise startup.StartupError(state["error"])
        return tmp_path / "ColorinkWatcher.exe" if mode == "drawing" else None

    def register(enabled, *, watcher_path=None, clear_disabled_approval=True):
        if enabled and clear_disabled_approval:
            state["blocked"] = False
        return True

    monkeypatch.setattr(startup, "support_error", lambda: state["support"])
    monkeypatch.setattr(startup, "_prepare", prepare)
    monkeypatch.setattr(startup, "is_onefile", lambda: True)
    monkeypatch.setattr(autostart, "apply_autostart", register)
    monkeypatch.setattr(autostart, "is_autostart_blocked_by_windows", lambda: state["blocked"])
    sidebar.refresh_ui()
    return state


def open_picker(button):
    from ui.settings.drawing_picker import DrawingPicker

    button.click()
    dialog = QApplication.activeModalWidget()
    assert isinstance(dialog, DrawingPicker)
    until(dialog.refresh.isEnabled)
    return dialog


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_replace_cancel_commit_edit_and_disable(sidebar, system, apps, lang, monkeypatch):
    i18n.set_language(lang)
    sidebar.retranslate()
    sidebar.cb_autostart.click()
    dialog = open_picker(sidebar.cb_drawing_startup)
    dialog.checks[apps[1]].click()
    screenshot(dialog, f"{lang}-cancel")
    dialog.reject()
    assert sidebar.cb_autostart.isChecked()
    assert not sidebar.cb_drawing_startup.isChecked()
    assert config.load_hotkey_config()["openAtLogin"]
    screenshot(sidebar.window(), f"{lang}-cancelled")
    latest = config.load_hotkey_config()
    latest["workspaceExtra"] = {"value": 1}
    config.save_hotkey_config(latest)
    sidebar.cfg["skippedUpdateVersion"] = "1.2.3"
    dialog = open_picker(sidebar.cb_drawing_startup)
    dialog.checks[apps[1]].click()
    dialog.confirm.click()
    saved = config.load_hotkey_config()
    assert saved["drawingStartupPaths"] == [apps[1]]
    assert saved["workspaceExtra"] == {"value": 1}
    assert saved["skippedUpdateVersion"] == "1.2.3"
    assert not saved["openAtLogin"]
    assert not sidebar.cb_autostart.isChecked()
    assert sidebar.cb_drawing_startup.isChecked()
    assert sidebar._parent.cfg["drawingStartupPaths"] == [apps[1]]
    assert sidebar.btn_wait_drawing.isVisible()
    screenshot(sidebar.window(), f"{lang}-success")
    assert sidebar.stack.currentWidget().horizontalScrollBar().maximum() == 0
    sidebar.btn_wait_drawing.click()
    assert sidebar._parent.waiting
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.No)
    sidebar.cb_autostart.click()
    assert not sidebar.cb_autostart.isChecked()
    assert config.load_hotkey_config()["drawingStartupPaths"] == [apps[1]]
    dialog = open_picker(sidebar.btn_edit_drawing)
    dialog.checks[apps[1]].click()
    dialog.confirm.click()
    assert not sidebar.cb_drawing_startup.isChecked()
    assert config.load_hotkey_config()["drawingStartupPaths"] == []
    assert sidebar.btn_wait_drawing.isHidden()


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_failed_switch_and_windows_repair(sidebar, system, apps, lang, monkeypatch):
    i18n.set_language(lang)
    sidebar.retranslate()
    sidebar.cb_autostart.click()
    system["error"] = "deploy"
    dialog = open_picker(sidebar.cb_drawing_startup)
    dialog.checks[apps[0]].click()
    dialog.confirm.click()
    assert sidebar.cb_autostart.isChecked()
    assert not sidebar.cb_drawing_startup.isChecked()
    assert sidebar.lbl_autostart_status.isVisible()
    assert sidebar.lbl_autostart_status.objectName() == "StatusWarning"
    screenshot(sidebar.window(), f"{lang}-failure")
    system["error"] = None
    dialog = open_picker(sidebar.cb_drawing_startup)
    dialog.checks[apps[0]].click()
    dialog.confirm.click()
    system["blocked"] = True
    sidebar.refresh_ui()
    assert sidebar.btn_autostart_repair.isVisible()
    assert "Windows" in sidebar.lbl_autostart_status.text()
    assert not sidebar.btn_wait_drawing.isEnabled()
    sidebar.btn_autostart_repair.click()
    assert not system["blocked"]
    assert sidebar.btn_autostart_repair.isHidden()
    assert sidebar.cb_drawing_startup.isChecked()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    sidebar.cb_autostart.click()
    assert sidebar.cb_autostart.isChecked()
    assert not sidebar.cb_drawing_startup.isChecked()
    assert config.load_hotkey_config()["drawingStartupPaths"] == []


def test_renamed_build_gives_recovery_hint(sidebar, system):
    system["support"] = "renamed"
    sidebar.refresh_ui()
    assert not sidebar.cb_drawing_startup.isEnabled()
    assert "Colorink.exe" in sidebar.lbl_drawing_details.text()


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_large_font_startup_switch_stays_on_screen(sidebar, apps, system, lang):
    sidebar.cfg.update(fontSize=150, drawingStartupPaths=[apps[1]])
    sidebar._persist_config()
    sidebar.refresh_ui()
    system["blocked"] = True
    sidebar.refresh_ui()
    QTest.qWait(40)
    screenshot(sidebar.window(), f"{lang}-large")
    assert sidebar.stack.currentWidget().horizontalScrollBar().maximum() == 0


def test_rollback_error_exposes_repair_even_without_windows_block(sidebar, system):
    system["error"] = "rollback"
    sidebar.cb_autostart.click()
    assert sidebar.btn_autostart_repair.isVisible()
    assert "还原" in sidebar.lbl_autostart_status.text()
    assert not sidebar.cb_autostart.isChecked()


def test_import_keeps_local_apps_and_reset_reports_failure(sidebar, system, apps, monkeypatch, tmp_path):
    dialog = open_picker(sidebar.cb_drawing_startup)
    dialog.checks[apps[0]].click()
    dialog.confirm.click()
    messages = []
    path = tmp_path / "import.json"
    path.write_text(json.dumps({"openAtLogin": True, "drawingStartupPaths": [apps[1]]}))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    monkeypatch.setattr(QMessageBox, "information", lambda owner, title, text: messages.append(text))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    sidebar.import_config()
    assert sidebar.cb_drawing_startup.isChecked()
    assert not sidebar.cb_autostart.isChecked()
    assert "保留" in messages[-1]
    assert config.load_hotkey_config()["drawingStartupPaths"] == [apps[0]]

    system["error"] = "registry"
    sidebar.reset_config()
    assert len(messages) == 1
    assert sidebar.lbl_autostart_status.isVisible()
    assert sidebar.cb_drawing_startup.isChecked()

    system["error"] = None
    sidebar.reset_config()
    assert not sidebar.cb_drawing_startup.isChecked()
    assert not sidebar.cb_autostart.isChecked()
    assert sidebar.btn_wait_drawing.isHidden()
    assert len(messages) == 2
