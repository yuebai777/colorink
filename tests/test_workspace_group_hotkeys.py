"""Group shortcuts use the live window and group, never a saved row number."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest


def group(front, back, key=None):
    result = {'name': 'Same', 'front': [front], 'back': [back], 'flipped': False}
    if key is not None:
        result['hotkey'] = key
    return result


def test_group_hotkey_schema_and_presets():
    from ui import workspace_float_pages as local
    from ui import workspace_presets as presets
    from ui.panels import flip, tree

    legacy = group('history', 'mixer')
    bound = group('picker', 'lab.visualizer', 'Ctrl+Alt+F7')
    assert flip.valid_groups([legacy, bound])
    assert flip.normalize([legacy, bound]) == [bound, legacy]
    assert 'hotkey' not in flip.normalize([dict(legacy, hotkey='')])[0]
    for bad in (1, None, [], {}, 'F7\nF8', 'x' * 1024):
        assert not flip.valid_groups([dict(legacy, hotkey=bad)])
    assert not flip.valid_groups([dict(bound, extra=True)])
    snap = presets.capture({flip.KEY: [bound, legacy]})
    _, saved = presets._decode(presets._encode('Main', snap))
    assert saved[flip.KEY] == [bound, legacy]
    cfg = {}
    presets.restore(cfg, saved)
    cfg[flip.KEY][0].pop('hotkey')
    assert saved[flip.KEY][0]['hotkey'] == 'Ctrl+Alt+F7'
    floating = {'tree': tree.Tabs(('history', 'mixer')).to_json(), 'spacing': 8,
                'tabs': True, 'onTop': True, 'groups': [dict(legacy, hotkey='X1')]}
    assert local._decode(local._encode('Float', floating))[1] == floating


def test_empty_bindings_do_not_enter_preset_or_live_config():
    from ui.panels import flip
    from ui.workspace_presets import capture, restore

    legacy = group('history', 'mixer')
    raw = {flip.KEY: [dict(legacy, hotkey='')],
           flip.FLOATS: {'history': {'tabs': False, 'spacing': 5, 'groups': [dict(legacy, hotkey=' ')]}}}
    cfg = {}
    restore(cfg, capture(raw))
    assert cfg[flip.KEY] == [legacy]
    assert cfg[flip.FLOATS]['history']['groups'] == [legacy]
    assert raw[flip.KEY][0]['hotkey'] == ''


@pytest.mark.parametrize('scenario', ['main', 'floating'])
def test_group_hotkeys_in_real_windows(tmp_path, scenario):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, __file__, scenario], cwd=root, timeout=90, capture_output=True, check=False,
        text=True, encoding='utf-8', errors='replace',
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONPATH=str(root),
                 APPDATA=str(tmp_path), PYTHONIOENCODING='utf-8'))
    assert result.returncode == 0, result.stdout[-1500:] + result.stderr[-2500:]


def main_scenario(w, keys, mouse):
    from core import config
    from ui.panels import flip
    from ui.workspace_presets import capture

    w.open_workspace()
    w.workspace_set_faces([group('history', 'mixer', 'F7'), group('sliders.hsv', 'sliders.hsl', 'X1')])
    with patch.object(w.settings_sidebar, 'refresh_floating_hotkeys_ui') as refresh:
        w.finish_workspace()
        assert refresh.called
    assert 'F7' in keys and 'X1' in mouse
    saved = capture(w.cfg)
    old = keys['F7']
    with patch('ui.window.hotkey_mixin.capture_active', return_value=True):
        w.on_hotkey_triggered(old)
        w.on_hotkey_triggered(mouse['X1'])
        with patch.object(w, 'toggle_lab_global') as toggle:
            w.on_hotkey_triggered('toggleLabGlobalKey')
            toggle.assert_not_called()
    assert w.cfg[flip.KEY] == saved[flip.KEY]
    # Native panel drags may reorder groups without a hook refresh.
    w.cfg[flip.KEY] = flip.follow_order(w.cfg[flip.KEY], ('sliders.hsv', 'history'))
    w.cfg[flip.KEY][1]['name'] = 'Renamed'
    with patch.object(w, 'update_hotkey_bindings') as rebind:
        w.on_hotkey_triggered(old)
        assert [g['flipped'] for g in w.cfg[flip.KEY]] == [False, True]
        w.on_hotkey_triggered(mouse['X1'])
        assert [g['flipped'] for g in w.cfg[flip.KEY]] == [True, True]
        rebind.assert_not_called()
    assert config.load_hotkey_config()[flip.KEY] == w.cfg[flip.KEY]
    w.open_workspace()
    assert not w.set_workspace_flip_hotkey(None, 0, 'F8')
    w.workspace_set_faces(w.cfg[flip.KEY][1:])
    w.on_hotkey_triggered(old)
    assert w.cfg[flip.KEY][0]['flipped']
    with patch.object(w.settings_sidebar, 'refresh_floating_hotkeys_ui') as refresh:
        w.finish_workspace(cancel=True)
        assert refresh.called
    assert 'X1' in mouse and 'F7' in keys and len(w.cfg[flip.KEY]) == 2
    w.open_workspace()
    w.workspace_set_faces(w.cfg[flip.KEY][:1])
    w.finish_workspace()
    assert 'F7' not in keys
    w.on_hotkey_triggered(old)
    assert w.cfg[flip.KEY][0]['flipped']
    w.workspace_apply(saved)
    w.on_hotkey_triggered(old)  # Queued event from the previous registration.
    assert w.cfg[flip.KEY] == saved[flip.KEY]
    w.on_hotkey_triggered(keys['F7'])
    assert w.cfg[flip.KEY][0]['flipped']
    assert w.set_workspace_flip_hotkey(None, 0, '')
    assert 'hotkey' not in w.cfg[flip.KEY][0]
    assert 'hotkey' not in config.load_hotkey_config()[flip.KEY][0]
    w.update_hotkey_bindings()
    assert 'F7' not in keys
    w.workspace_apply(capture({}))
    assert 'X1' not in mouse and flip.KEY not in w.cfg
    w.workspace_set_faces([group('history', 'mixer', 'F9')])
    assert 'F9' in keys
    assert not w.set_workspace_flip_hotkey(None, -1, 'F10')
    assert not w.set_workspace_flip_hotkey(None, 0, None)
    w.workspace_set_faces([])
    assert 'F9' not in keys


def floating_scenario(w, keys, mouse):
    from PyQt6.QtCore import QPoint

    from core import config
    from ui.panels import flip
    from ui.workspace_presets import _decode, _encode, capture

    for pid, other, value in [('history', 'sliders.rgb', 'X2'), ('mixer', 'sliders.vhsv', 'F8')]:
        assert w.float_panel(pid, position=QPoint(300, 100))
        win = w.floating_windows()[pid]
        editor = w.open_workspace(win)
        editor.select(3)
        editor.flips.add_group()
        editor.flips.put(0, 'front', pid)
        editor.flips.put(0, 'back', other)
        w.finish_workspace(win)
        assert w.set_workspace_flip_hotkey(win, 0, value)
        assert w.cfg[flip.FLOATS][win.panel_id]['groups'][0]['hotkey'] == value
        assert win._workspace_options['groups'][0]['hotkey'] == value
        assert config.load_hotkey_config()[flip.FLOATS][win.panel_id]['groups'][0]['hotkey'] == value
    a, b = (w.floating_windows()[p] for p in ('history', 'mixer'))
    w._save_floating_state()
    w.cfg = config.load_hotkey_config()
    # Startup order may leave the options only in the persisted records.
    del a._workspace_options, b._workspace_options
    w.update_hotkey_bindings()
    assert 'X2' in mouse and 'F8' in keys
    a._workspace_options = None
    saved = capture(w.cfg)
    assert _decode(_encode('Both', saved))[1] == saved
    w.on_hotkey_triggered(mouse['X2'])
    assert a.panel_host.visible_panels() == ('sliders.rgb',)
    assert b.panel_host.visible_panels() == ('mixer',)
    w.on_hotkey_triggered(keys['F8'])
    assert b.panel_host.visible_panels() == ('sliders.vhsv',)
    assert a.panel_host.visible_panels() == ('sliders.rgb',)
    e = w.open_workspace(a)
    w.on_hotkey_triggered(mouse['X2'])
    assert a.panel_host.visible_panels() == ('sliders.rgb',)
    snap = e.session.workspace_float_snapshot()
    snap['groups'][0]['hotkey'] = 'F9'
    assert e.session.workspace_float_apply(snap)
    w.open_workspace(b)
    with patch.object(w.settings_sidebar, 'refresh_floating_hotkeys_ui') as refresh:
        w.finish_workspace(a, cancel=True)
        assert refresh.called
    assert 'X2' in mouse and 'F9' not in keys
    assert not w.set_workspace_flip_hotkey(b, 0, 'F10')
    w.open_workspace()
    w.workspace_set_faces([group('picker', 'lab.visualizer', 'F10')])
    with patch.object(w.settings_sidebar, 'refresh_floating_hotkeys_ui') as refresh:
        w.finish_workspace()
        refresh.assert_called_once()
    assert 'F10' in keys
    w.finish_workspace(b)
    e = w.open_workspace(a)
    assert e.session.workspace_float_apply(snap)
    w.finish_workspace(a)
    assert 'X2' not in mouse and 'F9' in keys
    assert w.set_workspace_flip_hotkey(a, 0, '')
    w._save_floating_state()
    assert 'hotkey' not in w.cfg[flip.FLOATS][a.panel_id]['groups'][0]
    old = keys['F8']
    w.open_workspace(a)
    w.close_floating_workspace(b)
    assert 'F8' not in keys and not w.set_workspace_flip_hotkey(b, 0, 'F7')
    w.finish_workspace(a)
    w.workspace_apply(saved)
    restored = w.floating_windows()['mixer']
    assert restored is not b
    w.on_hotkey_triggered(old)
    assert restored.panel_host.visible_panels() == ('mixer',)
    w.on_hotkey_triggered(keys['F8'])
    assert restored.panel_host.visible_panels() == ('sliders.vhsv',)
    # A one-sided group must not cause automatic recovery to flip its neighbour.
    e = w.open_workspace(restored)
    snap = e.session.workspace_float_snapshot()
    snap['groups'] = [{'name': 'Same', 'front': [], 'back': ['mixer'], 'flipped': False, 'hotkey': 'F7'},
                      {'name': 'Same', 'front': ['sliders.vhsv'], 'back': [], 'flipped': False, 'hotkey': 'F8'}]
    assert e.session.workspace_float_apply(snap)
    w.finish_workspace(restored)
    w.on_hotkey_triggered(keys['F8'])
    assert restored.panel_host.visible_panels() == ('sliders.vhsv',)
    w.on_hotkey_triggered(keys['F7'])
    assert set(restored.panel_host.visible_panels()) == {'sliders.vhsv', 'mixer'}
    w.on_hotkey_triggered(keys['F8'])
    assert restored.panel_host.visible_panels() == ('mixer',)
    with patch.object(w.settings_sidebar, 'refresh_floating_hotkeys_ui') as refresh:
        w.close_floating_workspace(restored)
        refresh.assert_called_once()
    w.workspace_apply(capture({}))
    assert 'F8' not in keys and 'X2' not in mouse


if __name__ == '__main__':
    from PyQt6.QtCore import QEvent, QTimer
    from PyQt6.QtWidgets import QApplication

    from core import config
    from ui.main_window import MainWindow

    app = QApplication([])
    cfg = config.default_hotkey_config()
    cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, panelDrag=False,
               showSlidersRGB=False, showSlidersVHSV=False, showSlidersHistory=True, showSlidersMixer=True)
    config.save_hotkey_config(cfg)
    keys, mouse = {}, {}
    with (patch('core.memory_sync.MemorySyncThread.start'),
          patch('core.global_hotkeys.bind_hotkey', lambda slot, key, **kw: keys.update({key: slot})),
          patch('core.global_hotkeys.bind_mouse_hotkey', lambda slot, key: mouse.update({key: slot})),
          patch('core.global_hotkeys.unbind_all', lambda: (keys.clear(), mouse.clear()))):
        w = MainWindow()
        w.show()
        app.processEvents()
        (main_scenario if sys.argv[1] == 'main' else floating_scenario)(w, keys, mouse)
        for timer in w.findChildren(QTimer):
            timer.stop()
        w.hide()
        w.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
