"""Raw wheel panels in the main window share colour, not picker selection."""

from unittest.mock import patch

import pytest
from PyQt6.QtCore import QEvent, QPoint, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication

from core import config
from ui.color_preview_box import ColorPreviewBox
from ui.main_window import MainWindow
from ui.panels import rearrange, tree
from ui.widgets.color_value_readout import ColorValueReadout
from ui.widgets.picker_icon_button import PickerIconButton
from ui.window.popup_mixin import MAIN_POPUP_TARGET


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])


@pytest.fixture
def w(app, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    cfg = config.default_hotkey_config()
    cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, colorSpaceModule='hsv')
    config.save_hotkey_config(cfg)
    for service in ('init_hotkeys', 'init_memory_sync', 'init_foreground_tracker', 'init_tray'):
        monkeypatch.setattr(MainWindow, service, lambda self: None)
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        yield window
    finally:
        app.removeEventFilter(window)
        window.hide()
        for timer in window.findChildren(QTimer):
            timer.stop()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("space,coords", [
    ("hsv", (127, 46, 1)), ("hls", (127, .8, 46)), ("vhsv", (103, 100, 50)),
])
def test_rounded_rgb_echo_keeps_picker_hue_in_both_slots(w, space, coords):
    w._project_color(w.color_state.set_from(space, coords), source="picker")
    rgb = w.current_rgb
    w.on_external_color_changed(*rgb, 0)
    assert w.color_state.current.to(space) == pytest.approx(coords)
    w.select_bg_slot()
    w.on_external_color_changed(*rgb, 0)
    w.select_fg_slot()
    assert w.color_state.current.to(space) == pytest.approx(coords)
    w.on_external_color_changed(0, 0, 1, 0)
    assert w.color_state.current.hsv[0] == 240


def test_sai_vhsv_source_survives_release_transparency_and_app_switch(w):
    from tests.test_picker_decoupling import _FakeSyncThread
    from ui.color_model import Color

    sync = w.sync_thread = _FakeSyncThread()
    sync.software_mode = "sai"
    w._apply_module("vhsv")
    w._project_color(Color.from_space("vhsv", (103, 100, 0)), source="picker")
    slider = w.slider_widgets["V_vhsv"][0]
    slider.setSliderDown(True)
    slider.setValue(50)
    slider.setSliderDown(False)

    def check(item):
        assert item["rgb"] == (0, 128, 0)
        assert item["source_space"] == "vhsv"
        assert item["source_values"] == dict(h=103, s=100, v=50)

    check(sync.calls[-1])
    w._set_slot_transparent("fg", True)
    w._set_slot_transparent("fg", False)
    check(sync.calls[-1])
    palettes = []
    sync.set_software_mode = lambda mode, initial_palette: palettes.append(initial_palette)
    sync.software_mode = "csp"
    assert w._resolve_sync_source()[0] == "rgb"
    w.switch_sync_software_mode("sai")
    check(palettes[-1][0])


@pytest.mark.parametrize('restore', ['popup', 'toggle', 'show'])
def test_hidden_external_picks_reach_wheel_before_first_paint(w, restore, monkeypatch):
    monkeypatch.setattr('core.global_hotkeys.set_outside_click_watch_enabled', lambda _: None)
    wheel = w.color_wheel
    w.on_external_color_changed(255, 0, 0, 0)
    if restore == 'show':
        w.hide()
    else:
        w.toggle_visibility()
    w.on_external_color_changed(0, 0, 255, 0)
    w.on_external_color_changed(0, 255, 0, 0)
    assert w.preview_box.fg_color.name() == '#00ff00'
    assert wheel.h == 0  # The hidden wheel skipped both samples.
    changes = QSignalSpy(wheel.colorChanged)
    with patch.object(w, '_push_color_to_sync') as push, \
         patch.object(w, '_on_color_settled_for_history') as record:
        if restore == 'popup':
            assert w.toggle_popup_target(MAIN_POPUP_TARGET, QPoint(400, 300))
        elif restore == 'toggle':
            w.toggle_visibility()
        else:
            w.show()
        assert wheel.isVisible()
        assert (wheel.h, wheel.s, wheel.v) == (120, 100, 100)
        assert not changes
        push.assert_not_called()
        record.assert_not_called()
    if restore == 'popup':
        w.dismiss_active_popup()
        assert w.isHidden() and w._user_hidden


def test_hidden_pick_restores_visible_slider_gradients(w):
    channels = ['L_oklab', 'L_oklch']
    assert all(w.slider_widgets[key][0].isVisible() for key in channels)
    def gradients():
        return [w.slider_widgets[key][0].gradient_colors for key in channels]

    w.on_external_color_changed(33, 176, 91, 0)
    w._apply_deferred_color_updates()
    expected = gradients()
    w.on_external_color_changed(200, 45, 60, 0)
    w._apply_deferred_color_updates()
    assert gradients() != expected
    w.hide()
    w.on_external_color_changed(33, 176, 91, 0)
    w._apply_deferred_color_updates()
    w.show()
    assert gradients() == expected


@pytest.mark.parametrize('locked', [False, True])
@pytest.mark.parametrize('space', ['hsv', 'vhsv'])
def test_vhsv_saturation_moves_indicator_at_black(w, locked, space):
    w._apply_module('vhsv')
    wheel = w.color_wheel
    sat = w.slider_widgets['S_' + space][0]
    value = w.slider_widgets['V_' + space][0]
    sat.setValue(0)
    value.setValue(0)
    w.slider_widgets['H_' + space][0].setValue(127)
    w.sv_lock.set_enabled(locked, w.color_state.current)
    sat.setSliderDown(True)
    sat.setValue(46)
    assert w.color_state.current.rgb == (0, 0, 0)
    assert wheel.native_color_values() == ('vhsv', (127, 46, 0))
    sat.setSliderDown(False)
    assert value.gradient_colors[-1][1].name() == '#8aff97'
    w._apply_module('hsv')
    assert w.color_wheel.native_color_values() == ('hsv', (127, 46, 0))
    w.slider_widgets['H_' + space][0].setValue(210)
    value.setValue(100)
    assert w.current_rgb == (138, 196, 255)


@pytest.mark.parametrize('rgb, space, hue', [
    ((0, 0, 1), 'hsv', 240),
    ((254, 255, 254), 'vhsv', 120),
    ((255, 254, 254), 'hsl', 0),
])
def test_saturation_edit_uses_picked_hue_and_unrounded_brightness(w, rgb, space, hue):
    w.on_external_color_changed(255, 0, 255, 0)
    w.on_external_color_changed(*rgb, 0)
    assert w.slider_widgets['H_' + space][0].value() == hue
    w.slider_widgets['S_' + space][0].setValue(55)
    color = w.color_state.current
    assert color.hsv[0] == pytest.approx(hue)
    if space == 'hsl':
        assert color.hls[1] == pytest.approx(99.8039215686)
    else:
        assert color.hsv[2] == pytest.approx(max(rgb) * 100 / 255)


def test_vhsv_saturation_does_not_round_other_channels_or_recover_from_clipped_rgb(w):
    w._apply_module('vhsv')
    w._project_color(w.color_state.set_from('vhsv', (103.25, 100, 43.6)), source='picker')
    w.slider_widgets['S_vhsv'][0].setValue(97)
    assert w.color_wheel.native_color_values() == ('vhsv', (103.25, 97, 43.6))
    w.on_external_color_changed(*w.current_rgb, 0)
    assert w.color_wheel.native_color_values() == ('vhsv', (103.25, 97, 43.6))
    w.slider_widgets['S_vhsv'][0].setValue(0)
    assert w.color_wheel.native_color_values() == ('vhsv', (103.25, 0, 43.6))


@pytest.mark.parametrize('lightness', [0, 100])
@pytest.mark.parametrize('locked', [False, True])
def test_hsl_endpoint_remembers_saturation_through_hue_edit(w, lightness, locked):
    w._project_color(w.color_state.set_from('hls', (180, lightness, 0)), source='picker')
    w.sv_lock.set_enabled(locked, w.color_state.current)
    w.slider_widgets['S_hsl'][0].setValue(80)
    w.slider_widgets['H_hsl'][0].setValue(240)
    assert w.slider_widgets['S_hsl'][0].value() == 80
    w.slider_widgets['L_hsl'][0].setValue(50)
    assert w.current_rgb == pytest.approx((26, 26, 230), abs=1)


@pytest.mark.parametrize('restore', ['slot', 'history'])
def test_black_selection_survives_restore_and_an_rgb_echo(w, restore):
    w._apply_module('vhsv')
    w._project_color(w.color_state.set_from('hsv', (127, 46, 0)), source='picker')
    w._record_color_history()
    black = w.preview_box.fg_color
    if restore == 'slot':
        w.select_bg_slot()
        w.on_external_color_changed(0, 0, 0, 0)
        w.select_fg_slot()
    else:
        w.on_external_color_changed(255, 0, 255, 0)
        w.on_history_color_picked(black)
    assert w.color_wheel.native_color_values() == ('vhsv', (127, 46, 0))
    w.slider_widgets['V_hsv'][0].setValue(100)
    assert w.current_rgb == (138, 255, 151)


@pytest.mark.parametrize('space', ['vhsv', 'hsl'])
def test_restored_rgb_gray_uses_the_displayed_hue_for_next_edit(w, space):
    w.on_external_color_changed(0, 255, 0, 0)
    w.on_history_color_picked(QColor(128, 128, 128))
    assert w.slider_widgets['H_' + space][0].value() == 120
    w.slider_widgets['S_' + space][0].setValue(40)
    assert w.color_state.current.hsv[0] == pytest.approx(120)


def test_show_restores_native_wheel_coordinates_and_companion_hint(w):
    assert w.picker_drop.apply_panel_drop(('wheel.lch', 'wheel.vhsv'), rearrange.BOTTOM)
    w.hide()
    colour = w.color_state.set_from('oklch', (0.62, 0.11, 138.75))
    w._project_color(colour, source='picker')
    w.show()
    assert w.wheel_panels['lch'].wheel.native_color_values() == ('oklch', colour.oklch)
    assert w.wheel_panels['vhsv'].wheel.native_color_values() == ('vhsv', colour.vhsv)
    w.hide()
    hint = (194.5, 81.25, 0.0)
    w._project_color(w.color_state.set_from('rgb', (0, 0, 0)), source='sync', hsv=hint)
    w.show()
    wheel = w.color_wheel
    assert (wheel.h, wheel.s, wheel.v) == hint


def test_side_wheels_match_the_main_ring_through_resize(w, app):
    wheels = [w.color_wheel]

    def check_row():
        app.processEvents()
        w._adjust_content_height()
        # The history grid also changes height when the window narrows.
        for _ in range(4):
            app.processEvents()
        radii, centres = [], []
        for wheel in wheels:
            assert wheel.isVisible()
            _, cy, _, radius, *_ = wheel.get_wheel_geometry()
            radii.append(radius)
            centres.append(wheel.mapTo(w, QPoint()).y() + cy)
        # Qt can assign one extra pixel to a column during a drag.
        assert max(radii) - min(radii) <= .5
        assert max(centres) - min(centres) <= 1
        assert w.sliders_container.height() >= w.sliders_container.sizeHint().height()
        return radii[0]

    original = check_row()
    for key, zone in [('rgb', rearrange.RIGHT), ('hls', rearrange.LEFT)]:
        assert w.picker_drop.apply_panel_drop(('wheel.' + key,), zone)
        wheels.append(w.wheel_panels[key].wheel)
        assert check_row() == original
    # Above 600px per column, a wheel's startup size hint is no longer reliable.
    w.resize(w.width() * 2 + 1, w.height())
    assert check_row() > original
    w.resize(w.minimumWidth(), w.height())
    assert check_row() < original


@pytest.mark.parametrize('key, zone', [('hls', rearrange.RIGHT), ('lch', rearrange.BOTTOM), ('rgb', rearrange.WINDOW_BOTTOM)])
def test_drop_reveals_current_colour_immediately(w, key, zone):
    panel = w.wheel_panels[key]
    wheel = panel.wheel
    changes = QSignalSpy(wheel.colorChanged)
    colour = w.color_state.set_from('hsv', (213.125, 71.25, 66.5))
    w._project_color(colour, source='picker')
    assert not wheel.isVisible()
    pid = f'wheel.{key}'
    assert w.picker_drop.apply_panel_drop((pid,), zone)
    host = w.picker_drop.host_owning(pid)
    expected_host = {
        rearrange.RIGHT: w.picker_drop.right_host,
        rearrange.BOTTOM: w.picker_drop.bottom_host,
        rearrange.WINDOW_BOTTOM: w.panel_host,
    }[zone]
    assert host is expected_host
    assert host.widget_for(pid) is panel and wheel.isVisible()
    assert (wheel.h, wheel.s, wheel.v) == colour.hsv
    if key == 'lch':
        assert wheel.native_color_values() == ('oklch', colour.oklch)
    assert not changes


@pytest.mark.parametrize('zone', [rearrange.RIGHT, rearrange.BOTTOM])
def test_dock_tab_catches_up_without_replaying_hidden_edits(w, zone):
    ids = ('wheel.hls', 'wheel.vhsv')
    assert w.picker_drop.apply_panel_drop(ids, zone)
    host = w.picker_drop.host_owning(ids[0])
    host.set_tree(tree.Tabs(ids))
    hls = w.wheel_panels['hls'].wheel
    vhsv = w.wheel_panels['vhsv'].wheel
    assert hls.isVisible() and not vhsv.isVisible()
    before = vhsv.native_color_values()
    colour = w.color_state.set_from('vhsv', (137.75, 47.125, 81.5))
    w._project_color(colour, source='picker')
    assert vhsv.native_color_values() == before
    host.select_drop_page('wheel.vhsv')
    assert vhsv.isVisible() and vhsv.native_color_values() == ('vhsv', colour.vhsv)
    # Black cannot encode the companion's hue and saturation in 8-bit RGB.
    hint = (194.5, 81.25, 0.0)
    w._project_color(w.color_state.set_from('rgb', (0, 0, 0)), source='sync', hsv=hint)
    host.select_drop_page('wheel.hls')
    assert (hls.h, hls.s, hls.v) == hint


def test_drag_projects_once_to_other_visible_wheels_only(w):
    assert w.picker_drop.apply_panel_drop(('wheel.hls',), rearrange.RIGHT)
    assert w.picker_drop.apply_panel_drop(('wheel.lch', 'wheel.vhsv', 'wheel.rgb'), rearrange.BOTTOM)
    wheels = {key: panel.wheel for key, panel in w.wheel_panels.items()}
    assert all(wheel.isVisible() for wheel in wheels.values())
    w._project_color(w.color_state.set_from('rgb', (150, 167, 181)), source='picker')
    with patch.object(w, '_project_color', wraps=w._project_color) as project:
        for i, (key, source) in enumerate(wheels.items()):
            source.dragging = 'hue'
            source.handle_hue_drag(2 + i, 0, 10, 10)
            colour = w.color_state.current
            assert colour.source_space == ('oklch' if key == 'lch' else key)
            for name, other in wheels.items():
                if other is source:
                    continue
                if name == 'vhsv':
                    assert other.native_color_values() == ('vhsv', colour.vhsv)
                else:
                    assert (other.h, other.s, other.v) == colour.hsv
                if name == 'lch':
                    assert other.native_color_values() == ('oklch', colour.oklch)
            assert w._current_module == 'hsv' and w.color_wheel is wheels['hsv']
            source.end_drag()
            assert project.call_count == i + 1


@pytest.mark.parametrize('refloat', [False, True], ids=['docked', 'redocked-then-floated'])
def test_lch_rgb_edit_does_not_replay_previous_native_colour(w, refloat):
    assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.RIGHT)
    wheel = w.wheel_panels['lch'].wheel
    if refloat:
        # Explicitly select LCH on return; the usual grip return may keep RGB active.
        assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.CENTER)
        assert w.color_wheel is wheel and w._float_active_wheel_page()
        assert wheel.window() is w.floating_windows()['wheel.lch']
    assert wheel.isVisible() and w.color_wheel is not wheel
    changes = QSignalSpy(wheel.colorChanged)
    wheel.set_color(10, 20, 30)
    QApplication.processEvents()
    assert w.current_rgb == (10, 20, 30)
    assert w.color_wheel.get_color() == (10, 20, 30)
    assert wheel.native_color_values() == ('oklch', w.color_state.current.oklch)
    assert len(changes) == 1

    # Conversely the exact native edit wins if the RGB cache hasn't moved.
    native = (0.62, 0.11, 138.75)
    wheel.set_oklch(*native)
    wheel.colorChanged.emit(*wheel.get_color())
    assert w.color_state.current.oklch == native
    assert w.color_wheel.get_color() == w.current_rgb
    if refloat:
        assert w.dock_panel('wheel.lch')


def test_dock_show_preserves_a_live_drag(w):
    assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.RIGHT)
    # Another wheel's edit or a re-show must not reset a live slice drag.
    lch = w.wheel_panels['lch'].wheel
    lch.dragging = 'oklch-slice'
    lch._drag_C = 0.123
    w.color_wheel.set_color(40, 90, 120)
    w.wheel_panels['lch'].hide()
    w.wheel_panels['lch'].show()
    assert lch._drag_C == 0.123
    lch.end_drag()


def test_last_picker_wheel_docked_does_not_get_a_second_unguarded_write(w):
    w.cfg['wheelModuleTabs'] = ['lch']
    w._apply_module('lch')
    assert w.picker_drop.apply_panel_drop(('wheel.lch',), rearrange.BOTTOM)
    wheel = w.wheel_panels['lch'].wheel
    assert w.color_wheel is wheel and wheel.isVisible()
    colour = w.color_state.set_from('oklch', (0.62, 0.11, 138.75))
    w._project_color(colour, source='picker')
    assert wheel.native_color_values() == ('oklch', colour.oklch)
    wheel._drag_C = 0.123
    w._project_color(colour, source='sync')
    assert wheel._drag_C == 0.123  # unchanged colour keeps the release anchor
    wheel.dragging = 'oklch-slice'
    w._project_color(w.color_state.set_from('rgb', (10, 30, 40)), source='sync')
    assert wheel.native_color_values() == ('oklch', colour.oklch)
    wheel.end_drag()


def _visible_elements(panel):
    previews = [box for box in panel.findChildren(ColorPreviewBox) if box.isVisible()]
    locks = [btn for btn in panel.findChildren(PickerIconButton)
             if btn.isVisible() and btn.icon_kind == 'lock:sv']
    readouts = [ro for ro in panel.findChildren(ColorValueReadout) if ro.isVisible()]
    return previews, locks, readouts


@pytest.mark.parametrize('zone', [rearrange.RIGHT, rearrange.BOTTOM])
def test_docked_wheel_uses_its_own_elements_without_replacing_the_page(w, zone):
    panel = w.wheel_panels['rgb']
    wheel = panel.wheel
    w.cfg['floatingWheelShowButtons'] = w.cfg['floatingWheelShowSwatches'] = False
    w._project_color(w.color_state.set_from('rgb', (35, 166, 204)), source='picker')
    assert w.picker_drop.apply_panel_drop(('wheel.rgb',), zone)
    QApplication.processEvents()
    host = w.picker_drop.host_owning('wheel.rgb')
    assert host.widget_for('wheel.rgb') is panel and wheel.parentWidget() is panel
    assert _visible_elements(w.wheel_panels['hsv']) == ([], [], [])
    elements = _visible_elements(host)
    assert tuple(map(len, elements)) == (1, 1, 1)
    (preview,), (lock,), (readout,) = elements
    assert preview.fg_color.getRgb()[:3] == (35, 166, 204)
    assert readout.spec.copy_text == 'rgb(35, 166, 204)'
    assert preview is not w.preview_box and lock is not w.btn_sv_lock
    lock.click()
    assert w.sv_lock.enabled and w.btn_sv_lock.isChecked()
    w.cfg['wheelElements'] = {'wheel.rgb': {'showPickerSwatches': False,
                                            'showColorValueReadout': False}}
    w._sync_docked_wheel_elements()
    assert _visible_elements(host) == ([], [lock], [])
    w.cfg['wheelElements']['wheel.rgb'] = {'showSvLockButton': False}
    w._sync_docked_wheel_elements()
    assert _visible_elements(host) == ([preview], [], [readout])
    assert w.wheel_stack.currentWidget() is w.wheel_panels['hsv']


def test_dock_refresh_restores_only_this_wheels_compare_from_the_shared_colour(w):
    w.cfg['wheelElements'] = {'wheel.rgb': {'showColorCompare': False}}
    assert w.picker_drop.apply_panel_drop(('wheel.rgb',), rearrange.RIGHT)
    assert w.picker_drop.apply_panel_drop(('wheel.hls',), rearrange.BOTTOM)
    w._project_color(w.color_state.set_from('rgb', (35, 166, 204)), source='picker')
    w._project_color(w.color_state.set_from('rgb', (83, 27, 160)), source='history')
    assert w.color_compare.get_slot_compare('fg')[1]
    pages = {page.panel_id: page for page in w._iter_docked_wheel_elements()}
    assert set(pages) == {'wheel.rgb', 'wheel.hls'}
    rgb, hls = pages['wheel.rgb'], pages['wheel.hls']
    # Broadcasts must honour the individual setting before any manual refresh.
    assert not rgb.preview._compare.active and hls.preview._compare.active
    assert hls.preview._compare.color.getRgb()[:3] == (35, 166, 204)
    assert rgb.preview.fg_color.getRgb()[:3] == (83, 27, 160)
    assert rgb.readout.spec.copy_text == 'rgb(83, 27, 160)'
    # The main preview is not the comparison model; it can be disabled too.
    w.preview_box.set_compare_enabled(False)
    w.cfg['wheelElements'] = {'wheel.hls': {'showColorCompare': False}}
    w._sync_docked_wheel_elements()
    assert rgb.preview._compare.visible and not hls.preview._compare.visible
    assert not w.preview_box._compare.visible


@pytest.mark.parametrize('zone', [rearrange.RIGHT, rearrange.BOTTOM])
def test_dock_reuses_controls_and_releases_only_its_own_wrapper(w, zone):
    pid = 'wheel.rgb'
    panel = w.wheel_panels['rgb']
    assert w.panel_provider()(pid) is panel and panel.parentWidget() is w.wheel_stack
    assert w.picker_drop.apply_panel_drop((pid,), zone)
    host = w.picker_drop.host_owning(pid)
    page, = w._iter_docked_wheel_elements()
    assert page.panel is panel and not page.is_floating_wheel_page
    assert page.preview not in w._floating_preview_boxes
    for drag in (True, False, True):
        host.set_drag_enabled(drag)
        host.set_tree(host.tree())
        assert list(w._iter_docked_wheel_elements()) == [page]
        assert host.widget_for(pid) is panel
        assert _visible_elements(host) == ([page.preview], [page.sv_lock_btn], [page.readout])
    assert w.picker_drop.apply_panel_drop((pid,), rearrange.CENTER)
    assert not list(w._iter_docked_wheel_elements())
    assert w.wheel_stack.currentWidget() is panel and panel.wheel.isVisible()
    assert w._float_active_wheel_page()
    floating = w.floating_windows()[pid].panel(pid)
    assert floating.panel is panel and floating.is_floating_wheel_page
    w._sync_docked_wheel_elements()
    assert not list(w._iter_docked_wheel_elements())
    assert panel.window() is w.floating_windows()[pid]
    assert _visible_elements(floating) == ([floating.preview], [floating.sv_lock_btn], [floating.readout])
    assert w.dock_panel(pid)


@pytest.mark.parametrize('exclude', ['set_hidden_panels', 'set_floating_panels'])
def test_deferred_remount_of_a_single_wheel_does_not_keep_a_deleted_root(w, exclude):
    pid = 'wheel.rgb'
    assert w.picker_drop.apply_panel_drop((pid,), rearrange.RIGHT)
    host = w.picker_drop.host_owning(pid)
    host.set_drag_enabled(False)
    host.set_tree(tree.Leaf(pid))
    panel = w.wheel_panels['rgb']
    # Undo and handoff can yield to Qt before the next layout pass.
    change = getattr(host, exclude)
    change({pid}, remount=False)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not list(w._iter_docked_wheel_elements())
    assert panel.parentWidget() is None
    change(set())
    assert host.widget_for(pid) is panel and panel.wheel.isVisible()
    page, = w._iter_docked_wheel_elements()
    assert page.panel is panel and page.preview.isVisible()


@pytest.mark.parametrize('side', ['left', 'right'])
def test_side_grip_returns_the_same_wheel_to_the_ringless_picker(tmp_path, side):
    from tests.test_workspace_drop import _run
    from tests.test_workspace_wheel_tabs import _GRIP

    _run(tmp_path, _GRIP + f'    side = {side!r}\n' + r'''
    from PyQt6.QtTest import QTest

    w.workspace_set_option('hideHueRing', True)
    w.workspace_set_option('ringlessControlsSide', side)
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'rgb'])
    settle()
    pid = 'wheel.rgb'
    panel = w.wheel_panels['rgb']
    wheel = panel.wheel
    assert w.color_wheel._is_ringless()
    edge = w.picker_drop.left_host if side == 'left' else w.picker_drop.right_host
    x = 1 if side == 'left' else w.stack.width() - 2
    editor.changed()
    drag(pid, w.stack, QPoint(x, w.stack.height() // 2))
    page, = w._iter_docked_wheel_elements()
    assert edge.widget_for(pid) is panel and w.wheel_stack.indexOf(panel) == -1
    assert w.color_wheel._is_ringless() and not wheel._is_ringless()
    stack_x = w.stack.mapTo(w, QPoint()).x()
    preview_x = w.preview_box.mapTo(w, QPoint()).x()
    assert stack_x <= preview_x <= stack_x + w.stack.width() - w.preview_box.width()
    assert page.preview.isVisible() and page.preview._ringless_layout is None
    assert page.childAt(page.rect().center()) is wheel
    for button in (page.sv_lock_btn, page.readout):
        assert button.isVisible() and page.rect().contains(button.geometry())
        assert page.childAt(button.geometry().center()) is button
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert w.btn_sv_lock.isChecked() and w.sv_lock.enabled
    assert page.readout.mode == w.readout_wheel.mode != 'rgb'
    w.toggle_sv_lock()
    assert not page.sv_lock_btn.isChecked()
    assert w.workspace_set_wheel_option(pid, 'showPickerSwatches', False)
    assert page.preview.isHidden() and w.preview_box.isVisible()
    editor.changed()
    drop_grip(edge.frame_for(pid).title_bar, bar, bar.tabRect(0).center())
    assert w.wheel_stack.currentWidget() is panel and panel.parentWidget() is w.wheel_stack
    assert w.color_wheel is wheel and wheel._is_ringless()
    assert w.preview_box.isHidden() and not list(w._iter_docked_wheel_elements())
    assert edge.widget_for(pid) is None
    editor.undo.click()
    settle()
    restored, = w._iter_docked_wheel_elements()
    assert restored.panel is panel and not wheel._is_ringless()
    assert restored.preview.isHidden() and w.preview_box.isVisible()
''')


def test_docked_preview_uses_the_shared_slot_and_transparency_session(w):
    assert w.picker_drop.apply_panel_drop(('wheel.rgb',), rearrange.RIGHT)
    page, = w._iter_docked_wheel_elements()
    preview = page.preview
    *_, x, y, _ = preview.legacy_circle_geometry()
    bg = QPoint(round(x), round(y))
    assert page.childAt(preview.mapTo(page, bg)) is preview
    QTest.mouseClick(preview, Qt.MouseButton.LeftButton, pos=bg)
    assert preview.active_slot == w.preview_box.active_slot == w.active_slot == 'bg'
    QTest.mouseClick(preview._trans_tile, Qt.MouseButton.LeftButton)
    assert preview.bg_transparent and w.preview_box.bg_transparent
    assert w.wheel_stack.currentWidget() is w.wheel_panels['hsv']


def test_direct_float_and_return_keep_one_wheel_and_follow_the_new_host_defaults(w):
    pid = 'wheel.rgb'
    w.cfg.update(hideHueRing=True, floatingWheelShowButtons=False, floatingWheelShowSwatches=False)
    w.cfg['wheelElements'] = {pid: {'showColorValueReadout': False}}
    w._sync_ringless_mode()
    assert w.picker_drop.apply_panel_drop((pid,), rearrange.WINDOW_BOTTOM)
    panel = w.wheel_panels['rgb']
    page, = w._iter_docked_wheel_elements()
    assert _visible_elements(page) == ([page.preview], [page.sv_lock_btn], [])
    assert w.float_wheel_module('rgb')
    floating = w.floating_windows()[pid].panel(pid)
    assert not list(w._iter_docked_wheel_elements())
    assert floating.panel is panel and panel.parentWidget() is floating
    assert _visible_elements(floating) == ([], [], [])
    assert w.dock_panel(pid)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    restored, = w._iter_docked_wheel_elements()
    assert w.panel_host.widget_for(pid) is restored.panel is panel
    assert panel.parentWidget() is restored and panel.wheel.isVisible()
    assert _visible_elements(restored) == ([restored.preview], [restored.sv_lock_btn], [])
    assert w.color_wheel._is_ringless() and not panel.wheel._is_ringless()


def test_cross_host_handoff_only_broadcasts_to_the_view_that_owns_the_wheel(w):
    pid = 'wheel.rgb'
    assert w.picker_drop.apply_panel_drop((pid,), rearrange.RIGHT)
    panel = w.wheel_panels['rgb']
    source = w.picker_drop.right_host
    target = w.picker_drop.left_host
    # The destination mounts before the queued deduplication of the source.
    target.set_tree(tree.Leaf(pid))
    assert pid in source.layout_ids() and target.widget_for(pid) is panel
    page, = w._iter_docked_wheel_elements()
    assert target.isAncestorOf(page) and panel.parentWidget() is page
    w.picker_drop.deduplicate_hosts(target)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert source.widget_for(pid) is None and panel.parentWidget() is page
    assert page.preview.isVisible() and panel.wheel.isVisible()
