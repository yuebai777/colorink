"""ColorPreviewBox — overlapping fg/bg color circles drawn with QPainter.

Extracted from ui.main_window so the preview widget can evolve independently
(e.g. ringless mode) without touching the main window module.
"""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QCursor, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from ui import color_compare as _cmp
from ui.color_session import request_slot, request_transparent
from ui.panels.transitions import PulseAnimator, paint_preview_pulse, trigger_preview_pulse
from ui.ringless_mode import RINGLESS_ACTIVE_BORDER, RINGLESS_INACTIVE_BORDER, RinglessLayout, centered_control_offset, ringless_swatch_row
from ui.transparent_swatch import TransparentTile, apply_preview_mouse_mask, clip_out_circle, hit_test_square_swatch, paint_legacy_square_swatches

_STROKE_PAD = 3  # Default padding around swatches for the compact control bar


class ColorPreviewBox(QWidget):
    """Overlapping fg/bg color swatches (+ transparent tile)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._parent: object = parent
        self.fg_color = QColor(255, 255, 255)
        self.bg_color = QColor(128, 128, 128)
        self.fg_transparent = False
        self.bg_transparent = False
        self.position_mode = "top-left"  # "top-left" | "bottom-left"
        self.active_slot = "fg"
        self.active_border_color = QColor(RINGLESS_ACTIVE_BORDER); self.inactive_border_color = QColor(RINGLESS_INACTIVE_BORDER)
        self.fg_size = 40
        self.bg_size = 26
        self._swatch_shape = "circle"
        self._ringless_layout: RinglessLayout | None = None
        self._cached_ringless_rects: tuple[QRectF, QRectF] | None = None
        # Legacy (non-ringless) mode: the transparent tile sits ABOVE the
        # fg/bg circles when the box is anchored top-left, mirroring the
        # bottom-left placement (tile below the circles) exactly.
        self._legacy_tile_above = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self._compare = _cmp.CompareAnimator(self); self._pulse = PulseAnimator(self)
        self._compare_enabled = True
        self._trans_tile = TransparentTile(self)
        self._trans_tile.clicked.connect(lambda: request_transparent(self))

    # ── Public API ────────────────────────────────────────────────────────

    def set_theme_colors(self, active_border, inactive_border, swatch_shape=None):
        self.active_border_color = QColor(active_border)
        self.inactive_border_color = QColor(inactive_border)
        if swatch_shape in ("circle", "square"):
            self._swatch_shape = swatch_shape
            self._trans_tile.set_sharp_corners(swatch_shape == "square")
        self.update()

    def set_colors(self, fg, bg):
        self.fg_color, self.bg_color = fg, bg
        self.update()

    def set_compare_enabled(self, enabled: bool) -> None:
        # Presentation is per wheel. Hiding this crescent must not discard
        # the shared prior colour, or make a hidden hit target clickable.
        self._compare_enabled = enabled
        if not enabled:
            self._compare.set_state(None, False, animate=False)

    def set_compare_state(self, color: QColor | None, active: bool, *, animate: bool = True) -> None:
        is_trans = self.fg_transparent if self.active_slot == "fg" else self.bg_transparent
        self._compare.set_state(color, bool(self._compare_enabled and active and not is_trans), animate=animate)

    def set_transparent(self, slot, transparent):
        setattr(self, f"{slot}_transparent", bool(transparent))
        if slot == self.active_slot and transparent:
            self._compare.set_state(self._compare.color, False, animate=False)
        self.update(); self._trans_tile.update()

    def update_slot_borders(self, active_slot):
        self.active_slot = active_slot
        self.update(); self._trans_tile.update()

    def trigger_pulse(self, slot=None, color=None, *, duration_ms=140):
        return trigger_preview_pulse(self, slot, color, duration_ms=duration_ms)

    def set_ringless_layout(
        self, layout: RinglessLayout, window_width: int, title_bar_height: int,
        visualizer_height: int | None = None,
        *, left_offset: int = 0,
    ) -> None:
        """Apply ringless presentation and compute shared rectangle geometry.

        When *controls_enabled* is ``False`` the widget restores legacy
        circle presentation (``position_mode``, colors, and active slot are
        never changed; ``resize_and_position`` still works afterward).
        """
        if not layout.controls_enabled:
            self._ringless_layout = None
            self._cached_ringless_rects = None
            self.update()
            return

        self._ringless_layout = layout

        pad, gap = layout.swatch_padding, layout.swatch_gap
        sw, sh = layout.swatch_width, layout.swatch_height

        # Row layout: FG stays left of BG; the transparent tile always takes
        # the innermost (window-centre) slot on either side.
        fg_x, bg_x, tile_x = ringless_swatch_row(layout.controls_side, pad, sw, gap)
        self._cached_ringless_rects = (QRectF(float(fg_x), float(pad), float(sw), float(sh)),
                                       QRectF(float(bg_x), float(pad), float(sw), float(sh)))

        # Size the widget to exactly fit the three-swatch row.
        widget_w = pad * 2 + sw * 3 + gap * 2
        widget_h = pad * 2 + sh
        self.setFixedSize(int(widget_w), int(widget_h))
        self._trans_tile.place_ringless(float(tile_x), float(pad), float(sw), float(sh))

        # Position relative to the main picker column, excluding side docks.
        x = layout.margin
        if layout.controls_side == "right":
            x = window_width - int(widget_w) - layout.margin
        # Vertically center the swatches inside the selected control bar band
        # (the widget floats and is raised above page content).
        bar_y = 0
        if layout.control_bar_position == "bottom" and visualizer_height is not None:
            bar_y = max(0, visualizer_height - layout.control_bar_height)
        y = title_bar_height + bar_y + centered_control_offset(
            layout.control_bar_height, int(widget_h)
        ) + layout.swatch_offset_y
        self.move(left_offset + x, y)
        apply_preview_mouse_mask(self)
        self.update()

    def resize_and_position(self, wheel_size, title_bar_h, window_h, sliders_h, active_slot):
        # Clear any ringless layout state so legacy paint is restored cleanly
        self._ringless_layout = None
        self._cached_ringless_rects = None

        # Calculate scale factor relative to default wheel size 304 to dynamically scale with the color wheel width
        wheel_scale = wheel_size / 304.0
        
        self.fg_size = int(40 * wheel_scale)
        self.bg_size = int(30 * wheel_scale)
        self.active_slot = active_slot

        box_dim = int(60 * wheel_scale)
        # Compute directly from wheel_scale — width() is stale before the
        # setFixedSize below takes effect.
        t_size, t_gap = self._trans_tile.metrics(scale=wheel_scale)
        self.setFixedSize(box_dim, box_dim + t_gap + t_size)
        # Mirror symmetry: when the box sits in the top-left corner the
        # transparent tile goes ABOVE the circles (bottom-left has it below).
        self._legacy_tile_above = self.position_mode == "top-left"
        self._trans_tile.place_legacy(box_dim, wheel_scale,
                                      above=self._legacy_tile_above)
        
        # Position at the top-left corner of the window with clean margins
        margin_x = int(6 * wheel_scale)
        spacing = int(4 * wheel_scale)
        
        if self.position_mode == "top-left":
            margin_y = title_bar_h + spacing
            self.move(margin_x, margin_y)
        else:
            self.move(margin_x, window_h - sliders_h - box_dim - t_gap - t_size - int(6 * wheel_scale))
        apply_preview_mouse_mask(self)

    # 鈹€鈹€ Shared geometry 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€

    def _ringless_swatch_rects(self) -> tuple[QRectF, QRectF] | None:
        """Return defensive copies of the cached (fg, bg) rect pair, or None."""
        if self._ringless_layout is None or not self._ringless_layout.controls_enabled:
            return None
        rects = self._cached_ringless_rects
        if rects is None:
            return None
        return (QRectF(rects[0]), QRectF(rects[1]))

    # 鈹€鈹€ Drawing 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€

    def draw_circle(self, painter, cx, cy, r, color, active):
        r_inner = max(1.0, r - 2.75)
        if active and self._compare.visible:
            _cmp.paint_circle_compare(painter, cx, cy, r_inner, color, self._compare.color, self._compare.progress, self._compare.hovered)
        else:
            painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QBrush(color))
            painter.drawEllipse(QPointF(cx, cy), r_inner, r_inner)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(self.active_border_color, 2.5) if active else QPen(self.inactive_border_color, 1.0))
        painter.drawEllipse(QPointF(cx, cy), r, r)

    def _draw_ringless_paint(self, painter: QPainter) -> None:
        """Draw the two rounded-rectangle swatches for ringless mode."""
        rects = self._ringless_swatch_rects()
        if rects is None:
            return  # defensive 鈥?caller guards on _ringless_layout

        fg_rect, bg_rect = rects
        assert self._ringless_layout is not None
        radius = 1.0 if self._swatch_shape == "square" else float(self._ringless_layout.corner_radius)
        # A transparent active slot keeps the swatch colors but moves the
        # highlight to the transparent tile — no blue border here.
        bg_active = self.active_slot == "bg" and not self.bg_transparent
        fg_active = self.active_slot == "fg" and not self.fg_transparent
        self._ringless_swatch(painter, bg_rect, radius, self.bg_color, bg_active)
        self._ringless_swatch(painter, fg_rect, radius, self.fg_color, fg_active)

    def _ringless_swatch(self, painter, rect, radius, color, active):
        _cmp.paint_preview_ringless_swatch(self, painter, rect, radius, color, active)

    def legacy_circle_geometry(self):
        """Centres and radii of the legacy fg/bg circles.

        Single source of truth for the non-ringless preview: painting, click
        hit-testing and the mouse-input mask all derive from this, so they can
        never disagree about where the circles are. The constants mirror
        ``resize_and_position`` (box 60, fg 40, bg 30 at 100% wheel scale).

        Returns ``(fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r)``.
        """
        scale = self.width() / 60.0
        fg_r = (40.0 * scale) / 2.0
        bg_r = (30.0 * scale) / 2.0
        box_size = float(self.width())
        border = 2.0 * scale
        # With the tile above (top-left anchor) the circle box starts below
        # the capsule; keep every circle centre in the same box-relative spot
        # so paint / hit-test / mask still share one geometry.
        circle_offset = 0.0
        if self._legacy_tile_above:
            tile_h, tile_gap = self._trans_tile.metrics(scale=scale)
            circle_offset = tile_h + tile_gap - 2.0 * scale
        if self.position_mode == "top-left":
            # Foreground (large) at bottom-left, background (small) top-right
            fg_cx = fg_r + border
            fg_cy = box_size - fg_r - border + circle_offset
            bg_cx = box_size - bg_r - border
            bg_cy = bg_r + border + circle_offset
        else:
            # Foreground (large) at top-left, background (small) bottom-right
            fg_cx = fg_r + border
            fg_cy = fg_r + border
            bg_cx = box_size - bg_r - border
            bg_cy = box_size - bg_r - border
        return fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)

            if self._ringless_layout is not None and self._ringless_layout.controls_enabled:
                self._draw_ringless_paint(painter)
            elif self._swatch_shape == "square":
                paint_legacy_square_swatches(self, painter)
            else:
                fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r = self.legacy_circle_geometry()
                fg_active = self.active_slot == "fg" and not self.fg_transparent
                bg_active = self.active_slot == "bg" and not self.bg_transparent
                if self.active_slot == "fg":
                    clip_out_circle(painter, self.rect(), fg_cx, fg_cy, fg_r)
                    self.draw_circle(painter, bg_cx, bg_cy, bg_r, self.bg_color, bg_active)
                    painter.setClipping(False)
                    self.draw_circle(painter, fg_cx, fg_cy, fg_r, self.fg_color, fg_active)
                else:
                    clip_out_circle(painter, self.rect(), bg_cx, bg_cy, bg_r)
                    self.draw_circle(painter, fg_cx, fg_cy, fg_r, self.fg_color, fg_active)
                    painter.setClipping(False)
                    self.draw_circle(painter, bg_cx, bg_cy, bg_r, self.bg_color, bg_active)
            paint_preview_pulse(self, painter)
        finally:
            painter.end()

    # 鈹€鈹€ Hit-testing 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€

    def _get_clicked_slot(self, px, py):
        rects = self._ringless_swatch_rects()
        if rects is not None:
            fg_rect, bg_rect = rects
            pt = QPointF(px, py)
            order = (("fg", fg_rect), ("bg", bg_rect)) if self.active_slot == "fg" else (("bg", bg_rect), ("fg", fg_rect))
            return next((slot for slot, r in order if r.contains(pt)), None)

        if self._swatch_shape == "square":
            return hit_test_square_swatch(self, px, py)

        fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r = self.legacy_circle_geometry()
        in_fg = (px - fg_cx) ** 2 + (py - fg_cy) ** 2 <= fg_r ** 2
        in_bg = (px - bg_cx) ** 2 + (py - bg_cy) ** 2 <= bg_r ** 2
        if self.active_slot == "fg":
            return "fg" if in_fg else ("bg" if in_bg else None)
        return "bg" if in_bg else ("fg" if in_fg else None)

    def _show_color_context_menu(self, color):
        from ui.color_context_menu import build_color_menu
        build_color_menu(self, color).exec(QCursor.pos())

    def mouseMoveEvent(self, event):
        pos = event.position()
        self._compare.set_hovered(_cmp.hit_preview_compare(self, pos.x(), pos.y()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._compare.set_hovered(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        pos = event.position()
        px, py = pos.x(), pos.y()
        if _cmp.handle_preview_compare_press(self, event, px, py):
            return
        clicked_slot = self._get_clicked_slot(px, py)

        if clicked_slot is None:
            return

        if event.button() == Qt.MouseButton.LeftButton:
            request_slot(self, clicked_slot)
        elif event.button() == Qt.MouseButton.RightButton:
            color = self.fg_color if clicked_slot == "fg" else self.bg_color
            self._show_color_context_menu(color)

    def mouseDoubleClickEvent(self, event):
        # Deliberately a no-op (not forwarded to super(), which would
        # re-run the press handler): the double click must NOT swap the
        # fg/bg slot values. A quick double click while switching slots
        # is a normal "switch editing target" gesture, and swapping the
        # slot values (or mirroring an X swap into Photoshop) surprised
        # users. The first press of the double-click sequence already
        # selected the clicked slot.
        return

