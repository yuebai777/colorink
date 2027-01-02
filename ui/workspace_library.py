"""Two-column workspace module browser. The editor owns layout and drag operations."""

from functools import cache
from math import cos, radians, sin

import numpy as np
from PyQt6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QConicalGradient,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from core.color_modules import SLIDER_CHANNELS, slider_channel_visibility
from ui import color_conversions as colors
from ui.lab_prewarm import LabPrewarmRequest, render_lab_plane
from ui.panels import flip, registry
from ui.panels.edit_controls import on_language_change
from ui.slice_prewarm import SlicePrewarmRequest, render_slice
from ui.theme_contrast import blend_colors, readable_ink
from ui.window.module_defs import _MODULE_DEFS
from ui.workspace_theme import tr_bi as _tr, vertical_scrollbar_qss, workspace_theme

_CONTROL = 20
_PREVIEW_HEIGHT = 88
_FOOTER_HEIGHT = 30
_SECTION_HEIGHT = 20
_INSET = 6

_FILTERS = {
    "all": ("全部", "All"),
    **registry.MODULE_CATEGORIES,
    "added": ("已添加", "Added"),
}
# Preserve the (category, zh, en) tuples exposed by ModuleLibrary.modules.
_MODULES = {
    pid: (module.category, module.zh, module.en)
    for pid, module in registry.WORKSPACE_MODULES.items()
}


# A reference colour per space. Sample actual channel ramps, not a generic rainbow.
_SLIDERS = {
    "RGB": ((237, 108, 86), ((0, 255),) * 3, lambda r, g, b: (r, g, b)),
    "HSV": ((214, 76, 95), ((0, 360), (0, 100), (0, 100)), colors.hsv_to_rgb),
    "VHSV": ((164, 60, 82), ((0, 360), (0, 100), (0, 100)), colors.vhsv_to_rgb),
    "HSL": (
        (324, 59, 78),
        ((0, 360), (0, 100), (0, 100)),
        colors.hsl_to_rgb,
    ),
    "LAB": ((72, 17, 52), ((0, 100), (-128, 127), (-128, 127)), colors.lab_to_rgb),
    "OKLab": ((0.69, -0.10, -0.06), ((0, 1), (-0.4, 0.4), (-0.4, 0.4)), colors.oklab_to_rgb),
    "OKLCh": ((0.70, 0.16, 298), ((0, 1), (0, 0.321), (0, 360)), colors.oklch_to_rgb),
}


@cache
def slider_channel_stops(group):
    """Coordinate-independent gradient stops and reference marker position per channel."""
    values, limits, convert = _SLIDERS[group]
    rows = []
    for i, (low, high) in enumerate(limits):
        stops = []
        sample = list(values)
        for step in range(37):
            frac = step / 36
            sample[i] = low + (high - low) * frac
            rgb = convert(*sample)
            stops.append((frac, QColor(*(max(0, min(255, round(c))) for c in rgb))))
        rows.append((tuple(stops), (values[i] - low) / (high - low)))
    return tuple(rows)


@cache
def _ramps(group):
    rows = []
    for stops, pos in slider_channel_stops(group):
        ramp = QLinearGradient(4, 0, 124, 0)
        for frac, color in stops:
            ramp.setColorAt(frac, color)
        rows.append((ramp, pos))
    return rows


@cache
def _lab_plane(mode):
    # Distinct silhouettes stay legible even at the face board's icon size.
    if mode == "oklab":
        result = render_lab_plane(LabPrewarmRequest(
            generation=0, render_mode=mode, lightness=68, size=160, pixel_ratio=1,
            min_a=-.3, max_a=.3, min_b=-.3, max_b=.3, shape="disc",
        ))
        return QImage(result.image_bytes, result.image_width, result.image_height,
                      QImage.Format.Format_RGBA8888).copy()
    axis = np.linspace(-90, 90, 160)
    rgb = colors.lab_to_rgb_array(68, axis[None, :], -axis[:, None])
    pixels = np.clip(np.stack(rgb, axis=-1), 0, 255).astype(np.uint8)
    return QImage(pixels.data, 160, 160, QImage.Format.Format_RGB888).copy()


@cache
def _wheel_slice(key):
    """Sample the real wheel shapes once, without creating live picker widgets."""
    mode = _MODULE_DEFS[key]["wheel"]
    hue = {"hsv": 35, "vhsv": 164, "hls": 322, "rgb": 12, "lch": 285}[key]
    result = render_slice(SlicePrewarmRequest(
        generation=0, mode=mode, hue=hue, center_x=64, center_y=36,
        radius=27 if mode.endswith("-square") else 23, pixel_ratio=3,
    ))
    rect = QRectF(result.min_x, result.min_y, result.width, result.height)
    image = QImage(result.image_bytes, result.image_width, result.image_height,
                   QImage.Format.Format_RGBA8888).copy()
    return rect, image, radians(hue + 30)


def _marker(p, x, y):
    p.setBrush(Qt.BrushStyle.NoBrush)
    for ink, width in (("#252530", 3), ("#ffffff", 1.5)):
        p.setPen(QPen(QColor(ink), width))
        p.drawEllipse(QPointF(x, y), 3.3, 3.3)


def _draw_thumbnail(pid):
    # Detached QImages only; no widgets, QPixmaps or QPainters on workers.
    if mode := registry.lab_panel_mode(pid):
        return _lab_plane(mode)
    return _wheel_slice(registry.wheel_panel_key(pid) or "hsv")


def _preview(p, pid, ink, edge, cfg=None, *, thumbnail=None):
    """Draw in the same 128 × 72 space for library cards and face-board icons."""
    p.setPen(Qt.PenStyle.NoPen)
    if pid == registry.PICKER or registry.is_wheel_panel(pid):
        rect, image, angle = thumbnail if thumbnail is not None else _draw_thumbnail(pid)
        hue = QConicalGradient(64, 36, 30)
        for i in range(13):
            hue.setColorAt(i / 12, QColor.fromHsv(i * 30 % 360, 213, 255))
        p.setPen(QPen(hue, 8))
        p.drawEllipse(QPointF(64, 36), 29, 29)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(rect, image)
        _marker(p, 64 + 29 * cos(angle), 36 - 29 * sin(angle))
        _marker(p, 68, 33)
    elif mode := registry.lab_panel_mode(pid):
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(QRectF(26, 5, 62, 62), thumbnail if thumbnail is not None else _lab_plane(mode))
        lightness = QLinearGradient(0, 5, 0, 67)
        lightness.setColorAt(0, QColor("white"))
        lightness.setColorAt(1, QColor("black"))
        p.fillRect(94, 5, 9, 62, lightness)
        if mode == "oklab":
            _marker(p, 44, 49)
        else:
            p.setPen(QPen(edge, 1))
            p.drawLine(26, 36, 88, 36)
            p.drawLine(57, 5, 57, 67)
            _marker(p, 72, 43)
        _marker(p, 98.5, 25)
    elif pid == registry.HISTORY:
        swatches = (
            "#314369 #5375aa #73caca #c3e7d0 #fff1c7 #ffbf76 #f27b5e #bf455f "
            "#382c54 #755492 #b58bc9 #efb6c8 #e3c5a4 #bd875e #824a45 #52383e "
            "#242e38 #52636d #97b1b3 #dbe3d7 #e5dfad #a3c97e #429581 #255d69"
        )
        for i, shade in enumerate(swatches.split()):
            p.fillRect(4 + i % 8 * 15, 14 + i // 8 * 15, 14, 14, QColor(shade))
    elif pid == registry.MIXER:
        for y, a, b in ((14, "#ffba59", "#b44592"), (39, "#534ac6", "#50e3c2")):
            ramp = QLinearGradient(25, 0, 103, 0)
            ramp.setColorAt(0, QColor(a))
            ramp.setColorAt(1, QColor(b))
            p.fillRect(4, y, 19, 19, QColor(a))
            p.fillRect(25, y, 78, 19, ramp)
            p.fillRect(105, y, 19, 19, QColor(b))
    elif pid == registry.COLOR_GROUPS or registry.is_color_group_panel(pid):
        p.setPen(QPen(edge, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(4.5, 10.5, 96, 12))
        p.drawRect(QRectF(104.5, 10.5, 18, 12))
        p.fillRect(8, 14, 54, 5, ink)
        p.fillRect(113, 13, 1, 7, ink)
        p.fillRect(110, 16, 7, 1, ink)
        swatches = (
            "#f3d2c1 #e7a994 #c97c6d #8d4b4a #52383e #60999d "
            "#97c4b8 #fff1c7 #ffbf76 #f27b5e #6b7aa1"
        )
        for i, shade in enumerate(swatches.split()):
            p.fillRect(4 + i % 6 * 20, 27 + i // 6 * 15, 18, 13, QColor(shade))
        p.setPen(QPen(edge, 1, Qt.PenStyle.DashLine))
        p.drawRect(QRectF(4.5 + 5 * 20, 42.5, 17, 12))
    elif pid == registry.SWATCH_BAR:
        p.setPen(QPen(edge, 1))
        p.setBrush(QColor("#60c9ce"))
        p.drawEllipse(60, 19, 46, 46)
        p.setPen(QPen(ink, 2))
        p.setBrush(QColor("#fd8862"))
        p.drawEllipse(22, 7, 46, 46)
    elif pid == registry.SHADING_RAMP:
        shades = ("#2c244b", "#59335c", "#994558", "#d86b4f", "#f29d5e", "#f9cb87", "#fff1cf")
        sw = 120 / len(shades)
        for i, shade in enumerate(shades):
            p.fillRect(QRectF(4 + i * sw, 20, sw - 1, 32), QColor(shade))
        p.setPen(QPen(QColor("#ffffff"), 1.5))
        p.setBrush(QColor("#d86b4f"))
        p.drawEllipse(QPointF(4 + 3.5 * sw - 0.5, 56), 2.5, 2.5)
    elif pid == registry.MIXING_PAD:
        grad_h = QLinearGradient(16, 0, 112, 0)
        grad_h.setColorAt(0, QColor("#ffe03c"))
        grad_h.setColorAt(0.5, QColor("#4ea363"))
        grad_h.setColorAt(1, QColor("#235fe1"))
        p.setPen(QPen(edge, 1))
        p.setBrush(grad_h)
        p.drawRoundedRect(QRectF(16, 8, 96, 56), 4, 4)
        grad_v = QLinearGradient(0, 8, 0, 64)
        grad_v.setColorAt(0, QColor(0, 0, 0, 0))
        grad_v.setColorAt(1, QColor(235, 95, 115, 150))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad_v)
        p.drawRoundedRect(QRectF(16, 8, 96, 56), 4, 4)
        for cx, cy, col in ((22, 14, "#ffe03c"), (106, 14, "#235fe1"), (22, 58, "#eb4655"), (106, 58, "#f8f5ee")):
            p.setPen(QPen(edge, 1))
            p.setBrush(QColor(col))
            p.drawRect(QRectF(cx - 5, cy - 5, 10, 10))
        _marker(p, 64, 34)
    else:
        group = registry.group_of(pid)
        vis = slider_channel_visibility(cfg, group) if cfg is not None else {}
        channels = SLIDER_CHANNELS.get(group, ())
        for row, (ramp, pos) in enumerate(_ramps(group)):
            y = 16 + row * 20
            chan = channels[row] if row < len(channels) else None
            shown = vis.get(chan, True) if chan is not None else True
            rect = QRectF(4, y - 7, 120, 14)
            if shown:
                p.setPen(QPen(edge, 1))
                p.setBrush(ramp)
                p.drawRoundedRect(rect, 4, 4)
                _marker(p, 4 + pos * 120, y)
            else:
                p.save()
                p.setOpacity(0.26)
                pen = QPen(edge, 1)
                pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.setBrush(ramp)
                p.drawRoundedRect(rect, 4, 4)
                p.restore()


class _Filter(QToolButton):
    def paintEvent(self, event):
        super().paintEvent(event)
        if self.isChecked():
            # Keep the full hit target but underline only the translated caption.
            width = min(self.width(), self.fontMetrics().horizontalAdvance(self.text()) + 8)
            p = QPainter(self)
            accent = QColor(self.parentWidget()._theme["accent"])
            p.fillRect((self.width() - width) // 2, self.height() - 2, width, 2, accent)


class _Section(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedHeight(_SECTION_HEIGHT)
        self.setContentsMargins(_INSET, 0, _INSET, 0)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        start = _INSET + self.fontMetrics().horizontalAdvance(self.text()) + 8
        p.setPen(QPen(self.rule, 0))  # A single device pixel at any scale.
        y = self.height() // 2
        p.drawLine(start, y, self.width() - _INSET, y)


class _Customize(QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(_CONTROL, _CONTROL)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = self.parentWidget().theme
        active = self.underMouse() or self.isDown()
        if active:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme["selected"]))
            p.drawRoundedRect(QRectF(self.rect()), 1, 1)
        p.setPen(QPen(QColor(theme["selected_text" if active else "muted"]), 1.15))
        for x, y in ((7, 6), (13, 10), (9, 14)):
            p.drawLine(4, y, 16, y)
            p.drawLine(x, y - 2, x, y + 2)


def _preview_color_group(p, store, gid, ink, edge):
    """Paint a group's live colors as a tight sharp grid matching ColorHistory."""
    grp = store.get_group(gid) if store is not None else None
    entries = grp["colors"] if grp is not None else []
    if not entries:
        p.setPen(QPen(edge, 1, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(10, 22, 108, 28))
        p.setPen(QPen(ink, 1.5))
        p.drawLine(64, 30, 64, 42)
        p.drawLine(58, 36, 70, 36)
        return
    cols = 6
    max_rows = 3
    shown = entries[:cols * max_rows]
    cw, ch = 19, 18
    ox = (128 - cols * cw) / 2
    rows_used = max(1, (len(shown) + cols - 1) // cols)
    oy = (72 - rows_used * ch) / 2
    seam = QColor(127, 127, 127)
    for i, entry in enumerate(shown):
        r, c = divmod(i, cols)
        x, y = ox + c * cw, oy + r * ch
        if not entry.get("empty"):
            rgb = entry.get("rgb", (120, 120, 120))
            p.fillRect(QRectF(x, y, cw - 1, ch - 1), QColor(int(rgb[0]), int(rgb[1]), int(rgb[2])))
        p.fillRect(QRectF(x + cw - 1, y, 1, ch), seam)
        p.fillRect(QRectF(x, y + ch - 1, cw, 1), seam)


class _ActionCard(QAbstractButton):
    """Compact dashed action tile inside the Color groups section (+ New / Import)."""

    def __init__(self, kind: str, library) -> None:
        super().__init__(library._scroll.widget())
        self.kind = kind
        self.category = registry.COLOR_GROUP_CATEGORY
        self.library = library
        self._hovering = False
        self.setObjectName("action_" + kind)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(64)

    def sync_labels(self):
        if self.kind == "new_group":
            label = _tr("新建颜色组", "New color group")
            tip = _tr("新建一个自定义颜色组", "Create a new custom color group")
        else:
            label = _tr("导入色板", "Import palette")
            tip = _tr("从 ASE / ACO / CLS / GPL / JSON 导入色板", "Import palette from ASE / ACO / CLS / GPL / JSON")
        self.setText(label)
        self.setAccessibleName(label)
        self.setToolTip(tip)

    def enterEvent(self, event):
        self._hovering = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovering = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        theme = self.library._theme or {}
        if not theme:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        edge = QColor(theme["accent"] if self._hovering else theme["subtle_border"])
        ink = QColor(theme["accent"] if self._hovering else theme["text"])
        fill = QColor(theme["card"] if self._hovering else theme["bg"])
        p.setPen(QPen(edge, 1, Qt.PenStyle.DashLine))
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        cx, cy = self.width() / 2, 22.0
        p.setPen(QPen(ink, 1.8))
        if self.kind == "new_group":
            p.drawLine(QPointF(cx - 7, cy), QPointF(cx + 7, cy))
            p.drawLine(QPointF(cx, cy - 7), QPointF(cx, cy + 7))
            label = _tr("新建颜色组", "New color group")
        else:
            # Simple downward import arrow into tray.
            p.drawLine(QPointF(cx, cy - 7), QPointF(cx, cy + 3))
            p.drawLine(QPointF(cx - 4, cy - 1), QPointF(cx, cy + 3))
            p.drawLine(QPointF(cx + 4, cy - 1), QPointF(cx, cy + 3))
            p.drawLine(QPointF(cx - 7, cy + 6), QPointF(cx + 7, cy + 6))
            label = _tr("导入色板", "Import palette")
        p.setPen(ink)
        p.drawText(QRectF(4, 34, self.width() - 8, 22), Qt.AlignmentFlag.AlignCenter, label)
        p.end()


class _Card(QAbstractButton):
    def __init__(self, pid, library):
        super().__init__(library._scroll.widget())
        self.pid = pid
        self.category = registry.module_category(pid)
        self._thumbnail = None
        self._thumbnail_pool = None
        self.library = library
        self._origin = None
        self._hovering = False
        self.setObjectName("module_" + pid)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(_PREVIEW_HEIGHT + _FOOTER_HEIGHT)
        self.edit = _Customize(self)
        self.edit.clicked.connect(lambda: library.customize.emit(pid))
        self.clicked.connect(lambda: library.toggled.emit(pid))

    def nextCheckState(self):
        # A click requests a change. Only the editor can confirm it via refresh().
        pass

    def sync(self, theme, added, floating, locked, groups):
        self.theme = theme
        self.floating = floating
        self.setEnabled(not locked)
        self.edit.setVisible(not locked)
        if locked:
            self._origin = None
            self._clear_hover()
        title = registry.module_title(self.pid, english=i18n.get_language() == i18n.LANG_EN)
        name = title + (_tr(" 滑块", " sliders") if self.category == registry.SLIDER_CATEGORY else "")
        state = _tr("已添加", "Added") if added else _tr("未添加", "Not added")
        if floating:
            state += _tr(" · 已浮出", " · Floating")
        self.face = ""
        self.face_active = False
        if added and not locked:
            member = flip.member_for(groups, self.pid, floating=self.library.local)
            for index, group in enumerate(groups, 1):
                if member not in group["front"] and member not in group["back"]:
                    continue
                back = member in group["back"]
                label = _tr("背面", "Back") if back else _tr("正面", "Front")
                self.face = str(index) + (_tr("背", "B") if back else _tr("正", "A"))
                self.face_active = back == group["flipped"]
                state += f" · {group['name']} · {label}"
                break
        if locked:
            hint = _tr("其他窗口正在使用。移除后点击完成即可释放。",
                       "In use elsewhere. Remove it there and click Done.")
        else:
            action = _tr("点击移除", "Click to remove") if added else _tr("点击添加", "Click to add")
            hint = action + _tr("，或拖动放置", " or drag to place")
        self.setText(title)
        self.setChecked(added)
        self.setAccessibleName(name)
        self.setAccessibleDescription(f"{state}. {hint}")
        self.setToolTip(f"{name} · {state}\n{hint}")
        self.edit.setAccessibleName(_tr("自定义 ", "Customize ") + name)
        self.edit.setToolTip(self.edit.accessibleName())
        self.update()

    def resizeEvent(self, event):
        self.edit.move(self.width() - _INSET - _CONTROL, _PREVIEW_HEIGHT + (_FOOTER_HEIGHT - _CONTROL) // 2)

    def enterEvent(self, event):
        if self.isEnabled():
            self._hovering = True
            self.library.hovered.emit(self.pid)
            self.update()
        super().enterEvent(event)

    def _clear_hover(self):
        if self._hovering:
            self._hovering = False
            self.library.hovered.emit("")

    def hideEvent(self, event):
        # Switching editor pages can hide a card without sending Leave.
        self._origin = None
        self._clear_hover()
        super().hideEvent(event)

    def leaveEvent(self, event):
        self._clear_hover()
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.globalPosition().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._origin is not None and event.buttons() & Qt.MouseButton.LeftButton:
            point = event.globalPosition().toPoint()
            if (point - self._origin).manhattanLength() >= QApplication.startDragDistance():
                self._origin = None
                self.setDown(False)
                self.library.dragStarted.emit(self.pid, point)
        # Don't let QAbstractButton re-arm a click after drag handoff.

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = self.theme
        # A drag pixmap is grabbed without the scroll area's background.
        p.fillRect(self.rect(), QColor(theme["bg"]))
        accent = QColor(theme["accent"])
        ink = QColor(theme["text"])
        muted = QColor(theme["muted"])
        edge = QColor(theme["subtle_border"])
        if not self.isEnabled():
            fill = theme["bg"]
            ink = QColor(theme["disabled"])
        elif self.isDown() or (self.isChecked() and self._hovering):
            fill = theme["selected"]
            ink = QColor(theme["selected_text"])
        elif self.isChecked():
            fill = theme["added"]
        elif self._hovering:
            fill = theme["card"]
            ink = QColor(theme["card_text"])
        else:
            fill = theme["bg"]
        p.setPen(QPen(accent if self._hovering else edge, 1))
        p.setBrush(QColor(fill))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 6, 6)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(edge, 0))
        p.drawLine(_INSET, _PREVIEW_HEIGHT, self.width() - _INSET, _PREVIEW_HEIGHT)

        self._paint_preview(p, ink, edge, muted, accent)
        self._paint_footer(p, ink, muted, accent)

    def _thumbnail_ready(self, image):
        self._thumbnail = image
        self.update()

    def _paint_preview(self, p, ink, edge, muted, accent):
        if (self._thumbnail is None and (self.pid == registry.PICKER
                or registry.is_wheel_panel(self.pid) or registry.lab_panel_mode(self.pid))):
            if self._thumbnail_pool is None:
                from ui.picker_prewarm import PrewarmPool
                self._thumbnail_pool = PrewarmPool(self)
                self._thumbnail_pool.finished.connect(self._thumbnail_ready)
                self._thumbnail_pool.submit(self.pid, _draw_thumbnail)
            return
        # Wide ramps and swatches need space below the corner badges. The
        # wheels and LAB plane have room on either side at their normal size.
        scale = min((self.width() - 2 * _INSET) / 128, (_PREVIEW_HEIGHT - 8) / 72)
        center_y = _PREVIEW_HEIGHT / 2
        if (self.face or self.floating) and self.category != registry.PICKER_CATEGORY:
            center_y += _CONTROL / 2
            scale = min(scale, 1.0)
        p.save()
        if not self.isEnabled():
            p.setOpacity(.42)
        p.translate(self.width() / 2, center_y)
        p.scale(scale, scale)
        p.translate(-64, -36)
        if registry.is_color_group_panel(self.pid):
            store = self.library._color_groups_store()
            _preview_color_group(p, store, registry.color_group_id(self.pid), ink, edge)
        else:
            _preview(p, self.pid, ink, edge, cfg=getattr(self.library._main, "cfg", None),
                     thumbnail=self._thumbnail)
        p.restore()

        if self.face:
            theme = self.theme
            badge = QRectF(4, 4, p.fontMetrics().horizontalAdvance(self.face) + 8, _CONTROL)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme["selected"] if self.face_active else theme["bg"]))
            p.drawRoundedRect(badge, 4, 4)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QColor(theme["selected_text"]) if self.face_active else muted)
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, self.face)
        if self.floating:
            x = self.width() - _INSET - _CONTROL // 2
            p.setPen(QPen(accent, 1.5))
            p.drawLine(x - 4, 17, x + 4, 9)
            p.drawLine(x - 2, 9, x + 4, 9)
            p.drawLine(x + 4, 9, x + 4, 15)

    def _paint_footer(self, p, ink, muted, accent):
        x = _INSET + _CONTROL // 2
        y = _PREVIEW_HEIGHT + _FOOTER_HEIGHT // 2
        if not self.isEnabled():
            p.setPen(QPen(ink, 1.4))
            p.drawArc(QRectF(x - 3, y - 6, 6, 8), 0, 180 * 16)
            p.drawRoundedRect(QRectF(x - 5, y - 2, 10, 7), 1, 1)
        elif self.isChecked():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(accent)
            p.drawEllipse(QPointF(x, y), 6, 6)
            p.setPen(QPen(QColor(readable_ink(accent.name())), 1.5))
            p.drawLine(x - 3, y, x - 1, y + 2)
            p.drawLine(x - 1, y + 2, x + 3, y - 2)
        else:
            p.setPen(QPen(accent if self._hovering else muted, 1.5))
            p.drawLine(x - 4, y, x + 4, y)
            p.drawLine(x, y - 4, x, y + 4)

        p.setPen(ink)
        left = _INSET + _CONTROL
        width = max(0, self.width() - 2 * left)
        label = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, width)
        p.drawText(QRectF(left, _PREVIEW_HEIGHT, width, _FOOTER_HEIGHT), Qt.AlignmentFlag.AlignCenter, label)


class ModuleLibrary(QWidget):
    """Grouped cards for either editor. All signals carry canonical registry IDs."""

    toggled = pyqtSignal(str)
    hovered = pyqtSignal(str)  # Empty on leave.
    customize = pyqtSignal(str)
    dragStarted = pyqtSignal(str, QPoint)  # Current global cursor position.

    def __init__(self, main, parent=None, *, initial_refresh=True):
        super().__init__(parent)
        self._main = main
        self._category = "all"
        self._theme = None
        self.setObjectName("moduleLibrary")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 0)
        layout.setSpacing(3)
        row = QHBoxLayout()
        row.setSpacing(1)
        layout.addLayout(row)
        self._group = QButtonGroup(self)
        self._filters = {}
        for key in _FILTERS:
            button = _Filter(self)
            button.setObjectName("filter_" + key)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setCheckable(True)
            button.setFixedHeight(_CONTROL)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self._group.addButton(button)
            button.clicked.connect(lambda checked, k=key: self._select(k))
            self._filters[key] = button
            row.addWidget(button, 1)
        self._filters["all"].setChecked(True)

        self._scroll = QScrollArea(self)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self._scroll, 1)
        body = QWidget()
        self._grid = QGridLayout(body)
        self._grid.setContentsMargins(4, 0, 4, 4)
        self._grid.setSpacing(_INSET)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._grid.setColumnStretch(0, 1)
        self._grid.setColumnStretch(1, 1)
        self._scroll.setWidget(body)
        body.setAutoFillBackground(False)
        self._scroll.viewport().setAutoFillBackground(False)
        self._empty = QLabel(body)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setMargin(6)
        self.local = getattr(main, "floating_scope", False)
        self.modules = {pid: _MODULES[pid] for pid in registry.library_ids()}
        self._sections = {key: _Section(body) for key in registry.MODULE_CATEGORIES}
        self._cards = {pid: _Card(pid, self) for pid in self.modules}
        self._cg_actions = [
            _ActionCard("new_group", self),
            _ActionCard("import_palette", self),
        ]
        self._cg_actions[0].clicked.connect(self._create_color_group)
        self._cg_actions[1].clicked.connect(self._import_color_palettes)
        self._cg_subscribed = None
        self._subscribe_color_groups()
        self._layout_sections = None
        if initial_refresh:
            self.refresh()
        on_language_change(self.refresh)

    def _color_groups_store(self):
        owner = getattr(self._main, "owner", None) or self._main
        store = getattr(owner, "color_groups_store", None)
        if store is None:
            fn = getattr(owner, "ensure_color_groups_store", None)
            if callable(fn):
                store = fn()
        return store

    def _subscribe_color_groups(self):
        store = self._color_groups_store()
        if store is not None and store is not self._cg_subscribed:
            store.subscribe(self._on_cg_store_changed)
            self._cg_subscribed = store
            cb = self._on_cg_store_changed
            self.destroyed.connect(
                lambda _obj=None, s=store, c=cb: s.unsubscribe(c)
            )

    def _on_cg_store_changed(self, _groups, _active_id):
        self.refresh()

    def _create_color_group(self):
        store = self._color_groups_store()
        if store is not None:
            store.create_group(None, activate=True)

    def _import_color_palettes(self):
        from PyQt6.QtWidgets import QFileDialog, QMessageBox
        from core.swatch_formats import import_palettes_file

        store = self._color_groups_store()
        if store is None:
            return
        flt = i18n.tr(
            "所有支持的色板 (*.ase *.aco *.cls *.gpl *.json);;"
            "Adobe 色板交换 (*.ase);;"
            "Photoshop 色板 (*.aco);;"
            "CLIP STUDIO PAINT 色板 (*.cls);;"
            "GIMP 色板 (*.gpl);;"
            "Colorink 色板 (*.json)"
        )
        path, _ = QFileDialog.getOpenFileName(self, i18n.tr("导入色板"), "", flt)
        if not path:
            return
        try:
            incoming = import_palettes_file(path)
            store.import_groups(incoming)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入色板"), str(exc))

    def _sync_dynamic_cards(self):
        store = self._color_groups_store()
        if store is not None:
            registry.register_color_groups(store.groups)
        dyn_ids = set(registry.dynamic_color_group_ids())
        stale = [pid for pid in list(self._cards) if registry.is_color_group_panel(pid) and pid not in dyn_ids]
        changed = bool(stale)
        for pid in stale:
            card = self._cards.pop(pid)
            card.hide()
            card.setParent(None)
            card.deleteLater()
        for pid in registry.dynamic_color_group_ids():
            if pid not in self._cards:
                self._cards[pid] = _Card(pid, self)
                changed = True
        if changed:
            self._layout_sections = None

    def sizeHint(self):
        return QSize(312, 450)

    def _select(self, category):
        self._category = category
        self._scroll.verticalScrollBar().setValue(0)
        self._filter_cards()

    def drag_preview(self, pid):
        # A hidden panel may not even have a parent yet. Grab the library
        # card, not a live widget that needs to be laid out first.
        return self._cards[pid].grab()

    def _filter_cards(self):
        raw_sections = {}
        show_cg_actions = self._category in ("all", registry.COLOR_GROUP_CATEGORY)
        for btn in self._cg_actions:
            btn.setVisible(show_cg_actions)
        for card in self._cards.values():
            category = card.category
            shown = self._category in ("all", category) or (
                self._category == "added" and card.isChecked()
            )
            card.setVisible(shown)
            if shown:
                # Added is one continuous grid, even for sparse mixed categories.
                key = "added" if self._category == "added" else category
                raw_sections.setdefault(key, []).append(card)
        if show_cg_actions:
            cg_cards = raw_sections.get(registry.COLOR_GROUP_CATEGORY, [])
            raw_sections[registry.COLOR_GROUP_CATEGORY] = [*self._cg_actions, *cg_cards]

        # Preserve canonical tab order (Pickers -> Sliders -> Tools -> Groups).
        order = (*registry.MODULE_CATEGORIES, "added")
        sections = {key: raw_sections[key] for key in order if key in raw_sections}
        for key, cards in raw_sections.items():
            if key not in sections:
                sections[key] = cards

        if sections == self._layout_sections:
            return
        self._layout_sections = sections
        # Detach layout items, never the live buttons or their drag/hover state.
        while self._grid.count():
            self._grid.takeAt(0)
        for key, heading in self._sections.items():
            heading.setVisible(key in sections)
        self._empty.setVisible(not sections)
        if not sections:
            self._grid.addWidget(self._empty, 0, 0, 1, 2)
        row = 0
        for key, cards in sections.items():
            if key in self._sections:
                self._grid.addWidget(self._sections[key], row, 0, 1, 2)
                row += 1
            for index, card in enumerate(cards):
                self._grid.addWidget(card, row + index // 2, index % 2)
            row += (len(cards) + 1) // 2

    def _apply_theme(self):
        theme = workspace_theme(self._main)
        theme["added"] = blend_colors(theme["bg"], theme["selected"], .45)
        if theme == self._theme:
            return
        self._theme = theme
        for heading in self._sections.values():
            heading.rule = QColor(theme["subtle_border"])
        from ui.dialog_theme import dialog_qss

        self.setStyleSheet(f"""
            #moduleLibrary {{ background: {theme["bg"]}; }}
            QScrollArea, QLabel {{ background: transparent; color: {theme["channel_text"]}; }}
            QToolButton {{ background: transparent; color: {theme["muted"]};
                           border: none; padding: 0 0 2px 0; }}
            QToolButton:hover, QToolButton:checked {{ color: {theme["accent"]}; }}
            {vertical_scrollbar_qss(theme["groove_border"], theme["channel_text"])}
            {dialog_qss(bg=theme["bg"], bar_bg=theme["bar_bg"], accent=theme["accent"], font_size=12)}
        """)

    def refresh(self):
        """Re-read host state, theme and language without resetting the active filter."""
        self._subscribe_color_groups()
        self._sync_dynamic_cards()
        self._apply_theme()
        self.setAccessibleName(_tr("模块库", "Module library"))
        self._scroll.setAccessibleName(self.accessibleName())
        self._empty.setText(_tr("尚未添加模块", "No modules added yet"))
        for btn in self._cg_actions:
            btn.sync_labels()
        for key, button in self._filters.items():
            name = _tr(*_FILTERS[key])
            if key in self._sections:
                self._sections[key].setText(name)
            button.setText(name)
            button.setAccessibleName(name)
            button.setToolTip(_tr("筛选：", "Filter: ") + name)
        groups = flip.groups(getattr(self._main, "cfg", {}), floating=self.local)
        state = self._main.library_state() if hasattr(self._main, "library_state") else self._main
        locked = getattr(state, "module_locked", None)
        for pid, card in self._cards.items():
            card.sync(
                self._theme, state.workspace_visible(pid), state.workspace_floating(pid),
                locked(pid) if locked else False, groups,
            )
        self._filter_cards()


from core import perf_trace as _perf
if _perf.ENABLED:
    _perf.instrument(ModuleLibrary, "refresh")
