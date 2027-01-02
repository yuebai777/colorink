"""Vector-painted icon button for the floating picker mode/module controls.

Replaces raw Unicode glyphs (``◉``, ``☉``, ``◩``, ``△``, etc.) which render
at inconsistent sizes with ClearType subpixel colour fringing and baseline
drift on Windows High-DPI displays.
"""

import math

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QIcon, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import QPushButton, QStyle, QStyleOptionButton
from ui.panels.transitions import PulseAnimator


def _parse_css_color(val: object, fallback: str = "#808080") -> QColor:
    if isinstance(val, QColor):
        return QColor(val) if val.isValid() else QColor(fallback)
    s = str(val or "").strip()
    c = QColor(s)
    if c.isValid():
        return c
    if s.startswith(("rgba(", "rgb(")) and s.endswith(")"):
        parts = [p.strip() for p in s[s.index("(") + 1 : -1].split(",")]
        if len(parts) >= 3:
            try:
                r, g, b = int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
                a = 255
                if len(parts) >= 4:
                    af = float(parts[3])
                    a = int(round(af * 255.0)) if af <= 1.0 else int(round(af))
                return QColor(r, g, b, max(0, min(255, a)))
            except ValueError:
                pass
    return QColor(fallback)


def _icon_alpha(fg: QColor, light_surface_alpha: int, dark_surface_alpha: int) -> int:
    """Choose stroke alpha so light-on-dark icons match text button crispness."""
    luma = 0.299 * fg.red() + 0.587 * fg.green() + 0.114 * fg.blue()
    return dark_surface_alpha if luma >= 128.0 else light_surface_alpha


class PickerIconButton(QPushButton):
    """A ``QPushButton`` that keeps its stylesheet chrome and ``text()``
    contract while painting a crisp, centred vector icon in ``paintEvent``."""

    def __init__(
        self,
        text: str = "",
        parent=None,
        *,
        icon_kind: str = "",
        circular: bool = False,
    ):
        super().__init__(text, parent)
        self._icon_kind = icon_kind
        self._circular = bool(circular)
        self._circle_theme: dict[str, QColor] | None = None
        self._pulse = PulseAnimator(self)
        if self._circular:
            self.setStyleSheet("QPushButton { background: transparent; border: none; }")

    @property
    def icon_kind(self) -> str:
        return self._icon_kind

    def set_icon_kind(self, kind: str) -> None:
        if self._icon_kind != kind:
            self._icon_kind = kind
            self.update()

    def trigger_pulse(
        self,
        color: QColor | str | None = None,
        *,
        duration_ms: int = 140,
    ) -> bool:
        """Flash a brief fading ring/outline around this button."""
        return self._pulse.trigger(color or "#f0ad4e", duration_ms=duration_ms)

    def _paint_pulse_overlay(self, painter: QPainter) -> None:
        if not self._pulse.active or self._pulse.strength <= 0.01:
            return
        s = self._pulse.strength
        c = QColor(self._pulse.color or "#f0ad4e")
        c.setAlpha(int(round(230 * s)))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(c, 1.5 + 1.5 * s))
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        if self._circular:
            side = min(rect.width(), rect.height())
            painter.drawEllipse(rect.center(), side / 2.0, side / 2.0)
        else:
            painter.drawRoundedRect(rect, 4.0, 4.0)
        painter.restore()

    def set_circle_theme(
        self,
        *,
        bg: str,
        bar_bg: str,
        fg: str,
        hover_fg: str,
        border: str,
        accent_border: str = "#5a94e2",
    ) -> None:
        """Apply theme palette colours for antialiased circular button painting."""
        self._circle_theme = {
            "bg": _parse_css_color(bg, "#f0f0f0"),
            "bar_bg": _parse_css_color(bar_bg, "#e5e5e5"),
            "fg": _parse_css_color(fg, "#444444"),
            "hover_fg": _parse_css_color(hover_fg, "#222222"),
            "border": _parse_css_color(border, "#b0b0b0"),
            "accent_border": _parse_css_color(accent_border, "#5a94e2"),
        }
        self.update()

    def paintEvent(self, event) -> None:
        if not self._icon_kind:
            super().paintEvent(event)
            return

        painter = QPainter(self)
        try:
            opt = QStyleOptionButton()
            self.initStyleOption(opt)
            if self._circular:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                fg = self._paint_circular_chrome(painter, opt)
                self._draw_vector_icon(painter, QRectF(self.rect()), fg)
                self._paint_pulse_overlay(painter)
                return

            fg = QColor(opt.palette.buttonText().color())
            if not fg.isValid() or fg.alpha() == 0:
                fg = QColor(45, 45, 45)

            # Draw the themed button background + border without the raw text.
            opt.text = ""
            opt.icon = QIcon()
            style = self.style()
            if style is not None:
                style.drawControl(
                    QStyle.ControlElement.CE_PushButton, opt, painter, self
                )

            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            self._draw_vector_icon(painter, QRectF(self.rect()), fg)
            self._paint_pulse_overlay(painter)
        finally:
            painter.end()

    def _paint_circular_chrome(self, p: QPainter, opt: QStyleOptionButton) -> QColor:
        """Paint an antialiased circular button background + ring border."""
        theme = self._circle_theme
        hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver) or self.underMouse()
        checked = self.isChecked()
        if theme is not None:
            fill = theme["bg"] if (hovered or checked) else theme["bar_bg"]
            border_col = theme["accent_border"] if (hovered or checked) else theme["border"]
            fg = theme["hover_fg"] if (hovered or checked) else theme["fg"]
        else:
            fill = QColor(opt.palette.button().color())
            border_col = QColor(opt.palette.mid().color())
            fg = QColor(opt.palette.buttonText().color())
            if not fg.isValid() or fg.alpha() == 0:
                fg = QColor(45, 45, 45)

        stroke_w = 1.5 if checked else 1.0
        side = float(min(self.width(), self.height()))
        inset = stroke_w / 2.0
        ox = (self.width() - side) / 2.0 + inset
        oy = (self.height() - side) / 2.0 + inset
        d = max(2.0, side - stroke_w)
        p.setBrush(QBrush(fill))
        p.setPen(QPen(border_col, stroke_w))
        p.drawEllipse(QRectF(ox, oy, d, d))
        return fg

    def _draw_vector_icon(self, p: QPainter, rect: QRectF, fg: QColor) -> None:
        cx = rect.center().x()
        cy = rect.center().y()
        side = min(rect.width(), rect.height())
        # Compact, understated icon geometry with hairline (~0.9px) strokes and
        # muted opacity so these utility buttons blend into the chrome.
        r = side * 0.23
        sw = max(0.85, side * 0.032)

        kind = self._icon_kind
        if kind == "menu":
            # No Unicode fallback font lookup just to measure a hamburger.
            p.setPen(QPen(fg, sw))
            for y in (cy - r, cy, cy + r):
                p.drawLine(QPointF(cx - r * 1.2, y), QPointF(cx + r * 1.2, y))
        elif kind.startswith("module:"):
            self._draw_module_icon(p, cx, cy, r, sw, fg, kind.split(":", 1)[1])
        elif kind == "mode:lab":
            self._draw_lab_mode_icon(p, cx, cy, r, sw, fg)
        elif kind == "mode:wheel":
            self._draw_wheel_mode_icon(p, cx, cy, r, sw, fg)
        elif kind == "lab:square":
            self._draw_lab_shape_icon(p, cx, cy, r, sw, fg, disc=False)
        elif kind == "lab:disc":
            self._draw_lab_shape_icon(p, cx, cy, r, sw, fg, disc=True)
        elif kind == "lock:sv":
            self._draw_sv_lock_icon(p, cx, cy, r, sw, fg)

    def _draw_module_icon(
        self,
        p: QPainter,
        cx: float,
        cy: float,
        r: float,
        sw: float,
        fg: QColor,
        module: str,
    ) -> None:
        """Draw outer hue ring + inner slice shape for the active wheel module."""
        ring_color = QColor(fg)
        ring_color.setAlpha(_icon_alpha(fg, 115, 155))
        p.setPen(QPen(ring_color, sw))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), r, r)

        stroke_color = QColor(fg)
        stroke_color.setAlpha(_icon_alpha(fg, 135, 185))
        inner_pen = QPen(
            stroke_color,
            max(0.8, sw * 0.90),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        fill_whisper = QColor(fg)
        fill_whisper.setAlpha(20)

        if module == "hsv":
            # Inscribed HSV square inside the hue ring
            half = r * 0.50
            sq = QRectF(cx - half, cy - half, half * 2.0, half * 2.0)
            p.setPen(inner_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(sq, 0.6, 0.6)

        elif module == "vhsv":
            # Inscribed VHSV square with subtle diagonal perceptual split
            half = r * 0.50
            sq = QRectF(cx - half, cy - half, half * 2.0, half * 2.0)
            tri = QPolygonF([
                QPointF(sq.left(), sq.bottom()),
                QPointF(sq.right(), sq.top()),
                QPointF(sq.right(), sq.bottom()),
            ])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill_whisper)
            p.drawPolygon(tri)
            p.setPen(inner_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(sq, 0.6, 0.6)
            p.drawLine(
                QPointF(sq.left() + 0.3, sq.bottom() - 0.3),
                QPointF(sq.right() - 0.3, sq.top() + 0.3),
            )

        elif module == "hls":
            # Inscribed equilateral triangle pointing right (matches HLS slice)
            tr = r * 0.65
            pts = QPolygonF([
                QPointF(cx + tr, cy),
                QPointF(cx - tr * 0.5, cy - tr * 0.866),
                QPointF(cx - tr * 0.5, cy + tr * 0.866),
            ])
            p.setPen(inner_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(pts)

        elif module == "rgb":
            # Isometric RGB colour cube inside the hue ring
            cr = r * 0.63
            pts = [
                QPointF(cx + cr * math.cos(math.radians(-90 + 60 * i)),
                        cy + cr * math.sin(math.radians(-90 + 60 * i)))
                for i in range(6)
            ]
            p.setPen(inner_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(QPolygonF(pts))
            inner_y_pen = QPen(stroke_color, max(0.8, sw * 0.82), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(inner_y_pen)
            p.drawLine(QPointF(cx, cy), pts[1])
            p.drawLine(QPointF(cx, cy), pts[3])
            p.drawLine(QPointF(cx, cy), pts[5])

        elif module == "lch":
            # Inscribed diamond / rhombus with subtle centre point
            dr = r * 0.63
            diamond = QPolygonF([
                QPointF(cx, cy - dr),
                QPointF(cx + dr, cy),
                QPointF(cx, cy + dr),
                QPointF(cx - dr, cy),
            ])
            p.setPen(inner_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(diamond)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(stroke_color)
            p.drawEllipse(QPointF(cx, cy), max(0.85, sw * 0.75), max(0.85, sw * 0.75))

    def _draw_lab_mode_icon(
        self,
        p: QPainter,
        cx: float,
        cy: float,
        r: float,
        sw: float,
        fg: QColor,
    ) -> None:
        """Icon for switching to the LAB view: 2D a*b* plane + separated L* bar."""
        h = r * 1.56
        plane_w = h
        gap = r * 0.34
        bar_w = max(1.5, r * 0.30)
        total_w = plane_w + gap + bar_w
        left = cx - total_w * 0.5
        top = cy - h * 0.5
        bar_x = left + plane_w + gap

        stroke_color = QColor(fg)
        stroke_color.setAlpha(_icon_alpha(fg, 135, 185))
        plane_rect = QRectF(left, top, plane_w, h)
        p.setPen(QPen(stroke_color, sw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(plane_rect, 1.0, 1.0)

        # Subtle a*/b* centre crosshair inside the plane
        axis_color = QColor(fg)
        axis_color.setAlpha(_icon_alpha(fg, 85, 115))
        p.setPen(QPen(axis_color, max(0.75, sw * 0.78), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        pcx = plane_rect.center().x()
        pcy = plane_rect.center().y()
        pad = plane_w * 0.25
        p.drawLine(QPointF(plane_rect.left() + pad, pcy), QPointF(plane_rect.right() - pad, pcy))
        p.drawLine(QPointF(pcx, plane_rect.top() + pad), QPointF(pcx, plane_rect.bottom() - pad))

        # Thin vertical L* lightness bar on the right
        bar_rect = QRectF(bar_x, top, bar_w, h)
        p.setPen(QPen(stroke_color, max(0.8, sw * 0.90)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(bar_rect, bar_w * 0.45, bar_w * 0.45)

    def _draw_wheel_mode_icon(
        self,
        p: QPainter,
        cx: float,
        cy: float,
        r: float,
        sw: float,
        fg: QColor,
    ) -> None:
        """Icon for switching back to the Colour Wheel view: hue ring + inner
        triangle + small hue indicator dot on the ring."""
        ring_color = QColor(fg)
        ring_color.setAlpha(_icon_alpha(fg, 115, 155))
        p.setPen(QPen(ring_color, sw))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), r, r)

        stroke_color = QColor(fg)
        stroke_color.setAlpha(_icon_alpha(fg, 135, 185))
        # Small hue indicator dot sitting on the ring at -45 deg
        ang = math.radians(-45.0)
        hx = cx + r * math.cos(ang)
        hy = cy + r * math.sin(ang)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(stroke_color)
        p.drawEllipse(QPointF(hx, hy), sw * 1.0, sw * 1.0)

        # Inner triangle representing the colour wheel slice
        tr = r * 0.56
        pts = QPolygonF([
            QPointF(cx + tr, cy),
            QPointF(cx - tr * 0.5, cy - tr * 0.866),
            QPointF(cx - tr * 0.5, cy + tr * 0.866),
        ])
        p.setPen(QPen(stroke_color, max(0.8, sw * 0.90), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(pts)

    def _draw_lab_shape_icon(
        self,
        p: QPainter,
        cx: float,
        cy: float,
        r: float,
        sw: float,
        fg: QColor,
        *,
        disc: bool,
    ) -> None:
        """Icon for the LAB plane shape toggle (square vs circulant disc)."""
        stroke_color = QColor(fg)
        stroke_color.setAlpha(_icon_alpha(fg, 135, 185))
        p.setPen(QPen(stroke_color, sw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if disc:
            p.drawEllipse(QPointF(cx, cy), r * 0.90, r * 0.90)
        else:
            half = r * 0.82
            p.drawRoundedRect(QRectF(cx - half, cy - half, half * 2.0, half * 2.0), 1.0, 1.0)

        axis_color = QColor(fg)
        axis_color.setAlpha(_icon_alpha(fg, 85, 115))
        p.setPen(QPen(axis_color, max(0.8, sw * 0.78), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        span = r * 0.40
        p.drawLine(QPointF(cx - span, cy), QPointF(cx + span, cy))
        p.drawLine(QPointF(cx, cy - span), QPointF(cx, cy + span))

    def _draw_sv_lock_icon(
        self,
        p: QPainter,
        cx: float,
        cy: float,
        r: float,
        sw: float,
        fg: QColor,
    ) -> None:
        """Draw a Coolorus-style sun icon for Saturation + Lightness/Value lock."""
        active = self.isChecked()
        if active:
            sun_color = QColor("#e89b24")
            stroke_w = max(1.0, sw * 1.12)
            core_r = r * 0.48
        else:
            sun_color = QColor(fg)
            sun_color.setAlpha(_icon_alpha(fg, 145, 190))
            stroke_w = max(0.85, sw * 0.95)
            core_r = r * 0.44

        ray_inner = r * 0.72
        ray_outer = r * 1.12

        p.setPen(QPen(
            sun_color,
            stroke_w,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        ))
        if active:
            fill = QColor(sun_color)
            fill.setAlpha(210)
            p.setBrush(fill)
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), core_r, core_r)

        p.setBrush(Qt.BrushStyle.NoBrush)
        for i in range(8):
            ang = math.radians(i * 45.0)
            ca, sa = math.cos(ang), math.sin(ang)
            p.drawLine(
                QPointF(cx + ray_inner * ca, cy + ray_inner * sa),
                QPointF(cx + ray_outer * ca, cy + ray_outer * sa),
            )
