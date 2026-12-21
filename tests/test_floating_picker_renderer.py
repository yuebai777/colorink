"""Rendering and interaction when the picker spans multiple top-level windows."""
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QEnterEvent
from PyQt6.QtTest import QSignalSpy, QTest

from ui import picker_renderer
from ui.panels import registry
from .test_docked_wheel_sync import app as app, w as w
from .test_picker_decoupling import _FakeSyncThread


def test_renderer_changes_cover_both_float_types_without_committing(w, app, monkeypatch):
    class Device:
        def render(self, width, height, mode, params):
            return bytes(width * height * 4)

    engine = picker_renderer.PickerRenderer()
    monkeypatch.setattr(picker_renderer, "renderer", engine)
    monkeypatch.setattr(picker_renderer, "NativePicker", Device)
    # Only the disc is faster on this simulated device.
    monkeypatch.setattr(picker_renderer, "_auto_threshold", lambda device, family: (
        picker_renderer.Calibration(1, 1e-7) if family == picker_renderer.OKLAB_DISC else None))
    assert w.float_wheel_module("rgb")
    pid = registry.OKLAB_FLOAT_ID
    assert w.float_lab_view(pid=pid)
    app.processEvents()
    wheel = w.wheel_panels["rgb"].wheel
    square = w._floating_lab_pages[pid].lab_square
    square.set_shape("disc")
    sync = _FakeSyncThread()
    monkeypatch.setattr(w, "sync_thread", sync, raising=False)
    history = Mock()
    monkeypatch.setattr(w, "_on_color_settled_for_history", history)
    for n, (mode, paths) in enumerate((
        ("gpu", ("gpu", "gpu")), ("auto", ("cpu", "gpu")), ("cpu", ("cpu", "cpu")),
    )):
        engine.configure(mode)
        engine.wait_ready()
        rgb = (60 + n * 40, 85, 207)
        w._project_color(w.color_state.set_from("rgb", rgb), source="sync")
        before = engine.frames
        wheel.grab()
        square.grab()
        assert engine.frames - before == paths.count("gpu")
        assert (wheel._slice_cost_backend, square._render_backend[0]) == paths
        assert wheel.get_color() == square.get_current_rgb() == rgb
    assert not sync.calls
    history.assert_not_called()


def test_switching_away_from_dragging_wheel_ends_gesture_once(w, app, monkeypatch):
    monkeypatch.setattr("core.photoshop_wintab.capture_wheel_target", lambda: None)
    wheel = w.color_wheel
    finished = QSignalSpy(wheel.interactionFinished)
    QTest.mousePress(wheel, Qt.MouseButton.LeftButton, pos=wheel.rect().center())
    assert wheel.dragging
    w._apply_module("lch")
    app.processEvents()
    assert not wheel.isVisible() and not wheel.dragging
    QTest.mouseRelease(wheel, Qt.MouseButton.LeftButton, pos=wheel.rect().center())
    assert len(finished) == 1


@pytest.mark.parametrize("origin", ["wheel", "floating_wheel", "lab", "floating_lab", "lightness"])
def test_drag_sets_shared_preview_and_history_state_until_release(w, app, monkeypatch, origin):
    monkeypatch.setattr("core.photoshop_wintab.capture_wheel_target", lambda: None)
    assert w.float_wheel_module("rgb")
    assert w.float_lab_view(pid=registry.OKLAB_FLOAT_ID)
    wheel = w.wheel_panels["rgb"].wheel
    if origin in ("lab", "lightness"):
        w.stack.setCurrentIndex(1)
        w.lab_slider_column.show()
    source = {
        "wheel": w.color_wheel,
        "floating_wheel": wheel,
        "lab": w.lab_square,
        "floating_lab": w._floating_lab_pages[registry.OKLAB_FLOAT_ID].lab_square,
        "lightness": w.lab_slider,
    }[origin]
    app.processEvents()
    assert source.isVisible()
    states = QSignalSpy(w.color_session.interactionChanged)
    history = Mock()
    monkeypatch.setattr(w, "_on_local_color_edit_started", history)
    pos = source.rect().center()
    QTest.mousePress(source, Qt.MouseButton.LeftButton, pos=pos)
    assert source.dragging and w.color_session.interacting
    assert w._is_colorink_busy_for_stroke()
    assert wheel.is_active_interaction()
    history.assert_called_once_with()
    QTest.mouseRelease(source, Qt.MouseButton.LeftButton, pos=pos)
    assert not wheel.is_active_interaction()
    assert list(states) == [[True], [False]]


def test_wheel_windows_do_not_warm_unrelated_modes(w, app, monkeypatch):
    monkeypatch.setattr(picker_renderer, "renderer", picker_renderer.PickerRenderer())
    assert w.float_wheel_module("rgb")
    assert w.float_wheel_module("lch")
    app.processEvents()
    for key in ("hsv", "rgb", "lch"):
        wheel = w.wheel_panels[key].wheel
        assert wheel.isVisible()
        wheel.grab()
        queued = []
        monkeypatch.setattr(wheel._prewarm_pool, "submit", lambda req, draw: queued.append(req.mode))
        wheel.schedule_slice_prewarm(0)
        app.processEvents()
        assert not queued
        wheel._invalidate_slice_caches()
        wheel._prewarm_timer.timeout.emit()
        assert queued == [wheel.wheel_mode]
        wheel.hide()
        wheel._prewarm_timer.timeout.emit()
        assert queued == [wheel.wheel_mode]


def test_hiding_float_ends_drag_and_reconciles_next_pick(w, app, monkeypatch):
    assert w.float_wheel_module("rgb")
    window = w.floating_windows()["wheel.rgb"]
    wheel = w.wheel_panels["rgb"].wheel
    app.processEvents()
    sync = _FakeSyncThread()
    monkeypatch.setattr(w, "sync_thread", sync, raising=False)
    history = Mock()
    monkeypatch.setattr(w, "_on_color_settled_for_history", history)
    monkeypatch.setattr("core.photoshop_wintab.capture_wheel_target", lambda: object())
    restore = Mock()
    monkeypatch.setattr("core.photoshop_wintab.release_wheel_target", restore)
    finished = QSignalSpy(wheel.interactionFinished)
    QTest.mousePress(wheel, Qt.MouseButton.LeftButton, pos=wheel.rect().center())
    assert wheel.dragging and not sync.calls
    window.hide()
    assert not wheel.dragging and len(finished) == 1
    assert len(sync.calls) == 1
    history.assert_called_once_with("interaction")
    w.on_external_color_changed(192, 35, 105, 0)
    window.show()
    app.processEvents()
    QTest.mouseRelease(wheel, Qt.MouseButton.LeftButton, pos=wheel.rect().center())
    assert wheel.get_color() == (192, 35, 105)
    assert len(finished) == len(sync.calls) == 1
    restore.assert_not_called()


@pytest.mark.parametrize("control", ["lab_square", "lab_slider"])
@pytest.mark.parametrize("return_to_float", [True, False])
def test_lost_release_on_lab_float_commits_once(w, app, monkeypatch, control, return_to_float):
    pid = registry.OKLAB_FLOAT_ID
    assert w.float_lab_view(pid=pid)
    page = w._floating_lab_pages[pid]
    page.lab_slider.show()
    app.processEvents()
    widget = getattr(page, control)
    sync = _FakeSyncThread()
    monkeypatch.setattr(w, "sync_thread", sync, raising=False)
    monkeypatch.setattr("win32api.GetKeyState", lambda key: -1)
    history = Mock()
    monkeypatch.setattr(w, "_on_color_settled_for_history", history)
    QTest.mousePress(widget, Qt.MouseButton.LeftButton, pos=widget.rect().center())
    assert w.color_session.interacting and not sync.calls
    target = w.floating_windows()[pid] if return_to_float else w
    app.sendEvent(target, QEnterEvent(QPointF(), QPointF(), QPointF()))
    assert widget.dragging and not sync.calls
    monkeypatch.setattr("win32api.GetKeyState", lambda key: 0)
    app.sendEvent(target, QEnterEvent(QPointF(), QPointF(), QPointF()))
    assert not widget.dragging and not w.color_session.interacting
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=widget.rect().center())
    assert len(sync.calls) == 1
    history.assert_called_once_with("interaction")


def test_hidden_lab_float_skips_full_render_and_catches_up(w, app):
    pid = registry.OKLAB_FLOAT_ID
    assert w.float_lab_view(pid=pid)
    window = w.floating_windows()[pid]
    square = w._floating_lab_pages[pid].lab_square
    app.processEvents()
    window.hide()
    w.on_external_color_changed(50, 175, 215, 0)
    w.on_interaction_finished()
    assert not square._prewarm_timer.isActive()
    assert not square._prewarm_inflight
    window.show()
    square.grab()
    assert square.get_current_rgb() == (50, 175, 215)
    assert square._cached_key == square._cache_key() or square._prerender_key == square._cache_key()


@pytest.mark.parametrize("mode", ["lab", "oklab"])
def test_harmony_selection_survives_float_restore_and_settings(w, app, mode):
    w.lab_square.set_render_mode(mode)
    w.lab_square.set_shape("disc")
    pid = registry.lab_panel_id(mode)
    assert w.float_lab_view(pid=pid)
    window = w.floating_windows()[pid]
    square = w._floating_lab_pages[pid].lab_square
    w.on_external_color_changed(45, 140, 192, 0)
    app.processEvents()
    dots = square._harmony_points_ab()
    point = square._disc_ab_to_screen(*dots[1]).toPoint()
    QTest.mouseClick(square, Qt.MouseButton.LeftButton, pos=point)
    assert square._picked_harmony_index == 1
    changes = QSignalSpy(square.colorChanged)
    w._sync_floating_lab_settings()
    window.hide()
    window.show()
    app.processEvents()
    assert square._picked_harmony_index == 1
    assert square._harmony_points_ab() == dots
    assert not changes
    w.on_external_color_changed(36, 26, 212, 0)
    assert square._picked_harmony_index == 0
    assert square.get_current_rgb() == (36, 26, 212)


def test_tinted_oklab_float_and_lightness_sliders_agree(w, app):
    pid = registry.OKLAB_FLOAT_ID
    assert w.float_lab_view(pid=pid)
    page = w._floating_lab_pages[pid]
    page.lab_square.set_oklab(.97, .0019, .0019, block_signals=False)
    w.on_interaction_finished()
    assert page.lab_square.get_current_rgb() == w.color_state.current.rgb
    low, high = page.lab_slider._gamut_min, page.lab_slider._gamut_max
    # Vertical and horizontal controls round independently to 0.1 and 1.
    assert (low, high) == pytest.approx((.9, 99.5))
    assert w._compute_oklab_L_gamut_range() == (1, 99)
