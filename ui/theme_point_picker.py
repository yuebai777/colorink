"""Interactive fullscreen theme-color point picker overlay.

Self-contained visual picker used by the Appearance settings ("取色" theme) to
sample a screen coordinate ``(x, y)`` and its exact pixel color ``#rrggbb``.

Design invariants (deliberate decoupling):
- Zero dependency on ``ColorPickerOverlay``, ``picker_hook.dll``,
  ``focus_guard``, ``MainWindow``, ``SettingsSidebar`` or ``config``.
  Keeping it independent of the latency-critical brush eyedropper guarantees
  zero risk of regressing Wintab pen pressure, ``WH_MOUSE_LL`` click draining,
  or color-history recording.
- Uses one frameless fullscreen canvas per ``QScreen`` painted with that
  screen's native ``grabWindow(0)`` snapshot at its own ``devicePixelRatio``.
  This eliminates mixed-DPI multi-monitor scaling drift (common on Cintiq /
  pen-display + 4K setups) and freezes hover states on the target painting app.
- Pure input capture via standard Qt events (no global ``SetSystemCursor`` or
  ``WH_MOUSE_LL`` hook), plus an ``ApplicationDeactivate`` auto-cancel guard so
  ``Alt+Tab`` or system dialogs can never leave a stuck frozen screen.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import time
from typing import Any, Callable, Sequence, cast

from PyQt6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QRect,
    QRectF,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PyQt6.QtWidgets import QApplication, QWidget

from ui.screen_capture import ScreenQueue

from core import i18n
from ui.theme_contrast import readable_ink

# Loupe visual constants (aligned with ColorInk's dark HUD aesthetic)
_DEFAULT_ZOOM = 8
_MIN_ZOOM = 4
_MAX_ZOOM = 20
_ZOOM_STEP = 2
_GRID_PX = 126
_LOUPE_PAD = 8
_LOUPE_INFO_H = 54
_LOUPE_W = _GRID_PX + _LOUPE_PAD * 2
_LOUPE_H = _LOUPE_PAD + _GRID_PX + _LOUPE_PAD + _LOUPE_INFO_H
_LOUPE_OFFSET = 18
_BANNER_MARGIN_TOP = 18
_BANNER_MARGIN_BOTTOM = 26
_BANNER_DODGE_BAND = 148


@dataclass(frozen=True)
class ScreenSnapshot:
    """Frozen per-screen image captured before showing that screen's canvas."""

    geometry: QRect
    dpr: float
    image: QImage
    pixmap: QPixmap
    screen_index: int = 0


@dataclass(frozen=True)
class ThemePickContext:
    """Immutable descriptor of what theme slot is being picked."""

    target: str  # "bar" or "bg"
    target_label: str
    scope_label: str
    guidance_text: str
    current_bar_hex: str = "#787878"
    current_bg_hex: str = "#b2b2b2"
    existing_point: tuple[int, int] | None = None
    other_point: tuple[int, int] | None = None
    other_label: str = ""


def rgb_to_hex(r: int, g: int, b: int) -> str:
    """Format an RGB tuple as canonical lowercase ``#rrggbb``."""
    return f"#{int(r) & 0xFF:02x}{int(g) & 0xFF:02x}{int(b) & 0xFF:02x}"


def capture_screen_snapshots(screens: Sequence[Any] | None = None, *, first_index=0) -> list[ScreenSnapshot]:
    """Capture a native-DPI snapshot for every available ``QScreen``."""
    if screens is None:
        app = QApplication.instance()
        screens = list(app.screens()) if isinstance(app, QGuiApplication) else []

    snapshots: list[ScreenSnapshot] = []
    for idx, sc in enumerate(screens, first_index):
        try:
            geo = QRect(sc.geometry())
            dpr = float(sc.devicePixelRatio() or 1.0)
            if dpr < 0.1:
                dpr = 1.0
            pix = sc.grabWindow(cast(Any, 0))
            if pix is None or pix.isNull():
                continue
            img = pix.toImage()
            if img.isNull():
                continue
            snapshots.append(
                ScreenSnapshot(
                    geometry=geo,
                    dpr=dpr,
                    image=img,
                    pixmap=pix,
                    screen_index=idx,
                )
            )
        except Exception:
            continue
    return snapshots


def _resolve_snapshot_for_pos(
    snapshots: Sequence[ScreenSnapshot], global_pos: QPoint
) -> tuple[ScreenSnapshot, int, int] | None:
    """Map a logical global point to ``(snapshot, phys_x, phys_y)``."""
    if not snapshots:
        return None
    chosen: ScreenSnapshot | None = None
    for snap in snapshots:
        if snap.geometry.contains(global_pos):
            chosen = snap
            break
    if chosen is None:
        # Clamp to the nearest monitor when the cursor is on a seam/edge.
        best_dist = None
        for snap in snapshots:
            g = snap.geometry
            cx = max(g.left(), min(global_pos.x(), g.right()))
            cy = max(g.top(), min(global_pos.y(), g.bottom()))
            dist = (global_pos.x() - cx) ** 2 + (global_pos.y() - cy) ** 2
            if best_dist is None or dist < best_dist:
                best_dist = dist
                chosen = snap
    if chosen is None or chosen.image.isNull():
        return None

    dpr = chosen.dpr if chosen.dpr >= 0.1 else 1.0
    px = int((global_pos.x() - chosen.geometry.x()) * dpr + 0.5)
    py = int((global_pos.y() - chosen.geometry.y()) * dpr + 0.5)
    px = max(0, min(px, chosen.image.width() - 1))
    py = max(0, min(py, chosen.image.height() - 1))
    return chosen, px, py


def sample_snapshot_pixel(
    snapshots: Sequence[ScreenSnapshot], global_pos: QPoint
) -> tuple[int, int, int] | None:
    """Sample a single exact RGB pixel from *snapshots* at logical *global_pos*."""
    resolved = _resolve_snapshot_for_pos(snapshots, global_pos)
    if resolved is None:
        return None
    snap, px, py = resolved
    rgb = snap.image.pixel(px, py)
    return ((rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF)


def _grid_image(snapshots, global_pos, radius) -> QImage | None:
    resolved = _resolve_snapshot_for_pos(snapshots, global_pos)
    if resolved is None:
        return None
    snap, cx, cy = resolved
    image = snap.image
    side = 2 * radius + 1
    box = QRect(cx - radius, cy - radius, side, side)
    if image.rect().contains(box):
        grid = image.copy(box)
        grid.setDevicePixelRatio(1.0)
        return grid
    # QImage.copy pads out-of-bounds with black, but this loupe uses #141414.
    grid = QImage(side, side, QImage.Format.Format_RGB32)
    grid.fill(QColor(20, 20, 20))
    src = image.rect().intersected(box)
    with QPainter(grid) as painter:
        painter.drawImage(src.translated(-box.topLeft()), image, src)
    return grid


def sample_snapshot_grid(
    snapshots: Sequence[ScreenSnapshot], global_pos: QPoint, radius: int
) -> list[list[tuple[int, int, int]]] | None:
    """Compatibility API; interactive painting consumes the image directly."""
    image = _grid_image(snapshots, global_pos, radius)
    if image is None:
        return None
    import struct
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    stride = image.bytesPerLine()
    bits = image.constBits().asstring(image.sizeInBytes())
    return [list(struct.iter_unpack('BBBx', bits[i:i+stride])) for i in range(0, len(bits), stride)]


def grab_single_screen_pixel(x: int, y: int) -> str:
    """Grab a single pixel at Qt logical coordinates ``(x, y)`` safely across DPIs.

    Prefers ``QScreen.grabWindow(0, local_x, local_y, 1, 1)`` which handles
    mixed-DPI multi-monitor layouts accurately. Falls back to Win32 GDI
    ``GetPixel`` if ``grabWindow`` is unavailable.
    """
    pt = QPoint(int(x), int(y))
    app = QApplication.instance()
    screen = QApplication.screenAt(pt) if isinstance(app, QGuiApplication) else None
    if screen is not None:
        try:
            geo = screen.geometry()
            lx = pt.x() - geo.x()
            ly = pt.y() - geo.y()
            pix = screen.grabWindow(cast(Any, 0), lx, ly, 1, 1)
            if pix is not None and not pix.isNull():
                img = pix.toImage().convertToFormat(QImage.Format.Format_RGB32)
                if not img.isNull() and img.width() >= 1 and img.height() >= 1:
                    rgb = img.pixel(0, 0)
                    return rgb_to_hex((rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF)
        except Exception:
            pass

    # Fallback: Win32 GDI GetPixel
    import ctypes

    dpr = screen.devicePixelRatio() if screen is not None else 1.0
    if dpr < 0.1:
        dpr = 1.0
    px, py = round(pt.x() * dpr), round(pt.y() * dpr)
    hdc = ctypes.windll.gdi32.CreateDCW("DISPLAY", None, None, None)
    try:
        pixel = ctypes.windll.gdi32.GetPixel(hdc, px, py)
    finally:
        ctypes.windll.gdi32.DeleteDC(hdc)
    if pixel == -1:
        raise OSError("GetPixel failed")
    return rgb_to_hex(pixel & 0xFF, (pixel >> 8) & 0xFF, (pixel >> 16) & 0xFF)


def _loupe_radius_for_zoom(zoom: int) -> int:
    """Number of pixels around center needed to fill ``_GRID_PX`` at *zoom*."""
    cells = max(5, _GRID_PX // max(1, int(zoom)))
    if cells % 2 == 0:
        cells += 1
    return max(2, cells // 2)


class _ScreenPickerCanvas(QWidget):
    """Frameless fullscreen canvas covering a single monitor's frozen snapshot."""

    def __init__(
        self,
        session: ThemePointPickerSession,
        snapshot: ScreenSnapshot,
    ) -> None:
        super().__init__(None)
        self._session = session
        self._snapshot = snapshot
        self._cancel_rect = QRectF()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.setGeometry(snapshot.geometry)

    @property
    def snapshot(self) -> ScreenSnapshot:
        return self._snapshot

    def _to_global(self, local_pos: QPoint) -> QPoint:
        g = self._snapshot.geometry
        return QPoint(g.x() + local_pos.x(), g.y() + local_pos.y())

    def _to_local(self, global_pos: QPoint) -> QPoint:
        g = self._snapshot.geometry
        return QPoint(global_pos.x() - g.x(), global_pos.y() - g.y())

    def _banner_rect_and_cancel(self, cursor_local: QPoint) -> tuple[QRectF, QRectF]:
        """Compute HUD banner rect (auto-dodging top edge) and cancel pill rect."""
        w = float(self.width())
        h = float(self.height())
        banner_w = min(max(440.0, w * 0.42), min(620.0, max(320.0, w - 32.0)))
        banner_h = 66.0
        bx = max(12.0, (w - banner_w) / 2.0)

        # Auto-dodge: if cursor is near the top edge (e.g. picking a painting
        # app's title bar!), move the banner to the bottom-center so it never
        # blocks the target title bar.
        if cursor_local.y() < _BANNER_DODGE_BAND and h > banner_h + _BANNER_DODGE_BAND + 40:
            by = h - banner_h - _BANNER_MARGIN_BOTTOM
        else:
            by = float(_BANNER_MARGIN_TOP)

        banner_rect = QRectF(bx, by, banner_w, banner_h)
        cancel_w = 82.0
        cancel_h = 24.0
        cancel_rect = QRectF(
            banner_rect.right() - cancel_w - 12.0,
            banner_rect.top() + 9.0,
            cancel_w,
            cancel_h,
        )
        return banner_rect, cancel_rect

    def _loupe_rect(self, cursor_local: QPoint, banner_rect: QRectF) -> QRectF:
        """Place the magnifier loupe near the cursor, flipping at edges and dodging HUD."""
        w = float(self.width())
        h = float(self.height())
        cx = float(cursor_local.x())
        cy = float(cursor_local.y())

        candidates = [
            QRectF(cx + _LOUPE_OFFSET, cy + _LOUPE_OFFSET, _LOUPE_W, _LOUPE_H),
            QRectF(cx - _LOUPE_OFFSET - _LOUPE_W, cy + _LOUPE_OFFSET, _LOUPE_W, _LOUPE_H),
            QRectF(cx + _LOUPE_OFFSET, cy - _LOUPE_OFFSET - _LOUPE_H, _LOUPE_W, _LOUPE_H),
            QRectF(cx - _LOUPE_OFFSET - _LOUPE_W, cy - _LOUPE_OFFSET - _LOUPE_H, _LOUPE_W, _LOUPE_H),
        ]
        bounds = QRectF(8.0, 8.0, max(1.0, w - 16.0), max(1.0, h - 16.0))
        for cand in candidates:
            if bounds.contains(cand) and not cand.intersects(banner_rect):
                return cand
        for cand in candidates:
            if bounds.contains(cand):
                return cand
        # Final clamp fallback on tiny screens
        lx = max(8.0, min(cx + _LOUPE_OFFSET, w - _LOUPE_W - 8.0))
        ly = max(8.0, min(cy + _LOUPE_OFFSET, h - _LOUPE_H - 8.0))
        return QRectF(lx, ly, _LOUPE_W, _LOUPE_H)

    # ── Events ─────────────────────────────────────────────────────────────

    def mouseMoveEvent(self, ev: QMouseEvent) -> None:
        gpos = (ev.globalPosition().toPoint() if self._session._capture_guard is self
                else self._to_global(ev.position().toPoint()))
        self._session._on_cursor_moved(gpos, active_canvas=self)
        # Show pointing hand over the cancel button so its affordance is clear
        if not self._cancel_rect.isEmpty() and self._cancel_rect.contains(ev.position()):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.BlankCursor)
        ev.accept()

    def mousePressEvent(self, ev: QMouseEvent) -> None:
        if ev.button() == Qt.MouseButton.RightButton:
            self._session.cancel()
            ev.accept()
            return
        if ev.button() == Qt.MouseButton.LeftButton:
            if not self._cancel_rect.isEmpty() and self._cancel_rect.contains(ev.position()):
                self._session.cancel()
                ev.accept()
                return
            gpos = (ev.globalPosition().toPoint() if self._session._capture_guard is self
                    else self._to_global(ev.position().toPoint()))
            self._session._on_cursor_moved(gpos, active_canvas=self)
            self._session.confirm_current()
            ev.accept()
            return
        super().mousePressEvent(ev)

    def wheelEvent(self, ev: QWheelEvent) -> None:
        delta = ev.angleDelta().y()
        if delta != 0:
            self._session.adjust_zoom(1 if delta > 0 else -1)
        ev.accept()

    def keyPressEvent(self, ev: QKeyEvent) -> None:
        key = ev.key()
        if key == Qt.Key.Key_Escape:
            self._session.cancel()
            ev.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._session.confirm_current()
            ev.accept()
            return
        step = 10 if (ev.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
        if key == Qt.Key.Key_Left:
            self._session.nudge_cursor(-step, 0)
            ev.accept()
            return
        if key == Qt.Key.Key_Right:
            self._session.nudge_cursor(step, 0)
            ev.accept()
            return
        if key == Qt.Key.Key_Up:
            self._session.nudge_cursor(0, -step)
            ev.accept()
            return
        if key == Qt.Key.Key_Down:
            self._session.nudge_cursor(0, step)
            ev.accept()
            return
        super().keyPressEvent(ev)

    # ── Painting ───────────────────────────────────────────────────────────

    def paintEvent(self, ev) -> None:
        self._session._captures.painted()
        p = QPainter(self)
        try:
            # 1. Crisp 1:1 frozen desktop snapshot
            p.drawPixmap(self.rect(), self._snapshot.pixmap)

            # 2. Subtle luminous frame around this screen so picking mode is unmistakable
            is_active_screen = self._session._active_canvas is self
            frame_color = (
                QColor(90, 148, 226, 185)
                if is_active_screen
                else QColor(90, 148, 226, 75)
            )
            p.setPen(QPen(frame_color, 2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0))

            # 3. Saved reference point pin(s) if on this screen
            ctx = self._session.context
            if ctx is not None:
                if ctx.other_point is not None:
                    self._paint_saved_pin(
                        p,
                        QPoint(ctx.other_point[0], ctx.other_point[1]),
                        ctx.other_label or i18n.tr("另一取色点"),
                        accent=QColor(180, 190, 210, 185),
                    )
                if ctx.existing_point is not None:
                    self._paint_saved_pin(
                        p,
                        QPoint(ctx.existing_point[0], ctx.existing_point[1]),
                        i18n.tr("当前点"),
                        accent=QColor(90, 168, 255, 230),
                    )

            # Only draw HUD banner, crosshair, and magnifier on the cursor's screen
            if not is_active_screen or ctx is None:
                self._cancel_rect = QRectF()
                return

            cursor_local = self._to_local(self._session.current_pos)
            banner_rect, cancel_rect = self._banner_rect_and_cancel(cursor_local)
            self._cancel_rect = cancel_rect

            # 4. Crosshair reticle at exact target pixel
            over_cancel = cancel_rect.contains(float(cursor_local.x()), float(cursor_local.y()))
            if not over_cancel:
                self._paint_crosshair(p, cursor_local)
                # 5. Cursor-following pixel magnifier loupe
                loupe_rect = self._loupe_rect(cursor_local, banner_rect)
                self._paint_loupe(p, loupe_rect)

            # 6. Top/bottom auto-dodging HUD instruction banner
            self._paint_banner(p, banner_rect, cancel_rect, ctx)
        finally:
            p.end()

    def _paint_saved_pin(
        self, p: QPainter, global_pt: QPoint, label: str, accent: QColor
    ) -> None:
        if not self._snapshot.geometry.contains(global_pt):
            return
        local = self._to_local(global_pt)
        x, y = float(local.x()), float(local.y())
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor(0, 0, 0, 180), 3.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(x - 7.0, y - 7.0, 14.0, 14.0))
        p.setPen(QPen(accent, 1.5))
        p.drawEllipse(QRectF(x - 7.0, y - 7.0, 14.0, 14.0))

        # Small tag next to the ring
        f = QFont(self.font())
        f.setPointSize(8)
        f.setBold(True)
        p.setFont(f)
        fm = QFontMetrics(f)
        tw = fm.horizontalAdvance(label) + 10
        th = 18
        tx = x + 11.0
        ty = y - th / 2.0
        if tx + tw > self.width() - 8:
            tx = x - 11.0 - tw
        ty = max(6.0, min(ty, self.height() - th - 6.0))
        tag_rect = QRectF(tx, ty, tw, th)
        p.setPen(QPen(accent, 1.0))
        p.setBrush(QBrush(QColor(20, 24, 32, 205)))
        p.drawRoundedRect(tag_rect, 4.0, 4.0)
        p.setPen(QPen(QColor(238, 243, 255)))
        p.drawText(tag_rect, Qt.AlignmentFlag.AlignCenter, label)
        p.restore()

    def _paint_crosshair(self, p: QPainter, local: QPoint) -> None:
        cx, cy = local.x(), local.y()
        gap = 3
        arm = 11
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        for color, width in ((QColor(0, 0, 0, 210), 3), (QColor(255, 255, 255, 245), 1)):
            p.setPen(QPen(color, width))
            p.drawLine(cx, cy - arm, cx, cy - gap)
            p.drawLine(cx, cy + gap, cx, cy + arm)
            p.drawLine(cx - arm, cy, cx - gap, cy)
            p.drawLine(cx + gap, cy, cx + arm, cy)
        p.restore()

    def _paint_loupe(self, p: QPainter, rect: QRectF) -> None:
        grid = self._session._current_grid
        r, g, b = self._session.current_rgb
        zoom = self._session.zoom
        pos = self._session.current_pos

        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor(120, 155, 210, 175), 1.0))
        p.setBrush(QBrush(QColor(24, 26, 32, 238)))
        p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 7.0, 7.0)

        grid_rect = QRect(
            int(rect.left() + _LOUPE_PAD),
            int(rect.top() + _LOUPE_PAD),
            _GRID_PX,
            _GRID_PX,
        )
        cx_ = grid_rect.x() + _GRID_PX // 2
        cy_ = grid_rect.y() + _GRID_PX // 2

        if grid:
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setClipRect(grid_rect)
            p.setPen(Qt.PenStyle.NoPen)
            half = grid.width() // 2
            center_left = cx_ - zoom // 2
            center_top = cy_ - zoom // 2
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            p.drawImage(QRect(center_left - half * zoom, center_top - half * zoom,
                              grid.width() * zoom, grid.height() * zoom), grid)

            # Highlight exact center sampled pixel
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 210), 1))
            p.drawRect(center_left - 1, center_top - 1, zoom + 1, zoom + 1)
            p.setPen(QPen(QColor(255, 255, 255, 245), 1))
            p.drawRect(center_left, center_top, zoom - 1, zoom - 1)
            p.restore()

        # Inner border around pixel viewport
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setPen(QPen(QColor(110, 120, 140, 130), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(grid_rect.adjusted(0, 0, -1, -1))
        p.restore()

        # Info section below grid
        info_top = grid_rect.bottom() + 8
        swatch_sz = 26.0
        swatch_rect = QRectF(rect.left() + _LOUPE_PAD, info_top + 2, swatch_sz, swatch_sz)
        p.setPen(QPen(QColor(255, 255, 255, 160), 1.0))
        p.setBrush(QBrush(QColor(r, g, b)))
        p.drawRoundedRect(swatch_rect, 4.0, 4.0)

        text_x = int(swatch_rect.right() + 8)
        f_hex = QFont(self.font())
        f_hex.setPointSize(9)
        f_hex.setBold(True)
        p.setFont(f_hex)
        p.setPen(QPen(QColor(242, 245, 252)))
        p.drawText(text_x, int(info_top + 13), rgb_to_hex(r, g, b).upper())

        f_sub = QFont(self.font())
        f_sub.setPointSize(7)
        p.setFont(f_sub)
        p.setPen(QPen(QColor(175, 184, 200)))
        p.drawText(text_x, int(info_top + 26), f"{r}, {g}, {b}")

        # Bottom line: logical coordinates + zoom
        p.setPen(QPen(QColor(150, 165, 190)))
        coord_rect = QRectF(
            rect.left() + _LOUPE_PAD,
            info_top + 31,
            rect.width() - _LOUPE_PAD * 2,
            16,
        )
        p.drawText(
            coord_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"({pos.x()}, {pos.y()})",
        )
        p.drawText(
            coord_rect,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"{zoom}×",
        )
        p.restore()

    def _paint_banner(
        self,
        p: QPainter,
        rect: QRectF,
        cancel_rect: QRectF,
        ctx: ThemePickContext,
    ) -> None:
        r, g, b = self._session.current_rgb
        picked_hex = rgb_to_hex(r, g, b)
        bar_hex = picked_hex if ctx.target == "bar" else ctx.current_bar_hex
        bg_hex = picked_hex if ctx.target == "bg" else ctx.current_bg_hex

        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor(125, 165, 225, 175), 1.0))
        p.setBrush(QBrush(QColor(18, 21, 28, 232)))
        p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 10.0, 10.0)

        x = rect.left() + 14.0
        row1_y = rect.top() + 9.0
        row1_h = 24.0

        # Scope badge pill (e.g. "SAI2" or "全局默认")
        f_badge = QFont(self.font())
        f_badge.setPointSize(8)
        f_badge.setBold(True)
        p.setFont(f_badge)
        bfm = QFontMetrics(f_badge)
        badge_w = float(bfm.horizontalAdvance(ctx.scope_label) + 14)
        badge_rect = QRectF(x, row1_y + 2.0, badge_w, 20.0)
        p.setPen(QPen(QColor(115, 168, 240, 210), 1.0))
        p.setBrush(QBrush(QColor(52, 92, 152, 165)))
        p.drawRoundedRect(badge_rect, 4.0, 4.0)
        p.setPen(QPen(QColor(238, 245, 255)))
        p.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, ctx.scope_label)
        x = badge_rect.right() + 9.0

        # Main prompt title: e.g. "正在选取：边框颜色"
        title_text = i18n.tr("正在选取：{target}", target=ctx.target_label)
        f_title = QFont(self.font())
        f_title.setPointSize(10)
        f_title.setBold(True)
        p.setFont(f_title)
        tfm = QFontMetrics(f_title)
        title_w = float(tfm.horizontalAdvance(title_text) + 4)
        p.setPen(QPen(QColor(244, 247, 255)))
        p.drawText(
            QRectF(x, row1_y, title_w, row1_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title_text,
        )
        x += title_w + 12.0

        # Live paired theme mini-preview chip ([bar strip] + [bg body "Aa"])
        preview_w = 54.0
        preview_h = 20.0
        if x + preview_w + 10.0 < cancel_rect.left():
            pr = QRectF(x, row1_y + 2.0, preview_w, preview_h)
            p.setPen(QPen(QColor(255, 255, 255, 120), 1.0))
            p.setBrush(QBrush(QColor(bg_hex)))
            p.drawRoundedRect(pr, 4.0, 4.0)
            bar_strip = QRectF(pr.left() + 1.0, pr.top() + 1.0, pr.width() - 2.0, 6.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(bar_hex)))
            p.drawRect(bar_strip)
            f_aa = QFont(self.font())
            f_aa.setPointSize(7)
            f_aa.setBold(True)
            p.setFont(f_aa)
            p.setPen(QPen(QColor(readable_ink(bg_hex))))
            p.drawText(
                QRectF(pr.left(), pr.top() + 6.0, pr.width(), pr.height() - 6.0),
                Qt.AlignmentFlag.AlignCenter,
                "Aa",
            )

        # Clickable Cancel pill on top-right
        p.setPen(QPen(QColor(255, 255, 255, 72), 1.0))
        p.setBrush(QBrush(QColor(255, 255, 255, 24)))
        p.drawRoundedRect(cancel_rect, 5.0, 5.0)
        f_btn = QFont(self.font())
        f_btn.setPointSize(8)
        p.setFont(f_btn)
        p.setPen(QPen(QColor(234, 240, 252)))
        p.drawText(cancel_rect, Qt.AlignmentFlag.AlignCenter, i18n.tr("取消 (Esc)"))

        # Row 2: Concise guidance + shortcut legend
        hint_line = i18n.tr(
            "{guidance} · 左键确认 · 滚轮缩放 · 方向键微调 · 右键取消",
            guidance=ctx.guidance_text,
        )
        f_hint = QFont(self.font())
        f_hint.setPointSize(8)
        p.setFont(f_hint)
        p.setPen(QPen(QColor(195, 208, 232)))
        p.drawText(
            QRectF(rect.left() + 14.0, rect.top() + 38.0, rect.width() - 28.0, 20.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            hint_line,
        )
        p.restore()


class ThemePointPickerSession(QObject):
    """Coordinates per-screen frozen canvases for interactive theme-point picking."""

    pointPicked = pyqtSignal(int, int, str)  # (logical_x, logical_y, "#rrggbb")
    canceled = pyqtSignal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._active = False
        self._context: ThemePickContext | None = None
        self._snapshots: list[ScreenSnapshot] = []
        self._canvases: list[_ScreenPickerCanvas] = []
        self._active_canvas: _ScreenPickerCanvas | None = None
        self._current_pos = QPoint(0, 0)
        self._current_rgb: tuple[int, int, int] = (128, 128, 128)
        self._capture_guard = None
        self._captures = ScreenQueue(self, self._capture_screen, self._release_capture_guard)
        self._current_grid: QImage | None = None
        self._zoom = _DEFAULT_ZOOM
        self._app_filter_installed = False
        self._saw_activation = False
        self._activated_mono = 0.0
        self._deactivate_grace_sec = 0.25

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def context(self) -> ThemePickContext | None:
        return self._context

    @property
    def current_pos(self) -> QPoint:
        return QPoint(self._current_pos)

    @property
    def current_rgb(self) -> tuple[int, int, int]:
        return self._current_rgb

    @property
    def current_grid(self) -> list[list[tuple[int, int, int]]] | None:
        return sample_snapshot_grid(self._snapshots, self._current_pos, _loupe_radius_for_zoom(self._zoom))

    @property
    def zoom(self) -> int:
        return self._zoom

    @property
    def canvases(self) -> list[_ScreenPickerCanvas]:
        return list(self._canvases)

    def start(
        self,
        context: ThemePickContext,
        *,
        snapshots: Sequence[ScreenSnapshot] | None = None,
        initial_pos: QPoint | None = None,
        capture_fn: Callable[[], list[ScreenSnapshot]] | None = None,
    ) -> bool:
        """Start an interactive theme-point picking session.

        Returns ``True`` if at least one screen snapshot was captured and the
        overlay is active, or ``False`` if screen capture failed (emitting
        ``canceled`` cleanly).
        """
        if self._active:
            self._teardown()

        pos = QPoint(initial_pos) if initial_pos is not None else QCursor.pos()
        if snapshots is not None or callable(capture_fn):
            snaps = list(snapshots) if snapshots is not None else capture_fn()
        else:
            self._captures.begin(pos)
            snaps = self._snapshots = []
            # Never substitute an adjacent monitor when the requested
            # display failed: Enter would confirm a different pixel.
            self._captures.take()
        if not snaps:
            self._captures.clear()
            self.canceled.emit()
            return False

        self._context = context
        self._snapshots = snaps
        self._zoom = _DEFAULT_ZOOM
        self._active = True
        self._saw_activation = False
        self._activated_mono = 0.0

        self._canvases = [_ScreenPickerCanvas(self, snap) for snap in snaps]
        self._update_sample_at(pos, active_canvas=None)

        app = QApplication.instance()
        if app is not None and not self._app_filter_installed:
            app.installEventFilter(self)
            self._app_filter_installed = True

        for canvas in self._canvases:
            canvas.show()
            canvas.raise_()

        target_canvas = self._active_canvas or (self._canvases[0] if self._canvases else None)
        if target_canvas is not None:
            target_canvas.activateWindow()
            target_canvas.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
            if self._captures.pending and QApplication.platformName() == 'windows':
                # A fast move/click must not reach the underlying application
                # while another monitor still lacks its frozen canvas.
                if QWidget.mouseGrabber() is None:
                    target_canvas.grabMouse()
                    self._capture_guard = target_canvas
                if QWidget.mouseGrabber() is not target_canvas:
                    while self._captures.take():
                        pass
        return self._active

    def _release_capture_guard(self):
        guard, self._capture_guard = self._capture_guard, None
        if guard is not None and QWidget.mouseGrabber() is guard:
            guard.releaseMouse()

    def _capture_screen(self, index, screen):
        shots = capture_screen_snapshots([screen], first_index=index)
        if self._active and not shots:
            self.cancel()
            return
        for snap in shots:
            self._snapshots.append(snap)
            if self._active:
                canvas = _ScreenPickerCanvas(self, snap)
                canvas.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
                self._canvases.append(canvas)
                canvas.show()
                pos = QCursor.pos()
                if snap.geometry.contains(pos):
                    self._update_sample_at(pos, canvas)

    def eventFilter(self, obj, event) -> bool:
        if self._active and event is not None:
            etype = event.type()
            if etype == QEvent.Type.WindowActivate and obj in self._canvases:
                if not self._saw_activation:
                    self._saw_activation = True
                    self._activated_mono = time.monotonic()
            elif etype == QEvent.Type.ApplicationDeactivate and self._saw_activation:
                elapsed = time.monotonic() - self._activated_mono
                if elapsed >= self._deactivate_grace_sec:
                    # User Alt+Tab'd away or a system modal stole focus after the
                    # overlay settled: exit cleanly so the frozen screenshot never
                    # traps the desktop.
                    self.cancel()
        return super().eventFilter(obj, event)

    def _canvas_for_pos(self, global_pos: QPoint) -> _ScreenPickerCanvas | None:
        for canvas in self._canvases:
            if canvas.snapshot.geometry.contains(global_pos):
                return canvas
        return self._canvases[0] if self._canvases else None

    def _clamp_to_virtual_bounds(self, pos: QPoint) -> QPoint:
        if not self._snapshots:
            return pos
        for snap in self._snapshots:
            if snap.geometry.contains(pos):
                return pos
        # Clamp onto nearest snapshot geometry
        best = self._snapshots[0].geometry
        best_dist = None
        for snap in self._snapshots:
            g = snap.geometry
            cx = max(g.left(), min(pos.x(), g.right()))
            cy = max(g.top(), min(pos.y(), g.bottom()))
            d = (pos.x() - cx) ** 2 + (pos.y() - cy) ** 2
            if best_dist is None or d < best_dist:
                best_dist = d
                best = g
        return QPoint(
            max(best.left(), min(pos.x(), best.right())),
            max(best.top(), min(pos.y(), best.bottom())),
        )

    def _update_sample_at(
        self, global_pos: QPoint, active_canvas: _ScreenPickerCanvas | None = None
    ) -> None:
        clamped = self._clamp_to_virtual_bounds(global_pos)
        self._current_pos = clamped
        prev_canvas = self._active_canvas
        self._active_canvas = active_canvas or self._canvas_for_pos(clamped)

        rgb = sample_snapshot_pixel(self._snapshots, clamped)
        if rgb is not None:
            self._current_rgb = rgb
        radius = _loupe_radius_for_zoom(self._zoom)
        self._current_grid = _grid_image(self._snapshots, clamped, radius)

        if prev_canvas is not None and prev_canvas is not self._active_canvas:
            prev_canvas.update()
        if self._active_canvas is not None:
            self._active_canvas.update()

    def _on_cursor_moved(
        self, global_pos: QPoint, active_canvas: _ScreenPickerCanvas | None = None
    ) -> None:
        if not self._active:
            return
        if self._capture_guard is not None:
            self._captures.take(global_pos)
            if not self._active:
                return
            active_canvas = None  # the grabber may be on a different monitor
        self._update_sample_at(global_pos, active_canvas=active_canvas)

    def nudge_cursor(self, dx: int, dy: int) -> None:
        """Move the sampling point by ``(dx, dy)`` logical pixels via arrow keys."""
        if not self._active:
            return
        proposed = self._current_pos + QPoint(dx, dy)
        if self._captures.pending:
            self._captures.take(proposed)
            if not self._active:
                return
        new_pos = self._clamp_to_virtual_bounds(proposed)
        self._update_sample_at(new_pos, active_canvas=None)
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                QCursor.setPos(new_pos)
            except Exception:
                pass

    def adjust_zoom(self, step: int) -> int:
        """Adjust magnifier zoom in ``_ZOOM_STEP`` increments within ``[4, 20]``."""
        new_zoom = max(_MIN_ZOOM, min(_MAX_ZOOM, self._zoom + int(step) * _ZOOM_STEP))
        if new_zoom != self._zoom:
            self._zoom = new_zoom
            if self._active:
                radius = _loupe_radius_for_zoom(self._zoom)
                self._current_grid = _grid_image(
                    self._snapshots, self._current_pos, radius
                )
                if self._active_canvas is not None:
                    self._active_canvas.update()
        return self._zoom

    def confirm_current(self) -> None:
        """Confirm the currently hovered pixel and end the session."""
        if not self._active:
            return
        x, y = self._current_pos.x(), self._current_pos.y()
        hex_color = rgb_to_hex(*self._current_rgb)
        self._teardown()
        self.pointPicked.emit(x, y, hex_color)

    def cancel(self) -> None:
        """Abort the session without modifying any theme color or coordinate."""
        if not self._active:
            return
        self._teardown()
        self.canceled.emit()

    def _teardown(self) -> None:
        self._captures.clear()
        self._release_capture_guard()
        self._active = False
        self._saw_activation = False
        self._activated_mono = 0.0
        if self._app_filter_installed:
            app = QApplication.instance()
            if app is not None:
                try:
                    app.removeEventFilter(self)
                except Exception:
                    pass
            self._app_filter_installed = False

        canvases = self._canvases
        self._canvases = []
        self._active_canvas = None
        for canvas in canvases:
            try:
                canvas.hide()
                canvas.close()
                canvas.deleteLater()
            except RuntimeError:
                pass
        self._snapshots = []
        self._current_grid = None
