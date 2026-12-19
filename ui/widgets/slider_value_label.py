"""Compact numeric slider labels with an expanding, non-activating stepper."""

import sys

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen, QPolygonF, QRegion
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

from ui.widgets.gradient_slider import step_slider


class SliderValueLabel(QLabel):
    """Keep the row fixed while the hovered readout grows past the panel edge."""

    def __init__(self, slider, parent=None):
        super().__init__("0", parent)
        self.slider = slider
        self.setIndent(0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._stepper = None
        self._ink = self.palette().windowText().color()
        self._fill = self.palette().window().color()
        self._border = self.palette().mid().color()
        self._radius = 3
        self._stepper_style = "default"

    def set_stepper_style(self, ink, fill, border, radius, style="default"):
        self._ink = QColor(ink)
        self._fill = QColor(fill)
        self._border = QColor(border)
        self._radius = radius
        self._stepper_style = style
        if self._stepper is not None:
            self._stepper.hide()

    def enterEvent(self, event):
        super().enterEvent(event)
        if not self.isVisible() or QApplication.activePopupWidget() is not None:
            return
        if self.slider.isSliderDown():
            return
        if self._stepper is None:
            self._stepper = _ValueStepper(self)
        self._stepper.expand(event.position().y())

    def setText(self, text):
        super().setText(text)
        # Colour synchronisation can update the label with slider signals blocked.
        if self._stepper is not None and self._stepper.isVisible():
            self._stepper.update()

    def hideEvent(self, event):
        if self._stepper is not None:
            self._stepper.hide()
        super().hideEvent(event)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        if self._stepper is not None and self._stepper.isVisible():
            y = self._stepper.mapFromGlobal(event.globalPosition()).y()
            self._step(self._stepper.is_upper(y))
        else:
            self._step(event.position().y() < self.height() / 2)
        event.accept()

    def _step(self, upper):
        step_slider(self.slider, 1 if upper else -1)


class _ValueStepper(QWidget):
    """One continuous hover target for both the original number and its arrows."""

    def __init__(self, label):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        super().__init__(label, flags)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._arrow_width = 14
        self._box = QRect()
        self._left = False
        self._upper = False
        # Some platforms skip Leave when crossing back to the owner window.
        # Only check the cursor while this small tool is actually on screen.
        self._hover_timer = QTimer(self)
        self._hover_timer.timeout.connect(self._hide_if_outside)

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32" and eventType == b"windows_generic_MSG":
            try:
                import ctypes.wintypes
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == 0x0021:  # WM_MOUSEACTIVATE
                    return True, 3  # MA_NOACTIVATE
            except Exception:
                pass
        return False, 0

    def expand(self, y):
        from ui.panels.floating import apply_no_activate

        label = self.parentWidget()
        origin = label.mapToGlobal(QPoint())
        bounds = QRect(origin, label.size())
        unit = getattr(label, "unit_label", None)
        if unit is not None and unit.isVisible() and unit.text():
            bounds = bounds.united(QRect(unit.mapToGlobal(QPoint()), unit.size()))
        screen = QApplication.screenAt(bounds.center()) or label.screen()
        available = screen.availableGeometry()
        if label._stepper_style in ("csp", "sai"):
            # Centre the popup on the digits, excluding the idle label's
            # extra bottom padding for the slider pointer.
            margins = label.contentsMargins()
            offset = (margins.bottom() - margins.top()) // 2
            bounds.moveTop(max(available.top(), bounds.top() - offset))
        width_factor = 1.0 if label._stepper_style == "csp" else .8
        self._arrow_width = max(14, round(bounds.height() * width_factor))
        self._left = bounds.right() + self._arrow_width > available.right()
        x = bounds.left() - self._arrow_width if self._left else bounds.right() + 1
        arrows = QRect(x, bounds.top(), self._arrow_width, bounds.height())
        bounds = bounds.united(arrows)

        # Grow only the arrow column's hit area, leaving neighbouring rows free.
        # Round the quarter-height padding to 4 px so the artwork stays on
        # whole device pixels at 125%, 150% and 175% display scaling.
        pad = max(4, 4 * round(bounds.height() / 16))
        hit = arrows.adjusted(-pad if self._left else 0, -pad, 0 if self._left else pad, pad)
        hit = hit.intersected(available)
        window = bounds.united(hit)
        self._box = bounds.translated(-window.topLeft())
        self.setGeometry(window)
        self.setMask(QRegion(self._box) | QRegion(hit.translated(-window.topLeft())))
        self._upper = self.is_upper(origin.y() + y - window.y())
        label.window().installEventFilter(self)
        self.show()
        apply_no_activate(self, True)
        self._hover_timer.start(60)
        self.update()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Hide, QEvent.Type.Move, QEvent.Type.Resize):
            self.hide()
        return False

    def hideEvent(self, event):
        self._hover_timer.stop()
        self.parentWidget().window().removeEventFilter(self)
        super().hideEvent(event)

    def _hide_if_outside(self):
        pos = QCursor.pos()
        if not self.mask().contains(self.mapFromGlobal(pos)) and not self._over_label(pos):
            self.hide()

    def _over_label(self, pos):
        label = self.parentWidget()
        return label.rect().contains(label.mapFromGlobal(pos))

    def is_upper(self, y):
        return y < self._box.y() + self._box.height() / 2

    def enterEvent(self, event):
        self._upper = self.is_upper(event.position().y())
        self.update()

    def leaveEvent(self, event):
        # Moving over the bottom padding must not close and reopen the tool.
        if not self._over_label(QCursor.pos()):
            self.hide()

    def mouseMoveEvent(self, event):
        upper = self.is_upper(event.position().y())
        if upper != self._upper:
            self._upper = upper
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.parentWidget()._step(self.is_upper(event.position().y()))
            event.accept()
        else:
            super().mousePressEvent(event)

    def paintEvent(self, event):
        label = self.parentWidget()
        p = QPainter(self)
        # Windows passes clicks through fully transparent layered-window pixels.
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        p.translate(self._box.topLeft())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        style = label._stepper_style
        w, h = self._arrow_width, self._box.height()
        x = 0 if self._left else self._box.width() - w
        dx = w if self._left else 0
        themed = style in ("csp", "sai")
        stroke = 1 / self.devicePixelRatioF() if themed else 1
        radius = 0 if style == "csp" else label._radius
        box = QPainterPath()
        inset = stroke / 2
        box.addRoundedRect(QRectF(0, 0, self._box.width(), h).adjusted(inset, inset, -inset, -inset),
                           radius, radius)
        p.fillPath(box, label._fill)
        p.setPen(QPen(label._border, stroke))
        p.drawPath(box)

        p.setPen(label._ink)
        p.setFont(label.font())
        if themed:
            p.drawText(QRect(dx, 0, label.width(), h), Qt.AlignmentFlag.AlignCenter, label.text())
        else:
            p.drawText(label.contentsRect().translated(dx, 0), label.alignment(), label.text())
        unit = getattr(label, "unit_label", None)
        if unit is not None and unit.isVisible() and unit.text():
            p.setFont(unit.font())
            unit_pos = self.mapFromGlobal(unit.mapToGlobal(QPoint())) - self._box.topLeft()
            p.drawText(QRect(unit_pos, unit.size()),
                       Qt.AlignmentFlag.AlignCenter, unit.text())

        p.setClipPath(box)
        if style == "sai":
            self._paint_sai_buttons(p, label, x, w, h, stroke)
        else:
            self._paint_chevrons(p, label, x, w, h, style == "csp")
        p.end()

    def _paint_chevrons(self, p, label, x, w, h, csp):
        tint = QColor(label._ink)
        tint.setAlpha(16 if csp else 22)
        p.fillRect(QRectF(x, 0 if self._upper else h / 2, w, h / 2), tint)
        if not csp:
            p.setPen(QPen(label._border, 1))
            divider = w if self._left else x
            p.drawLine(divider, 0, divider, h)
        size = min(w * .25, h * .24) if csp else min(w * .23, h * .17)
        cx = x + w / 2
        active_alpha, idle_alpha = (225, 155) if csp else (200, 110)
        weight = .26 if csp else .4
        for upper in (True, False):
            ink = QColor(label._ink)
            ink.setAlpha(active_alpha if upper == self._upper else idle_alpha)
            pen = QPen(ink, max(1.0, size * weight))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            cy = h * (.26 if upper else .74)
            dy = size * (.45 if upper else -.45)
            p.drawPolyline(QPolygonF([
                QPointF(cx - size, cy + dy),
                QPointF(cx, cy - dy),
                QPointF(cx + size, cy + dy),
            ]))

    def _paint_sai_buttons(self, p, label, x, w, h, stroke):
        # SAI uses two separate keys with filled triangle glyphs.
        pad = max(stroke, h * .06)
        radius = h * .075
        for upper in (True, False):
            active = upper == self._upper
            y = 0 if upper else h / 2
            key = QRectF(x + pad, y + pad / 2, w - 2 * pad, h / 2 - pad)
            key.adjust(0, pad / 2 if upper else 0, 0, 0 if upper else -pad / 2)
            fill = QColor(label._ink)
            fill.setAlpha(125 if active else 88)
            rim = QColor(label._ink)
            rim.setAlpha(100)
            p.setPen(QPen(rim, stroke))
            p.setBrush(fill)
            p.drawRoundedRect(key, radius, radius)
            cx, cy = key.center().x(), key.center().y()
            size = min(key.width() * .19, key.height() * .34)
            dy = size * (.62 if upper else -.62)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(label._fill)
            p.drawPolygon(QPolygonF([
                QPointF(cx - size, cy + dy), QPointF(cx, cy - dy),
                QPointF(cx + size, cy + dy),
            ]))
