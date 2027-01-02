from core import perf_trace as perf, startup_gate

_primary = startup_gate.start() if __name__ == '__main__' else None
SINGLE_INSTANCE_KEY = startup_gate.SINGLE_INSTANCE_KEY
SOURCE_INSTANCE_KEY = startup_gate.SOURCE_INSTANCE_KEY
_bench = startup_gate._bench

if _primary is not None:
    # Both dependencies are required for the initial palette. Overlap NumPy
    # extension loading and keyboard's Windows WMI query with PyQt imports.
    # Normal import locking joins them at their first use. Never do this in
    # a secondary instance, or import Qt widgets on a worker.
    from threading import Thread
    for name in ('keyboard', 'numpy'):
        Thread(target=__import__, args=(name,), name='colorink-' + name).start()

import ctypes
import os
import struct
import sys

from PyQt6.QtCore import QEvent, QObject, QSharedMemory, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QWidget

# Ensure working directory is set to script directory
script_dir = os.path.dirname(os.path.abspath(__file__))
os.chdir(script_dir)
if script_dir not in sys.path:
    sys.path.append(script_dir)
core_dir = os.path.join(script_dir, "core")
if core_dir not in sys.path:
    sys.path.append(core_dir)

from ui.main_window import MainWindow, bring_process_to_foreground

if perf.ENABLED:
    perf.mark("imports")

#: Keep the faulthandler file objects alive for the whole process.
_FAULTHANDLER_FILES = []


def _install_faulthandler_log():
    """Dump Python thread stacks to the user data dir on a hard crash.

    ``sys.excepthook`` only sees Python exceptions; a Windows access
    violation inside a Qt/COM/native thread kills the process silently
    ("闪退"). faulthandler's native handler runs on fatal faults and
    writes the stacks that were live at that moment, so the next crash
    leaves evidence in %APPDATA%\\Colorink\\faulthandler.log instead of
    vanishing.
    """
    try:
        from core import config as _config
        from core.logging_utils import FAULTHANDLER_LOG_NAME, rotate_if_oversized
        path = os.path.join(_config.get_user_data_dir(), FAULTHANDLER_LOG_NAME)
        rotate_if_oversized(path)
        fh = open(path, "a", encoding="utf-8", errors="replace")  # noqa: SIM115
    except Exception:
        return
    try:
        import faulthandler
        faulthandler.enable(file=fh, all_threads=True)
        _FAULTHANDLER_FILES.append(fh)
    except Exception:
        try:
            fh.close()
        except Exception:
            pass

def _query_process_image_path(pid: int) -> tuple[bool, str]:
    """Return ``(is_running, full_image_path)`` for *pid* using 64-bit-safe ctypes."""
    if not pid or pid <= 0:
        return False, ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    ERROR_ACCESS_DENIED = 5
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.QueryFullProcessImageNameW.argtypes = (
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
    )
    kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if handle:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_uint32(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return True, buf.value
            return True, ""
        finally:
            kernel32.CloseHandle(handle)
    if ctypes.get_last_error() == ERROR_ACCESS_DENIED:
        return True, ""
    return False, ""


def _is_process_running(pid: int) -> bool:
    """Check if a Windows process with the given PID is still running."""
    alive, _path = _query_process_image_path(pid)
    return alive


_DEFAULT_IS_PROCESS_RUNNING = _is_process_running


def _is_same_app_process(pid: int) -> bool:
    """Verify *pid* is running AND belongs to this application (prevents PID-reuse lockout)."""
    if _is_process_running is not _DEFAULT_IS_PROCESS_RUNNING:
        if not _is_process_running(pid):
            return False
        _alive, image_path = _query_process_image_path(pid)
    else:
        alive, image_path = _query_process_image_path(pid)
        if not alive:
            return False
    if not image_path:
        # Access denied (e.g. elevated Colorink instance) — conservatively treat as alive.
        return True
    running_name = os.path.basename(image_path).lower()
    expected_name = os.path.basename(sys.executable).lower()
    if getattr(sys, "frozen", False):
        return running_name == expected_name
    return running_name in (expected_name, "python.exe", "pythonw.exe", "colorink.exe")


def _write_shared_pid(shared_mem: QSharedMemory, pid: int) -> bool:
    if not shared_mem.lock():
        return False
    try:
        ptr = shared_mem.data()
        if ptr is None:
            return False
        pid_bytes = struct.pack("I", pid)
        ctypes.memmove(int(ptr), pid_bytes, 4)
        return True
    finally:
        shared_mem.unlock()


def _read_shared_pid(shared_mem: QSharedMemory) -> int | None:
    if not shared_mem.lock():
        return None
    try:
        ptr = shared_mem.data()
        if ptr is None:
            return None
        pid_bytes = ctypes.string_at(int(ptr), 4)
        return struct.unpack("I", pid_bytes)[0]
    finally:
        shared_mem.unlock()


def _acquire_instance_lock(*, activate_existing=True) -> QSharedMemory | None:
    """
    Acquire single-instance lock via QSharedMemory.
    Returns the QSharedMemory instance if this is the first instance (MUST keep alive),
    or None if the lock could not be acquired (caller should exit).
    Only a manual duplicate should bring the existing window forward.
    """
    shared_mem = QSharedMemory(SINGLE_INSTANCE_KEY)

    if shared_mem.create(4):
        if not _write_shared_pid(shared_mem, os.getpid()):
            shared_mem.detach()
            return None
        return shared_mem

    # Shared memory already exists — another instance may be running
    if not shared_mem.attach():
        return None

    existing_pid = _read_shared_pid(shared_mem)
    shared_mem.detach()
    if existing_pid is None:
        return None

    if _is_same_app_process(existing_pid):
        if activate_existing:
            bring_process_to_foreground(existing_pid)
        return None  # Duplicate — exit

    # Dead process (or PID reused by an unrelated app) — take over
    for _attempt in range(3):
        if shared_mem.create(4):
            if not _write_shared_pid(shared_mem, os.getpid()):
                shared_mem.detach()
                return None
            return shared_mem
        import time as _time
        _time.sleep(0.5)
    return None

def _persistent_fallback_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.abspath(".")


def _log_thread_exception(args) -> None:
    _log_exception(args.exc_type, args.exc_value, args.exc_traceback)


def _log_exception(exc_type, exc_value, exc_tb):
    """Global exception hook — write to stderr.log so crashes leave a trace,
    and drop a crash marker for the next-launch prompt."""
    import traceback
    text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb)) + "\n"
    # Always write crashes to the user data dir so diagnostics and "打开日志文件"
    # find the exact same stderr.log in both frozen and source runs.
    try:
        from core import config as _config
        from core.logging_utils import STDERR_LOG_NAME, append_rotating_log
        log_dir = _config.get_user_data_dir()
        log_path = os.path.abspath(os.path.join(log_dir, STDERR_LOG_NAME))
        append_rotating_log(log_path, text)
    except Exception:
        log_path = os.path.abspath(os.path.join(_persistent_fallback_dir(), "stderr.log"))
        try:
            with open(log_path, "a", encoding="utf-8", errors="replace") as f:
                f.write(text)
        except Exception:
            traceback.print_exc()
    # Best-effort marker for the next-launch "上次运行发生异常" prompt.
    # Never let marker-writing itself raise out of the exception hook.
    try:
        from core import crash_report
        crash_report.write_crash_marker(text, log_path=log_path)
    except Exception:
        pass


def _prompt_previous_crash(crash):
    """Show a one-time dialog when the previous run ended with an uncaught
    exception, offering to copy or open the saved log."""
    from PyQt6.QtGui import QGuiApplication
    from PyQt6.QtWidgets import QMessageBox
    from core import i18n

    tb = (crash.get("traceback") or "").strip()
    snippet = tb if len(tb) <= 1200 else tb[:1200] + "\n\u2026"
    box = QMessageBox()
    box.setWindowTitle("Colorink")
    box.setIcon(QMessageBox.Icon.Warning)
    box.setText(i18n.tr("检测到 Colorink 上次运行发生异常。"))
    box.setInformativeText(i18n.tr("已保存错误日志，可复制或打开查看：") + "\n\n" + snippet)
    copy_btn = box.addButton(i18n.tr("复制错误信息"), QMessageBox.ButtonRole.ActionRole)
    open_btn = box.addButton(i18n.tr("打开日志文件"), QMessageBox.ButtonRole.ActionRole)
    box.addButton(i18n.tr("关闭"), QMessageBox.ButtonRole.RejectRole)
    box.exec()
    clicked = box.clickedButton()
    if clicked is copy_btn:
        try:
            QGuiApplication.clipboard().setText(tb)
        except Exception:
            pass
    elif clicked is open_btn:
        log_path = crash.get("log_path")
        if log_path and os.path.exists(log_path):
            target = log_path
        elif log_path:
            target = os.path.dirname(log_path)
        else:
            target = _persistent_fallback_dir()
        try:
            os.startfile(target)
        except Exception:
            pass


def _prompt_startup_config_error(error):
    from PyQt6.QtWidgets import QMessageBox

    from core import i18n

    en = i18n.resolve_language(error.language) == i18n.LANG_EN
    if error.reason == "newer":
        hint = ("These settings require a newer version of Colorink. Update Colorink and try again."
                if en else "此配置需要新版 Colorink。请更新 Colorink 后重试。")
    elif error.reason == "backup":
        hint = ("Could not back up your settings. Check free space and folder permissions. "
                "If an incomplete backup exists, move it elsewhere and retry."
                if en else "无法备份配置。请检查磁盘空间和目录权限。若下方已有不完整的备份，请将其移到别处后重试。")
    else:
        hint = ("Could not read your settings. Check file permissions or restore a valid backup. "
                "To start with defaults, move the file elsewhere first."
                if en else "无法读取配置。请检查文件权限或从备份恢复。如需用默认设置启动，请先将原文件移到别处。")
    stopped = "Colorink could not start. Your settings are unchanged." if en else "已停止启动，未更改原配置。"
    QMessageBox.critical(None, "Colorink", f"{stopped}\n{hint}\n\n{error.path}")


class _StartupFocusGuard(QObject):
    """Cover floating panels shown inside MainWindow.__init__ as well."""

    def __init__(self):
        super().__init__()
        self.changed = set()

    def eventFilter(self, widget, event):
        if (event.type() == QEvent.Type.Show and isinstance(widget, QWidget)
                and widget.isWindow()
                and not widget.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)):
            widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.changed.add(widget)
        return False

    def restore(self):
        from PyQt6 import sip
        for widget in self.changed:
            if not sip.isdeleted(widget):
                widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self.changed.clear()


class _StartupJobs(QObject):
    """Start OS work only after the first paint, or first turn for hidden launches."""
    wake = pyqtSignal(list)
    ready = pyqtSignal(object)
    failed = pyqtSignal()

    def __init__(self, window, cfg, first_run):
        super().__init__()
        self.window = window
        self.cfg = dict(cfg)
        self.first_run = first_run
        self.wake.connect(self._activate, Qt.ConnectionType.QueuedConnection)
        self.ready.connect(self._start_sync, Qt.ConnectionType.QueuedConnection)
        self.failed.connect(self._warn, Qt.ConnectionType.QueuedConnection)

    def _activate(self, argv):
        # Arguments are data only; no file associations or command dispatch.
        if not self.window.isVisible() or self.window.isMinimized():
            self.window.toggle_visibility()
        bring_process_to_foreground(os.getpid())

    def schedule(self):
        if self.window.isVisible():
            self.window.installEventFilter(self)
        else:
            QTimer.singleShot(0, self.start)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Paint, QEvent.Type.Hide):
            obj.removeEventFilter(self)
            QTimer.singleShot(0, self.start)
        return False

    def start(self):
        import threading
        from core.system_state import install
        from ui.picker_renderer import renderer
        self.service = install(QApplication.instance())
        renderer.configure(self.window.cfg.get('pickerRenderer', 'auto'))
        if self.cfg.get('grayscaleFilterBackend') != 'mag':
            threading.Thread(target=self.window._prepare_grayscale_backend, name='DComp', daemon=True).start()
        threading.Thread(target=self._prepare, name='Startup', daemon=True).start()
        if not self.first_run:
            self.service.submit(self._repair, self._repaired)

    def _repair(self):
        from core import drawing_startup
        drawing_startup.sync_startup(self.cfg)

    def _repaired(self, result):
        if isinstance(result, Exception):
            self.failed.emit()

    def _prepare(self):
        from core.photoshop_script_bridge import PhotoshopScriptBridge
        from core.foreground import find_running_drawing_software
        running = None
        try:
            # Upgrade before any PS connection, but not before first paint.
            PhotoshopScriptBridge().upgrade_if_installed()
            if self.cfg.get('syncSoftware', 'auto') == 'auto':
                running = find_running_drawing_software()
        finally:
            self.ready.emit(running)

    def _start_sync(self, running):
        self.window.start_memory_sync(running)

    def _warn(self):
        from core import i18n
        self.window.tray_icon.showMessage('Colorink', i18n.tr('无法同步 Windows 启动设置，请在设置中检查自启动选项。'))


def main():
    # Install global exception hooks early (main thread + background threads)
    import threading
    sys.excepthook = _log_exception
    threading.excepthook = _log_thread_exception

    # Set explicit AppUserModelID on Windows for proper taskbar grouping
    if sys.platform == 'win32':
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("colorink.palette-lite.pyqt.1.0")
        except Exception:
            pass

    # Consume one-shot launch arguments before Qt or an elevated restart can
    # forward them. In particular, a manual restart should activate normally.
    from core.autostart import LOGIN_AUTOSTART_ARG
    from_drawing_app = "--from-drawing-app" in sys.argv[1:]
    login_autostart = LOGIN_AUTOSTART_ARG in sys.argv[1:]
    automatic = from_drawing_app or login_autostart
    if automatic:
        sys.argv[1:] = [
            arg for arg in sys.argv[1:]
            if arg not in ("--from-drawing-app", LOGIN_AUTOSTART_ARG)
        ]

    # Initialize QApplication (needed before QSharedMemory)
    app = QApplication(sys.argv)
    if perf.ENABLED:
        perf.mark("qapp")
    app.started_from_drawing_app = from_drawing_app
    app.started_at_login = login_autostart
    app.started_automatically = automatic
    app.setApplicationName("Colorink")
    app.setQuitOnLastWindowClosed(False)

    # Keep the v1 segment for compatibility with already deployed builds.
    lock = _acquire_instance_lock(activate_existing=not automatic)
    if lock is None:
        sys.exit(0)

    # Manual side-by-side runs are intentional. A watcher launch must not
    # overwrite a running source build's shared Photoshop extension.
    if automatic and getattr(sys, "frozen", False):
        source_lock = QSharedMemory(SOURCE_INSTANCE_KEY)
        if source_lock.attach(QSharedMemory.AccessMode.ReadOnly):
            source_lock.detach()
            sys.exit(0)

    if _bench:
        from scripts import bench_open_latency as bench
        bench.isolate(MainWindow)
    from core import config as _config
    try:
        startup_cfg = _config.load_startup_config()
    except _config.StartupConfigError as exc:
        _prompt_startup_config_error(exc)
        sys.exit(1)

    from core import drawing_startup, onboarding, watcher_handoff

    first_run = (drawing_startup.startup_mode(startup_cfg) == "manual"
                 and onboarding.should_offer(automatic=automatic))
    conflict = _config.startup_conflict_detected()
    sync_failed = False
    try:
        # Keep the event alive alongside the lock until the process exits.
        app.main_ready_event = watcher_handoff.signal_main_ready()
    except OSError:
        sync_failed = True

    # Hard crashes (native access violation, Qt teardown) bypass the
    # excepthook: also enable faulthandler so they leave a thread-stack log.
    _install_faulthandler_log()

    if _primary is not None:
        _config.start_config_writer()
    app.aboutToQuit.connect(_config.flush_pending_writes)

    # Grips are transient editor chrome now, not a persistent preference.
    # Recover from a legacy always-on switch or an interrupted edit session.
    if startup_cfg.get("panelDrag"):
        startup_cfg["panelDrag"] = False
        _config.save_hotkey_config(startup_cfg)

    # Load and apply window icon
    icon_path = os.path.join("icons", "icon.ico")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    if first_run:
        from core import i18n
        from ui.onboarding import OnboardingDialog
        i18n.set_language(i18n.resolve_language(startup_cfg.get("language")))
        guide = OnboardingDialog(startup_cfg, first_run=True)
        guide.exec()
        guide.deleteLater()

    # Launch main window.  With "仅在绘画软件前台时显示" enabled, the
    # foreground tracker may have already decided the window should stay
    # hidden (no drawing app is in the foreground); don't override that
    # decision with an unconditional show().
    guard = _StartupFocusGuard() if automatic else None
    if guard:
        app.installEventFilter(guard)
    try:
        if perf.ENABLED:
            perf.mark("pre_window")
            perf.instrument(MainWindow, "__init__ init_ui init_hotkeys init_memory_sync init_foreground_tracker apply_theme apply_style init_tray _prepare_grayscale_backend toggle_settings_sidebar open_workspace finish_workspace workspace_apply")
        window = MainWindow(startup_cfg)
        jobs = _StartupJobs(window, startup_cfg, first_run)
        if _primary is not None:
            _primary.bind(jobs.wake.emit)
        if (not login_autostart
                and not getattr(window, "auto_hidden", False)
                and getattr(window, "_user_hidden", False) is not True):
            window.show()
            if perf.ENABLED:
                perf.mark("show")
            if _bench:
                bench.exercise(app, window)
    finally:
        if guard:
            app.removeEventFilter(guard)
            guard.restore()

    jobs.schedule()
    if conflict or sync_failed:
        from core import i18n
        notices = []
        if conflict:
            notices.append(i18n.tr("开机自启动和随绘画软件启动设置冲突，已保留开机自启动。"))
        if sync_failed:
            notices.append(i18n.tr("无法同步 Windows 启动设置，请在设置中检查自启动选项。"))
        window.tray_icon.showMessage("Colorink", "\n".join(notices))

    # If the previous run crashed (uncaught exception), offer to inspect the
    # log once, then clear the marker so it is never announced twice.
    from core import crash_report
    # Leave the marker for the next manual launch instead of taking focus.
    crash = None if automatic else crash_report.detect_previous_crash()
    if crash:
        crash_report.clear_crash_marker()
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(600, lambda c=crash: _prompt_previous_crash(c))

    # Execute application main loop
    sys.exit(app.exec())

if __name__ == "__main__":
    try:
        main()
    finally:
        if _primary is not None:
            _primary.close()
