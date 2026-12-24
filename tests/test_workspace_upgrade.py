"""Upgrade anonymous release data in fresh, offscreen MainWindow processes.

Fixtures retain the old window file, workspace defaults and only the changed
keys per scenario. COLORINK_VERIFY_RELEASES=1 also runs the original writers
and checks these projections against their full files; otherwise no Git needed.
"""

import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
RELEASES = {
    '1.8.29': ('1c53824240f174253ebb57b9f2856d66c855aeaf', 9),
    '1.8.28': ('685548e25818d0ffdfbdadd75ab745808ff3ae85', 8),
}
V9 = {'showColorWheel': True, 'showLabVisualizer': True, 'hideWheelAffectsFloating': False,
          'showPickerSwatches': True, 'showSlidersSwatchBar': False, 'orderSlidersSwatchBar': 0}
PAGES = (('history', 'sliders.oklab'), ('sliders.hsv', 'mixer', 'sliders.oklch'))


@pytest.fixture(params=RELEASES)
def release(request, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    return request.param


def _on_disk(tmp_path):
    return json.loads((tmp_path / 'Colorink' / 'hotkey-config.json').read_text(encoding='utf-8'))


def _install(version, case, tmp_path):
    commit, schema = RELEASES[version]
    fixture = ROOT / 'tests' / 'fixtures' / f'workspace_upgrade_{version}.json'
    sample = json.loads(fixture.read_text(encoding='utf-8'))
    old = sample['default'] | sample[case]
    assert old['schemaVersion'] == schema and 'workspaceView' not in old
    assert old.keys().isdisjoint(V9) if schema == 8 else V9.keys() <= old.keys()
    if os.getenv('COLORINK_VERIFY_RELEASES') == '1':
        archive = tmp_path / 'release.zip'
        subprocess.run(['git', 'archive', '--format=zip', f'--output={archive}', commit,
                        '--', 'core/*.py', 'ui/*.py'], cwd=ROOT, check=True)
        _run(archive, tmp_path, case, version)
        full = _on_disk(tmp_path)
        assert {k: full[k] for k in old} == old
    else:
        folder = tmp_path / 'Colorink'
        folder.mkdir()
        (folder / 'hotkey-config.json').write_text(json.dumps(old), encoding='utf-8')
        (folder / 'window-config.json').write_text(json.dumps(sample['window']), encoding='utf-8')
    return old, sample['window']


@pytest.mark.parametrize('case', ['default', 'tabs', 'detached'])
def test_workspace_upgrade(release, case, tmp_path):
    from core import config
    from ui.panels import layout_codec

    old, geometry = _install(release, case, tmp_path)
    expected = V9 | deepcopy(old) | {'schemaVersion': config.CONFIG_SCHEMA_VERSION, 'workspaceView': 'wheel'}
    loaded = config.load_hotkey_config()
    assert {k: loaded[k] for k in expected} == expected
    assert config.load_window_config() == geometry
    assert layout_codec.valid_snapshot(layout_codec.capture(loaded))

    originals = {name: (tmp_path / 'Colorink' / name).read_bytes()
                 for name in (config.HOTKEY_CFG_NAME, config.CFG_NAME)}
    _run(ROOT, tmp_path, case, 'save')
    expected['panelDrag'] = False  # the legacy grip preference is now an edit session
    backup = tmp_path / 'Colorink' / 'before-workspace'
    assert {p.name: p.read_bytes() for p in backup.iterdir()} == originals
    # A saved v8 stack gains a hidden return slot, not a visible swatch bar.
    if case == 'detached' and old['schemaVersion'] == 8:
        expected['panelLayout']['root']['children'].append({'kind': 'leaf', 'panel': 'swatch_bar'})
    # Saved v8/v9 stacks also gain hidden return slots for Phase 4 tool panels.
    if case == 'detached':
        for pid in ('shading_ramp', 'mixing_pad'):
            expected['panelLayout']['root']['children'].append({'kind': 'leaf', 'panel': pid})
    saved = _on_disk(tmp_path)
    assert saved['schemaVersion'] == config.CONFIG_SCHEMA_VERSION and saved['workspaceView'] == 'wheel'
    reopened = config.load_hotkey_config()
    assert {k: reopened[k] for k in expected} == expected
    assert config.load_window_config()['width'] == geometry['width']
    assert layout_codec.valid_snapshot(layout_codec.capture(reopened))
    _run(ROOT, tmp_path, case, 'reopen')
    assert config.load_window_config()['width'] == geometry['width']


def test_untouched_startup_preserves_floating_tab(release, tmp_path):
    """Explicitly saving the live tree masks a stray write during startup."""
    old, _ = _install(release, 'detached', tmp_path)
    _run(ROOT, tmp_path, 'detached', 'reopen')
    assert _on_disk(tmp_path)['floatingPanels'] == old['floatingPanels']
    _run(ROOT, tmp_path, 'detached', 'reopen')
    assert _on_disk(tmp_path)['floatingPanels'] == old['floatingPanels']


def _run(source, appdata, case, action):
    # -I keeps the working tree off the release interpreter's import path.
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-X', 'utf8', '-X', 'faulthandler', __file__, source, case, action],
        cwd=appdata, env=dict(os.environ, APPDATA=str(appdata), LOCALAPPDATA=str(appdata),
                             QT_QPA_PLATFORM='offscreen'),
        check=False, capture_output=True, encoding='utf-8', errors='replace', timeout=60,
    )
    assert result.returncode == 0, (action, result.stdout, result.stderr[-4000:])


def _write_release(version, case):
    """Only the input choices/geometry are synthetic. Use the old writers."""
    from core import config, updater
    from ui.panels import registry, tree
    from ui.wheel_float import FloatingWheelPage
    from ui.window.floating_mixin import FloatingPanelsMixin
    from ui.window.panels_mixin import PanelProviderMixin
    from ui.window.picker_drop import PickerDropController
    from ui.window.tray_mixin import TrayMixin

    assert updater.APP_VERSION == version
    owner = PanelProviderMixin()
    cfg = owner.cfg = config.load_hotkey_config()
    assert cfg == config.default_hotkey_config()
    TrayMixin.save_window_geometry(SimpleNamespace(
        x=lambda: 35, y=lambda: 45, width=lambda: 360, height=lambda: 720))
    if case == 'tabs':
        cfg.update(slidersTabs=True, panelDrag=True, colorSpaceModule='rgb',
                   wheelModuleOrder=['lch', 'rgb', 'hsv', 'vhsv', 'hls'],
                   wheelModuleTabs=['lch', 'rgb'], labVisualizerOrder=['oklab', 'lab'],
                   visualizerMode='oklab', toggleSliderTabGlobalKey='Ctrl+Alt+7')
        owner.save_panel_layout(tree.Tabs((), 1, PAGES))
    elif case == 'detached':
        if config.CONFIG_SCHEMA_VERSION == 9:
            cfg.update(showPickerSwatches=False, showSlidersSwatchBar=True)
        # HSV has moved to a dock. History and mixer still have return slots.
        ids = [registry.panel_id_for_group(g) for g in config.sorted_slider_groups(cfg) if g != 'HSV']
        owner.save_panel_layout(tree.Split(tree.VERTICAL, tuple(map(tree.Leaf, ids)),
                                           resizable=False, spacing=8))
        hosts = {'top': SimpleNamespace(tree=lambda: tree.Leaf('sliders.hsv')),
                 'right': SimpleNamespace(tree=lambda: tree.Leaf('wheel.rgb'))}
        PickerDropController.save_into_config(SimpleNamespace(owner=owner, _hosts=hosts))
        config.set_floating_window_hotkey_field(cfg, 'history', 'follow_global_slider_tab', True)
        config.set_floating_window_hotkey_field(cfg, 'wheel.lch', 'lab_key', 'Ctrl+Alt+8')
        page = SimpleNamespace(owner=owner, panel_id='wheel.lch')
        for key, value in {'view': 'lab', 'swatches': False, 'buttons': False}.items():
            FloatingWheelPage._remember(page, key, value)
        group = Mock(panel_ids=('history', 'mixer'), _user_resized=True)
        group.geometry_record.return_value = (20, 40, 340, 380)
        group.always_on_top.return_value = False
        group.tree.return_value = tree.Tabs(group.panel_ids, 1)
        wheel = Mock(panel_ids=('wheel.lch',), _user_resized=True)
        wheel.geometry_record.return_value = (400, 50, 350, 410)
        wheel.always_on_top.return_value = True
        owner.floating_windows = lambda: {'history': group, 'mixer': group, 'wheel.lch': wheel}
        FloatingPanelsMixin._save_floating_state(owner)
        return
    config.save_hotkey_config(cfg)


def _check_window(w, case):
    from ui.panels import tree

    assert w.cfg['workspaceView'] == 'wheel'
    host = w.panel_host
    if case == 'default':
        assert w.picker_tab_bar.tab_keys() == ['hsv', 'vhsv', 'hls', 'rgb', 'lch']
        assert 'panelLayout' not in w.cfg and not w.picker_drop.has_any_docks()
        assert not w.floating_windows()
        assert host.visible_panels() == (
            'sliders.hsv', 'sliders.oklab', 'sliders.oklch', 'history', 'mixer')
    elif case == 'tabs':
        assert w.picker_tab_bar.tab_keys() == ['lch', 'rgb']
        assert w.picker_tab_bar.current_key() == 'rgb'
        assert host.tree() == tree.Tabs((), 1, PAGES), host.tree()
    else:
        assert w.picker_tab_bar.tab_keys() == ['hsv', 'vhsv', 'hls']
        for slot, pid in [('top', 'sliders.hsv'), ('right', 'wheel.rgb')]:
            dock = getattr(w.picker_drop, slot + '_host')
            assert dock.widget_for(pid) is w.panel_widget(pid) and pid not in host.layout_ids()
        floats = w.floating_windows()
        assert set(floats) == {'history', 'mixer', 'wheel.lch'}
        group = floats['history']
        assert group is floats['mixer'] and not group.always_on_top()
        assert group.tree() == tree.Tabs(('history', 'mixer'), 1), group.tree()
        for pid in ('history', 'mixer'):
            assert pid in host.layout_ids() and host.widget_for(pid) is None
            assert w.panel_widget(pid).window() is group
        page = w._floating_wheel_pages['wheel.lch']
        assert page.window() is floats['wheel.lch']
        # The old 'view: lab' must not resurrect a second, implicit plane.
        assert page.panel.isVisible() and not hasattr(page, 'lab_host')
        assert not page.show_swatches and page.sv_lock_btn.isHidden()
        assert not page.window().title_bar.face_buttons.isVisible()
        assert ('swatch_bar' in host.visible_panels()) == w.cfg['showSlidersSwatchBar']


def _open_workspace(case, save):
    from PyQt6.QtCore import QEvent, QThreadPool, QTimer
    from PyQt6.QtWidgets import QApplication

    from core import config
    from ui.main_window import MainWindow

    app = QApplication([])
    # Follow the startup steps in main.py without running OS integration.
    startup = config.load_startup_config()
    if startup.get('panelDrag'):
        config.save_hotkey_config(startup | {'panelDrag': False})
    with patch.multiple(MainWindow, init_memory_sync=Mock(), init_hotkeys=Mock(),
                        init_foreground_tracker=Mock(), init_tray=Mock(),
                        _ensure_os_resume_notifications=Mock()):
        w = MainWindow()
        try:
            w.show()
            for _ in range(4):
                app.processEvents()
            _check_window(w, case)
            if save:
                if case != 'default':
                    w.save_panel_layout(w.panel_host.tree())
                w.picker_drop.save_into_config()
                w._save_floating_state()
            w._flush_module_config_save()
            w.save_window_geometry()
        finally:
            # Detached pages own rendering pools outside the main window.
            app.removeEventFilter(w)
            for timer in w.findChildren(QTimer):
                timer.stop()
            w.hide()
            app.processEvents()
            for top in app.topLevelWidgets():
                for pool in top.findChildren(QThreadPool):
                    assert pool.waitForDone(10000)
            w.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == '__main__':
    source, case, action = sys.argv[1:]
    assert Path(os.environ['APPDATA']) == Path.cwd()
    sys.path.insert(0, source)  # -I excludes both the caller's cwd and PYTHONPATH.
    if action in RELEASES:
        _write_release(action, case)
    else:
        _open_workspace(case, save=action == 'save')
