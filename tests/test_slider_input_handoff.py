"""Exercise the real picker with Qt pen and mouse events, without a driver."""

# ruff: noqa: F811  -- parameters request shared pytest fixtures by name.

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QEnterEvent, QMouseEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from ui.lab_visualizer import LabSlider
from ui.panels import registry
from ui.window import layout
from .test_docked_wheel_sync import app, w  # noqa: F401
from .test_float_slider_properties import _scroll
from .test_picker_decoupling import _FakeSyncThread
from .test_slider_tablet import pen, send_pen  # noqa: F401
from .test_ringless_support import qapp  # noqa: F401


@pytest.fixture
def sync(w, monkeypatch):
    thread = _FakeSyncThread()
    thread.software_mode = "udm"
    monkeypatch.setattr(w, "sync_thread", thread, raising=False)
    return thread


@pytest.fixture
def handoff(monkeypatch, w, sync):
    events = []

    class Guard:
        def capture(self):
            events.append("capture")
            return True

        def restore(self):
            events.append(("restore", w.color_session.interacting, len(sync.calls)))
            return True

    monkeypatch.setattr(layout, "focus_guard", Guard())
    return events


@pytest.mark.parametrize("mode", ["udm", "csp", "companion", "sai", "ps", "photocraft"])
def test_window_pen_release_settles_color_before_handoff(w, pen, handoff, sync, mode):
    sync.software_mode = mode
    slider = next(s for s, _ in w.slider_widgets.values() if s.isVisible())
    window = slider.window()
    start = slider.mapTo(window, slider.rect().center())
    end = start + QPoint(slider.width() // 4, 0)
    for kind, pos in [(QEvent.Type.TabletPress, start), (QEvent.Type.TabletMove, end)]:
        send_pen(window.windowHandle(), pen, kind, pos.x(), pos.y())
    assert slider.isSliderDown() and not sync.calls
    send_pen(window.windowHandle(), pen, QEvent.Type.TabletRelease, end.x(), end.y())
    assert not slider.isSliderDown()
    assert handoff == ["capture", ("restore", False, 1)]
    assert sync.calls[0]["rgb"] == w.current_rgb


def _pen_mouse_click(slider, pen, x, y, release_x=None):
    pos = QPointF(x, y)
    left = Qt.MouseButton.LeftButton
    for kind, buttons in [(QEvent.Type.MouseButtonPress, left),
                          (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)]:
        if kind == QEvent.Type.MouseButtonRelease and release_x is not None:
            pos = QPointF(release_x, y)
        event = QMouseEvent(kind, pos, slider.mapToGlobal(pos), left, buttons,
                            Qt.KeyboardModifier.NoModifier, pen)
        QApplication.sendEvent(slider, event)


@pytest.mark.parametrize("lab", [False, True])
def test_pen_mouse_twins_cannot_end_or_restart_drag(w, pen, handoff, sync, lab):
    slider = LabSlider() if lab else w.slider_widgets["R"][0]
    slider.resize(200, 200)
    ends = []
    signal = slider.interactionFinished if lab else slider.sliderReleased
    signal.connect(lambda: ends.append(True))
    send_pen(slider, pen, QEvent.Type.TabletPress, 50, 60)
    _pen_mouse_click(slider, pen, 50, 60)
    assert not ends
    send_pen(slider, pen, QEvent.Type.TabletMove, 120, 90)
    send_pen(slider, pen, QEvent.Type.TabletRelease, 120, 90)
    _pen_mouse_click(slider, pen, 120, 90)
    assert ends == [True]
    assert handoff == ["capture", ("restore", False, 0 if lab else 1)]
    # A physical mouse at the very same point must still work immediately.
    QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(120, 90))
    assert ends == [True, True]


def test_unmarked_mouse_up_does_not_commit_live_pen_drag(w, pen, handoff, sync):
    slider = w.slider_widgets["R"][0]
    slider.resize(200, 30)
    send_pen(slider, pen, QEvent.Type.TabletPress, 30, 15)
    # Some drivers deliver a compatibility click on the primary mouse device.
    QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(30, 15))
    assert slider.isSliderDown() and not sync.calls
    send_pen(slider, pen, QEvent.Type.TabletMove, 180, 15)
    send_pen(slider, pen, QEvent.Type.TabletRelease, 180, 15)
    assert len(sync.calls) == 1 and sync.calls[0]["rgb"][0] > 200
    assert handoff == ["capture", ("restore", False, 1)]


@pytest.mark.parametrize("lab", [False, True])
def test_entering_float_during_pen_drag_ignores_mouse_button_state(w, pen, handoff, sync, monkeypatch, lab):
    assert w.float_lab_view(pid=registry.OKLAB_FLOAT_ID)
    window = w.floating_windows()[registry.OKLAB_FLOAT_ID]
    slider = w._floating_lab_pages[registry.OKLAB_FLOAT_ID].lab_slider if lab else w.slider_widgets["R"][0]
    monkeypatch.setattr("win32api.GetKeyState", lambda key: 0)
    send_pen(slider, pen, QEvent.Type.TabletPress, 8, 15)
    QApplication.sendEvent(window, QEnterEvent(QPointF(), QPointF(), QPointF()))
    assert w.color_session.interacting and not sync.calls
    send_pen(slider, pen, QEvent.Type.TabletRelease, 8, 15)
    assert handoff == ["capture", ("restore", False, 1)]


def test_mouse_fallback_can_release_at_previous_pen_position(w, pen, handoff, sync):
    slider = w.slider_widgets["R"][0]
    slider.resize(200, 30)
    send_pen(slider, pen, QEvent.Type.TabletPress, 40, 15)
    send_pen(slider, pen, QEvent.Type.TabletRelease, 40, 15)
    # A separate mouse-only gesture starts elsewhere and ends at the old tip.
    _pen_mouse_click(slider, pen, 160, 15, release_x=40)
    assert not slider.isSliderDown() and not w.color_session.interacting
    assert len(sync.calls) == 2
    assert handoff == ["capture", ("restore", False, 1)]


def test_rapid_pen_drags_releasing_outside_retire_each_handoff(w, pen, handoff, sync):
    slider = next(s for s, _ in w.slider_widgets.values() if s.isVisible())
    window = slider.window()
    start = slider.mapTo(window, slider.rect().center())
    for i, end in enumerate([-10, window.width() + 10, -10], 1):
        send_pen(window.windowHandle(), pen, QEvent.Type.TabletPress, start.x(), start.y())
        send_pen(window.windowHandle(), pen, QEvent.Type.TabletMove, end, start.y())
        send_pen(window.windowHandle(), pen, QEvent.Type.TabletRelease, end, start.y())
        assert not slider.isSliderDown() and not w.color_session.interacting
        assert len(sync.calls) == i
        assert handoff[-2:] == ["capture", ("restore", False, i)]
    assert len(handoff) == 6


@pytest.mark.parametrize("source", ["wheel", "stepper", "mouse"])
def test_mouse_adjustment_commits_once_without_pen_handoff(w, handoff, sync, source):
    slider, label = w.slider_widgets["R"]
    slider.setValue(100)
    sync.calls.clear()
    if source == "wheel":
        _scroll(slider)
    elif source == "stepper":
        label._step(True)
    else:
        QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=slider.rect().center())
    assert not handoff
    assert not w.color_session.interacting
    assert len(sync.calls) == 1
    assert sync.calls[0]["rgb"] == w.current_rgb
