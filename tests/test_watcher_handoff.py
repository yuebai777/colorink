"""Exercise startup and tray handoff without registering or launching a program."""
import ctypes
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget

from core import autostart, config, crash_report, global_hotkeys
from ui.window.tray_mixin import TrayMixin


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def entry(monkeypatch, qapp):
    import main
    monkeypatch.setattr("ui.onboarding.OnboardingDialog", Mock())

    argv = ["Colorink.exe", "--from-drawing-app"]
    monkeypatch.setattr(main, "sys", SimpleNamespace(argv=argv, exit=sys.exit, platform="test"))
    app = Mock(installEventFilter=qapp.installEventFilter, removeEventFilter=qapp.removeEventFilter)
    app.exec.return_value = 0
    monkeypatch.setattr(main, "QApplication", Mock(return_value=app))
    monkeypatch.setattr(main, "_install_faulthandler_log", Mock())
    monkeypatch.setattr(main, "bring_process_to_foreground", Mock())
    monkeypatch.setattr(autostart, "apply_autostart", Mock())
    monkeypatch.setattr(config, "load_startup_config", Mock(return_value={}))
    monkeypatch.setattr(config, "startup_conflict_detected", lambda: False)
    monkeypatch.setattr(crash_report, "detect_previous_crash", Mock(return_value=None))
    monkeypatch.setattr(main, "MainWindow", Mock())
    # A mocked QApplication.exec has no paint turn. Drive the delayed work
    # explicitly in tests that need it, never leave OS work in Qt's queue.
    monkeypatch.setattr("core.photoshop_script_bridge.PhotoshopScriptBridge.upgrade_if_installed", Mock())
    monkeypatch.setattr("core.foreground.find_running_drawing_software", Mock(return_value=None))
    monkeypatch.setattr(main._StartupJobs, 'schedule', lambda jobs: setattr(app, 'jobs', jobs))
    return main


@pytest.mark.parametrize("automatic", [True, False])
def test_duplicate_activates_only_for_manual_start(entry, monkeypatch, automatic):
    if not automatic:
        entry.sys.argv.pop()
    pid = ctypes.c_uint32(90001)
    segment = Mock()
    segment.create.return_value = False
    segment.data.return_value = ctypes.addressof(pid)
    monkeypatch.setattr(entry, "QSharedMemory", lambda name: segment)
    monkeypatch.setattr(entry, "_is_process_running", lambda value: value == 90001)

    with pytest.raises(SystemExit) as stopped:
        entry.main()
    assert stopped.value.code == 0
    config.load_startup_config.assert_not_called()
    entry.MainWindow.assert_not_called()
    if automatic:
        entry.bring_process_to_foreground.assert_not_called()
    else:
        entry.bring_process_to_foreground.assert_called_once_with(90001)
    assert entry.sys.argv == ["Colorink.exe"]


@pytest.mark.parametrize("automatic,source_running", [(True, True), (True, False), (False, True)])
def test_packaged_autostart_leaves_running_source_bridge_alone(
        entry, monkeypatch, automatic, source_running):
    entry.sys.frozen = True
    if not automatic:
        entry.sys.argv.pop()
    source_lock = Mock()
    source_lock.attach.return_value = source_running
    shared = Mock(return_value=source_lock)
    monkeypatch.setattr(entry, "QSharedMemory", shared)
    monkeypatch.setattr(entry, "_acquire_instance_lock", Mock(return_value=object()))

    with pytest.raises(SystemExit) as stopped:
        entry.main()
    assert stopped.value.code == 0
    if automatic and source_running:
        shared.assert_called_once_with("ColorinkPaletteLitePyQt_SingleInstance_v1_dev")
        source_lock.detach.assert_called_once()
        config.load_startup_config.assert_not_called()
        entry.MainWindow.assert_not_called()
        entry.bring_process_to_foreground.assert_not_called()
    else:
        entry.MainWindow.assert_called_once()


@pytest.mark.parametrize("automatic", [True, False])
def test_upgrade_existing_ps_panel_after_window_before_sync(entry, monkeypatch, automatic):
    from core.photoshop_script_bridge import PhotoshopScriptBridge

    if not automatic:
        entry.sys.argv.pop()
    monkeypatch.setattr(entry, "_acquire_instance_lock", Mock(return_value=object()))
    upgrade = Mock()
    monkeypatch.setattr(PhotoshopScriptBridge, "upgrade_if_installed", upgrade)
    def construct(cfg):
        upgrade.assert_not_called()
        return Mock()
    entry.MainWindow.side_effect = construct
    with pytest.raises(SystemExit) as stopped:
        entry.main()
    assert stopped.value.code == 0
    entry.MainWindow.assert_called_once()
    jobs = entry.QApplication.return_value.jobs
    upgrade.assert_not_called()
    jobs._prepare()
    upgrade.assert_called_once()
    jobs.window.start_memory_sync.assert_not_called()
    QApplication.processEvents()
    jobs.window.start_memory_sync.assert_called_once()


@pytest.mark.parametrize("automatic,hidden", [(True, False), (False, False), (True, True)])
def test_restored_windows_and_main_show_without_activation_only_on_auto_start(
        entry, monkeypatch, automatic, hidden):
    monkeypatch.setattr(entry, "_acquire_instance_lock", Mock())
    if not automatic:
        entry.sys.argv.pop()
    shown = []
    attr = Qt.WidgetAttribute.WA_ShowWithoutActivating

    class Panel(QWidget):
        def showEvent(self, event):
            shown.append(self.testAttribute(attr))

    main_panel, floating = Panel(), Panel()
    main_panel.auto_hidden = hidden

    def construct(cfg):
        floating.show()
        return main_panel

    entry.MainWindow.side_effect = construct
    try:
        with pytest.raises(SystemExit):
            entry.main()
        assert shown == ([automatic] if hidden else [automatic, automatic])
        assert entry.QApplication.return_value.started_from_drawing_app is automatic
        assert not main_panel.testAttribute(attr) and not floating.testAttribute(attr)
        assert entry.sys.argv == ["Colorink.exe"]  # e.g. administrator relaunch
        if automatic:
            from ui.onboarding import OnboardingDialog
            OnboardingDialog.assert_not_called()
            crash_report.detect_previous_crash.assert_not_called()
    finally:
        main_panel.hide()
        floating.hide()


def test_login_autostart_flag_uses_silent_startup_guards_and_skips_show(entry, monkeypatch):
    from ui.onboarding import OnboardingDialog
    from ui.window.sync_mixin import _defer_setup_prompt

    entry.sys.argv[:] = ["Colorink.exe", "--autostart"]
    monkeypatch.setattr(entry, "_acquire_instance_lock", Mock(return_value=object()))
    main_panel = QWidget()
    main_panel.auto_hidden = False
    entry.MainWindow.return_value = main_panel
    try:
        with pytest.raises(SystemExit) as stopped:
            entry.main()
        assert stopped.value.code == 0
        app = entry.QApplication.return_value
        assert app.started_at_login is True
        assert app.started_automatically is True
        assert app.started_from_drawing_app is False
        assert entry.sys.argv == ["Colorink.exe"]
        assert not main_panel.isVisible()
        OnboardingDialog.assert_not_called()
        crash_report.detect_previous_crash.assert_not_called()
        monkeypatch.setattr("ui.window.sync_mixin.QApplication.instance", lambda: app)
        assert _defer_setup_prompt(SimpleNamespace(settings_sidebar=None)) is True
    finally:
        main_panel.hide()


@pytest.fixture
def events(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows named events")
    import win32event

    from core import watcher_handoff

    name = r"Local\ColorinkTest_" + uuid4().hex
    monkeypatch.setattr(watcher_handoff, "MAIN_READY", name)
    monkeypatch.setattr(watcher_handoff, "WATCHER_READY_PREFIX", name + "_")
    monkeypatch.setattr(watcher_handoff, "WATCHER_STOP_PREFIX", name + "_stop_")
    monkeypatch.setattr(autostart, "is_autostart_supported", lambda: True)
    monkeypatch.setattr(autostart, "is_autostart_blocked_by_windows", lambda: False)
    return win32event, watcher_handoff


@pytest.mark.parametrize("automatic", [True, False])
def test_main_ready_only_inside_lock_after_config_and_through_event_loop(
        entry, events, monkeypatch, automatic):
    import pywintypes

    from core import drawing_startup

    api, bridge = events
    if not automatic:
        entry.sys.argv.pop()
    trace = []
    cfg = {"drawingStartupPaths": [r"C:\paint\sai2.exe"], "openAtLogin": False}

    def locked(**kwargs):
        trace.append("lock")
        return object()

    def load():
        with pytest.raises(pywintypes.error):
            api.OpenEvent(0x100000, False, bridge.MAIN_READY)
        trace.append("config")
        return cfg

    def check_ready():
        handle = api.OpenEvent(0x100000, False, bridge.MAIN_READY)
        assert api.WaitForSingleObject(handle, 0) == api.WAIT_OBJECT_0
        assert api.WaitForSingleObject(handle, 0) == api.WAIT_OBJECT_0
        handle.Close()
        trace.append("ready")
        return 0

    monkeypatch.setattr(entry, "_acquire_instance_lock", locked)
    config.load_startup_config.side_effect = load
    monkeypatch.setattr(config, "startup_conflict_detected", lambda: True)
    monkeypatch.setattr(drawing_startup, "sync_startup", lambda settings: trace.append(settings))
    entry.QApplication.return_value.exec.side_effect = check_ready
    with pytest.raises(SystemExit):
        entry.main()
    assert trace == ["lock", "config", "ready"]
    entry.QApplication.return_value.jobs._repair()
    assert trace[-1] == cfg
    entry.MainWindow.return_value.tray_icon.showMessage.assert_called_once()
    autostart.apply_autostart.assert_not_called()


def test_startup_sync_failed_still_shows_palette_and_tray_message(entry, monkeypatch):
    from core import drawing_startup

    monkeypatch.setattr(entry, "_acquire_instance_lock", Mock())
    monkeypatch.setattr(drawing_startup, "sync_startup",
                        Mock(side_effect=drawing_startup.StartupError("registry")))
    entry.MainWindow.return_value.auto_hidden = False
    with pytest.raises(SystemExit) as stopped:
        entry.main()
    assert stopped.value.code == 0
    entry.MainWindow.return_value.show.assert_called_once()
    jobs = entry.QApplication.return_value.jobs
    with pytest.raises(drawing_startup.StartupError) as exc:
        jobs._repair()
    jobs._repaired(exc.value)
    QApplication.processEvents()
    entry.MainWindow.return_value.tray_icon.showMessage.assert_called_once()


@pytest.fixture
def tray(qapp, events, monkeypatch, tmp_path):
    from core import drawing_startup

    class Host(TrayMixin, QWidget):
        pass

    host = Host()
    host.cfg = {"openAtLogin": False}
    host.tray_icon = Mock()
    for name in ("toggle_region_grayscale", "start_select_grayscale_region",
                 "reset_grayscale_region_to_maximized", "toggle_settings_sidebar",
                 "_flush_module_config_save", "save_window_geometry"):
        setattr(host, name, Mock())
    monkeypatch.setattr(global_hotkeys, "unbind_all", Mock())
    monkeypatch.setattr(global_hotkeys, "shutdown_hooks", Mock())
    monkeypatch.setattr(os, "_exit", Mock())
    host._build_tray_menu()
    _, bridge = events
    host.child = Mock()
    host.child.pid = 99110
    host.child.poll.return_value = None
    host.helper = tmp_path / "ColorinkWatcher.exe"
    monkeypatch.setattr(drawing_startup, "watcher_path", lambda: host.helper)
    monkeypatch.setattr(bridge.subprocess, "Popen", Mock(return_value=host.child))
    monkeypatch.setattr(QMessageBox, "warning", Mock())
    yield host
    host.deleteLater()


def test_tray_updates_when_mode_changes_and_respects_windows_disabled(tray, monkeypatch):
    action = tray.tray_menu.actions()[-2]
    assert not action.isVisible()
    tray.cfg["drawingStartupPaths"] = [r"C:\test\sai2.exe"]
    tray.tray_menu.aboutToShow.emit()
    assert action.isVisible() and action.isEnabled()
    monkeypatch.setattr(autostart, "is_autostart_blocked_by_windows", lambda: True)
    tray.tray_menu.aboutToShow.emit()
    assert not action.isVisible()
    tray.cfg["drawingStartupPaths"] = []
    tray.tray_menu.aboutToShow.emit()
    assert not action.isVisible()


@pytest.mark.parametrize("source", ["tray", "title", "settings"])
def test_quit_exits_only_after_snapshot_ready_and_spawns_once(tray, events, source):
    api, bridge = events
    tray.cfg["drawingStartupPaths"] = [r"C:\test\sai2.exe"]
    tray.tray_menu.aboutToShow.emit()
    if source == "tray":
        tray.tray_menu.actions()[-1].trigger()
    elif source == "title":
        tray.close_application()
    else:
        tray.exit_and_wait_for_drawing_app()
    os._exit.assert_not_called()
    assert bridge.subprocess.Popen.call_count == 1
    tray.close_application()
    tray._poll_watcher_handoff()
    os._exit.assert_not_called()
    assert bridge.subprocess.Popen.call_count == 1
    launch = bridge.subprocess.Popen.call_args
    assert launch.args[0] == [str(tray.helper), "--after-exit", str(os.getpid())]
    assert launch.kwargs["cwd"] == str(tray.helper.parent)
    assert launch.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    event = api.OpenEvent(2, False, bridge.WATCHER_READY_PREFIX + str(os.getpid()))
    api.SetEvent(event)
    event.Close()
    tray._poll_watcher_handoff()
    os._exit.assert_called_once_with(0)
    assert bridge.subprocess.Popen.call_count == 1
    tray.child.terminate.assert_not_called()


@pytest.mark.parametrize("pending", [True, False])
def test_full_quit_cancels_pending_handoff_and_preserves_preferences(tray, events, pending):
    _, bridge = events
    tray.cfg["drawingStartupPaths"] = [r"C:\test\sai2.exe"]
    if pending:
        tray.exit_and_wait_for_drawing_app()
    tray.tray_menu.aboutToShow.emit()
    tray.tray_menu.actions()[-2].trigger()
    os._exit.assert_called_once_with(0)
    assert tray.cfg["drawingStartupPaths"] == [r"C:\test\sai2.exe"]
    assert bridge.subprocess.Popen.call_count == int(pending)
    assert tray.child.terminate.call_count == int(pending)


@pytest.mark.parametrize("mode", ["manual", "login", "blocked", "source"])
def test_quit_without_active_drawing_startup_exits_directly(tray, events, mode, monkeypatch):
    _, bridge = events
    if mode == "login":
        tray.cfg["openAtLogin"] = True
    if mode in ("blocked", "source"):
        tray.cfg["drawingStartupPaths"] = [r"C:\test\sai2.exe"]
    monkeypatch.setattr(autostart, "is_autostart_supported", lambda: mode != "source")
    monkeypatch.setattr(autostart, "is_autostart_blocked_by_windows", lambda: mode == "blocked")
    tray.tray_menu.aboutToShow.emit()
    assert not tray.tray_menu.actions()[-2].isVisible()
    tray.tray_menu.actions()[-1].trigger()
    bridge.subprocess.Popen.assert_not_called()
    QMessageBox.warning.assert_not_called()
    os._exit.assert_called_once_with(0)


def test_handoff_cleanup_error_keeps_window_and_reports_failure(tray, events):
    api, bridge = events
    stop = api.CreateEvent(None, True, False, bridge.WATCHER_STOP_PREFIX + "99110")
    tray.cfg["drawingStartupPaths"] = [r"C:\test\sai2.exe"]
    tray.exit_and_wait_for_drawing_app()
    tray.child.poll.side_effect = OSError("invalid process handle")
    tray._poll_watcher_handoff()
    assert api.WaitForSingleObject(stop, 0) == api.WAIT_OBJECT_0
    stop.Close()
    os._exit.assert_not_called()
    QMessageBox.warning.assert_called_once()


@pytest.mark.parametrize("failure", ["timeout", "exited", "spawn", "disabled", "stale_event"])
def test_failed_handoff_cannot_exit_or_leave_a_pending_watcher(tray, events, failure):
    api, bridge = events
    tray.cfg["drawingStartupPaths"] = [r"C:\test\sai2.exe"]
    if failure == "stale_event":
        old = api.CreateEvent(None, True, True, bridge.WATCHER_READY_PREFIX + str(os.getpid()))
    if failure == "spawn":
        bridge.subprocess.Popen.side_effect = OSError("not executable")
    tray.exit_and_wait_for_drawing_app()
    if failure == "stale_event":
        old.Close()
        bridge.subprocess.Popen.assert_not_called()
    elif failure != "spawn":
        if failure == "timeout":
            tray._watcher_handoff.deadline = 0
        elif failure == "exited":
            tray.child.poll.return_value = 1
        else:
            tray.cfg.clear()
        tray._poll_watcher_handoff()
        if failure != "exited":
            tray.child.terminate.assert_called_once()
    QMessageBox.warning.assert_called_once()
    os._exit.assert_not_called()
    assert getattr(tray, "_watcher_handoff", None) is None
