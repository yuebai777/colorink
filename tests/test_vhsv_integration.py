"""Comprehensive integration and unit tests for VHSV (Value-compensated HSV) mode."""

import os
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication

from ui import color_conversions as cc
from ui.color_model import Color, ColorState
from ui.color_wheel import ColorWheel
from ui.window.module_defs import _MODULE_ORDER, _MODULE_DEFS, _MODULE_NAMES


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_module_definitions_include_vhsv():
    assert "vhsv" in _MODULE_ORDER
    assert _MODULE_ORDER == ["hsv", "vhsv", "hls", "rgb", "lch"]
    spec = _MODULE_DEFS["vhsv"]
    assert spec["wheel"] == "vhsv-square"
    assert "VHSV" in spec["sliders"]
    assert _MODULE_NAMES["vhsv"] == "VHSV"


def test_color_wheel_vhsv_mode(qapp):
    wheel = ColorWheel()
    wheel.resize(300, 300)
    wheel.set_wheel_mode("vhsv-square")
    assert wheel.wheel_mode == "vhsv-square"

    wheel.set_vhsv(180.0, 60.0, 70.0)
    assert wheel.h == pytest.approx(180.0)
    assert wheel._vhsv_s == pytest.approx(60.0)
    assert wheel._vhsv_v == pytest.approx(70.0)

    space, vals = wheel.native_color_values()
    assert space == "vhsv"
    assert vals[0] == pytest.approx(180.0)
    assert vals[1] == pytest.approx(60.0)
    assert vals[2] == pytest.approx(70.0)

    # get_color matches vhsv_to_rgb
    expected_rgb = cc.vhsv_to_rgb(180.0, 60.0, 70.0)
    assert wheel.get_color() == (round(expected_rgb[0]), round(expected_rgb[1]), round(expected_rgb[2]))


def test_color_wheel_vhsv_drag(qapp):
    wheel = ColorWheel()
    wheel.resize(300, 300)
    wheel.set_wheel_mode("vhsv-square")

    geom = wheel.get_slice_geometry("vhsv-square")
    cx, cy = geom.center_x, geom.center_y
    half = int(geom.radius / 1.414) - 2

    # Drag to top-right corner of the square (S_vhsv=100, V_vhsv=100)
    pt = QPointF(cx + half, cy - half)
    event = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        pt,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    wheel.mousePressEvent(event)
    assert wheel.dragging == "vhsv-square"
    assert wheel._vhsv_s == pytest.approx(100.0, abs=1.0)
    assert wheel._vhsv_v == pytest.approx(100.0, abs=1.0)


def test_vhsv_sync_source():
    from ui.window.sync_mixin import SyncMixin

    class DummyWindow(SyncMixin):
        def __init__(self):
            self._source_space = "vhsv"
            self._source_values = {"h": 200.0, "s": 50.0, "v": 80.0}

    win = DummyWindow()
    space, vals = win._resolve_sync_source()
    assert space == "rgb"
    expected_r, expected_g, expected_b = cc.vhsv_to_rgb(200.0, 50.0, 80.0)
    assert vals["r"] == pytest.approx(expected_r, abs=1e-3)
    assert vals["g"] == pytest.approx(expected_g, abs=1e-3)
    assert vals["b"] == pytest.approx(expected_b, abs=1e-3)


def test_vhsv_slice_dynamic_hue_variation(qapp):
    """Verify that within a single vhsv-square slice, traditional HSV hue changes dynamically across the slice."""
    wheel = ColorWheel()
    wheel.resize(300, 300)
    wheel.set_wheel_mode("vhsv-square")
    wheel.h = 103.0

    # Point 1: top-right S_vhsv=100, V_vhsv=100 -> traditional HSV hue is 103.0
    wheel.set_vhsv(103.0, 100.0, 100.0)
    r1, g1, b1 = wheel.get_color()
    h_std1, s_std1, v_std1 = cc.rgb_to_hsv(r1, g1, b1)
    assert h_std1 == pytest.approx(103.0, abs=0.5)

    # Point 2: S_vhsv=100, V_vhsv=80 -> traditional HSV hue shifts to ~108.4
    wheel.set_vhsv(103.0, 100.0, 80.0)
    r2, g2, b2 = wheel.get_color()
    h_std2, s_std2, v_std2 = cc.rgb_to_hsv(r2, g2, b2)
    assert h_std2 == pytest.approx(108.4, abs=0.5)

    # Point 3: S_vhsv=100, V_vhsv=50 -> traditional HSV hue shifts to 120.0
    wheel.set_vhsv(103.0, 100.0, 50.0)
    r3, g3, b3 = wheel.get_color()
    h_std3, s_std3, v_std3 = cc.rgb_to_hsv(r3, g3, b3)
    assert h_std3 == pytest.approx(120.0, abs=0.5)

    # Verify that wheel still retains the slice base VHSV hue (103.0)
    space, vals = wheel.native_color_values()
    assert space == "vhsv"
    assert vals[0] == pytest.approx(103.0)


def test_vhsv_slider_gradients_follow_nonlinear_curve():
    """S_vhsv and V_vhsv tracks must use multi-stop sampling to match VHSV's nonlinear curve."""
    from ui.window.color_updates import ColorUpdatesMixin

    class _StubSlider:
        def __init__(self):
            self.stops = None

        def set_gradient(self, stops):
            self.stops = list(stops)

    class _DummyOwner:
        def __init__(self):
            self.slider_widgets = {
                "H_vhsv": (_StubSlider(), None),
                "S_vhsv": (_StubSlider(), None),
                "V_vhsv": (_StubSlider(), None),
            }
            self.color_state = None
            self._dirty = set()

        def _dirty_slider_groups(self):
            return self._dirty

        def _is_slider_group_visible(self, _name):
            return True

    def _interp_stops(stops, t):
        for i in range(len(stops) - 1):
            t0, c0 = stops[i]
            t1, c1 = stops[i + 1]
            if t0 <= t <= t1:
                u = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
                return (
                    c0.red() + (c1.red() - c0.red()) * u,
                    c0.green() + (c1.green() - c0.green()) * u,
                    c0.blue() + (c1.blue() - c0.blue()) * u,
                )
        raise AssertionError(f"t={t} outside stop range")

    cases = [
        (80.0, 199.0, 97.0),
        cc.vhsv_to_rgb(120.0, 60.0, 30.0),
    ]
    for r, g, b in cases:
        owner = _DummyOwner()
        h, s, v = cc.rgb_to_vhsv(r, g, b)
        ColorUpdatesMixin.update_slider_gradients(owner, r, g, b, groups={"VHSV"}, force_hidden=True)

        s_stops = owner.slider_widgets["S_vhsv"][0].stops
        v_stops = owner.slider_widgets["V_vhsv"][0].stops
        assert len(s_stops) == 17
        assert len(v_stops) == 17

        for stops, eval_rgb in (
            (s_stops, lambda t: cc.vhsv_to_rgb(h, t * 100.0, v)),
            (v_stops, lambda t: cc.vhsv_to_rgb(h, s, t * 100.0)),
        ):
            positions = [pos for pos, _ in stops]
            assert positions[0] == pytest.approx(0.0)
            assert positions[-1] == pytest.approx(1.0)
            assert all(a < b for a, b in zip(positions, positions[1:]))
            for pos, qcolor in stops:
                er, eg, eb = eval_rgb(pos)
                assert abs(qcolor.red() - er) <= 1.0
                assert abs(qcolor.green() - eg) <= 1.0
                assert abs(qcolor.blue() - eb) <= 1.0

        # Check key nonlinear/clipping landmarks: S=75% and V=25%.
        exp_s75 = cc.vhsv_to_rgb(h, 75.0, v)
        got_s75 = _interp_stops(s_stops, 0.75)
        for g_c, e_c in zip(got_s75, exp_s75):
            assert abs(g_c - e_c) <= 4.0

        exp_v25 = cc.vhsv_to_rgb(h, s, 25.0)
        got_v25 = _interp_stops(v_stops, 0.25)
        for g_c, e_c in zip(got_v25, exp_v25):
            assert abs(g_c - e_c) <= 4.0

