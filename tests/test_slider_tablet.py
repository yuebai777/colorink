"""Pen drags must work even when no compatibility mouse events arrive."""

import pytest
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QInputDevice, QPointingDevice, QTabletEvent
from PyQt6.QtWidgets import QApplication

from ui.lab_visualizer import LabSlider
from ui.settings.settings_helpers import NonScrollSlider
from ui.widgets.gradient_slider import GradientSlider
from .test_ringless_support import qapp  # noqa: F401


@pytest.fixture
def pen(qapp):
    return QPointingDevice(
        "Test pen", 42, QInputDevice.DeviceType.Stylus, QPointingDevice.PointerType.Pen,
        QInputDevice.Capability.Position | QInputDevice.Capability.Pressure, 1, 3,
    )


def send_pen(widget, pen, kind, x, y, button=Qt.MouseButton.LeftButton):
    pos = QPointF(x, y)
    down = kind != QEvent.Type.TabletRelease
    event = QTabletEvent(
        kind, pen, pos, widget.mapToGlobal(pos), 0.5 if down else 0, 0, 0, 0, 0, 0,
        Qt.KeyboardModifier.NoModifier,
        Qt.MouseButton.NoButton if kind == QEvent.Type.TabletMove else button,
        button if down else Qt.MouseButton.NoButton,
    )
    QApplication.sendEvent(widget, event)
    return event.isAccepted()


@pytest.mark.parametrize("slider_type", [GradientSlider, NonScrollSlider])
def test_pen_drag_tracks_value_and_commits_once(pen, slider_type):
    slider = slider_type(Qt.Orientation.Horizontal)
    slider.setRange(0, 100)
    slider.resize(200, 30)
    signals = []
    slider.sliderPressed.connect(lambda: signals.append("press"))
    slider.valueChanged.connect(lambda v: signals.append(("value", slider.isSliderDown())))
    slider.sliderReleased.connect(lambda: signals.append("release"))

    send_pen(slider, pen, QEvent.Type.TabletPress, 50, 15)
    start = slider.value()
    send_pen(slider, pen, QEvent.Type.TabletMove, 160, 15)
    assert slider.value() >= 75
    assert 15 <= start <= 30
    assert send_pen(slider, pen, QEvent.Type.TabletRelease, 160, 15)
    assert not slider.isSliderDown()
    assert signals == ["press", ("value", True), ("value", True), "release"]


def test_lab_pen_drag_tracks_lightness_and_finishes_once(pen):
    slider = LabSlider()
    slider.resize(24, 200)
    signals = []
    slider.interactionStarted.connect(lambda: signals.append("press"))
    slider.interactionFinished.connect(lambda: signals.append("release"))
    send_pen(slider, pen, QEvent.Type.TabletPress, 12, 160)
    start = slider.L
    send_pen(slider, pen, QEvent.Type.TabletMove, 12, 40)
    assert start < 30 and slider.L > 70
    assert send_pen(slider, pen, QEvent.Type.TabletRelease, 12, 40)
    assert not slider.dragging
    assert signals == ["press", "release"]
