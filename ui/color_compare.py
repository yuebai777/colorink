"""Color comparison state, crescent geometry, animation, and painting.

Provides a self-contained, modular before/after color comparison feature for
:class:`ui.color_preview_box.ColorPreviewBox`:

* **3:7 visual hierarchy** — the current color occupies ~70% as a dominant
  top-left circle, while the previous (anchor) color sits seamlessly tucked
  along the bottom-right as a ~30% crescent with **zero** dividing stroke.
* **Subtle slide-out animation** — collapsed (hidden) on startup and right
  after eyedropper / external picks; slides out smoothly (~160 ms OutCubic)
  once the user starts adjusting a new color.
* **Hover-to-revert interaction** — hovering the bottom-right crescent reveals
  a crisp contrast-adaptive ``↺`` icon; clicking reverts to the anchor color
  (preserving source-space precision) and collapses the crescent.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from PyQt6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
from PyQt6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen

# Offset distance of the top-left current-color disc relative to radius R.
# For two equal circles of radius R separated by d = 0.60 * R:
#   intersection area fraction = (2/pi)*acos(0.30) - (0.60/pi)*sqrt(1 - 0.30^2)
#                              = 0.6238 ≈ 62%  (crescent ≈ 38%, golden-ratio split).
CRESCENT_OFFSET_RATIO = 0.60
# Area fraction of the right-hand previous-color crescent band in rectangular
# (ringless / square) swatches, matching the circle mode's ~62% : 38% split.
RECT_COMPARE_RATIO = 0.38
_INV_SQRT2 = 1.0 / math.sqrt(2.0)

# Sources that establish a fresh baseline color (collapse comparison).
RESET_SOURCES = frozenset({"init", "picker", "sync", "compare_revert"})
# Sources that are internal view/slot switches (do not mutate compare state).
PASSTHROUGH_SOURCES = frozenset({"slot_change", "swap"})


def _same_rgb(a: QColor | None, b: QColor | None) -> bool:
    if a is None or b is None:
        return False
    return a.red() == b.red() and a.green() == b.green() and a.blue() == b.blue()


def _copy_source_values(values: dict | None) -> dict | None:
    return dict(values) if isinstance(values, dict) else None


@dataclass
class _SlotCompare:
    anchor_color: QColor | None = None
    anchor_space: str = "rgb"
    anchor_values: dict | None = None
    active: bool = False
    editing: bool = False


class ColorCompareState:
    """Per-slot (fg/bg) before/after comparison state machine.

    Pure logic with no QWidget dependency so it can be unit-tested in
    isolation and shared cleanly across the main window and floating panels.
    """

    def __init__(self, *, enabled: bool = True) -> None:
        self._enabled: bool = bool(enabled)
        self._slots: dict[str, _SlotCompare] = {
            "fg": _SlotCompare(),
            "bg": _SlotCompare(),
        }

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        """Enable or disable comparison globally.

        Disabling collapses every slot's active crescent; re-enabling starts
        cleanly from each slot's latest baseline color so stale pre-disable
        anchors never flash back into view.
        """
        flag = bool(enabled)
        if flag == self._enabled:
            return
        self._enabled = flag
        for st in self._slots.values():
            st.active = False
            st.editing = False

    def _slot(self, slot: str) -> _SlotCompare:
        key = "bg" if slot == "bg" else "fg"
        return self._slots[key]

    def reset_slot(
        self,
        slot: str,
        color: QColor,
        source_space: str = "rgb",
        source_values: dict | None = None,
    ) -> None:
        """Set a fresh baseline color for *slot* and collapse the crescent."""
        st = self._slot(slot)
        st.anchor_color = QColor(color)
        st.anchor_space = source_space or "rgb"
        st.anchor_values = _copy_source_values(source_values)
        st.active = False
        st.editing = False

    def on_color_change(
        self,
        slot: str,
        prev_color: QColor,
        prev_space: str,
        prev_values: dict | None,
        new_color: QColor,
        source: str,
    ) -> None:
        """Advance comparison state in response to a color update."""
        if source in PASSTHROUGH_SOURCES:
            return
        if not self._enabled or source in RESET_SOURCES:
            self.reset_slot(slot, new_color, prev_space, prev_values)
            return

        st = self._slot(slot)
        if not st.editing:
            # First step of a new editing gesture: lock the pre-edit color as
            # the comparison anchor so dragging slides the old color out.
            st.anchor_color = QColor(prev_color)
            st.anchor_space = prev_space or "rgb"
            st.anchor_values = _copy_source_values(prev_values)
            st.editing = True

        if st.anchor_color is not None and not _same_rgb(st.anchor_color, new_color):
            st.active = True
        elif _same_rgb(st.anchor_color, new_color):
            st.active = False

        # Discrete one-shot picks (e.g. clicking a history swatch) do not emit
        # interactionFinished, so end the editing gesture immediately while
        # keeping the comparison crescent visible.
        if source == "history":
            st.editing = False

    def finish_interaction(self, slot: str) -> None:
        """Mark the current drag/edit gesture finished while keeping the
        comparison crescent visible for review or one-click revert."""
        self._slot(slot).editing = False

    def swap_slots(self) -> None:
        """Swap fg and bg comparison states when slots are swapped."""
        self._slots["fg"], self._slots["bg"] = self._slots["bg"], self._slots["fg"]

    def get_slot_compare(self, slot: str) -> tuple[QColor | None, bool]:
        """Return ``(anchor_color, active)`` for *slot*."""
        if not self._enabled:
            return (None, False)
        st = self._slot(slot)
        if st.anchor_color is None or not st.active:
            return (QColor(st.anchor_color) if st.anchor_color is not None else None, False)
        return (QColor(st.anchor_color), True)

    def get_revert_target(self, slot: str) -> tuple[QColor, str, dict | None] | None:
        """Return ``(color, source_space, source_values)`` to revert to, or None."""
        if not self._enabled:
            return None
        st = self._slot(slot)
        if not st.active or st.anchor_color is None:
            return None
        return (QColor(st.anchor_color), st.anchor_space, _copy_source_values(st.anchor_values))


class CompareAnimator:
    """Subtle slide-out animation + hover state controller for a preview box."""

    DURATION_MS = 160

    def __init__(self, widget) -> None:
        self._widget = widget
        self.color: QColor | None = None
        self.active: bool = False
        self.progress: float = 0.0
        self.hovered: bool = False
        self._anim: QVariantAnimation | None = None

    @property
    def visible(self) -> bool:
        return self.color is not None and self.progress > 0.005

    def set_state(
        self,
        color: QColor | None,
        active: bool,
        *,
        animate: bool = True,
    ) -> None:
        new_color = QColor(color) if color is not None else None
        new_active = bool(active and new_color is not None)
        color_changed = not _same_rgb(self.color, new_color)
        active_changed = new_active != self.active

        if new_color is not None:
            self.color = new_color
        elif not new_active and self.progress <= 0.005:
            self.color = None

        self.active = new_active
        if not new_active:
            self.hovered = False

        target = 1.0 if new_active else 0.0
        if not animate:
            self._stop_anim()
            self.progress = target
            if not new_active and new_color is None:
                self.color = None
            self._widget.update()
            return

        if abs(self.progress - target) > 0.001:
            self._animate_to(target)
        elif color_changed or active_changed:
            self._widget.update()

    def set_hovered(self, hovered: bool) -> bool:
        """Update hover flag; returns True if visual state changed."""
        flag = bool(hovered and self.active and self.progress > 0.25)
        if flag == self.hovered:
            return False
        self.hovered = flag
        self._widget.update()
        return True

    def _stop_anim(self) -> None:
        if self._anim is not None:
            try:
                self._anim.stop()
            except RuntimeError:
                pass

    def _animate_to(self, target: float) -> None:
        from ui.panels.transitions import scaled_duration_ms

        dur_ms = scaled_duration_ms(self.DURATION_MS)
        if dur_ms <= 0:
            self._stop_anim()
            self.progress = max(0.0, min(1.0, float(target)))
            if not self.active and self.progress <= 0.005:
                self.progress = 0.0
                self.hovered = False
            self._widget.update()
            return
        if self._anim is None:
            anim = QVariantAnimation(self._widget)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(self._on_tick)
            anim.finished.connect(self._on_finished)
            self._anim = anim
        self._anim.stop()
        self._anim.setDuration(dur_ms)
        self._anim.setStartValue(float(self.progress))
        self._anim.setEndValue(float(target))
        self._anim.start()

    def _on_tick(self, value) -> None:
        self.progress = max(0.0, min(1.0, float(value)))
        self._widget.update()

    def _on_finished(self) -> None:
        if not self.active and self.progress <= 0.005:
            self.progress = 0.0
            self.hovered = False
        self._widget.update()


# ── Geometry, hit-testing, and painting ──────────────────────────────────


def _circle_current_center(
    cx: float, cy: float, r: float, progress: float,
) -> tuple[float, float]:
    """Top-left shifted center of the dominant current-color circle."""
    d = r * CRESCENT_OFFSET_RATIO * max(0.0, min(1.0, progress))
    shift = d * _INV_SQRT2
    return (cx - shift, cy - shift)


def _contrast_ink(bg: QColor) -> QColor:
    """High-contrast dark or light ink for icons drawn over *bg*."""
    # Relative perceived luminance (ITU-R BT.709)
    lum = 0.2126 * bg.red() + 0.7152 * bg.green() + 0.0722 * bg.blue()
    if lum > 148.0:
        return QColor(24, 24, 24, 232)
    return QColor(255, 255, 255, 238)


def draw_revert_icon(
    painter: QPainter, cx: float, cy: float, size: float, bg_color: QColor,
) -> None:
    """Draw a crisp vector ``↺`` counter-clockwise revert icon centered at (cx, cy)."""
    r = max(2.2, size * 0.42)
    stroke = max(1.15, size * 0.14)
    ink = _contrast_ink(bg_color)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(ink, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    # Open arc spanning 270° clockwise from 145° (top-left) to -125° (bottom-left),
    # with the arrowhead at 145° pointing counter-clockwise (tangent = 235°).
    arc_rect = QRectF(cx - r, cy - r, r * 2.0, r * 2.0)
    start_deg = 145.0
    span_deg = -270.0
    painter.drawArc(arc_rect, int(start_deg * 16), int(span_deg * 16))

    # Symmetric chevron wings swept back ±42° from the reverse tangent (55°).
    tip_rad = math.radians(start_deg)
    tip_x = cx + r * math.cos(tip_rad)
    tip_y = cy - r * math.sin(tip_rad)
    ah = max(2.0, r * 0.62)
    rev_tangent = start_deg - 90.0  # 55°
    wing1 = math.radians(rev_tangent + 42.0)
    wing2 = math.radians(rev_tangent - 42.0)
    painter.drawLine(
        QPointF(tip_x, tip_y),
        QPointF(tip_x + ah * math.cos(wing1), tip_y - ah * math.sin(wing1)),
    )
    painter.drawLine(
        QPointF(tip_x, tip_y),
        QPointF(tip_x + ah * math.cos(wing2), tip_y - ah * math.sin(wing2)),
    )
    painter.restore()


def paint_circle_compare(
    painter: QPainter,
    cx: float,
    cy: float,
    r: float,
    current_color: QColor,
    compare_color: QColor | None,
    progress: float,
    hovered: bool = False,
) -> None:
    """Paint a borderless 3:7 current-disc + bottom-right old-color crescent.

    When *progress* <= 0 or *compare_color* is None, paints a solid current
    circle. No stroke is drawn anywhere between or around the two colors.
    """
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)

    if compare_color is None or progress <= 0.005:
        painter.setBrush(QBrush(current_color))
        painter.drawEllipse(QPointF(cx, cy), r, r)
        painter.restore()
        return

    # Clip everything cleanly to the disc boundary.
    disc = QPainterPath()
    disc.addEllipse(QPointF(cx, cy), r, r)
    painter.setClipPath(disc)

    # 1) Base disc filled with the previous (compare) color -> visible as the
    #    bottom-right crescent.
    painter.setBrush(QBrush(compare_color))
    painter.drawEllipse(QPointF(cx, cy), r, r)

    # 2) Dominant top-left current-color disc (~70% area at progress=1.0),
    #    seamlessly overlapping with zero dividing stroke.
    cur_cx, cur_cy = _circle_current_center(cx, cy, r, progress)
    painter.setBrush(QBrush(current_color))
    painter.drawEllipse(QPointF(cur_cx, cur_cy), r, r)

    # 3) Hover revert icon centered in the thickest part of the crescent.
    if hovered and progress > 0.25:
        d = r * CRESCENT_OFFSET_RATIO * progress
        # Midpoint along the bottom-right 45° ray between inner arc (r - d) and outer arc (r)
        icon_dist = r - d * 0.50
        ix = cx + icon_dist * _INV_SQRT2
        iy = cy + icon_dist * _INV_SQRT2
        icon_size = max(6.0, min(d * 0.68, r * 0.40))
        draw_revert_icon(painter, ix, iy, icon_size, compare_color)

    painter.restore()


def hit_test_circle_compare(
    px: float,
    py: float,
    cx: float,
    cy: float,
    r_outer: float,
    r_inner: float,
    progress: float,
) -> bool:
    """Return True if *(px, py)* lies inside the visible bottom-right crescent."""
    if progress <= 0.15:
        return False
    dx = px - cx
    dy = py - cy
    if dx * dx + dy * dy > r_outer * r_outer:
        return False
    cur_cx, cur_cy = _circle_current_center(cx, cy, r_inner, progress)
    cdx = px - cur_cx
    cdy = py - cur_cy
    return cdx * cdx + cdy * cdy > r_inner * r_inner


def _rect_divider_metrics(
    rect: QRectF, progress: float,
) -> tuple[float, float, float, float, float]:
    """Return ``(x_mid, x_top, x_bot, skew, sagitta)`` for the diagonal convex arc.

    The divider sweeps diagonally from top-right to bottom-left along a smooth
    quadratic curve ``x(u) = x_mid - skew * u - sagitta * u^2`` (``u in [-1, 1]``),
    mirroring the circle mode's top-left current / bottom-right old crescent
    aesthetic while spanning the full swatch height with an exact ~62% : 38%
    area split.
    """
    p = max(0.0, min(1.0, progress))
    w, h = rect.width(), rect.height()
    sagitta = min(w * 0.11, h * 0.22) * p
    skew = w * 0.22 * math.sqrt(p)
    x_avg = rect.left() + w * (1.0 - RECT_COMPARE_RATIO * p)
    x_mid = x_avg + sagitta / 3.0
    x_top = x_mid + skew - sagitta
    x_bot = x_mid - skew - sagitta
    return (x_mid, x_top, x_bot, skew, sagitta)


def paint_rect_compare(
    painter: QPainter,
    rect: QRectF,
    corner_radius: float,
    current_color: QColor,
    compare_color: QColor | None,
    progress: float,
    hovered: bool = False,
) -> None:
    """Paint a borderless 62:38 angled crescent split inside a rectangular swatch.

    The dominant top-left current color (~62%) curves diagonally down-right
    against a full-height bottom-right previous-color crescent (~38%).
    """
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)

    clip = QPainterPath()
    if corner_radius > 0.0:
        clip.addRoundedRect(rect, corner_radius, corner_radius)
    else:
        clip.addRect(rect)

    if compare_color is None or progress <= 0.005:
        painter.setBrush(QBrush(current_color))
        painter.drawPath(clip)
        painter.restore()
        return

    painter.setClipPath(clip)
    painter.setBrush(QBrush(compare_color))
    painter.drawRect(rect)

    x_mid, x_top, x_bot, _skew, sagitta = _rect_divider_metrics(rect, progress)
    cy = rect.center().y()
    cur_path = QPainterPath()
    cur_path.moveTo(rect.left() - rect.width(), rect.top())
    cur_path.lineTo(x_top, rect.top())
    cur_path.quadTo(x_mid + sagitta, cy, x_bot, rect.bottom())
    cur_path.lineTo(rect.left() - rect.width(), rect.bottom())
    cur_path.closeSubpath()
    painter.setBrush(QBrush(current_color))
    painter.drawPath(cur_path)

    if hovered and progress > 0.25:
        band_w = max(1.0, rect.right() - x_mid)
        ix = x_mid + band_w * 0.54
        iy = cy + rect.height() * 0.10
        icon_size = max(6.0, min(band_w * 0.56, rect.height() * 0.45))
        draw_revert_icon(painter, ix, iy, icon_size, compare_color)

    painter.restore()


def hit_test_rect_compare(
    px: float, py: float, rect: QRectF, progress: float,
) -> bool:
    """Return True if *(px, py)* lies in the bottom-right diagonal crescent of *rect*."""
    if progress <= 0.15 or not rect.contains(QPointF(px, py)):
        return False
    half_h = rect.height() * 0.5
    if half_h <= 0.0:
        return False
    x_mid, _x_top, _x_bot, skew, sagitta = _rect_divider_metrics(rect, progress)
    u = (py - rect.center().y()) / half_h
    x_bound = x_mid - skew * u - sagitta * (u * u)
    return px > x_bound


# ── ColorPreviewBox thin-adapter helpers ─────────────────────────────────


def hit_preview_compare(box, px: float, py: float) -> bool:
    """Hit-test the active slot's comparison crescent on *box*."""
    is_trans = box.fg_transparent if box.active_slot == "fg" else box.bg_transparent
    cmp = box._compare
    if is_trans or not cmp.active or cmp.color is None:
        return False
    rects = box._ringless_swatch_rects()
    if rects is not None:
        rect = rects[0] if box.active_slot == "fg" else rects[1]
        return hit_test_rect_compare(px, py, rect, cmp.progress)
    fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r = box.legacy_circle_geometry()
    cx, cy, r = (fg_cx, fg_cy, fg_r) if box.active_slot == "fg" else (bg_cx, bg_cy, bg_r)
    if box._swatch_shape == "square":
        half = max(4.0, r * 0.84)
        return hit_test_rect_compare(px, py, QRectF(cx - half, cy - half, half * 2.0, half * 2.0), cmp.progress)
    return hit_test_circle_compare(px, py, cx, cy, r, max(1.0, r - 2.75), cmp.progress)


def handle_preview_compare_press(box, event, px: float, py: float) -> bool:
    """Handle a click on the compare crescent; return True if consumed."""
    if not hit_preview_compare(box, px, py):
        return False
    if event.button() == Qt.MouseButton.LeftButton:
        from ui.color_session import request_compare_revert
        request_compare_revert(box)
    elif event.button() == Qt.MouseButton.RightButton and box._compare.color is not None:
        box._show_color_context_menu(box._compare.color)
    return True


def paint_preview_ringless_swatch(box, painter: QPainter, rect: QRectF, radius: float, color: QColor, active: bool) -> None:
    """Paint a ringless swatch with optional active-slot comparison crescent."""
    bw = 2.5 if active else 1.0
    r = max(0.0, radius - (0.75 if active else 0.0))
    inner = rect.adjusted(bw / 2.0, bw / 2.0, -bw / 2.0, -bw / 2.0)
    if active and box._compare.visible:
        paint_rect_compare(painter, inner, r, color, box._compare.color, box._compare.progress, box._compare.hovered)
        painter.setBrush(Qt.BrushStyle.NoBrush)
    else:
        painter.setBrush(QBrush(color))
    painter.setPen(QPen(box.active_border_color if active else box.inactive_border_color, bw))
    painter.drawRoundedRect(inner, r, r)

