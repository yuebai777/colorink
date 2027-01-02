"""A decorated wheel must show the same colour as its swatch and readout."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication

from ui.color_compare import ColorCompareState
from ui.color_model import ColorState
from ui.color_preview_box import ColorPreviewBox
from ui.panels import wheel_elements
from ui.panels.floating import PanelChrome
from ui.wheel_float import FloatingWheelPage
from ui.wheel_modules import WheelModulePanel
from ui.window.color_updates import ColorUpdatesMixin
from ui.window.module_defs import _MODULE_DEFS


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])


@pytest.fixture
def owner(app, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    main = ColorUpdatesMixin()
    main.cfg = {}
    main.color_state = ColorState()
    main.color_state.set_from('rgb', (239, 201, 85))
    return main


def test_reused_page_ignores_saved_lab_and_catches_up_on_show(owner):
    owner.cfg['floatingWheelPageOptions'] = {'wheel.hls': {'view': 'lab'}}
    panel = WheelModulePanel('hls', 'hls-triangle')
    wheel = panel.wheel
    changes = QSignalSpy(wheel.colorChanged)
    page = FloatingWheelPage(panel, owner)
    page.show()
    try:
        assert wheel.isVisible() and not hasattr(page, 'mode_btn')
        assert page.sizeHint() == panel.sizeHint()
        assert page.minimumSizeHint() == panel.minimumSizeHint()
        page.hide()
        color = owner.color_state.set_from('rgb', (35, 166, 204))
        page.show()
        assert wheel.get_color() == color.rgb
        assert page.readout.spec.copy_text == 'rgb(35, 166, 204)'
        assert not changes
    finally:
        page.close()


@pytest.mark.parametrize('floating', [True, False], ids=['float', 'dock'])
def test_page_rereads_independent_elements_and_preserves_layout(owner, floating):
    owner.preview_box = ColorPreviewBox()
    owner.cfg.update(previewBoxPosition='bottom-left', floatingWheelShowSwatches=False,
                     floatingWheelShowButtons=False, showColorValueReadout=False)
    panel = WheelModulePanel('hls', 'hls-triangle')
    page = FloatingWheelPage(panel, owner, floating=floating)
    page.resize(320, 280)
    page.show()
    try:
        assert page.is_floating_wheel_page is floating
        assert page.preview.isHidden() is floating
        assert page.sv_lock_btn.isHidden() is floating
        assert page.readout.isHidden()
        for swatches, lock, readout in [(False, False, True), (False, True, False),
                                        (True, False, False), (True, True, True)]:
            wheel_elements.set_option(owner.cfg, 'wheel.hls', 'showPickerSwatches', swatches)
            wheel_elements.set_option(owner.cfg, 'wheel.hls', 'showSvLockButton', lock)
            wheel_elements.set_option(owner.cfg, 'wheel.hls', 'showColorValueReadout', readout)
            page.apply_visibility_defaults()
            assert page.preview.isVisible() is swatches
            assert page.sv_lock_btn.isVisible() is lock
            assert page.readout.isVisible() is readout

        page.apply_chrome(PanelChrome(swatch_shape='square', wheel_ring_border='#789abc'))
        page.apply_visibility_defaults()
        assert page.preview._swatch_shape == 'square'
        assert panel.wheel._ring_border_color == '#789abc'
        page.resize(280, 280)
        assert panel.geometry() == page.rect()
        assert page.readout.geometry().right() == page.width() - 1 - 6
        for widget in (page.preview, page.sv_lock_btn):
            assert page.rect().contains(widget.geometry())
            assert not page.readout.geometry().intersects(widget.geometry())
    finally:
        page.close()


def test_local_compare_setting_survives_owner_sync_and_preview_broadcasts(owner):
    owner.color_compare = ColorCompareState()
    owner.active_slot = 'bg'
    owner.preview_box = ColorPreviewBox()
    owner.preview_box.update_slot_borders(owner.active_slot)
    previous = QColor('#123456')
    owner.color_compare.on_color_change('bg', previous, 'rgb', None, QColor('#fedcba'), 'wheel')
    # The main preview may itself be filtered; it is not the shared state.
    owner.cfg['showColorCompare'] = False
    wheel_elements.set_option(owner.cfg, 'wheel.hls', 'showColorCompare', True)
    page = FloatingWheelPage(WheelModulePanel('hls', 'hls-triangle'), owner)
    assert page.preview._compare.visible and page.preview._compare.color == previous
    assert not owner.preview_box._compare.visible
    wheel_elements.set_option(owner.cfg, 'wheel.hls', 'showColorCompare', False)
    page.apply_visibility_defaults()
    assert not page.preview._compare.visible
    # Live colour changes are broadcast directly to each registered preview.
    page.preview.set_compare_state(previous, True, animate=False)
    assert not page.preview._compare.visible
    page.sync_from_owner()
    assert not page.preview._compare.visible
    assert owner.color_compare.get_slot_compare('bg') == (previous, True)
    wheel_elements.set_option(owner.cfg, 'wheel.hls', 'showColorCompare', True)
    page.apply_visibility_defaults()
    assert page.preview._compare.visible and page.preview._compare.color == previous


def test_detached_panel_ignores_queued_restore(owner, app):
    owner.cfg['hideWheelAffectsFloating'] = True
    panel = WheelModulePanel('hls', 'hls-triangle')
    page = FloatingWheelPage(panel, owner)
    page.show()
    try:
        assert page.take_panel() is panel and panel.parentWidget() is None
        owner.color_state.set_from('rgb', (10, 20, 30))
        app.processEvents()
        assert panel.wheel.get_color() == (239, 201, 85)
    finally:
        page.close()


@pytest.mark.parametrize('key', ['hsv', 'hls', 'rgb', 'vhsv', 'lch'])
def test_initial_native_coordinates_and_hue_memory(owner, key):
    color = owner.color_state.set_from('hsv', (213.125, 71.25, 66.5))
    panel = WheelModulePanel(key, _MODULE_DEFS[key]['wheel'])
    wheel = panel.wheel
    page = FloatingWheelPage(panel, owner)
    assert wheel.get_color() == color.rgb
    if key in ('vhsv', 'lch'):
        assert wheel.native_color_values()[1] == (color.vhsv if key == 'vhsv' else color.oklch)
    else:
        assert (wheel.h, wheel.s, wheel.v) == color.hsv
    owner.color_state.set_from('hsv', (137.75, 90, 80))
    owner.color_state.set_from('rgb', (100, 100, 100))
    page.sync_from_owner()
    assert wheel.h == wheel._last_hue == 137.75
    assert wheel.get_color() == (100, 100, 100)


def test_refresh_does_not_reset_drag_or_reenter_source(owner):
    panel = WheelModulePanel('lch', 'oklch-slice')
    wheel = panel.wheel
    page = FloatingWheelPage(panel, owner)
    # An idle, already-current page should retain the release anchor too.
    wheel._drag_C = 0.123
    page.sync_from_owner()
    assert wheel._drag_C == 0.123
    wheel.dragging = 'oklch-slice'
    owner.color_state.set_from('rgb', (20, 30, 40))
    page.sync_from_owner()
    assert wheel._drag_C == 0.123
    wheel.dragging = None
    owner._wheel_event_source = wheel
    page.sync_from_owner()
    assert wheel._drag_C == 0.123
    owner._wheel_event_source = None
    page.sync_from_owner()
    assert wheel.get_color() == (20, 30, 40)


def test_workspace_new_existing_and_restored_wheel(tmp_path):
    result = subprocess.run(
        [sys.executable, '-c', SCENARIO], cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                 PYTHONIOENCODING='utf-8'), timeout=90,
        capture_output=True, check=False, text=True, encoding='utf-8', errors='replace',
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]


SCENARIO = r'''
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QTimer
from core import config
from ui.main_window import MainWindow
from ui.workspace_presets import capture

app = QApplication([])
cfg = config.default_hotkey_config()
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, colorSpaceModule='hsv')
config.save_hotkey_config(cfg)
with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
    w = MainWindow()
    w.show()
    app.processEvents()
    yellow = (239, 201, 85)
    w._project_color(w.color_state.set_from('rgb', yellow), source='picker')
    win = w.create_floating_workspace()
    editor = w.editor_for(win)
    editor.library._cards['wheel.hls'].click()
    app.processEvents()
    page = win.panel('wheel.hls')
    wheel = page.panel.wheel
    assert page.preview.fg_color.getRgb()[:3] == yellow
    assert page.readout.spec.copy_text == 'rgb(239, 201, 85)'
    assert wheel.get_color() == yellow, wheel.get_color()
    editor.library._cards['wheel.vhsv'].click()
    editor.done.click()
    app.processEvents()
    saved = capture(w.cfg)
    w.workspace_apply(capture(cfg))
    assert not w.floating_windows()
    color = w.color_state.set_from('hsv', (161.25, 72.5, 88.125))
    w._project_color(color, source='picker')
    w.workspace_apply(saved)
    app.processEvents()
    win = w.floating_windows()['wheel.hls']
    page = win.panel('wheel.hls')
    wheel = page.panel.wheel
    assert wheel.get_color() == color.rgb, wheel.get_color()
    assert win.panel('wheel.vhsv').panel.wheel.native_color_values()[1] == color.vhsv
    w.cfg.update(hideWheelAffectsFloating=True, showColorWheel=False)
    w.sync_floating_picker_visibility()
    assert not win.isVisible()
    color = w.color_state.set_from('hsv', (271.125, 62.25, 75.5))
    w._project_color(color, source='picker')
    w.cfg['showColorWheel'] = True
    w.sync_floating_picker_visibility()
    app.processEvents()
    assert win.isVisible() and win.panel('wheel.hls') is page
    assert (wheel.h, wheel.s, wheel.v) == color.hsv, (wheel.h, wheel.s, wheel.v)
    wheel.dragging = 'hue'
    wheel.handle_hue_drag(10, 0, 10, 10)
    assert w.color_state.current.rgb == wheel.get_color() == w.color_wheel.get_color()
    assert w.slider_widgets['H_hsv'][0].value() == round(wheel.h)
    wheel.end_drag()
    w.select_bg_slot()
    assert wheel.get_color() == page.preview.bg_color.getRgb()[:3] == (255, 255, 255)
    assert wheel.h == w.color_state._hue_hsv
    w.select_fg_slot()
    assert wheel.get_color() == page.preview.fg_color.getRgb()[:3]
    # Companion-provided hue and saturation cannot be recovered from black.
    hint = (194.5, 81.25, 0.0)
    w._project_color(w.color_state.set_from('rgb', (0, 0, 0)), source='sync', hsv=hint)
    page.sync_from_owner()
    assert (wheel.h, wheel.s, wheel.v) == hint
    # A classic torn-off module and an existing group share the same state.
    assert w.float_wheel_module('lch')
    old = w.floating_windows()['wheel.lch']
    lch = old.panel('wheel.lch').panel.wheel
    old.hide()
    color = w.color_state.set_from('oklch', (0.62, 0.11, 138.75))
    w._project_color(color, source='picker')
    old.show()
    app.processEvents()
    assert lch.native_color_values() == ('oklch', color.oklch)
    assert lch.get_color() == wheel.get_color() == color.rgb
    assert (wheel.h, wheel.s, wheel.v) == color.hsv
    for timer in w.findChildren(QTimer):
        timer.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''
