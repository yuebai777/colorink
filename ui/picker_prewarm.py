"""Background texture jobs. Only the GUI thread delivers results to Qt."""

from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

# Closing a panel must never join a native pool while holding the GIL. Keep
# workers independent of Qt and bound total concurrency across floating views.
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Picker-prewarm")


class PrewarmPool(QObject):
    """Panel-local requests. Poll only while the panel has outstanding work."""

    finished = pyqtSignal(object)
    failed = pyqtSignal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self._pending = {}
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._deliver)
        parent.destroyed.connect(self.discard)

    def submit(self, request, draw):
        # Only pass pure render functions and value objects to the workers.
        try:
            job = _workers.submit(draw, request)
        except RuntimeError as exc:
            # The interpreter may already be shutting down the worker pool.
            self.failed.emit((request, repr(exc)))
            return
        self._pending[job] = request
        if not self._timer.isActive():
            self._timer.start(8)

    def discard(self):
        if self._pending:
            self._timer.stop()
            for future in self._pending:
                future.cancel()
            self._pending.clear()

    def _deliver(self):
        for future in tuple(self._pending):
            if not future.done() or future not in self._pending:
                continue
            request = self._pending.pop(future)
            if not self._pending:
                self._timer.stop()
            try:
                result = future.result()
            except Exception as exc:
                self.failed.emit((request, repr(exc)))
            else:
                self.finished.emit(result)
