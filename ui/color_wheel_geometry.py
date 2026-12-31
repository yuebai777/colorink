"""Geometry, hit-testing and ringless layout for ColorWheel.

Extracted from ``ui.color_wheel``: slice/wheel geometry, triangle/barycentric
helpers and ringless layout propagation.
"""

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from PyQt6.QtCore import QPointF

from ui.color_conversions import (
    hsl_to_hsv,
    oklch_boundary,
)
from ui.color_conversions import (
    hsv_to_rgb as _hsv_to_rgb_float,
)
from ui.window_layout import resolve_picker_geometry

if TYPE_CHECKING:
    from ui.ringless_mode import RinglessLayout


@dataclass(frozen=True, slots=True)
class SliceGeometry:
    """Immutable geometry for the active colour slice in any mode."""
    center_x: float
    center_y: float
    radius: float


def square_half(radius: float) -> int:
    """Half the HSV square side, including its clearance from the ring."""
    return max(1, int(radius / 1.414) - 2)


@dataclass(frozen=True, slots=True)
class OklchSlice:
    left: float
    half_height: float
    width: float
    scale: float
    boundary: tuple[tuple[float, float], ...]  # (C, L), black to white

    def point(self, cy, chroma, lightness):
        return (self.left + self.scale * chroma,
                cy + self.half_height * (1.0 - 2.0 * lightness))


# Global sRGB OKLCh gamut bounds across all hues for fixed-chroma X-axis mode:
# - Peak sRGB chroma is pure magenta #FF00FF (C ≈ 0.322491, h ≈ 328.36°).
# - Tightest inner-circle clearance ratio is pure green #00FF00 (L ≈ 0.86644,
#   C ≈ 0.294827, h ≈ 142.50°, avail/C ≈ 4.316986).
_OKLCH_FIXED_MAX_C = 0.3225
_OKLCH_FIXED_RING_RATIO = 4.3169


@lru_cache(maxsize=64)
def oklch_slice(cx, radius, hue, ringless_width=None, fixed_chroma=False):
    """One linear L/C transform for painting, background renders and picking."""
    points = oklch_boundary(hue)
    peak_c = max(points)[0]
    if ringless_width is not None:
        scale = ringless_width / (_OKLCH_FIXED_MAX_C if fixed_chroma else peak_c)
        width = peak_c * scale if fixed_chroma else ringless_width
        return OklchSlice(math.floor(cx - ringless_width / 2), radius * 0.866,
                          width, scale, points)

    # The neutral endpoints lie at ±120° on the HSV corner circle.
    # Each row can extend to the right-hand intersection with that circle.
    # Auto-fit uses the largest single C scale for this hue; fixed_chroma uses
    # one global scale across all hues so X reflects real numeric C.
    limit = math.sqrt(2) * square_half(radius)
    hy = math.sqrt(3) * limit / 2
    if fixed_chroma:
        scale = limit * _OKLCH_FIXED_RING_RATIO
    else:
        scale = min((limit / 2 + math.sqrt(limit**2 - (hy * (1 - 2 * light))**2)) / c
                    for c, light in points if c > 0)
    return OklchSlice(cx - limit / 2, hy, peak_c * scale, scale, points)


def hsv_to_rgb(h, s, v):
    """Integer RGB (0–255) — QColor-friendly wrapper over cc.hsv_to_rgb."""
    r, g, b = _hsv_to_rgb_float(h, s, v)
    # round() 而非 int()：int 向零截断会让信号里的 RGB 系统性偏暗 1/255。
    return round(r), round(g), round(b)


def hls_to_hsv_floats(h, l, s):
    """Compatibility wrapper: l/s in 0–1 → HSV (h 0-360, s/v 0-100)."""
    return hsl_to_hsv(h, l * 100.0, s * 100.0)


def project_point_to_triangle(px, py, v0, v1, v2):
    denom = (v1.y() - v2.y()) * (v0.x() - v2.x()) + (v2.x() - v1.x()) * (v0.y() - v2.y())
    if abs(denom) < 1e-6:
        return v0.x(), v0.y()
    w0 = ((v1.y() - v2.y()) * (px - v2.x()) + (v2.x() - v1.x()) * (py - v2.y())) / denom
    w1 = ((v2.y() - v0.y()) * (px - v2.x()) + (v0.x() - v2.x()) * (py - v2.y())) / denom
    w2 = 1.0 - w0 - w1

    if w0 >= 0.0 and w1 >= 0.0 and w2 >= 0.0:
        return px, py

    # Project to the closest edge
    def dist_sq(x1, y1, x2, y2):
        return (x1 - x2) ** 2 + (y1 - y2) ** 2

    def project_to_segment(px, py, a, b):
        abx = b.x() - a.x()
        aby = b.y() - a.y()
        apx = px - a.x()
        apy = py - a.y()
        t = (apx * abx + apy * aby) / (abx * abx + aby * aby)
        t = max(0.0, min(1.0, t))
        return QPointF(a.x() + t * abx, a.y() + t * aby)

    p0 = project_to_segment(px, py, v0, v1)
    p1 = project_to_segment(px, py, v1, v2)
    p2 = project_to_segment(px, py, v2, v0)

    d0 = dist_sq(px, py, p0.x(), p0.y())
    d1 = dist_sq(px, py, p1.x(), p1.y())
    d2 = dist_sq(px, py, p2.x(), p2.y())

    min_d = d0
    best_p = p0
    if d1 < min_d:
        min_d = d1
        best_p = p1
    if d2 < min_d:
        min_d = d2
        best_p = p2

    return best_p.x(), best_p.y()


class ColorWheelGeometryMixin:

    def set_ringless_layout(self, layout: "RinglessLayout") -> None:
        """Apply a ringless layout, invalidating caches only when it changes.

        Idempotent: setting the same layout twice is a no-op.
        """
        current = getattr(self, "_ringless_layout", None)
        if current == layout:
            return

        # ── invalidate every geometry-dependent cache ──
        # Ring caches
        if hasattr(self, "_cached_ring_key"):
            delattr(self, "_cached_ring_key")

        # Slice-image caches (square / HLS / RGB / OKLCh)
        self._cached_img_key = None
        if hasattr(self, "_cached_hls_key"):
            delattr(self, "_cached_hls_key")
        if hasattr(self, "_cached_rgb_key"):
            delattr(self, "_cached_rgb_key")
        if hasattr(self, "_cached_oklch_key"):
            delattr(self, "_cached_oklch_key")

        # OKLCh gamut-boundary cache
        if hasattr(self, "_bdry_h"):
            delattr(self, "_bdry_h")

        self._ringless_layout = layout
        self.update()

    def get_slice_geometry(self, mode: str | None = None) -> SliceGeometry:
        """Return the centre and radius for the active slice.

        In full mode (no ringless layout) this defers to the legacy
        wheel-geometry computation.  In ringless mode it computes the
        largest fitting geometry for the active module independently.
        """
        layout = getattr(self, "_ringless_layout", None)
        if layout is None or not layout.wheel_enabled:
            cx, cy, _, _, _, tr = self.get_wheel_geometry()
            return SliceGeometry(center_x=cx, center_y=cy, radius=tr)

        # ── ringless: one available rectangle ──
        # Margins: left, right, AND bottom.  Top margin sits below
        # the control bar so the slice does not overlap it.
        margin = layout.margin
        available_w = float(self.width() - 2 * margin)
        reserved_bar_h = layout.control_bar_height if layout.controls_enabled else 0
        available_h = float(self.height() - reserved_bar_h - 2 * margin)

        if available_w <= 0.0 or available_h <= 0.0:
            return SliceGeometry(
                center_x=float(self.width()) / 2.0,
                center_y=float(self.height()) / 2.0,
                radius=1.0,
            )

        available_center_x = float(self.width()) / 2.0
        top_reserved = reserved_bar_h if layout.control_bar_position == "top" else 0
        cy = float(top_reserved + margin) + available_h / 2.0

        active_mode = mode or self.wheel_mode
        match active_mode:
            case "hsv-square" | "hsl-square" | "vhsv-square":
                # Largest square: side = min(available_w, available_h)
                # half = int(r / 1.414) - 2  →  square_side = 2 * half
                side = min(available_w, available_h)
                radius = (side / 2.0 + 2.0) * 1.414
                center_x = available_center_x
            case "triangle" | "hls-triangle":
                # Triangle: width = 1.5r, height = 1.732r
                radius = min(available_w / 1.5, available_h / 1.732)
                center_x = available_center_x - radius / 4.0
            case "oklch-slice":
                # Visible gamut: width = r, height = 1.732r
                radius = min(available_w, available_h / 1.732)
                center_x = available_center_x
            case "rgb-slice":
                # RGB allocation: width = 2r, height = 1.732r
                radius = min(available_w / 2.0, available_h / 1.732)
                center_x = available_center_x - radius / 2.0
            case _:
                # Unknown mode — safe fallback to square
                side = min(available_w, available_h)
                radius = (side / 2.0 + 2.0) * 1.414
                center_x = available_center_x

        return SliceGeometry(center_x=center_x, center_y=cy, radius=max(1.0, radius))

    def _oklch_slice_box_width(self, r: float) -> float | None:
        """Only a ringless panel has a rectangular width constraint."""
        if self._is_ringless():
            return max(1.0, float(self.width() - 2 * self._ringless_layout.margin))
        return None

    def _oklch_fixed_chroma(self) -> bool:
        """Whether the OKLCh slice uses one fixed numeric C→pixel X scale."""
        cfg = getattr(self, "cfg", None)
        return bool(cfg.get("oklchFixedChromaScale", False)) if isinstance(cfg, dict) else False

    def get_wheel_geometry(self):
        """Ring geometry for the current widget size.

        The formula itself lives in :mod:`ui.window_layout` — it is shared
        with the LAB disc, the resize pass and the theme pass, which used to
        each carry their own copy (two of them had already drifted apart).
        """
        picker = resolve_picker_geometry(self.width(), self.height())
        return (picker.circle.x, picker.circle.y, picker.size,
                picker.circle.radius, picker.inner_radius,
                picker.triangle_radius)

    def get_triangle_vertices(self, cx, cy, r):
        hy = r * 0.866
        return (
            QPointF(cx + r, cy),                 # v0: pure color
            QPointF(cx - r * 0.5, cy - hy),      # v1: white
            QPointF(cx - r * 0.5, cy + hy)       # v2: black
        )

    def get_barycentric_coords(self, px, py, v0, v1, v2):
        denom = (v1.y() - v2.y()) * (v0.x() - v2.x()) + (v2.x() - v1.x()) * (v0.y() - v2.y())
        if abs(denom) < 0.0001:
            return 0.0, 0.0, 1.0
            
        w0 = ((v1.y() - v2.y()) * (px - v2.x()) + (v2.x() - v1.x()) * (py - v2.y())) / denom
        w1 = ((v2.y() - v0.y()) * (px - v2.x()) + (v0.x() - v2.x()) * (py - v2.y())) / denom
        w2 = 1.0 - w0 - w1
        
        w0 = max(0.0, min(1.0, w0))
        w1 = max(0.0, min(1.0, w1))
        w2 = max(0.0, min(1.0, w2))
        
        sum_w = w0 + w1 + w2
        if sum_w > 0.001:
            return w0 / sum_w, w1 / sum_w, w2 / sum_w
        return 0.0, 0.0, 1.0

    def _is_ringless(self) -> bool:
        layout = getattr(self, "_ringless_layout", None)
        return layout is not None and layout.wheel_enabled

    def is_point_in_triangle(self, px, py, v0, v1, v2):
        denom = (v1.y() - v2.y()) * (v0.x() - v2.x()) + (v2.x() - v1.x()) * (v0.y() - v2.y())
        if abs(denom) < 1e-6:
            return False
        w0 = ((v1.y() - v2.y()) * (px - v2.x()) + (v2.x() - v1.x()) * (py - v2.y())) / denom
        w1 = ((v2.y() - v0.y()) * (px - v2.x()) + (v0.x() - v2.x()) * (py - v2.y())) / denom
        w2 = 1.0 - w0 - w1
        return (w0 >= -0.01) and (w1 >= -0.01) and (w2 >= -0.01)

    def _is_point_in_active_slice(self, px: float, py: float, cx: float, cy: float, r: float) -> bool:
        """Return True when (px, py) is inside the current mode's slice bounds.

        Unknown wheel modes are rejected — a click in an unrecognised mode
        must never start dragging.
        """
        match self.wheel_mode:
            case "hsv-square" | "hsl-square" | "vhsv-square":
                half = square_half(r)
                return abs(px - cx) <= half and abs(py - cy) <= half
            case "triangle" | "hls-triangle":
                v0, v1, v2 = self.get_triangle_vertices(cx, cy, r)
                return self.is_point_in_triangle(px, py, v0, v1, v2)
            case "oklch-slice":
                # Full mode accepts clicks beyond the tip to snap to the
                # nearest gamut point. Ringless stays inside the panel.
                width = self._oklch_slice_box_width(r)
                if width is None:
                    return cx - r / 2 <= px <= cx + r * 1.5 and abs(py - cy) <= r * 0.866
                return abs(px - cx) <= width / 2 and abs(py - cy) <= r * 0.866
            case "rgb-slice":
                hy = r * 0.866
                min_x = cx - r * 0.5
                max_x = cx + r * 1.5
                min_y = cy - hy
                max_y = cy + hy
                if not (min_x <= px <= max_x and min_y <= py <= max_y):
                    return False
                L_coord = (cy + hy - py) / (2.0 * hy)
                if L_coord < 0.0 or L_coord > 1.0:
                    return False
                return px >= min_x
            case _:
                # Unknown mode — reject clicks
                return False
