"""Transparent-swatch button + checker drawing for ColorPreviewBox.

Kept separate from ``color_preview_box.py`` so that module stays under
the project's pure-LOC ceiling.

The transparent tile is a capsule (pill) button rendered beside the
fg/bg swatches: below them in the legacy bottom-left position, above
them in the top-left position (vertical mirror), or as a same-size
swatch in the ringless row. Clicking it marks the active slot as
transparent; the actual sync-side write is handled by the main window
(companion protocol supports ``IsColorTransparent``, memory modes do not
yet).
"""

from __future__ import annotations

import math
from typing import cast

from PyQt6.QtCore import QPointF, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
)
from PyQt6.QtWidgets import QWidget

# Legacy circles layout: the widget box is 60px at wheel_scale=1.0.
# The tile is a horizontal capsule; only its HEIGHT scales with the box.
_LEGACY_TILE_FACTOR = 16.0
_TILE_GAP = 2  # px between the fg/bg swatches and the capsule (both modes)

# Highlight color when the active slot is transparent (user-specified blue).
TRANSPARENT_ACTIVE_COLOR = QColor(131, 155, 201)


def _capsule_region(rect: QRect) -> QRegion:
    """Hit region matching a horizontal capsule: two half-circle ends + a
    rectangular middle. Lets clicks in the capsule's corner notches fall
    through to whatever is underneath."""
    h = rect.height()
    r = h // 2
    mid_w = max(0, rect.width() - h)
    mid = QRegion(QRect(rect.x() + r, rect.y(), mid_w, h))
    left = QRegion(QRect(rect.x(), rect.y(), h, h), QRegion.RegionType.Ellipse)
    right = QRegion(QRect(rect.x() + rect.width() - h, rect.y(), h, h),
                    QRegion.RegionType.Ellipse)
    return mid.united(left).united(right)


def apply_preview_mouse_mask(box) -> None:
    """Restrict mouse events on the floating preview box to its interactive
    areas (swatch circles/rects + transparent capsule).

    The preview box is raised above the color wheel / LAB square and its
    rect is mostly transparent. Without a mask those transparent parts
    swallow hover/drag events that should reach the wheel below — the
    crosshair cursor stops appearing over the covered arc and hue-ring
    drags stop tracking the mouse. The mask makes only the actual swatches
    (+ capsule) clickable and lets everything else pass through.
    """
    if getattr(box, "_mask_suspended", False):
        # A caller is probing placements (see preview_clearance.fit_scope);
        # building a region per trial is pure waste — one mask at the end.
        return
    region = QRegion()
    rects = box._ringless_swatch_rects()
    if rects is not None:
        for rect in rects:
            region = region.united(QRegion(rect.toRect().adjusted(-3, -3, 3, 3)))
    else:
        fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r = box.legacy_circle_geometry()
        # Centres must match the paint code EXACTLY (unpadded radii), only
        # the mask radius gets a small pad for the border stroke. Using the
        # padded radius as the centre offset shifted the ellipse 3px away
        # from the drawn circle and swallowed clicks on its edge arc.
        for cx_, cy_, r in ((fg_cx, fg_cy, fg_r + 4.0), (bg_cx, bg_cy, bg_r + 4.0)):
            region = region.united(QRegion(
                QRectF(cx_ - r, cy_ - r, r * 2, r * 2).toRect(),
                QRegion.RegionType.Ellipse,
            ))
    tile = box._trans_tile.geometry()
    if tile.isValid() and not tile.isEmpty():
        region = region.united(QRegion(tile.adjusted(-4, -4, 4, 4)))
    if region.isEmpty():
        box.clearMask()
    else:
        box.setMask(region)


def clip_out_circle(
    painter: QPainter, rect: QRect, cx: float, cy: float, r: float,
) -> None:
    """Clip *painter* to *rect* minus the front circle at *(cx, cy, r)* so
    the back circle does not bleed through the front circle's transparent ring gap."""
    clip = QPainterPath()
    clip.addRect(QRectF(rect))
    hole = QPainterPath()
    hole.addEllipse(QPointF(cx, cy), r, r)
    painter.setClipPath(clip.subtracted(hole))


def clip_out_square(
    painter: QPainter, rect: QRect, cx: float, cy: float, half: float,
) -> None:
    """Clip *painter* to *rect* minus the front square centred at *(cx, cy)*."""
    clip = QPainterPath()
    clip.addRect(QRectF(rect))
    hole = QPainterPath()
    hole.addRect(QRectF(cx - half, cy - half, half * 2.0, half * 2.0))
    painter.setClipPath(clip.subtracted(hole))


def draw_square_swatch(
    painter: QPainter,
    cx: float,
    cy: float,
    half: float,
    color: QColor,
    active: bool,
    active_border: QColor,
    inactive_border: QColor,
    compare: tuple[QColor | None, float, bool] | None = None,
) -> None:
    """Draw a PS-style square swatch with crisp inner white rim and outer frame."""
    outer_rect = QRectF(cx - half, cy - half, half * 2.0, half * 2.0)
    bw = 2.0 if active else 1.0
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    # Fill colour core inside a 1px white inner border + outer frame.
    inset_fill = bw + 1.0
    fill_rect = outer_rect.adjusted(inset_fill, inset_fill, -inset_fill, -inset_fill)
    if fill_rect.width() > 0 and fill_rect.height() > 0:
        if compare is not None and compare[0] is not None and compare[1] > 0.005:
            from ui.color_compare import paint_rect_compare
            paint_rect_compare(painter, fill_rect, 0.0, color, compare[0], compare[1], compare[2])
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawRect(fill_rect)
    # 1px inner crisp white (or subtle light gray if fill itself is very bright white)
    inner_rim = QColor("#e2e2e2") if (not active and color.lightness() > 240) else QColor("#ffffff")
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(inner_rim, 1.0))
    painter.drawRect(outer_rect.adjusted(bw + 0.5, bw + 0.5, -(bw + 0.5), -(bw + 0.5)))
    # Outer active/inactive frame
    painter.setPen(QPen(active_border if active else inactive_border, bw))
    painter.drawRect(outer_rect.adjusted(bw / 2.0, bw / 2.0, -bw / 2.0, -bw / 2.0))
    painter.restore()


def paint_legacy_square_swatches(box, painter: QPainter) -> None:
    """Paint overlapping PS-style square fg/bg swatches inside *box*'s geometry."""
    fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r = box.legacy_circle_geometry()
    fg_half = max(4.0, fg_r * 0.84)
    bg_half = max(4.0, bg_r * 0.84)
    fg_active = box.active_slot == "fg" and not box.fg_transparent
    bg_active = box.active_slot == "bg" and not box.bg_transparent
    cmp_anim = getattr(box, "_compare", None)
    cmp_args = (
        (cmp_anim.color, cmp_anim.progress, cmp_anim.hovered)
        if cmp_anim is not None and cmp_anim.visible
        else None
    )
    if box.active_slot == "fg":
        clip_out_square(painter, box.rect(), fg_cx, fg_cy, fg_half)
        draw_square_swatch(painter, bg_cx, bg_cy, bg_half, box.bg_color, bg_active,
                           box.active_border_color, box.inactive_border_color)
        painter.setClipping(False)
        draw_square_swatch(painter, fg_cx, fg_cy, fg_half, box.fg_color, fg_active,
                           box.active_border_color, box.inactive_border_color,
                           compare=cmp_args if fg_active else None)
    else:
        clip_out_square(painter, box.rect(), bg_cx, bg_cy, bg_half)
        draw_square_swatch(painter, fg_cx, fg_cy, fg_half, box.fg_color, fg_active,
                           box.active_border_color, box.inactive_border_color)
        painter.setClipping(False)
        draw_square_swatch(painter, bg_cx, bg_cy, bg_half, box.bg_color, bg_active,
                           box.active_border_color, box.inactive_border_color,
                           compare=cmp_args if bg_active else None)


def hit_test_square_swatch(box, px: float, py: float) -> str | None:
    """Hit-test PS-style square swatches respecting z-order."""
    fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r = box.legacy_circle_geometry()
    fg_half = max(4.0, fg_r * 0.84)
    bg_half = max(4.0, bg_r * 0.84)
    in_fg = abs(px - fg_cx) <= fg_half and abs(py - fg_cy) <= fg_half
    in_bg = abs(px - bg_cx) <= bg_half and abs(py - bg_cy) <= bg_half
    if box.active_slot == "fg":
        return "fg" if in_fg else ("bg" if in_bg else None)
    return "bg" if in_bg else ("fg" if in_fg else None)


def _checker_pixmap(cell: int = 4, dpr: float = 1.0) -> QPixmap:
    """Build a crisp High-DPI 2×2 checkerboard tile for QBrush."""
    ratio = max(1.0, float(dpr))
    cell_px = max(1, int(round(cell * ratio)))
    pm = QPixmap(cell_px * 2, cell_px * 2)
    pm.setDevicePixelRatio(ratio)
    pm.fill(QColor(255, 255, 255))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    logical_cell = cell_px / ratio
    gray = QColor(196, 196, 196)
    p.fillRect(QRectF(0.0, 0.0, logical_cell, logical_cell), gray)
    p.fillRect(QRectF(logical_cell, logical_cell, logical_cell, logical_cell), gray)
    p.end()
    return pm


def draw_checker(painter: QPainter, rect: QRectF, cell: int = 4) -> None:
    """Fill *rect* with a light checkerboard (transparency indicator)."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(255, 255, 255)))
    painter.drawRect(rect)
    painter.setBrush(QBrush(QColor(196, 196, 196)))
    cols = max(1, int(math.ceil(rect.width() / cell)))
    rows = max(1, int(math.ceil(rect.height() / cell)))
    for r in range(rows):
        for c in range(cols):
            if (r + c) % 2 == 0:
                x = rect.x() + c * cell
                y = rect.y() + r * cell
                w = min(float(cell), rect.right() - x)
                h = min(float(cell), rect.bottom() - y)
                if w > 0 and h > 0:
                    painter.drawRect(QRectF(x, y, w, h))
    painter.restore()


class TransparentTile(QWidget):
    """Capsule (pill) transparent button rendered beside the fg/bg swatches.

    Owns its geometry, hover state, and click dispatch, so ColorPreviewBox
    only creates it and keeps its size in sync. Border colors are read
    live from the parent preview box (theme switches need no plumbing).
    """

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._hover = False
        self._sharp_corners = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

    def set_sharp_corners(self, sharp: bool) -> None:
        sharp = bool(sharp)
        if self._sharp_corners != sharp:
            self._sharp_corners = sharp
            self.update()

    @staticmethod
    def metrics(scale: float = 1.0) -> tuple[int, int]:
        """Legacy mode: ``(capsule_height, gap_below_swatches)``.

        Ringless mode no longer uses this — the tile is a same-size swatch
        placed directly by :meth:`place`.
        """
        s = max(0.01, float(scale))
        return (
            max(10, int(round(_LEGACY_TILE_FACTOR * s))),
            _TILE_GAP,
        )

    @staticmethod
    def capsule_width(height: int, available: float) -> int:
        """Width of the pill: between 2x and 3x the height, but never
        exceeding the available width (a narrow bar degrades gracefully)."""
        avail = max(0, int(available))
        return min(avail, max(height * 2, min(avail, height * 3)))

    def place_ringless(self, x_pos: float, y_pos: float, swatch_w: float, swatch_h: float) -> None:
        """Position the tile as a same-size swatch at *(x_pos, y_pos)*
        inside the fg/bg row (middle position between the two swatches)."""
        w = max(1, int(round(swatch_w)))
        h = max(1, int(round(swatch_h)))
        self.setGeometry(int(round(x_pos)), int(round(y_pos)), w, h)
        # Never call setMask on TransparentTile itself: QWidget.setMask uses a
        # 1-bit integer-pixel QRegion that hard-clips the antialiased rounded
        # border into a jagged staircase (especially visible at 125%/150% DPI).
        self.clearMask()

    def place_legacy(self, box_dim: float, scale: float = 1.0,
                     above: bool = False) -> None:
        """Position the capsule relative to the circle box.

        *above* is ``False`` by default: the capsule sits centered BELOW the
        circles, pulled up by ``2*scale`` px (half the swatch border stroke)
        so the visual gap between the bottom-most circle and the capsule is
        a constant 2 px at any scale — matching the spec.

        When *above* is ``True`` (the preview box hugs the top-left corner)
        the capsule hugs the widget top instead, mirroring the bottom-left
        placement vertically: transparent on top, circles below.
        """
        t_h, t_gap = self.metrics(scale=scale)
        w = self.capsule_width(t_h, box_dim - 2.0 * max(4.0, 6.0 * scale))
        x = (box_dim - w) / 2.0
        if above:
            # Mirror of the below-case: the capsule bottom meets the circle
            # box top (same round-tripped gap math), tile flush at y=0.
            y = 0.0
        else:
            y = box_dim + t_gap - 2.0 * scale
        self.setGeometry(int(round(x)), int(round(y)), int(w), int(t_h))
        self.clearMask()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            parent = cast(QWidget, self.parent())
            # Highlight when the *active* slot is transparent. The swatch
            # circles keep their last color; the capsule shows the state.
            slot = getattr(parent, "active_slot", "fg")
            transparent = bool(getattr(
                parent,
                "fg_transparent" if slot == "fg" else "bg_transparent",
                False,
            ))
            inactive = QColor(getattr(parent, "inactive_border_color", "#cccccc"))
            if transparent:
                stroke_w = 2.5
                border_color = TRANSPARENT_ACTIVE_COLOR
            elif self._hover:
                stroke_w = 2.0
                border_color = TRANSPARENT_ACTIVE_COLOR
            else:
                stroke_w = 1.0
                border_color = inactive

            # Inset by half the stroke width so the entire pen stays inside the
            # widget bounding box (no flat-clipped edges or corner bulges) and
            # only one unified border path is stroked.
            inset = stroke_w / 2.0
            rect = QRectF(
                inset,
                inset,
                max(1.0, self.width() - stroke_w),
                max(1.0, self.height() - stroke_w),
            )
            layout = getattr(parent, "_ringless_layout", None)
            dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
            if layout is not None and bool(
                getattr(layout, "controls_enabled", False)
            ):
                radius = 1.0 if self._sharp_corners else max(0.0, float(layout.corner_radius) - inset + 0.5)
                painter.setBrush(QBrush(_checker_pixmap(4, dpr)))
                painter.setPen(QPen(border_color, stroke_w))
                painter.drawRoundedRect(rect, radius, radius)
            else:
                inner_inset = 3.0
                inner_rect = QRectF(
                    inner_inset,
                    inner_inset,
                    max(1.0, self.width() - 2.0 * inner_inset),
                    max(1.0, self.height() - 2.0 * inner_inset),
                )
                inner_radius = 0.0 if self._sharp_corners else (inner_rect.height() / 2.0)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(_checker_pixmap(4, dpr)))
                painter.drawRoundedRect(inner_rect, inner_radius, inner_radius)

                radius = 1.0 if self._sharp_corners else (rect.height() / 2.0)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(border_color, stroke_w))
                painter.drawRoundedRect(rect, radius, radius)
        finally:
            painter.end()

    def enterEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._hover = False
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        event.accept()
