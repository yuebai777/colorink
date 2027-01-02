"""Switching the slider presentation must not evict independent main-host wheels."""
# ruff: noqa: F811  -- parameters request shared pytest fixtures by name.
import os
import subprocess
import sys
from pathlib import Path

from core import config
from ui.panels import store, tree

from .test_settings_window import qapp, sidebar, stub_main_window  # noqa: F401


def test_switch_preserves_main_wheels_in_editor(tmp_path):
    result = subprocess.run(
        [sys.executable, '-B', '-c', _SCENARIO], cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                 PYTHONIOENCODING='utf-8'),
        check=False, capture_output=True, encoding='utf-8', errors='replace', timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]


_SCENARIO = r'''
from unittest.mock import patch
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QTabWidget
from core import config
from ui.main_window import MainWindow
from ui.panels import rearrange, store
from ui.workspace_presets import capture, _decode, _encode

app = QApplication([])
cfg = config.default_hotkey_config()
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, slidersTabs=False,
           showSlidersHSV=True, showSlidersHistory=True, showSlidersMixer=True)
config.save_hotkey_config(cfg)
with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
    w = MainWindow()
    w.show()
    app.processEvents()
    wheels = ('wheel.rgb', 'wheel.lch')
    assert w.picker_drop.apply_panel_drop(wheels, rearrange.WINDOW_BOTTOM)
    assert w.picker_drop.apply_panel_drop(('wheel.hls',), rearrange.RIGHT)
    editor = w.open_workspace()
    editor.select(1)
    switch = editor.pages.currentWidget().cb_sliders_tabs

    def check(tabs):
        app.processEvents()
        assert w.cfg['slidersTabs'] is tabs
        ids = w.panel_host.tree().panels()
        for pid in wheels:
            assert ids.count(pid) == 1, (tabs, ids)
            assert w.panel_host.widget_for(pid) is w.panel_widget(pid)
            assert w.wheel_stack.indexOf(w.panel_widget(pid)) == -1
        assert bool(w.panel_host.findChildren(QTabWidget)) is tabs
        assert w.picker_drop.owns_panel('wheel.hls') and 'wheel.hls' not in ids
        saved = config.load_hotkey_config()
        assert saved['wheelModuleTabs'] == ['hsv', 'vhsv']
        assert saved['colorSpaceModule'] == 'hsv'
        snapshot = capture(saved)
        assert _decode(_encode('wheels', snapshot))[1] == snapshot
        assert store.load_optional_from(saved, 'tabs' if tabs else 'stack').panels() == ids

    check(False)
    switch.click()
    check(True)
    editor.undo.click()
    check(False)
    switch.click()
    check(True)
    switch.click()
    check(False)
    editor.done.click()
    check(False)
    for timer in w.findChildren(QTimer):
        timer.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''


def test_switch_from_saved_tabs_uses_latest_layout(sidebar):
    # The settings page may predate the drag, and a wheel may share a tab page.
    live = config.load_hotkey_config()
    live.update(slidersTabs=True, wheelModuleTabs=['hsv'],
                pickerDocks={'left': store.dump(tree.Leaf('wheel.hls'))},
                floatingPanels={'wheel.vhsv': [50, 20, 220, 220]})
    pages = tree.Tabs((), 1, (('wheel.rgb', 'history'), ('mixer', 'wheel.lch')))
    store.save_into(live, pages, 'tabs')
    config.save_hotkey_config(live)

    sidebar._save_workspace(slidersTabs=False)

    saved = config.load_hotkey_config()
    root = store.load_optional_from(saved, 'stack')
    assert root is not None
    assert [p for p in root.panels() if p.startswith('wheel.')] == ['wheel.rgb', 'wheel.lch']
    assert saved == dict(live, slidersTabs=False, panelLayout=saved['panelLayout'])
    sidebar.reset_panel_arrangement()
    assert store.CONFIG_KEY not in config.load_hotkey_config()


def test_wheel_split_survives_when_no_slider_tabs_are_visible(sidebar):
    live = config.load_hotkey_config()
    for group in config.SLIDER_GROUPS:
        live[f'showSliders{group}'] = False
    wheels = tree.Split(tree.HORIZONTAL, (tree.Leaf('wheel.hls'), tree.Leaf('wheel.lch')), (.3, .7))
    store.save_into(live, tree.Split(tree.VERTICAL, (wheels, tree.Leaf('history'))), 'stack')
    config.save_hotkey_config(live)

    sidebar._save_workspace(slidersTabs=True)

    assert store.load_optional_from(config.load_hotkey_config(), 'tabs') == wheels


def test_switch_without_main_wheels_does_not_replace_dragged_slider_layout(sidebar):
    live = config.load_hotkey_config()
    live['pickerDocks'] = {'top': store.dump(tree.Leaf('wheel.rgb'))}
    store.save_into(live, tree.Tabs(('mixer', 'history'), 1), 'stack')
    config.save_hotkey_config(live)

    sidebar._save_workspace(slidersTabs=True)
    assert config.load_hotkey_config() == dict(live, slidersTabs=True)
    sidebar._save_workspace(slidersTabs=False)
    assert config.load_hotkey_config() == live


def test_switch_replaces_slider_branch_without_moving_side_wheel(sidebar):
    live = config.load_hotkey_config()
    column = tree.Split(tree.VERTICAL, (tree.Leaf('history'), tree.Leaf('mixer')))
    side = tree.Leaf('wheel.lch')
    store.save_into(live, tree.Split(tree.HORIZONTAL, (column, side), (.6, .4)), 'stack')
    config.save_hotkey_config(live)

    sidebar._save_workspace(slidersTabs=True)

    root = store.load_optional_from(config.load_hotkey_config(), 'tabs')
    assert root.orientation == tree.HORIZONTAL and root.sizes == (.6, .4)
    assert isinstance(root.children[0], tree.Tabs)
    assert root.children[1] == side


def test_single_page_after_dock_exclusion_remains_exportable(sidebar):
    from ui.workspace_presets import _decode, _encode, capture

    live = config.load_hotkey_config()
    for group in config.SLIDER_GROUPS:
        live[f'showSliders{group}'] = group in ('HSV', 'History', 'Mixer')
    live['pickerDocks'] = {'top': store.dump(tree.Leaf('mixer'))}
    store.save_into(live, tree.Leaf('wheel.lch'), 'stack')
    config.save_hotkey_config(live)

    sidebar._save_workspace(slidersTabs=True)

    snap = capture(config.load_hotkey_config())
    assert _decode(_encode('portable', snap))[1] == snap
    assert store.load_optional_from(snap, 'tabs').panels() == ('wheel.lch', 'sliders.hsv', 'history')
