"""Rendering/drawing methods for ColorWheel.

Extracted from ``ui.color_wheel``: all paint/draw helpers for the colour
wheel, triangle/square slices and OKLCh gamut slice.
"""

import colorsys
import math
import time

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

from ui.color_conversions import (
    find_max_lab_c,
    find_max_oklch_c,
    oklch_ring_hsv_hue,
    rgb_to_lab,
    rgb_to_oklch,
)
from ui.color_wheel_geometry import hsv_to_rgb, oklch_slice, square_half


class ColorWheelRenderingMixin:

    # Live rendering budget for the slice. Dragging used to drop to every
    # 3rd (or 5th) pixel unconditionally, which is a visible blur — yet at
    # normal sizes a full-resolution slice costs well under a frame. Render
    # full, measure, and only coarsen if this machine/size really cannot
    # keep up.
    _SLICE_BUDGET_MS = 7.0

    def _slice_subsample(self, coarse: int = 3) -> int:
        """Pixel step for the next slice render (1 = full resolution)."""
        if not self.is_active_interaction():
            return 1
        measured = getattr(self, "_slice_cost_ms", 0.0)
        return coarse if measured > self._SLICE_BUDGET_MS else 1

    def _render_slice_timed(self, *args, **kwargs):
        """_render_slice_image plus a cost sample for _slice_subsample."""
        started = time.perf_counter()
        result = self._render_slice_image(*args, **kwargs)
        if kwargs.get("subsample", 1) == 1:
            elapsed = (time.perf_counter() - started) * 1000.0
            previous = getattr(self, "_slice_cost_ms", 0.0)
            self._slice_cost_ms = (
                elapsed if not previous else previous * 0.6 + elapsed * 0.4)
        return result


    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        ringless = self._is_ringless()

        if ringless:
            # ── ringless: only the colour slice, no ring, no hue indicator ──
            sg = self.get_slice_geometry()
            slice_cx, slice_cy, slice_r = sg.center_x, sg.center_y, sg.radius
            if slice_r <= 1.0:
                return
        else:
            cx, cy, size, outer_radius, inner_radius, triangle_radius = self.get_wheel_geometry()
            if size <= 20:
                return
            slice_cx, slice_cy, slice_r = cx, cy, triangle_radius

            wheel_style = getattr(self, "_wheel_style", "default")
            ring_border_hex = getattr(self, "_ring_border_color", None)
            if ring_border_hex and wheel_style in ("csp", "sai", "ps"):
                ring_outline_color = QColor(ring_border_hex)
            else:
                ring_outline_color = QColor(128, 128, 128, 90)
            ring_outline_key = (
                wheel_style,
                ring_outline_color.name(QColor.NameFormat.HexArgb),
            )

            # All modes use the same HSV positions, including yellow at 12 o'clock.
            dpr = max(1.0, float(self.devicePixelRatioF()))
            ring_width = outer_radius - inner_radius
            # SAI leaves a narrow panel-coloured gap inside both outlines.
            if wheel_style == "sai":
                ring_width -= min(3.0, ring_width * 0.2)
            r_mid = (outer_radius + inner_radius) / 2.0
            flip_h = self.cfg.get("flipColorWheelHorizontally", False)
            ring_key = (cx, cy, outer_radius, inner_radius, flip_h, dpr, ring_outline_key)
            if getattr(self, "_cached_ring_key", None) != ring_key:
                self._cached_ring_img = QImage(
                    max(1, round(self.width() * dpr)),
                    max(1, round(self.height() * dpr)),
                    QImage.Format.Format_ARGB32_Premultiplied,
                )
                self._cached_ring_img.setDevicePixelRatio(dpr)
                self._cached_ring_img.fill(0)
                p = QPainter(self._cached_ring_img)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                gradient = QConicalGradient(QPointF(cx, cy), 150.0 if flip_h else 30.0)
                for hue in range(361):
                    pos = (360 - hue if flip_h else hue) / 360.0
                    gradient.setColorAt(pos, QColor.fromHsvF(hue / 360.0, 1.0, 1.0))

                pen = QPen(QBrush(gradient), ring_width)
                pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(cx, cy), r_mid, r_mid)
                p.setPen(QPen(ring_outline_color, 1.0))
                p.drawEllipse(QPointF(cx, cy), outer_radius, outer_radius)
                p.drawEllipse(QPointF(cx, cy), inner_radius, inner_radius)
                p.end()
                self._cached_ring_key = ring_key
            painter.drawImage(0, 0, self._cached_ring_img)

            # 3) Draw Hue Indicator on Ring
            self.draw_hue_indicator(painter, cx, cy, inner_radius, outer_radius)

        # ── 2) Draw colour slice (shared by full and ringless) ──
        if self.wheel_mode == "triangle":
            self.draw_triangle(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "hsv-square":
            self.draw_hsv_square(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "vhsv-square":
            self.draw_vhsv_square(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "hls-triangle":
            self.draw_hls_triangle(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "rgb-slice":
            self.draw_rgb_slice(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "oklch-slice":
            self.draw_oklch_slice(painter, slice_cx, slice_cy, slice_r)
        else:
            self.draw_hsl_square(painter, slice_cx, slice_cy, slice_r)

        # ── 3) Draw internal indicator (shared) ──
        if self.wheel_mode == "triangle":
            self.draw_sv_indicator(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "hsv-square":
            self.draw_hsv_square_indicator(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "vhsv-square":
            self.draw_vhsv_square_indicator(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "hls-triangle":
            self.draw_hls_indicator(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "rgb-slice":
            self.draw_rgb_indicator(painter, slice_cx, slice_cy, slice_r)
        elif self.wheel_mode == "oklch-slice":
            self.draw_oklch_indicator(painter, slice_cx, slice_cy, slice_r)
        else:
            self.draw_hsl_indicator(painter, slice_cx, slice_cy, slice_r)

    def _slice_outline_pen(self, fallback_alpha: int = 80) -> QPen:
        """Return a 1px outline pen for the inner slice, theme-aware."""
        slice_hex = getattr(self, "_slice_border_color", None)
        if slice_hex:
            color = QColor(slice_hex)
            if color.isValid():
                return QPen(color, 1.0)
        return QPen(QColor(0, 0, 0, fallback_alpha), 1.0)

    def _draw_square_outline(self, painter, cx, cy, half, width, height) -> None:
        painter.save()
        painter.setPen(self._slice_outline_pen())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(int(cx - half) + 0.5, int(cy - half) + 0.5, width - 1.0, height - 1.0))
        painter.restore()

    def draw_triangle(self, painter, cx, cy, r):
        v0, v1, v2 = self.get_triangle_vertices(cx, cy, r)
        
        # Create triangle path
        path = QPainterPath()
        path.moveTo(v0)
        path.lineTo(v1)
        path.lineTo(v2)
        path.closeSubpath()
        
        # Save painter state
        painter.save()
        painter.setClipPath(path)
        painter.setPen(Qt.PenStyle.NoPen)
        
        # Bounding rect
        rect = QRectF(cx - r - 2, cy - r - 2, r * 2 + 4, r * 2 + 4)
        
        # 1) Base Gradient: from White (v1) to Pure Color (v0)
        grad1 = QLinearGradient(v1, v0)
        grad1.setColorAt(0.0, QColor(255, 255, 255))
        # Pure HSV color
        pure_r, pure_g, pure_b = hsv_to_rgb(self.h, 100.0, 100.0)
        grad1.setColorAt(1.0, QColor(pure_r, pure_g, pure_b))
        
        painter.setBrush(grad1)
        painter.drawRect(rect)
        
        # 2) Overlay Gradient: from Black (v2) to midpoint of v0-v1
        midpoint = QPointF((v0.x() + v1.x()) / 2.0, (v0.y() + v1.y()) / 2.0)
        grad2 = QLinearGradient(v2, midpoint)
        grad2.setColorAt(0.0, QColor(0, 0, 0, 255)) # Pure black
        grad2.setColorAt(1.0, QColor(0, 0, 0, 0))   # Transparent black
        
        painter.setBrush(grad2)
        painter.drawRect(rect)
        
        # Restore painter state
        painter.restore()

        # Draw crisp outline so white/black triangle vertices never vanish into matching themes
        painter.save()
        painter.setPen(self._slice_outline_pen())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.restore()

    def draw_hsl_square(self, painter, cx, cy, r):
        half = square_half(r)
        width = half * 2
        height = half * 2
        if width <= 0 or height <= 0:
            return
            
        # Check cache
        cache_key = (int(self.h), width, height, "square")
        prewarmed = self._prewarmed_slices.get("hsl-square")
        if prewarmed is not None and prewarmed.get("key") == cache_key:
            painter.drawImage(int(cx - half), int(cy - half), prewarmed["image"])
            self._draw_square_outline(painter, cx, cy, half, width, height)
            return
        if self._cached_img_key == cache_key and self._cached_img is not None:
            painter.drawImage(int(cx - half), int(cy - half), self._cached_img)
            self._draw_square_outline(painter, cx, cy, half, width, height)
            return

        subsample = 3 if self.is_active_interaction() else 1
        _, img = self._render_slice_image(
            "hsl-square", self.h, cx, cy, r, subsample=subsample)

        self._cached_img = img
        self._cached_img_key = cache_key

        painter.drawImage(int(cx - half), int(cy - half), img)
        self._draw_square_outline(painter, cx, cy, half, width, height)

    def draw_hsv_square(self, painter, cx, cy, r):
        half = square_half(r)
        width = half * 2
        height = half * 2
        if width <= 0 or height <= 0:
            return
            
        # Check cache
        cache_key = (int(self.h), width, height, "hsv-square")
        prewarmed = self._prewarmed_slices.get("hsv-square")
        if prewarmed is not None and prewarmed.get("key") == cache_key:
            painter.drawImage(int(cx - half), int(cy - half), prewarmed["image"])
            self._draw_square_outline(painter, cx, cy, half, width, height)
            return
        if self._cached_img_key == cache_key and self._cached_img is not None:
            painter.drawImage(int(cx - half), int(cy - half), self._cached_img)
            self._draw_square_outline(painter, cx, cy, half, width, height)
            return

        subsample = self._slice_subsample()
        _, img = self._render_slice_timed(
            "hsv-square", self.h, cx, cy, r, subsample=subsample)

        self._cached_img = img
        self._cached_img_key = cache_key

        painter.drawImage(int(cx - half), int(cy - half), img)
        self._draw_square_outline(painter, cx, cy, half, width, height)

    def draw_vhsv_square(self, painter, cx, cy, r):
        half = square_half(r)
        width = half * 2
        height = half * 2
        if width <= 0 or height <= 0:
            return
            
        # Check cache
        cache_key = (int(self.h), width, height, "vhsv-square")
        prewarmed = self._prewarmed_slices.get("vhsv-square")
        if prewarmed is not None and prewarmed.get("key") == cache_key:
            painter.drawImage(int(cx - half), int(cy - half), prewarmed["image"])
            self._draw_square_outline(painter, cx, cy, half, width, height)
            return
        if self._cached_img_key == cache_key and self._cached_img is not None:
            painter.drawImage(int(cx - half), int(cy - half), self._cached_img)
            self._draw_square_outline(painter, cx, cy, half, width, height)
            return

        subsample = self._slice_subsample()
        _, img = self._render_slice_timed(
            "vhsv-square", self.h, cx, cy, r, subsample=subsample)

        self._cached_img = img
        self._cached_img_key = cache_key

        painter.drawImage(int(cx - half), int(cy - half), img)
        self._draw_square_outline(painter, cx, cy, half, width, height)

    def _oklch_hue_for_ring(self) -> float:
        """OKLCh hue currently represented on screen, in degrees.

        Same resolution order as :meth:`draw_oklch_slice` and
        :meth:`draw_oklch_indicator`: live drag cache, then stored OKLCh
        state, then the current RGB. The RGB fallback matters — ``_oklch_h``
        is only set by ``set_oklch()`` or a ring/slice drag, so it is still
        ``None`` right after switching into the LCH module, and every OKLCh
        drawing helper must agree on the hue for that first paint.
        """
        hue = getattr(self, "_drag_oklch_h", None)
        if hue is None:
            hue = self._oklch_h
        if hue is None:
            hue = rgb_to_oklch(*self.get_color())[2]
        return hue

    def draw_hue_indicator(self, painter, cx, cy, inner_r, outer_r):
        # Drag coordinates are already on the shared ring. Convert native
        # OKLCh hue back to that ring when projecting a settled selection.
        hue = self._drag_ring_hue
        if hue is None:
            hue = (oklch_ring_hsv_hue(self._oklch_hue_for_ring())
                   if self.wheel_mode == "oklch-slice" else self.h)
        if self.cfg.get("flipColorWheelHorizontally", False):
            angle_deg = (150.0 - hue) % 360.0
        else:
            angle_deg = (hue + 30.0) % 360.0
        ring_width = outer_radius_diff = outer_r - inner_r
        wheel_style = getattr(self, "_wheel_style", "default")

        if wheel_style == "csp":
            # CSP signature: crisp radial rectangular tick spanning the hue ring.
            hw = max(2.5, min(4.3, ring_width * 0.20))
            rect = QRectF(inner_r + 0.5, -hw, max(2.0, outer_radius_diff - 1.0), 2.0 * hw)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.translate(cx, cy)
            painter.rotate(-angle_deg)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            outer_pen = QPen(QColor(0, 0, 0, 225), 2.2)
            outer_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(outer_pen)
            painter.drawRect(rect)
            inner_pen = QPen(QColor(255, 255, 255, 240), 1.1)
            inner_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(inner_pen)
            painter.drawRect(rect.adjusted(0.8, 0.8, -0.8, -0.8))
            painter.restore()
            return

        rad = math.radians(angle_deg)
        r = (inner_r + outer_r) / 2.0
        pos = QPointF(cx + r * math.cos(rad), cy - r * math.sin(rad))

        if wheel_style == "sai":
            # SAI signature: compact centered ring with royal-blue core & light halo.
            indicator_r = max(2.3, min(3.2, ring_width * 0.15))
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(255, 255, 255, 155), 2.1))
            painter.drawEllipse(pos, indicator_r, indicator_r)
            painter.setPen(QPen(QColor(24, 92, 224), 1.6))
            painter.drawEllipse(pos, indicator_r, indicator_r)
            painter.restore()
            return

        # Default / PS: clean tangent double-ring circle
        indicator_r = max(3.5, ring_width * (0.43 if wheel_style == "ps" else 0.5))
        painter.setPen(QPen(QColor(0, 0, 0), 2.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(pos, indicator_r - 1.0, indicator_r - 1.0)
        painter.setPen(QPen(QColor(255, 255, 255), 1.0))
        painter.drawEllipse(pos, indicator_r - 2.0, indicator_r - 2.0)

    def draw_indicator_ring(self, painter, pos):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        wheel_style = getattr(self, "_wheel_style", "default")
        painter.setBrush(Qt.BrushStyle.NoBrush)

        if wheel_style == "csp":
            # CSP dot: crisp white outer halo + dark inner ring
            painter.setPen(QPen(QColor(255, 255, 255, 230), 1.8))
            painter.drawEllipse(pos, 4.8, 4.8)
            painter.setPen(QPen(QColor(20, 20, 20, 225), 1.1))
            painter.drawEllipse(pos, 3.6, 3.6)
        elif wheel_style == "sai":
            # SAI's inner marker is smaller and more muted than its hue marker.
            painter.setPen(QPen(QColor(255, 255, 255, 125), 2.2))
            painter.drawEllipse(pos, 2.6, 2.6)
            painter.setPen(QPen(QColor(62, 79, 122), 1.6))
            painter.drawEllipse(pos, 2.6, 2.6)
        else:
            # Default / PS: outer black border + inner white indicator ring
            painter.setPen(QPen(QColor(0, 0, 0, 180), 2))
            painter.drawEllipse(pos, 5, 5)
            painter.setPen(QPen(QColor(255, 255, 255, 220), 1))
            painter.drawEllipse(pos, 4, 4)

        painter.restore()

    def draw_sv_indicator(self, painter, cx, cy, r):
        v0, v1, v2 = self.get_triangle_vertices(cx, cy, r)
        
        # Map S and V back to barycentric coordinates
        v_val = self.v / 100.0
        s_val = self.s / 100.0
        
        w0 = s_val * v_val
        w2 = 1.0 - v_val
        w1 = 1.0 - w0 - w2
        
        pos_x = w0 * v0.x() + w1 * v1.x() + w2 * v2.x()
        pos_y = w0 * v0.y() + w1 * v1.y() + w2 * v2.y()
        
        pos = QPointF(pos_x, pos_y)
        self.draw_indicator_ring(painter, pos)

    def draw_hsl_indicator(self, painter, cx, cy, r):
        # Convert HSV to HSL
        v_val = self.v / 100.0
        s_val = self.s / 100.0
        
        l_val = v_val * (1.0 - s_val / 2.0)
        if 0.0 < l_val < 1.0:
            hsl_s = (v_val - l_val) / min(l_val, 1.0 - l_val)
        else:
            hsl_s = 0.0
            
        half = square_half(r)
        
        pos_x = cx - half + hsl_s * (half * 2)
        pos_y = cy - half + (1.0 - l_val) * (half * 2)
        
        pos = QPointF(pos_x, pos_y)
        self.draw_indicator_ring(painter, pos)

    def draw_hsv_square_indicator(self, painter, cx, cy, r):
        half = square_half(r)
        
        pos_x = cx - half + (self.s / 100.0) * (half * 2)
        pos_y = cy - half + (1.0 - self.v / 100.0) * (half * 2)
        
        pos = QPointF(pos_x, pos_y)
        self.draw_indicator_ring(painter, pos)

    def draw_vhsv_square_indicator(self, painter, cx, cy, r):
        half = square_half(r)
        s_val = getattr(self, "_vhsv_s", 100.0)
        v_val = getattr(self, "_vhsv_v", 100.0)
        pos_x = cx - half + (s_val / 100.0) * (half * 2)
        pos_y = cy - half + (1.0 - v_val / 100.0) * (half * 2)
        pos = QPointF(pos_x, pos_y)
        self.draw_indicator_ring(painter, pos)

    def _draw_clipped_slice(self, painter, path, entry, fallback_alpha=80):
        # One geometric edge controls both coverage and stroke. Scaling a
        # transparent bitmap here would bleed or cut holes along the edge.
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
        rect = QRectF(entry["min_x"], entry["min_y"], entry["width"], entry["height"])
        # Fractional DPI can put the texture's rectangle through an edge
        # pixel. Cover the whole pixel so only the path sets its opacity.
        ratio = painter.device().devicePixelRatioF()
        if not ratio.is_integer():
            rect.setCoords(math.floor(rect.left() * ratio) / ratio,
                           math.floor(rect.top() * ratio) / ratio,
                           math.ceil(rect.right() * ratio) / ratio,
                           math.ceil(rect.bottom() * ratio) / ratio)
        painter.drawImage(rect, entry["image"])
        painter.restore()
        painter.setPen(self._slice_outline_pen(fallback_alpha))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.restore()

    def draw_hls_triangle(self, painter, cx, cy, r):
        v0, v1, v2 = self.get_triangle_vertices(cx, cy, r)
        path = QPainterPath(v0)
        path.lineTo(v1)
        path.lineTo(v2)
        path.closeSubpath()
        entry = self._irregular_slice("hls-triangle", cx, cy, r)
        self._draw_clipped_slice(painter, path, entry)

    def draw_hls_indicator(self, painter, cx, cy, r):
        hy = r * 0.866
        px_left = cx - 0.5 * r
        
        rgb_r, rgb_g, rgb_b = self.get_color()
        h_hsl, l_hsl, s_hsl = colorsys.rgb_to_hls(rgb_r / 255.0, rgb_g / 255.0, rgb_b / 255.0)
        
        py = cy + hy * (1.0 - 2.0 * l_hsl)
        px_right = px_left + 3.0 * r * (0.5 - abs(l_hsl - 0.5))
        row_w = px_right - px_left
        px = px_left + s_hsl * row_w
        
        pos = QPointF(px, py)
        self.draw_indicator_ring(painter, pos)

    def draw_rgb_slice(self, painter, cx, cy, r):
        entry = self._irregular_slice("rgb-slice", cx, cy, r)
        if getattr(self, "_rgb_path_key", None) != entry["key"]:
            edge = entry["edge_x"]
            assert edge is not None
            left = entry["min_x"]
            hy = r * 0.866
            path = QPainterPath(QPointF(left, cy - hy))
            step = 2 * hy / (len(edge) + 1)
            for i, x in enumerate(edge, 1):
                path.lineTo(x, cy - hy + i * step)
            path.lineTo(left, cy + hy)
            path.closeSubpath()
            self._rgb_path = path
            self._rgb_path_key = entry["key"]
        self._draw_clipped_slice(painter, self._rgb_path, entry)

    def draw_rgb_indicator(self, painter, cx, cy, r):
        hy = r * 0.866
        min_x = int(math.floor(cx - r * 0.5))
        hue = self._slice_hue("rgb-slice")
        pure_r, pure_g, pure_b = hsv_to_rgb(hue, 100.0, 100.0)
        _, a_pure, b_pure = rgb_to_lab(pure_r, pure_g, pure_b)
        C_pure = math.sqrt(a_pure * a_pure + b_pure * b_pure)
        a_dir = a_pure / C_pure if C_pure > 0.001 else 0.0
        b_dir = b_pure / C_pure if C_pure > 0.001 else 0.0
        max_c = max(find_max_lab_c(20, a_dir, b_dir), find_max_lab_c(50, a_dir, b_dir), find_max_lab_c(80, a_dir, b_dir))
        scale = (r * 1.05) / max(max_c, 0.001)

        # Use exact drag position if mid-drag, otherwise compute from current color
        if (getattr(self, '_drag_slice', '') == "rgb"
                and hasattr(self, '_drag_C') and self._drag_C is not None
                and hasattr(self, '_drag_L') and self._drag_L is not None):
            C = self._drag_C
            L = self._drag_L
        else:
            rgb_r, rgb_g, rgb_b = self.get_color()
            l_lab, a_lab, b_lab = rgb_to_lab(rgb_r, rgb_g, rgb_b)
            C = math.sqrt(a_lab * a_lab + b_lab * b_lab)
            L = l_lab

        px = min_x + C * scale
        py = cy + hy * (1.0 - 2.0 * (L / 100.0))
        
        pos = QPointF(px, py)
        self.draw_indicator_ring(painter, pos)

    def draw_oklch_slice(self, painter, cx, cy, r):
        hue = self._oklch_hue_for_ring()
        width = self._oklch_slice_box_width(r)
        shape = oklch_slice(cx, r, hue, width)
        entry = self._irregular_slice("oklch-slice", cx, cy, r, width)
        path = QPainterPath()
        path.moveTo(*shape.point(cy, *shape.boundary[0]))
        for point in shape.boundary[1:]:
            path.lineTo(*shape.point(cy, *point))
        path.closeSubpath()

        self._draw_clipped_slice(painter, path, entry, fallback_alpha=100)

    def draw_oklch_indicator(self, painter, cx, cy, r):
        oklch_h = self._oklch_hue_for_ring()
        shape = oklch_slice(cx, r, oklch_h, self._oklch_slice_box_width(r))

        if (getattr(self, '_drag_slice', '') == "oklch"
                and hasattr(self, '_drag_C') and self._drag_C is not None
                and hasattr(self, '_drag_L') and self._drag_L is not None):
            C = self._drag_C
            L = self._drag_L
        elif self._oklch_C is not None and self._oklch_L is not None:
            # Use direct OKLCh state (set by main_window) — no RGB round-trip
            C = self._oklch_C
            L = self._oklch_L
        else:
            rgb_r, rgb_g, rgb_b = self.get_color()
            L_ok, C_ok, h_ok = rgb_to_oklch(rgb_r, rgb_g, rgb_b)
            C = min(C_ok, find_max_oklch_c(L_ok, oklch_h))
            L = L_ok

        # A direct set_oklch() can still provide an out-of-gamut point.
        C = min(C, find_max_oklch_c(L, oklch_h))

        self.draw_indicator_ring(painter, QPointF(*shape.point(cy, C, L)))
