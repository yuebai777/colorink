"""Check the actual wheel pixels as well as cross-space hue tracking."""

import math

import numpy as np
import pytest
from PyQt6.QtGui import QImage

from ui import color_conversions as cc
from ui.color_model import Color
from ui.sv_lock import convert_hue

from .test_ringless_support import make_wheel, qapp  # noqa: F401


@pytest.mark.parametrize("flipped", [False, True])
def test_rendered_ring_has_no_abrupt_stripes(qapp, flipped):  # noqa: F811
    wheel = make_wheel(480, 480)
    wheel.set_wheel_mode("oklch-slice")
    wheel.cfg["flipColorWheelHorizontally"] = flipped
    wheel.set_oklch(0.7, 0.12, 29)
    wheel.grab()
    # Read the rendered ring without the foreground selection marker.
    image = wheel._cached_ring_img.convertToFormat(QImage.Format.Format_RGBA8888)
    rgb = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8).reshape(
        image.height(), image.width(), 4)[:, :, :3].astype(int)
    cx, cy, _, outer, inner, _ = wheel.get_wheel_geometry()
    y, x = np.ogrid[:image.height(), :image.width()]
    r = np.hypot((x + 0.5) / image.devicePixelRatio() - cx,
                 (y + 0.5) / image.devicePixelRatio() - cy)
    band = (r > inner + 3) & (r < outer - 3)
    for axis in (0, 1):
        jumps = np.abs(rgb - np.roll(rgb, 1, axis=axis))
        assert jumps[band].max() <= 6
    assert rgb[band].max(axis=1).min() >= 254
    assert rgb[band].min(axis=1).max() <= 1


def test_ring_spacing_is_smooth_including_blue_green_and_seam():
    hues = [cc.oklch_ring_hsv_hue(i / 10) for i in range(3600)]
    steps = [(b - a) % 360 for a, b in zip(hues, hues[1:] + hues[:1])]
    assert sum(steps) == pytest.approx(360)
    assert 0 < min(steps) <= max(steps) < 0.33
    assert max(abs(b - a) for a, b in zip(steps, steps[1:] + steps[:1])) < 0.04
    stops = [cc.hsv_ring_oklch_hue(h) for h in range(360)]
    assert stops[240] - stops[220] > 12
    for h in range(0, 360, 60):
        assert stops[h] == pytest.approx(cc.rgb_to_oklch(*cc.hsv_to_rgb(h, 100, 100))[2])


def test_gray_edits_and_lock_follow_the_same_ring_in_both_directions():
    for n in range(720):
        angle = n / 2
        hue = cc.oklch_ring_hsv_hue(angle)
        assert convert_hue(angle, "oklch", "hsv") == pytest.approx(hue)
        back = convert_hue(hue, "hsv", "oklch")
        assert math.remainder(back - angle, 360) == pytest.approx(0)
        neutral = Color.from_hue_edit("hsv", (hue, 0, 50), hue)
        assert math.remainder(neutral.oklch[2] - angle, 360) == pytest.approx(0)
        assert neutral.rgb == (128, 128, 128)
