"""Tests for slider gradient visibility gating, multi-stop LAB/OKLab ramps, and Shift fine drag."""

# ruff: noqa: F811  -- parameters request shared pytest fixtures by name.

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QMouseEvent, QWheelEvent

from ui.color_conversions import lab_to_rgb, oklab_to_rgb
from ui.widgets.gradient_slider import GradientSlider

from .test_docked_wheel_sync import app, w  # noqa: F401


def test_lab_and_oklab_sliders_use_multi_stop_perceptual_gradients(w, app):
    for g in ("LAB", "OKLab"):
        w.slider_containers[g].show()
    w.update_slider_gradients(128.0, 128.0, 128.0)

    assert len(w.slider_widgets["L_lab"][0].gradient_colors) == 5
    assert len(w.slider_widgets["a_lab"][0].gradient_colors) == 9
    assert len(w.slider_widgets["b_lab"][0].gradient_colors) == 9
    assert len(w.slider_widgets["L_oklab"][0].gradient_colors) == 5
    assert len(w.slider_widgets["a_oklab"][0].gradient_colors) == 9
    assert len(w.slider_widgets["b_oklab"][0].gradient_colors) == 9

    # Mid-stop (t=0.5) of a_lab / b_lab must closely match perceptual conversion,
    # not muddy linear sRGB averaging of extreme endpoints.
    l_val = float(w.slider_widgets["L_lab"][0].value())
    a_val = float(w.slider_widgets["a_lab"][0].value())
    b_val = float(w.slider_widgets["b_lab"][0].value())
    mid_rgb = dict(w.slider_widgets["a_lab"][0].gradient_colors)[0.5].getRgb()[:3]
    exp = [max(0, min(255, int(round(c)))) for c in lab_to_rgb(l_val, -0.5, b_val)]
    for got, target in zip(mid_rgb, exp):
        assert abs(got - target) <= 3

    L_ok = w.slider_widgets["L_oklab"][0].value() / 100.0
    a_ok = w.slider_widgets["a_oklab"][0].value() / 100.0
    b_ok = w.slider_widgets["b_oklab"][0].value() / 100.0
    mid_ok_rgb = dict(w.slider_widgets["b_oklab"][0].gradient_colors)[0.5].getRgb()[:3]
    exp_ok = [max(0, min(255, int(round(c)))) for c in oklab_to_rgb(L_ok, a_ok, 0.0, snap_gray=False)]
    for got, target in zip(mid_ok_rgb, exp_ok):
        assert abs(got - target) <= 2


def test_hidden_slider_container_skips_gradient_and_flushes_on_show(w, app):
    lab_container = w.slider_containers["LAB"]
    lab_container.hide()
    a_slider = w.slider_widgets["a_lab"][0]
    w.update_slider_gradients(255.0, 0.0, 0.0)
    before = list(a_slider.gradient_colors)
    assert "LAB" in w._dirty_slider_groups()

    w.current_rgb = (0, 255, 0)
    w._current_rgb_float = (0.0, 255.0, 0.0)
    w.update_slider_gradients(0.0, 255.0, 0.0)
    # Still hidden -> skipped, previous stops untouched.
    assert list(a_slider.gradient_colors) == before

    # Revealing container triggers showEvent -> immediate flush.
    w.slider_widgets["L_lab"][0].setValue(80)
    w.slider_widgets["b_lab"][0].setValue(20)
    lab_container.show()
    app.processEvents()
    assert "LAB" not in w._dirty_slider_groups()
    assert list(a_slider.gradient_colors) != before


def test_hue_rainbow_stops_reused_without_reallocation(w):
    for g in ("HSV", "VHSV", "HSL"):
        w.slider_containers[g].show()
    w.update_slider_gradients(255.0, 100.0, 50.0)
    first = w.slider_widgets["H_hsv"][0].gradient_colors
    w.update_slider_gradients(20.0, 100.0, 240.0)
    second = w.slider_widgets["H_hsv"][0].gradient_colors
    assert first is second


def test_gradient_slider_shift_fine_drag_and_wheel_modifiers(app):
    slider = GradientSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 100)
    slider.setValue(50)
    slider.resize(220, 24)
    slider.cfg = {"sliderScrollStep": 5}
    slider.show()
    app.processEvents()

    # Normal wheel step vs Shift+Wheel forced step=1; Ctrl+Wheel ignored.
    def _send_wheel(delta_y: int, mods) -> QWheelEvent:
        ev = QWheelEvent(
            QPointF(100, 12),
            QPointF(100, 12),
            QPoint(0, 0),
            QPoint(0, delta_y),
            Qt.MouseButton.NoButton,
            mods,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        slider.wheelEvent(ev)
        return ev

    ev_ctrl = _send_wheel(120, Qt.KeyboardModifier.ControlModifier)
    assert not ev_ctrl.isAccepted()
    assert slider.value() == 50

    ev_shift = _send_wheel(120, Qt.KeyboardModifier.ShiftModifier)
    assert ev_shift.isAccepted()
    assert slider.value() == 51

    # Shift fine-drag moves at ~0.2x sensitivity with zero jump on engagement.
    slider.setValue(50)
    slider.setSliderDown(True)
    x0 = 110.0
    ev1 = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(x0, 12.0),
        QPointF(x0, 12.0),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ShiftModifier,
    )
    slider.mouseMoveEvent(ev1)
    assert slider.value() == 50

    # Move +100px along a ~200px track -> normal would be +50, fine 0.2x should be ~+10.
    ev2 = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(x0 + 100.0, 12.0),
        QPointF(x0 + 100.0, 12.0),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ShiftModifier,
    )
    slider.mouseMoveEvent(ev2)
    delta = slider.value() - 50
    assert 8 <= delta <= 14
    slider.setSliderDown(False)
    slider.close()
