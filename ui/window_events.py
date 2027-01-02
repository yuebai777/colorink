"""Shared, out-of-context WinEvent subscriptions on the Qt message thread."""
import ctypes
import sys
from ctypes import wintypes as wt

from PyQt6 import sip
from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QApplication

from core import perf_trace

# FOREGROUND..MENUPOPUPEND, MOVESIZEEND, OBJECT_DESTROY..HIDE, NAMECHANGE.
# Child controls and own process object churn must not generate window scans.
_RANGES = ((3, 7, 0), (11, 11, 2), (0x8001, 0x8003, 2), (0x800C, 0x800C, 2))


class WindowEvents(QObject):
    changed = pyqtSignal()

    def __init__(self, app):
        super().__init__(app)
        self.listeners = set()
        self.handles = {}
        self._pulse = QTimer(self)
        self._pulse.setSingleShot(True)
        self._pulse.timeout.connect(self.changed)
        self._api = None
        if sys.platform == 'win32' and app.platformName() == 'windows':
            callback = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND,
                                         wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)
            self._callback = callback(self._event)
            api = ctypes.WinDLL('user32', use_last_error=True)
            api.SetWinEventHook.argtypes = (wt.DWORD, wt.DWORD, wt.HMODULE, callback,
                                            wt.DWORD, wt.DWORD, wt.DWORD)
            api.SetWinEventHook.restype = wt.HANDLE
            api.UnhookWinEvent.argtypes = (wt.HANDLE,)
            api.UnhookWinEvent.restype = wt.BOOL
            self._api = api
        app.aboutToQuit.connect(self.close)

    def _event(self, hook, event, hwnd, obj, child, thread, stamp):
        # Out-of-context callbacks are delivered on the installing thread.
        # Do not enumerate windows, run business code or pump messages here.
        if not self.listeners or (event >= 0x8000 and (obj or child or not hwnd)):
            return
        if not self._pulse.isActive():
            self._pulse.start(0)

    def ensure_hooks(self):
        if not self.listeners or self._api is None:
            return
        for spec in _RANGES:
            if spec not in self.handles:
                lo, hi, flags = spec
                try:
                    handle = self._api.SetWinEventHook(lo, hi, None, self._callback, 0, 0, flags)
                except OSError:
                    handle = None  # repair on the next reconciliation pass
                if handle:
                    self.handles[spec] = handle
                if perf_trace.ENABLED:
                    perf_trace.mark('winevent.install', first=lo, ok=bool(handle))

    @pyqtSlot(QObject)
    def _watch_destroyed(self, watch):
        # A deferred QObject destruction may outlive the Python watch and
        # any closures it owns. Use only the native identity during this
        # direct GUI-thread signal; never retain or dereference the watch.
        self.release(sip.unwrapinstance(watch))

    def release(self, token):
        self.listeners.discard(token)
        if not self.listeners and self.handles:
            self.close()

    def close(self):
        self.listeners.clear()
        self._pulse.stop()
        for key, handle in list(self.handles.items()):
            try:
                ok = self._api.UnhookWinEvent(handle)
            except OSError:
                ok = False  # retain the callback and handle for shutdown retry
            if ok:
                del self.handles[key]
            if perf_trace.ENABLED:
                perf_trace.mark('winevent.remove', first=key[0], ok=bool(ok))


class WindowWatch(QTimer):
    """Signal-compatible watch with a low-frequency repair/reconciliation pass."""
    def __init__(self, parent):
        super().__init__(parent)
        app = QApplication.instance()
        events = getattr(app, '_colorink_window_events', None)
        if events is None:
            app._colorink_window_events = events = WindowEvents(app)
        self._events = events
        self._token = sip.unwrapinstance(self)
        self.setInterval(2000)
        self.timeout.connect(events.ensure_hooks)
        events.changed.connect(self._deliver)
        self.destroyed.connect(events._watch_destroyed)

    def _deliver(self):
        if self.isActive():
            self.timeout.emit()

    def start(self):
        self._events.listeners.add(self._token)
        self._events.ensure_hooks()
        super().start()

    def stop(self):
        super().stop()
        self._events.release(self._token)


def shutdown():
    events = getattr(QApplication.instance(), '_colorink_window_events', None)
    if events is not None:
        events.close()
