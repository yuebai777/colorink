"""Small, focus-free workspace actions shared by docked and floating grips."""

from PyQt6.QtCore import QObject, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QToolButton

from core import i18n
from ui.panels import registry


# i18n listeners are permanent; let Qt disconnect individual grips on deletion.
class _Language(QObject):
    changed = pyqtSignal()


def on_language_change(slot) -> None:
    app = QApplication.instance()
    if not hasattr(app, "_workspace_language"):
        app._workspace_language = _Language(app)
    app._workspace_language.changed.connect(slot)


def off_language_change(slot) -> None:
    relay = getattr(QApplication.instance(), '_workspace_language', None)
    if relay is not None:
        relay.changed.disconnect(slot)


def _refresh_language() -> None:
    relay = getattr(QApplication.instance(), "_workspace_language", None)
    if relay is not None:
        relay.changed.emit()


i18n.add_language_listener(_refresh_language)


_NAMES = {
    registry.SWATCHES: ("前景/背景色", "FG/BG"),
    registry.LIGHTNESS: ("明度条", "Lightness"),
}


def module_label(pid: str, title: str) -> str:
    """Distinguish a wheel, a slider group and a LAB view with the same title."""
    en = i18n.get_language() == i18n.LANG_EN
    if pid.startswith(registry.WHEEL_PREFIX):
        return f"{title} Wheel" if en else f"{title} 色轮"
    if pid.startswith(registry.SLIDER_PREFIX):
        return f"{title} Sliders" if en else f"{title} 滑块"
    if registry.is_lab_panel(pid):
        return f"{title} View" if en else f"{title} 视图"
    module = registry.WORKSPACE_MODULES.get(pid)
    if module is not None:
        return module.en if en else module.zh
    return _NAMES.get(pid, (title, title))[en]


class EditButton(QToolButton):
    """A child button owns its press/release, never starting a panel drag."""

    def __init__(self, bar, *, hide: bool):
        super().__init__(bar)
        self._hide = hide
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self._invoke)

    def retranslate(self, module: str) -> None:
        if i18n.get_language() == i18n.LANG_EN:
            label = "Hide" if self._hide else "Properties"
        else:
            label = "隐藏" if self._hide else "属性"
        self.setAccessibleName(label)
        self.setToolTip(f"{module} — {label}")

    def _invoke(self) -> None:
        # Follow the live ownership chain, including across a Qt.Tool window.
        # Neither a cached page id nor QApplication.activeWindow() is reliable.
        bar = self.parentWidget()
        if not self.isVisible():
            return
        # Inner group grips don't move the window, but still edit this float.
        from ui.panels.floating import FloatingPanelWindow
        window = bar.window()
        if isinstance(window, FloatingPanelWindow):
            name = "workspace_float_hide" if self._hide else "workspace_float_customize"
            action = getattr(window.parentWidget(), name, None)
            if callable(action):
                action(window, bar.workspace_panel_id())
                return
        name = "workspace_hide" if self._hide else "workspace_customize"
        owner = bar.parentWidget()
        while owner is not None:
            action = getattr(owner, name, None)
            if callable(action):
                pid = bar.workspace_panel_id()
                action(pid)
                return
            owner = owner.parentWidget()

    def paintEvent(self, event):
        ink = self.parentWidget().grip_ink()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.underMouse() or self.isDown():
            tint = QColor(ink)
            tint.setAlpha(55 if self.isDown() else 30)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 3, 3)
        # The floating button starts below the resize edge. Center its icon
        # on the title, without moving its hit area into that edge.
        scale = min(self.width(), self.height()) / 16
        center_y = max(6 * scale, self.parentWidget().height() / 2 - self.y())
        painter.translate(self.width() / 2, center_y)
        painter.scale(scale, scale)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(ink, 2))
        if self._hide:
            painter.drawLine(-4, 0, 4, 0)
        else:
            painter.drawEllipse(QRectF(-3.5, -3.5, 7, 7))
            for _ in range(8):
                painter.drawLine(0, -4, 0, -5)
                painter.rotate(45)
        painter.end()
