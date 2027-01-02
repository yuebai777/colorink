"""One dialog-owned background calculation, with latest-request delivery."""
from threading import Event, Thread

from PyQt6.QtCore import QObject, Qt, pyqtSignal, pyqtSlot

from core import perf_trace


class _Relay(QObject):
    result = pyqtSignal(object, object)


class DialogJob(QObject):

    def __init__(self, owner, name):
        super().__init__(owner)
        self._name = name
        self._closed = Event()
        self._running = None
        self._pending = None
        self._callback = None
        # The worker owns a reference to a parentless signal source, never
        # to a bound signal on a C++ dialog that may already be gone.
        self._relay = _Relay()
        self._relay.result.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        self.destroyed.connect(self._closed.set)

    def submit(self, compute, callback):
        """compute takes data only; all QObject access belongs in callback."""
        if self._running is not None:
            # Discard work superseded while the previous image was processing.
            self._pending = (compute, callback)
            return
        self._callback = callback
        self._running = token = object()
        closed, relay, name = self._closed, self._relay, self._name

        def run():
            if closed.is_set():
                return
            if perf_trace.ENABLED:
                start = perf_trace.now()
            try:
                value = compute()
            except Exception:
                value = None
            if perf_trace.ENABLED:
                perf_trace.mark(name, start, success=value is not None)
            if not closed.is_set():
                try:
                    relay.result.emit(token, value)
                except RuntimeError:
                    pass  # destroyed between the check and emit

        # PrintWindow may never return if the source process is unresponsive;
        # do not join it from QApplication shutdown or the global Qt pool.
        Thread(target=run, daemon=True, name='colorink-' + name).start()

    @pyqtSlot(object, object)
    def _deliver(self, token, value):
        if token is not self._running:
            return
        callback, pending = self._callback, self._pending
        self._running = self._callback = self._pending = None
        if pending is not None:
            self.submit(*pending)
        elif callback is not None:
            callback(value)

    def cancel(self):
        self._callback = self._pending = None
