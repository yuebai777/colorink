from __future__ import annotations

import colorsys
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from ui import picker_renderer as gpu
from ui.color_conversions import (
    find_max_lab_c,
    lab_to_linear_array,
    max_chroma_array,
    oklab_to_linear_array,
    rgb_to_lab,
    srgb_encode_u8,
)
from ui.color_wheel_geometry import hsv_to_rgb, oklch_slice, square_half

SLICE_KINDS = {
    "hsv-square": gpu.HSV, "hsl-square": gpu.HSL, "vhsv-square": gpu.VHSV,
    "hls-triangle": gpu.HLS_TRIANGLE, "rgb-slice": gpu.RGB, "oklch-slice": gpu.OKLCH,
}


@dataclass(frozen=True, slots=True)
class SlicePrewarmRequest:
    generation: int
    mode: str
    hue: float
    center_x: float
    center_y: float
    radius: float
    pixel_ratio: float
    # Fixed width in ringless mode. None fits OKLCh to the HSV corner circle.
    width: float | None = None
    # Optional C→pixel scale supplied by the foreground renderer.
    scale: float | None = None
    # Render at 1/subsample of the device resolution. The caller upscales
    # the returned image to the logical size for interactive paints.
    subsample: int = 1
    live: bool = False  # Live Qt clips the opaque texture. Thumbnails need raster alpha.
    fixed_chroma: bool = False  # Use global numeric C scale across all OKLCh hues.


@dataclass(frozen=True, slots=True)
class SlicePrewarmResult:
    request: SlicePrewarmRequest
    min_x: int
    min_y: int
    width: int
    height: int
    image_width: int
    image_height: int
    image_bytes: bytes | memoryview
    # RGB boundary at the interior divisions of the white-to-black axis.
    edge_x: tuple[float, ...] | None = None


def render_slice(request: SlicePrewarmRequest) -> SlicePrewarmResult:
    mode = request.mode
    if mode in {"hsv-square", "hsl-square", "vhsv-square"}:
        return _render_square(request, mode)
    if mode == "hls-triangle":
        return _render_hls_triangle(request)
    if mode == "rgb-slice":
        return _render_rgb_slice(request)
    if mode == "oklch-slice":
        return _render_oklch_slice(request)
    raise ValueError(f"unsupported slice prewarm mode: {mode}")


def _rgba_bytes(red: np.ndarray, green: np.ndarray, blue: np.ndarray, mask: np.ndarray | None = None) -> bytes:
    height, width = red.shape
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[..., 0] = np.clip(red, 0.0, 255.0).astype(np.uint8)
    rgba[..., 1] = np.clip(green, 0.0, 255.0).astype(np.uint8)
    rgba[..., 2] = np.clip(blue, 0.0, 255.0).astype(np.uint8)
    rgba[..., 3] = 255 if mask is None else mask * 255
    return rgba.tobytes()


def _rgba_bytes_linear(red: np.ndarray, green: np.ndarray, blue: np.ndarray) -> bytes:
    """Keep RGB even outside the mask for interpolation under a vector clip."""
    mask = ((red >= 0.0) & (red <= 1.0) & (green >= 0.0) & (green <= 1.0)
            & (blue >= 0.0) & (blue <= 1.0))
    height, width = red.shape
    rgba = np.empty((height, width, 4), dtype=np.uint8)
    rgba[..., 0] = srgb_encode_u8(red)
    rgba[..., 1] = srgb_encode_u8(green)
    rgba[..., 2] = srgb_encode_u8(blue)
    rgba[..., 3] = mask * 255
    return rgba.tobytes()


def _hsv_to_rgb(h: float, saturation: np.ndarray, value: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    h6 = (h % 360.0) / 60.0
    sector = int(np.floor(h6)) % 6
    fraction = h6 - np.floor(h6)
    p = value * (1.0 - saturation)
    q = value * (1.0 - fraction * saturation)
    t = value * (1.0 - (1.0 - fraction) * saturation)
    choices = (
        (value, t, p),
        (q, value, p),
        (p, value, t),
        (p, q, value),
        (t, p, value),
        (value, p, q),
    )
    return choices[sector]

_SAI_VHSV_TABLE = (
    0, 0, -1, 1, -1, 0, -1, 0,
    0, -1, 0, 0, 0, 0, -1, 1,
    -1, 0, -1, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0,
)


def _vhsv_to_rgb(h: float, saturation: np.ndarray, value: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    h6 = (h % 360.0) / 60.0
    ecx = int(np.floor(h6))
    if ecx > 5:
        ecx = 5
    elif ecx < 0:
        ecx = 0
    f = h6 - ecx
    adj_s = saturation + (value - 1.0) * 0.5 * (saturation ** 2)
    term = f * adj_s
    base = (5 - ecx) * 2
    red = np.clip(value + _SAI_VHSV_TABLE[base] * adj_s + _SAI_VHSV_TABLE[base + 1] * term, 0.0, 1.0)
    green = np.clip(value + _SAI_VHSV_TABLE[base + 4] * adj_s + _SAI_VHSV_TABLE[base + 5] * term, 0.0, 1.0)
    blue = np.clip(value + _SAI_VHSV_TABLE[base + 8] * adj_s + _SAI_VHSV_TABLE[base + 9] * term, 0.0, 1.0)
    return red, green, blue


def _hls_to_rgb(h: float, lightness: np.ndarray, saturation: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    chroma = (1.0 - np.abs(2.0 * lightness - 1.0)) * saturation
    h6 = (h % 360.0) / 60.0
    x = chroma * (1.0 - np.abs((h6 % 2.0) - 1.0))
    match = lightness - chroma / 2.0
    sector = int(np.floor(h6)) % 6
    choices = (
        (chroma, x, np.zeros_like(chroma)),
        (x, chroma, np.zeros_like(chroma)),
        (np.zeros_like(chroma), chroma, x),
        (np.zeros_like(chroma), x, chroma),
        (x, np.zeros_like(chroma), chroma),
        (chroma, np.zeros_like(chroma), x),
    )
    red, green, blue = choices[sector]
    return red + match, green + match, blue + match


def _render_square(request: SlicePrewarmRequest, mode: str) -> SlicePrewarmResult:
    half = square_half(request.radius)
    width = max(1, half * 2)
    height = width
    ratio = max(1.0, request.pixel_ratio)
    subsample = max(1, int(request.subsample))
    image_width = max(1, int(round(width * ratio)) // subsample)
    image_height = max(1, int(round(height * ratio)) // subsample)
    if request.live:
        kind = SLICE_KINDS[mode]
        pure = colorsys.hsv_to_rgb(request.hue % 360 / 360, 1, 1)
        pixels = gpu.renderer.render(image_width, image_height, kind, (0, 0, 0, 0, *pure, 0))
        if pixels is not None:
            return SlicePrewarmResult(request, int(round(request.center_x - half)),
                                      int(round(request.center_y - half)), width, height,
                                      image_width, image_height, pixels)
    x = np.linspace(0.0, 1.0, image_width, dtype=np.float32)
    y = np.linspace(1.0, 0.0, image_height, dtype=np.float32)
    xx, yy = np.meshgrid(x, y)
    if mode == "vhsv-square":
        red, green, blue = _vhsv_to_rgb(request.hue, xx, yy)
    elif mode == "hsv-square":
        red, green, blue = _hsv_to_rgb(request.hue, xx, yy)
    else:
        red, green, blue = _hls_to_rgb(request.hue, yy, xx)
    return SlicePrewarmResult(
        request=request,
        min_x=int(round(request.center_x - half)),
        min_y=int(round(request.center_y - half)),
        width=width,
        height=height,
        image_width=image_width,
        image_height=image_height,
        image_bytes=_rgba_bytes(red * 255.0, green * 255.0, blue * 255.0),
    )


def _triangle_bounds(request: SlicePrewarmRequest, right_extent: float) -> tuple[int, int, int, int]:
    radius = request.radius
    hy = radius * 0.866
    min_x = int(np.floor(request.center_x - radius * 0.5))
    max_x = int(np.ceil(request.center_x + radius * right_extent))
    min_y = int(np.floor(request.center_y - hy))
    max_y = int(np.ceil(request.center_y + hy))
    width = max(1, max_x - min_x)
    height = max(1, max_y - min_y)
    return min_x, min_y, width, height


def _pixel_centres(start, length, count):
    return start + (np.arange(count, dtype=np.float32) + 0.5) * (length / count)


def _render_hls_triangle(request: SlicePrewarmRequest) -> SlicePrewarmResult:
    min_x, min_y, width, height = _triangle_bounds(request, 1.0)
    ratio = max(1.0, request.pixel_ratio)
    subsample = max(1, int(request.subsample))
    image_width = max(1, int(round(width * ratio)) // subsample)
    image_height = max(1, int(round(height * ratio)) // subsample)
    hy = request.radius * 0.866
    if request.live:
        pure = colorsys.hsv_to_rgb(request.hue % 360 / 360, 1, 1)
        span = 3.0 * request.radius
        params = ((min_x - request.center_x + request.radius / 2) / span,
                  min_y - request.center_y, width / span, height, *pure, .5 / hy)
        pixels = gpu.renderer.render(image_width, image_height, gpu.HLS_TRIANGLE, params)
        if pixels is not None:
            return SlicePrewarmResult(request, min_x, min_y, width, height, image_width, image_height, pixels)
    grid_x = _pixel_centres(min_x, width, image_width)[None, :]
    grid_y = _pixel_centres(min_y, height, image_height)[:, None]
    lightness = np.clip((request.center_y + hy - grid_y) / (2.0 * hy), 0.0, 1.0)
    px_left = request.center_x - 0.5 * request.radius
    px_right = px_left + 3.0 * request.radius * (0.5 - np.abs(lightness - 0.5))
    saturation = np.divide(
        grid_x - px_left,
        px_right - px_left,
        out=np.zeros((image_height, image_width), dtype=np.float32),
        where=(px_right - px_left) > 0.001,
    )
    mask = (grid_x >= px_left) & (grid_x <= px_right)
    saturation = np.clip(saturation, 0.0, 1.0)
    red, green, blue = _hls_to_rgb(request.hue, lightness, saturation)
    return SlicePrewarmResult(
        request=request, min_x=min_x, min_y=min_y, width=width, height=height,
        image_width=image_width, image_height=image_height,
        image_bytes=_rgba_bytes(red * 255.0, green * 255.0, blue * 255.0, mask),
    )


@lru_cache(maxsize=128)
def _rgb_profile(hue, radius, min_x, height):
    # Match the hue ray used by the indicator and boundary snapping.
    _, a_p, b_p = rgb_to_lab(*hsv_to_rgb(hue, 100.0, 100.0))
    pure_c = float(np.hypot(a_p, b_p))
    a_dir = a_p / pure_c if pure_c > 0.001 else 0.0
    b_dir = b_p / pure_c if pure_c > 0.001 else 0.0
    max_c = max(find_max_lab_c(20.0, a_dir, b_dir), find_max_lab_c(50.0, a_dir, b_dir), find_max_lab_c(80.0, a_dir, b_dir))
    scale = (radius * 1.05) / max(max_c, 0.001)
    # Search every logical row regardless of preview resolution. Preserve
    # fractional positions until Qt rasterises the path at the screen DPI.
    levels = np.linspace(100.0, 0.0, height + 2)[1:-1]
    limits = gpu.native_lab_limits(levels, a_dir, b_dir)
    if limits is None:
        limits = max_chroma_array(levels, a_dir, b_dir, "lab")
    edge_x = tuple((min_x + limits * scale).tolist())
    return a_dir, b_dir, scale, edge_x


def _render_rgb_slice(request: SlicePrewarmRequest) -> SlicePrewarmResult:
    min_x, min_y, width, height = _triangle_bounds(request, 1.5)
    ratio = max(1.0, request.pixel_ratio)
    subsample = max(1, int(request.subsample))
    image_width = max(1, int(round(width * ratio)) // subsample)
    image_height = max(1, int(round(height * ratio)) // subsample)
    hy = request.radius * 0.866
    a_dir, b_dir, scale, edge_x = _rgb_profile(request.hue, request.radius, min_x, height)
    if request.live:
        params = (0, (request.center_y + hy - min_y) / (2 * hy), width / scale,
                  -height / (2 * hy), a_dir, b_dir, 0, 0)
        pixels = gpu.renderer.render(image_width, image_height, gpu.RGB, params)
        if pixels is not None:
            return SlicePrewarmResult(request, min_x, min_y, width, height,
                                      image_width, image_height, pixels, edge_x)
    x = _pixel_centres(min_x, width, image_width)[None, :]
    y = _pixel_centres(min_y, height, image_height)[:, None]
    lightness = np.clip((request.center_y + hy - y) / (2.0 * hy), 0.0, 1.0) * 100.0
    chroma = np.maximum(0.0, (x - min_x) / scale)
    a = chroma * a_dir
    b = chroma * b_dir
    red, green, blue = lab_to_linear_array(lightness, a, b)

    return SlicePrewarmResult(
        request=request, min_x=min_x, min_y=min_y, width=width, height=height,
        image_width=image_width, image_height=image_height,
        image_bytes=_rgba_bytes_linear(red, green, blue), edge_x=edge_x,
    )


def _render_oklch_slice(request: SlicePrewarmRequest) -> SlicePrewarmResult:
    shape = oklch_slice(
        request.center_x, request.radius, request.hue, request.width, request.fixed_chroma
    )
    hy = shape.half_height
    min_x = int(np.floor(shape.left))
    max_x = int(np.ceil(shape.left + shape.width))
    min_y = int(np.floor(request.center_y - hy))
    max_y = int(np.ceil(request.center_y + hy))
    width = max(1, max_x - min_x)
    height = max(1, max_y - min_y)
    ratio = max(1.0, request.pixel_ratio)
    subsample = max(1, int(request.subsample))
    image_width = max(1, int(round(width * ratio)) // subsample)
    image_height = max(1, int(round(height * ratio)) // subsample)
    hue = request.hue % 360.0
    angle = np.deg2rad(hue)
    if request.live:
        scale = request.scale or shape.scale
        params = ((min_x - shape.left) / scale, (request.center_y + hy - min_y) / (2 * hy),
                  width / scale, -height / (2 * hy), np.cos(angle), np.sin(angle), 0, 0)
        pixels = gpu.renderer.render(image_width, image_height, gpu.OKLCH, params)
        if pixels is not None:
            return SlicePrewarmResult(request, min_x, min_y, width, height, image_width, image_height, pixels)
    # Sample pixel centres relative to the exact (subpixel) neutral axis.
    x = _pixel_centres(min_x, width, image_width)[None, :]
    y = _pixel_centres(min_y, height, image_height)[:, None]
    lightness = np.clip((request.center_y + hy - y) / (2.0 * hy), 0.0, 1.0)
    chroma = np.maximum(0.0, (x - shape.left) / (request.scale or shape.scale))
    a = chroma * np.cos(angle)
    b = chroma * np.sin(angle)
    red, green, blue = oklab_to_linear_array(lightness, a, b)
    return SlicePrewarmResult(
        request=request, min_x=min_x, min_y=min_y, width=width, height=height,
        image_width=image_width, image_height=image_height,
        image_bytes=_rgba_bytes_linear(red, green, blue),
    )
