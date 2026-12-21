"""The OKLCh slice fits the same inner circle as the HSV square."""

import math

import numpy as np
import pytest
from PyQt6.QtGui import QImage, QPainter

from ui.color_conversions import find_max_oklch_c
from ui.slice_prewarm import SlicePrewarmRequest, render_slice
from .test_ringless_support import make_wheel, mouse_press, qapp  # noqa: F401


def _render(wheel, cx, cy, r):
    image = QImage(wheel.size(), QImage.Format.Format_RGBA8888)
    image.fill(0)
    painter = QPainter(image)
    try:
        wheel.draw_oklch_slice(painter, cx, cy, r)
    finally:
        painter.end()
    return np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8).reshape(
        image.height(), image.width(), 4)


@pytest.mark.parametrize("size", [(156, 180), (451, 480), (760, 680)])
def test_three_corners_match_hsv_clearance_for_every_hue_family(qapp, size):  # noqa: F811
    wheel = make_wheel(*size)
    wheel.set_wheel_mode("oklch-slice")
    cx, cy, _, _, inner, r = wheel.get_wheel_geometry()
    target = math.sqrt(2) * (int(r / 1.414) - 2)
    assert inner - target > 5
    for hue in (29, 109.77, 142, 194, 255, 264.05, 280, 328):
        wheel.set_oklch(0.6, 0.1, hue)
        pixels = _render(wheel, cx, cy, r)
        y, x = np.nonzero(pixels[:, :, 3] > 20)
        radial = np.hypot(x + 0.5 - cx, y + 0.5 - cy)
        assert radial.max() < target + 1.6, hue
        for region in ((x < cx) & (y < cy), (x < cx) & (y >= cy), x > cx):
            assert radial[region].max() >= target - 1.5, hue


@pytest.mark.parametrize("hue", [29, 109.77, 195, 255, 285])
def test_tip_selection_and_warm_image_agree_after_resize(qapp, hue, monkeypatch):  # noqa: F811
    # The worker always uses CPU. Keep this byte-exact test on the same
    # backend even if a previous main-window test started GPU detection.
    from ui import picker_renderer
    monkeypatch.setattr(picker_renderer, "renderer", picker_renderer.PickerRenderer())
    wheel = make_wheel(450, 480)
    wheel.set_wheel_mode("oklch-slice")
    positions = []
    wheel.draw_indicator_ring = lambda painter, pos: positions.append(pos)
    for width in (450, 321):
        wheel.resize(width, 480)
        cx, cy, _, _, _, r = wheel.get_wheel_geometry()
        target = math.sqrt(2) * (int(r / 1.414) - 2)
        chroma, lightness = max((find_max_oklch_c(i / 1000, hue), i / 1000)
                                for i in range(1, 1000))
        wheel.set_oklch(lightness, chroma, hue)
        wheel.draw_oklch_indicator(None, cx, cy, r)
        pos = positions[-1]
        assert math.hypot(pos.x() - cx, pos.y() - cy) == pytest.approx(target, abs=1.0)
        wheel.mousePressEvent(mouse_press(pos))
        assert wheel.dragging == "oklch-slice"
        assert wheel.native_color_values()[1] == pytest.approx((lightness, chroma, hue), abs=1e-4)
        wheel.end_drag()
        live = _render(wheel, cx, cy, r)
        req = SlicePrewarmRequest(wheel._prewarm_generation, "oklch-slice", hue, cx, cy, r,
                                  wheel.devicePixelRatio())
        wheel._on_slice_prewarm_finished(render_slice(req))
        wheel._cached_oklch_key = None
        warm = _render(wheel, cx, cy, r)
        assert wheel._cached_oklch_key is None
        assert np.array_equal(live, warm)


def test_drag_outside_tip_and_neutral_endpoints_snaps_to_drawn_corners(qapp):  # noqa: F811
    wheel = make_wheel(480, 480)
    wheel.set_wheel_mode("oklch-slice")
    cx, cy, _, _, _, r = wheel.get_wheel_geometry()
    target = math.sqrt(2) * (int(r / 1.414) - 2)
    positions = []
    wheel.draw_indicator_ring = lambda painter, pos: positions.append(pos)
    for hue in (29, 110, 255, 285):
        wheel.set_oklch(0.65, 0.1, hue)
        for sign in (-1, 1):
            wheel.handle_oklch_slice_drag(cx - r, cy + sign * r, cx, cy, r)
            assert wheel.native_color_values()[1] == pytest.approx(((1 - sign) / 2, 0, hue))
            wheel.draw_oklch_indicator(None, cx, cy, r)
            pos = positions[-1]
            assert math.hypot(pos.x() - cx, pos.y() - cy) == pytest.approx(target)
        peak, light = max((find_max_oklch_c(i / 1000, hue), i / 1000) for i in range(1, 1000))
        y = cy + math.sqrt(3) * target * (0.5 - light)
        wheel.handle_oklch_slice_drag(cx + 1.5 * r, y, cx, cy, r)
        wheel.draw_oklch_indicator(None, cx, cy, r)
        pos = positions[-1]
        assert math.hypot(pos.x() - cx, pos.y() - cy) == pytest.approx(target, abs=0.2)
        assert wheel._drag_C >= peak - 1e-5
        wheel.end_drag()
