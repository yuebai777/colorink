"""Standalone main-window LAB views share colour, not widget ownership."""

from dataclasses import replace
from unittest.mock import Mock, patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication, QWidget

from core import config
from ui.color_session import request_slot, request_transparent
from ui.main_window import MainWindow
from ui.panels import registry, tree
from ui.panels.host import PanelHost
from ui.window import lab_pages
from ui.window.theme import _apply_floating_panel_chrome

LAB, OKLAB = registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])


@pytest.fixture
def w(app, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    cfg = config.default_hotkey_config()
    cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, visualizerMode='lab',
               showLabVisualizer=True, showLabLightnessSlider=True)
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
        for pid in tuple(window._floating_lab_pages):
            window._release_floating_lab_page(pid)
        for timer in window.findChildren(QTimer):
            timer.stop()
        window.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def mount(owner, *pids):
    host = PanelHost(lambda pid: lab_pages.docked_lab_page(owner, pid), owner)
    host.resize(330, 330)
    host.set_tree(tree.Tabs(pids) if len(pids) > 1 else tree.Leaf(pids[0]))
    host.show()
    return host


def assert_color(page, color):
    mode, values = page.lab_square.native_color_values()
    assert values == pytest.approx(color.to(mode), abs=2e-4)
    assert page.lab_slider.L == pytest.approx(page.lab_square.L)


@pytest.mark.parametrize('mode', ['lab', 'oklab'])
def test_primary_plane_catches_up_on_show_without_replaying_a_pick(w, mode):
    if w.stack.currentIndex() != 1:
        w.toggle_picker_mode()
    w.cfg['labVisualizerTabs'] = ['lab', 'oklab']
    w.set_lab_visualizer_mode(mode)
    assert w.lab_square.render_mode == mode
    assert w.lab_square.isVisible()
    w.on_external_color_changed(200, 45, 60, 0)
    w.hide()
    w.on_external_color_changed(33, 176, 91, 0)
    w.show()
    assert_color(w, w.color_state.current)


def test_cache_does_not_claim_floats_or_resurrect_deleted_widgets(w, app):
    floating = w._new_floating_lab_page(LAB)
    w._project_color(w.color_state.set_from('rgb', (190, 43, 86)), source='picker')
    lab_pages.sync_docked_lab_settings(w)
    _apply_floating_panel_chrome(w, w._floating_chrome)
    assert lab_pages.docked_lab_pages(w) == ()
    assert lab_pages.docked_lab_page(w, LAB, create=False) is None
    assert lab_pages.docked_lab_page(w, 'wheel.hsv') is None
    host = mount(w, LAB)
    dock = host.widget_for(LAB)
    assert isinstance(dock, QWidget) and not dock.is_floating_lab_page
    assert dock is lab_pages.docked_lab_page(w, LAB) and dock.window() is w
    assert dock.lab_square not in (w.lab_square, floating.lab_square)
    assert lab_pages.floating_lab_pages(w) == (floating,)
    assert set(lab_pages.standalone_lab_pages(w)) == {dock, floating}
    assert w._floating_lab_page is floating and w._floating_lab_pages == {LAB: floating}
    assert w._floating_preview_boxes == [floating.preview]
    assert list(w._iter_floating_previews()).count(dock.preview) == 1
    host.deleteLater()
    app.sendPostedEvents(host, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(dock) and not sip.isdeleted(floating)
    assert lab_pages.docked_lab_pages(w) == ()
    assert dock.readout not in list(w._iter_readouts())
    assert dock.preview not in list(w._iter_floating_previews())
    replacement = lab_pages.docked_lab_page(w, LAB)
    assert replacement is not dock and replacement.isHidden()
    w._release_floating_lab_page(LAB)
    assert lab_pages.standalone_lab_pages(w) == (replacement,)


def test_parked_dock_survives_deferred_deletes_and_remounts_with_current_settings(w, app):
    host = mount(w, LAB)
    dock = host.widget_for(LAB)
    host.set_hidden_panels({LAB})
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert dock.isHidden() and dock.parentWidget() is None
    assert lab_pages.docked_lab_page(w, LAB, create=False) is dock
    color = w.color_state.set_from('oklab', (0.5923, 0.082, -0.065))
    w._project_color(color, source='picker')
    w.cfg.update(showColorValueReadout=False, showLabLightnessSlider=False)
    host.set_hidden_panels(set())
    assert host.widget_for(LAB) is dock and dock.isVisible()
    assert_color(dock, color)
    assert dock.readout.isHidden() and dock.lab_slider.isHidden()
    w.cfg.update(showColorValueReadout=True, showLabLightnessSlider=True)
    w._sync_floating_lab_settings()
    w._sync_floating_wheel_chrome()
    assert dock.readout.isVisible() and dock.lab_slider.isVisible()
    assert dock.readout.spec == w.readout_lab.spec
    assert not hasattr(w, '_title_override')


def test_parked_canvas_is_disposed_with_owner(app):
    owner = QWidget()
    dock = lab_pages.docked_lab_page(owner, LAB)
    dock.setParent(None)
    owner.deleteLater()
    app.sendPostedEvents(owner, QEvent.Type.DeferredDelete)
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(dock)


def test_native_picks_and_lightness_project_once_across_main_docks_and_float(w):
    w.stack.setCurrentIndex(1)
    lab = mount(w, LAB).widget_for(LAB)
    ok = mount(w, OKLAB).widget_for(OKLAB)
    floating = w._new_floating_lab_page(OKLAB)
    pages = (w, lab, ok, floating)
    changes = [QSignalSpy(page.lab_square.colorChanged) for page in pages]
    color = w.color_state.set_from('hsv', (213.125, 71.25, 66.5))
    w._project_color(color, source='picker')
    for page in pages:
        assert_color(page, color)
    assert not any(changes)
    with patch.object(ok, '_sync_lab_from_owner', wraps=ok._sync_lab_from_owner) as echo:
        ok.lab_square.set_oklab(0.62456, 0.038, -0.086)
        echo.assert_not_called()
    assert w.color_state.current.oklab == pytest.approx((0.62456, 0.038, -0.086))
    assert [len(spy) for spy in changes] == [0, 0, 1, 0]
    for page in pages:
        assert_color(page, w.color_state.current)
    lab.lab_slider.lightnessChanged.emit(48.5)
    assert w.color_state.current.lab[0] == pytest.approx(48.5)
    floating.lab_slider.lightnessChanged.emit(63.125)
    assert w.color_state.current.oklab[0] == pytest.approx(0.63125)
    for page in pages:
        assert_color(page, w.color_state.current)
    w._update_lab_slider_gamut_range()
    bounds = [(p.lab_slider._gamut_min, p.lab_slider._gamut_max) for p in pages]
    assert bounds[0] == bounds[1] != bounds[2] == bounds[3]
    w.lab_square.set_color(35, 104, 214)
    for page in pages:
        assert_color(page, w.color_state.current)


def test_new_dock_uses_its_own_gamut_and_primary_restores_unrounded_color(w):
    color = w.color_state.set_from('oklab', (0.7308, -0.0038, 0.1063))
    w._project_color(color, source='picker')
    w._apply_deferred_color_updates()
    dock = mount(w, OKLAB).widget_for(OKLAB)
    assert 50 <= dock.lab_slider._gamut_min <= 54
    assert 90 <= dock.lab_slider._gamut_max <= 94
    w.lab_square.set_render_mode('oklab')
    changes = QSignalSpy(w.lab_square.colorChanged)
    lab_pages.sync_lab_color(w)
    assert not changes
    assert w.lab_square.native_color_values()[1] == pytest.approx(color.oklab)
    assert w.lab_slider.L == pytest.approx(73.08)


def test_tab_reveal_restores_locked_mode_native_color_readout_and_elements(w):
    w.cfg.update(floatingLabSwatches=False, floatingOKLabSwatches=False)
    host = mount(w, LAB, OKLAB)
    lab, ok = (host.widget_for(pid) for pid in (LAB, OKLAB))
    assert lab.isVisible() and not ok.isVisible()
    w.lab_square.set_render_mode('oklab')
    lab.set_mode_locked(False)
    w.lab_square.set_shape('disc')
    w.lab_square.set_harmony_mode('triadic')
    lab_pages.sync_docked_lab_settings(w)
    assert lab.lab_square.render_mode == 'lab' and ok.lab_square.render_mode == 'oklab'
    assert lab.lab_square.shape == ok.lab_square.shape == 'disc'
    assert lab.lab_square.harmony_mode == ok.lab_square.harmony_mode == 'triadic'
    hint = (193.25, 68.5, 0.0)
    w._project_color(w.color_state.set_from('rgb', (0, 0, 0)), source='sync', hsv=hint)
    w._on_readout_mode_changed('hsv')
    ok.lab_square.set_color(221, 102, 13, block_signals=True)
    w.cfg.update(previewBoxPosition='bottom-left', showColorCompare=False)
    host.select_drop_page(OKLAB)
    assert ok.isVisible() and ok.preview.isVisible() and ok.lab_slider.isVisible()
    assert_color(ok, w.color_state.current)
    assert ok.preview.position_mode == 'bottom-left' and not ok.preview._compare_enabled
    assert ok.readout.isVisible() and ok.readout.spec == w.readout_lab.spec
    assert not ok.readout.geometry().intersects(ok.lab_slider.geometry())
    assert not ok.readout.geometry().intersects(ok.preview.geometry())
    w.cfg.update(showColorValueReadout=False, showPickerSwatches=False, showLabLightnessSlider=False)
    host.select_drop_page(LAB)
    assert lab.readout.isHidden() and lab.preview.isHidden() and lab.lab_slider.isHidden()


def test_readout_theme_slot_and_transparency_include_both_kinds_of_page(w):
    dock = mount(w, OKLAB).widget_for(OKLAB)
    floating = w._new_floating_lab_page(OKLAB)
    chrome = replace(w._floating_chrome, scale=1.5, swatch_shape='square', text='#decafe',
                     groove_border_color='#ab1234', groove_border_w=2, tab_style='ps')
    _apply_floating_panel_chrome(w, chrome)
    w.on_external_color_changed(10, 12, 197, 1)
    request_slot(dock.preview, 'bg')
    assert w.current_rgb == (10, 12, 197)
    dock.readout.set_mode('oklab', emit=True)
    request_transparent(dock.preview)
    for page in (dock, floating):
        assert page.preview.bg_transparent and page.preview.active_slot == 'bg'
        assert page.preview.bg_color == QColor(10, 12, 197)
        assert page.preview._swatch_shape == 'square'
        assert page.lab_slider._border_color == '#ab1234' and page.lab_slider.width() == 27
        assert page.readout._text_color == QColor('#decafe') and page.readout._corner_radius == 0
        assert page.readout.mode == w.readout_lab.mode == 'oklab'
        assert page.readout.spec == w.readout_lab.spec
    w.on_external_active_slot_changed(0)
    w.on_external_color_changed(11, 17, 201, 1)
    for page in (dock, floating):
        assert not page.preview.bg_transparent and page.preview.active_slot == 'fg'
        assert page.preview.bg_color == QColor(11, 17, 201)
        assert page.preview.fg_color == w.preview_box.fg_color


@pytest.mark.parametrize('attr,hide', [('lab_square', False), ('lab_slider', True)])
def test_drag_defers_write_and_finishes_even_when_hidden(w, attr, hide):
    dock = mount(w, OKLAB).widget_for(OKLAB)
    control = getattr(dock, attr)
    w.sync_thread = Mock(software_mode='csp')
    w.sync_thread.isRunning.return_value = True
    QTest.mousePress(control, Qt.MouseButton.LeftButton, pos=control.rect().center())
    assert lab_pages.standalone_lab_drags(w) == (control,)
    assert lab_pages.floating_lab_drags(w) == ()
    assert w.color_session.interacting
    w.sync_thread.write_color.assert_not_called()
    before = dock.lab_square.native_color_values()
    w._project_color(w.color_state.set_from('rgb', (14, 96, 193)), source='sync')
    assert dock.lab_square.native_color_values() == before
    if hide:
        dock.hide()
    else:
        QTest.mouseRelease(control, Qt.MouseButton.LeftButton, pos=control.rect().center())
    assert not w.color_session.interacting and not lab_pages.standalone_lab_drags(w)
    w.sync_thread.write_color.assert_called_once()
    dock.show()
    assert_color(dock, w.color_state.current)
