"""App-lifetime disk ownership, restore handoff and packaged palette dependencies."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from core import config


_APP = '''
import json
from pathlib import Path
from PyQt6.QtWidgets import QApplication, QMessageBox
from scripts.bench_open_latency import isolate
from core import config, autostart
from ui.main_window import MainWindow
app = QApplication([])
isolate(MainWindow)
autostart.is_autostart_supported = lambda: False
MainWindow.init_foreground_tracker = lambda self: None
root = Path(config.get_user_data_dir())
hk, win = root/config.HOTKEY_CFG_NAME, root/config.CFG_NAME
cfg = config.load_startup_config()
config.start_config_writer()
w = MainWindow(cfg)
w.show()
app.processEvents()
errors = []
QMessageBox.warning = lambda *args: errors.append(str(args[-1]))
'''


def _child(home, code):
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    env.update({k: str(home) for k in ('APPDATA', 'LOCALAPPDATA', 'USERPROFILE', 'TEMP', 'TMP', 'TMPDIR')})
    p = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True)
    assert p.returncode == 0, p.stderr.decode(errors='replace')[-2000:]
    return p.stdout


def _seed(tmp_path):
    root = tmp_path / 'Colorink'
    root.mkdir()
    cfg = dict(config.default_hotkey_config(), pickerZoom=6, language='zh', panelDrag=False,
               onlyShowInCsp=False, hideOnPopupMenu=False, companionAutoPrompt=False,
               schemaVersion=10, workspaceView='wheel')
    (root/config.HOTKEY_CFG_NAME).write_text(json.dumps(cfg))
    (root/config.CFG_NAME).write_text('{"width":320,"extension":9}')
    return root


def _read(home):
    return json.loads(_child(home, '''
import json
from pathlib import Path
from core import config
root = Path(config.get_user_data_dir())
print(json.dumps([json.loads((root/key).read_bytes()) for key in (config.HOTKEY_CFG_NAME,config.CFG_NAME)]))
'''))


@pytest.mark.parametrize('handoff', ['tray', 'update'])
def test_restore_button_owns_disk_through_handoff(tmp_path, handoff):
    root = _seed(tmp_path)
    backup = root/'before-workspace'
    backup.mkdir()
    (backup/config.HOTKEY_CFG_NAME).write_text('{"pickerZoom":15,"language":"en","extra":42}')
    (backup/config.CFG_NAME).write_text('{"width":297}')
    _child(tmp_path, _APP + f'handoff = {handoff!r}\n' + '''
assert w.cfg['pickerZoom']==6 and w.cfg['language']=='zh'
s = w.settings_sidebar
s.nav.setCurrentRow(6)
confirmed = []
QMessageBox.question = lambda *a: QMessageBox.StandardButton.Yes
QMessageBox.information = lambda *a: confirmed.append(True)
s.btn_restore_ws_backup.click()
assert confirmed == [True] and not errors, errors
assert json.loads(hk.read_bytes())['extra']==42
# Even a delayed callback from the live pre-restart model cannot take ownership.
config.save_hotkey_config(w.cfg)
w.save_window_geometry()
if handoff == 'tray':
    w.tray_full_quit_action.trigger()
    raise AssertionError(errors)
s._flush_state_before_update()
assert not errors and w._exiting
w._finish_quit(prepared=True)
''')
    assert _read(tmp_path) == [{'pickerZoom': 15, 'language': 'en', 'extra': 42}, {'width': 297}]


@pytest.mark.parametrize('version', [10, 11])
@pytest.mark.parametrize('dirty', [False, True])
def test_no_prior_failure_external_change_at_exit(tmp_path, version, dirty):
    _seed(tmp_path)
    external = dict(schemaVersion=version, pickerZoom=15, extra=42, drawingStartupPaths=['D:/paint.exe'])
    _child(tmp_path, _APP + f'external={external!r}\ndirty={dirty}\n' + '''
hk.write_text(json.dumps(external))
if dirty:
    w.cfg['pickerZoom']=12
w.tray_full_quit_action.trigger()
assert dirty and not w._exiting and 'conflict' in str(errors), errors
assert config.load_hotkey_config()['pickerZoom']==12
assert json.loads(hk.read_bytes())==external
(root/'conflict').write_text(str(errors))
from tests.qt_cleanup import destroy_window
destroy_window(w)
''')
    assert _read(tmp_path)[0] == external
    assert (tmp_path/'Colorink'/'conflict').exists() == dirty


def test_clean_exit_does_not_publish_normalized_defaults(tmp_path):
    root = _seed(tmp_path)
    paths = [root/config.HOTKEY_CFG_NAME, root/config.CFG_NAME]
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]
    _child(tmp_path, _APP + '''
w.tray_full_quit_action.trigger()
raise AssertionError(errors)
''')
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths] == before


@pytest.fixture
def live(tmp_path, monkeypatch):
    root = _seed(tmp_path)
    monkeypatch.setattr(config, 'get_user_data_dir', lambda: str(root))
    monkeypatch.setattr(config, '_writer', config.ConfigWriter())
    config.load_startup_config()
    config.load_window_config()
    backup = root/'before-workspace'
    backup.mkdir()
    (backup/config.HOTKEY_CFG_NAME).write_bytes(b'{"extra":42}')
    (backup/config.CFG_NAME).write_bytes(b'{"width":297}')
    return root


@pytest.mark.parametrize('name', [config.HOTKEY_CFG_NAME, config.CFG_NAME])
def test_restore_failure_keeps_pair_and_allows_further_edits(live, name, monkeypatch):
    paths = [live/config.HOTKEY_CFG_NAME, live/config.CFG_NAME]
    before = [p.read_bytes() for p in paths]
    write = config._atomic_write_bytes
    def fail(path, data):
        if path == live/name:
            raise PermissionError('blocked replace')
        write(path, data)
    with monkeypatch.context() as patch:
        patch.setattr(config, '_atomic_write_bytes', fail)
        assert not config.restore_before_workspace_backup()[0]
    assert [p.read_bytes() for p in paths] == before
    assert [(live/'before-restore'/p.name).read_bytes() for p in paths] == before
    config.save_hotkey_config_checked({'new': 5})
    assert json.loads(paths[0].read_bytes())['new'] == 5


def test_restore_drains_inflight_and_closes_admission(live, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    write = config._atomic_write_json
    def blocked(path, data):
        entered.set()
        assert release.wait(10)
        return write(path, data)
    monkeypatch.setattr(config, '_atomic_write_json', blocked)
    config.save_hotkey_config({'revision': 2})
    assert entered.wait(10)
    writer = config._writer
    flush = writer.flush
    closed = []
    def drain(*args, **kwargs):
        closed.append(writer._collector is not None or writer.frozen)
        release.set()
        return flush(*args, **kwargs)
    monkeypatch.setattr(writer, 'flush', drain)
    assert config.restore_before_workspace_backup()[0]
    assert closed and all(closed)
    assert json.loads((live/'before-restore'/config.HOTKEY_CFG_NAME).read_bytes())['revision'] == 2
    with pytest.raises(RuntimeError):
        config.save_hotkey_config_checked({'stale': True})


@pytest.mark.parametrize('external', [b'{invalid', b'{"schemaVersion":11}', b'{"schemaVersion":10,"extra":42}'])
@pytest.mark.parametrize('name', [config.HOTKEY_CFG_NAME, config.CFG_NAME])
def test_ordinary_save_checks_first_and_subsequent_baselines(live, external, name):
    path = live/name
    config._writer.submit(path, {'local': 1}, checked=True)
    path.write_bytes(external)
    config._writer.submit(path, {'local': 2})
    with pytest.raises(config.ConfigConflictError):
        config._writer.flush()
    assert path.read_bytes() == external
    assert config._writer.pending(path)['local'] == 2
    config._writer.retry(path)
    with pytest.raises(config.ConfigConflictError):
        config._writer.flush()
    assert path.read_bytes() == external


def test_two_processes_cannot_both_publish_from_one_read(tmp_path):
    _seed(tmp_path)
    code = '''
from core import config
import sys
cfg = config.load_startup_config()
config.start_config_writer()
print('ready', flush=True)
cfg['client']=input()
try:
    config.save_hotkey_config_checked(cfg)
except config.ConfigConflictError:
    print('conflict')
else:
    print(cfg['client'])
'''
    env = dict(os.environ, APPDATA=str(tmp_path))
    clients = [subprocess.Popen([sys.executable, '-c', code], env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    for p in clients:
        assert p.stdout.readline().strip() == 'ready'
    for i, p in enumerate(clients):
        p.stdin.write(str(i)+'\n')
        p.stdin.flush()
    results = [p.communicate()[0].strip() for p in clients]
    assert all(p.returncode == 0 for p in clients)
    assert sorted(results) == [_read(tmp_path)[0]['client'], 'conflict']


@pytest.mark.parametrize('spec', ['Colorink.spec', 'Colorink Onefile.spec'])
def test_palette_dependencies_are_not_stripped(spec):
    text = (Path(__file__).parents[1]/spec).read_text(encoding='utf8')
    assert "'numpy.random'" not in text and "'numpy/random/'" not in text


def test_registry_failure_cannot_roll_back_over_a_new_client(live, monkeypatch):
    from core import drawing_startup
    path = live/config.HOTKEY_CFG_NAME
    external = b'{"schemaVersion":11,"extra":42}'
    monkeypatch.setattr(drawing_startup, '_prepare', lambda *a: None)
    monkeypatch.setattr(drawing_startup.autostart, 'is_autostart_supported', lambda: False)
    def refuse(*args, **kwargs):
        path.write_bytes(external)
        return False
    monkeypatch.setattr(drawing_startup.autostart, 'apply_autostart', refuse)
    with pytest.raises(drawing_startup.StartupError):
        drawing_startup._apply({'openAtLogin': True}, explicit=True, save=(path, path.read_bytes()))
    assert path.read_bytes() == external


def test_normal_save_runs_checks_and_fsync_off_ui(live, monkeypatch):
    threads = []
    read, sync = config._read_if_present, os.fsync
    def track(fn):
        def recorded(*args):
            threads.append((fn, threading.current_thread()))
            return fn(*args)
        return recorded
    monkeypatch.setattr(config, '_read_if_present', track(read))
    monkeypatch.setattr(os, 'fsync', track(sync))
    config.save_hotkey_config({'new': 5})
    config.save_window_config({'width': 302})
    config._writer.flush()
    assert {fn for fn, _ in threads} == {read, sync}
    assert all(t is config._writer._thread for _, t in threads)
    assert json.loads((live/config.CFG_NAME).read_bytes()) == {'extension': 9, 'width': 302}


def test_change_during_temp_file_sync_aborts_publication(live, monkeypatch):
    path = live/config.HOTKEY_CFG_NAME
    external = b'{"schemaVersion":11,"unseen":true}'
    sync = os.fsync
    def changed(fd):
        sync(fd)
        path.write_bytes(external)
    monkeypatch.setattr(os, 'fsync', changed)
    with pytest.raises(config.ConfigConflictError):
        config.save_hotkey_config_checked({'pickerZoom': 12})
    assert path.read_bytes() == external


def test_geometry_conflict_remains_visible_until_success(tmp_path):
    root = _seed(tmp_path)
    _child(tmp_path, _APP + '''
original = win.read_bytes()
external = b'{"schemaVersion":11,"width":297}'
win.write_bytes(external)
w.move(90, 80)
w.tray_full_quit_action.trigger()
assert not w._exiting and 'conflict' in str(errors) and win.read_bytes()==external,errors
win.write_bytes(original)
w.tray_full_quit_action.trigger()
raise AssertionError(errors)
''')
    assert _read(tmp_path)[1]['extension'] == 9
    assert json.loads((root/config.CFG_NAME).read_bytes())['x'] == 90


def test_startup_pair_cannot_be_split_by_another_client(tmp_path):
    _seed(tmp_path)
    _child(tmp_path, '''
from core import config
from pathlib import Path
root = Path(config.get_user_data_dir())
config.load_startup_config()
external = b'{"width":297,"schemaVersion":11}'
(root/config.CFG_NAME).write_bytes(external)
config.start_config_writer()
assert config.load_window_config()['width'] == 320
config.save_window_config({'width': 360})
try:
    config._writer.flush()
except config.ConfigConflictError:
    assert (root/config.CFG_NAME).read_bytes()==external
else:
    raise AssertionError('mixed baseline')
''')


def test_restore_rollback_needs_no_further_space_after_disk_full(live, monkeypatch):
    hotkey, window = live/config.HOTKEY_CFG_NAME, live/config.CFG_NAME
    original = hotkey.read_bytes(), window.read_bytes()
    write = config._atomic_write_bytes
    full = False
    def disk_full(path, data):
        nonlocal full
        if path == window:
            full = True
        if full:
            raise OSError('disk full')
        write(path, data)
    monkeypatch.setattr(config, '_atomic_write_bytes', disk_full)
    assert not config.restore_before_workspace_backup()[0]
    assert (hotkey.read_bytes(), window.read_bytes()) == original
