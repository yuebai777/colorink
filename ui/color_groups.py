"""Named color groups (palettes) panel for Colorink.

Design highlights
-----------------
* Always renders groups stacked cleanly with a simple group name bar (no
  dropdown/tab switcher and no permanent '+' / '...' toolbar buttons).
* Double-click any group name to rename it; right-click for quick actions.
  Group creation, ordering, import/export, and grid layout live in
  ``Edit workspace → Color groups``.
* Fully theme-aware: accent, header tint, border color, text, and corner
  radius all come from the window's active theme (never hardcoded blue).
* Popup rename editor uses 4 reliable exits (Enter, Esc, explicit ✓ / ✕,
  and an app-level outside-click filter that closes even when clicking a
  ``WS_EX_NOACTIVATE`` Colorink window).
* Fixed visible height determined by ``colorGroupsRows`` with internal scroll.
"""

from __future__ import annotations

import os
import re

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from core.color_groups import (
    DEFAULT_COLS,
    DEFAULT_ROWS,
    MAX_COLOR_NAME_LEN,
    MAX_COLS,
    MAX_GROUP_NAME_LEN,
    MAX_ROWS,
    MIN_COLS,
    MIN_ROWS,
    ColorGroupsStore,
    format_entry_hex,
    is_empty_entry,
    parse_hex_colors,
    sanitize_cols,
    sanitize_rows,
)
from core.swatch_formats import SUPPORTED_EXTENSIONS, export_palettes_file, import_palettes_file
from ui.color_context_menu import format_css_values
from ui.color_model import Color

_DEFAULT_ACCENT = QColor("#5a94e2")
_DRAG_THRESHOLD = 5
_UNDO_TIMEOUT_MS = 5000
_SOURCE_CHANNELS = {
    "rgb": ("r", "g", "b"),
    "cmyk": ("c", "m", "y", "k"),
    "hsv": ("h", "s", "v"),
    "vhsv": ("h", "s", "v"),
    "hls": ("h", "l", "s"),
    "lab": ("l", "a", "b"),
    "oklab": ("L", "a", "b"),
    "oklch": ("L", "C", "h"),
}


def entry_to_color(entry: dict) -> Color | None:
    """Reconstruct a high-precision ``Color`` from a palette entry."""
    if not isinstance(entry, dict) or is_empty_entry(entry):
        return None
    src = entry.get("s")
    vals = entry.get("v")
    if isinstance(src, str) and isinstance(vals, (list, tuple)):
        channels = _SOURCE_CHANNELS.get(src.lower())
        if channels and len(vals) >= len(channels):
            try:
                return Color.from_space(src.lower(), tuple(float(vals[i]) for i in range(len(channels))))
            except Exception:
                pass
    rgb = entry.get("rgb")
    if isinstance(rgb, (list, tuple)) and len(rgb) >= 3:
        try:
            return Color.from_space("rgb", (float(rgb[0]), float(rgb[1]), float(rgb[2])))
        except Exception:
            return None
    return None


def _is_light(color: QColor) -> bool:
    return (0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()) > 150


def ensure_palette_extension(path: str, selected_filter: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in SUPPORTED_EXTENSIONS:
        return path
    for candidate in (".ase", ".aco", ".cls", ".gpl", ".json"):
        if f"*{candidate}" in selected_filter:
            return path + candidate
    return path + ".ase"


def safe_palette_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", (name or "").strip()).strip(". ")
    return cleaned or "colorink_palette"


class _NamePopup(QFrame):
    """Activatable popup input with guaranteed 4-way dismissal."""

    committed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(
        self,
        *,
        text: str,
        placeholder: str,
        max_len: int,
        bg: QColor,
        border: QColor,
        fg: QColor,
        accent: QColor = _DEFAULT_ACCENT,
        radius: int = 1,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._done = False
        self._app_filter_installed = False

        self._edit = QLineEdit(self)
        self._edit.setText(text)
        self._edit.setPlaceholderText(placeholder)
        self._edit.setMaxLength(max_len)
        self._edit.returnPressed.connect(self._commit)
        self._edit.installEventFilter(self)

        self._btn_ok = QPushButton("✓", self)
        self._btn_ok.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ok.setFixedSize(20, 20)
        self._btn_ok.clicked.connect(self._commit)

        self._btn_cancel = QPushButton("✕", self)
        self._btn_cancel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.setFixedSize(20, 20)
        self._btn_cancel.clicked.connect(self._cancel)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 2, 2, 2)
        lay.setSpacing(2)
        lay.addWidget(self._edit, 1)
        lay.addWidget(self._btn_ok)
        lay.addWidget(self._btn_cancel)

        r = max(0, min(6, int(radius)))
        self.setStyleSheet(
            f"_NamePopup {{ background: {bg.name()}; border: 1px solid {accent.name()}; border-radius: {r}px; }}"
            f"QLineEdit {{ background: {bg.name()}; color: {fg.name()}; "
            f"border: none; padding: 1px 2px; font-size: 11px; "
            f"selection-background-color: {accent.name()}; selection-color: #ffffff; }}"
            f"QPushButton {{ background: transparent; color: {fg.name()}; "
            f"border: 1px solid {border.name()}; border-radius: {r}px; "
            f"font-size: 10px; font-weight: bold; padding: 0; }}"
            f"QPushButton:hover {{ border-color: {accent.name()}; color: {accent.name()}; }}"
        )
        self.resize(210, 26)

    def show_at(self, global_pos: QPoint, width: int = 210) -> None:
        width = max(165, min(300, int(width)))
        self.resize(width, 26)
        screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        x, y = global_pos.x(), global_pos.y()
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left(), min(x, geo.right() - width))
            y = max(geo.top(), min(y, geo.bottom() - self.height()))
        self.move(x, y)
        app = QApplication.instance()
        if app is not None and not self._app_filter_installed:
            app.installEventFilter(self)
            self._app_filter_installed = True
        self.show()
        self.raise_()
        self.activateWindow()
        self._edit.setFocus(Qt.FocusReason.PopupFocusReason)
        self._edit.selectAll()

    def _remove_app_filter(self) -> None:
        if self._app_filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._app_filter_installed = False

    def _commit(self) -> None:
        if self._done:
            return
        self._done = True
        self._remove_app_filter()
        value = self._edit.text().strip()
        self.committed.emit(value)
        self.hide()
        self.close()

    def _cancel(self) -> None:
        if self._done:
            return
        self._done = True
        self._remove_app_filter()
        self.cancelled.emit()
        self.hide()
        self.close()

    def closeEvent(self, event) -> None:
        self._remove_app_filter()
        super().closeEvent(event)

    def eventFilter(self, obj, event):
        if obj is self._edit and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._cancel()
                return True
        elif self._app_filter_installed and event.type() == QEvent.Type.MouseButtonPress:
            gpos = event.globalPosition().toPoint()
            if not self.frameGeometry().contains(gpos):
                self._commit()
                return False
        return super().eventFilter(obj, event)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            QTimer.singleShot(80, self._commit_if_still_inactive)
        super().changeEvent(event)

    def _commit_if_still_inactive(self) -> None:
        if self._done or self.isActiveWindow():
            return
        if QApplication.activeWindow() is self:
            return
        self._commit()


class _GroupSwatchCell(QWidget):
    """Single swatch, blank divider spacer, or trailing '+' cell."""

    clicked = pyqtSignal(str, int)
    add_clicked = pyqtSignal(str)
    context_requested = pyqtSignal(str, int, QPoint)
    drag_started = pyqtSignal(str, int, QPoint)
    drag_moved = pyqtSignal(QPoint)
    drag_finished = pyqtSignal(QPoint)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self._group_id = ""
        self._index = -1
        self._is_add = False
        self._is_spacer = False
        self._entry: dict | None = None
        self._color = QColor()
        self._hovered = False
        self._active_match = False
        self._flash = False
        self._drag_target = False
        self._border = QColor("#888888")
        self._text = QColor("#eeeeee")
        self._accent = QColor(_DEFAULT_ACCENT)
        self._inner_bevel = QColor()
        self._chrome_style = "default"
        self._radius = 0
        self._press_pos: QPoint | None = None
        self._dragging = False

    def configure_color(
        self,
        group_id: str,
        index: int,
        entry: dict,
        *,
        active_match: bool = False,
        flash: bool = False,
        border: QColor,
        text: QColor,
        accent: QColor,
        radius: int = 0,
        chrome_style: str = "default",
        inner_bevel: QColor | None = None,
    ) -> None:
        self._group_id = group_id
        self._index = index
        self._is_add = False
        self._is_spacer = is_empty_entry(entry)
        self._entry = entry
        self._border = QColor(border)
        self._text = QColor(text)
        self._accent = QColor(accent)
        self._chrome_style = chrome_style
        self._inner_bevel = QColor(inner_bevel) if inner_bevel is not None else QColor()
        self._radius = max(0, min(4, int(radius)))
        if self._is_spacer:
            self._color = QColor()
            self._active_match = False
            self._flash = False
            self.setToolTip(i18n.tr("空白格（分隔）· 右键可填充当前色或删除"))
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            return
        rgb = entry.get("rgb", (0, 0, 0))
        self._color = QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]))
        self._active_match = active_match
        self._flash = flash
        hex_str = format_entry_hex(entry)
        name = entry.get("name", "")
        tip = f"{name}  {hex_str}" if name else f"{hex_str}  rgb({self._color.red()}, {self._color.green()}, {self._color.blue()})"
        self.setToolTip(tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()

    def configure_add(
        self,
        group_id: str,
        *,
        border: QColor,
        text: QColor,
        accent: QColor,
        radius: int = 0,
        tooltip: str,
    ) -> None:
        self._group_id = group_id
        self._index = -1
        self._is_add = True
        self._is_spacer = False
        self._entry = None
        self._color = QColor()
        self._active_match = False
        self._flash = False
        self._border = QColor(border)
        self._text = QColor(text)
        self._accent = QColor(accent)
        self._radius = max(0, min(4, int(radius)))
        self.setToolTip(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()

    def set_drag_target(self, active: bool) -> None:
        if self._drag_target != active:
            self._drag_target = active
            self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.globalPosition().toPoint()
            self._dragging = False
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton and not self._is_add and self._index >= 0:
            self.context_requested.emit(self._group_id, self._index, event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._press_pos is not None and not self._is_add and (event.buttons() & Qt.MouseButton.LeftButton):
            gpos = event.globalPosition().toPoint()
            if not self._dragging and (gpos - self._press_pos).manhattanLength() >= _DRAG_THRESHOLD:
                self._dragging = True
                self.drag_started.emit(self._group_id, self._index, gpos)
            if self._dragging:
                self.drag_moved.emit(gpos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._press_pos is not None:
            gpos = event.globalPosition().toPoint()
            was_dragging = self._dragging
            self._press_pos = None
            self._dragging = False
            if was_dragging:
                self.drag_finished.emit(gpos)
            elif self._is_add:
                self.add_clicked.emit(self._group_id)
            elif self._index >= 0 and not self._is_spacer:
                self.clicked.emit(self._group_id, self._index)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        dpr = self.devicePixelRatioF()
        if dpr <= 0:
            dpr = 1.0
        p.scale(1.0 / dpr, 1.0 / dpr)
        dev_w = max(1, int(round(self.width() * dpr)))
        dev_h = max(1, int(round(self.height() * dpr)))
        is_dark_ui = _is_light(self._text)
        # Keep the crisp 1px #7f7f7f grid seam matching History/CSP across all 4 styles.
        seam = QColor(127, 127, 127)
        accent = self._accent

        if self._is_add:
            # Empty sharp square with shared 1px seam + crisp centered '+' glyph.
            faint_seam = QColor(seam)
            faint_seam.setAlpha(150)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(faint_seam)
            p.drawRect(QRectF(dev_w - 1, 0, 1, dev_h))
            p.drawRect(QRectF(0, dev_h - 1, dev_w, 1))
            plus_color = QColor(accent) if self._hovered else QColor(self._text)
            if not self._hovered:
                plus_color.setAlpha(175)
            p.setPen(QPen(plus_color, max(1.0, round(1.4 * dpr))))
            cx, cy = (dev_w - 1) / 2.0, (dev_h - 1) / 2.0
            half = max(3.0 * dpr, min(dev_w, dev_h) * 0.22)
            p.drawLine(QPointF(cx - half, cy), QPointF(cx + half, cy))
            p.drawLine(QPointF(cx, cy - half), QPointF(cx, cy + half))
            p.end()
            return

        if self._is_spacer:
            # Continuous SAI2-style transparency checkerboard for blank divider slots.
            chk_a = QColor(47, 47, 47) if is_dark_ui else QColor(246, 246, 246)
            chk_b = QColor(64, 64, 64) if is_dark_ui else QColor(224, 224, 224)
            step = max(3, int(round(5 * dpr)))
            ox = int(round(self.x() * dpr))
            oy = int(round(self.y() * dpr))
            p.setPen(Qt.PenStyle.NoPen)
            p.fillRect(QRectF(0, 0, dev_w, dev_h), chk_a)
            p.setBrush(chk_b)
            # Align check phase to canvas coordinates so adjacent spacers form one seamless strip.
            start_y = -(oy % step)
            start_x = -(ox % step)
            row_idx_base = oy // step
            col_idx_base = ox // step
            ry = start_y
            r_off = 0
            while ry < dev_h:
                cy0 = max(0, ry)
                cy1 = min(dev_h, ry + step)
                if cy1 > cy0:
                    rx = start_x
                    c_off = 0
                    while rx < dev_w:
                        if ((row_idx_base + r_off) + (col_idx_base + c_off)) & 1:
                            cx0 = max(0, rx)
                            cx1 = min(dev_w, rx + step)
                            if cx1 > cx0:
                                p.drawRect(QRectF(cx0, cy0, cx1 - cx0, cy1 - cy0))
                        rx += step
                        c_off += 1
                ry += step
                r_off += 1
            if self._drag_target or self._hovered:
                ring = QColor(accent)
                w = max(2, int(round(2 * dpr)))
                p.setBrush(ring)
                p.drawRect(QRectF(0, 0, dev_w, w))
                p.drawRect(QRectF(0, dev_h - w, dev_w, w))
                p.drawRect(QRectF(0, 0, w, dev_h))
                p.drawRect(QRectF(dev_w - w, 0, w, dev_h))
            p.end()
            return

        # 1) Sharp solid fill (zero corner radius, zero double gap).
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        p.drawRect(QRectF(0, 0, dev_w - 1, dev_h - 1))

        # 2) Shared 1 physical-pixel grid seam on right + bottom edges.
        p.setBrush(seam)
        p.drawRect(QRectF(dev_w - 1, 0, 1, dev_h))
        p.drawRect(QRectF(0, dev_h - 1, dev_w, 1))

        # 3) Crisp 2px selection / hover / drag frame matching ColorHistoryWidget.
        frame_color = None
        if self._flash or self._drag_target or self._hovered:
            frame_color = QColor(accent)
        elif self._active_match:
            frame_color = QColor(220, 40, 40)
        if frame_color is not None:
            w = max(2, int(round(2 * dpr)))
            p.setBrush(frame_color)
            p.drawRect(QRectF(0, 0, dev_w, w))
            p.drawRect(QRectF(0, dev_h - w, dev_w, w))
            p.drawRect(QRectF(0, 0, w, dev_h))
            p.drawRect(QRectF(dev_w - w, 0, w, dev_h))
        p.end()


class _GroupHeaderLabel(QWidget):
    """Minimal group title bar: double-click name text to rename, click arrow or blank space to collapse."""

    toggle_collapse = pyqtSignal(str)
    rename_requested = pyqtSignal(str, QPoint)
    menu_requested = pyqtSignal(str, QPoint)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self._group_id = ""
        self._name = ""
        self._count = 0
        self._collapsed = False
        self._hovered = False
        self._drag_target = False
        self._text = QColor("#eeeeee")
        self._border = QColor("#555555")
        self._accent = QColor(_DEFAULT_ACCENT)
        self._header_bg = QColor()
        self._scale = 1.0
        self._chrome_style = "default"
        self._radius = 0
        self._inner_bevel = QColor()
        self._text_hit_rect = QRectF()

    def _compute_text_layout(self) -> tuple[QFont, QRectF, str, QRectF]:
        font = QFont(self.font())
        font.setPointSize(max(8, int(round(8.5 * self._scale))))
        font.setBold(True)
        w = float(self.width())
        h = float(self.height())
        right_reserve = 40.0 if self._count > 0 else 6.0
        text_rect = QRectF(15.0, 0.0, max(10.0, w - 15.0 - right_reserve), h)
        fm = QFontMetrics(font)
        elided = fm.elidedText(self._name, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        hit_w = float(fm.horizontalAdvance(elided)) if elided else 0.0
        hit_rect = QRectF(text_rect.left(), 0.0, hit_w, h)
        return font, text_rect, elided, hit_rect

    def _is_on_text(self, pos: QPointF) -> bool:
        _, _, _, hit_rect = self._compute_text_layout()
        self._text_hit_rect = hit_rect
        if hit_rect.width() <= 0:
            return False
        return (
            hit_rect.left() <= pos.x() < hit_rect.right()
            and 0.0 <= pos.y() <= float(self.height())
        )

    def configure(
        self,
        group_id: str,
        name: str,
        count: int,
        *,
        collapsed: bool,
        text: QColor,
        border: QColor,
        accent: QColor,
        header_bg: QColor,
        scale: float,
        chrome_style: str = "default",
        radius: int = 0,
        inner_bevel: QColor | None = None,
    ) -> None:
        self._group_id = group_id
        self._name = name
        self._count = count
        self._collapsed = collapsed
        self._text = QColor(text)
        self._border = QColor(border)
        self._accent = QColor(accent)
        self._header_bg = QColor(header_bg)
        self._scale = scale
        self._chrome_style = chrome_style if chrome_style in ("default", "ps", "sai", "csp") else "default"
        self._radius = max(0, min(4, int(radius)))
        self._inner_bevel = QColor(inner_bevel) if inner_bevel is not None else QColor()
        self._text_hit_rect = self._compute_text_layout()[3]
        self.setToolTip(i18n.tr("双击组名重命名 · 点击箭头或空白折叠 · 右键菜单"))
        self.update()

    def set_drag_target(self, active: bool) -> None:
        if self._drag_target != active:
            self._drag_target = active
            self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.unsetCursor()
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:
        cursor = (
            Qt.CursorShape.IBeamCursor
            if self._is_on_text(event.position())
            else Qt.CursorShape.PointingHandCursor
        )
        if self.cursor().shape() != cursor:
            self.setCursor(cursor)
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.menu_requested.emit(self._group_id, event.globalPosition().toPoint())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._is_on_text(event.position()):
                self.toggle_collapse.emit(self._group_id)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._is_on_text(event.position()):
                self.rename_requested.emit(self._group_id, self.mapToGlobal(QPoint(0, 0)))
            else:
                self.toggle_collapse.emit(self._group_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        rect = QRectF(self.rect())
        style = self._chrome_style
        if self._header_bg.alpha() > 0:
            if style == "default" and self._radius > 0:
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self._header_bg)
                r = float(min(3, self._radius))
                p.drawRoundedRect(rect, r, r)
                if not self._collapsed:
                    # Keep bottom edge flat against the swatch grid when expanded.
                    p.drawRect(QRectF(rect.x(), rect.center().y(), rect.width(), rect.height() / 2.0))
                p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            else:
                p.fillRect(rect, self._header_bg)
        if style == "ps":
            # Subtle top edge highlight inside the surface-matched PS header strip.
            hi = QColor(255, 255, 255, 95 if _is_light(self._header_bg) else 26)
            p.fillRect(QRectF(0, 0, rect.width(), 1), hi)
        elif style == "csp" and not self._collapsed:
            # Subtle left accent tick inside CSP's inset header bar.
            tick = QColor(self._accent)
            tick.setAlpha(155 if self._hovered else 110)
            p.fillRect(QRectF(0, 3, 2, max(4.0, rect.height() - 6)), tick)

        if self._drag_target:
            p.setPen(QPen(self._accent, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
        elif self._hovered:
            tint = QColor(self._accent)
            tint.setAlpha(28)
            p.fillRect(rect, tint)

        # Guarantee readable arrow/title/count even on split-polarity custom themes.
        eff_text = QColor(self._text)
        if self._header_bg.alpha() >= 180 and _is_light(self._header_bg) == _is_light(eff_text):
            eff_text = QColor("#1e1e1e" if _is_light(self._header_bg) else "#efefef")

        arrow_color = QColor(eff_text)
        arrow_color.setAlpha(190)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(arrow_color)
        cy = rect.center().y()
        if self._collapsed:
            tri = QPolygonF([QPointF(5, cy - 3.5), QPointF(10, cy), QPointF(5, cy + 3.5)])
        else:
            tri = QPolygonF([QPointF(4, cy - 2.5), QPointF(11, cy - 2.5), QPointF(7.5, cy + 3)])
        p.drawPolygon(tri)

        font, text_rect, elided, hit_rect = self._compute_text_layout()
        self._text_hit_rect = hit_rect
        p.setFont(font)
        p.setPen(eff_text)
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

        if self._count > 0:
            cfont = QFont(font)
            cfont.setBold(False)
            cfont.setPointSize(max(7, int(round(7.5 * self._scale))))
            p.setFont(cfont)
            muted = QColor(eff_text)
            muted.setAlpha(140)
            p.setPen(muted)
            p.drawText(
                QRectF(rect.width() - 36, 0, 30, rect.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                str(self._count),
            )

        if style == "ps":
            # PS runs the darker header band directly into the swatch grid without a divider.
            pass
        elif style == "sai":
            # SAI draws a crisp separator line with an inner highlight/shadow bevel edge.
            div = QColor(self._border)
            div.setAlpha(220)
            p.setPen(QPen(div, 1))
            y = int(rect.height() - 1)
            p.drawLine(QPoint(0, y), QPoint(int(rect.width() - 1), y))
            if self._inner_bevel.isValid() and rect.height() >= 4:
                bevel = QColor(self._inner_bevel)
                bevel.setAlpha(185)
                p.setPen(QPen(bevel, 1))
                p.drawLine(QPoint(0, 0), QPoint(int(rect.width() - 1), 0))
        elif style == "csp":
            # CSP inset header sits above a crisp full-width 1px panel rule.
            div = QColor(self._border)
            div.setAlpha(210)
            p.setPen(QPen(div, 1))
            y = int(rect.height() - 1)
            p.drawLine(QPoint(0, y), QPoint(int(rect.width() - 1), y))
        else:
            div = QColor(self._border)
            div.setAlpha(75)
            p.setPen(QPen(div, 1))
            p.drawLine(QPoint(1, int(rect.height() - 1)), QPoint(int(rect.width() - 2), int(rect.height() - 1)))
        p.end()


class _SwatchGridCanvas(QWidget):
    """Absolute-positioned canvas rendering all color groups vertically stacked."""

    def __init__(self, owner: "ColorGroupsWidget") -> None:
        super().__init__()
        self._owner = owner
        self.setObjectName("ColorGroupsCanvas")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoFillBackground(False)
        self._cells: list[_GroupSwatchCell] = []
        self._headers: list[_GroupHeaderLabel] = []
        self._swatch_size = 20
        self._left_pad = 2
        self._gap = 1
        self._pad = 2
        self._section_gap = 4
        self._header_h = 19
        self._empty_rect: QRectF | None = None
        self._section_boxes: list[QRectF] = []
        self._section_lines: list[tuple[int, int, int]] = []
        self._frame_color = QColor("#555555")
        self._drag_from: tuple[str, int] | None = None

    def _ensure_cell_pool(self, needed: int) -> None:
        while len(self._cells) < needed:
            cell = _GroupSwatchCell(self)
            cell.clicked.connect(self._owner._on_swatch_clicked)
            cell.add_clicked.connect(self._owner._on_add_clicked)
            cell.context_requested.connect(self._owner._on_swatch_context_menu)
            cell.drag_started.connect(self._on_drag_started)
            cell.drag_moved.connect(self._on_drag_moved)
            cell.drag_finished.connect(self._on_drag_finished)
            self._cells.append(cell)

    def _ensure_header_pool(self, needed: int) -> None:
        while len(self._headers) < needed:
            hdr = _GroupHeaderLabel(self)
            hdr.toggle_collapse.connect(self._owner._store.toggle_collapsed)
            hdr.rename_requested.connect(
                lambda gid, pos: self._owner._open_rename_group_popup(gid, anchor=pos)
            )
            hdr.menu_requested.connect(
                lambda gid, pos: self._owner._show_group_menu(pos, group_id=gid)
            )
            self._headers.append(hdr)

    def _on_drag_started(self, group_id: str, index: int, _gpos: QPoint) -> None:
        self._drag_from = (group_id, index)

    def _hit_test_drop(self, global_pos: QPoint) -> tuple[str | None, int | None, str | None]:
        local = self.mapFromGlobal(global_pos)
        for cell in self._cells:
            if cell.isVisible() and cell.geometry().contains(local):
                if cell._is_add:
                    return None, None, cell._group_id
                return cell._group_id, cell._index, None
        for hdr in self._headers:
            if hdr.isVisible() and hdr.geometry().contains(local):
                return None, None, hdr._group_id
        return None, None, None

    def _clear_drag_highlights(self) -> None:
        for cell in self._cells:
            cell.set_drag_target(False)
        for hdr in self._headers:
            hdr.set_drag_target(False)

    def _on_drag_moved(self, gpos: QPoint) -> None:
        if self._drag_from is None:
            return
        src_gid, src_idx = self._drag_from
        dst_gid, dst_idx, dst_hdr = self._hit_test_drop(gpos)
        self._clear_drag_highlights()
        if dst_gid is not None and dst_idx is not None and (dst_gid != src_gid or dst_idx != src_idx):
            for cell in self._cells:
                if cell.isVisible() and not cell._is_add and cell._group_id == dst_gid and cell._index == dst_idx:
                    cell.set_drag_target(True)
                    break
        elif dst_hdr and dst_hdr != src_gid:
            for hdr in self._headers:
                if hdr.isVisible() and hdr._group_id == dst_hdr:
                    hdr.set_drag_target(True)
                    break

    def _on_drag_finished(self, gpos: QPoint) -> None:
        src = self._drag_from
        self._drag_from = None
        self._clear_drag_highlights()
        if src is None:
            return
        src_gid, src_idx = src
        dst_gid, dst_idx, dst_hdr = self._hit_test_drop(gpos)
        if dst_gid is not None and dst_idx is not None:
            if dst_gid == src_gid and dst_idx != src_idx:
                self._owner._store.move_color(src_gid, src_idx, dst_idx)
            elif dst_gid != src_gid:
                self._owner._store.move_color_to_group(
                    src_gid, src_idx, dst_gid, allow_duplicates=self._owner._allow_duplicates
                )
        elif dst_hdr and dst_hdr != src_gid:
            self._owner._store.move_color_to_group(
                src_gid, src_idx, dst_hdr, allow_duplicates=self._owner._allow_duplicates
            )

    def swatch_size_for_width(self, width: int, cols: int) -> tuple[int, int, list[int]]:
        cols = max(MIN_COLS, min(MAX_COLS, cols))
        gap = self._gap
        pad = self._pad
        inner = width - 2 * pad
        if cols > 1:
            inner -= (cols - 1) * gap
        swatch = max(10, inner // cols)
        spare = max(0, min(inner - swatch * cols, max(0, cols - 1)))
        col_x: list[int] = []
        offset = 0
        for c in range(cols):
            col_x.append(offset)
            offset += swatch + gap + (1 if c < spare else 0)
        total_w = cols * swatch + (cols - 1) * gap + spare
        left_pad = max(pad, (width - total_w) // 2)
        return swatch, left_pad, col_x

    def relayout(
        self,
        *,
        viewport_width: int,
        cols: int,
        groups_to_show: list[dict],
        active_rgb: tuple[int, int, int] | None,
        flash_target: tuple[str, int] | None,
        border: QColor,
        text: QColor,
        accent: QColor,
        header_bg: QColor,
        radius: int,
        scale: float,
        chrome_style: str = "default",
        group_frame: str = "none",
        group_frame_color: QColor | None = None,
        inner_bevel: QColor | None = None,
    ) -> int:
        # Software style drives spacing, framing and swatch corner geometry:
        #   ps: sharp 0px, dense pack, dark/contrast title band
        #   sai: crisp bottom divider lines + dual-bevel swatch outlines
        #   csp: 1px framed box around every group + sharp hairline swatches
        #   default: subtle rounding, open layout
        if chrome_style == "ps":
            self._gap = 1
            self._pad = 1
            self._section_gap = 3
            swatch_radius = 0
            box_pad_x, box_pad_top, box_pad_bot = 0, 0, 0
        elif chrome_style == "csp":
            self._gap = 1
            self._pad = 2
            self._section_gap = 5
            swatch_radius = 0
            box_pad_x, box_pad_top, box_pad_bot = 3, 2, 3
        elif chrome_style == "sai":
            self._gap = 1
            self._pad = 2
            self._section_gap = 5
            swatch_radius = 0
            box_pad_x, box_pad_top, box_pad_bot = 1, 0, 3
        else:
            self._gap = 1
            self._pad = 2
            self._section_gap = 4
            swatch_radius = min(2, max(0, int(radius)))
            box_pad_x, box_pad_top, box_pad_bot = 0, 0, 0

        usable_w = max(40, viewport_width - box_pad_x * 2)
        swatch, rel_left, col_x = self.swatch_size_for_width(usable_w, cols)
        left_pad = box_pad_x + rel_left
        self._swatch_size = swatch
        self._left_pad = left_pad
        self._header_h = max(17, int(round((20 if chrome_style == "ps" else 19) * scale)))
        self._empty_rect = None
        self._section_boxes = []
        self._section_lines = []
        self._frame_color = QColor(group_frame_color) if group_frame_color is not None else QColor(border)

        if not groups_to_show:
            needed_cells, needed_headers = 1, 0
        else:
            needed_headers = len(groups_to_show)
            needed_cells = sum(
                0 if g.get("collapsed") else len(g["colors"]) + 1
                for g in groups_to_show
            )
        self._ensure_cell_pool(needed_cells)
        self._ensure_header_pool(needed_headers)

        y = self._pad
        cell_cursor = 0
        hdr_cursor = 0

        if not groups_to_show:
            cell = self._cells[0]
            cell.setGeometry(left_pad, y, swatch, swatch)
            cell.configure_add(
                "",
                border=border,
                text=text,
                accent=accent,
                radius=swatch_radius,
                tooltip=i18n.tr("点击创建第一个颜色组并存入当前色"),
            )
            cell.show()
            cell_cursor = 1
            x = left_pad + swatch + 8
            self._empty_rect = QRectF(x, y, max(20, viewport_width - x - 6), max(swatch, 16))
            y += swatch + self._pad
        else:
            for gi, grp in enumerate(groups_to_show):
                gid = grp["id"]
                entries = grp["colors"]
                collapsed = bool(grp.get("collapsed"))
                sec_top = y
                hdr_x = box_pad_x if group_frame == "box" else 0
                hdr_w = max(20, viewport_width - (box_pad_x * 2 if group_frame == "box" else 0))
                hdr = self._headers[hdr_cursor]
                hdr.setGeometry(hdr_x, y + box_pad_top, hdr_w, self._header_h)
                hdr.configure(
                    gid,
                    grp["name"],
                    sum(1 for e in entries if not is_empty_entry(e)),
                    collapsed=collapsed,
                    text=text,
                    border=self._frame_color,
                    accent=accent,
                    header_bg=header_bg,
                    scale=scale,
                )
                hdr.show()
                hdr_cursor += 1
                y += box_pad_top + self._header_h + 2
                if not collapsed:
                    total_slots = len(entries) + 1
                    for i in range(total_slots):
                        r = i // cols
                        c = i % cols
                        cell = self._cells[cell_cursor]
                        cell.setGeometry(left_pad + col_x[c], y + r * (swatch + self._gap), swatch, swatch)
                        if i < len(entries):
                            entry = entries[i]
                            if is_empty_entry(entry):
                                match = False
                            else:
                                rgb = tuple(int(v) for v in entry.get("rgb", (0, 0, 0))[:3])
                                match = active_rgb is not None and rgb == active_rgb
                            cell.configure_color(
                                gid,
                                i,
                                entry,
                                active_match=match,
                                flash=(flash_target == (gid, i)),
                                border=border,
                                text=text,
                                accent=accent,
                                radius=swatch_radius,
                                chrome_style=chrome_style,
                                inner_bevel=inner_bevel,
                            )
                        else:
                            cell.configure_add(
                                gid,
                                border=border,
                                text=text,
                                accent=accent,
                                radius=swatch_radius,
                                tooltip=i18n.tr("将当前前景色添加到此颜色组"),
                            )
                        cell.show()
                        cell_cursor += 1
                    rows_needed = max(1, (total_slots + cols - 1) // cols)
                    y += rows_needed * swatch + max(0, rows_needed - 1) * self._gap
                sec_bot = y + box_pad_bot
                if group_frame == "box":
                    self._section_boxes.append(
                        QRectF(1.5, sec_top + 0.5, max(10, viewport_width - 3.0), max(10, sec_bot - sec_top - 1.0))
                    )
                    y = sec_bot
                elif group_frame == "line" and gi < len(groups_to_show) - 1:
                    line_y = sec_bot
                    self._section_lines.append((2, viewport_width - 3, line_y))
                    y = sec_bot + 1
                else:
                    y = sec_bot
                if gi < len(groups_to_show) - 1:
                    y += self._section_gap
            y += self._pad

        for i in range(cell_cursor, len(self._cells)):
            self._cells[i].hide()
        for i in range(hdr_cursor, len(self._headers)):
            self._headers[i].hide()

        self.resize(max(1, viewport_width), max(swatch + self._pad * 2, y))
        self.update()
        return swatch

    def paintEvent(self, event) -> None:
        if not self._section_boxes and not self._section_lines and self._empty_rect is None:
            return
        owner = self._owner
        p = QPainter(self)
        if self._section_boxes:
            p.setPen(QPen(self._frame_color, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for box in self._section_boxes:
                p.drawRect(box)
        if self._section_lines:
            p.setPen(QPen(self._frame_color, 1))
            for x0, x1, ly in self._section_lines:
                p.drawLine(QPoint(x0, ly), QPoint(x1, ly))
        if self._empty_rect is not None:
            hint_color = QColor(owner._text)
            hint_color.setAlpha(135)
            p.setPen(hint_color)
            font = QFont(owner.font())
            font.setPointSize(max(8, int(round(8.5 * owner._scale))))
            p.setFont(font)
            text = i18n.tr("点 + 存色，或在编辑工作区建组")
            elided = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, int(self._empty_rect.width()))
            p.drawText(self._empty_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        p.end()


class ColorGroupsWidget(QWidget):
    """Stacked named color groups panel following the active Colorink theme."""

    color_picked = pyqtSignal(dict)
    add_current_color_requested = pyqtSignal(str)
    replace_color_requested = pyqtSignal(str, int)
    import_from_history_requested = pyqtSignal()
    extract_palette_requested = pyqtSignal()

    def __init__(self, store: ColorGroupsStore | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._store = store if store is not None else ColorGroupsStore()
        self._cols = DEFAULT_COLS
        self._rows = DEFAULT_ROWS
        self._allow_duplicates = False
        self._scale = 1.0
        self._bg = QColor("#2d2d2d")
        self._border = QColor("#555555")
        self._text = QColor("#eeeeee")
        self._accent = QColor(_DEFAULT_ACCENT)
        self._header_bg = QColor(255, 255, 255, 16)
        self._chrome_style = "default"
        self._group_frame = "none"
        self._group_frame_color = QColor("#555555")
        self._inner_bevel = QColor()
        self._radius = 0
        self._active_rgb: tuple[int, int, int] | None = None
        self._flash_target: tuple[str, int] | None = None
        self._popup: _NamePopup | None = None
        self._undo_bar_h = 24

        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._clear_flash)

        self._undo_timer = QTimer(self)
        self._undo_timer.setSingleShot(True)
        self._undo_timer.timeout.connect(self._dismiss_undo)

        self._build_ui()
        self._store.subscribe(self._on_store_changed)
        _s, _cb = self._store, self._on_store_changed
        self.destroyed.connect(lambda _obj=None, s=_s, c=_cb: s.unsubscribe(c))
        self._sync_from_store()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        # Transient undo / status bar (only visible briefly after delete/clear/import/export).
        self._undo_bar = QWidget(self)
        self._undo_bar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        undo_lay = QHBoxLayout(self._undo_bar)
        undo_lay.setContentsMargins(5, 2, 3, 2)
        undo_lay.setSpacing(4)
        self._undo_label = QLabel("", self._undo_bar)
        self._undo_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        undo_lay.addWidget(self._undo_label, 1)
        self._btn_undo = QPushButton(i18n.tr("撤销"), self._undo_bar)
        self._btn_undo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_undo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_undo.clicked.connect(self._on_undo_clicked)
        undo_lay.addWidget(self._btn_undo)
        self._undo_bar.hide()
        root.addWidget(self._undo_bar)

        self._scroll = QScrollArea(self)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(False)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.viewport().setObjectName("ColorGroupsViewport")
        self._scroll.viewport().setAutoFillBackground(False)
        self._scroll.viewport().installEventFilter(self)
        self._grid = _SwatchGridCanvas(self)
        self._scroll.setWidget(self._grid)
        root.addWidget(self._scroll, 1)

    @property
    def store(self) -> ColorGroupsStore:
        return self._store

    def bind_store(self, store: ColorGroupsStore) -> None:
        if store is self._store:
            return
        self._store.unsubscribe(self._on_store_changed)
        self._store = store
        self._store.subscribe(self._on_store_changed)
        self._sync_from_store()

    def apply_theme(
        self,
        bg,
        border_color,
        text,
        scale: float | None = None,
        *,
        accent=None,
        header_bg=None,
        radius: int | None = None,
        chrome_style: str = "default",
        group_frame: str = "none",
        group_frame_color=None,
        inner_bevel=None,
    ) -> None:
        self._bg = QColor(bg) if not isinstance(bg, QColor) else QColor(bg)
        self._border = QColor(border_color) if not isinstance(border_color, QColor) else QColor(border_color)
        self._text = QColor(text) if not isinstance(text, QColor) else QColor(text)
        self._chrome_style = chrome_style if chrome_style in ("default", "ps", "sai", "csp") else "default"
        self._group_frame = group_frame if group_frame in ("none", "line", "box") else "none"
        self._group_frame_color = (
            QColor(group_frame_color) if group_frame_color is not None else QColor(self._border)
        )
        self._inner_bevel = QColor(inner_bevel) if inner_bevel is not None else QColor()
        if accent is not None:
            self._accent = QColor(accent) if not isinstance(accent, QColor) else QColor(accent)
        if header_bg is not None:
            hb = QColor(header_bg) if not isinstance(header_bg, QColor) else QColor(header_bg)
            if self._bg.alpha() == 0:
                hb.setAlpha(min(hb.alpha(), 48))
            self._header_bg = hb
        else:
            tint = QColor(self._text)
            tint.setAlpha(18 if _is_light(self._bg) else 22)
            self._header_bg = tint
        if radius is not None:
            self._radius = max(0, min(4, int(radius)))
        if scale is not None:
            self._scale = max(0.75, min(2.0, float(scale)))
        self._undo_bar_h = max(20, int(round(24 * self._scale)))
        self._undo_bar.setFixedHeight(self._undo_bar_h)
        self._apply_widget_styles()
        self._relayout_grid()
        self.update()

    def configure(
        self,
        *,
        cols: int | None = None,
        rows: int | None = None,
        style: str | None = None,  # kept for backwards API compatibility; always stacked
        allow_duplicates: bool | None = None,
    ) -> bool:
        del style
        size_changed = False
        if cols is not None:
            c = sanitize_cols(cols)
            if c != self._cols:
                self._cols = c
                size_changed = True
        if rows is not None:
            r = sanitize_rows(rows)
            if r != self._rows:
                self._rows = r
                size_changed = True
        if allow_duplicates is not None:
            self._allow_duplicates = bool(allow_duplicates)
        self._relayout_grid()
        return size_changed

    def sync_external_color(self, r: int, g: int, b: int) -> None:
        rgb = (int(r), int(g), int(b))
        if rgb != self._active_rgb:
            self._active_rgb = rgb
            self._relayout_grid()

    def add_entry(self, group_id: str, entry: dict) -> tuple[int, bool]:
        if not group_id or not self._store.groups:
            created = self._store.create_group_with_colors(None, [entry])
            return (0, True) if created is not None else (-1, False)
        idx, added = self._store.add_color(
            group_id, entry, allow_duplicates=self._allow_duplicates
        )
        if not added and idx >= 0:
            self._flash_swatch(group_id, idx)
        return idx, added

    def create_group_interactive(self, *, anchor: QPoint | None = None) -> dict | None:
        del anchor
        return self._store.create_group(None, activate=True)

    def sizeHint(self) -> QSize:
        return QSize(max(180, int(round(220 * self._scale))), self._fixed_height_for_width(self.width() or 220))

    def minimumSizeHint(self) -> QSize:
        return QSize(160, self._fixed_height_for_width(160))

    def _apply_widget_styles(self) -> None:
        from ui.dialog_theme import dialog_qss

        bd = self._border.name()
        fg = self._text.name()
        ac = self._accent.name()
        r = self._radius
        dlg_bg = self._bg.name() if self._bg.alpha() > 0 else ("#1e1e1e" if self._text.lightness() >= 128 else "#f5f5f5")
        qss = f"""
            QPushButton {{
                background: transparent; color: {fg};
                border: 1px solid {bd}; border-radius: {r}px;
                font-size: 10px; font-weight: bold; padding: 1px 6px;
            }}
            QPushButton:hover {{ border-color: {ac}; color: {ac}; }}
            QLabel {{ color: {fg}; font-size: 10px; background: transparent; }}
            QScrollArea {{ background: transparent; border: none; }}
            QWidget#ColorGroupsViewport, QWidget#ColorGroupsCanvas {{
                background: transparent; border: none;
            }}
            QScrollBar:vertical {{ width: 5px; background: transparent; margin: 0; }}
            QScrollBar::handle:vertical {{ background: {bd}; border-radius: 2px; min-height: 14px; }}
            QScrollBar::handle:vertical:hover {{ background: {ac}; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            {dialog_qss(bg=dlg_bg, accent=ac, font_size=12)}
        """
        self.setStyleSheet(qss)

    def _fixed_height_for_width(self, width: int) -> int:
        viewport_w = max(80, width - 2)
        swatch, _, _ = self._grid.swatch_size_for_width(viewport_w, self._cols)
        grid_h = self._grid._pad * 2 + self._rows * swatch + max(0, self._rows - 1) * self._grid._gap
        top_h = self._undo_bar_h if self._undo_bar.isVisible() else 0
        return top_h + grid_h + 2

    def _relayout_grid(self) -> None:
        width = max(160, self.width())
        sb = self._scroll.verticalScrollBar()
        sb_w = sb.width() if (sb is not None and sb.isVisible()) else 0
        vp_w = max(80, width - 2 - sb_w)
        self._grid.relayout(
            viewport_width=vp_w,
            cols=self._cols,
            groups_to_show=self._store.groups,
            active_rgb=self._active_rgb,
            flash_target=self._flash_target,
            border=self._border,
            text=self._text,
            accent=self._accent,
            header_bg=self._header_bg,
            radius=self._radius,
            scale=self._scale,
            chrome_style=self._chrome_style,
            group_frame=self._group_frame,
            group_frame_color=self._group_frame_color,
            inner_bevel=self._inner_bevel if self._inner_bevel.isValid() else None,
        )
        target_h = self._fixed_height_for_width(width)
        if self.height() != target_h or self.minimumHeight() != target_h or self.maximumHeight() != target_h:
            self.setFixedHeight(target_h)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._relayout_grid()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout_grid()

    def eventFilter(self, obj, event):
        if obj is self._scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._relayout_grid()
        return super().eventFilter(obj, event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        if self._bg.alpha() > 0:
            p.fillRect(self.rect(), self._bg)
        p.setPen(QPen(self._border, 1))
        p.drawRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))
        if self._undo_bar.isVisible():
            div = QColor(self._border)
            div.setAlpha(120)
            p.setPen(QPen(div, 1))
            p.drawLine(QPoint(1, self._undo_bar_h), QPoint(self.width() - 2, self._undo_bar_h))
        p.end()

    def _on_store_changed(self, _groups: list[dict], _active_id: str) -> None:
        self._sync_from_store()

    def _sync_from_store(self) -> None:
        self._relayout_grid()
        self.update()

    def _spawn_name_popup(
        self,
        *,
        text: str,
        placeholder: str,
        max_len: int,
        anchor: QPoint,
        width: int,
        on_commit,
    ) -> _NamePopup:
        if self._popup is not None:
            try:
                self._popup._cancel()
            except RuntimeError:
                pass
        solid_bg = QColor(self._bg.red(), self._bg.green(), self._bg.blue())
        popup = _NamePopup(
            text=text,
            placeholder=placeholder,
            max_len=max_len,
            bg=solid_bg,
            border=self._border,
            fg=self._text,
            accent=self._accent,
            radius=self._radius,
            parent=self,
        )
        popup.committed.connect(on_commit)
        popup.destroyed.connect(lambda _obj=None, p=popup: setattr(self, "_popup", None) if self._popup is p else None)
        self._popup = popup
        popup.show_at(anchor, width=width)
        return popup

    def _open_rename_group_popup(self, group_id: str, *, anchor: QPoint | None = None) -> None:
        group = next((g for g in self._store.groups if g["id"] == group_id), None)
        if group is None:
            return
        pos = anchor if anchor is not None else self.mapToGlobal(QPoint(2, 2))
        self._spawn_name_popup(
            text=group["name"],
            placeholder=i18n.tr("输入颜色组名称"),
            max_len=MAX_GROUP_NAME_LEN,
            anchor=pos,
            width=max(185, min(260, self.width() - 4)),
            on_commit=lambda val, gid=group_id: self._store.rename_group(gid, val) if val else None,
        )

    def _open_rename_color_popup(self, group_id: str, index: int, anchor: QPoint) -> None:
        group = next((g for g in self._store.groups if g["id"] == group_id), None)
        if group is None or not (0 <= index < len(group["colors"])):
            return
        entry = group["colors"][index]
        self._spawn_name_popup(
            text=entry.get("name", ""),
            placeholder=i18n.tr("输入颜色备注（留空清除）"),
            max_len=MAX_COLOR_NAME_LEN,
            anchor=anchor,
            width=200,
            on_commit=lambda val, gid=group_id, idx=index: self._store.rename_color(gid, idx, val),
        )

    def _open_paste_hex_popup(self) -> None:
        self._spawn_name_popup(
            text="",
            placeholder=i18n.tr("粘贴 HEX 列表，如 #F3D2C1 #5A94E2"),
            max_len=2000,
            anchor=self.mapToGlobal(QPoint(2, 2)),
            width=max(220, self.width() - 4),
            on_commit=self._import_hex_text,
        )

    def _import_hex_text(self, text: str) -> None:
        entries = parse_hex_colors(text)
        if entries:
            self._store.create_group_with_colors(None, entries)

    def _delete_group_with_undo(self, group_id: str) -> None:
        group = next((g for g in self._store.groups if g["id"] == group_id), None)
        if group is None:
            return
        had_colors = bool(group["colors"])
        self._store.delete_group(group_id, undo_label=group["name"])
        if had_colors:
            self._show_undo_bar(f"{i18n.tr('已删除')}「{group['name']}」")

    def _clear_group_with_undo(self, group_id: str) -> None:
        group = next((g for g in self._store.groups if g["id"] == group_id), None)
        if group is None or not group["colors"]:
            return
        self._store.clear_group(group_id, undo_label=group["name"])
        self._show_undo_bar(f"{i18n.tr('已清空')}「{group['name']}」")

    def _show_undo_bar(self, message: str) -> None:
        self._undo_label.setText(message)
        self._btn_undo.setVisible(True)
        self._undo_bar.show()
        self._relayout_grid()
        self._undo_timer.start(_UNDO_TIMEOUT_MS)

    def _show_status_bar(self, message: str) -> None:
        self._store.clear_undo()
        self._undo_label.setText(message)
        self._btn_undo.setVisible(False)
        self._undo_bar.show()
        self._relayout_grid()
        self._undo_timer.start(3500)

    def _on_undo_clicked(self) -> None:
        self._undo_timer.stop()
        self._store.undo_last()
        self._undo_bar.hide()
        self._btn_undo.setVisible(True)
        self._relayout_grid()

    def _dismiss_undo(self) -> None:
        self._store.clear_undo()
        self._undo_bar.hide()
        self._btn_undo.setVisible(True)
        self._relayout_grid()

    def _import_palettes_dialog(self) -> None:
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
            imported = self._store.import_groups(incoming)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入色板"), str(exc))
            return
        if imported:
            self._show_status_bar(f"{i18n.tr('已导入')} {len(imported)} {i18n.tr('个颜色组')}")

    def _export_group_dialog(self, group_id: str | None = None) -> None:
        gid = group_id or self._store.active_id
        group = next((g for g in self._store.groups if g["id"] == gid), None)
        if group is not None:
            self._export_groups_dialog([group], default_name=group["name"])

    def _export_all_groups_dialog(self) -> None:
        groups = self._store.groups
        if groups:
            self._export_groups_dialog(groups, default_name="colorink_palettes")

    def _export_groups_dialog(self, groups: list[dict], *, default_name: str) -> None:
        flt = i18n.tr(
            "Adobe 色板交换 (*.ase);;"
            "Photoshop 色板 (*.aco);;"
            "CLIP STUDIO PAINT 色板 (*.cls);;"
            "GIMP 色板 (*.gpl);;"
            "Colorink 色板 (*.json)"
        )
        path, selected = QFileDialog.getSaveFileName(
            self, i18n.tr("导出色板"), f"{safe_palette_filename(default_name)}.ase", flt
        )
        if not path:
            return
        path = ensure_palette_extension(path, selected)
        try:
            export_palettes_file(path, groups, active_id=groups[0]["id"])
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出色板"), str(exc))
            return
        label = groups[0]["name"] if len(groups) == 1 else f"{len(groups)} {i18n.tr('个颜色组')}"
        self._show_status_bar(f"{i18n.tr('已导出')}「{label}」")

    def _show_group_menu(self, global_pos: QPoint, *, group_id: str | None = None) -> None:
        gid = group_id or self._store.active_id
        group = next((g for g in self._store.groups if g["id"] == gid), None)
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        menu.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        menu.addAction(i18n.tr("新建颜色组"), lambda: self._store.create_group(None, activate=True))
        if group is not None:
            menu.addAction(i18n.tr("重命名"), lambda gid=gid: self._open_rename_group_popup(gid))
            menu.addAction(i18n.tr("复制组"), lambda gid=gid: self._store.duplicate_group(gid))
        menu.addSeparator()
        menu.addAction(i18n.tr("从历史颜色创建"), self.import_from_history_requested.emit)
        menu.addAction(i18n.tr("粘贴 HEX 创建"), self._open_paste_hex_popup)
        menu.addAction(
            i18n.tr("从图片 / 剪贴板提取色板…"),
            lambda _checked=False: self.extract_palette_requested.emit(),
        )
        if group is not None:
            menu.addAction(i18n.tr("添加空白格（分隔）"), lambda gid=gid: self._store.insert_spacer(gid))
        menu.addSeparator()
        menu.addAction(i18n.tr("导入色板 (.ase / .aco / .cls)…"), self._import_palettes_dialog)
        if group is not None:
            menu.addAction(
                i18n.tr("导出当前组 (.ase / .aco / .cls)…"),
                lambda gid=gid: self._export_group_dialog(gid),
            )
        if self._store.groups:
            menu.addAction(i18n.tr("导出全部颜色组…"), self._export_all_groups_dialog)
        if group is not None:
            menu.addSeparator()
            act_clear = menu.addAction(i18n.tr("清空颜色"), lambda gid=gid: self._clear_group_with_undo(gid))
            act_clear.setEnabled(bool(group["colors"]))
            menu.addAction(i18n.tr("删除颜色组"), lambda gid=gid: self._delete_group_with_undo(gid))
        menu.exec(global_pos)

    def _flash_swatch(self, group_id: str, index: int) -> None:
        self._flash_target = (group_id, index)
        self._relayout_grid()
        self._flash_timer.start(650)

    def _clear_flash(self) -> None:
        self._flash_target = None
        self._relayout_grid()

    def _on_add_clicked(self, group_id: str) -> None:
        self.add_current_color_requested.emit(group_id or self._store.active_id)

    def _on_swatch_clicked(self, group_id: str, index: int) -> None:
        group = next((g for g in self._store.groups if g["id"] == group_id), None)
        if group is None or not (0 <= index < len(group["colors"])):
            return
        entry = group["colors"][index]
        if is_empty_entry(entry):
            return
        self.color_picked.emit(dict(entry))

    def _on_swatch_context_menu(self, group_id: str, index: int, global_pos: QPoint) -> None:
        group = next((g for g in self._store.groups if g["id"] == group_id), None)
        if group is None or not (0 <= index < len(group["colors"])):
            return
        entry = group["colors"][index]

        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        menu.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        if is_empty_entry(entry):
            menu.addAction(
                i18n.tr("填充当前色"),
                lambda gid=group_id, idx=index: self.replace_color_requested.emit(gid, idx),
            )
            menu.addAction(
                i18n.tr("再插一个空白格"),
                lambda gid=group_id, idx=index: self._store.insert_spacer(gid, idx + 1),
            )
            menu.addSeparator()
            menu.addAction(
                i18n.tr("删除空白格"),
                lambda gid=group_id, idx=index: self._store.remove_color(gid, idx),
            )
            menu.exec(global_pos)
            return

        r, g, b = (int(v) for v in entry.get("rgb", (0, 0, 0))[:3])
        hex_str = f"#{r:02X}{g:02X}{b:02X}"

        menu.addAction(
            i18n.tr("用当前色替换"),
            lambda gid=group_id, idx=index: self.replace_color_requested.emit(gid, idx),
        )
        menu.addAction(
            i18n.tr("编辑名称"),
            lambda gid=group_id, idx=index, p=global_pos: self._open_rename_color_popup(gid, idx, p),
        )
        menu.addAction(
            i18n.tr("在此后插入空白格"),
            lambda gid=group_id, idx=index: self._store.insert_spacer(gid, idx + 1),
        )
        menu.addSeparator()
        menu.addAction(
            f"{i18n.tr('复制 RGB')}: rgb({r}, {g}, {b})",
            lambda txt=f"rgb({r}, {g}, {b})": (cb := QApplication.clipboard()) is not None and cb.setText(txt),
        )
        menu.addAction(
            f"{i18n.tr('复制 HEX')}: {hex_str}",
            lambda txt=hex_str: (cb := QApplication.clipboard()) is not None and cb.setText(txt),
        )
        prec = entry_to_color(entry)
        if prec is not None:
            for label, css in format_css_values(prec).items():
                menu.addAction(
                    f"{i18n.tr(f'复制 {label}')}: {css}",
                    lambda txt=css: (cb := QApplication.clipboard()) is not None and cb.setText(txt),
                )
        other_groups = [grp for grp in self._store.groups if grp["id"] != group_id]
        if other_groups:
            sub = menu.addMenu(i18n.tr("移到其他组"))
            for grp in other_groups:
                sub.addAction(
                    grp["name"],
                    lambda src=group_id, idx=index, dst=grp["id"]: self._store.move_color_to_group(
                        src, idx, dst, allow_duplicates=self._allow_duplicates
                    ),
                )
        menu.addSeparator()
        menu.addAction(
            i18n.tr("删除"),
            lambda gid=group_id, idx=index: self._store.remove_color(gid, idx),
        )
        menu.exec(global_pos)
