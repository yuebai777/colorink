"""One picker page per color-space module.

The wheel module tabs are real pages: each one owns its colour wheel, keeps
its own native mode, and can be torn off into a floating window without
disturbing the other modules. The MainWindow owns the page stack; this module
only keeps the widget's wiring in one place.
"""

from __future__ import annotations

from PyQt6.QtCore import QSize, pyqtSignal
from PyQt6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from ui.color_wheel import ColorWheel


class WheelModulePanel(QWidget):
    """A colour wheel wired for one wheel mode (HSV / VHSV / HLS / RGB / LCH)."""

    shown = pyqtSignal(object)

    #: The wheel is square and expands; a holder must not add a bottom stretch
    #: that would leave it small at the top of a tab page.
    fill_holder = True

    def __init__(self, key: str, wheel_mode: str, parent=None, *, cfg=None):
        super().__init__(parent)
        self.key = str(key).lower()
        self.setObjectName(f"WheelModulePanel_{self.key}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self.wheel = ColorWheel(self, cfg=cfg)
        self.wheel.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Expanding)
        self.wheel.set_wheel_mode(wheel_mode)
        layout.addWidget(self.wheel)

    def create_dock_view(self, host):
        """Only a separate main-window dock needs its own picker controls."""
        owner = host.window()
        if getattr(owner, "wheel_panels", {}).get(self.key) is not self:
            return None
        from ui.wheel_float import FloatingWheelPage

        return FloatingWheelPage(self, owner, parent=host, floating=False)

    def showEvent(self, event):
        super().showEvent(event)
        self.shown.emit(self)

    def sizeHint(self) -> QSize:
        """A wheel page is square and follows its width (even in a float)."""
        width = int(self.width())
        if width < 120 and self.parentWidget() is not None:
            parent_w = int(self.parentWidget().width())
            if 120 <= parent_w < 600:
                width = parent_w
        if self.parentWidget() is None or width < 120 or width >= 600:
            width = 220
        return QSize(width, width)

    def minimumSizeHint(self) -> QSize:
        return QSize(120, 120)
