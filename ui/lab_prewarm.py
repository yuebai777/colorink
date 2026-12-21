from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from ui import picker_renderer as gpu
from ui.color_conversions import (
    lab_to_linear_array,
    lab_to_rgb,
    max_chroma_array,
    oklab_to_linear_array,
    srgb_encode_u8,
)

# The disc reproduces the square a*b* plane's colours: the rim uses each
# hue's own sRGB gamut boundary (no uniform chroma cap), so no colour of
# the original square LAB visualiser is lost.  The visual edge is kept
# circular by LabSquare's antialiased outline around the disc.

# Colour-window (degrees) for smoothing the disc's radial chroma boundary.
# The sRGB gamut's constant-lightness cross-section is slightly non-convex,
# so the raw first-boundary (binary search) jumps where a concave "bay"
# begins — a knife-cut seam near the blue direction at low/mid L.  The disc
# radial scale is the circular moving AVERAGE of the boundary over this
# window, then clamped to the raw boundary per direction; the average keeps
# the scale continuous (no radial seam anywhere) and the clamp keeps every
# pixel inside the displayable gamut (the thin bay sliver is pulled to its
# inner wall instead of producing a transparent notch).
DISC_BOUNDARY_SMOOTH_DEG = 10.0
_DISC_DIRECTION_BINS = 2048


@dataclass(frozen=True, slots=True)
class LabPrewarmRequest:
    generation: int
    render_mode: str
    lightness: float
    size: int
    min_a: float
    max_a: float
    min_b: float
    max_b: float
    pixel_ratio: float
    shape: str = "square"
    live: bool = False


@dataclass(frozen=True, slots=True)
class LabPrewarmResult:
    request: LabPrewarmRequest
    image_width: int
    image_height: int
    image_bytes: bytes | memoryview


def _rgba_bytes(red: np.ndarray, green: np.ndarray, blue: np.ndarray, alpha: np.ndarray) -> bytes:
    """Pack LINEAR-light channels (0..1) + coverage into RGBA8888."""
    rgba = np.empty((*red.shape, 4), dtype=np.uint8)
    rgba[..., 0] = srgb_encode_u8(red)
    rgba[..., 1] = srgb_encode_u8(green)
    rgba[..., 2] = srgb_encode_u8(blue)
    rgba[..., 3] = alpha
    return rgba.tobytes()


@lru_cache(maxsize=202)
def gamut_bbox(mode: str, level: int, max_v: float) -> tuple[float, float, float, float]:
    """Share the two planes' 101 integer lightness ranges across all windows.

    Compute just the requested level. Preserve the original sampling grid,
    including its floating-point endpoints, so existing positions stay fixed.
    """
    ok = mode == "oklab"
    step = 0.01 if ok else 5.0
    samples = []
    value = -max_v
    while value <= max_v:
        samples.append(value)
        value += step
    axis = np.asarray(samples)
    a, b = axis[:, None], axis[None, :]
    if ok:
        red, green, blue = oklab_to_linear_array(level / 100., a, b)
    else:
        red, green, blue = lab_to_linear_array(level, a, b)
    valid = ((red >= 0) & (red <= 1) & (green >= 0) & (green <= 1)
             & (blue >= 0) & (blue <= 1))
    if ok:
        # The scalar OKLab conversion snaps the neutral sample to grey.
        valid[(np.abs(a) < .002) & (np.abs(b) < .002)] = True
    ia, ib = np.nonzero(valid)
    if not ia.size:
        return -max_v, max_v, -max_v, max_v
    min_a, max_a = samples[ia.min()], samples[ia.max()]
    min_b, max_b = samples[ib.min()], samples[ib.max()]
    pad = step * 3
    min_a = max(-max_v, min_a - pad)
    max_a = min(max_v, max_a + pad)
    min_b = max(-max_v, min_b - pad)
    max_b = min(max_v, max_b + pad)
    # Guard against degenerate ranges near black/white where the gamut is
    # essentially a single point - widen around the midpoint so the cursor
    # doesn't stick to the very edge.
    min_span = step * 8
    if max_a - min_a < min_span:
        mid = (min_a + max_a) * 0.5
        min_a = max(-max_v, mid - min_span / 2)
        max_a = min(max_v, mid + min_span / 2)
    if max_b - min_b < min_span:
        mid = (min_b + max_b) * 0.5
        min_b = max(-max_v, mid - min_span / 2)
        max_b = min(max_v, mid + min_span / 2)
    return min_a, max_a, min_b, max_b


def smoothed_boundary_chroma(mode: str, lightness: float, hue_deg: float) -> float:
    """Interpolate between sample centres, wrapping continuously through red."""
    profile = _cached_chroma_profile(lightness, mode)
    position = (hue_deg % 360.0) * (_DISC_DIRECTION_BINS / 360.0) - .5
    index = math.floor(position)
    first = float(profile[index])
    second = float(profile[(index + 1) % _DISC_DIRECTION_BINS])
    return first + (second - first) * (position - index)


@lru_cache(maxsize=24)
def _cached_chroma_profile(lightness: float, mode: str) -> np.ndarray:
    """One immutable profile per exact L, shared by painting and picking."""
    raw, smooth = _disc_chroma_profile(lightness, mode)
    # Allow one bisection step at the raw boundary. Interpolated samples
    # can otherwise exceed the conservative scalar limit between bins.
    step = (0.6 if mode == "oklab" else 150.) / 65536
    profile = np.minimum(np.maximum(0., raw - step), smooth).astype(np.float32)
    if mode == "lab" and 0 < lightness < 100:
        # Near bright yellow a ray can leave and re-enter sRGB. The outer
        # limit may be valid while its smoothed radius lies inside the gap.
        # Refine only those radii against the first crossing from neutral.
        rgb = lab_to_linear_array(lightness, profile * _DISC_A, profile * _DISC_B)
        invalid = np.logical_or.reduce([(c < 0) | (c > 1) for c in rgb])
        for i in np.flatnonzero(invalid):
            lo, hi = 0., float(profile[i])
            a, b = float(_DISC_A[i]), float(_DISC_B[i])
            for _ in range(16):
                mid = (lo + hi) * .5
                if all(0 <= c <= 255 for c in lab_to_rgb(lightness, mid * a, mid * b)):
                    lo = mid
                else:
                    hi = mid
            profile[i] = lo
    profile.flags.writeable = False
    return profile


_THETA = (np.arange(_DISC_DIRECTION_BINS) + 0.5) * (math.tau / _DISC_DIRECTION_BINS)
_DISC_A, _DISC_B = np.cos(_THETA), np.sin(_THETA)


def _disc_chroma_profile(lightness: float, mode: str) -> tuple[np.ndarray, np.ndarray]:
    """Raw + circular moving-average chroma boundaries on an angular grid.

    Returns ``(raw, smoothed)``, one value per ``_DISC_DIRECTION_BINS`` angle
    bin.  The renderer maps every pixel to its bin and uses
    ``min(smoothed, raw)``: the average keeps the painted radius continuous
    across the non-convex gamut "bay" that otherwise cuts a radial seam, and
    the clamp keeps each direction inside its displayable boundary.
    """
    n = _DISC_DIRECTION_BINS
    raw = gpu.native_disc_limits(lightness, mode, _DISC_A, _DISC_B)
    if raw is None:
        raw = max_chroma_array(np.full(n, lightness, dtype=np.float64), _DISC_A, _DISC_B, mode)
    w = max(1, int(round(DISC_BOUNDARY_SMOOTH_DEG / 360.0 * n)))
    ext = np.concatenate([raw[-w:], raw, raw[:w]])
    window = np.lib.stride_tricks.sliding_window_view(ext, 2 * w + 1)
    return raw, window.mean(axis=1)


# Keep at most 96 MiB of polar grids (six sizes, four float32 planes).
# Larger surfaces stream through a limited number of rows, including on
# fallback from a device that cannot allocate the full texture.
_GRID_CACHE_SIDE = 1024
_STRIP_PIXELS = 128 * 1024


# The polar grid (radius, direction, angular bin) depends only on the image
# size — not on the lightness being dragged — yet it costs an arctan2 and a
# sqrt on every pixel. Caching it per size turns a lightness drag into just
# "chroma x direction -> colour", which is what lets the disc stay at full
# resolution while the bar is moving.
@lru_cache(maxsize=6)
def _disc_grid(image_size: int):
    """(radius, a_dir, b_dir, angle_bin) for a square image of this size."""
    return _disc_grid_rows(image_size, 0, image_size)


def _disc_grid_rows(image_size: int, start: int, stop: int):
    coords = (np.arange(image_size, dtype=np.float32) + 0.5) / image_size * 2.0 - 1.0
    xx, yy = np.meshgrid(coords, -coords[start:stop])  # x right, y up
    rr = np.sqrt(xx * xx + yy * yy)
    # cos(atan2(y, x)) == x / r and sin(...) == y / r, so the direction comes
    # straight out of the coordinates.
    safe_r = np.where(rr > 1e-6, rr, np.float32(1.0))
    a_dir = xx / safe_r
    b_dir = yy / safe_r
    theta = np.arctan2(yy, xx) % (2.0 * np.pi)
    bins = theta * (_DISC_DIRECTION_BINS / math.tau) - .5
    return rr, a_dir, b_dir, bins


def render_lab_disc(request: LabPrewarmRequest) -> LabPrewarmResult:
    """Render the circulant LAB / OKLab a*b* disc at a fixed lightness.

    Polar mapping: angle = hue, radius = relative chroma.  Every hue reaches
    its own sRGB gamut boundary at radius 1, so the disc is fully coloured
    while remaining inside the displayable gamut.
    """
    ratio = max(1.0, request.pixel_ratio)
    image_size = max(1, int(round(request.size * ratio)))

    if request.render_mode == "oklab":
        lightness = request.lightness / 100.0
    else:
        lightness = request.lightness

    # Smoothed boundary profile: the moving average kills the knife-cut seam
    # at the concave gamut bay (blue direction); clamping to the raw boundary
    # per bin keeps every pixel displayable.
    profile = _cached_chroma_profile(lightness, request.render_mode)
    if request.live:
        kind = gpu.OKLAB_DISC if request.render_mode == "oklab" else gpu.LAB_DISC
        params = np.empty(8 + _DISC_DIRECTION_BINS, dtype=np.float32)
        params[:8] = (0, 0, 0, 0, lightness, 0, 0, 0)
        params[8:] = profile
        pixels = gpu.renderer.render(image_size, image_size, kind, params)
        if pixels is not None:
            return LabPrewarmResult(request, image_size, image_size, pixels)
    # Pad the seam so even the last half-bin has a valid next sample.
    extended = np.concatenate((profile[-1:], profile, profile[:1]))
    if image_size <= _GRID_CACHE_SIDE:
        pixels = _disc_pixels(request.render_mode, lightness, image_size, extended, _disc_grid(image_size))
    else:
        rows = max(1, _STRIP_PIXELS // image_size)
        pixels = b"".join(
            _disc_pixels(request.render_mode, lightness, image_size, extended,
                         _disc_grid_rows(image_size, start, start + rows))
            for start in range(0, image_size, rows)
        )
    return LabPrewarmResult(request, image_size, image_size, pixels)


def _disc_pixels(mode, lightness, image_size, extended, grid) -> bytes:
    rr, a_dir, b_dir, bins = grid
    coords = bins + 1
    index = coords.astype(np.uint16)
    first = extended[index]
    max_c = first + (extended[index + 1] - first) * (coords - index)

    # Per-hue gamut boundary as the rim: each hue reaches its own maximum
    # chroma, i.e. exactly the colours the square a*b* plane shows, so no
    # colour of the original square LAB visualiser is lost.  The visual edge
    # is kept crisp and circular by LabSquare's antialiased outline.
    chroma = np.clip(rr, 0.0, 1.0) * max_c
    a = chroma * a_dir
    b = chroma * b_dir

    light = np.float32(lightness)
    if mode == "oklab":
        red, green, blue = oklab_to_linear_array(light, a, b)
    else:
        red, green, blue = lab_to_linear_array(light, a, b)

    # Signed distance from the circular rim in device pixels. Gamut
    # rounding must never punch transparent holes inside this circle.
    alpha = np.clip((1.0 - rr) * (image_size * 0.5) + 0.5, 0.0, 1.0) * 255.0
    return _rgba_bytes(red, green, blue, alpha)


def _gamut_alpha(red, green, blue):
    """Estimate pixel coverage only along the irregular sRGB boundary."""
    inside = ((red >= 0) & (red <= 1) & (green >= 0) & (green <= 1)
              & (blue >= 0) & (blue <= 1))
    alpha = inside.astype(np.uint8) * 255
    # Mark both sides of each transition, without wrapping the image edges.
    across = inside[:, 1:] != inside[:, :-1]
    down = inside[1:] != inside[:-1]
    edge = np.zeros_like(inside)
    edge[:, 1:] = across
    edge[:, :-1] |= across
    edge[1:] |= down
    edge[:-1] |= down
    y, x = np.nonzero(edge)
    if not x.size:
        return alpha

    # Linearise each channel around the pixel centre. The nearest of the
    # six RGB limits determines coverage across a one-pixel-wide ramp.
    x0, x1 = np.maximum(0, x - 1), np.minimum(inside.shape[1] - 1, x + 1)
    y0, y1 = np.maximum(0, y - 1), np.minimum(inside.shape[0] - 1, y + 1)
    coverage = np.ones(x.shape, dtype=np.float32)
    for channel in (red, green, blue):
        dx = (channel[y, x1] - channel[y, x0]) / (x1 - x0)
        dy = (channel[y1, x] - channel[y0, x]) / (y1 - y0)
        value = channel[y, x]
        distance = np.minimum(value, 1.0 - value) / np.maximum(np.hypot(dx, dy), 1e-10)
        coverage = np.minimum(coverage, distance + 0.5)
    alpha[y, x] = np.rint(np.maximum(coverage, 0) * 255)
    return alpha


def render_lab_plane(request: LabPrewarmRequest) -> LabPrewarmResult:
    if request.shape == "disc":
        return render_lab_disc(request)
    ratio = max(1.0, request.pixel_ratio)
    image_size = max(1, int(round(request.size * ratio)))
    if request.live:
        ok = request.render_mode == "oklab"
        params = (request.min_a, request.max_b, request.max_a, request.min_b,
                  request.lightness / 100 if ok else request.lightness, 0, 0, 0)
        pixels = gpu.renderer.render(image_size, image_size, gpu.OKLAB if ok else gpu.LAB, params)
        if pixels is not None:
            return LabPrewarmResult(request, image_size, image_size, pixels)
    x = np.linspace(request.min_a, request.max_a, image_size, dtype=np.float32)
    y = np.linspace(request.max_b, request.min_b, image_size, dtype=np.float32)
    if image_size <= _GRID_CACHE_SIDE:
        pixels = _plane_pixels(request, x, y)
    else:
        rows = max(1, _STRIP_PIXELS // image_size)
        pixels = b"".join(
            _plane_strip(request, x, y, start, min(start + rows, image_size))
            for start in range(0, image_size, rows)
        )
    return LabPrewarmResult(request, image_size, image_size, pixels)


def _plane_strip(request, x, y, start, stop) -> bytes:
    # The coverage filter needs one neighbouring row on both sides.
    first = max(0, start - 1)
    pixels = _plane_pixels(request, x, y[first:stop + 1])
    stride = len(x) * 4
    return pixels[(start - first) * stride:(stop - first) * stride]


def _plane_pixels(request, x, y) -> bytes:
    aa, bb = np.meshgrid(x, y)
    if request.render_mode == "oklab":
        red, green, blue = oklab_to_linear_array(np.float32(request.lightness / 100.0), aa, bb)
    else:
        red, green, blue = lab_to_linear_array(np.float32(request.lightness), aa, bb)
    alpha = _gamut_alpha(red, green, blue)
    return _rgba_bytes(red, green, blue, alpha)
