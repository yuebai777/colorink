"""Self-contained, non-interactive paintings for the first-run guide."""

from __future__ import annotations

import sys
from math import cos, pi, radians, sin
from pathlib import Path
from time import monotonic

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)
from PyQt6.QtWidgets import QWidget

_ICONS = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "icons"
_PERIOD = 5.0
_ACCENT = "#3784ee"
_WHITE = "#ffffff"
_INK = "#192338"
_CORAL = "#f58255"
_SWATCHES = ("#f9c076", _CORAL, "#cd5766", "#9571ba", "#384875", "#248baa", "#5bc4b5")


def _ease(t, start, end):
    x = max(0.0, min(1.0, (t - start) / (end - start)))
    return x * x * (3 - 2 * x)


def _pulse(t, start, stop, duration=0.06):
    return _ease(t, start, start + duration) - _ease(t, stop, stop + duration)


def _gradient(x1, y1, x2, y2, *colours):
    gradient = QLinearGradient(x1, y1, x2, y2)
    for i, colour in enumerate(colours):
        gradient.setColorAt(i / (len(colours) - 1), QColor(colour))
    return QBrush(gradient)


def _pen(colour, width):
    return QPen(QColor(colour), width, Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _style(p, fill, outline, width):
    p.setPen(_pen(outline, width) if outline else Qt.PenStyle.NoPen)
    p.setBrush(Qt.BrushStyle.NoBrush if fill is None else
               fill if isinstance(fill, QBrush) else QColor(fill))


def _box(p, x, y, w, h, radius, fill, outline=None, width=1):
    _style(p, fill, outline, width)
    p.drawRoundedRect(QRectF(x, y, w, h), radius, radius)


def _disc(p, x, y, radius, fill, outline=None, width=1):
    _style(p, fill, outline, width)
    p.drawEllipse(QPointF(x, y), radius, radius)


def _line(p, x1, y1, x2, y2, colour, width=1.4):
    p.setPen(_pen(colour, width))
    p.drawLine(QPointF(x1, y1), QPointF(x2, y2))


def _polygon(p, points, fill, outline=None, width=1):
    _style(p, fill, outline, width)
    p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in points]))


def _card(p, x, y, w, h, surface, radius=10):
    for spread, opacity in ((9, 9), (6, 13), (4, 17), (2, 25), (1, 36)):
        _box(p, x - spread, y - spread * .4 + 2, w + 2 * spread,
             h + spread * 1.8, radius + spread, QColor(8, 15, 35, opacity))
    _box(p, x, y, w, h, radius, surface, "#50ffffff")


def _cursor(p, x, y, pulse=0.0, *, stylus=False):
    """The painted pointer and pen both have their hot spot at (x, y)."""
    p.save()
    p.translate(x, y)
    if 0 < pulse < 1:
        radius = 7 + 19 * pulse
        _disc(p, 0, 0, radius, QColor(65, 152, 255, int(100 * (1 - pulse))),
              QColor(255, 255, 255, int(255 * (1 - pulse))), 2)
    if stylus:
        p.rotate(-49)
        _line(p, 4, 2, 51, 2, "#4510192c", 10)
        _polygon(p, [(0, 0), (12, -5), (12, 5)], "#dfe6f0", _INK, 1.3)
        _line(p, 0, 0, 4, 0, _INK, 2.2)
        barrel = _gradient(0, -5, 0, 5, "#42516b", _INK, "#0d1220")
        _box(p, 11, -5, 48, 10, 4, barrel, _WHITE, 1.3)
        _line(p, 23, -1, 33, -1, "#a9b6cb", 2)
        _line(p, 50, -4, 50, 4, "#78c6ff", 2)
    else:
        arrow = [(0, 0), (4, 22), (9, 16), (14, 24), (18, 22), (13, 14), (21, 13)]
        _polygon(p, arrow, _INK, _WHITE, 2.4)
    p.restore()


def _wheel(p, colour):
    """HSV wheel with a square slice and matching hue and saturation handles."""
    hue = max(0, colour.hsvHue())
    tint = QColor.fromHsv(hue, 255, 255)
    spectrum = QConicalGradient(0, -10, 150)
    rainbow = QLinearGradient(-48, 51, 48, 51)
    for i in range(7):
        spectrum.setColorAt(i / 6, QColor.fromHsv(-i * 60 % 360, 255, 255))
        rainbow.setColorAt(i / 6, QColor.fromHsv(i * 60 % 360, 255, 255))
    p.setPen(QPen(QBrush(spectrum), 10))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(0, -10), 42, 42)
    _box(p, -24, -34, 48, 48, 1, _gradient(-24, 0, 24, 0, _WHITE, tint))
    _box(p, -24, -34, 48, 48, 1, _gradient(0, -34, 0, 14, "#00000000", "#000000"))
    angle = radians(hue - 150)
    saturation, value = colour.hsvSaturationF(), colour.valueF()
    for x, y, r in ((42 * cos(angle), -10 + 42 * sin(angle), 4.6),
                    (48 * saturation - 24, 14 - 48 * value, 3.3)):
        _disc(p, x, y, r, None, "#b8000000", 3)
        _disc(p, x, y, r, None, _WHITE, 1.5)
    _disc(p, -43, -52, 5, _WHITE, "#40000000")
    _disc(p, -48, -46, 6.5, colour, _WHITE, 1.4)
    _disc(p, -48, -46, 7.6, None, _ACCENT, 1.1)
    for y, ramp, pos in ((47, QBrush(rainbow), hue / 360),
                         (56, _gradient(-48, 0, 48, 0, _WHITE, tint), saturation),
                         (65, _gradient(-48, 0, 48, 0, "#090d16",
                                        QColor.fromHsvF(hue / 360, saturation, 1)), value)):
        _box(p, -48, y - 2.7, 96, 5.4, 1.5, ramp)
        _box(p, 96 * pos - 50, y - 4.2, 4, 8.4, 1, _WHITE, "#95081021", .9)
    for i, swatch in enumerate(_SWATCHES):
        _box(p, -48 + 14 * i, 74, 12, 10, 1.8, swatch)


class DemoPreview(QWidget):
    """A single timer drives the currently visible lesson. No global input."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._key = "startup"
        self._epoch = monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.update)
        self._photo = QImage(str(_ICONS / "onboarding-landscape.png"))
        if self._photo.isNull():
            self._photo = QImage(350, 275, QImage.Format.Format_RGB32)
            self._photo.fill(QColor("#9accea"))
        self._gray = self._photo.convertToFormat(QImage.Format.Format_Grayscale8)
        self._icon = QIcon(str(_ICONS / "icon.ico")).pixmap(64, 64).toImage()
        self.set_dark(False)

    def sizeHint(self) -> QSize:
        return QSize(350, 275)

    def set_demo(self, key: str) -> None:
        self._key = key
        self._epoch = monotonic()
        self.update()

    def set_dark(self, dark: bool) -> None:
        self._surface = "#232936" if dark else "#f8fafc"
        self._raised = "#343e50" if dark else "#e7ecf4"
        self._ink = "#e0e7f4" if dark else "#42516b"
        self._muted = "#73839a" if dark else "#adbbce"
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._epoch = monotonic()
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        t = ((monotonic() - self._epoch) % _PERIOD) / _PERIOD
        scale = min(self.width() / 350, self.height() / 275)
        if scale <= 0:
            return
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing |
                             QPainter.RenderHint.SmoothPixmapTransform)
            # Cover the widget with the photo while keeping all controls in
            # the central 350 × 275 area, including at nonstandard aspect ratios.
            p.translate(self.width() / 2, self.height() / 2)
            p.scale(scale, scale)
            p.translate(-175, -137.5)
            frame = QRectF(0, 0, self.width() / scale, self.height() / scale)
            frame.moveCenter(QPointF(175, 137.5))
            clip = QPainterPath()
            clip.addRoundedRect(frame, 14, 14)
            p.setClipPath(clip)
            ratio = min(self._photo.width() / frame.width(), self._photo.height() / frame.height())
            source = QRectF(0, 0, frame.width() * ratio, frame.height() * ratio)
            source.moveCenter(QPointF(self._photo.width() / 2, self._photo.height() / 2))
            p.drawImage(frame, self._photo, source)
            if self._key == "grayscale":
                self._grayscale(p, t, frame, source)
            elif self._key == "region":
                self._region_grayscale(p, t, frame, source)
            elif self._key == "pick":
                self._pick(p, t, ratio)
            elif self._key == "tray":
                self._tray(p, t, frame)
            else:
                self._scene(p, t)

    def _panel(self, p, x, y, visible=1.0, *, colour=None, scale=1.0):
        if visible <= 0:
            return
        p.save()
        p.translate(x, y)
        zoom = scale * (.76 + .24 * visible)
        p.scale(zoom, zoom)
        p.setOpacity(visible)
        _card(p, -58, -94, 116, 188, self._surface)
        _line(p, -58, -70, 58, -70, self._raised, 1)
        settings = self._key == "settings"
        if settings:
            _box(p, -56, -91, 18, 18, 4, _ACCENT)
        for dy in (-3, 0, 3):
            _line(p, -51, -82 + dy, -43, -82 + dy, _WHITE if settings else self._ink)
        # The workspace button is the second item, beside the hamburger.
        edit = self._key == "workspace"
        if edit:
            _box(p, -39, -91, 19, 18, 4, _ACCENT)
        fg = _WHITE if edit else self._ink
        _box(p, -36, -85, 9, 9, 1, None, fg, 1.4)
        _box(p, -32, -88, 9, 9, 1, _ACCENT if edit else self._surface, fg, 1.4)
        _line(p, -31, -85.5, -24, -85.5, fg, 1)
        _line(p, 27, -81, 34, -81, self._ink)
        _line(p, 43, -85, 49, -79, self._ink)
        _line(p, 49, -85, 43, -79, self._ink)
        _wheel(p, colour or QColor(_CORAL))
        p.restore()

    def _grayscale(self, p, t, frame, source):
        reveal = _pulse(t, .12, .63, .26)
        if reveal <= 0:
            return
        x = frame.left() + frame.width() * reveal
        p.save()
        p.setClipRect(QRectF(frame.left(), frame.top(), frame.width() * reveal,
                             frame.height()), Qt.ClipOperation.IntersectClip)
        p.drawImage(frame, self._gray, source)
        p.restore()
        if .02 < reveal < .98:
            _line(p, x, frame.top(), x, frame.bottom(), _WHITE, 2)
            _disc(p, x, 137.5, 12, _WHITE, "#26000000")
            for dx in (-1, 1):
                for dy in (-1, 1):
                    _line(p, x + 6 * dx, 137.5, x + 3 * dx, 137.5 + dy * 3, _INK)

    def _region_grayscale(self, p, t, frame, source):
        # Use the original crop for both selections so the landscape never shifts.
        if t <= .02 or t >= .98:
            return
        p.save()
        p.setOpacity(_pulse(t, .02, .90, .08))
        first = _ease(t, .10, .32)
        second = _ease(t, .48, .66)
        for x, y, w, h, progress in ((31, 48, 150, 147, first), (215, 105, 103, 112, second)):
            if not progress:
                continue
            rect = QRectF(x, y, w * progress, h * progress)
            p.save()
            p.setClipRect(rect, Qt.ClipOperation.IntersectClip)
            p.drawImage(frame, self._gray, source)
            p.restore()
            _box(p, x, y, rect.width(), rect.height(), 0, None, "#77091831", 4)
            _box(p, x, y, rect.width(), rect.height(), 0, None, "#79cbff", 2)
            for corner in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
                _box(p, corner.x() - 3, corner.y() - 3, 6, 6, 1, _WHITE, _ACCENT)

        travel = _ease(t, .35, .46)
        x = 31 + 150 * first + 34 * travel + 103 * second
        y = 48 + 147 * first - 90 * travel + 112 * second
        _cursor(p, x, y, _ease(t, .06, .15) if t < .4 else _ease(t, .44, .53))
        p.restore()

    def _pick(self, p, t, ratio):
        # Magnify actual pixels of the same cropped picture under the lens.
        u = _pulse(t, .05, .52, .37)
        x, y = 83 + 54 * u, 82 + 113 * u
        sx = round(self._photo.width() / 2 + (x - 175) * ratio)
        sy = round(self._photo.height() / 2 + (y - 137.5) * ratio)
        colour = self._photo.pixelColor(sx, sy)
        self._panel(p, 264, 137.5, colour=colour)
        p.save()
        p.translate(x, y)
        _disc(p, 0, 3, 57, "#40101a2c")
        _disc(p, 0, 0, 55, self._surface)
        lens = QPainterPath()
        lens.addEllipse(QPointF(), 49, 49)
        p.setClipPath(lens, Qt.ClipOperation.IntersectClip)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        p.drawImage(QRectF(-52, -52, 104, 104), self._photo,
                    QRectF(sx - 6, sy - 6, 13, 13))
        for i in range(-44, 45, 8):
            _line(p, i, -50, i, 50, "#45ffffff", .7)
            _line(p, -50, i, 50, i, "#45ffffff", .7)
        _box(p, -5, -5, 10, 10, 0, None, _INK, 2)
        _box(p, -4, -4, 8, 8, 0, None, _WHITE, 1.5)
        p.restore()
        _disc(p, x + 38, y + 38, 16, colour, self._surface, 4)

    def _popup(self, p, t):
        # This illustrates a normally hidden panel: summon at the pen tip,
        # choose a colour, then dismiss by pressing outside the panel.
        show = _pulse(t, .12, .73)
        select = _pulse(t, .26, .73, .17)
        leave = _pulse(t, .54, .83, .15)
        x = 175 + 16 * select * (1 - leave) - 92 * leave
        y = 137.5 - 27 * select * (1 - leave) + 47 * leave
        colour = QColor.fromHsvF(.055, .5 + select / 3, .29 + .56 * select)
        self._panel(p, 175, 137.5, show, colour=colour)
        click = _ease(t, .1, .19) if t < .5 else _ease(t, .72, .82)
        _cursor(p, x, y, click, stylus=True)

    def _title_buttons(self, p, t):
        settings = self._key == "settings"
        open_editor = 0 if settings else _pulse(t, .27, .78, .1)
        approach = _pulse(t, .04, .84, .15)
        cx = 205 - 88 * open_editor
        self._panel(p, cx, 137.5, scale=1.18)
        if open_editor > 0:
            p.save()
            p.setOpacity(open_editor)
            p.translate(cx + 77, 27)
            _card(p, 0, 0, 119, 221, self._surface)
            for j in range(4):
                _box(p, 9 + 26 * j, 9, 22, 14, 3, _ACCENT if j == 0 else self._raised)
            for j in range(5):
                y = 43 + 37 * j
                _box(p, 7, y - 14, 105, 28, 5, self._raised)
                if j == 0:
                    _disc(p, 23, y, 9, _CORAL, self._surface, 2)
                    _disc(p, 26, y + 2, 6, "#80cec8")
                else:
                    for row in range(3):
                        _box(p, 14, y - 8 + row * 6, 20, 4, 1,
                             _gradient(14, 0, 34, 0, _SWATCHES[j], _SWATCHES[row + 3]))
                _line(p, 43, y, 64 + (j % 3) * 6, y, self._muted, 3.5)
                _disc(p, 97, y, 7, _ACCENT if j != 3 else self._muted)
                if j != 3:
                    _line(p, 94, y, 96, y + 2, _WHITE)
                    _line(p, 96, y + 2, 100, y - 2, _WHITE)
            p.restore()
        x, y = cx - (55.5 if settings else 35), 41
        _disc(p, x, y, 15, None, _WHITE, 3)
        _disc(p, x, y, 17, None, _ACCENT, 2)
        _cursor(p, x + 4 - 50 * (1 - approach), y + 5 + 65 * (1 - approach),
                _ease(t, .24, .36) if t < .5 else _ease(t, .75, .87))

    def _scene(self, p, t):
        if self._key == "popup":
            self._popup(p, t)
        elif self._key in ("workspace", "settings"):
            self._title_buttons(p, t)
        elif self._key in ("follow", "move", "hide"):
            self._relocate(p, t)
        elif self._key in ("menu", "foreground"):
            self._switch(p, t)
        else:
            self._draw(p, t)

    def _relocate(self, p, t):
        if self._key == "hide":
            absent = _pulse(t, .2, .67)
            self._panel(p, 262, 137.5, 1 - absent)
            _cursor(p, 115 + 123 * _pulse(t, .28, .68, .18), 166, stylus=True)
            return

        # 'Move' acts immediately on a visible window. With 'follow' it
        # stays hidden until explicitly shown at the new cursor location.
        half = (2 * t) % 1
        start, end = (260, 90) if t < .5 else (90, 260)
        follow = self._key == "follow"
        travel = _ease(half, .17, .57)
        jump = _ease(half, .64, .75)
        visible = 1 - _pulse(half, .05, .66, .11) if follow else 1
        self._panel(p, start + (end - start) * jump, 137.5, visible)
        _cursor(p, start + (end - start) * travel, 137.5 + 25 * sin(travel * pi),
                _ease(half, .61, .85), stylus=True)

    def _switch(self, p, t):
        front = _pulse(t, .25, .72, .07)
        menu = self._key == "menu"
        self._panel(p, 255, 145, 1 - front)
        # The foreground window is either the host application's menu or
        # a different application with its own tab and address bar.
        if menu:
            _card(p, 16, 11, 318, 23, self._surface, 6)
            for i in range(6):
                x = 29 + i * 43
                if i == 4 and front > 0:
                    _box(p, x - 6, 15, 39, 15, 4, self._raised)
                _line(p, x, 22.5, x + 25, 22.5, self._muted, 4)
        p.save()
        p.setOpacity(front)
        if menu:
            self._menu(p, 193, 36, selected=2)
        else:
            p.translate(0, 32 * (1 - front))
            _card(p, 49, 43, 277, 192, self._surface)
            for dy in (-4, 4):
                _line(p, 62, 58, 66, 58 + dy, self._ink)
                _line(p, 82, 58, 78, 58 + dy, self._muted)
            _box(p, 95, 51, 199, 14, 7, self._raised)
            _disc(p, 104, 58, 3, None, self._muted)
            for x in (305, 309, 313):
                _disc(p, x, 58, 1.2, self._ink)
            _box(p, 60, 75, 255, 101, 6, _gradient(61, 75, 314, 144, "#72b7f8", "#aa86ec"))
            _box(p, 105, 115, 165, 22, 11, _WHITE)
            _disc(p, 118, 125, 4, None, "#62789b")
            _line(p, 121, 128, 124, 131, "#62789b")
            for i, colour in enumerate((_ACCENT, _CORAL, "#61bc99", "#ad82ec")):
                x = 107 + i * 54
                _disc(p, x, 198, 11, colour)
                _line(p, x - 12, 219, x + 12, 219, self._muted, 3)
        p.restore()
        if menu:
            u = _pulse(t, .04, .76, .16)
            v = _pulse(t, .34, .55, .15)
            _cursor(p, 110 + 101 * u + 40 * v, 138 - 116 * u + 83 * v,
                    _ease(t, .23, .34))
        else:
            u = _pulse(t, .15, .54, .16)
            _cursor(p, 30 + 91 * u, 166 - 14 * u, _ease(t, .68, .8))

    def _menu(self, p, x, y, selected):
        _card(p, x, y, 140, 139, self._surface, 6)
        for i in range(5):
            cy = y + 17 + 26 * i
            if i == selected:
                _box(p, x + 5, cy - 11, 130, 22, 4, self._raised)
                _line(p, x + 13, cy, x + 16, cy + 3, _ACCENT, 2)
                _line(p, x + 16, cy + 3, x + 21, cy - 3, _ACCENT, 2)
            _line(p, x + 31, cy, x + 66 + i % 3 * 8, cy, self._muted, 4)
            _line(p, x + 108, cy, x + 124, cy, self._muted, 3)

    def _draw(self, p, t):
        # For startup, the painting app opens first and Colorink follows.
        startup = self._key == "startup"
        desktop = _pulse(t, .1, .32, .09) if startup else 0
        shown = 1 - _pulse(t, .06, .4, .08) if startup else 1
        visit = _pulse(t, .46 if startup else .05, .65 if startup else .52, .15)
        saturation = .65 if startup else .32 + .33 * _pulse(t, .23, .89, .1)
        colour = QColor.fromHsvF(.046, saturation, .96)
        brush = startup or .47 <= t < .96
        p.save()
        p.setOpacity(1 - desktop)
        _card(p, 14, 85, 30, 105, self._surface, 8)
        _disc(p, 28, 125, 5, None, self._ink, 1.6)
        _line(p, 32, 129, 36, 133, self._ink, 1.8)
        _box(p, 23, 142, 12, 10, 1, None, self._ink, 1.6)
        _disc(p, 29, 172, 9, colour, _WHITE)
        p.restore()
        p.save()
        p.translate(29 + 87 * desktop, 100 + 22 * desktop)
        p.scale(1 + 1.2 * desktop, 1 + 1.2 * desktop)
        _box(p, -11, -11, 22, 22, 5, _ACCENT if brush else self._raised)
        _line(p, -3, 3, 5, -5, _WHITE if brush else self._ink, 3)
        _polygon(p, [(-6, 6), (-5, 2), (-2, 5)], _WHITE if brush else self._ink)
        p.restore()
        self._panel(p, 262, 137.5, shown, colour=colour)
        x = 262 + colour.hsvSaturationF() * 48 - 24
        y = 137.5 + 14 - colour.valueF() * 48
        if startup:
            approach = _pulse(t, .14, .34, .1)
            _cursor(p, 120 + (x - 120) * visit, 164 - 40 * approach + (y - 164) * visit,
                    _ease(t, .29, .4))
        else:
            # B switches to the painting application's brush with the pen
            # still over the picker. Draw the keycap without a font dependency.
            p.save()
            p.setOpacity(_pulse(t, .42, .6))
            _box(p, 75, 83, 32, 32, 6, self._raised)
            _box(p, 75, 80, 32, 32, 6, self._surface)
            _box(p, 87, 89, 8, 7, 3, None, self._ink, 2)
            _box(p, 87, 96, 9, 7, 3, None, self._ink, 2)
            _line(p, 87, 89, 87, 103, self._ink, 2)
            p.restore()
            stroke = _ease(t, .67, .86)
            path = QPainterPath(QPointF(75, 175))
            path.cubicTo(98, 116, 126, 213, 182, 126)
            tip = path.pointAtPercent(stroke)
            p.save()
            p.setOpacity(1 - _ease(t, .88, .99))
            for i in range(1, round(stroke * 40) + 1):
                p.setPen(_pen(colour, 2 + 7 * sin(i * pi / 40)))
                p.drawLine(path.pointAtPercent((i - 1) / 40), path.pointAtPercent(i / 40))
            p.restore()
            u = _ease(t, .88, 1)
            _cursor(p, tip.x() + visit * (x - 75) - 107 * u,
                    tip.y() + visit * (y - 175) + 49 * u, _ease(t, .22, .34), stylus=True)

    def _tray(self, p, t, frame):
        tucked = _pulse(t, .1, .77, .09)
        p.translate(frame.left(), frame.bottom() - 275)
        _box(p, -1, 233, frame.width() + 2, 43, 0, self._surface)
        for x in (16, 26):
            for y in (245, 255):
                _box(p, x, y, 9, 9, 1, _ACCENT)
        _box(p, 49, 244, 92, 21, 10, self._raised)
        _disc(p, 61, 253, 4, None, self._ink)
        _line(p, 64, 256, 67, 259, self._ink)
        p.translate(frame.width() - 350, 0)
        _line(p, 191, 256, 196, 251, self._ink, 2)
        _line(p, 196, 251, 201, 256, self._ink, 2)
        _box(p, 258, 250, 16, 9, 2, None, self._ink)
        _box(p, 260, 252, 11, 5, 1, self._ink)
        _line(p, 276, 253, 276, 256, self._ink)
        for y in (250, 258):
            _line(p, 296, y, 329, y, self._muted, 3.5)
        _box(p, 212, 237, 34, 34, 6, self._raised)
        p.drawImage(QRectF(217, 242, 24, 24), self._icon)
        self._panel(p, 228, 117 + 126 * tucked, 1 - tucked, scale=1 - .77 * tucked)
        travel = _pulse(t, .15, .82, .17)
        menu = _pulse(t, .4, .74)
        p.setOpacity(menu)
        self._menu(p, 165, 85, selected=0)
        p.setOpacity(1)
        select = _pulse(t, .48, .75, .14)
        _cursor(p, 274 - 45 * travel, 35 + 212 * travel - 145 * select,
                _ease(t, .39, .49) if t < .6 else _ease(t, .72, .82))
