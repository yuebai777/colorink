"""SAI-style intermediate color mixer bars (中间色).

Each row renders a left endpoint swatch, a central color-mixing gradient
(or discrete stepped bands), and a right endpoint swatch. Interactions are
strictly left-click / pen-friendly:

* Hovering an endpoint swatch shows a paint-bucket cursor; left-clicking
  requests filling that endpoint with the current active foreground color.
* Hovering the central bar shows an eyedropper cursor; left-clicking or
  dragging picks the interpolated color and shows a circular ring marker at
  the sampled position.
* Changing the active color from outside the mixer clears the ring marker
  whenever the external color no longer matches the marked sample.
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import QMenu, QSizePolicy, QWidget

from core import i18n
from ui.color_conversions import (
    clamp_rgb,
    lab_to_rgb,
    map_lab_to_gamut,
    map_oklab_to_gamut,
    map_oklch_to_gamut,
    oklab_to_rgb,
    oklch_to_rgb,
    rgb_to_lab,
    rgb_to_oklab,
    rgb_to_oklch,
)

MAX_MIXER_ROWS = 20
MIN_MIXER_ROW_HEIGHT = 12
MAX_MIXER_ROW_HEIGHT = 28
MAX_MIXER_ROW_SPACING = 16
MAX_MIXER_STEPS = 32
VALID_MIXER_SPACES = ("srgb", "oklab", "lab", "oklch", "pigment")

_DEFAULT_PAIRS: tuple[tuple[tuple[int, int, int], tuple[int, int, int]], ...] = (
    ((230, 65, 65), (25, 165, 25)),
    ((255, 255, 255), (40, 185, 175)),
    ((80, 95, 75), (255, 255, 255)),
    ((85, 105, 105), (85, 235, 210)),
    ((255, 210, 60), (110, 50, 180)),
    ((30, 30, 30), (240, 240, 240)),
)

_CURSOR_CACHE: dict[tuple[str, int, int], QCursor] = {}
_SEAM_COLOR = QColor(127, 127, 127)
_SELECTED_FRAME_COLOR = QColor(220, 40, 40)
_HOVER_FRAME_COLOR = QColor(55, 88, 255)


def _clamp_byte(v: float) -> int:
    return max(0, min(255, int(round(v))))


def _normalize_rgb_triple(raw, fallback=(0, 0, 0)) -> tuple[int, int, int]:
    if isinstance(raw, QColor):
        return (raw.red(), raw.green(), raw.blue())
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        try:
            return (_clamp_byte(float(raw[0])),
                    _clamp_byte(float(raw[1])),
                    _clamp_byte(float(raw[2])))
        except (TypeError, ValueError):
            pass
    return fallback


def default_pair_for_row(row_idx: int) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Return a clean default (left, right) RGB pair for *row_idx*."""
    return _DEFAULT_PAIRS[row_idx % len(_DEFAULT_PAIRS)]


def mix_colors_rgb_float(
    c1: tuple[int, int, int] | QColor,
    c2: tuple[int, int, int] | QColor,
    t: float,
    space: str = "srgb",
) -> tuple[float, float, float]:
    """Interpolate between *c1* and *c2* at *t* in [0, 1] using *space*."""
    t_val = max(0.0, min(1.0, float(t)))
    r1, g1, b1 = _normalize_rgb_triple(c1)
    r2, g2, b2 = _normalize_rgb_triple(c2)
    if t_val <= 0.0:
        return (float(r1), float(g1), float(b1))
    if t_val >= 1.0:
        return (float(r2), float(g2), float(b2))

    mode = str(space or "srgb").lower()
    if mode == "pigment":
        from core.pigment_mix import mix_pigment_rgb_float

        return mix_pigment_rgb_float((r1, g1, b1), (r2, g2, b2), t_val)

    if mode == "oklab":
        l1, a1, bk1 = rgb_to_oklab(r1, g1, b1)
        l2, a2, bk2 = rgb_to_oklab(r2, g2, b2)
        lm, am, bkm = map_oklab_to_gamut(
            l1 + (l2 - l1) * t_val,
            a1 + (a2 - a1) * t_val,
            bk1 + (bk2 - bk1) * t_val,
        )
        return clamp_rgb(*oklab_to_rgb(lm, am, bkm))

    if mode == "lab":
        l1, a1, bl1 = rgb_to_lab(r1, g1, b1)
        l2, a2, bl2 = rgb_to_lab(r2, g2, b2)
        lm, am, blm = map_lab_to_gamut(
            l1 + (l2 - l1) * t_val,
            a1 + (a2 - a1) * t_val,
            bl1 + (bl2 - bl1) * t_val,
        )
        return clamp_rgb(*lab_to_rgb(lm, am, blm))

    if mode == "oklch":
        l1, ch1, h1 = rgb_to_oklch(r1, g1, b1)
        l2, ch2, h2 = rgb_to_oklch(r2, g2, b2)
        if ch1 < 1e-4 and ch2 >= 1e-4:
            h1 = h2
        elif ch2 < 1e-4 and ch1 >= 1e-4:
            h2 = h1
        dh = ((h2 - h1 + 180.0) % 360.0) - 180.0
        lm, chm, hm = map_oklch_to_gamut(
            l1 + (l2 - l1) * t_val,
            ch1 + (ch2 - ch1) * t_val,
            (h1 + dh * t_val) % 360.0,
        )
        return clamp_rgb(*oklch_to_rgb(lm, chm, hm))

    return (
        r1 + (r2 - r1) * t_val,
        g1 + (g2 - g1) * t_val,
        b1 + (b2 - b1) * t_val,
    )


def _cursor_canvas(ui_scale: float, dpr: float) -> tuple[QPixmap, int, float]:
    """Create a DPR-aware pixmap sized to match *ui_scale* and screen *dpr*."""
    safe_scale = max(0.65, min(2.0, float(ui_scale)))
    safe_dpr = max(1.0, min(4.0, float(dpr)))
    logical_size = max(14, round(20.0 * safe_scale))
    px_size = max(14, round(logical_size * safe_dpr))
    pm = QPixmap(px_size, px_size)
    pm.setDevicePixelRatio(safe_dpr)
    pm.fill(Qt.GlobalColor.transparent)
    return pm, logical_size, safe_dpr


def _build_eyedropper_cursor(ui_scale: float = 1.0, dpr: float = 1.0) -> QCursor:
    """Build a crisp, high-contrast SAI-style eyedropper cursor."""
    pm, logical_size, safe_dpr = _cursor_canvas(ui_scale, dpr)
    key = ("eyedropper", logical_size, round(safe_dpr * 100))
    cached = _CURSOR_CACHE.get(key)
    if cached is not None:
        return cached

    p = QPainter(pm)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(logical_size / 32.0, logical_size / 32.0)

        # Glass barrel + needle tip pointing bottom-left (4, 27).
        tube = QPainterPath()
        tube.moveTo(4.0, 27.0)
        tube.lineTo(6.8, 20.8)
        tube.lineTo(17.5, 10.1)
        tube.lineTo(21.4, 14.0)
        tube.lineTo(10.7, 24.7)
        tube.closeSubpath()

        # Collar crossbar + rounded rubber bulb at top-right.
        bulb = QPainterPath()
        bulb.moveTo(15.2, 9.4)
        bulb.lineTo(16.6, 8.0)
        bulb.lineTo(18.0, 9.4)
        bulb.lineTo(21.8, 5.6)
        bulb.cubicTo(23.8, 3.6, 26.2, 3.8, 27.2, 4.8)
        bulb.cubicTo(28.2, 5.8, 28.4, 8.2, 26.4, 10.2)
        bulb.lineTo(22.6, 14.0)
        bulb.lineTo(24.0, 15.4)
        bulb.lineTo(22.6, 16.8)
        bulb.closeSubpath()

        # Pure white outer rim drawn first so the black outline stays sharp on dark bars.
        halo_pen = QPen(QColor(255, 255, 255), 4.0, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(halo_pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(tube)
        p.drawPath(bulb)

        # Bold black outline + pure white glass interior.
        p.setPen(QPen(QColor(0, 0, 0), 1.8, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor(255, 255, 255))
        p.drawPath(tube)

        # Solid black rubber bulb + collar.
        p.setPen(QPen(QColor(0, 0, 0), 1.5, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor(18, 18, 18))
        p.drawPath(bulb)
    finally:
        p.end()

    hx = round(4.0 * logical_size / 32.0)
    hy = round(27.0 * logical_size / 32.0)
    cursor = QCursor(pm, hx, hy)
    _CURSOR_CACHE[key] = cursor
    return cursor


def _build_bucket_cursor(ui_scale: float = 1.0, dpr: float = 1.0) -> QCursor:
    """Build a crisp, high-contrast SAI-style tilted paint-bucket cursor."""
    pm, logical_size, safe_dpr = _cursor_canvas(ui_scale, dpr)
    key = ("bucket", logical_size, round(safe_dpr * 100))
    cached = _CURSOR_CACHE.get(key)
    if cached is not None:
        return cached

    p = QPainter(pm)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(logical_size / 32.0, logical_size / 32.0)

        # Tilted diamond bucket body.
        body = QPainterPath()
        body.moveTo(16.0, 6.0)
        body.lineTo(25.0, 15.0)
        body.lineTo(16.0, 24.0)
        body.lineTo(7.0, 15.0)
        body.closeSubpath()

        # Bold pouring paint drop on the left lip down to (5.5, 24.5).
        drip = QPainterPath()
        drip.moveTo(7.2, 14.6)
        drip.cubicTo(4.6, 15.8, 4.3, 19.2, 4.4, 23.6)
        drip.cubicTo(4.5, 25.0, 6.8, 25.0, 6.9, 23.5)
        drip.cubicTo(7.0, 20.2, 7.2, 18.0, 8.8, 16.5)
        drip.closeSubpath()

        # Tilted wire handle arc across the upper-left rim.
        handle = QPainterPath()
        handle.moveTo(11.5, 10.5)
        handle.cubicTo(10.5, 6.5, 13.5, 4.0, 16.5, 6.2)

        # Pure white outer contrast rim drawn underneath.
        halo_pen = QPen(QColor(255, 255, 255), 4.0, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(halo_pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(body)
        p.drawPath(drip)
        p.drawPath(handle)

        # Upper rim (bright white) + lower shadow half (dark charcoal), matching SAI.
        upper = QPainterPath()
        upper.moveTo(16.0, 6.0)
        upper.lineTo(25.0, 15.0)
        upper.lineTo(7.0, 15.0)
        upper.closeSubpath()

        lower = QPainterPath()
        lower.moveTo(7.0, 15.0)
        lower.lineTo(25.0, 15.0)
        lower.lineTo(16.0, 24.0)
        lower.closeSubpath()

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255))
        p.drawPath(upper)
        p.setBrush(QColor(28, 28, 28))
        p.drawPath(lower)

        # Crisp black outline, rim divider, handle, and solid black paint drop.
        ink_pen = QPen(QColor(0, 0, 0), 1.8, Qt.PenStyle.SolidLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(ink_pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(body)
        p.drawLine(QPointF(7.4, 15.0), QPointF(24.6, 15.0))
        p.drawPath(handle)

        p.setPen(QPen(QColor(0, 0, 0), 1.4, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor(18, 18, 18))
        p.drawPath(drip)
    finally:
        p.end()

    hx = round(5.0 * logical_size / 32.0)
    hy = round(24.0 * logical_size / 32.0)
    cursor = QCursor(pm, hx, hy)
    _CURSOR_CACHE[key] = cursor
    return cursor


class ColorMixerWidget(QWidget):
    """Multi-row intermediate color mixer modeled after PaintTool SAI.

    Signals
    -------
    color_picked(float, float, float)
        Emitted with RGB floats (0..255) when clicking or dragging a bar.
    endpoint_fill_requested(int, str)
        Emitted with ``(row_index, "left" | "right")`` when clicking an
        endpoint swatch so the owner can fill it with the active color.
    interactionStarted() / interactionFinished()
        Bracket bar-drag gestures for ColorSession + history/sync settling.
    """

    color_picked = pyqtSignal(float, float, float)
    endpoint_fill_requested = pyqtSignal(int, str)
    endpoints_changed = pyqtSignal(list)
    fill_row_fg_bg_requested = pyqtSignal(int)
    save_ramp_requested = pyqtSignal(list)
    interactionStarted = pyqtSignal()
    interactionFinished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ColorMixerWidget")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        self._bg = QColor(178, 178, 178)
        self._border = QColor(120, 120, 120)
        self._text = QColor(34, 34, 34)
        self._scale = 1.0

        self._rows = 4
        self._row_height = 16
        self._row_spacing = 2
        self._color_space = "srgb"
        self._steps = 0  # 0 = smooth continuous; 2..MAX_MIXER_STEPS = stepped

        self._pairs: list[list[tuple[int, int, int]]] = [
            [default_pair_for_row(i)[0], default_pair_for_row(i)[1]]
            for i in range(self._rows)
        ]

        self._bar_cache: dict[int, tuple[tuple, QImage]] = {}
        self._active_row: int = -1
        self._active_step: int = -1
        self._active_t: float | None = None
        self._active_rgb: tuple[int, int, int] | None = None
        self._hover_step: tuple[int, int] | None = None
        self._dragging_row: int = -1

        self.updateGeometry()

    # ───────────────────────── public configuration ─────────────────────────

    def apply_theme(self, bg, border_color, text, scale: float | None = None) -> None:
        self._bg = QColor(bg) if not isinstance(bg, QColor) else QColor(bg)
        self._border = (QColor(border_color) if not isinstance(border_color, QColor)
                        else QColor(border_color))
        self._text = QColor(text) if not isinstance(text, QColor) else QColor(text)
        if scale is not None:
            new_scale = max(0.5, min(3.0, float(scale)))
            if abs(new_scale - self._scale) > 1e-4:
                self._scale = new_scale
                self.updateGeometry()
        self.update()

    def configure(
        self,
        rows: int | None = None,
        color_space: str | None = None,
        steps: int | None = None,
        pairs: list | None = None,
        row_spacing: int | None = None,
        row_height: int | None = None,
    ) -> bool:
        """Update row count, height, spacing, mixing space, step count, and/or endpoint pairs.

        Returns True when the widget's vertical size changed.
        """
        size_changed = False
        cache_invalidated = False

        if rows is not None:
            new_rows = max(1, min(MAX_MIXER_ROWS, int(rows)))
            if new_rows != self._rows:
                self._rows = new_rows
                while len(self._pairs) < self._rows:
                    idx = len(self._pairs)
                    l_c, r_c = default_pair_for_row(idx)
                    self._pairs.append([l_c, r_c])
                if self._active_row >= self._rows:
                    self._clear_marker()
                size_changed = True
                self.updateGeometry()

        if row_height is not None:
            new_height = max(MIN_MIXER_ROW_HEIGHT, min(MAX_MIXER_ROW_HEIGHT, int(row_height)))
            if new_height != self._row_height:
                self._row_height = new_height
                size_changed = True
                self.updateGeometry()

        if row_spacing is not None:
            new_spacing = max(0, min(MAX_MIXER_ROW_SPACING, int(row_spacing)))
            if new_spacing != self._row_spacing:
                self._row_spacing = new_spacing
                size_changed = True
                self.updateGeometry()

        if color_space is not None:
            mode = str(color_space).lower()
            if mode not in VALID_MIXER_SPACES:
                mode = "srgb"
            if mode != self._color_space:
                self._color_space = mode
                cache_invalidated = True

        if steps is not None:
            val = int(steps)
            norm_steps = 0 if val <= 1 else min(MAX_MIXER_STEPS, val)
            if norm_steps != self._steps:
                self._steps = norm_steps
                cache_invalidated = True

        if pairs is not None and isinstance(pairs, list):
            loaded: list[list[tuple[int, int, int]]] = []
            for idx, entry in enumerate(pairs):
                dl, dr = default_pair_for_row(idx)
                if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                    lc = _normalize_rgb_triple(entry[0], dl)
                    rc = _normalize_rgb_triple(entry[1], dr)
                    loaded.append([lc, rc])
                else:
                    loaded.append([dl, dr])
            while len(loaded) < self._rows:
                idx = len(loaded)
                dl, dr = default_pair_for_row(idx)
                loaded.append([dl, dr])
            if loaded != self._pairs:
                self._pairs = loaded
                cache_invalidated = True

        if cache_invalidated:
            self._bar_cache.clear()
            self._hover_step = None
            if self._active_row >= 0 and self._active_t is not None:
                # Re-evaluate marker validity if color space or steps changed.
                self._clear_marker()

        self.update()
        return size_changed

    def set_endpoint_color(self, row_idx: int, side: str, color: QColor) -> list[list[list[int]]]:
        """Store *color* in *row_idx*'s left or right slot and return serializable pairs."""
        if not (0 <= row_idx < self._rows):
            return self.export_pairs()
        col_idx = 0 if side == "left" else 1
        triple = (color.red(), color.green(), color.blue())
        if self._pairs[row_idx][col_idx] != triple:
            self._pairs[row_idx][col_idx] = triple
            self._bar_cache.pop(row_idx, None)
            if row_idx == self._active_row:
                self._clear_marker()
            self.update()
        return self.export_pairs()

    def set_row_endpoints(
        self, row_idx: int, left: QColor, right: QColor
    ) -> list[list[list[int]]]:
        """Set both endpoints of *row_idx* and return serializable pairs."""
        if not (0 <= row_idx < self._rows):
            return self.export_pairs()
        pair = [
            (left.red(), left.green(), left.blue()),
            (right.red(), right.green(), right.blue()),
        ]
        if self._pairs[row_idx] != pair:
            self._pairs[row_idx] = pair
            self._bar_cache.pop(row_idx, None)
            if row_idx == self._active_row:
                self._clear_marker()
            self.update()
        return self.export_pairs()

    def swap_row_endpoints(self, row_idx: int) -> list[list[list[int]]]:
        """Swap the left and right endpoints of *row_idx*."""
        if not (0 <= row_idx < self._rows):
            return self.export_pairs()
        left, right = self._pairs[row_idx]
        if left != right:
            self._pairs[row_idx] = [right, left]
            self._bar_cache.pop(row_idx, None)
            if row_idx == self._active_row:
                self._clear_marker()
            self.update()
        return self.export_pairs()

    def reset_row(self, row_idx: int) -> list[list[list[int]]]:
        """Reset *row_idx* back to its built-in default endpoint pair."""
        if not (0 <= row_idx < self._rows):
            return self.export_pairs()
        left, right = default_pair_for_row(row_idx)
        if self._pairs[row_idx] != [left, right]:
            self._pairs[row_idx] = [left, right]
            self._bar_cache.pop(row_idx, None)
            if row_idx == self._active_row:
                self._clear_marker()
            self.update()
        return self.export_pairs()

    def sample_row_colors(self, row_idx: int, count: int | None = None) -> list[tuple[int, int, int]]:
        """Sample RGB triples across *row_idx* (step count when stepped, else 7)."""
        if not (0 <= row_idx < self._rows):
            return []
        if count is None:
            n = self._steps if self._steps >= 2 else 7
        else:
            n = max(2, int(count))
        left_rgb, right_rgb = self._pairs[row_idx]
        out: list[tuple[int, int, int]] = []
        for idx in range(n):
            t = idx / (n - 1)
            rf, gf, bf = mix_colors_rgb_float(left_rgb, right_rgb, t, self._color_space)
            out.append((_clamp_byte(rf), _clamp_byte(gf), _clamp_byte(bf)))
        return out

    def _row_at_pos(self, pos) -> int:
        row_h, row_gap = self._metrics()
        stride = max(1, row_h + row_gap)
        py = pos.y() if hasattr(pos, "y") else float(pos[1])
        idx = int(py // stride)
        if 0 <= idx < self._rows and (py - idx * stride) <= row_h:
            return idx
        return -1

    def _open_row_menu(self, row_idx: int, global_pos: QPoint) -> None:
        from ui.theme_contrast import readable_ink

        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        menu.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
        menu.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        bg_hex = self._bg.name()
        bd_hex = self._border.name()
        menu.setStyleSheet(
            f"QMenu {{ background-color: {bg_hex}; border: 1px solid {bd_hex};"
            f" color: {readable_ink(bg_hex)}; }}"
            "QMenu::item { padding: 4px 12px; }"
            "QMenu::item:selected { background-color: #5a94e2; color: #ffffff; }"
        )
        act_swap = menu.addAction(i18n.tr("交换左右端点"))
        act_swap.triggered.connect(
            lambda _checked=False, idx=row_idx: self.endpoints_changed.emit(self.swap_row_endpoints(idx))
        )
        act_fill = menu.addAction(i18n.tr("用前景 / 背景色填充"))
        act_fill.triggered.connect(
            lambda _checked=False, idx=row_idx: self.fill_row_fg_bg_requested.emit(idx)
        )
        act_save = menu.addAction(i18n.tr("将此行色阶保存到颜色组"))
        act_save.triggered.connect(
            lambda _checked=False, idx=row_idx: self.save_ramp_requested.emit(self.sample_row_colors(idx))
        )
        menu.addSeparator()
        act_reset = menu.addAction(i18n.tr("重置此行"))
        act_reset.triggered.connect(
            lambda _checked=False, idx=row_idx: self.endpoints_changed.emit(self.reset_row(idx))
        )
        menu.exec(global_pos)

    def contextMenuEvent(self, event) -> None:
        row_idx = self._row_at_pos(event.pos())
        if row_idx < 0:
            super().contextMenuEvent(event)
            return
        self._open_row_menu(row_idx, event.globalPos())
        event.accept()

    def export_pairs(self) -> list[list[list[int]]]:
        """Return endpoint colors in JSON-serializable ``[[[r,g,b],[r,g,b]], ...]`` form."""
        return [
            [[int(l[0]), int(l[1]), int(l[2])], [int(r[0]), int(r[1]), int(r[2])]]
            for l, r in self._pairs
        ]

    def sync_external_color(self, r: int, g: int, b: int) -> None:
        """Clear the active bar ring when an external change shifts away from it."""
        if self._active_row < 0 or self._dragging_row >= 0:
            return
        if self._active_rgb != (int(r), int(g), int(b)):
            self._clear_marker()
            self.update()

    def clear_active_marker(self) -> None:
        if self._active_row >= 0:
            self._clear_marker()
            self.update()

    def _clear_marker(self) -> None:
        self._active_row = -1
        self._active_step = -1
        self._active_t = None
        self._active_rgb = None

    # ─────────────────────────── geometry helpers ───────────────────────────

    def _metrics(self) -> tuple[int, int]:
        row_h = max(10, round(self._row_height * self._scale))
        row_gap = max(0, round(self._row_spacing * self._scale))
        return row_h, row_gap

    def sizeHint(self) -> QSize:
        row_h, row_gap = self._metrics()
        h = self._rows * row_h + max(0, self._rows - 1) * row_gap
        return QSize(max(self.width(), 180), max(16, h))

    def minimumSizeHint(self) -> QSize:
        row_h, row_gap = self._metrics()
        h = self._rows * row_h + max(0, self._rows - 1) * row_gap
        return QSize(120, max(16, h))

    def _row_dev_geometry(self, row_idx: int, dpr: float) -> tuple[QRect, tuple[int, ...]]:
        """Compute logical outer rect and exact device-pixel row geometry.

        Returns ``(outer_logical, (ox0, oy0, ox1, oy1, lx0, lx1, div_lx,
        bx0, bx1, div_rx, rx0, rx1, by0, by1))``.
        """
        row_h, row_gap = self._metrics()
        w = max(40, self.width())
        y = row_idx * (row_h + row_gap)
        outer = QRect(0, y, w, row_h)

        def dev_edge(v: float) -> int:
            return int(v * dpr + 0.5)

        win = self.window()
        widget_origin = self.mapTo(win, QPoint(0, 0))
        wx0 = dev_edge(widget_origin.x())
        wy0 = dev_edge(widget_origin.y())

        o_tl = self.mapTo(win, outer.topLeft())
        ox0 = dev_edge(o_tl.x()) - wx0
        oy0 = dev_edge(o_tl.y()) - wy0
        ox1 = dev_edge(o_tl.x() + outer.width()) - wx0
        oy1 = dev_edge(o_tl.y() + outer.height()) - wy0

        pad_dev = max(2, round(2.0 * dpr))
        by0 = oy0 + pad_dev
        by1 = max(by0 + 4, oy1 - pad_dev)
        bh = by1 - by0
        sq = min(bh, max(4, (ox1 - ox0 - pad_dev * 2 - 12) // 4))
        div_gap = max(1, round(1.0 * dpr))
        div_w = 1
        div_span = div_gap * 2 + div_w

        lx0 = ox0 + pad_dev
        lx1 = lx0 + sq
        rx1 = ox1 - pad_dev
        rx0 = rx1 - sq
        div_lx = lx1 + div_gap
        div_rx = rx0 - div_gap - div_w
        bx0 = lx1 + div_span
        bx1 = max(bx0 + 4, rx0 - div_span)
        return outer, (ox0, oy0, ox1, oy1, lx0, lx1, div_lx, bx0, bx1, div_rx, rx0, rx1, by0, by1)

    def _row_rects(self, row_idx: int) -> tuple[QRect, QRect, QRect, QRect]:
        """Return ``(outer_rect, left_rect, bar_rect, right_rect)`` for *row_idx*."""
        dpr = self._current_dpr()
        outer, geom = self._row_dev_geometry(row_idx, dpr)
        _, _, _, _, lx0, lx1, _, bx0, bx1, _, rx0, rx1, by0, by1 = geom
        left_rect = QRectF(lx0 / dpr, by0 / dpr, (lx1 - lx0) / dpr, (by1 - by0) / dpr).toAlignedRect()
        bar_rect = QRectF(bx0 / dpr, by0 / dpr, (bx1 - bx0) / dpr, (by1 - by0) / dpr).toAlignedRect()
        right_rect = QRectF(rx0 / dpr, by0 / dpr, (rx1 - rx0) / dpr, (by1 - by0) / dpr).toAlignedRect()
        return outer, left_rect, bar_rect, right_rect

    def _hit_test(self, pos) -> tuple[str, int, QRectF] | None:
        dpr = self._current_dpr()
        px = (pos.x() if hasattr(pos, "x") else float(pos[0])) * dpr
        py = (pos.y() if hasattr(pos, "y") else float(pos[1])) * dpr
        for row_idx in range(self._rows):
            _, geom = self._row_dev_geometry(row_idx, dpr)
            ox0, oy0, ox1, oy1, lx0, lx1, _, bx0, bx1, _, rx0, rx1, by0, by1 = geom
            if not (ox0 <= px < ox1 and oy0 <= py < oy1):
                continue
            if by0 <= py < by1:
                if lx0 <= px < lx1:
                    return ("left", row_idx, QRectF(lx0 / dpr, by0 / dpr, (lx1 - lx0) / dpr, (by1 - by0) / dpr))
                if rx0 <= px < rx1:
                    return ("right", row_idx, QRectF(rx0 / dpr, by0 / dpr, (rx1 - rx0) / dpr, (by1 - by0) / dpr))
                if bx0 <= px < bx1:
                    return ("bar", row_idx, QRectF(bx0 / dpr, by0 / dpr, (bx1 - bx0) / dpr, (by1 - by0) / dpr))
            return None
        return None

    # ─────────────────────────── sampling + cache ───────────────────────────

    def _step_index_at_x(self, bar_rect: QRect | QRectF, x: float) -> int:
        span = max(1.0, float(bar_rect.width()))
        frac = max(0.0, min(0.999999, (x - bar_rect.left()) / span))
        return min(self._steps - 1, max(0, int(frac * self._steps)))

    def _sample_row_at_x(
        self, row_idx: int, x: float,
    ) -> tuple[float, int, tuple[float, float, float]]:
        """Sample *row_idx* at widget-relative *x* -> ``(ring_frac, step_idx, (r, g, b))``."""
        dpr = self._current_dpr()
        _, geom = self._row_dev_geometry(row_idx, dpr)
        _, _, _, _, _, _, _, bx0, bx1, _, _, _, by0, by1 = geom
        bar_rect = QRectF(bx0 / dpr, by0 / dpr, max(1.0, (bx1 - bx0) / dpr), max(1.0, (by1 - by0) / dpr))
        if self._steps >= 2:
            step_idx = self._step_index_at_x(bar_rect, x)
            t_color = step_idx / (self._steps - 1)
            ring_frac = (step_idx + 0.5) / self._steps
        else:
            step_idx = -1
            span = max(1.0, float(bar_rect.width() - 1.0 / dpr))
            t_color = max(0.0, min(1.0, (x - bar_rect.left()) / span))
            ring_frac = t_color

        left_c, right_c = self._pairs[row_idx]
        rf, gf, bf = mix_colors_rgb_float(left_c, right_c, t_color, self._color_space)
        return ring_frac, step_idx, (rf, gf, bf)

    def _bar_image(self, row_idx: int, width_px: int) -> QImage:
        width_px = max(1, int(width_px))
        left_c, right_c = self._pairs[row_idx]
        key = (left_c, right_c, self._color_space, width_px)
        cached = self._bar_cache.get(row_idx)
        if cached is not None and cached[0] == key:
            return cached[1]

        buf = bytearray(width_px * 3)
        denom = max(1, width_px - 1)
        space = self._color_space
        for px in range(width_px):
            rf, gf, bf = mix_colors_rgb_float(left_c, right_c, px / denom, space)
            off = px * 3
            buf[off] = _clamp_byte(rf)
            buf[off + 1] = _clamp_byte(gf)
            buf[off + 2] = _clamp_byte(bf)

        img = QImage(bytes(buf), width_px, 1, width_px * 3, QImage.Format.Format_RGB888).copy()
        self._bar_cache[row_idx] = (key, img)
        return img

    def _stepped_row_colors(self, row_idx: int) -> list[QColor]:
        n = self._steps
        left_c, right_c = self._pairs[row_idx]
        key = (left_c, right_c, self._color_space, n)
        cache = getattr(self, "_stepped_cache", None)
        if cache is None:
            cache = self._stepped_cache = {}
        cached = cache.get(row_idx)
        if cached is not None and cached[0] == key:
            return cached[1]
        denom = max(1, n - 1)
        colors = []
        for k in range(n):
            rf, gf, bf = mix_colors_rgb_float(left_c, right_c, k / denom, self._color_space)
            colors.append(QColor(_clamp_byte(rf), _clamp_byte(gf), _clamp_byte(bf)))
        cache[row_idx] = (key, colors)
        return colors

    def _row_update_rect(self, row_idx: int) -> QRect:
        outer, _, _, _ = self._row_rects(row_idx)
        return outer.adjusted(-2, -2, 2, 2)

    # ───────────────────────────── mouse events ─────────────────────────────

    def _current_dpr(self) -> float:
        dpr = self.devicePixelRatioF()
        return dpr if dpr > 0 else 1.0

    def _update_hover_cursor(self, pos) -> None:
        dpr = self._current_dpr()
        if self._dragging_row >= 0:
            self.setCursor(_build_eyedropper_cursor(self._scale, dpr))
            return
        hit = self._hit_test(pos)
        new_hover: tuple[int, int] | None = None
        if hit is None:
            self.unsetCursor()
        elif hit[0] in ("left", "right"):
            self.setCursor(_build_bucket_cursor(self._scale, dpr))
        else:
            self.setCursor(_build_eyedropper_cursor(self._scale, dpr))
            if self._steps >= 2:
                x = pos.x() if hasattr(pos, "x") else float(pos[0])
                new_hover = (hit[1], self._step_index_at_x(hit[2], x))
        if new_hover != self._hover_step:
            old_hover = self._hover_step
            self._hover_step = new_hover
            rows_to_update: list[int] = []
            if old_hover is not None and 0 <= old_hover[0] < self._rows:
                rows_to_update.append(old_hover[0])
            if new_hover is not None and 0 <= new_hover[0] < self._rows and new_hover[0] not in rows_to_update:
                rows_to_update.append(new_hover[0])
            for r_idx in rows_to_update:
                self.update(self._row_update_rect(r_idx))

    def _pick_at(self, row_idx: int, x: float) -> None:
        ring_frac, step_idx, (rf, gf, bf) = self._sample_row_at_x(row_idx, x)
        self._active_row = row_idx
        self._active_step = step_idx
        self._active_t = ring_frac
        self._active_rgb = (_clamp_byte(rf), _clamp_byte(gf), _clamp_byte(bf))
        if self._steps >= 2:
            self._hover_step = (row_idx, step_idx)
        self.color_picked.emit(rf, gf, bf)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        hit = self._hit_test(event.position())
        if hit is None:
            return
        kind, row_idx, _ = hit
        if kind in ("left", "right"):
            self.endpoint_fill_requested.emit(row_idx, kind)
            return
        self._dragging_row = row_idx
        self.setCursor(_build_eyedropper_cursor(self._scale, self._current_dpr()))
        self.interactionStarted.emit()
        self._pick_at(row_idx, event.position().x())

    def mouseMoveEvent(self, event) -> None:
        if self._dragging_row >= 0:
            self._pick_at(self._dragging_row, event.position().x())
            return
        self._update_hover_cursor(event.position())

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging_row >= 0:
            self._dragging_row = -1
            self._update_hover_cursor(event.position())
            self.interactionFinished.emit()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:
        if self._dragging_row < 0:
            self.unsetCursor()
            if self._hover_step is not None:
                old_row = self._hover_step[0]
                self._hover_step = None
                if 0 <= old_row < self._rows:
                    self.update(self._row_update_rect(old_row))
                else:
                    self.update()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:
        if self._dragging_row >= 0:
            self._dragging_row = -1
            self.interactionFinished.emit()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._bar_cache.clear()

    # ─────────────────────────────── painting ───────────────────────────────

    def _gutter_bg(self) -> QColor:
        """Crisp inner recess color inside the capsule border."""
        if self._bg.alpha() == 0:
            return QColor(self._bg)
        luma = 0.2126 * self._bg.red() + 0.7152 * self._bg.green() + 0.0722 * self._bg.blue()
        if luma >= 135.0:
            # Blend cleanly toward white on light themes (matching SAI2's crisp recess).
            return QColor(
                round(self._bg.red() + (255 - self._bg.red()) * 0.85),
                round(self._bg.green() + (255 - self._bg.green()) * 0.85),
                round(self._bg.blue() + (255 - self._bg.blue()) * 0.85),
            )
        return QColor(self._bg)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        try:
            dpr = self._current_dpr()
            gutter_bg = self._gutter_bg()

            for row_idx in range(self._rows):
                outer, geom = self._row_dev_geometry(row_idx, dpr)
                _, _, _, _, lx0, lx1, div_lx, bx0, bx1, div_rx, rx0, rx1, by0, by1 = geom
                left_rgb, right_rgb = self._pairs[row_idx]
                bh = by1 - by0
                sq = lx1 - lx0

                # Capsule body + 1px border (follows chrome opacity via gutter_bg).
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                painter.setBrush(QBrush(gutter_bg))
                pen = QPen(self._border, 1.0)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawRoundedRect(QRectF(outer).adjusted(0.5, 0.5, -0.5, -0.5), 1.5, 1.5)

                painter.save()
                painter.scale(1.0 / dpr, 1.0 / dpr)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                painter.setPen(Qt.PenStyle.NoPen)

                # Left & right 1:1 square endpoint swatches.
                painter.setBrush(QColor(*left_rgb))
                painter.drawRect(QRectF(lx0, by0, sq, bh))

                painter.setBrush(QColor(*right_rgb))
                painter.drawRect(QRectF(rx0, by0, sq, bh))

                # Crisp 1-physical-px vertical "|" dividers matching swatch height.
                painter.setBrush(QBrush(self._border))
                painter.drawRect(QRectF(div_lx, by0, 1, bh))
                painter.drawRect(QRectF(div_rx, by0, 1, bh))

                # Gradient / stepped center bar.
                if self._steps >= 2:
                    self._draw_stepped_bar_dev(painter, row_idx, bx0, by0, bx1, by1)
                else:
                    bar_img = self._bar_image(row_idx, max(1, bx1 - bx0))
                    painter.drawImage(QRectF(bx0, by0, max(1, bx1 - bx0), bh), bar_img)
                painter.restore()

                # Active circular ring marker (continuous mode only).
                if self._steps < 2 and row_idx == self._active_row and self._active_t is not None:
                    bar_rect_f = QRectF(bx0 / dpr, by0 / dpr, (bx1 - bx0) / dpr, bh / dpr)
                    self._draw_active_ring(painter, row_idx, bar_rect_f, self._active_t)
        finally:
            painter.end()

    @staticmethod
    def _draw_dev_frame(painter: QPainter, x0: int, y0: int, x1: int, y1: int,
                        color: QColor, width: int = 2) -> None:
        """Draw a crisp *width*-device-px frame inside [x0, x1) × [y0, y1)."""
        dw = max(1, x1 - x0)
        dh = max(1, y1 - y0)
        w = min(width, dw, dh)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawRect(QRectF(x0, y0, dw, w))
        painter.drawRect(QRectF(x0, y1 - w, dw, w))
        painter.drawRect(QRectF(x0, y0, w, dh))
        painter.drawRect(QRectF(x1 - w, y0, w, dh))

    def _draw_stepped_bar_dev(
        self,
        painter: QPainter,
        row_idx: int,
        bx0: int,
        by0: int,
        bx1: int,
        by1: int,
    ) -> None:
        """Draw ColorHistory-style separated step cells without extra outer dark border."""
        bw = max(1, bx1 - bx0)
        bh = max(1, by1 - by0)
        n = self._steps
        left_c, right_c = self._pairs[row_idx]
        edges = [bx0 + round(k * bw / n) for k in range(n + 1)]
        seam_col = QColor(self._border)
        if seam_col.alpha() == 0:
            seam_col = _SEAM_COLOR

        colors = self._stepped_row_colors(row_idx)
        painter.setPen(Qt.PenStyle.NoPen)
        for k in range(n):
            cx0, cx1 = edges[k], edges[k + 1]
            cw = max(1, cx1 - cx0)
            painter.setBrush(colors[k])
            painter.drawRect(QRectF(cx0, by0, cw, bh))
            # 1 physical-px vertical separator between adjacent step cells.
            if k < n - 1 and cw >= 2:
                painter.setBrush(QBrush(seam_col))
                painter.drawRect(QRectF(cx1 - 1, by0, 1, bh))

        # Selected red frame (2 device px).
        if row_idx == self._active_row and 0 <= self._active_step < n:
            sx0 = max(bx0, edges[self._active_step] - 1)
            sx1 = edges[self._active_step + 1]
            self._draw_dev_frame(painter, sx0, by0, sx1, by1, _SELECTED_FRAME_COLOR, 2)

        # Hover blue pre-selection frame (2 device px), taking priority over selection.
        if self._hover_step is not None and self._hover_step[0] == row_idx:
            hk = self._hover_step[1]
            if 0 <= hk < n:
                hx0 = max(bx0, edges[hk] - 1)
                hx1 = edges[hk + 1]
                self._draw_dev_frame(painter, hx0, by0, hx1, by1, _HOVER_FRAME_COLOR, 2)

    def _draw_active_ring(
        self,
        painter: QPainter,
        row_idx: int,
        bar_rect: QRect | QRectF,
        ring_frac: float,
    ) -> None:
        """Draw the hollow dark-gray circular marker with a subtle light halo."""
        cx = bar_rect.left() + ring_frac * max(1.0, bar_rect.width() - 1.0 / self._current_dpr())
        cy = bar_rect.top() + bar_rect.height() / 2.0
        radius = max(2.6, min(5.0, bar_rect.height() * 0.30))

        painter.save()
        painter.setClipRect(bar_rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # Subtle light outer outline around the rim so the 90%-opacity dark-gray
        # ring blends cleanly with the underlying bar color without white bleed.
        painter.setPen(QPen(QColor(255, 255, 255, 200), 1.0))
        painter.drawEllipse(QPointF(cx, cy), radius + 1.0, radius + 1.0)

        painter.setPen(QPen(QColor(52, 52, 52, 230), 1.9))
        painter.drawEllipse(QPointF(cx, cy), radius, radius)
        painter.restore()
