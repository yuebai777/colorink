"""Real wheel/slider gestures across picker, docked and floating pages."""

# ruff: noqa: F811  -- parameters request shared pytest fixtures by name.

import math
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QEnterEvent
from PyQt6.QtTest import QSignalSpy, QTest

from core import photoshop_wintab as wintab
from ui.color_conversions import (
    OklchPosition,
    find_max_oklch_c,
    is_in_gamut,
    oklch_ring_hsv_hue,
    oklch_to_rgb,
)
from ui.color_wheel import ColorWheel
from ui.color_wheel_geometry import oklch_slice
from ui.panels import rearrange

from .test_docked_wheel_sync import app, w  # noqa: F401
from .test_picker_decoupling import _FakeSyncThread, _scaled_hsv


def _ring_point(wheel, hue):
    cx, cy, _, outer, inner, _ = wheel.get_wheel_geometry()
    if wheel.wheel_mode == 'oklch-slice':
        hue = oklch_ring_hsv_hue(hue)
    angle = math.radians(150 - hue if wheel.cfg.get('flipColorWheelHorizontally') else hue + 30)
    radius = (outer + inner) / 2
    return QPoint(round(cx + radius * math.cos(angle)), round(cy - radius * math.sin(angle)))


def _peak(hue):
    return max(oklch_slice(100, 90, hue).boundary)


def _assert_green_position(color, locked=True):
    light, chroma, hue = color.oklch
    assert light == pytest.approx(0.78)
    assert chroma == pytest.approx(min(0.23, find_max_oklch_c(light, hue)), abs=0.003)


def _green(w):
    w._project_color(w.color_state.set_from('oklch', (0.78, 0.23, 145)), source='picker')


@pytest.mark.parametrize('flip', [False, True])
def test_five_wheels_share_identical_ring_pixels_with_yellow_at_top(app, flip):
    rings = []
    for mode in ("hsv-square", "vhsv-square", "hls-triangle", "rgb-slice", "oklch-slice"):
        wheel = ColorWheel()
        wheel.resize(480, 480)
        wheel.cfg["flipColorWheelHorizontally"] = flip
        wheel.set_wheel_mode(mode)
        wheel.set_oklch(0.7, 0.1, 80)
        wheel.grab()
        ring = wheel._cached_ring_img
        cx, cy, _, outer, inner, _ = wheel.get_wheel_geometry()
        top = QPoint(round(cx), round(cy - (outer + inner) / 2))
        pixel = ring.pixelColor(top * ring.devicePixelRatio())
        assert pixel.getRgb()[:3] == pytest.approx((255, 255, 0), abs=3), mode
        rings.append(ring)
    assert all(ring == rings[0] for ring in rings[1:])


@pytest.mark.parametrize("flip", [False, True])
def test_oklch_ring_pick_and_marker_agree_before_and_after_release(app, flip):
    wheel = ColorWheel()
    wheel.resize(480, 480)
    wheel.cfg["flipColorWheelHorizontally"] = flip
    wheel.set_wheel_mode("oklch-slice")
    wheel.set_oklch(0.7, 0.1, 80)
    cx, cy, _, outer, inner, _ = wheel.get_wheel_geometry()
    radius = (outer + inner) / 2
    for ring_h, native_h in [(60, 109.77), (0, 29.23), (120, 142.50), (180, 194.77),
                             (240, 264.05), (300, 328.36), (330, 0.29)]:
        angle = math.radians(150 - ring_h if flip else ring_h + 30)
        x, y = cx + radius * math.cos(angle), cy - radius * math.sin(angle)
        wheel.dragging = "hue"
        wheel.handle_hue_drag(x, y, cx, cy)
        assert wheel.native_color_values()[1][2] == pytest.approx(native_h, abs=0.02)
        for released in (False, True):
            if released:
                wheel.end_drag()
            painter = Mock()
            wheel.draw_hue_indicator(painter, cx, cy, inner, outer)
            pos = painter.drawEllipse.call_args.args[0]
            assert (pos.x(), pos.y()) == pytest.approx((x, y), abs=1e-6)


@pytest.mark.parametrize('host', ['primary', 'docked', 'floating'])
def test_hue_drag_projects_one_mapped_color_to_every_view(w, app, host):
    if host == 'primary':
        w._apply_module('lch')
        assert w.picker_drop.apply_panel_drop(('wheel.hsv',), rearrange.RIGHT)
    elif host == 'floating':
        assert w.float_wheel_module('lch')
    else:
        assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.RIGHT)
    app.processEvents()
    wheel = w.wheel_panels['lch'].wheel
    hsv = w.wheel_panels['hsv'].wheel
    assert wheel.isVisible() and hsv.isVisible()
    changes = QSignalSpy(wheel.colorChanged)
    _green(w)
    for enabled in (False, True):
        if enabled:
            w.toggle_sv_lock()
        QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=_ring_point(wheel, 255))
        color = w.color_state.current
        _assert_green_position(color, enabled)
        assert tuple(w.slider_widgets[k + '_hsv'][0].value() for k in 'HSV') == tuple(map(round, color.hsv))
        assert wheel.get_color() == hsv.get_color() == color.rgb == tuple(changes[-1])
        assert wheel.native_color_values()[1] == color.oklch
        assert w.preview_box.fg_color.getRgb()[:3] == color.rgb
        _green(w)
    if host == 'floating':
        assert w.dock_panel('wheel.lch')


def test_ringless_wintab_release_only_for_a_real_slice_edit(app, monkeypatch):
    from .test_ringless_support import canonical_layout, make_wheel

    wheel = make_wheel(400, 400, canonical_layout())
    sg = wheel.get_slice_geometry()
    target = wintab._Target(11, 222, 33)
    monkeypatch.setattr(wintab, 'capture_wheel_target', lambda: target)
    release = Mock()
    monkeypatch.setattr(wintab, 'release_wheel_target', release)
    QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=QPoint(3, 3))
    release.assert_not_called()
    QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=QPoint(round(sg.center_x), round(sg.center_y)))
    release.assert_called_once_with(target)


def test_each_wheel_queues_one_wintab_check_after_commit(w, app, monkeypatch):
    assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.RIGHT)
    assert w.float_wheel_module('hls')
    app.processEvents()
    target = wintab._Target(11, 222, 33)
    monkeypatch.setattr(wintab, '_pending', None)
    monkeypatch.setattr(wintab, '_foreground', lambda: target)
    monkeypatch.setattr(wintab, '_resolve_process_exe', lambda pid: 'sai2.exe')
    monkeypatch.setattr(wintab, '_enabled', lambda: True)
    events = []
    monkeypatch.setattr(wintab, '_restore', lambda window, deadline: events.append(('restore', window)))
    wheels = [w.color_wheel, w.wheel_panels['lch'].wheel, w.wheel_panels['hls'].wheel]
    for wheel in wheels:
        assert wheel.isVisible()
        wheel.interactionFinished.connect(lambda source=wheel: events.append(('commit', source)))
    left = Qt.MouseButton.LeftButton
    for wheel in wheels:
        events.clear()
        QTest.mouseClick(wheel, left, pos=_ring_point(wheel, 155))
        assert events == [('commit', wheel)]
        app.processEvents()
        assert events == [('commit', wheel), ('restore', target)]
    # A second wheel takes over before the queued callback runs. Cancelling
    # its drag must leave neither wheel with a pending driver call.
    events.clear()
    QTest.mouseClick(wheels[0], left, pos=_ring_point(wheels[0], 35))
    QTest.mousePress(wheels[2], left, pos=_ring_point(wheels[2], 75))
    wheels[2].mouseReleaseEvent(None)
    QTest.mouseRelease(wheels[2], left, pos=_ring_point(wheels[2], 75))
    app.processEvents()
    assert events == [('commit', wheels[0]), ('commit', wheels[2])]
    assert w.dock_panel('wheel.hls')


def test_hue_gestures_keep_absolute_lc_and_cross_gesture_lock_anchor(w):
    assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.RIGHT)
    wheel = w.wheel_panels['lch'].wheel
    for locked in (False, True):
        _green(w)
        if locked:
            w.toggle_sv_lock()
        green, blue = (_ring_point(wheel, h) for h in (145, 255))
        # Within a single drag, sweeping through narrow-gamut blue and back to
        # green restores full (L, C) both unlocked and locked.
        QTest.mousePress(wheel, Qt.MouseButton.LeftButton, pos=blue)
        _assert_green_position(w.color_state.current, locked)
        QTest.mouseMove(wheel, green)
        QTest.mouseRelease(wheel, Qt.MouseButton.LeftButton, pos=green)
        restored = w.color_state.current.oklch
        assert restored[:2] == pytest.approx((0.78, 0.23), abs=0.006)
        # Releasing on blue commits clamped blue chroma; returning on a new
        # click keeps that chroma when unlocked, or restores anchor when locked.
        QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=blue)
        blue_c = w.color_state.current.oklch[1]
        _assert_green_position(w.color_state.current, locked)
        QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=green)
        expected_after_blue = 0.23 if locked else blue_c
        assert w.color_state.current.oklch[:2] == pytest.approx((0.78, expected_after_blue), abs=0.006)
        hsv = w.color_wheel
        QTest.mouseClick(hsv, Qt.MouseButton.LeftButton, pos=_ring_point(hsv, 214))
        light, chroma, _ = w.color_state.current.oklch
        QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=green)
        expected = 0.23 if locked else min(chroma, find_max_oklch_c(light, restored[2]))
        assert w.color_state.current.oklch[1] == pytest.approx(expected, abs=0.003)


@pytest.mark.parametrize("light, chroma", [(0.66, 0.08), (0.78, 0.23), (0.69, 0.10), (0.99, 0.005)])
def test_oklch_hue_changes_keep_absolute_l_and_c_across_unlocked_gestures(w, light, chroma):
    assert w.picker_drop.apply_panel_drop(("wheel.lch",), rearrange.RIGHT)
    wheel = w.wheel_panels["lch"].wheel
    init_c = min(chroma, find_max_oklch_c(light, 145))
    init = (light, init_c, 145)
    w._project_color(w.color_state.set_from("oklch", init), source="picker")
    l_slider = w.slider_widgets["L_oklch"][0]
    c_slider, label = w.slider_widgets["C_oklch"]
    h_slider = w.slider_widgets["h_oklch"][0]

    def check(target_c):
        l_now, c_now, hue = w.color_state.current.oklch
        expected_c = min(target_c, find_max_oklch_c(light, hue))
        assert l_now == pytest.approx(light)
        assert c_now == pytest.approx(expected_c, abs=1e-4)
        assert l_slider.value_anchor_x(width=480) == l_slider.value_anchor_x(light, width=480)
        frac = expected_c / find_max_oklch_c(light, hue) if find_max_oklch_c(light, hue) > 0 else 0.0
        assert c_slider.value_anchor_x(width=480) == c_slider.value_anchor_x(round(frac, 3), width=480)
        assert label.text() == f"{c_now:.3f}"

    check(init_c)
    h_slider.setSliderDown(True)
    for hue in (255, 190, 90, 300, 145):
        h_slider.setValue(hue)
        check(init_c)
    h_slider.setSliderDown(False)
    check(init_c)
    assert w.color_state.current.oklch == pytest.approx(init, abs=1e-4)
    # Single ring drag across blue and back to green also preserves init_c.
    QTest.mousePress(wheel, Qt.MouseButton.LeftButton, pos=_ring_point(wheel, 255))
    check(init_c)
    QTest.mouseMove(wheel, _ring_point(wheel, 145))
    QTest.mouseRelease(wheel, Qt.MouseButton.LeftButton, pos=_ring_point(wheel, 145))
    check(init_c)


@pytest.mark.parametrize("hue", [0, 109.77, 264.07, 264.15, 264.205, 359.99])
def test_relative_position_uses_only_the_current_lightness_row(hue):
    for fraction in (0.25, 0.93, 0.98, 0.9999, 1):
        for light in (0, 0.05, 0.45, 0.78, 0.998, 1):
            pos = OklchPosition(light, fraction)
            values = pos.at_hue(hue)
            assert is_in_gamut(*oklch_to_rgb(*values), epsilon=1e-6)
            assert values[0] == light
            assert values[1] == pytest.approx(fraction * find_max_oklch_c(light, hue))
            expected = fraction if 0 < light < 1 else 0
            assert OklchPosition.from_values(*values).fraction == pytest.approx(expected)


def test_chroma_track_and_readout_switch_without_changing_color(w):
    hue = 109.77
    chroma, light = _peak(hue)
    w._project_color(w.color_state.set_from("oklch", (light, chroma, hue)), source="picker")
    w._update_oklch_slider_gradients()
    slider, label = w.slider_widgets["C_oklch"]
    assert slider.value() == slider.maximum()
    assert slider.gradient_colors[-1][0] == 1
    assert slider._gamut_max is None
    assert w._compute_oklch_L_gamut_range() == (round(light * 100),) * 2
    slider.setValue(slider.maximum() // 2)
    color = w.color_state.current
    assert color.oklch == pytest.approx((light, chroma / 2, hue))
    # Toggling Sun lock no longer changes the C slider track scale or thumb.
    for _ in (True, False):
        w.toggle_sv_lock()
        assert w.color_state.current == color
        assert label.text() == f"{chroma / 2:.3f}"
        assert slider.value() == slider.maximum() // 2
        assert slider._gamut_max is None
    # Switching the dedicated OKLCh workspace option flips between full
    # absolute range (with gray out-of-gamut overlay) and clipped track.
    for clipped in (False, True):
        w.workspace_set_option("oklchChromaClipGamut", clipped)
        assert w.color_state.current == color
        assert label.text() == f"{chroma / 2:.3f}"
        if clipped:
            assert slider.value() == slider.maximum() // 2
            assert slider._gamut_max is None
            assert slider.gradient_colors[-1][0] == 1
        else:
            assert slider.value() == round(chroma * 500)
            assert slider._gamut_max == round(chroma * 1000)
            assert slider.gradient_colors[-1][0] < 1


def test_unclipped_chroma_tracks_l_oklch_drag_without_sticking_in_gamut_mask(w):
    _green(w)
    w.workspace_set_option("oklchChromaClipGamut", False)
    l_slider = w.slider_widgets["L_oklch"][0]
    c_slider, c_label = w.slider_widgets["C_oklch"]
    assert c_slider.value() == 230
    l_slider.setSliderDown(True)
    l_slider.setValue(20)
    clamped_c = w.color_state.current.oklch[1]
    assert clamped_c < 0.10
    assert c_slider.value() == round(clamped_c * 1000)
    assert c_label.text() == f"{clamped_c:.3f}"
    # Sweeping back up within the same drag restores target chroma 0.23.
    l_slider.setValue(78)
    assert w.color_state.current.oklch[1] == pytest.approx(0.23, abs=0.002)
    assert c_slider.value() == 230
    # Releasing at L=20 settles cleanly at the real in-gamut chroma.
    l_slider.setValue(20)
    l_slider.setSliderDown(False)
    assert c_slider.value() == round(w.color_state.current.oklch[1] * 1000)
    assert c_label.text() == f"{w.color_state.current.oklch[1]:.3f}"


def test_outer_ring_wheel_scroll_preserves_sv_lock_anchor(w):
    from PyQt6.QtGui import QWheelEvent

    _green(w)
    w.toggle_sv_lock()
    anchor_before = w.sv_lock.anchor
    wheel = w.color_wheel
    wheel.resize(320, 320)
    cx, cy, _, outer, inner, _ = wheel.get_wheel_geometry()
    pt = QPointF(cx + (outer + inner) / 2.0, cy)
    for _ in range(25):
        ev = QWheelEvent(
            pt, pt, pt.toPoint(), QPoint(0, 120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
        wheel.wheelEvent(ev)
    assert w.sv_lock.anchor == pytest.approx(anchor_before)


def test_relative_chroma_click_and_theme_refresh_keep_absolute_readout(w, app):
    _green(w)
    slider, label = w.slider_widgets["C_oklch"]
    slider.resize(380, slider.height())
    x = round(slider.value_anchor_x(0.37))
    QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(x, slider.height() // 2))
    light, chroma, hue = w.color_state.current.oklch
    assert chroma / find_max_oklch_c(light, hue) == pytest.approx(0.37, abs=0.01)
    assert label.text() == f"{chroma:.3f}"
    w.apply_theme(is_resize_event=True)
    app.processEvents()
    assert label.text() == f"{chroma:.3f}"
    label._step(True)
    assert w.color_state.current.oklch[1] == pytest.approx(chroma + 0.001, abs=0.0002)


def test_hue_preview_matches_oklch_lock_and_tracks_cielab_lock(w):
    _green(w)
    slider = w.slider_widgets["h_oklch"][0]
    w._update_oklch_slider_gradients()

    def sample():
        return dict(slider.gradient_colors)[2 / 3].getRgb()[:3]

    preview = sample()
    # Unlocked OKLCh and OKLCh Sun lock share the exact same (L, C) preview.
    w.toggle_sv_lock()
    assert sample() == w.sv_lock.apply_hue(240, "oklch").rgb
    assert sample() == preview
    # Switching Sun lock to CIELAB updates the h_oklch preview to CIELAB lock.
    w.workspace_set_option("svLockSpace", "lch")
    assert sample() == w.sv_lock.apply_hue(240, "oklch").rgb
    assert sample() != preview
    w.workspace_set_option("svLockSpace", "oklch")
    w.toggle_sv_lock()
    assert sample() == preview
    slider.setValue(240)
    assert w.current_rgb == preview


def test_oklch_hue_slider_uses_one_anchor_per_drag(w):
    _green(w)
    slider = w.slider_widgets['h_oklch'][0]
    slider.setSliderDown(True)
    slider.setValue(255)
    _assert_green_position(w.color_state.current, False)
    blue_c = w.color_state.current.oklch[1]
    slider.setValue(145)
    assert w.color_state.current.oklch[1] == pytest.approx(0.23)
    slider.setValue(255)
    slider.setSliderDown(False)
    _assert_green_position(w.color_state.current, False)
    # After releasing on blue without Sun lock, a new edit keeps blue's C.
    slider.setValue(145)
    assert w.color_state.current.oklch[:2] == pytest.approx((0.78, blue_c), abs=0.002)


def test_gray_hue_edit_updates_both_rings_and_survives_release(w):
    assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.RIGHT)
    wheel = w.wheel_panels['lch'].wheel
    _green(w)
    w._project_color(w.color_state.set_from('rgb', (128, 128, 128)), source='picker')
    for locked in (False, True):
        if locked:
            w.toggle_sv_lock()
        QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=_ring_point(wheel, 255))
        assert w.current_rgb == (128, 128, 128)
        assert w.color_state.current.oklch[2] == pytest.approx(255, abs=0.5)
        assert w.color_wheel.h == pytest.approx(224.65, abs=1)
        assert w.color_state._hue_hsv == pytest.approx(w.color_wheel.h)
        w.slider_widgets['H_hsv'][0].setValue(120)
        assert wheel.native_color_values()[1][2] == pytest.approx(142.5, abs=0.1)


@pytest.mark.parametrize("key", ["hls", "rgb", "lch"])
def test_inner_gray_keeps_both_hues_until_an_explicit_hue_edit(w, key):
    assert w.picker_drop.apply_panel_drop(("wheel.lch",), rearrange.RIGHT)
    if key != "lch":
        assert w.picker_drop.apply_panel_drop((f"wheel.{key}",), rearrange.BOTTOM)
    wheel = w.wheel_panels[key].wheel
    lch = w.wheel_panels["lch"].wheel
    for locked in (False, True):
        _green(w)
        hsv_h = w.color_state.current.hsv[0]
        if locked:
            w.toggle_sv_lock()
        cx, cy, _, _, _, radius = wheel.get_wheel_geometry()
        pos = QPoint(round(cx - 0.62 * radius), round(cy))
        QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=pos)
        gray = w.current_rgb
        assert len(set(gray)) == 1
        assert lch.native_color_values()[1][2] == pytest.approx(145)
        assert w.color_wheel.h == pytest.approx(hsv_h)
        QTest.mouseClick(lch, Qt.MouseButton.LeftButton, pos=_ring_point(lch, 255))
        assert w.current_rgb == gray
        assert lch.native_color_values()[1][2] == pytest.approx(255, abs=0.5)
        w.slider_widgets["h_oklch"][0].setValue(130)
        assert w.current_rgb == gray
        assert w.color_state.current.oklch[2] == 130


def test_oklch_gray_round_trips_half_steps_without_tint_or_brightness_change():
    from ui.color_model import Color

    for step in range(255):
        value = step + 0.5
        gray = Color.from_rgb(value, value, value)
        edited = Color.from_hue_edit("oklch", (*gray.oklch[:2], 255), 255)
        assert edited.rgb == gray.rgb


def test_companion_release_uses_unrounded_color_even_with_cross_space_lock(w, monkeypatch):
    assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.RIGHT)
    _green(w)
    w.toggle_sv_lock()
    sync = _FakeSyncThread()
    monkeypatch.setattr(w, 'sync_thread', sync, raising=False)
    wheel = w.color_wheel
    QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=_ring_point(wheel, 210))
    color = w.color_state.current
    assert len(sync.calls) == 1
    assert sync.calls[0]['hsv_u32'] == _scaled_hsv(*color.hsv)
    assert wheel.get_color() == color.rgb
    assert wheel.h == pytest.approx(color.hsv[0])


def test_external_pick_replaces_lock_target_but_sync_echo_does_not(w):
    _green(w)
    w.toggle_sv_lock()
    w.slider_widgets['h_oklch'][0].setValue(255)
    r, g, b = w.current_rgb
    w.on_external_color_changed(r - 1, g, b, 0)
    assert w.sv_lock.anchor[1:] == pytest.approx((0.78, 0.23))
    w.on_external_color_changed(120, 60, 54, 0)
    picked = w.color_state.current
    assert w.sv_lock.anchor[1:] == pytest.approx(picked.oklch[:2])
    w.slider_widgets['h_oklch'][0].setValue(145)
    assert w.color_state.current.oklch[:2] == pytest.approx(picked.oklch[:2])


@pytest.mark.parametrize('lock', ['oklch', 'lch'])
@pytest.mark.parametrize('rgb', [(0, 0, 1), (1, 1, 1)])
def test_one_step_out_of_black_is_a_real_pick_for_lightness_lock(w, lock, rgb):
    w.on_external_color_changed(0, 0, 0, 0)
    w.sv_lock.set_space(lock)
    w.toggle_sv_lock()
    w.on_external_color_changed(*rgb, 0)
    picked = w.color_state.current.to('oklch' if lock == 'oklch' else 'lab')
    w.slider_widgets['S_hsv'][0].setValue(60)
    adjusted = w.color_state.current.to('oklch' if lock == 'oklch' else 'lab')
    assert adjusted[0] == pytest.approx(picked[0])
    if lock == 'lch' and rgb == (0, 0, 1):
        assert math.atan2(adjusted[2], adjusted[1]) == pytest.approx(math.atan2(picked[2], picked[1]))


def test_companion_black_keeps_hue_and_saturation_when_changing_hue(w, monkeypatch):
    assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.RIGHT)
    sync = _FakeSyncThread()
    sync.companion_hsv = (120.0, 71.25, 0.0)
    monkeypatch.setattr(w, 'sync_thread', sync, raising=False)
    w.on_external_color_changed(0, 0, 0, 0)
    assert w._get_hsv_u32_for_sync(0) == _scaled_hsv(120, 71.25, 0)
    assert w.wheel_panels['lch'].wheel.native_color_values()[1][2] == pytest.approx(142.5, abs=0.1)
    w.slider_widgets['H_hsv'][0].setValue(220)
    assert w.color_state.current.hsv == pytest.approx((220, 71.25, 0))
    assert sync.calls[-1]['hsv_u32'] == _scaled_hsv(220, 71.25, 0)


def test_companion_black_reaches_vhsv_and_new_pick_replaces_it(w, monkeypatch):
    w._apply_module('vhsv')
    sync = _FakeSyncThread()
    sync.companion_hsv = (120, 71.25, 0)
    monkeypatch.setattr(w, 'sync_thread', sync, raising=False)
    w.on_external_color_changed(0, 0, 0, 0)
    assert w.color_wheel.native_color_values() == ('vhsv', (120, 71.25, 0))
    sync.companion_hsv = None
    w.on_external_color_changed(64, 64, 64, 0)
    assert w.color_wheel.native_color_values()[1] == pytest.approx((120, 0, 25.09804))
    assert not sync.calls


def test_companion_does_not_read_an_unrelated_visible_wheel(w, monkeypatch):
    _green(w)
    color = w.color_state.current
    sync = _FakeSyncThread()
    monkeypatch.setattr(w, 'sync_thread', sync, raising=False)
    w.color_wheel.set_hsv(30, 40, 50)
    w._push_color_to_sync(*color.rgb, 'wheel', None)
    assert sync.calls[-1]['hsv_u32'] == _scaled_hsv(*color.hsv)


def test_missed_mouse_release_ends_hue_drag_and_commits_once(w, monkeypatch):
    _green(w)
    sync = _FakeSyncThread()
    monkeypatch.setattr(w, 'sync_thread', sync, raising=False)
    monkeypatch.setattr('win32api.GetKeyState', lambda key: 0)
    slider = w.slider_widgets['h_oklch'][0]
    slider.setSliderDown(True)
    slider.setValue(255)
    blue_c = w.color_state.current.oklch[1]
    w.enterEvent(QEnterEvent(QPointF(), QPointF(), QPointF()))
    assert not slider.isSliderDown()
    assert w._slider_hue_position is None
    assert len(sync.calls) == 1
    slider.setValue(145)
    assert w.color_state.current.oklch[:2] == pytest.approx((0.78, blue_c), abs=0.002)
    sync.calls.clear()
    QTest.mousePress(w.color_wheel, Qt.MouseButton.LeftButton, pos=_ring_point(w.color_wheel, 210))
    w.enterEvent(QEnterEvent(QPointF(), QPointF(), QPointF()))
    assert not w.color_wheel.dragging
    QTest.mouseRelease(w.color_wheel, Qt.MouseButton.LeftButton, pos=_ring_point(w.color_wheel, 210))
    assert len(sync.calls) == 1


def test_sync_during_drag_reconciles_source_on_release(w):
    assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.RIGHT)
    wheel = w.wheel_panels['lch'].wheel
    _green(w)
    blue = _ring_point(wheel, 255)
    QTest.mousePress(wheel, Qt.MouseButton.LeftButton, pos=blue)
    w.on_external_color_changed(120, 60, 54, 0)
    assert wheel.native_color_values()[1][2] == pytest.approx(255, abs=0.5)
    QTest.mouseRelease(wheel, Qt.MouseButton.LeftButton, pos=blue)
    assert wheel.get_color() == w.color_wheel.get_color() == (120, 60, 54)
    assert wheel.native_color_values()[1] == w.color_state.current.oklch


def test_cross_space_hue_slider_settles_to_actual_angle(w):
    _green(w)
    w.toggle_sv_lock()
    slider = w.slider_widgets['H_hsv'][0]
    slider.setSliderDown(True)
    slider.setValue(210)
    assert slider.value() == 210
    slider.setSliderDown(False)
    assert slider.value() == round(w.color_state.current.hsv[0])


@pytest.mark.parametrize('channel', ['H_hsv', 'H_vhsv', 'H_hsl', 'h_oklch'])
def test_releasing_hue_at_360_keeps_the_selected_end_of_the_track(w, channel):
    _green(w)
    slider = w.slider_widgets[channel][0]
    slider.setSliderDown(True)
    slider.setValue(360)
    slider.setSliderDown(False)
    assert slider.value() == 360
    w.on_external_color_changed(*w.current_rgb, 0)
    w._project_color(w.color_state.current, source="slot_change")
    assert slider.value() == 360


@pytest.mark.parametrize('mode, light', [
    ('hls', 100), ('hls', 0), ('lch', 0), ('rgb', 0), ('hsv', 0), ('vhsv', 0),
])
@pytest.mark.parametrize('lock', [None, 'oklch', 'lch'])
def test_ring_keeps_endpoint_saturation(w, mode, light, lock):
    w._apply_module(mode)
    w._project_color(w.color_state.set_from('hls', (120, light, 46)), source='picker')
    if lock:
        w.sv_lock.set_space(lock)
        w.toggle_sv_lock()
    wheel = w.color_wheel
    QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=_ring_point(wheel, 210))
    assert w.slider_widgets['S_hsl'][0].value() == 46
    color = w.color_state.current
    assert (color.oklch[2] if mode == 'lch' else color.hsv[0]) == pytest.approx(210, abs=1)
    assert w.current_rgb == ((255, 255, 255) if light else (0, 0, 0))


@pytest.mark.parametrize('space, coords, target', [
    ('lab', (52.45, 12.1, -7.48), 18),
    ('oklab', (0.5245, 0.031, -0.0748), 5),
])
def test_lab_axis_edit_does_not_round_the_other_axes(w, space, coords, target):
    w._project_color(w.color_state.set_from(space, coords), source='picker')
    w.slider_widgets['a_' + space][0].setValue(target)
    light, _, b = w.color_state.current.to(space)
    assert (light, b) == pytest.approx((coords[0], coords[2]))


@pytest.mark.parametrize('lock', ['oklch', 'lch'])
def test_locked_chroma_at_black_settles_at_available_chroma(w, lock):
    w.on_external_color_changed(0, 0, 0, 0)
    w.sv_lock.set_space(lock)
    w.toggle_sv_lock()
    slider, label = w.slider_widgets['C_oklch']
    slider.setSliderDown(True)
    slider.setValue(100)
    slider.setSliderDown(False)
    assert w.current_rgb == (0, 0, 0)
    assert slider.value() == 0
    assert label.text() == '0.000'


def test_unreachable_locked_saturation_settles_to_the_wheel(w):
    w._apply_module('vhsv')
    w.on_external_color_changed(30, 50, 40, 0)
    w.toggle_sv_lock()
    slider = w.slider_widgets['S_vhsv'][0]
    slider.setSliderDown(True)
    slider.setValue(100)
    assert slider.value() == 100
    slider.setSliderDown(False)
    assert slider.value() == round(w.color_wheel.native_color_values()[1][1]) < 100


def test_vhsv_ring_keeps_native_hue_when_hsv_clips(w):
    assert w.picker_drop.apply_panel_drop(('wheel.vhsv',), rearrange.RIGHT)
    wheel = w.wheel_panels['vhsv'].wheel
    w._project_color(w.color_state.set_from("vhsv", (35, 100, 50)), source="picker")
    pos = _ring_point(wheel, 103)
    QTest.mousePress(wheel, Qt.MouseButton.LeftButton, pos=pos)
    assert wheel.native_color_values()[1][0] == pytest.approx(103, abs=0.5)
    assert w.color_state.current.hsv[0] == pytest.approx(120)
    QTest.mouseRelease(wheel, Qt.MouseButton.LeftButton, pos=pos)
    slider = w.slider_widgets["H_vhsv"][0]
    slider.setSliderDown(True)
    slider.setValue(104)
    slider.setSliderDown(False)
    assert slider.value() == 104
    assert w.slider_widgets["H_hsv"][0].value() == 120


@pytest.mark.parametrize("key", ["lch", "hls", "rgb"])
def test_inner_edit_replaces_locked_color_and_reports_the_same_rgb(w, key):
    assert w.picker_drop.apply_panel_drop((f"wheel.{key}",), rearrange.RIGHT)
    wheel = w.wheel_panels[key].wheel
    _green(w)
    w.toggle_sv_lock()
    before = w.sv_lock.anchor
    changes = QSignalSpy(wheel.colorChanged)
    cx, cy, *_ = wheel.get_wheel_geometry()
    for dx in (0, -9, -18):
        pos = QPoint(round(cx) + dx, round(cy))
        QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=pos)
        assert tuple(changes[-1]) == w.current_rgb == wheel.get_color()
        assert w.sv_lock.anchor != before
        assert w.sv_lock.anchor[1:] == w.color_state.current.oklch[:2]
        if key == "rgb":
            from ui.color_conversions import lab_to_rgb
            rgb = lab_to_rgb(wheel._drag_L, wheel._drag_C * wheel._drag_a_dir,
                             wheel._drag_C * wheel._drag_b_dir)
            assert w.current_rgb == tuple(round(v) for v in rgb)


def test_all_wheels_share_mapped_color_and_lock_on_alternating_hue_edits(w):
    assert w.picker_drop.apply_panel_drop(('wheel.hls',), rearrange.RIGHT)
    assert w.picker_drop.apply_panel_drop(('wheel.lch', 'wheel.vhsv', 'wheel.rgb'), rearrange.BOTTOM)
    wheels = [panel.wheel for panel in w.wheel_panels.values()]
    _green(w)
    w.toggle_sv_lock()
    for space in ('oklch', 'lch'):
        w.sv_lock.set_space(space, w.color_state.current)
        _green(w)
        anchor = w.sv_lock.anchor
        for wheel, hue in zip(wheels, (210, 65, 170, 40, 255)):
            QTest.mouseClick(wheel, Qt.MouseButton.LeftButton, pos=_ring_point(wheel, hue))
            assert w.sv_lock.anchor == anchor
            for peer in wheels:
                assert peer.get_color() == w.current_rgb, (space, wheel.wheel_mode, peer.wheel_mode)
            assert w.wheel_panels['lch'].wheel.native_color_values()[1] == w.color_state.current.oklch


def test_wheel_shift_snap_slice_damping_and_ring_wheel_nudge(app):
    from PyQt6.QtGui import QWheelEvent

    wheel = ColorWheel()
    wheel.cfg["flipColorWheelHorizontally"] = False
    wheel.resize(400, 400)
    wheel.set_wheel_mode("hsv-square")
    wheel.set_hsv(20.0, 50.0, 80.0)
    cx, cy, _, outer, inner, r = wheel.get_wheel_geometry()

    # 1) Shift ring drag snaps hue to nearest 15 deg multiple.
    angle = math.radians(30.0 + 37.0)  # raw hue ~37 deg -> snap 30 deg
    radius = (outer + inner) / 2.0
    px, py = cx + radius * math.cos(angle), cy - radius * math.sin(angle)
    wheel.dragging = "hue"
    wheel.handle_hue_drag(px, py, cx, cy, snap_deg=15.0)
    assert wheel._drag_ring_hue == pytest.approx(30.0, abs=1e-6)
    wheel.end_drag()

    # 2) Inner slice Shift damping reduces pointer delta to 0.25x.
    wheel.dragging = "hsv-square"
    wheel._drag_at(cx, cy, cx, cy, r, shift=False)
    s0, v0 = wheel.s, wheel.v
    wheel._drag_at(cx, cy, cx, cy, r, shift=True)
    wheel._drag_at(cx + 40.0, cy, cx, cy, r, shift=True)
    s_damped = wheel.s
    wheel._clear_drag_anchor()
    wheel.dragging = "hsv-square"
    wheel._drag_at(cx, cy, cx, cy, r, shift=False)
    wheel._drag_at(cx + 40.0, cy, cx, cy, r, shift=False)
    s_normal = wheel.s
    assert abs(s_damped - s0) == pytest.approx(abs(s_normal - s0) * 0.25, abs=1.5)
    wheel.end_drag()

    # 3) Outer ring wheelEvent nudges ±5° (±1° with Shift), ignores Ctrl+Wheel.
    wheel.set_hsv(100.0, 60.0, 80.0)
    ring_pt = QPointF(_ring_point(wheel, 100.0))

    def _send_wheel(delta_y: int, mods):
        ev = QWheelEvent(
            ring_pt, ring_pt, QPoint(0, 0), QPoint(0, delta_y),
            Qt.MouseButton.NoButton, mods, Qt.ScrollPhase.NoScrollPhase, False,
        )
        wheel.wheelEvent(ev)
        return ev

    ev_ctrl = _send_wheel(120, Qt.KeyboardModifier.ControlModifier)
    assert not ev_ctrl.isAccepted()
    assert wheel.h == pytest.approx(100.0, abs=0.5)

    ev_norm = _send_wheel(120, Qt.KeyboardModifier.NoModifier)
    assert ev_norm.isAccepted()
    assert wheel.h == pytest.approx(105.0, abs=0.5)

    ev_shift = _send_wheel(-120, Qt.KeyboardModifier.ShiftModifier)
    assert ev_shift.isAccepted()
    assert wheel.h == pytest.approx(104.0, abs=0.5)
