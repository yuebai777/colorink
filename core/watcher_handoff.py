"""Windows events shared with ColorinkWatcher. No paths travel over IPC."""
import os
import subprocess
import sys
import time
from contextlib import closing, suppress

from core import autostart

if sys.platform == "win32":
    import pywintypes
    import win32api
    import win32event


MAIN_READY = r"Local\ColorinkMainReady_v1"
WATCHER_READY_PREFIX = r"Local\ColorinkWatcherReady_"
WATCHER_STOP_PREFIX = r"Local\ColorinkWatcherStop_v1_"
_ERROR_ALREADY_EXISTS = 183


def signal_main_ready():
    """Keep the returned handle alive for the entire packaged app lifetime."""
    if not autostart.is_autostart_supported():
        return None
    try:
        event = win32event.CreateEvent(None, True, True, MAIN_READY)
        # Initial state is ignored by Windows when an event already exists.
        win32event.SetEvent(event)
        return event
    except pywintypes.error as exc:
        raise OSError("Could not signal application readiness") from exc


class WatcherHandoff:
    """Only the child started here can be cancelled by this request."""

    def __init__(self):
        from core.drawing_startup import watcher_path

        helper = watcher_path()
        pid = str(os.getpid())
        try:
            self.event = win32event.CreateEvent(None, True, False, WATCHER_READY_PREFIX + pid)
            if win32api.GetLastError() == _ERROR_ALREADY_EXISTS:
                self.event.Close()
                raise OSError("Watcher handshake already in progress")
        except pywintypes.error as exc:
            raise OSError("Cannot create watcher handshake") from exc
        try:
            # Never inherit the onefile parent's temporary working directory
            # or reuse its extracted files when the watcher later starts us.
            self.child = subprocess.Popen(
                [str(helper), "--after-exit", pid],
                cwd=str(helper.parent),
                env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError:
            self.event.Close()
            raise
        self.deadline = time.monotonic() + 5

    def poll(self) -> bool | None:
        """True once snapshotted, False on failure, None while pending."""
        try:
            if self.child.poll() is not None or time.monotonic() >= self.deadline:
                return False
            if win32event.WaitForSingleObject(self.event, 0) == win32event.WAIT_OBJECT_0:
                return True
        except (OSError, pywintypes.error):
            return False
        return None

    def finish(self, success: bool):
        with suppress(pywintypes.error):
            self.event.Close()
        if success:
            return
        # The watcher may still be initializing, with no stop event yet.
        # Never signal the session-wide event or terminate by process name.
        try:
            if self.child.poll() is not None:
                return
        except OSError:
            pass
        try:
            name = WATCHER_STOP_PREFIX + str(self.child.pid)
            with closing(win32event.OpenEvent(win32event.EVENT_MODIFY_STATE, False, name)) as stop:
                win32event.SetEvent(stop)
        except pywintypes.error:
            with suppress(OSError):
                self.child.terminate()
