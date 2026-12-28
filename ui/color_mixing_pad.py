"""2D four-corner Color Mixing Pad with subtractive pigment blending."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen
from PyQt6.QtWidgets import QMenu, QSizePolicy, QWidget

from core import i18n
from core.pigment_mix import render_mixing_pad_rgb, sample_four_corners
from ui.theme_contrast import readable_ink

DEFAULT_MIXING_PAD_CORNERS: tuple[tuple[int, int, int], ...] = (
    (255, 224, 60),
    (35, 95, 225),
    (235, 70, 85),
    (248, 245, 238),
)
VALID_PAD_SPACES: tuple[str, ...] = ("pigment", "oklab", "srgb")
_SPACE_LABELS: dict[str, str] = {
    "pigment": "颜料混色 (Pigment)",
    "oklab": "OKLab",
    "srgb": "sRGB",
}


def _norm_corner(raw, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    if isinstance(raw, QColor):
        return (raw.red(), raw.green(), raw.blue())
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        try:
            return (
                max(0, min(255, int(round(float(raw[0]))))),
                max(0, min(255, int(round(float(raw[1]))))),
                max(0, min(255, int(round(float(raw[2]))))),
            )
        except (TypeError, ValueError):
            pass
    return fallback


class ColorMixingPadWidget(QWidget):
    """Four-corner 2D mixing field supporting pigment, OKLab, and sRGB spaces."""

    color_picked = pyqtSignal(float, float, float)
    corner_fill_requested = pyqtSignal(int)
    corners_changed = pyqtSignal(list)
    config_changed = pyqtSignal(dict)
    save_palette_requested = pyqtSignal(list)
    interactionStarted = pyqtSignal()
    interactionFinished = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color_space: str = "pigment"
        self._stepped: bool = False
        self._grid_size: int = 5
        self._corners: list[tuple[int, int, int]] = list(DEFAULT_MIXING_PAD_CORNERS)
        self._scale: float = 1.0
        self._bg = QColor("#f0f0f0")
        self._border = QColor("#b8b8b8")
        self._text = QColor("#222222")

        self._cached_img: QImage | None = None
        self._cached_key: tuple | None = None
        self._active_uv: tuple[float, float] | None = None
        self._active_rgb: tuple[int, int, int] | None = None
        self._hover_corner: int | None = None
        self._dragging: bool = False

        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(i18n.tr("点击四角填入前景色 · 拖动调色区混色 · 右键切换模式"))

    def configure(
        self,
        *,
        color_space: str | None = None,
        stepped: bool | None = None,
        grid_size: int | None = None,
        corners: list | tuple | None = None,
    ) -> bool:
        """Apply pad configuration. Returns True if cached rendering changed."""
        changed = False
        if color_space is not None:
            norm = str(color_space).lower()
            if norm in VALID_PAD_SPACES and norm != self._color_space:
                self._color_space = norm
                changed = True
        if stepped is not None:
            flag = bool(stepped)
            if flag != self._stepped:
                self._stepped = flag
                changed = True
        if grid_size is not None:
            val = max(3, min(9, int(grid_size)))
            if val != self._grid_size:
                self._grid_size = val
                changed = True
        if corners is not None and len(corners) == 4:
            parsed = [
                _norm_corner(corners[i], DEFAULT_MIXING_PAD_CORNERS[i])
                for i in range(4)
            ]
            if parsed != self._corners:
                self._corners = parsed
                changed = True
        if changed:
            self._invalidate_cache()
            self.update()
        return changed

    def set_corner_color(self, index: int, color: QColor | tuple[int, int, int]) -> list[list[int]]:
        if 0 <= index < 4:
            self._corners[index] = _norm_corner(color, self._corners[index])
            self._invalidate_cache()
            self.update()
        return [[r, g, b] for r, g, b in self._corners]

    def reset_corners(self) -> list[list[int]]:
        self._corners = list(DEFAULT_MIXING_PAD_CORNERS)
        self._invalidate_cache()
        self.update()
        serializable = [[r, g, b] for r, g, b in self._corners]
        self.corners_changed.emit(serializable)
        return serializable

    def sample_at(self, u: float, v: float) -> tuple[float, float, float]:
        grid = self._grid_size if self._stepped else 0
        return sample_four_corners(
            tuple(self._corners), u, v, space=self._color_space, grid_size=grid
        )

    def sampled_palette(self, grid: int = 3) -> list[tuple[int, int, int]]:
        n = max(2, int(grid))
        colors: list[tuple[int, int, int]] = []
        for iy in range(n):
            v = iy / (n - 1)
            for ix in range(n):
                u = ix / (n - 1)
                rf, gf, bf = sample_four_corners(
                    tuple(self._corners), u, v, space=self._color_space, grid_size=0
                )
                colors.append((
                    max(0, min(255, round(rf))),
                    max(0, min(255, round(gf))),
                    max(0, min(255, round(bf))),
                ))
        return colors

    def sync_external_color(self, r: int, g: int, b: int) -> None:
        rgb = (max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b))))
        if self._active_rgb is not None and self._active_rgb != rgb:
            self._active_rgb = None
            self._active_uv = None
            self.update()

    def apply_theme(self, bg, border_color, text, *, scale: float = 1.0) -> None:
        self._bg = QColor(bg)
        self._border = QColor(border_color)
        self._text = QColor(text)
        new_scale = max(0.65, min(2.0, float(scale)))
        if abs(new_scale - self._scale) > 1e-3:
            self._scale = new_scale
            self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(max(180, round(210.0 * self._scale)), max(120, round(136.0 * self._scale)))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(140, max(108, round(120.0 * self._scale)))

    def _invalidate_cache(self) -> None:
        self._cached_img = None
        self._cached_key = None

    def _field_rect(self) -> QRectF:
        pad = 2.0
        return QRectF(pad, pad, max(1.0, self.width() - 2.0 * pad), max(1.0, self.height() - 2.0 * pad))

    def _corner_rects(self) -> list[QRectF]:
        fr = self._field_rect()
        sz = max(14.0, min(22.0, round(18.0 * self._scale)))
        inset = 2.0
        return [
            QRectF(fr.left() + inset, fr.top() + inset, sz, sz),
            QRectF(fr.right() - inset - sz, fr.top() + inset, sz, sz),
            QRectF(fr.left() + inset, fr.bottom() - inset - sz, sz, sz),
            QRectF(fr.right() - inset - sz, fr.bottom() - inset - sz, sz, sz),
        ]

    def _corner_at(self, pos: QPointF) -> int | None:
        for idx, rect in enumerate(self._corner_rects()):
            if rect.contains(pos):
                return idx
        return None

    def _ensure_image(self, w: int, h: int) -> QImage:
        dpr = float(self.devicePixelRatioF()) if hasattr(self, "devicePixelRatioF") else 1.0
        if dpr <= 0.0:
            dpr = 1.0
        pw = max(1, int(round(w * dpr)))
        ph = max(1, int(round(h * dpr)))
        grid = self._grid_size if self._stepped else 0
        key = (pw, ph, round(dpr, 4), self._color_space, grid, tuple(self._corners))
        if self._cached_img is not None and self._cached_key == key:
            return self._cached_img
        arr = render_mixing_pad_rgb(
            tuple(self._corners), pw, ph, space=self._color_space, grid_size=grid
        )
        img = QImage(arr.data, pw, ph, pw * 3, QImage.Format.Format_RGB888).copy()
        img.setDevicePixelRatio(dpr)
        self._cached_img = img
        self._cached_key = key
        return img

    def _pick_field(self, pos: QPointF) -> None:
        fr = self._field_rect()
        u = max(0.0, min(1.0, (pos.x() - fr.left()) / max(1.0, fr.width() - 1.0)))
        v = max(0.0, min(1.0, (pos.y() - fr.top()) / max(1.0, fr.height() - 1.0)))
        if self._stepped and self._grid_size >= 2:
            g = self._grid_size
            ix = min(g - 1, int(u * g))
            iy = min(g - 1, int(v * g))
            sample_u = ix / (g - 1)
            sample_v = iy / (g - 1)
            display_u = (ix + 0.5) / g
            display_v = (iy + 0.5) / g
        else:
            sample_u, sample_v = u, v
            display_u, display_v = u, v
        rf, gf, bf = self.sample_at(sample_u, sample_v)
        self._active_uv = (display_u, display_v)
        self._active_rgb = (round(rf), round(gf), round(bf))
        self.update()
        self.color_picked.emit(float(rf), float(gf), float(bf))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self._open_context_menu(event.globalPosition().toPoint())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            corner = self._corner_at(pos)
            if corner is not None:
                self.corner_fill_requested.emit(corner)
                event.accept()
                return
            self._dragging = True
            self.interactionStarted.emit()
            self._pick_field(pos)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        corner = self._corner_at(pos)
        if corner != self._hover_corner:
            self._hover_corner = corner
            if corner is not None:
                self.setToolTip(i18n.tr("左键填入当前前景色"))
            else:
                self.setToolTip(i18n.tr("点击四角填入前景色 · 拖动调色区混色 · 右键切换模式"))
            self.update()
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            self._pick_field(pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.interactionFinished.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_corner is not None:
            self._hover_corner = None
            self.update()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._dragging = False
            self.interactionFinished.emit()
        super().hideEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()

    def _emit_config(self, changes: dict) -> None:
        self.configure(
            color_space=changes.get("mixingPadColorSpace"),
            stepped=changes.get("mixingPadStepped"),
            grid_size=changes.get("mixingPadGridSize"),
        )
        self.config_changed.emit(changes)

    def _open_context_menu(self, global_pos) -> None:
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        menu.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
        menu.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        bg_hex = self._bg.name() if self._bg.alpha() > 0 else "#2a2a2a"
        menu.setStyleSheet(
            f"QMenu {{ background-color: {bg_hex}; border: 1px solid {self._border.name()};"
            f" color: {readable_ink(bg_hex)}; }}"
            "QMenu::item { padding: 4px 12px; }"
            "QMenu::item:selected { background-color: #5a94e2; color: #ffffff; }"
        )
        space_menu = menu.addMenu(i18n.tr("混色色彩空间"))
        for sp in VALID_PAD_SPACES:
            act = space_menu.addAction(i18n.tr(_SPACE_LABELS[sp]))
            act.setCheckable(True)
            act.setChecked(self._color_space == sp)
            act.triggered.connect(
                lambda _checked=False, target=sp: self._emit_config({"mixingPadColorSpace": target})
            )

        stepped_act = menu.addAction(i18n.tr("阶梯网格模式"))
        stepped_act.setCheckable(True)
        stepped_act.setChecked(self._stepped)
        stepped_act.triggered.connect(
            lambda checked=False: self._emit_config({"mixingPadStepped": bool(checked)})
        )

        grid_menu = menu.addMenu(i18n.tr("网格阶梯数"))
        for g in (3, 5, 7, 9):
            act = grid_menu.addAction(f"{g}×{g}")
            act.setCheckable(True)
            act.setChecked(self._grid_size == g)
            act.triggered.connect(
                lambda _checked=False, n=g: self._emit_config({"mixingPadGridSize": n, "mixingPadStepped": True})
            )

        menu.addSeparator()
        reset_act = menu.addAction(i18n.tr("重置四角默认配色"))
        reset_act.triggered.connect(lambda _checked=False: self.reset_corners())
        save_act = menu.addAction(i18n.tr("存为颜色组"))
        save_act.triggered.connect(
            lambda _checked=False: self.save_palette_requested.emit(self.sampled_palette(3))
        )
        menu.exec(global_pos)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._bg.alpha() > 0:
            painter.fillRect(self.rect(), self._bg)

        fr = self._field_rect()
        iw = max(1, int(round(fr.width())))
        ih = max(1, int(round(fr.height())))
        img = self._ensure_image(iw, ih)
        painter.drawImage(fr, img)

        border_col = self._border if self._border.alpha() > 0 else QColor(127, 127, 127)
        painter.setPen(QPen(border_col, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(fr)

        for idx, rect in enumerate(self._corner_rects()):
            r, g, b = self._corners[idx]
            painter.setBrush(QColor(r, g, b))
            if idx == self._hover_corner:
                painter.setPen(QPen(QColor(55, 88, 255), 2.0))
            else:
                painter.setPen(QPen(QColor(255, 255, 255, 220), 2.0))
            painter.drawRect(rect)
            painter.setPen(QPen(QColor(30, 30, 30, 180), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))

        if self._active_uv is not None:
            u, v = self._active_uv
            cx = fr.left() + u * max(1.0, fr.width() - 1.0)
            cy = fr.top() + v * max(1.0, fr.height() - 1.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(255, 255, 255, 220), 2.0))
            painter.drawEllipse(QPointF(cx, cy), 5.0, 5.0)
            painter.setPen(QPen(QColor(30, 30, 30, 230), 1.2))
            painter.drawEllipse(QPointF(cx, cy), 5.0, 5.0)

        painter.end()
