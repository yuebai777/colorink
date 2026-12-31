"""Interaction/hit-testing and colour-state methods for ColorWheel.

Extracted from ``ui.color_wheel``: mouse/pen drag handling, colour setters
and native-space reporting.
"""

import math

from PyQt6.QtCore import Qt

from core import photoshop_wintab
from ui.color_conversions import (
    find_max_lab_c,
    find_max_oklch_c,
    hsv_ring_oklch_hue,
    hsv_to_hsl,
    hsv_to_vhsv,
    lab_to_rgb,
    rgb_to_hsv,
    rgb_to_lab,
    rgb_to_oklch,
    rgb_to_vhsv,
    vhsv_to_rgb,
)
from ui.color_model import Color
from ui.color_session import session_of
from ui.color_wheel_geometry import (
    hsv_to_rgb,
    oklch_slice,
    project_point_to_triangle,
    square_half,
)


class ColorWheelInteractionMixin:

    def is_active_interaction(self):
        """True while this wheel — or anything else — is being dragged.

        The shared session answers it; scanning the window's sliders only
        works while every picker widget lives in that same window.
        """
        if self.dragging:
            return True
        session = session_of(self)
        if session is not None:
            return session.interacting
        win = self.window()
        if win is not None:
            slider_widgets = getattr(win, "slider_widgets", None)
            if isinstance(slider_widgets, dict):
                for chan, (slider, _) in slider_widgets.items():
                    if slider.isSliderDown():
                        return True
        return False

    def _clear_drag_anchor(self, *, keep_rgb_plane=False) -> None:
        """Forget the last exact slice coordinate after an external update."""
        self._drag_slice = ""
        self._drag_C = None
        self._drag_L = None
        self._drag_oklch_h = None
        self._drag_oklch_position = None
        self._drag_ring_hue = None
        self._slice_fine_active = False
        self._slice_fine_raw_origin = None
        self._slice_fine_eff_origin = None
        self._last_eff_pos = None
        if not keep_rgb_plane:
            self._rgb_slice_hue = None

    def set_color(self, r, g, b, block_signals=False, update_widget=True):
        old_hue = self.h
        self._clear_drag_anchor()  # external color change, reset indicator mode
        h, s, v = rgb_to_hsv(r, g, b)
        _, s_v, v_v = rgb_to_vhsv(r, g, b)
        self._vhsv_s = s_v
        self._vhsv_v = v_v
        if s > 0: self._last_hue = h
        else: h = self._last_hue
        self.h = h; self.s = s; self.v = v
        # Slice pixels depend on hue and geometry, not the current S/V point.
        # Keep the full-resolution cache alive when a page switch restores the
        # same hue; only a real hue change needs a new image.
        if abs(h - old_hue) > 0.01:
            self._invalidate_slice_caches()
        if update_widget:
            self.update()
        if not block_signals:
            self.colorChanged.emit(r, g, b)

    def set_hsv(self, h, s, v, update_widget=True):
        old_hue = self.h
        self._clear_drag_anchor()
        self._last_hue = h
        self.h = h; self.s = s; self.v = v
        _, s_v, v_v = hsv_to_vhsv(h, s, v)
        self._vhsv_s = s_v
        self._vhsv_v = v_v
        if abs(h - old_hue) > 0.01:
            self._invalidate_slice_caches()
        if update_widget:
            self.update()

    def set_vhsv(self, h, s, v, update_widget=True):
        old_hue = self.h
        self._clear_drag_anchor()
        self._last_hue = h
        self.h = h
        self._vhsv_s = s
        self._vhsv_v = v
        r, g, b = vhsv_to_rgb(h, s, v)
        _, s_std, v_std = rgb_to_hsv(r, g, b)
        self.s = s_std
        self.v = v_std
        if abs(h - old_hue) > 0.01:
            self._invalidate_slice_caches()
        if update_widget:
            self.update()

    def get_color(self):
        if self.wheel_mode == "vhsv-square":
            r, g, b = vhsv_to_rgb(self.h, getattr(self, "_vhsv_s", self.s), getattr(self, "_vhsv_v", self.v))
            return round(r), round(g), round(b)
        return hsv_to_rgb(self.h, self.s, self.v)

    def set_wheel_mode(self, mode):
        # "triangle" | "hsl-square" | "hsv-square" | "vhsv-square" | "hls-triangle" | "rgb-slice"
        self.wheel_mode = mode
        self.update()

    def set_oklch(self, L, C, h, update_widget=True):
        """Direct OKLCh state — avoids HSV→RGB→OKLCh round-trip drift."""
        old_hue = self._oklch_h
        self._clear_drag_anchor()
        self._oklch_L = L
        self._oklch_C = C
        self._oklch_h = h
        if old_hue is None or abs(h - old_hue) > 0.01:
            self._invalidate_slice_caches()
            # A new hue also needs a new boundary and fallback image.
            if hasattr(self, "_cached_oklch_key"):
                delattr(self, "_cached_oklch_key")
            if hasattr(self, "_bdry_h"):
                delattr(self, "_bdry_h")
        if update_widget:
            self.update()

    def native_color_values(self):
        """Return (space, values) for the colour currently shown by the wheel.

        Lets MainWindow build a unified Color from the wheel's own native
        space without an RGB round-trip (which would drift hue ~0.2 deg).
        """
        wm = self.wheel_mode
        if wm == "oklch-slice" and self._oklch_h is not None:
            L = self._oklch_L if self._oklch_L is not None else 0.5
            C = self._oklch_C if self._oklch_C is not None else 0.0
            return "oklch", (L, C, self._oklch_h)
        if wm == "vhsv-square":
            s_v = getattr(self, "_vhsv_s", self.s)
            v_v = getattr(self, "_vhsv_v", self.v)
            return "vhsv", (self.h, s_v, v_v)
        if wm == "hls-triangle":
            h, l, s = hsv_to_hsl(self.h, self.s, self.v)
            return "hls", (h, l, s)
        if wm == "rgb-slice":
            # Legacy source semantics: the RGB module is labelled "rgb" for sync.
            return "rgb", tuple(float(c) for c in self.get_color())
        return "hsv", (self.h, self.s, self.v)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.dragging:
            return
        pos = event.position()
        px, py = pos.x(), pos.y()
        mode = self.wheel_mode
        if self._is_ringless():
            sg = self.get_slice_geometry()
            cx, cy, radius = sg.center_x, sg.center_y, sg.radius
            if not self._is_point_in_active_slice(px, py, cx, cy, radius):
                return
        else:
            cx, cy, _, outer, inner, radius = self.get_wheel_geometry()
            distance = math.hypot(px - cx, py - cy)
            if distance > outer + 4:
                return
            if distance >= inner:
                mode = "hue"

        # Capture the pen target before any callbacks can change focus.
        self._wintab_target = photoshop_wintab.capture_wheel_target()
        self._clear_drag_anchor(keep_rgb_plane=True)
        self.dragging = mode if mode in (
            "hue", "triangle", "hls-triangle", "rgb-slice", "oklch-slice", "hsv-square", "vhsv-square"
        ) else "square"
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.interactionStarted.emit()
        self._drag_at(px, py, cx, cy, radius, shift=shift)

    def mouseMoveEvent(self, event):
        if not self.dragging:
            return
        if self._is_ringless():
            sg = self.get_slice_geometry()
            cx, cy, radius = sg.center_x, sg.center_y, sg.radius
        else:
            cx, cy, _, _, _, radius = self.get_wheel_geometry()
        pos = event.position()
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._drag_at(pos.x(), pos.y(), cx, cy, radius, shift=shift)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.ignore()
            return
        if self.dragging or self._is_ringless():
            event.ignore()
            return
        pos = event.position()
        cx, cy, _, outer, inner, _ = self.get_wheel_geometry()
        distance = math.hypot(pos.x() - cx, pos.y() - cy)
        if not (inner <= distance <= outer + 4):
            event.ignore()
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        step_deg = 1.0 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 5.0
        direction = 1.0 if delta > 0 else -1.0
        if self.wheel_mode == "oklch-slice":
            cur_hue = self._oklch_h
            if cur_hue is None:
                cur_hue = rgb_to_oklch(*self.get_color())[2]
        else:
            cur_hue = self.h
        new_hue = (float(cur_hue) + direction * step_deg) % 360.0
        self._invalidate_slice_caches()
        self.interactionStarted.emit()
        # Mark the nudge as a hue edit so MainWindow preserves the Sun lock
        # anchor and updates gray hue memory just like a ring drag.
        self.dragging = "hue"
        try:
            color = self.resolve_hue_color(new_hue)
            self._emit_drag_color(color)
        finally:
            self.dragging = None
        self._clear_drag_anchor()
        self.interactionFinished.emit()
        event.accept()

    def _drag_at(self, px, py, cx, cy, r, *, shift: bool = False):
        if self.dragging == "hue":
            self.handle_hue_drag(px, py, cx, cy, snap_deg=15.0 if shift else 0.0)
            return
        if shift:
            if not getattr(self, "_slice_fine_active", False):
                self._slice_fine_active = True
                self._slice_fine_raw_origin = (px, py)
                self._slice_fine_eff_origin = getattr(self, "_last_eff_pos", None) or (px, py)
            raw_x, raw_y = self._slice_fine_raw_origin
            eff_x, eff_y = self._slice_fine_eff_origin
            ex = eff_x + (px - raw_x) * 0.25
            ey = eff_y + (py - raw_y) * 0.25
        else:
            self._slice_fine_active = False
            self._slice_fine_raw_origin = None
            self._slice_fine_eff_origin = None
            ex, ey = px, py
        self._last_eff_pos = (ex, ey)
        if self.dragging == "triangle":
            self.handle_triangle_drag(ex, ey, cx, cy, r)
        elif self.dragging == "hls-triangle":
            self.handle_hls_triangle_drag(ex, ey, cx, cy, r)
        elif self.dragging == "rgb-slice":
            self.handle_rgb_slice_drag(ex, ey, cx, cy, r)
        elif self.dragging == "oklch-slice":
            self.handle_oklch_slice_drag(ex, ey, cx, cy, r)
        elif self.dragging == "square":
            half = square_half(r)
            self.handle_square_drag(ex, ey, cx, cy, half)
        elif self.dragging == "hsv-square":
            half = square_half(r)
            self.handle_hsv_square_drag(ex, ey, cx, cy, half)
        elif self.dragging == "vhsv-square":
            half = square_half(r)
            self.handle_vhsv_square_drag(ex, ey, cx, cy, half)

    def mouseReleaseEvent(self, event):
        # Issue #5：先取走目标，避免 end_drag 发出 interactionFinished 时重入。
        target = getattr(self, "_wintab_target", None)
        self._wintab_target = None
        if self.dragging:
            self.end_drag()
            # 必须先提交颜色，再让 core/photoshop_wintab.py 排队检查压感。
            # 失去捕获时也会调用 mouseReleaseEvent(None) 清理拖动，此时笔可能
            # 仍按着，不能把恢复逻辑移到所有拖动共用的 end_drag 里。
            if target and event is not None and event.button() == Qt.MouseButton.LeftButton:
                photoshop_wintab.release_wheel_target(target)

    def end_drag(self):
        if not self.dragging:
            return
        self.dragging = None
        self._drag_oklch_position = None
        self._drag_ring_hue = None
        self._slice_fine_active = False
        self._slice_fine_raw_origin = None
        self._slice_fine_eff_origin = None
        self._last_eff_pos = None
        self.setCursor(Qt.CursorShape.CrossCursor)
        # Each slice key includes its sampling step. A settled paint can
        # keep the full texture and automatically rejects a coarse preview.
        # Keep the last exact slice anchor through the release repaint.
        # Clearing it here makes the indicator round-trip through quantized
        # RGB/HSV and visibly jump away from the point the user selected.
        self._drag_scale = None
        self.update()
        self.interactionFinished.emit()

    def resolve_hue_color(self, hue: float) -> Color:
        """Resolve the ring edit once, before publishing RGB to any listener."""
        oklch = self.wheel_mode == "oklch-slice"
        current = getattr(self.color_state, "current", None)
        if self.sv_lock is not None and self.sv_lock.enabled:
            hue_space = (
                "oklch" if oklch
                else "vhsv" if self.wheel_mode == "vhsv-square"
                else "hls" if self.wheel_mode in ("hls-triangle", "hsl-square")
                else "hsv"
            )
            return self.sv_lock.apply_hue(hue, hue_space, fallback_color=current)
        if oklch:
            if self._drag_oklch_position is None:
                if self._oklch_L is not None and self._oklch_C is not None:
                    self._drag_oklch_position = (float(self._oklch_L), float(self._oklch_C))
                else:
                    L, C, _ = rgb_to_oklch(*self.get_color())
                    self._drag_oklch_position = (float(L), float(C))
            L, C = self._drag_oklch_position
            return Color.from_hue_edit("oklch", (L, C, hue), hue, current=current)
        self.h = hue
        space, values = self.native_color_values()
        return Color.from_hue_edit(space, values, hue, current=current)

    def handle_hue_drag(self, px, py, cx, cy, *, snap_deg: float = 0.0):
        deg = math.degrees(math.atan2(cy - py, px - cx))
        flip = self.cfg.get("flipColorWheelHorizontally", False)
        hue = (150.0 - deg if flip else deg - 30.0) % 360.0
        if snap_deg > 0.0:
            hue = (round(hue / snap_deg) * snap_deg) % 360.0
        prev_hue = self._drag_ring_hue
        if prev_hue is None or abs(((hue - prev_hue + 180.0) % 360.0) - 180.0) > 1e-9:
            self._invalidate_slice_caches()
        self._drag_ring_hue = hue
        if self.wheel_mode == "oklch-slice":
            hue = hsv_ring_oklch_hue(hue)
        self._rgb_slice_hue = None
        self._drag_oklch_h = None
        color = self.resolve_hue_color(hue)
        self._emit_drag_color(color)

    def _inner_color(self, space, values):
        # Desaturation preserves both hue memories. Only a hue gesture
        # replaces them, including when another wheel supplied the hue.
        if self.color_state is not None:
            return self.color_state.preview(space, values)
        return Color.from_space(space, values, self._last_hue, self._oklch_h)

    def _emit_drag_color(self, color: Color):
        """Keep the local handle, RGB signal and every other view in sync."""
        self.h, self.s, self.v = color.hsv
        if self.wheel_mode == "vhsv-square":
            self.h = color.vhsv[0]
        self._last_hue = self.h
        _, self._vhsv_s, self._vhsv_v = color.vhsv
        if self.wheel_mode == "oklch-slice":
            self._oklch_L, self._oklch_C, self._oklch_h = color.oklch

        self.update()
        # Share the exact snapshot for the synchronous Qt notification.
        # No stale hue edit may be replayed by a later RGB or slice edit.
        self.drag_color = color
        try:
            self.colorChanged.emit(*color.rgb)
        finally:
            self.drag_color = None

    def handle_triangle_drag(self, px, py, cx, cy, r):
        v0, v1, v2 = self.get_triangle_vertices(cx, cy, r)
        px, py = project_point_to_triangle(px, py, v0, v1, v2)
        w0, w1, w2 = self.get_barycentric_coords(px, py, v0, v1, v2)
        
        v_val = max(0.001, 1.0 - w2)
        s_val = w0 / v_val
        
        self.s = max(0.0, min(100.0, s_val * 100.0))
        self.v = max(0.0, min(100.0, v_val * 100.0))
        self.update()
        r_val, g, b = self.get_color()
        self.colorChanged.emit(r_val, g, b)

    def handle_hls_triangle_drag(self, px, py, cx, cy, r):
        v0, v1, v2 = self.get_triangle_vertices(cx, cy, r)
        px, py = project_point_to_triangle(px, py, v0, v1, v2)
        
        hy = r * 0.866
        px_left = cx - 0.5 * r
        l_val = max(0.0, min(1.0, (cy + hy - py) / (2.0 * hy)))
        px_right = px_left + 3.0 * r * (0.5 - abs(l_val - 0.5))
        row_w = px_right - px_left
        s_val = (px - px_left) / row_w if row_w > 0.001 else 0.0
        s_val = max(0.0, min(1.0, s_val))
        
        color = self._inner_color("hls", (self.h, l_val * 100, s_val * 100))
        self._emit_drag_color(color)

    def handle_rgb_slice_drag(self, px, py, cx, cy, r):
        hy = r * 0.866
        min_x = int(math.floor(cx - r * 0.5))

        # The LAB plane keeps its original direction across inner edits,
        # even when the sampled pixel has a different HSV hue.
        if not hasattr(self, '_drag_scale') or self._drag_scale is None:
            if self._rgb_slice_hue is None:
                self._rgb_slice_hue = self.h
            pure_r, pure_g, pure_b = hsv_to_rgb(self._rgb_slice_hue, 100.0, 100.0)
            l_p, a_p, b_p = rgb_to_lab(pure_r, pure_g, pure_b)
            C_pure = math.sqrt(a_p * a_p + b_p * b_p)
            self._drag_a_dir = a_p / C_pure if C_pure > 0.001 else 0.0
            self._drag_b_dir = b_p / C_pure if C_pure > 0.001 else 0.0
            max_c = max(find_max_lab_c(20, self._drag_a_dir, self._drag_b_dir),
                        find_max_lab_c(50, self._drag_a_dir, self._drag_b_dir),
                        find_max_lab_c(80, self._drag_a_dir, self._drag_b_dir))
            self._drag_scale = (r * 1.05) / max(max_c, 0.001)
        scale = self._drag_scale
        a_dir = self._drag_a_dir
        b_dir = self._drag_b_dir

        # Raw (unclamped) L/C from the mouse. Whether the raw point sits
        # inside the gamut decides if we need to snap — clamping L first
        # would pin the cursor to the box corners when the mouse leaves
        # the slice above or below.
        L_raw = (cy + hy - py) / (2.0 * hy)
        C_raw = (px - min_x) / scale
        C_max_raw = find_max_lab_c(max(0.0, min(100.0, L_raw * 100.0)), a_dir, b_dir)
        if 0.0 <= L_raw <= 1.0 and 0.0 <= C_raw <= C_max_raw:
            # Inside the gamut — exact position under the mouse.
            L, L_val = L_raw, L_raw * 100.0
            C = max(0.0, C_raw)
        else:
            # Mouse outside gamut — snap to the nearest boundary point.
            L, C = self._snap_to_boundary_rgb(
                px, py, cx, cy, hy, min_x, scale, a_dir, b_dir)
            L = max(0.0, min(1.0, L))
            L_val = L * 100.0
            C = max(0.0, min(C, find_max_lab_c(L_val, a_dir, b_dir)))
        
        a_val = C * a_dir
        b_val = C * b_dir
        
        # The LAB ray of this slice can differ from the HSV hue of the
        # sampled pixel. Pin the ray during the drag, publish the pixel.
        color = self._inner_color("rgb", lab_to_rgb(L_val, a_val, b_val))
        # Store exact C/L for pixel-perfect indicator positioning
        self._drag_C = C
        self._drag_L = L_val
        self._drag_slice = "rgb"
        self._emit_drag_color(color)

    def handle_square_drag(self, px, py, cx, cy, half):
        rel_x = px - (cx - half)
        rel_y = py - (cy - half)
        
        s_val = max(0.0, min(1.0, rel_x / float(half * 2)))
        l_val = max(0.0, min(1.0, 1.0 - rel_y / float(half * 2)))
        
        # Convert HSL to HSV
        v_val = l_val + s_val * min(l_val, 1.0 - l_val)
        if v_val > 0.0:
            hsv_s = 2.0 * (1.0 - l_val / v_val)
        else:
            hsv_s = 0.0
            
        self.s = max(0.0, min(100.0, hsv_s * 100.0))
        self.v = max(0.0, min(100.0, v_val * 100.0))
        self.update()
        r, g, b = self.get_color()
        self.colorChanged.emit(r, g, b)

    def handle_hsv_square_drag(self, px, py, cx, cy, half):
        rel_x = px - (cx - half)
        rel_y = py - (cy - half)
        
        s_val = max(0.0, min(1.0, rel_x / float(half * 2)))
        v_val = max(0.0, min(1.0, 1.0 - rel_y / float(half * 2)))
        
        self.s = max(0.0, min(100.0, s_val * 100.0))
        self.v = max(0.0, min(100.0, v_val * 100.0))
        self.update()
        r, g, b = self.get_color()
        self.colorChanged.emit(r, g, b)

    def handle_vhsv_square_drag(self, px, py, cx, cy, half):
        rel_x = px - (cx - half)
        rel_y = py - (cy - half)
        
        s_val = max(0.0, min(1.0, rel_x / float(half * 2)))
        v_val = max(0.0, min(1.0, 1.0 - rel_y / float(half * 2)))
        
        self._vhsv_s = max(0.0, min(100.0, s_val * 100.0))
        self._vhsv_v = max(0.0, min(100.0, v_val * 100.0))

        r, g, b = vhsv_to_rgb(self.h, self._vhsv_s, self._vhsv_v)
        _, s_std, v_std = rgb_to_hsv(r, g, b)
        self.s = max(0.0, min(100.0, s_std))
        self.v = max(0.0, min(100.0, v_std))
        self.update()
        ri, gi, bi = round(r), round(g), round(b)
        self.colorChanged.emit(ri, gi, bi)

    def handle_oklch_slice_drag(self, px, py, cx, cy, r):
        oklch_h = self._oklch_hue_for_ring()
        self._drag_oklch_h = oklch_h
        shape = oklch_slice(
            cx, r, oklch_h, self._oklch_slice_box_width(r), self._oklch_fixed_chroma()
        )
        min_x, hy, scale = shape.left, shape.half_height, shape.scale
        self._drag_scale = scale

        L_raw = (cy + hy - py) / (2.0 * hy)
        C_raw = (px - min_x) / scale
        C_max_raw = find_max_oklch_c(L_raw, oklch_h) if 0.0 < L_raw < 1.0 else 0.0
        if 0.0 <= L_raw <= 1.0 and 0.0 <= C_raw <= C_max_raw + 1e-10:
            # Avoid snapping a point already on the edge due to float noise.
            L, C = L_raw, min(C_raw, C_max_raw)
        else:
            L, C = self._snap_to_boundary_oklch(px, py, cy, shape, oklch_h)

        color = self._inner_color("oklch", (L, C, oklch_h))
        self._drag_C = C
        self._drag_L = L
        self._drag_slice = "oklch"
        self._emit_drag_color(color)

    def _snap_to_boundary_rgb(self, px, py, cx, cy, hy, min_x, scale, a_dir, b_dir):
        """Find the closest in-gamut (L_frac, C) when the mouse is outside
        the RGB slice's gamut region.

        The region is bounded on the right by the max-chroma curve and on
        the left by the C=0 neutral axis.  The nearest point is the best of
        a coarse+fine scan over the curve and the closed-form nearest point
        on the left edge, all measured in widget pixels so the answer is
        truly "closest to the mouse" regardless of direction.
        """
        def curve_point(t):
            Cb = find_max_lab_c(t * 100.0, a_dir, b_dir)
            return Cb, min_x + Cb * scale, cy + hy * (1.0 - 2.0 * t)

        # Coarse pass over the right boundary curve
        best_L, best_dist = 0.0, float('inf')
        for t in [i / 25.0 for i in range(26)]:
            Cb, bx, by = curve_point(t)
            d = (bx - px) ** 2 + (by - py) ** 2
            if d < best_dist:
                best_dist = d
                best_L = t
        # Fine pass around best
        lo = max(0.0, best_L - 0.04)
        hi = min(1.0, best_L + 0.04)
        for i in range(21):
            t = lo + (hi - lo) * i / 20.0
            Cb, bx, by = curve_point(t)
            d = (bx - px) ** 2 + (by - py) ** 2
            if d < best_dist:
                best_dist = d
                best_L = t

        # Left edge candidate: C = 0, L clamped to the slice's L range.
        L_edge = max(0.0, min(1.0, (cy + hy - py) / (2.0 * hy)))
        ex = min_x
        ey = cy + hy * (1.0 - 2.0 * L_edge)
        d_edge = (ex - px) ** 2 + (ey - py) ** 2
        if d_edge < best_dist:
            return L_edge, 0.0
        return best_L, find_max_lab_c(best_L * 100.0, a_dir, b_dir)

    @staticmethod
    def _snap_to_boundary_oklch(px, py, cy, shape, hue):
        """Project onto the drawn outline in pixels, including the exact cusp."""
        light = max(0.0, min(1.0, (cy + shape.half_height - py) / (2 * shape.half_height)))
        ex, ey = shape.point(cy, 0.0, light)
        best_dist = (px - ex)**2 + (py - ey)**2
        edge_light = None
        x0, y0 = shape.point(cy, *shape.boundary[0])
        l0 = 0.0
        for chroma, l1 in shape.boundary[1:]:
            x1, y1 = shape.point(cy, chroma, l1)
            dx, dy = x1 - x0, y1 - y0
            t = ((px - x0) * dx + (py - y0) * dy) / (dx * dx + dy * dy)
            t = max(0.0, min(1.0, t))
            dist = (x0 + t * dx - px)**2 + (y0 + t * dy - py)**2
            if dist < best_dist:
                best_dist = dist
                edge_light = l0 + t * (l1 - l0)
            x0, y0, l0 = x1, y1, l1

        if edge_light is None:
            return light, 0.0
        return edge_light, find_max_oklch_c(edge_light, hue) if edge_light < 1.0 else 0.0
