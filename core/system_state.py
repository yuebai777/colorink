"""Process-wide OS observations. UI clients consume snapshots, never hash bundles."""
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock

from PyQt6.QtCore import QCoreApplication, QFileSystemWatcher, QObject, pyqtSignal


def current():
    return getattr(QCoreApplication.instance(), '_colorink_system_state', None)


class _Subscriptions(QObject):
    installed = pyqtSignal(object)


def subscribe(callback):
    app = QCoreApplication.instance()
    if current() is not None:
        callback(current())
    else:
        if not hasattr(app, '_colorink_subscriptions'):
            app._colorink_subscriptions = _Subscriptions(app)
        app._colorink_subscriptions.installed.connect(callback)


def install(app):
    service = current()
    if service is None:
        service = app._colorink_system_state = SystemState(app)
        subscribers = getattr(app, '_colorink_subscriptions', None)
        if subscribers is not None:
            subscribers.installed.emit(service)
            subscribers.deleteLater()
            del app._colorink_subscriptions
        service.observe()
        app.aboutToQuit.connect(service.shutdown)
    return service


class SystemState(QObject):
    watcherChanged = pyqtSignal()
    displaysChanged = pyqtSignal()

    def __init__(self, app):
        super().__init__(app)
        self._snapshot = ()
        self._display_version = 0
        self._lock = Lock()
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='OS-state')
        self._watch = QFileSystemWatcher(self)
        self._watch.fileChanged.connect(self.refresh_watcher)
        self._watch.directoryChanged.connect(self.refresh_watcher)
        self.watcher_error = 'unsupported'

    def observe(self):
        self.invalidate_displays()
        self.refresh_watcher()

    def displays(self):
        with self._lock:
            snapshot = self._snapshot
        return [item.copy() for item in snapshot]

    def invalidate_displays(self):
        with self._lock:
            self._display_version += 1
            version = self._display_version
        self._worker.submit(self._query_displays, version)

    def _query_displays(self, version):
        from core.dcomp_grayscale import _enumerate_native_screens
        snapshot = _enumerate_native_screens()
        with self._lock:
            if version != self._display_version:
                return
            self._snapshot = snapshot
        self.displaysChanged.emit()

    def refresh_watcher(self):
        if getattr(sys, 'frozen', False):
            root = Path(sys._MEIPASS) / 'watcher'
            existing = set(self._watch.directories() + self._watch.files())
            # A watch on the directory itself dies with it; keep the bundle root armed.
            for path in (root.parent, root, root / 'ColorinkWatcher.exe', root / 'ColorinkWatcher.sha256'):
                if str(path) not in existing and path.exists():
                    self._watch.addPath(str(path))
        self._worker.submit(self._verify)

    def _verify(self):
        from core import drawing_startup
        error = drawing_startup.support_error()
        if error != self.watcher_error:
            self.watcher_error = error
            self.watcherChanged.emit()

    def submit(self, operation, callback):
        """Serialize initial repair, explicit changes and revalidation in order."""
        def work():
            try:
                result = operation()
            except Exception as exc:
                result = exc
            callback(result)
        self._worker.submit(work)

    def shutdown(self):
        self._watch.blockSignals(True)
        self._worker.shutdown(wait=True)

    def join(self):
        self._worker.submit(lambda: None).result()
