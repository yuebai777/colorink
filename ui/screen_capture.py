"""Private, GUI-thread QScreen capture queue. Never move a QPixmap to a worker."""
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication


class ScreenQueue:
    def __init__(self, owner, consume, finished=None):
        self.pending = []
        self._timer = QTimer(owner)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._next)
        self._consume = consume
        self._finished = finished

    def begin(self, pos):
        self.clear()
        self.pending = list(enumerate(QApplication.screens()))
        self.pending.sort(key=lambda pair: not pair[1].geometry().contains(pos))

    def clear(self):
        self._timer.stop()
        self.pending.clear()

    def take(self, pos=None):
        # Re-check topology at consumption, not by dereferencing an old
        # QScreen after the system may have deleted the native display.
        live = QApplication.screens()
        for i, (index, screen) in enumerate(self.pending):
            if screen in live and (pos is None or screen.geometry().contains(pos)):
                self.pending.pop(i)
                self._consume(index, screen)
                if not self.pending and self._finished is not None:
                    self._finished()
                return True
        if pos is None and self.pending:
            self.pending.clear()
            if self._finished is not None:
                self._finished()
        return False

    def painted(self):
        if self.pending and not self._timer.isActive():
            self._timer.start(0)

    def _next(self):
        if self.pending:
            if not self.take(QCursor.pos()):
                self.take()
            self.painted()
