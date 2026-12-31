"""Edit picker chrome in situ. The host owns the settings and all persistence."""

from math import cos, radians, sin

from PyQt6.QtCore import QPoint, QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton, QLabel, QSizePolicy, QWidget

from core import i18n
from core.color_modules import PICKER_OPTIONS, picker_changes, picker_config
from ui.border_themes import get_border_theme, resolve_border_theme
from ui.color_compare import paint_circle_compare, paint_rect_compare
from ui.color_model import Color
from ui.color_wheel import ColorWheel
from ui.lab_harmony import HARMONY_MODE_NAMES, harmony_hue_offsets
from ui.lab_visualizer import LabSlider, LabSquare
from ui.panels import registry, wheel_elements
from ui.panels.edit_controls import on_language_change
from ui.picker_panes import LabPane
from ui.ringless_mode import RinglessConfig, resolve_ringless_layout
from ui.settings.tooltips import _WORKSPACE_TOOLTIPS
from ui.sv_lock import (
    DEFAULT_SV_LOCK_SPACE,
    SV_LOCK_SPACE_LABELS,
    SV_LOCK_SPACES,
    sun_lock_hint,
)
from ui.theme_contrast import blend_colors
from ui.widgets.color_value_readout import ColorValueReadout
from ui.widgets.picker_icon_button import PickerIconButton
from ui.window.module_defs import (
    _LAB_VIZ_NAMES,
    _MODULE_DEFS,
    _MODULE_NAMES,
    normalize_lab_visualizer_tabs,
    normalize_wheel_module_tabs,
)
from ui.window.picker_elements import docked_planes, docked_wheels, switch_state
from ui.workspace_float_picker import floating_picker
from ui.workspace_theme import tr_bi as _tr
from ui.workspace_theme import workspace_theme

_COLORS = {
    'showPickerSwatches': ('前景 / 背景双色槽', 'Foreground / background'),
    'showColorCompare': ('颜色对比 · 上一色', 'Color comparison'),
    'showColorValueReadout': ('颜色数值', 'Color values'),
}
_WHEEL = _COLORS | {
    'showSvLockButton': ('太阳锁按钮', 'Sun lock button'),
}
_PICKER = {
    'showModuleSwitchButton': ('模块标签栏', 'Module tabs'),
    'showLabToggleButton': ('色轮 / {lab} 切换按钮', 'Wheel / {lab} switch'),
}
_LAB = _COLORS | {
    'showLabShapeButton': ('{lab} 形状按钮', '{lab} shape button'),
    'showLabHarmonyButton': ('调和模式按钮', 'Harmony button'),
    'showLabLightnessSlider': ('{lab} 明度条', '{lab} lightness slider'),
    'showLabCheckerboard': ('网格背景', 'Checkerboard background'),
}
_NAMES = _WHEEL | _PICKER | _LAB
_CENTER = Qt.AlignmentFlag.AlignCenter
_BUTTON = 22
_GAP = 3
_PITCH = _BUTTON + _GAP
_SWATCH_WIDTH = 42
LOCK_SPACES = tuple((SV_LOCK_SPACE_LABELS[key], key) for key in SV_LOCK_SPACES)
_CHOICES = {
    'previewBoxPosition': (('色块', 'Swatches'), {'top-left': ('左上', 'Top'), 'bottom-left': ('左下', 'Bottom')}),
    'ringlessControlsSide': (('色块', 'Swatches'), {'left': ('左侧', 'Left'), 'right': ('右侧', 'Right')}),
    'ringlessControlBarPosition': (('控制栏', 'Bar'), {'top': ('上方', 'Top'), 'bottom': ('下方', 'Bottom')}),
    'hideHueRing': (('色环', 'Ring'), {False: ('显示', 'Show'), True: ('隐藏', 'Hide')}),
    'flipColorWheelHorizontally': (('', ''), {True: ('水平翻转', 'Flip horizontally')}),
    'oklchFixedChromaScale': (('色度轴', 'Chroma axis'), {False: ('自适应撑满', 'Auto fit'), True: ('按实际色度', 'True C scale')}),
    'labViewShape': (('形状', 'Shape'), {'square': ('方形', 'Square'), 'disc': ('圆形', 'Disc')}),
    'labHarmonyMode': (('调和', 'Harmony'), dict.fromkeys(HARMONY_MODE_NAMES)),
}


class PreviewChoice(QAbstractButton):
    """One value of an appearance setting, separate from icon visibility."""

    def __init__(self, editor, key, value):
        super().__init__(editor)
        self.editor, self.key, self.value = editor, key, value
        self.setObjectName(key if key == 'flipColorWheelHorizontally' else f'{key}.{value}')
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(True)
        self.clicked.connect(self._apply)

    def nextCheckState(self):
        pass  # The workspace owns the checked state, including undo and rejected edits.

    def _apply(self):
        if self.key == 'flipColorWheelHorizontally':
            self.editor.set_option(self.key, not self.isChecked())
        elif not self.isChecked():
            self.editor.set_option(self.key, self.value)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.editor.describe(self)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.editor.describe(None)
        self.update()

    def paintEvent(self, event):
        page = self.editor
        selected = self.isChecked()
        ink = page.tint_ink if selected else page.ink
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            box = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            p.setPen(QPen(page.accent if selected or self.underMouse() else page.edge, 1))
            p.setBrush(page.tint if selected or self.isDown() else QColor(page._theme['card']))
            p.drawRoundedRect(box, 3, 3)
            p.setPen(ink)
            if self.key == 'labHarmonyMode':
                p.translate(box.center())
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(ink, .7))
                p.drawEllipse(QPointF(), 7, 7)
                p.setBrush(ink)
                for angle in harmony_hue_offsets(self.value):
                    a = radians(angle)
                    r = 1.7 if angle == 0 else 1.05
                    p.drawEllipse(QPointF(7 * sin(a), -7 * cos(a)), r, r)
            else:
                font = self.font()
                font.setPixelSize(11)
                p.setFont(font)
                p.drawText(box, _CENTER, self.text())


class PreviewHotspot(PickerIconButton):
    """Retain a hit target even where the live pane packs a control away."""

    def __init__(self, editor, key, *, visibility=True):
        super().__init__(parent=editor)
        self.visibility = visibility
        self.editor = editor
        self.key = key
        self.setObjectName(key)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoDefault(False)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self._activate)

    def nextCheckState(self):
        # Never change state ahead of the host (which may reject the edit).
        pass

    def _activate(self):
        self.editor.set_option(self.key, not self.isChecked())

    def enterEvent(self, event):
        super().enterEvent(event)
        self.editor.describe(self)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.editor.describe(None)
        self.update()

    def paintEvent(self, event):
        page = self.editor
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        hover = page.hovered_key == self.key and self.isEnabled()
        shown = (not self.visibility or self.isChecked()) and self.isEnabled()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(page.accent if hover else page.edge, 2 if hover else 1)
            if not shown:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            highlighted = hover or self.isDown()
            p.setBrush(page.tint if highlighted else page.surface)
            p.drawRoundedRect(box, 2, 2)
            if not shown and not hover:
                p.setOpacity(.48)
            ink = page.tint_ink if highlighted else page.ink
            p.setPen(ink)
            p.setBrush(Qt.BrushStyle.NoBrush)
            if self.icon_kind:
                self._draw_vector_icon(p, box, ink)
            else:
                page.paint_element(p, self.key, box)


def paint_visibility_legend(page, p):
    font = page.font()
    font.setPixelSize(10)
    p.setFont(font)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for i, label in enumerate((_tr('显示', 'On'), _tr('隐藏', 'Off'))):
        x = page.width() - 92 + i * 46
        pen = QPen(page.ink, 1)
        if i:
            pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.drawRoundedRect(QRectF(x + .5, 5.5, 13, 9), 2, 2)
        p.drawText(QRectF(x + 16, 0, 26, 20), _CENTER, label)

def paint_readout(readout, p, box):
    # Paint the real numeric badges without forwarding clicks or changing format.
    scale = min(1., (box.width() - 6) / readout.width())
    p.translate(box.center())
    p.scale(scale, 1.)
    p.translate(-readout.width() / 2, -readout.height() / 2)
    readout.render(p, QPoint(), flags=QWidget.RenderFlag.DrawChildren)


class PreviewWithSunLock(QWidget):
    """Shared footer for the wheel and swatch bar appearance previews."""

    LOCK_HEIGHT = 87

    def __init__(self, parent=None):
        super().__init__(parent)
        self.spaces = {space: PreviewChoice(self, 'svLockSpace', space) for _, space in LOCK_SPACES}
        self.lock_help = QLabel(self)
        self.lock_help.setObjectName('RowSubtitle')
        self.lock_help.setWordWrap(True)
        self._lock_top = None

    def refresh_lock_mode(self, cfg, *, visible=True):
        self.lock_help.setVisible(visible)
        self.lock_help.setText(i18n.tr(_WORKSPACE_TOOLTIPS['combo_sv_lock_space']))
        for label, space in LOCK_SPACES:
            button = self.spaces[space]
            button.setVisible(visible)
            button.setText(label)
            button.setChecked(cfg.get('svLockSpace', DEFAULT_SV_LOCK_SPACE) == space)
            button.setToolTip(f'{label} · {sun_lock_hint(space)}')
            button.setAccessibleName(i18n.tr('太阳锁模式') + ' · ' + label)

    def place_lock_mode(self, x, y, width):
        self._lock_top = x, y, width
        self.lock_help.setGeometry(x, y + 52, width, 34)
        n = len(self.spaces)
        for i, button in enumerate(self.spaces.values()):
            start = i * (width + 3) // n
            button.setGeometry(x + start, y + 25, (i + 1) * (width + 3) // n - start - 3, 25)

    def paint_lock_mode(self, p):
        if self.lock_help.isHidden() or self._lock_top is None:
            return
        x, y, width = self._lock_top
        p.setPen(self.edge)
        p.drawLine(x, y, x + width, y)
        p.setPen(self.ink)
        font = self.font()
        font.setPixelSize(11)
        p.setFont(font)
        p.drawText(x, y + 18, i18n.tr('太阳锁模式'))
        font.setPixelSize(10)
        p.setFont(font)
        p.setPen(QColor(self._theme['muted']))
        p.drawText(QRectF(x, y + 3, width, 21), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   _tr('色轮和双色条共用', 'Shared by wheels and swatch bar'))


class ElementsEditor(PreviewWithSunLock):
    """Preview a specific wheel in its owning session, or the main picker/LAB."""

    def __init__(self, session, parent=None, *, pid=registry.PICKER):
        super().__init__(parent)
        self.session = session
        self._floating = hasattr(session, '_workspace_window')
        self.main = session.owner if self._floating else session
        self.hovered_key = None
        self._theme = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._wheel = ColorWheel(self)
        self._grid = LabPane(self)
        self._plane = LabSquare(self._grid)
        self._readout = ColorValueReadout(self)
        self._slider = LabSlider(self)
        for widget in (self._wheel, self._grid, self._plane, self._readout, self._slider):
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._spots = {key: PreviewHotspot(self, key) for key in _NAMES}
        self._spots['showSvLockButton'].set_icon_kind('lock:sv')
        self._choices = {key: {v: PreviewChoice(self, key, v) for v in values}
                         for key, (_, values) in _CHOICES.items()}
        self._labels = {key: QLabel(self) for key in _CHOICES}
        self._graphic_press = None
        self.setMouseTracking(True)
        self._readout.hide()
        self._slider.hide()
        self._help = QLabel(self)
        self._help.setAlignment(_CENTER)
        self._help.setWordWrap(True)
        on_language_change(self.refresh)
        self.set_panel(pid)

    def sizeHint(self):
        lch_row = 28 if self._pid == registry.wheel_panel_id('lch') else 0
        return QSize(310, 400 + (0 if self._lab else self.LOCK_HEIGHT) + lch_row)

    def set_panel(self, pid):
        self._pid = pid
        self._lab = registry.is_lab_panel(pid)
        lch_row = 28 if pid == registry.wheel_panel_id('lch') else 0
        self.setMinimumHeight(350 if self._lab else 400 + lch_row)
        self.refresh()

    def set_option(self, key, value):
        if key in ('svLockSpace', 'oklchFixedChromaScale'):
            self.session.workspace_set_option(key, value)
        elif registry.is_wheel_panel(self._pid) and key in wheel_elements.KEYS:
            self.session.workspace_set_wheel_option(self._pid, key, value)
        elif registry.is_lab_panel(self._pid) or registry.is_wheel_panel(self._pid):
            changes = picker_changes(self.main.cfg, self._pid, **{key: value})
            self.main.workspace_set_option(PICKER_OPTIONS, changes[PICKER_OPTIONS])
        else:
            self.main.workspace_set_option(key, value)

    def _apply_theme(self):
        palette = workspace_theme(self.main)
        if self._theme == palette:
            return
        self._theme = palette
        bg, fg = palette['bg'], palette['text']
        self.ink, self.accent = QColor(fg), QColor(palette['accent'])
        self.surface = QColor(bg)
        self.edge = QColor(blend_colors(bg, fg, .40))
        self.tint = QColor(palette['selected'])
        self.tint_ink = QColor(palette['selected_text'])
        # Match the live picker, including the clamped control fill used by
        # its readout when the title and body have opposite lightness.
        border = resolve_border_theme(
            get_border_theme(palette['border_style']), chrome_border=palette['border'],
            bg=bg, bar_bg=palette['bar_bg'], text=fg, input_bg=palette['input_bg'],
            input_border=palette['input_border'])
        self._wheel.set_visual_theme(
            wheel_style=border['wheel_style'], ring_border_color=border['wheel_ring_border_color'],
            slice_border_color=border['wheel_slice_border_color'])
        self._slider.set_border_theme(
            border_w=border['groove_border_width'], border_color=border['groove_border_color'],
            inner_w=border['groove_inner_border_width'], inner_color=border['groove_inner_border_color'])
        self._readout.set_theme(bg=bg, bar_bg=palette['mode_btn_bg'], text=fg,
                                border=palette['input_border'], scale=1.0)
        self.setStyleSheet(f'''
            QLabel {{ background: transparent; border: none; color: {palette['channel_text']};
                     font-size: 10px; padding: 0; }}
            QPushButton {{ font-size: 11px; }}
        ''')

    def _options(self, cfg, show_switch, separate):
        if registry.is_wheel_panel(self._pid):
            options = wheel_elements.resolve(cfg, self._pid, floating=self._floating)
            if not separate:
                options['showModuleSwitchButton'] = cfg.get('showModuleSwitchButton', True)
            if show_switch:
                options['showLabToggleButton'] = cfg.get('showLabToggleButton', True)
            return options
        # A fixed-mode canvas has no main tab strip or picker-only buttons.
        if self._pid in self._docked_planes:
            keys = (*_COLORS, 'showLabLightnessSlider')
        else:
            keys = _PICKER.keys() | (_LAB if self._lab else _WHEEL).keys()
            if not show_switch:
                keys.discard('showLabToggleButton')
        return {key: bool(cfg.get(key, key != 'showLabLightnessSlider')) for key in keys}

    def _available(self):
        if self._floating:
            page = floating_picker(self.session, self._pid)
            return bool(getattr(page, 'is_floating_wheel_page', False))
        locked = getattr(self.main, 'module_locked', None)
        return not (registry.is_wheel_panel(self._pid) and locked and locked(self._pid))

    def refresh(self):
        cfg = picker_config(self.session.cfg, self._pid)
        self._apply_theme()
        self.setEnabled(self._available())
        self._docked_planes = docked_planes(self.main) if self._lab and not self._floating else ()
        separate = (self._floating or self._pid in self._docked_planes
                    or any(page.panel_id == self._pid for page in docked_wheels(self.main)))
        self._ring = RinglessConfig.from_values(
            bool(cfg.get('hideHueRing')) and not separate,
            cfg.get('ringlessControlsSide'), cfg.get('ringlessControlBarPosition'))
        self._bottom = cfg.get('previewBoxPosition') == 'bottom-left'
        self._color = getattr(getattr(self.main, 'color_state', None), 'current', None)
        if self._color is None:
            self._color = Color.from_rgb(78, 139, 231)
        self._readout.set_mode(cfg.get('colorValueReadoutMode', 'rgb'))
        self._readout.set_color(self._color)
        self._sync_graphic(cfg)
        lab_name = _LAB_VIZ_NAMES[self._active] if self._lab else 'LAB'
        self._spots['showLabToggleButton'].set_icon_kind('mode:wheel' if self._lab else 'mode:lab')
        self._spots['showLabShapeButton'].set_icon_kind('lab:' + self._plane.shape)
        show_switch, can_switch = switch_state(self.main, cfg, self._pid)
        options = self._options(cfg, show_switch and not separate, separate)
        self._sync_choices(cfg, separate)
        self.refresh_lock_mode(cfg, visible=not self._lab)
        for key, spot in self._spots.items():
            visible = key in options
            spot.setVisible(visible)
            if not visible:
                spot.setEnabled(False)
                continue
            available = key != 'showLabToggleButton' or can_switch
            spot.setEnabled(available)
            spot.setChecked(options[key])
            name = _tr(*_NAMES[key]).format(lab=lab_name)
            action = (_tr('点击隐藏', 'Click to hide') if spot.isChecked()
                      else _tr('点击显示', 'Click to show'))
            if not available:
                action = _tr(f'需同时开启色轮和 {lab_name}', 'Enable both views first')
            spot.setAccessibleName(name)
            spot.setAccessibleDescription(action)
            tip = f'{name}  ·  {action}'
            if key == 'showModuleSwitchButton':
                names = _LAB_VIZ_NAMES if self._lab else _MODULE_NAMES
                tip += '\n' + '   '.join(names[k] for k in self._tabs)
            elif key == 'showColorValueReadout':
                tip += '\n' + self._readout.spec.copy_text
            elif key == 'showColorCompare' and not options.get('showPickerSwatches', True):
                tip += _tr('\n在双色槽中显示上一色', '\nPrevious color appears in the swatches')
            spot.setToolTip(tip)
            spot.update()
        self._place()
        self.describe(next((b for b in self.findChildren(QAbstractButton)
                            if b.underMouse() and not b.isHidden()), None))
        self.update()

    def _sync_choices(self, cfg, separate):
        visible = set()
        if not self._floating:
            if self._ring.enabled:
                visible.update(('ringlessControlBarPosition', 'ringlessControlsSide'))
            else:
                visible.add('previewBoxPosition')
            if self._lab:
                visible.update(('labViewShape', 'labHarmonyMode'))
            else:
                if not separate:
                    visible.add('hideHueRing')
                if not self._ring.enabled:
                    visible.add('flipColorWheelHorizontally')
        if self._pid == registry.wheel_panel_id('lch'):
            visible.add('oklchFixedChromaScale')
        current = {
            'labViewShape': self._plane.shape, 'labHarmonyMode': self._plane.harmony_mode,
            'previewBoxPosition': 'bottom-left' if self._bottom else 'top-left',
            'hideHueRing': self._ring.enabled, 'ringlessControlsSide': self._ring.controls_side,
            'ringlessControlBarPosition': self._ring.control_bar_position,
            'flipColorWheelHorizontally': cfg.get('flipColorWheelHorizontally', True),
            'oklchFixedChromaScale': bool(cfg.get('oklchFixedChromaScale', False)),
        }
        for key, buttons in self._choices.items():
            title, names = _CHOICES[key]
            label = self._labels[key]
            label.setText(_tr(*title))
            label.setVisible(key in visible and bool(label.text()))
            for value, button in buttons.items():
                button.setVisible(key in visible)
                if key not in visible:
                    continue
                harmony = key == 'labHarmonyMode'
                name = i18n.tr(HARMONY_MODE_NAMES[value]) if harmony else _tr(*names[value])
                button.setText(name)
                button.setChecked(current[key] == value)
                tip = ' · '.join(filter(None, (label.text(), name)))
                button.setAccessibleName(tip)
                if harmony and self._plane.shape == 'square':
                    tip += _tr(' · 切换到圆形可查看调和点', ' · Switch to Disc to see harmony points')
                button.setToolTip(tip)
                button.update()
        action = 'labViewShape' if self._lab else 'hideHueRing'
        self._graphic_action = action if action in visible else None

    def _sync_graphic(self, cfg):
        self._grid.setVisible(self._lab)
        self._wheel.setVisible(not self._lab)
        if self._lab:
            self._active = registry.lab_panel_mode(self._pid)
            if self._pid in self._docked_planes:
                self._tabs = []
            else:
                tabs = normalize_lab_visualizer_tabs(
                    cfg.get('labVisualizerTabs'), cfg.get('labVisualizerOrder'),
                    cfg.get('visualizerMode'))
                self._tabs = [k for k in tabs
                              if registry.lab_panel_id(k) not in self._docked_planes]
                if self._active not in self._tabs:
                    self._tabs = [self._active]
            self._grid.set_show_checkerboard(self._pid not in self._docked_planes
                                             and cfg.get('showLabCheckerboard', True))
            self._plane.set_render_mode(self._active)
            self._plane.set_shape(cfg.get('labViewShape', 'square'))
            self._plane.set_harmony_mode(cfg.get('labHarmonyMode', 'analogous'))
            self._plane.set_color(*self._color.rgb_float, block_signals=True)
            self._slider.set_lightness(self._plane.L)
        else:
            key = registry.wheel_panel_key(self._pid)
            active = key or getattr(self.main, '_current_module', None) or cfg.get('colorSpaceModule', 'hsv')
            visible = getattr(self.main, '_wheel_visible_keys', None)
            self._tabs = (visible() if visible else None) or normalize_wheel_module_tabs(
                cfg.get('wheelModuleTabs'), cfg.get('wheelModuleOrder'), active)
            if key and key not in self._tabs:
                self._tabs = [key]
            self._active = active if active in self._tabs else self._tabs[0]
            self._wheel.reload_config(cfg)
            self._wheel.set_wheel_mode(_MODULE_DEFS[self._active]['wheel'])
            self._wheel.set_ringless_layout(resolve_ringless_layout(self._ring, True, 1.0))
            self._wheel.set_hsv(*self._color.hsv)
            if self._active == 'lch':
                self._wheel.set_oklch(*self._color.oklch)

    def describe(self, spot):
        self.hovered_key = spot.key if isinstance(spot, PreviewHotspot) else None
        if not self.isEnabled():
            text = _tr('当前模块不可用。', 'This module is unavailable.')
        elif spot is not None:
            text = spot.toolTip()
        elif self._graphic_action == 'labViewShape':
            mode = i18n.tr(HARMONY_MODE_NAMES[self._plane.harmony_mode])
            text = _tr(f'点击色图切换形状 · 当前调和为{mode}', f'Click the plane to change shape · {mode}')
        elif self._graphic_action == 'hideHueRing':
            text = _tr('点击色轮切换色环，点击带框元素切换显隐',
                       'Click the wheel to toggle the ring or an outline to toggle visibility')
        else:
            text = _tr('点击带边框的元素，切换显示或隐藏',
                       'Click an outlined element to show or hide it')
        self._help.setText(text)

    def _on_graphic(self, pos):
        if not self._graphic_action:
            return False
        if self._lab:
            return self._plane.rect().contains(self._plane.mapFrom(self, pos))
        if self._ring.enabled:
            return self._wheel.geometry().contains(pos)
        cx, cy, _, radius, *_ = self._wheel.get_wheel_geometry()
        pt = self._wheel.mapFrom(self, pos)
        return (pt.x() - cx) ** 2 + (pt.y() - cy) ** 2 <= radius ** 2

    def mouseMoveEvent(self, event):
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._on_graphic(event.pos())
                       else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._on_graphic(event.pos()):
            self._graphic_press = self._pid
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        pressed, self._graphic_press = self._graphic_press, None
        if (event.button() == Qt.MouseButton.LeftButton and pressed == self._pid
                and self._on_graphic(event.pos())):
            choices = self._choices[self._graphic_action]
            next(button for button in choices.values() if not button.isChecked()).click()
        else:
            super().mouseReleaseEvent(event)

    def resizeEvent(self, event):
        self._place()

    def _place_choices(self, key, x, y, width):
        buttons = self._choices[key]
        if next(iter(buttons.values())).isHidden():
            return
        label = self._labels[key]
        size = label.sizeHint().width() + 5
        needed = (24 if key == 'labHarmonyMode' else 40) * len(buttons) - 2
        label.setVisible(bool(label.text()) and size + needed <= width)
        if not label.isHidden():
            label.setGeometry(x, y, size, _BUTTON)
            x += size
            width -= size
        step = (width + 2) / len(buttons)
        for i, button in enumerate(buttons.values()):
            left, right = round(i * step), round((i + 1) * step)
            button.setGeometry(x + left, y, right - left - 2, _BUTTON)

    def _place(self):
        w = self.width()
        # Let a short sidebar scroll, but use extra space for a larger plane.
        top_choices = 0 if self._floating else 32
        lch_row = 28 if self._pid == registry.wheel_panel_id('lch') else 0
        extra = top_choices + lch_row
        footer = 0 if self._lab else self.LOCK_HEIGHT
        base = min(self.height() - 42 - extra - footer, w + 80)
        self._help.setGeometry(4, base + extra + 4, w - 8, 38)
        if not self._lab:
            self.place_lock_mode(4, base + extra + 42, w - 8)
        # Older compact workspaces can put LAB controls on a single edge too.
        compact_lab = self._lab and self._ring.enabled
        top = 28
        if compact_lab:
            half = (w - 16) // 2
            self._place_choices('ringlessControlsSide', 4, top, half)
            self._place_choices('ringlessControlBarPosition', 12 + half, top, half)
            top += _PITCH
        else:
            for key in ('previewBoxPosition', 'ringlessControlsSide'):
                self._place_choices(key, 4, 1, min(184, w - 103))
        split = min(148, int(w * .41)) if self._lab else (w - 14) // 2
        for key in ('hideHueRing', 'labViewShape'):
            self._place_choices(key, 4, base + 8, split)
        right_keys = ('labHarmonyMode',) if self._lab else ('flipColorWheelHorizontally', 'ringlessControlBarPosition')
        for key in right_keys:
            self._place_choices(key, split + 14, base + 8, w - split - 18)
        if lch_row:
            self._place_choices('oklchFixedChromaScale', 4, base + top_choices + 6, w - 8)
        spots = self._spots
        start, end = 4, w - 4
        spots['showModuleSwitchButton'].setGeometry(start, top, end - start, _BUTTON)
        if not spots['showModuleSwitchButton'].isHidden():
            top += _PITCH
        bottom = base - _BUTTON
        row = top if self._ring.control_bar_position == 'top' else bottom
        swatch_y = row if self._ring.enabled else (bottom if self._bottom else top)
        self._place_controls(start, end, swatch_y, row if self._ring.enabled else bottom)

        if self._lab:
            self._grid.setGeometry(start, top, end - start, base - top)
            y = 0 if self._ring.enabled and row == bottom else _PITCH
            height = base - top - (_PITCH if self._ring.enabled else 2 * _PITCH)
            self._plane.setGeometry(_PITCH, y, end - start - 2 * _PITCH, height)
            spots['showLabCheckerboard'].setGeometry(start, top + y, _BUTTON, _BUTTON)
            spots['showLabLightnessSlider'].setGeometry(end - _BUTTON, top + y, _BUTTON, height)
            self._slider.setGeometry(end - _BUTTON + 5, top + y + 5, 12, height - 10)
        elif self._ring.enabled:
            # The wheel itself reserves the ringless bar.
            self._wheel.setGeometry(start, top, end - start, base - top)
        else:
            # Keep the hue indicator unobscured even for a lower-left swatch pair.
            y = top if self._bottom else top + _PITCH
            self._wheel.setGeometry(start, y, end - start, bottom - y)

    def _place_controls(self, start, end, swatch_y, y):
        spots = self._spots
        right = self._ring.enabled and self._ring.controls_side == 'right'
        swatch_x = end - _SWATCH_WIDTH if right else start
        spots['showPickerSwatches'].setGeometry(swatch_x, swatch_y, _SWATCH_WIDTH, _BUTTON)
        compare_x = swatch_x - _PITCH if right else swatch_x + _SWATCH_WIDTH + _GAP
        spots['showColorCompare'].setGeometry(compare_x, swatch_y, _BUTTON, _BUTTON)
        if swatch_y == y:
            if right:
                end = compare_x - _GAP
            else:
                start = compare_x + _PITCH

        # Match the button order on each edge of PaneWithModeButton.
        toggle, lock = 'showLabToggleButton', 'showSvLockButton'
        if self._lab:
            shape, harmony = 'showLabShapeButton', 'showLabHarmonyButton'
            controls = (shape, toggle, harmony) if right else (harmony, shape, toggle)
        elif self._ring.enabled:
            controls = (toggle, lock) if right else (lock, toggle)
        else:
            controls = (toggle,)
            spots[lock].setGeometry(compare_x + _PITCH, swatch_y, _BUTTON, _BUTTON)
            if swatch_y == y:
                start += _PITCH
        controls = [key for key in controls if not spots[key].isHidden()]
        if right:
            x = start
            start += len(controls) * _PITCH
        else:
            end -= len(controls) * _PITCH
            x = end + _GAP
        for i, key in enumerate(controls):
            spots[key].setGeometry(x + i * _PITCH, y, _BUTTON, _BUTTON)
        width = min(132, max(24, end - start))
        spots['showColorValueReadout'].setGeometry(start if right else end - width, y, width, _BUTTON)
        self._readout.resize(self._readout.fit_width(width - 8) or self._readout.minimumSizeHint())

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(self.rect(), self.surface)  # QScrollArea enables palette auto-fill.
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(self.edge)
            p.drawLine(4, 24, self.width() - 5, 24)
            paint_visibility_legend(self, p)
            self.paint_lock_mode(p)

    def paint_element(self, p, key, box):
        if key == 'showModuleSwitchButton':
            if not self._tabs:
                return
            ink = p.pen().color()
            names = _LAB_VIZ_NAMES if self._lab else _MODULE_NAMES
            width = box.width() / len(self._tabs)
            for i, tab in enumerate(self._tabs):
                rect = QRectF(box.left() + i * width, box.top(), width, box.height())
                if tab == self._active:
                    p.fillRect(rect.adjusted(4, box.height() - 3, -4, -1), self.accent)
                p.setPen(self.accent if tab == self._active else ink)
                p.drawText(rect, _CENTER, names[tab])
        elif key == 'showColorValueReadout':
            paint_readout(self._readout, p, box)
        elif key in ('showPickerSwatches', 'showColorCompare'):
            self._paint_swatches(p, key)
        elif key == 'showLabHarmonyButton':
            char = HARMONY_MODE_NAMES[self._plane.harmony_mode][0]
            p.drawText(box, _CENTER, _tr(char, 'H'))
        elif key == 'showLabCheckerboard':
            p.fillRect(5, 5, 12, 12, self.edge)
            for i in range(3):
                for j in range(3):
                    if (i + j) % 2 == 0:
                        p.fillRect(5 + i * 4, 5 + j * 4, 4, 4, self.ink)
        elif key == 'showLabLightnessSlider':
            # Translate the painter: a nonzero render offset gets clipped when
            # Qt renders the entire sidebar to a pixmap at full opacity.
            p.translate(5, 5)
            self._slider.render(p, QPoint(), flags=QWidget.RenderFlag.DrawChildren)

    def _paint_swatches(self, p, key):
        preview = getattr(self.main, 'preview_box', None)
        current = QColor(*self._color.rgb)
        square = self._ring.enabled or getattr(preview, '_swatch_shape', '') == 'square'
        if key == 'showColorCompare':
            old = getattr(getattr(preview, '_compare', None), 'color', None) or QColor('#ffb565')
            if square:
                paint_rect_compare(p, QRectF(3, 3, 16, 16), 2, current, old, 1.)
            else:
                paint_circle_compare(p, 11, 11, 8, current, old, 1.)
            return
        fg = getattr(preview, 'fg_color', current)
        bg = getattr(preview, 'bg_color', QColor('#fafafa'))
        p.setPen(QPen(self.edge, 1))
        for x, color in ((3, fg), (23, bg)):
            p.setBrush(color)
            p.drawRoundedRect(QRectF(x, 3, 16, 16), 2 if square else 8, 2 if square else 8)
