"""Check final painted coverage, including the low-resolution drag preview."""

import math

import numpy as np
import pytest
from PyQt6.QtGui import QImage, QPainter

from ui.color_conversions import find_max_lab_c, rgb_to_lab
from ui.color_session import ColorSession
from ui.lab_prewarm import LabPrewarmRequest, render_lab_plane
from ui.slice_prewarm import SlicePrewarmRequest, render_slice
from .test_ringless_support import canonical_layout, make_wheel, qapp  # noqa: F401


def _paint(wheel, ratio):
    image = QImage(round(wheel.width() * ratio), round(wheel.height() * ratio),
                   QImage.Format.Format_RGBA8888)
    image.setDevicePixelRatio(ratio)
    image.fill(0)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    g = wheel.get_slice_geometry()
    try:
        draw = getattr(wheel, "draw_" + wheel.wheel_mode.replace("-", "_"))
        draw(painter, g.center_x, g.center_y, g.radius)
    finally:
        painter.end()
    return np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8).reshape(
        image.height(), image.width(), 4)


@pytest.mark.parametrize("mode", ["triangle", "hls-triangle", "rgb-slice", "oklch-slice"])
@pytest.mark.parametrize("ratio,size", [(1.0, 333), (1.25, 156), (1.5, 660), (1.5, 333), (2.0, 333)])
def test_preview_and_release_have_identical_coverage(qapp, monkeypatch, mode, ratio, size):  # noqa: F811
    wheel = make_wheel(333, 367, canonical_layout()) if size == 333 else make_wheel(size, size)
    monkeypatch.setattr(wheel, "devicePixelRatioF", lambda: ratio)
    wheel.set_wheel_mode(mode)
    wheel.set_color(30, 41, 41, block_signals=True)
    wheel.dragging = "hue"
    wheel._slice_cost_ms = 20.0
    preview = _paint(wheel, ratio)
    wheel.end_drag()
    full = _paint(wheel, ratio)
    assert np.count_nonzero(full[..., 3] == 255) > 1000
    assert np.array_equal(preview[..., 3], full[..., 3])
    if mode == "triangle":
        return
    g = wheel.get_slice_geometry()
    request = SlicePrewarmRequest(
        wheel._prewarm_generation, mode, wheel._slice_hue(mode), g.center_x, g.center_y,
        g.radius, ratio, wheel._oklch_slice_box_width(g.radius) if mode == "oklch-slice" else None)
    wheel._on_slice_prewarm_finished(render_slice(request))
    assert np.array_equal(_paint(wheel, ratio), full)


@pytest.mark.parametrize("mode", ["hls-triangle", "rgb-slice", "oklch-slice"])
def test_slider_release_restores_full_detail_without_waiting_for_prewarm(qapp, mode):  # noqa: F811
    wheel = make_wheel(360, 360)
    wheel.set_wheel_mode(mode)
    wheel._color_session = ColorSession()
    wheel._color_session.begin_interaction()
    wheel._slice_cost_ms = 20.0
    preview = _paint(wheel, 1.0)
    wheel._color_session.end_interaction()
    settled = _paint(wheel, 1.0)
    wheel._invalidate_slice_caches()
    full = _paint(wheel, 1.0)
    assert not np.array_equal(preview, full)
    assert np.array_equal(settled, full)


@pytest.mark.parametrize("mode", ["hls-triangle", "rgb-slice", "oklch-slice"])
def test_standalone_thumbnail_keeps_transparent_corners(mode):
    result = render_slice(SlicePrewarmRequest(0, mode, 180, 64, 36, 23, 3))
    alpha = np.frombuffer(result.image_bytes, np.uint8).reshape(
        result.image_height, result.image_width, 4)[..., 3]
    assert alpha[0, -1] == alpha[-1, -1] == 0
    assert alpha[result.image_height // 2, result.image_width // 5] == 255


def test_cyan_drag_follows_lab_boundary(qapp):  # noqa: F811
    wheel = make_wheel(660, 660)
    wheel.set_wheel_mode("rgb-slice")
    wheel.set_color(30, 41, 41, block_signals=True)
    wheel.dragging = "hue"
    wheel._slice_cost_ms = 20.0
    alpha = _paint(wheel, 1.0)[..., 3]
    g = wheel.get_slice_geometry()
    _, a, b = rgb_to_lab(0, 255, 255)
    c = math.hypot(a, b)

    def limit(light):
        return find_max_lab_c(light, a / c, b / c)

    scale = g.radius * 1.05 / max(map(limit, (20, 50, 80)))
    left = math.floor(g.center_x - g.radius / 2)
    hy = g.radius * 0.866
    rows = np.arange(math.ceil(g.center_y - hy + 3), int(g.center_y + hy - 3))
    expected = [left + scale * limit(50 * (1 + (g.center_y - y - .5) / hy)) for y in rows]
    actual = np.where(alpha[rows] >= 128, np.arange(wheel.width()) + .5, 0).max(axis=1)
    # Measure horizontal error on the diagonal and steps along the shallow top.
    assert np.max(np.abs(actual[60:-60] - expected[60:-60])) < 1.5
    cols = np.arange(left + 10, left + 260)
    top = np.argmax(alpha[:, cols] >= 128, axis=0)
    assert np.max(np.abs(np.diff(top))) <= 1


@pytest.mark.parametrize("mode,extent", [("lab", 110), ("oklab", .4)])
@pytest.mark.parametrize("shape", ["square", "disc"])
def test_lab_edge_has_subpixel_coverage(mode, extent, shape):
    req = LabPrewarmRequest(0, mode, 55, 240, -extent, extent, -extent, extent, 1.0, shape)
    alpha = np.frombuffer(render_lab_plane(req).image_bytes, np.uint8).reshape(240, 240, 4)[..., 3]
    assert alpha[0, 0] == 0 and alpha[120, 120] == 255
    assert np.count_nonzero((alpha > 0) & (alpha < 255)) > 100
