"""Commit-boundary regressions. Only isolated child processes create windows."""
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from core import config
from tests.test_stage1_performance import _window_case


TRANSACTION = '''
from core import drawing_startup, system_state
from pathlib import Path
import json
from copy import deepcopy
config.start_config_writer()
service = system_state.install(app)
service.join()
s = w.settings_sidebar
s.nav.setCurrentRow(6)
errors, success, registration = [], [], []
s._refresh_autostart_status = lambda *args: errors.extend(args)
drawing_startup.autostart.is_autostart_supported = lambda: False
drawing_startup.autostart.apply_autostart = lambda enabled, **kw: registration.append(enabled) or True
drawing_startup._prepare = lambda *a, **kw: None
path = Path(config.get_user_data_dir()) / config.HOTKEY_CFG_NAME
'''


@pytest.mark.parametrize('conflict', [False, True])
def test_post_registration_edit_failure_preserves_commit(tmp_path, conflict):
    _window_case(tmp_path, TRANSACTION + f'conflict={conflict}\n' + '''
w.cfg.update(openAtLogin=False, pickerZoom=7)
config.save_hotkey_config_checked(w.cfg)
s.refresh_ui()
s._commit_startup(drawing_startup.import_config, imported=dict(openAtLogin=True, pickerZoom=15),
                  on_success=lambda: success.append(True))
service.join()  # Worker finished, queued GUI notification has not run.
assert registration == [True] and json.loads(path.read_bytes())['pickerZoom'] == 15
real = config._atomic_write_json
blocked = []
def fail_once(p, data):
    if Path(p) == path and not blocked:
        blocked.append(True)
        raise PermissionError('late edit')
    real(p, data)
config._atomic_write_json = fail_once
w.cfg['lateEdit'] = 42
config.save_hotkey_config(w.cfg)
app.processEvents()
assert errors and not success and registration == [True]
assert w.cfg['openAtLogin'] and w.cfg['pickerZoom'] == 15 and w.cfg['lateEdit'] == 42, (w.cfg['openAtLogin'], w.cfg['pickerZoom'])
assert not config.flush_pending_writes()
disk = json.loads(path.read_bytes())
assert disk['openAtLogin'] and disk['pickerZoom'] == 15 and 'lateEdit' not in disk
assert config._writer.pending(path)['lateEdit'] == 42
if conflict:
    saved = path.read_bytes()
    external = json.dumps({'schemaVersion':11,'external':42}).encode()
    path.write_bytes(external)
    s._commit_startup(drawing_startup.reset_config)
    assert errors[-1] == 'conflict' and path.read_bytes() == external, errors
    assert w.cfg['pickerZoom'] == 15 and w.cfg['openAtLogin'] and registration == [True]
    path.write_bytes(saved)
config.retry_settings()
assert config.flush_pending_writes()
assert json.loads(path.read_bytes()) == w.cfg
''')


def _restart(tmp_path, expected):
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               USERPROFILE=str(tmp_path), TEMP=str(tmp_path), TMP=str(tmp_path))
    subprocess.run([sys.executable, '-c', '''
import json,sys
from PyQt6.QtWidgets import QApplication
from core import config
from ui.main_window import MainWindow
from scripts.bench_open_latency import isolate
app = QApplication([])
isolate(MainWindow)
expected = json.loads(sys.argv[1])
cfg = config.load_startup_config()
w = MainWindow(cfg)
w.show()
app.processEvents()
assert set(w.floating_windows()) == set(expected)
for pid, win in w.floating_windows().items():
    assert list(win.geometry_record()) == expected[pid]['rect'], (win.geometry_record(),expected)
w._save_floating_state(persist=False)
assert cfg.get('floatingPanels', {}) == expected, (cfg.get('floatingPanels'), expected)
w._finish_quit()
''', json.dumps(expected)], env=env, check=True, timeout=40)


@pytest.mark.parametrize('reset', [False, True])
def test_import_replaces_live_float_then_exit_restart(tmp_path, reset):
    _window_case(tmp_path, TRANSACTION + f'reset={reset}\n' + '''
assert w.float_panel('history', position=QPoint(120, 100))
win = w.floating_windows()['history']
win.move(96, 92)
w._save_floating_state()
config.save_hotkey_config_checked(w.cfg)
s.refresh_ui()
target = deepcopy(w.cfg['floatingPanels'])
target['history']['rect'][:2] = [250, 180]
if reset:
    target = {}
    s._commit_startup(drawing_startup.reset_config)
else:
    s._commit_startup(drawing_startup.import_config, imported=dict(w.cfg, floatingPanels=target))
service.join()
app.processEvents()
assert not errors and w.cfg.get('floatingPanels', {}) == target
assert set(w.floating_windows()) == set(target)
if not reset:
    assert w.floating_windows()['history'].geometry_record()[:2] == (250, 180)
(path.parent/'expected.json').write_text(json.dumps(target))
''')
    directory = tmp_path / 'Colorink'
    expected = json.loads((directory / 'expected.json').read_bytes())
    assert json.loads((directory / config.HOTKEY_CFG_NAME).read_bytes()).get('floatingPanels', {}) == expected
    _restart(tmp_path, expected)


@pytest.mark.parametrize('replacement', [b'{"schemaVersion":11,"external":1}', b'{"schemaVersion":10,"external":2}',
                                         b'{"pickerZoom":6}', b'{broken', None])
def test_retry_rejects_external_change(tmp_path, monkeypatch, replacement):
    writer = config.ConfigWriter()
    path = tmp_path / config.HOTKEY_CFG_NAME
    path.write_bytes(b'{"schemaVersion":10,"pickerZoom":7}')
    with monkeypatch.context() as p:
        def denied(*args):
            raise PermissionError('locked')
        p.setattr(config, '_atomic_write_json', denied)
        writer.submit(path, {'pickerZoom': 15})
        with pytest.raises(PermissionError):
            writer.flush(path)
    if replacement is None:
        path.unlink()
    else:
        path.write_bytes(replacement)
    with pytest.raises(OSError, match='conflict'):
        writer.retry(path)
        writer.flush(path)
    with pytest.raises(OSError, match='conflict'):
        writer.submit(path, {'pickerZoom': 17}, checked=True)
    assert writer.pending(path)['pickerZoom'] == 17
    assert (path.read_bytes() if path.exists() else None) == replacement


@pytest.mark.parametrize('action', ['hotkey','tray','settings','async','tray_action','language','pref'])
def test_watcher_handoff_freezes_mutations(tmp_path, action):
    _window_case(tmp_path, f'action={action!r}\n' + '''
from ui.window import tray_mixin
from core import watcher_handoff
from unittest.mock import Mock
from copy import deepcopy
config.start_config_writer()
s = w.settings_sidebar
w.cfg.update(showTitleBar=True, drawingStartupPaths=['example'], checkUpdatesOnStartup=True)
tray_mixin._can_wait_for_drawing_app = lambda cfg: True
watcher_handoff.WatcherHandoff = Mock()
w.exit_and_wait_for_drawing_app()
assert w._exiting and w._watcher_handoff
snapshot = deepcopy(w.cfg)
def change():
    if action == 'tray_action': w.tray_title_action.trigger()
    if action == 'language':
        s.nav.setCurrentRow(6)
        s.cmb_language.setCurrentIndex(s.cmb_language.findData('en'))
        s._on_language_changed()
    if action == 'pref': s._set_floating_hotkey_pref('history', 'tab_key', 'F8')
    if action == 'hotkey': w.on_hotkey_triggered('toggleTitleBarKey')
    if action == 'tray': w.set_title_bar_visible(False)
    if action == 'settings': s._on_check_updates_toggled(False)
    if action == 'async': w._on_picker_zoom_changed(13)
change()
assert w.cfg == snapshot, action
assert w.title_bar.isVisible() and w.tray_title_action.isChecked()
w._finish_watcher_handoff(False)
assert not w._exiting
change()
assert w.cfg != snapshot
''')


def test_collector_token_excludes_foreign_checked_write(tmp_path, monkeypatch):
    writer = config.ConfigWriter()
    monkeypatch.setattr(config, '_writer', writer)
    path = tmp_path / config.HOTKEY_CFG_NAME
    writer.begin_startup(path, {'zoom': 7})
    config.begin_handoff()
    try:
        with ThreadPoolExecutor(1) as pool, pytest.raises(RuntimeError):
            pool.submit(writer.submit, path, {'zoom': 999}, checked=True).result(5)
        with pytest.raises(RuntimeError):
            writer.submit(path, {'zoom': 998}, checked=True)
        assert not path.exists()
    finally:
        writer.complete_startup(None)
        config.resume_writes()


@pytest.mark.parametrize('tabs,expected', [(False, 210), (True, 154)])
def test_group_editor_exit_business_height(tmp_path, tabs, expected):
    _window_case(tmp_path, f'tabs,expected={tabs},{expected}\n' + '''
from ui.workspace_presets import current_snapshot
from ui.panels import tree
from ui.window.exit_state import prepare_exit, cancel_exit
from pathlib import Path
import json
config.start_config_writer()
pids = ('history','mixer')
node = tree.Tabs(pids) if tabs else tree.Split(tree.VERTICAL,tuple(tree.Leaf(p) for p in pids))
snap = current_snapshot(w)
snap['mixerRowSpacing'] = 2 if tabs else 4
if tabs: snap['panelTopGap'] = 8
rect = [96,92,320,expected]
snap['floatingPanels']={pids[0]: {'rect': rect, 'onTop': True, 'tree': node.to_json()},
                        pids[1]: {'rect': rect, 'onTop': True, 'group':pids[0]}}
w.workspace_apply(snap)
app.processEvents()
win = w.floating_windows()[pids[0]]
assert win.height() == expected, win.height()
ed = w.open_workspace(win)
app.processEvents()
live = win.height()
assert live > expected
real = config._atomic_write_json
# A clean handoff must not rewrite the committed workspace. Give the
# failure injection an actual unsaved edit, and verify it survives retry.
w.cfg['pickerZoom'] = 13 if w.cfg['pickerZoom'] != 13 else 14
def reject(*args): raise PermissionError('exit failure')
config._atomic_write_json = reject
try:
    prepare_exit(w)
except OSError:
    assert not w._exiting and w.editor_for(win) is ed and win.height() == live
else:
    raise AssertionError('unexpected handoff')
config._atomic_write_json = real
prepare_exit(w)
path = Path(config.get_user_data_dir()) / config.HOTKEY_CFG_NAME
assert json.loads(path.read_bytes())['pickerZoom'] == w.cfg['pickerZoom']
disk = json.loads(path.read_bytes())['floatingPanels']
assert all(item['rect'][3] == expected for item in disk.values()), (expected,live,disk)
cancel_exit(w)
assert w.editor_for(win) is ed and win.height() == live
w.finish_workspace(win)
assert win.height() == expected
''')


def test_invalid_hwnd_after_lookup_rearbitrates(monkeypatch):
    from core import instance
    key = uuid4().hex
    owner = instance.acquire(key, ['owner'])
    found, closed = threading.Event(), threading.Event()
    find = instance._find

    def pause(*args):
        hwnd = find(*args)
        found.set()
        assert closed.wait(5)
        return hwnd

    def compete():
        new = instance.acquire(key, ['next'])
        assert new is not None
        new.close()

    monkeypatch.setattr(instance, '_find', pause)
    with ThreadPoolExecutor(1) as pool:
        successor = pool.submit(compete)
        try:
            assert found.wait(5)
        finally:
            owner.close()
            closed.set()
        successor.result(7)


def test_exit_pending_during_endpoint_publication_is_reversible(monkeypatch):
    from core import instance
    key = uuid4().hex
    release = threading.Event()
    listen = instance.Primary._listen

    def paused_listen(self, name):
        published = self._published.set
        def pause():
            published()
            release.wait(5)
        self._published.set = pause
        listen(self, name)

    monkeypatch.setattr(instance.Primary, '_listen', paused_listen)
    primary = instance.acquire(key, ['owner'])
    try:
        primary.begin_exit()
        release.set()
        # WM_NULL is acknowledged only if the window made it into the pump.
        ack = instance.c.c_size_t()
        instance._send(primary.hwnd, 0, 0, None, 0x23, 1000, instance.c.byref(ack))
        primary.cancel_exit()
        assert primary._thread.is_alive() and instance._wait(primary.ready, 0) == 0
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(instance.acquire, key, ['wake']).result(5) is None
        assert primary.pending == [['wake']]
    finally:
        release.set()
        primary.close()


def test_close_stops_without_post_or_unbounded_join(monkeypatch):
    from core import instance
    primary = instance.acquire(uuid4().hex, ['owner'])
    join = primary._thread.join
    waits = []

    def checked_join(timeout=None):
        waits.append(timeout)
        join(timeout if timeout is not None else 3)

    monkeypatch.setattr(instance, '_post', lambda *args: False, raising=False)
    monkeypatch.setattr(primary._thread, 'join', checked_join)
    primary.close()
    assert not primary._thread.is_alive() and all(t is not None and t > 0 for t in waits)


@pytest.mark.parametrize('cancel', [False, True])
def test_qtabbar_drag_is_one_history_record(tmp_path, cancel):
    _window_case(tmp_path, f'cancel={cancel}\n' + '''
from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtTest import QTest
from ui.panels import tree
w.save_panel_layout(tree.Split(tree.HORIZONTAL,(tree.Tabs(('history','mixer')), tree.Leaf('sliders.rgb'))))
w.refresh_slider_visibility_and_order()
e = w.open_workspace()
app.processEvents()
h = w.panel_host
bar = h._tabs[0][0].tabBar()
QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(1).center())
app.processEvents()
hist = e._edit_history
assert len(hist.past)==2
bar = h._tabs[0][0].tabBar()
start, end = bar.tabRect(1).center(), bar.tabRect(0).topLeft()+QPoint(3,8)
QTest.mousePress(bar,Qt.MouseButton.LeftButton,pos=start)
for x in range(start.x()-3, -24, -4):
    QTest.mouseMove(bar, QPoint(x,start.y()))
    app.processEvents()
app.processEvents()
mid = len(hist.past)
assert h._tab_pending, (bar.isVisible(), bar.isMovable(),start,end,bar.size(),bar.currentIndex(),mid)
if cancel:
    from PyQt6.QtCore import QEvent
    app.sendEvent(bar, QEvent(QEvent.Type.UngrabMouse))
else:
    QTest.mouseRelease(bar,Qt.MouseButton.LeftButton,pos=end)
app.processEvents()
def state():
    tabs, node = h._tabs[0]
    return node.pages, node.pages[tabs.currentIndex()]
assert state() == ((('mixer',),('history',)),('mixer',)), (state(),mid,len(hist.past))
assert (mid,len(hist.past)) == (2,3), (mid,len(hist.past))
e._undo()
app.processEvents()
assert state() == ((('history',),('mixer',)),('mixer',)), state()
e._redo()
app.processEvents()
assert state() == ((('mixer',),('history',)),('mixer',)), state()
w.finish_workspace()
''')


@pytest.mark.parametrize('full',[False,True])
def test_offline_anchor_roundtrip(tmp_path,full):
    _window_case(tmp_path, f'full={full}\n' + '''
from copy import deepcopy
from ui.workspace_presets import current_snapshot
from ui.window.display_guard import floating_window_key
config.start_config_writer()
assert w.float_panel('history',position=QPoint(120,100))
app.processEvents()
w._save_floating_state()
a = current_snapshot(w)
assert a['floatingPanels']['history']['rect'][:2] == [96,92]
b = deepcopy(a)
b['floatingPanels']['history']['rect'][:2] = [48000,100]
key = floating_window_key('history')
w.workspace_apply(b)
app.processEvents()
assert w._display_guard.is_displaced(key)
assert w.floating_windows()['history'].geometry_record()[:2] == (50,50)
if full: a['showColorValueReadout'] = not a['showColorValueReadout']
w.workspace_apply(a)
app.processEvents()
assert w.floating_windows()['history'].geometry_record()[:2] == (96,92)
w._save_floating_state()
assert not w._display_guard.is_displaced(key), w.cfg['floatingPanels']
assert w.cfg['floatingPanels'] == a['floatingPanels']
''')
    expected = json.loads((tmp_path/'Colorink'/config.HOTKEY_CFG_NAME).read_bytes())['floatingPanels']
    assert expected['history']['rect'][:2] == [96,92]
    _restart(tmp_path,expected)


def test_busy_worker_filter_never_queries_display_on_gui(tmp_path):
    _window_case(tmp_path, '''
from core import system_state, dcomp_grayscale
import threading
queries=[]
def query(*args):
    queries.append(threading.current_thread().name)
    return []
dcomp_grayscale._enumerate_native_screens = query
service = system_state.install(app)
service.join()
s=w.settings_sidebar
s.ensure_page(next(i for i, page in enumerate(s._pages) if page[0]=='filter'))
entered, release = threading.Event(), threading.Event()
service.submit(lambda: (entered.set(), release.wait(5)), lambda _: None)
assert entered.wait(5)
queries.clear()
try:
    service.invalidate_displays()
    app.processEvents()
    s._refresh_filter_page()
finally:
    release.set()
service.join()
app.processEvents()
assert queries and 'MainThread' not in queries, queries
''')


def _bench_fixture(folder):
    run = folder / '0'
    run.mkdir()
    (folder/'manifest.json').write_text(json.dumps({'runs':1,'startup_only':False}))
    origins = {'primary':0}
    rows = []
    def add(event, **attrs):
        rows.append(dict(event=event,t_ms=len(rows)+1,ms=1,ui=True,**attrs))
    add('entry')
    add('instance', primary=True)
    for key in ('imports','qapp','pre_window','show'):
        add(key)
    add('original', hwnd=11)
    add('MainWindow.paint')
    add('MainWindow.dispatch')
    for i in range(3):
        origins['wake'+str(i)] = 0
        add('MainWindow.paint')
        add('wake.restored', index=i, hwnd=11)
        add('MainWindow.dispatch')
        (run/f'wake{i}.jsonl').write_text('{"event":"entry","t_ms":1}\n{"event":"instance","primary":false,"heavy":false,"t_ms":2}\n')
    (run/'origins.json').write_text(json.dumps(origins))
    ids = {'main':11,'history':12,'mixer':13,'sliders.rgb':14}
    for op,count in [('settings',6),('main',20),('float',6),('preset',8)]:
        if op == 'preset':
            add('prepare.presets')
            add('WorkspaceEditor.paint')
            add('WorkspaceEditor.dispatch')
            add('presets.saved', hwnds=ids.copy())
        for i in range(count):
            add('action',op=op,index=i)
            if op=='preset':
                add('preset',windows=3)
                add('preset.paint')
                add('preset.dispatch')
                add('verify',reused=True,hwnds=ids.copy())
                continue
            target='SettingsWindow' if op=='settings' else 'WorkspaceEditor'
            add(target+'.paint')
            add(target+'.dispatch')
            if op=='settings' and not i:
                for j in range(14):
                    add('action',op='page',index=j)
                    add('page',page=(j+1)%7)
            elif op!='settings':
                add('close',op=op,index=i)
                add('parked',op=op,index=i,count=0)
    add('complete')
    return rows


@pytest.mark.parametrize('damage', ['action','page','preset.paint','preset.dispatch','WorkspaceEditor.paint',
                                    'verify','reused','hwnds','wake.restored','order','run','original','different','presets.saved','wake.index','wake.hwnd','wake.file','close','parked'])
def test_benchmark_rejects_incomplete_trace(tmp_path,damage):
    from scripts import bench_open_latency as bench
    rows = _bench_fixture(tmp_path)
    path = tmp_path/'0'/'primary.jsonl'
    def write():
        path.write_text('\n'.join(map(json.dumps,rows)))
    write()
    bench.summarize(tmp_path)
    if damage == 'run':
        (tmp_path/'manifest.json').write_text(json.dumps({'runs':2,'startup_only':False}))
    elif damage == 'different':
        next(t for t in rows if t['event']=='verify')['hwnds']['history'] = 17
    elif damage == 'wake.file':
        (tmp_path/'0'/'wake0.jsonl').write_text('')
    elif damage in ('wake.index', 'wake.hwnd'):
        next(t for t in rows if t['event']=='wake.restored')[damage[5:]] = 666
    elif damage in ('reused','hwnds'):
        target = next(t for t in rows if t['event']=='verify')
        if damage == 'reused': target['reused']=False
        else: target['hwnds']['history']=13
    elif damage=='order':
        i=next(i for i,t in enumerate(rows) if t['event']=='preset.paint')
        rows[i],rows[i+1]=rows[i+1],rows[i]
    else:
        rows.remove(next(t for t in rows if t['event']==damage))
    write()
    with pytest.raises(ValueError):
        bench.summarize(tmp_path)


def test_stale_display_enumeration_never_publishes(monkeypatch):
    from core import system_state, dcomp_grayscale
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    service = system_state.SystemState(app)
    started, release = threading.Event(), threading.Event()
    calls, published = [], []

    def query():
        calls.append(threading.current_thread())
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        return [{'name': str(len(calls))}]

    monkeypatch.setattr(dcomp_grayscale, '_enumerate_native_screens', query)
    service.displaysChanged.connect(lambda: published.append(service.displays()))
    try:
        service.invalidate_displays()
        assert started.wait(5)
        service.invalidate_displays()
        assert service.displays() == []
        release.set()
        service.join()
        app.processEvents()
        assert published == [[{'name': '2'}]] and threading.current_thread() not in calls
    finally:
        release.set()
        service.shutdown()


def test_exit_collection_ignores_detached_float(tmp_path):
    _window_case(tmp_path, '''
config.start_config_writer()
assert w.float_panel('history', position=QPoint(120,100))
app.processEvents()
w.cfg.pop('floatingPanels')
assert w.floating_windows()  # simulate a late teardown callback
''')
    disk = json.loads((tmp_path/'Colorink'/config.HOTKEY_CFG_NAME).read_bytes())
    assert not disk.get('floatingPanels')
