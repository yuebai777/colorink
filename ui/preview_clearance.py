"""Keeping the floating fg/bg cluster clear of the round picker areas.

Split out of ui.color_preview_box (which sits on a 250 pure-LOC ceiling).
The preview cluster — two swatch circles plus the transparent capsule —
floats over the colour wheel / LAB disc, and its corner anchor used to
leave the foreground swatch grazing the arc in BOTH corners.

The placement is derived from the picker circles themselves, so the cluster
keeps a stable relationship with them at any window size: it scales with the
wheel (ColorPreviewBox.resize_and_position), is then slid diagonally outward
until every part clears the arcs, and is trimmed a few percent by the caller
when a shallow corner cannot swallow its nominal size.
"""

from __future__ import annotations

import math

from ui.transparent_swatch import apply_preview_mouse_mask

# Circle = (centre_x, centre_y, radius) in the preview box's PARENT coords.
Circle = tuple[float, float, float]

# Floor for the trim applied when a corner is too shallow to swallow the
# cluster's nominal, wheel-proportional size.
PREVIEW_FIT_MIN = 0.68


class fit_scope:
    """Suspend the mouse-input mask while a caller probes placements.

    The fit loop tries several sizes, each moving the cluster; rebuilding the
    input mask every time is the single most expensive part of a resize pass
    once the stylesheets are memoised. One mask is applied on exit.
    """

    def __init__(self, box):
        self._box = box

    def __enter__(self):
        self._box._mask_suspended = True
        return self._box

    def __exit__(self, *exc):
        self._box._mask_suspended = False
        apply_preview_mouse_mask(self._box)
        return False


def cluster_obstacles(box) -> list[Circle]:
    """Every painted part of the cluster, as circles in parent coordinates.

    The capsule is covered by its two end circles, which bound it exactly.
    """
    fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r = box.legacy_circle_geometry()
    ox, oy = float(box.x()), float(box.y())
    parts = [(ox + fg_cx, oy + fg_cy, fg_r), (ox + bg_cx, oy + bg_cy, bg_r)]
    tile = box._trans_tile.geometry()
    if tile.isValid() and not tile.isEmpty():
        r = tile.height() / 2.0
        parts.append((ox + tile.x() + r, oy + tile.y() + r, r))
        parts.append((ox + tile.x() + tile.width() - r, oy + tile.y() + r, r))
    return parts


def cluster_clearance(box) -> float:
    """Gap the cluster wants between itself and a picker circle, in px.

    The active slot's border straddles the circle path (2.5px wide), so half
    of it already sits outside the swatch radius; the rest is a small visual
    gap that scales with the cluster.
    """
    return 1.5 + 2.0 * (box.width() / 60.0)


def penetration(box, circles, clearance: float = 0.0) -> float:
    """How deep the cluster reaches into any of *circles*, in px (0 = clear).

    Both the hue ring and the LAB disc matter, and neither contains the
    other: with the lightness bar shown the disc is smaller than the ring but
    sits further up and to the left, so it reaches into the top-left corner
    where the ring does not.
    """
    deepest = 0.0
    obstacles = cluster_obstacles(box)
    for cx, cy, radius in circles:
        if radius <= 0.0:
            continue
        for px, py, pr in obstacles:
            gap_px = math.hypot(px - cx, py - cy) - (radius + pr + clearance)
            deepest = max(deepest, -gap_px)
    return deepest


def gap(box, circles) -> float:
    """Smallest distance from the cluster to any circle (negative = overlap)."""
    obstacles = cluster_obstacles(box)
    gaps = [
        math.hypot(px - cx, py - cy) - (radius + pr)
        for cx, cy, radius in circles if radius > 0.0
        for px, py, pr in obstacles
    ]
    return min(gaps) if gaps else 0.0


def avoid_circles(box, circles, bounds=None) -> float:
    """Slide the cluster out of *circles*, along its own corner.

    Moves the anchored cluster diagonally outward until both swatches AND the
    transparent capsule clear every circle, without leaving *bounds* (the
    picker area, as x0, y0, x1, y1). Ringless mode is skipped: there the
    swatches live in their own control bar.

    Returns the penetration still left, in px (0.0 = clear); the caller
    shrinks the cluster when a shallow corner cannot swallow it.
    """
    layout = getattr(box, "_ringless_layout", None)
    if layout is not None and layout.controls_enabled:
        return 0.0
    circles = [c for c in circles if c[2] > 0.0]
    if not circles or box.width() <= 0:
        return 0.0
    clearance = cluster_clearance(box)
    # The corner anchor decides which way "outward" is.
    dir_y = -1.0 if box.position_mode == "top-left" else 1.0
    start = (box.x(), box.y())
    deepest = penetration(box, circles, clearance)
    for _ in range(4):
        if deepest <= 0.25:
            break
        step = deepest / math.sqrt(2.0)
        x = box.x() - step
        y = box.y() + step * dir_y
        if bounds is not None:
            x0, y0, x1, y1 = bounds
            x = max(float(x0), min(x, float(x1) - box.width()))
            y = max(float(y0), min(y, float(y1) - box.height()))
        if abs(x - box.x()) < 0.5 and abs(y - box.y()) < 0.5:
            break
        box.move(int(round(x)), int(round(y)))
        deepest = penetration(box, circles, clearance)
    if (box.x(), box.y()) != start:
        apply_preview_mouse_mask(box)
    return max(0.0, deepest)


def anchor_preview_to_circle(preview, circle, bounds) -> None:
    """Pin the cluster's vertical edge to the wheel's own circle.

    resize_and_position anchors it to the picker area instead, so a window
    taller than its square picker dragged the cluster down with the bottom
    edge while the wheel stayed put. Riding the circle keeps the pair locked
    together at any window height — the same contract its size already
    follows.
    """
    _cx, cy, radius = circle
    y0, y1 = bounds[1], bounds[3]
    if preview.position_mode == "top-left":
        y = cy - radius
    else:
        y = cy + radius - preview.height()
    y = max(float(y0), min(y, float(y1) - preview.height()))
    preview.move(preview.x(), int(round(y)))


def preview_trim_factor(preview, circles, bounds, *,
                        min_factor: float = PREVIEW_FIT_MIN) -> float:
    """How much smaller the cluster must be to clear the picker circles.

    Everything in the cluster scales from its corner anchor, so an obstacle
    sitting *depth* away from that corner loses depth * (1 - f) of reach when
    the cluster is scaled by f. Solving that against the shortfall gives the
    factor directly — no search, and the result moves continuously with the
    window size.
    """
    clearance = cluster_clearance(preview)
    corner_x = float(bounds[0])
    corner_y = (float(bounds[1]) if preview.position_mode == "top-left"
                else float(bounds[3]))
    obstacles = cluster_obstacles(preview)
    factor = 1.0
    for cx, cy, radius in circles:
        for px, py, pr in obstacles:
            shortfall = (radius + pr + clearance) - math.hypot(px - cx, py - cy)
            if shortfall <= 0.0:
                continue
            depth = math.hypot(px - corner_x, py - corner_y) + pr + clearance
            if depth <= 1e-6:
                continue
            factor = min(factor, 1.0 - shortfall / depth)
    return max(float(min_factor), min(1.0, factor))


def fit_preview_cluster(
    preview,
    *,
    picker_size: float,
    title_offset: int,
    window_h: int,
    sliders_h: int,
    active_slot: str,
    circles=(),
    bounds=None,
    left_offset: int = 0,
    min_factor: float = PREVIEW_FIT_MIN,
) -> float:
    """Size, anchor and clear the swatch cluster in one deterministic pass.

    Shared by the primary picker and every docked/floating picker page so
    their swatch clusters are the exact same function of the picker geometry.
    """
    def _try(factor):
        preview.resize_and_position(
            max(16, int(round(picker_size) * factor)),
            title_offset, window_h, sliders_h, active_slot,
        )
        if left_offset > 0:
            preview.move(preview.x() + left_offset, preview.y())
        if not circles:
            return 0.0
        anchor_preview_to_circle(preview, circles[0], bounds)
        return avoid_circles(preview, circles, bounds)

    with fit_scope(preview):
        pen = _try(1.0)
        if pen > 0.25:
            factor = preview_trim_factor(
                preview, circles, bounds, min_factor=min_factor,
            )
            if factor < 0.999:
                pen = _try(factor)
    return pen


def place_sv_lock_beside_preview(
    btn,
    preview,
    *,
    scale: float = 1.0,
    bounds=None,
    circles=(),
    max_bottom: float | None = None,
) -> None:
    """Position the SV-lock sun button right beside *preview*'s transparent tile.

    Keeps the button aligned with the transparent capsule in both top-left and
    bottom-left preview positions while nudging clear of the hue ring if a
    compact window brings the ring close.
    """
    if btn is None or preview is None:
        return
    tile = preview._trans_tile.geometry()
    p_scale = max(0.35, (preview.width() / 60.0) if preview.width() > 0 else float(scale))
    # Scale the 24px sun with the preview, independently of capsule thickness.
    btn_size = max(18, min(round(26 * scale), round(24 * p_scale)))
    btn_size += btn_size % 2
    gap = max(4, int(round(5 * p_scale)))
    if tile.isValid() and not tile.isEmpty():
        bx = float(preview.x() + tile.x() + tile.width() + gap)
        by = float(preview.y() + tile.y() + (tile.height() - btn_size) / 2.0)
    else:
        bx = float(preview.x() + preview.width() + gap)
        by = float(preview.y() + max(0, preview.height() - btn_size))

    # Keep clear of picker circles (nudge vertically away from the ring centre).
    valid_circles = [c for c in circles if c[2] > 0.0]
    if valid_circles:
        r_btn = btn_size / 2.0
        clearance = max(1.5, 2.0 * p_scale)
        dir_y = -1.0 if getattr(preview, "position_mode", "top-left") == "top-left" else 1.0
        for _ in range(3):
            cx_b, cy_b = bx + r_btn, by + r_btn
            deepest = 0.0
            for cx, cy, cr in valid_circles:
                gap_px = math.hypot(cx_b - cx, cy_b - cy) - (cr + r_btn + clearance)
                deepest = max(deepest, -gap_px)
            if deepest <= 0.25:
                break
            by += deepest * dir_y

    if bounds is not None:
        x0, y0, x1, y1 = bounds
        bx = max(float(x0), min(bx, float(x1) - btn_size))
        by = max(float(y0), min(by, float(y1) - btn_size))
    if max_bottom is not None:
        by = min(by, float(max_bottom) - btn_size)
        if bounds is not None:
            by = max(float(bounds[1]), by)

    btn.setFixedSize(btn_size, btn_size)
    btn.move(int(round(bx)), int(round(by)))
