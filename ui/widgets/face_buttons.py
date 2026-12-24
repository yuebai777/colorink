"""A fixed target per face group, independent of whichever panels it reveals."""
from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QMenu, QSizePolicy, QToolButton, QWidget

from core import i18n
from ui.panels import flip
from ui.panels.edit_controls import on_language_change
from ui.panels.transitions import PulseAnimator


class _Button(QToolButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.flipped = False
        self._pulse = PulseAnimator(self)

    def paintEvent(self, event):
        ink = self.parentWidget().ink
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            tint = QColor(ink)
            tint.setAlpha(65 if self.isDown() or self.underMouse() else 40 if self.flipped else 19)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tint)
            p.drawRoundedRect(self.rect(), 3, 3)
            p.setPen(ink)
            if self is self.parentWidget().more:
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, '•••')
                return
            h = self.height()
            if self.text():
                p.drawText(self.rect().adjusted(h, 0, -3, 0), Qt.AlignmentFlag.AlignCenter, self.text())
            # Opposing arrows remain legible even when the UI font lacks ⇄.
            p.translate(h / 2 if self.text() else self.width() / 2, h / 2)
            p.scale(h / 18, h / 18)
            p.setPen(QPen(ink, 1.5, cap=Qt.PenCapStyle.RoundCap))
            for _ in range(2):
                p.drawLine(-5, -2, 5, -2)
                p.drawLine(5, -2, 2, -5)
                p.rotate(180)
            if self._pulse.active and self._pulse.strength > 0.01:
                p.resetTransform()
                pulse_color = QColor(self._pulse.color or "#5a94e2")
                pulse_color.setAlpha(int(round(220 * self._pulse.strength)))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(pulse_color, 1.5 + self._pulse.strength))
                p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 3, 3)


class FaceButtons(QWidget):
    """Prefer names, then numbers, then a compact overflow on narrow windows."""
    requested = pyqtSignal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.ink = QColor('white')
        self.buttons = []
        self.more = _Button(self)
        self.more.clicked.connect(self._overflow)
        self._rows = []
        on_language_change(self._retranslate)
        self.hide()

    def set_groups(self, groups, *, disabled=()):
        rows = [(flip.face_identity(g), str(i), g['name'], g['flipped'], flip.group_hotkey(g))
                for i, g in enumerate(groups, 1) if flip.button_available(g, disabled)]
        if rows == self._rows:
            return
        prev_flipped = {r[0]: r[3] for r in self._rows}
        self._rows = rows
        while len(self.buttons) > len(rows):
            old = self.buttons.pop()
            old.hide()
            old.deleteLater()
        while len(self.buttons) < len(rows):
            button = _Button(self)
            button.clicked.connect(self._clicked)
            self.buttons.append(button)
        self._retranslate()
        for button, row in zip(self.buttons, rows):
            if row[0] in prev_flipped and prev_flipped[row[0]] != row[3]:
                button._pulse.trigger("#5a94e2", duration_ms=140)
        self.setVisible(bool(rows))
        self.updateGeometry()
        self.parentWidget().position_face_buttons()

    def _retranslate(self):
        en = i18n.get_language() == i18n.LANG_EN
        front_label, back_label = ('Front', 'Back') if en else ('正面', '背面')
        for button, (target, _, name, back, key) in zip(self.buttons, self._rows):
            button.target, button.flipped = target, back
            label = f'{name} → {front_label if back else back_label}'
            button.setAccessibleName(label)
            button.setToolTip(f'{label}  ({key})' if key else label)
            button.update()
        self.more.setAccessibleName('More groups' if en else '更多翻面组')
        self.more.setToolTip(self.more.accessibleName())

    def _clicked(self):
        button = self.sender()
        if button in self.buttons:
            self.requested.emit(button.target)

    def _overflow(self):
        menu = QMenu(self)
        for button in self.buttons:
            if button.isHidden():
                action = menu.addAction(button.toolTip().replace('&', '&&'))
                action.triggered.connect(lambda _, t=button.target: self.requested.emit(t))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.more.mapToGlobal(QPoint(0, self.more.height())))

    def _widths(self, side):
        font = self.font()
        font.setPixelSize(max(8, round(side * .62)))
        metrics = QFontMetrics(font)
        return font, [side + 6 + min(4 * side, metrics.horizontalAdvance(r[2])) for r in self._rows]

    def sizeHint(self):
        side = max(12, self.parentWidget().btn_panels.height())
        return QSize(sum(self._widths(side)[1]) + 2 * max(0, len(self.buttons) - 1), side)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def arrange(self):
        if not self.buttons:
            self.more.hide()
            return
        side, width = self.height(), self.width()
        font, widths = self._widths(side)
        metrics = QFontMetrics(font)
        compact = sum(widths) + 2 * (len(widths) - 1) > width
        if compact:
            widths = [side] if len(widths) == 1 else [side + 6 + metrics.horizontalAdvance(r[1]) for r in self._rows]
        x = 0
        for i, (button, row, span) in enumerate(zip(self.buttons, self._rows, widths)):
            last = i == len(widths) - 1
            if x + span + (0 if last else side + 2) > width:
                if last and width - x >= side:
                    span = side
                else:
                    break
            label = row[1] if compact else row[2]
            button.setText(metrics.elidedText(label, Qt.TextElideMode.ElideRight, span - side - 4)
                           if span > side else '')
            button.setFont(font)
            button.setGeometry(x, 0, span, side)
            button.show()
            x += span + 2
        else:
            self.more.hide()
            return
        for button in self.buttons[i:]:
            button.hide()
        self.more.setFont(font)
        self.more.setGeometry(x, 0, max(0, min(side, width - x)), side)
        self.more.show()
