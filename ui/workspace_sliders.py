"""Interactive per-channel visibility preview for color slider groups."""

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PyQt6.QtWidgets import QLabel, QWidget

from core.color_modules import (
    SLIDER_CHANNELS,
    SLIDER_CHANNELS_KEY,
    set_slider_channel_visible,
    slider_channel_visibility,
    slider_panel_group,
)
from ui.theme_contrast import blend_colors
from ui.workspace_elements import PreviewHotspot, paint_visibility_legend
from ui.workspace_library import slider_channel_stops
from ui.workspace_theme import tr_bi as _tr
from ui.workspace_theme import workspace_theme

_CENTER = Qt.AlignmentFlag.AlignCenter
_LEFT_VCENTER = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT_VCENTER = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

_CHANNEL_NAMES = {
    "R": ("红 (R)", "Red (R)"),
    "G": ("绿 (G)", "Green (G)"),
    "B": ("蓝 (B)", "Blue (B)"),
    "H_hsv": ("色相 (H)", "Hue (H)"),
    "S_hsv": ("饱和度 (S)", "Saturation (S)"),
    "V_hsv": ("明度 (V)", "Value (V)"),
    "H_vhsv": ("色相 (H)", "Hue (H)"),
    "S_vhsv": ("饱和度 (S)", "Saturation (S)"),
    "V_vhsv": ("明度 (V)", "Value (V)"),
    "H_hsl": ("色相 (H)", "Hue (H)"),
    "L_hsl": ("亮度 (L)", "Lightness (L)"),
    "S_hsl": ("饱和度 (S)", "Saturation (S)"),
    "L_lab": ("明度 (L)", "Lightness (L)"),
    "a_lab": ("绿-红 (a)", "Green-Red (a)"),
    "b_lab": ("蓝-黄 (b)", "Blue-Yellow (b)"),
    "L_oklab": ("明度 (L)", "Lightness (L)"),
    "a_oklab": ("绿-红 (a)", "Green-Red (a)"),
    "b_oklab": ("蓝-黄 (b)", "Blue-Yellow (b)"),
    "L_oklch": ("明度 (L)", "Lightness (L)"),
    "C_oklch": ("彩度 (C)", "Chroma (C)"),
    "h_oklch": ("色相 (h)", "Hue (h)"),
}


class SliderChannelsEditor(QWidget):
    """Clickable 3-channel gradient preview that toggles individual slider rows."""

    _HEADER_Y = 26
    _ROWS_TOP = 32
    _ROW_H = 24
    _ROW_GAP = 4
    _HELP_TOP = 118
    _HELP_H = 34

    def __init__(self, target, pid: str, parent=None):
        super().__init__(parent)
        self.target = target
        self.pid = pid
        self.group = slider_panel_group(pid) or "HSV"
        self.hovered_key = None
        self._locked_channel: str | None = None
        self._flags: dict[str, bool] = {}
        self._ps_style = False
        self.spots: dict[str, PreviewHotspot] = {}
        self._help = QLabel(self)
        self._help.setWordWrap(True)
        self._help.setAlignment(_CENTER)
        self.setFixedHeight(self._HELP_TOP + self._HELP_H)
        self._rebuild_spots()
        self.refresh(self._cfg())

    def _theme_source(self):
        parent = getattr(self.target, "_parent", None)
        if parent is not None:
            return parent
        owner = getattr(self.target, "owner", None)
        if owner is not None:
            return owner
        return self.target

    def _cfg(self) -> dict:
        getter = getattr(self.target, "_workspace_config", None)
        if callable(getter):
            cfg = getter()
            if isinstance(cfg, dict):
                return cfg
        cfg = getattr(self.target, "cfg", None)
        return cfg if isinstance(cfg, dict) else {}

    def _rebuild_spots(self):
        for button in self.spots.values():
            button.hide()
            button.deleteLater()
        self.spots = {}
        for chan in SLIDER_CHANNELS.get(self.group, ()):
            self.spots[chan] = PreviewHotspot(self, chan, visibility=True)
        self._place()

    def set_panel(self, pid: str):
        group = slider_panel_group(pid)
        if group is None:
            return
        changed = pid != self.pid or group != self.group
        self.pid = pid
        self.group = group
        if changed:
            self.hovered_key = None
            self._rebuild_spots()
        self.refresh(self._cfg())

    def set_option(self, chan: str, value: bool):
        if not value and self._locked_channel == chan:
            return
        session = getattr(self.window(), "session", None)
        for handler_host in (session, self.target, getattr(self.target, "_parent", None)):
            setter = getattr(handler_host, "workspace_set_slider_channel", None)
            if callable(setter):
                setter(self.pid, chan, value)
                return
        # Fallback outside a live workspace session.
        cfg = dict(self._cfg())
        if set_slider_channel_visible(cfg, self.pid, chan, value):
            save = getattr(self.target, "_save_workspace", None)
            if callable(save):
                save(**{SLIDER_CHANNELS_KEY: cfg.get(SLIDER_CHANNELS_KEY, {})})

    def apply_theme(self):
        source = self._theme_source()
        palette = workspace_theme(source)
        eff_fn = getattr(source, "effective_appearance", None)
        eff = eff_fn() if callable(eff_fn) else None
        ps_style = getattr(eff, "slider_style", None) == "ps"
        theme_changed = getattr(self, "_theme", None) != palette
        ps_changed = ps_style != self._ps_style
        self._theme = palette
        self._ps_style = ps_style
        if theme_changed:
            self.surface = QColor(palette["bg"])
            self.ink = QColor(palette["text"])
            self.accent = QColor(palette["accent"])
            self.edge = QColor(blend_colors(palette["bg"], palette["text"], 0.42))
            self.tint = QColor(palette["selected"])
            self.tint_ink = QColor(palette["selected_text"])
            self._muted = QColor(palette["muted"])
            self._help.setStyleSheet(f"color: {palette['muted']}; font-size: 10px;")
        if ps_changed and self.spots and self._flags:
            self._sync_spot_labels()
        self.update()
        for button in self.spots.values():
            button.update()

    def _channel_letter(self, chan: str) -> str:
        if chan == "V_hsv" and self._ps_style:
            return "B"
        return chan.split("_")[0].upper()

    def _channel_label(self, chan: str) -> str:
        if chan == "V_hsv" and self._ps_style:
            return _tr("明度 (B)", "Brightness (B)")
        zh, en = _CHANNEL_NAMES.get(chan, (chan, chan))
        return _tr(zh, en)

    def _sync_spot_labels(self):
        for chan, button in self.spots.items():
            shown = self._flags.get(chan, True)
            locked = self._locked_channel == chan
            name = self._channel_label(chan)
            button.setChecked(shown)
            button.setCursor(
                Qt.CursorShape.ArrowCursor if locked else Qt.CursorShape.PointingHandCursor
            )
            if locked:
                tip = _tr(
                    f"{name} · 至少保留 1 条通道；隐藏整组请用模块库或抓手",
                    f"{name} · Keep at least 1 channel; hide the group via library or grip",
                )
            elif shown:
                tip = _tr(f"{name} · 点击隐藏", f"{name} · Click to hide")
            else:
                tip = _tr(f"{name} · 点击显示", f"{name} · Click to show")
            button.setToolTip(tip)
            button.setAccessibleName(name)
            button.update()
        self.describe(next((b for b in self.spots.values() if b.underMouse()), None))

    def refresh(self, cfg=None):
        if cfg is None:
            cfg = self._cfg()
        self.apply_theme()
        self._flags = slider_channel_visibility(cfg, self.group)
        visible_chans = [c for c, shown in self._flags.items() if shown]
        self._locked_channel = visible_chans[0] if len(visible_chans) == 1 else None
        self._sync_spot_labels()
        self._place()
        self.update()

    def describe(self, button):
        self.hovered_key = button.key if button else None
        if button is not None:
            self._help.setText(button.toolTip())
        else:
            self._help.setText(_tr(
                "点击滑条切换显示或隐藏（每组至少保留 1 条）",
                "Click a slider to show or hide it (at least 1 stays visible).",
            ))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place()

    def _place(self):
        w = max(0, self.width())
        for index, chan in enumerate(SLIDER_CHANNELS.get(self.group, ())):
            button = self.spots.get(chan)
            if button is None:
                continue
            y = self._ROWS_TOP + index * (self._ROW_H + self._ROW_GAP)
            button.setGeometry(0, y, w, self._ROW_H)
        self._help.setGeometry(0, self._HELP_TOP, w, self._HELP_H)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_visibility_legend(self, p)
            p.setPen(self.edge)
            p.drawLine(0, self._HEADER_Y, self.width(), self._HEADER_Y)
            p.setPen(self.ink)
            font = self.font()
            font.setPixelSize(11)
            p.setFont(font)
            p.drawText(0, 16, _tr("显示通道", "Channels"))

    def paint_element(self, p: QPainter, chan: str, box: QRectF):
        channels = SLIDER_CHANNELS.get(self.group, ())
        try:
            index = channels.index(chan)
        except ValueError:
            return
        stops, pos = slider_channel_stops(self.group)[index]
        shown = self._flags.get(chan, True)
        highlighted = self.hovered_key == chan
        ink = self.tint_ink if highlighted else self.ink

        # Channel letter on the left.
        font = self.font()
        font.setPixelSize(11)
        font.setBold(True)
        p.setFont(font)
        p.setPen(ink)
        letter_rect = QRectF(box.left() + 4, box.top(), 16, box.height())
        p.drawText(letter_rect, _CENTER, self._channel_letter(chan))

        # Status badge on the right.
        badge_w = 34
        badge_rect = QRectF(box.right() - badge_w - 4, box.top(), badge_w, box.height())
        badge_font = self.font()
        badge_font.setPixelSize(10)
        badge_font.setBold(False)
        p.setFont(badge_font)
        p.setPen(ink if (shown or highlighted) else self._muted)
        p.drawText(
            badge_rect,
            _RIGHT_VCENTER,
            _tr("显示", "On") if shown else _tr("隐藏", "Off"),
        )

        # Gradient bar in the middle.
        bar_left = letter_rect.right() + 4
        bar_right = badge_rect.left() - 6
        bar_w = max(12.0, bar_right - bar_left)
        bar_h = min(10.0, max(6.0, box.height() - 10.0))
        bar_y = box.center().y() - bar_h / 2
        bar_rect = QRectF(bar_left, bar_y, bar_w, bar_h)

        grad = QLinearGradient(bar_rect.left(), 0, bar_rect.right(), 0)
        for offset, color in stops:
            grad.setColorAt(offset, color)
        p.setPen(QPen(self.edge, 1))
        p.setBrush(grad)
        p.drawRoundedRect(bar_rect, 3, 3)

        # Marker dot only for visible (or hovered) rows so off rows read cleanly.
        if shown or highlighted:
            mx = bar_rect.left() + max(0.0, min(1.0, pos)) * bar_rect.width()
            my = bar_rect.center().y()
            p.setPen(QPen(QColor("#202020"), 1.5))
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(mx, my), 3.6, 3.6)
