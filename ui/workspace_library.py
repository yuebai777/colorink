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
        (324, 78, 59),
        ((0, 360), (0, 100), (0, 100)),
        lambda h, s, l: colors.hsl_to_rgb(h, l, s),
    ),
    "LAB": ((72, 17, 52), ((0, 100), (-128, 127), (-128, 127)), colors.lab_to_rgb),
    "OKLab": ((0.69, -0.10, -0.06), ((0, 1), (-0.4, 0.4), (-0.4, 0.4)), colors.oklab_to_rgb),
    "OKLCh": ((0.70, 0.16, 298), ((0, 1), (0, 0.321), (0, 360)), colors.oklch_to_rgb),
}


@cache
def _ramps(group):
    values, limits, convert = _SLIDERS[group]
    rows = []
    for i, (low, high) in enumerate(limits):
        ramp = QLinearGradient(4, 0, 124, 0)
        sample = list(values)
        for step in range(37):
            sample[i] = low + (high - low) * step / 36
            rgb = convert(*sample)
            ramp.setColorAt(step / 36, QColor(*(max(0, min(255, round(c))) for c in rgb)))
        rows.append((ramp, (values[i] - low) / (high - low)))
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


def _preview(p, pid, ink, edge):
    """Draw in the same 128 × 72 space for library cards and face-board icons."""
    p.setPen(Qt.PenStyle.NoPen)
    if pid == registry.PICKER or registry.is_wheel_panel(pid):
        rect, image, angle = _wheel_slice(registry.wheel_panel_key(pid) or "hsv")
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
        p.drawImage(QRectF(26, 5, 62, 62), _lab_plane(mode))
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
    elif pid == registry.SWATCH_BAR:
        p.setPen(QPen(edge, 1))
        p.setBrush(QColor("#60c9ce"))
        p.drawEllipse(60, 19, 46, 46)
        p.setPen(QPen(ink, 2))
        p.setBrush(QColor("#fd8862"))
        p.drawEllipse(22, 7, 46, 46)
    else:
        for row, (ramp, pos) in enumerate(_ramps(registry.group_of(pid))):
            y = 16 + row * 20
            p.setPen(QPen(edge, 1))
            p.setBrush(ramp)
            p.drawRoundedRect(QRectF(4, y - 7, 120, 14), 4, 4)
            _marker(p, 4 + pos * 120, y)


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


class _Card(QAbstractButton):
    def __init__(self, pid, library):
        super().__init__(library._scroll.widget())
        self.pid = pid
        self.category = registry.WORKSPACE_MODULES[pid].category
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

    def _paint_preview(self, p, ink, edge, muted, accent):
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
        _preview(p, self.pid, ink, edge)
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

    def __init__(self, main, parent=None):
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
        self._layout_sections = None
        self.refresh()
        on_language_change(self.refresh)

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
        sections = {}
        for card in self._cards.values():
            category = card.category
            shown = self._category in ("all", category) or (
                self._category == "added" and card.isChecked()
            )
            card.setVisible(shown)
            if shown:
                # Added is one continuous grid, even for sparse mixed categories.
                key = "added" if self._category == "added" else category
                sections.setdefault(key, []).append(card)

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
        self.setStyleSheet(f"""
            #moduleLibrary {{ background: {theme["bg"]}; }}
            QScrollArea, QLabel {{ background: transparent; color: {theme["channel_text"]}; }}
            QToolButton {{ background: transparent; color: {theme["muted"]};
                           border: none; padding: 0 0 2px 0; }}
            QToolButton:hover, QToolButton:checked {{ color: {theme["accent"]}; }}
            {vertical_scrollbar_qss(theme["groove_border"], theme["channel_text"])}
        """)

    def refresh(self):
        """Re-read host state, theme and language without resetting the active filter."""
        self._apply_theme()
        self.setAccessibleName(_tr("模块库", "Module library"))
        self._scroll.setAccessibleName(self.accessibleName())
        self._empty.setText(_tr("尚未添加模块", "No modules added yet"))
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
