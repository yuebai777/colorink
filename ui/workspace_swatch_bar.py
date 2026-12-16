"""Interactive swatch-bar diagram. Preview clicks only change workspace settings."""

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath
from PyQt6.QtWidgets import QAbstractButton, QLabel, QWidget

from core import i18n
from core.color_modules import BAR_ELEMENT_KEYS, BAR_ELEMENTS, bar_elements
from ui.color_compare import paint_rect_compare
from ui.color_model import Color
from ui.settings.tooltips import _WORKSPACE_TOOLTIPS
from ui.sv_lock import sun_lock_hint
from ui.theme_contrast import blend_colors
from ui.transparent_swatch import draw_checker
from ui.widgets.color_value_readout import ColorValueReadout
from ui.workspace_elements import (
    PreviewChoice,
    PreviewHotspot,
    paint_readout,
    paint_visibility_legend,
)
from ui.workspace_theme import tr_bi as _tr
from ui.workspace_theme import workspace_theme

_WIDE = 'swatchBarWideForeground'
_NAMES = {
    _WIDE: ('前景', 'FG'),
    'showBackground': ('背景', 'BG'),
    'showTransparent': ('透明', 'Alpha'),
    'showColorValueReadout': ('颜色数值', 'Values'),
    'showSvLockButton': ('太阳锁', 'Lock'),
    'showColorCompare': ('对比', 'Prev.'),
}
LOCK_SPACES = (('OKLCh', 'oklch'), ('CIE LCh', 'lch'), ('HSV', 'hsv'), ('VHSV', 'vhsv'), ('HSL', 'hls'))
_CENTER = Qt.AlignmentFlag.AlignCenter


class SwatchBarEditor(QWidget):
    def __init__(self, sidebar):
        super().__init__()
        self.sidebar = sidebar
        self.hovered_key = None
        self.spots = {key: PreviewHotspot(self, key, visibility=key != _WIDE) for key in _NAMES}
        self.spots['showSvLockButton'].set_icon_kind('lock:sv')
        self.widths = {wide: PreviewChoice(self, _WIDE, wide) for wide in (False, True)}
        self.spaces = {space: PreviewChoice(self, 'svLockSpace', space) for _, space in LOCK_SPACES}
        self._readout = ColorValueReadout(self)
        self._readout.hide()
        self._help = QLabel(self)
        self._help.setWordWrap(True)
        self._help.setAlignment(_CENTER)
        self.lock_help = QLabel(i18n.tr(_WORKSPACE_TOOLTIPS['combo_sv_lock_space']), self)
        self.lock_help.setObjectName('RowSubtitle')
        self.lock_help.setWordWrap(True)
        self.setFixedHeight(217)
        # A language change can show the replacement widget during setWidget().
        self.refresh(sidebar._workspace_config())

    def set_option(self, key, value):
        if key in BAR_ELEMENT_KEYS:
            current = self.sidebar._workspace_config().get(BAR_ELEMENTS, {})
            self.sidebar._save_workspace(**{BAR_ELEMENTS: current | {key: value}})
        else:
            self.sidebar._save_workspace(**{key: value})

    def apply_theme(self):
        palette = self._theme = workspace_theme(self.sidebar._parent or self.sidebar)
        self.surface, self.ink = QColor(palette['bg']), QColor(palette['text'])
        self.accent = QColor(palette['accent'])
        self.edge = QColor(blend_colors(palette['bg'], palette['text'], .42))
        self.tint, self.tint_ink = QColor(palette['selected']), QColor(palette['selected_text'])
        self._readout.set_theme(bg=palette['bg'], bar_bg=palette['mode_btn_bg'],
                                text=palette['text'], border=palette['input_border'], scale=1.)
        self.update()

    def refresh(self, cfg):
        self.apply_theme()
        owner = self.sidebar._parent
        strip = getattr(getattr(owner, 'swatch_bar', None), '_strip', None)
        self._fg = getattr(strip, 'fg_color', QColor('#b4821e'))
        self._bg = getattr(strip, 'bg_color', QColor('#ffffff'))
        compare = getattr(owner, 'color_compare', None)
        old, active = compare.get_slot_compare('fg') if compare is not None else (None, False)
        self._old = old if active else None
        self._sharp = getattr(strip, '_swatch_shape', '') == 'square'
        color = getattr(getattr(owner, 'color_state', None), 'current', None)
        self._readout.set_color(color or Color.from_rgb(*self._fg.getRgb()[:3]))
        self._readout.set_mode(cfg.get('colorValueReadoutMode', 'rgb'))
        self._wide = cfg.get(_WIDE, False)
        self._flags = bar_elements(cfg)
        for key, button in self.spots.items():
            name = _tr(*_NAMES[key])
            if key == 'showColorCompare':
                name = _tr('前后色对比', 'Compare with previous color')
            elif key == 'showSvLockButton':
                name = _tr('太阳锁按钮', 'Sun lock button')
            if key == _WIDE:
                button.setChecked(self._wide)
                tip = _tr('恢复方形前景色块', 'Restore square foreground') if self._wide else _tr(
                    '加宽前景色块', 'Widen foreground swatch')
            else:
                button.setChecked(self._flags[key])
                action = _tr('点击隐藏', 'Click to hide') if button.isChecked() else _tr('点击显示', 'Click to show')
                tip = f'{name} · {action}'
            button.setToolTip(tip)
            button.setAccessibleName(name)
            button.update()
        for wide, button in self.widths.items():
            label = _tr('加宽', 'Wide') if wide else _tr('方形', 'Square')
            button.setText(label)
            button.setChecked(self._wide == wide)
            button.setToolTip(_tr('前景色块 · ', 'Foreground · ') + label)
            button.setAccessibleName(button.toolTip())
        for label, space in LOCK_SPACES:
            button = self.spaces[space]
            button.setText(label)
            button.setChecked(cfg.get('svLockSpace', 'oklch') == space)
            button.setToolTip(f'{label} · {sun_lock_hint(space)}')
            button.setAccessibleName(i18n.tr('太阳锁模式') + ' · ' + label)
        self._place()
        self.describe(next((b for b in self.findChildren(QAbstractButton) if b.underMouse()), None))
        self.update()

    def describe(self, button):
        self.hovered_key = button.key if button else None
        self._help.setText(button.toolTip() if button else _tr(
            '点前景色切换宽度，点其他元素切换显隐', 'Click FG to resize it. Click other items to show or hide them.'))

    def resizeEvent(self, event):
        self._place()

    def _place(self):
        w = self.width()
        left = self.fontMetrics().horizontalAdvance(_tr('前景色块', 'Foreground')) + 8
        step = min(58, (w - left - 98) // 2)
        for i, button in enumerate(self.widths.values()):
            button.setGeometry(left + step * i, 0, step - 2, 23)
        side = max(25, min(35, (w - 102) // 6))
        x = 0
        for key in (_WIDE, 'showColorCompare', 'showBackground', 'showTransparent'):
            width = side * 2 if key == _WIDE and self._wide else side
            self.spots[key].setGeometry(x, 37, width, side)
            x += width + 4
        self.spots['showSvLockButton'].setGeometry(w - side, 37, side, side)
        width = min(138, max(28, w - side - 4 - x))
        self.spots['showColorValueReadout'].setGeometry(w - side - 4 - width, 37, width, side)
        self._readout.resize(self._readout.fit_width(width - 8) or self._readout.minimumSizeHint())
        self._help.setGeometry(0, 95, w, 32)
        self.lock_help.setGeometry(0, 182, w, 34)
        n = len(self.spaces)
        for i, button in enumerate(self.spaces.values()):
            start = i * (w + 3) // n
            button.setGeometry(start, 155, (i + 1) * (w + 3) // n - start - 3, 25)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_visibility_legend(self, p)
            p.setPen(self.edge)
            for y in (29, 130):
                p.drawLine(0, y, self.width(), y)
            p.setPen(self.ink)
            font = self.font()
            font.setPixelSize(11)
            p.setFont(font)
            p.drawText(0, 16, _tr('前景色块', 'Foreground'))
            p.drawText(0, 148, i18n.tr('太阳锁模式'))
            font.setPixelSize(10)
            p.setFont(font)
            p.setPen(QColor(self._theme['muted']))
            p.drawText(QRectF(0, 133, self.width(), 21), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       _tr('色轮和双色条共用', 'Shared by wheels and swatch bar'))
            for key, button in self.spots.items():
                p.drawText(QRectF(button.x() - 2, 75, button.width() + 4, 17), _CENTER, _tr(*_NAMES[key]))

    def paint_element(self, p, key, box):
        rect = box.adjusted(3, 3, -3, -3)
        if key == 'showColorValueReadout':
            paint_readout(self._readout, p, box)
        elif key == 'showTransparent':
            path = QPainterPath()
            radius = 1 if self._sharp else rect.height() / 2
            path.addRoundedRect(rect, radius, radius)
            p.setClipPath(path)
            draw_checker(p, rect)
        elif key == 'showColorCompare':
            radius = rect.height() * .39
            disc = QRectF(rect.center().x() - radius, rect.center().y() - radius, radius * 2, radius * 2)
            p.drawEllipse(disc)
            p.setBrush(p.pen().color())
            p.drawPie(disc, 90 * 16, 180 * 16)
        else:
            compare = key == _WIDE and self._flags['showColorCompare']
            paint_rect_compare(p, rect, 1 if self._sharp else 3.5, self._fg if key == _WIDE else self._bg,
                               self._old, float(compare))
            p.setPen(self.accent if key == _WIDE else self.edge)
            p.drawRoundedRect(rect, 1 if self._sharp else 3.5, 1 if self._sharp else 3.5)
