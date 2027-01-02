"""Stage 1 contracts, all local I/O under pytest's isolated APPDATA."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from core import config


def test_writer_orders_and_coalesces_only_pending_snapshots(monkeypatch, tmp_path):
    running, resume = threading.Event(), threading.Event()
    writes = []
    def write(path, document):
        assert threading.current_thread() is not threading.main_thread()
        running.set()
        assert resume.wait(5)
        writes.append((path, document['x'][0]))

    monkeypatch.setattr(config, '_atomic_write_json', write)
    writer = config.ConfigWriter()
    path = tmp_path / 'settings'
    cfg = {'x': [0]}
    writer.submit(path, cfg)
    assert running.wait(5)
    for n in range(1, 30):
        cfg['x'][0] = n
        writer.submit(path, cfg)
    cfg['x'][0] = 100
    resume.set()
    writer.flush()
    assert writes == [(path, 0), (path, 29)]


def test_writer_reports_failure_and_recovers(monkeypatch, tmp_path):
    writer = config.ConfigWriter()
    path = tmp_path / 'settings'
    with monkeypatch.context() as patch:
        def fail(*args):
            raise PermissionError('read only')
        patch.setattr(config, '_atomic_write_json', fail)
        writer.submit(path, {})
        with pytest.raises(PermissionError):
            writer.flush()
    writer.submit(path, {'latest': True})
    writer.flush()
    assert json.loads(path.read_bytes()) == {'latest': True}


def test_writer_atexit_and_checked_barrier(tmp_path):
    code = '''
from core import config
config.start_config_writer()
for i in range(100):
    config.save_hotkey_config({'x': i})
config.save_hotkey_config_checked({'x': 100})
assert config._checked_settings()[2]['x'] == 100
for i in range(101, 150):
    config.save_hotkey_config({'x': i})
config.save_window_config({'w': 55})
'''
    subprocess.run([sys.executable, '-c', code], env=dict(os.environ, APPDATA=str(tmp_path)), check=True)
    assert json.loads((tmp_path / 'Colorink' / config.HOTKEY_CFG_NAME).read_bytes())['x'] == 149
    assert json.loads((tmp_path / 'Colorink' / config.CFG_NAME).read_bytes()) == {'w': 55}


def test_disabled_trace_import_does_not_touch_the_clock(tmp_path):
    env = dict(os.environ, COLORINK_PERF_TRACE='0', APPDATA=str(tmp_path))
    subprocess.run([sys.executable, '-c', '''
import time
time.perf_counter_ns = lambda: 1 / 0
from core import perf_trace
assert not perf_trace.ENABLED
'''], env=env, check=True)
    assert not list(tmp_path.iterdir())

@pytest.mark.parametrize('argv', [['colorink.exe'], ['Colorink.exe', 'D:\\资料 1\\a b', '', '--flag']])
def test_argv_roundtrip_and_validation(argv):
    from core import instance
    assert instance.decode(instance.encode(argv)) == argv
    for bad in (b'', b'\x00', b'\xff\x00', b'name', b'\0arg\0', b'x' * 200000 + b'\0'):
        assert instance.decode(bad) is None


def test_early_concurrent_wake_and_isolation():
    from core import instance
    import uuid
    name = 'TestColorink' + uuid.uuid4().hex
    primary = instance.acquire(name, ['primary'])
    other = instance.acquire(name + '_dev', ['source'])
    assert primary and other
    calls = []
    try:
        children = [subprocess.Popen([sys.executable, '-c', '''
from core import instance
import sys
assert instance.acquire(sys.argv[1], sys.argv[2:], activate=sys.argv[2] != 'auto') is None
assert 'PyQt6' not in sys.modules and 'numpy' not in sys.modules
''', name, *args]) for args in (['auto'], ['colorink.exe'], ['colorink.exe', '中文 路径'], ['colorink.exe', 'a b'])]
        assert all(child.wait(timeout=15) == 0 for child in children)
        primary.bind(calls.append)
        assert sorted(calls) == sorted([['colorink.exe'], ['colorink.exe', '中文 路径'], ['colorink.exe', 'a b']])
        assert not other.pending
    finally:
        primary.close()
        other.close()


@pytest.mark.parametrize('frozen', [False, True])
def test_bootstrap_wake_skips_qt(tmp_path, frozen):
    from core import instance
    import uuid
    name = uuid.uuid4().hex
    import win32event
    ready = win32event.CreateEvent(None, True, False, name + 'ready')
    key = 'ColorinkPaletteLitePyQt_SingleInstance_v1_bench_' + name + ('' if frozen else '_dev')
    primary = instance.acquire(key, ['primary'])
    try:
        path = tmp_path / 'wake.jsonl'
        env = dict(os.environ, APPDATA=str(tmp_path), COLORINK_PERF_TRACE='1',
                   COLORINK_PERF_TRACE_FILE=str(path), COLORINK_BENCH_ID=name)
        # Never launch a primary here: the legacy lock could open a real window.
        entry = 'scripts/pyi_rth_instance.py' if frozen else 'main.py'
        code = (f"import runpy, sys; sys.frozen={frozen}; sys.modules['PyQt6.QtCore']=None; "
                f"runpy.run_path({entry!r}, run_name='__main__')")
        subprocess.run([sys.executable, '-c', code, 'test 路径'], env=env, check=True, timeout=10)
        assert primary.pending[0][1:] == ['test 路径']
        assert not json.loads(path.read_text().splitlines()[-1])['heavy']
    finally:
        primary.close()
        ready.Close()


def _window_case(tmp_path, scenario):
    setup = '''
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QPoint
from core import config
from ui.main_window import MainWindow
from ui.workspace_presets import capture
from scripts.bench_open_latency import isolate
app = QApplication([])
isolate(MainWindow)
cfg = config.default_hotkey_config()
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, panelDrag=False,
           showSlidersRGB=True, showSlidersHistory=True, showSlidersMixer=True)
config.save_hotkey_config_checked(cfg)
w = MainWindow(cfg)
w.show()
app.processEvents()
'''
    result = subprocess.run([sys.executable, '-c', setup + scenario + '\nw._finish_quit()'],
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path)),
                            capture_output=True, timeout=50)
    assert result.returncode == 0, result.stderr.decode(errors='replace')[-1200:]


def test_editor_reuse_and_three_hwnds(tmp_path):
    _window_case(tmp_path, '''
e = w.open_workspace()
assert e._presets is None and not e._settle.isActive()
w.finish_workspace()
for n, key in enumerate(('history','mixer','sliders.rgb')):
    assert w.float_panel(key, position=QPoint(120 + 180*n, 60))
app.processEvents()
target = w.floating_windows()['history']
old = w.open_workspace(target)
w.finish_workspace(target)
assert w.open_workspace(target) is old
w.finish_workspace(target)
w._save_floating_state()
hwnds = {key:int(win.winId()) for key,win in w.floating_windows().items()}
state = capture(w.cfg)
state['floatingPanels']['history']['rect'][0] += 32
w.workspace_apply(state)
assert {key:int(win.winId()) for key,win in w.floating_windows().items()} == hwnds
assert target.x() == state['floatingPanels']['history']['rect'][0]
''')


def test_main_window_lazy_state(tmp_path):
    _window_case(tmp_path, '''
assert 'settings_sidebar' not in vars(w)
assert len(w.wheel_panels) == 1
w.cfg['pickerZoom'] = 11
w.cfg['noFocusMode'] = False
s = w.settings_sidebar
assert len(s._built_pages) == 1
s.nav.setCurrentRow(2)
assert not s.cb_no_focus.isChecked() and len(s._built_pages) == 2
assert s is w.settings_sidebar
w._on_picker_zoom_changed(13)
assert 'eyedropper' not in s._built_pages
s.nav.setCurrentRow(3)
assert s.lbl_picker_zoom.text() == '13×'
assert 'grayscale_overlay' not in vars(w) and 'region_grayscale_overlay' not in vars(w)
w._fg_transparent = True
assert 'swatch_bar' not in vars(w)
assert w.ensure_wheel('hls') is w.ensure_wheel('hls')
assert w.ensure_panel('SwatchBar') is w.ensure_panel('SwatchBar')
assert w.swatch_bar._strip.fg_transparent
assert w.picker_overlay is w.picker_overlay
''')


def test_system_state_shares_display_and_watcher_generations(monkeypatch):
    from core import system_state, drawing_startup
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    service = system_state.SystemState(app)
    queries = []
    def enumerate_screens():
        queries.append(1)
        return [{'name': str(len(queries))}]
    from core import dcomp_grayscale
    monkeypatch.setattr(dcomp_grayscale, '_enumerate_native_screens', enumerate_screens)
    service.invalidate_displays()
    service.join()
    assert service.displays()[0]['name'] == '1'
    service.displays()[0]['name'] = 'not shared'
    assert service.displays()[0]['name'] == '1'
    service.invalidate_displays()
    service.join()
    assert service.displays()[0]['name'] == '2'
    calls = []
    def support_error():
        calls.append(threading.current_thread())
        return 'missing' if len(calls) == 1 else None
    monkeypatch.setattr(drawing_startup, 'support_error', support_error)
    service.refresh_watcher()
    service.join()
    assert service.watcher_error == 'missing'
    assert service.watcher_error == 'missing' and len(calls) == 1
    service.refresh_watcher()
    service.join()
    assert service.watcher_error is None and len(calls) == 2
    assert threading.main_thread() not in calls


def test_sync_clients_are_built_on_access():
    from core.memory_sync import MemorySyncThread
    sync = MemorySyncThread()
    assert all(key not in vars(sync) for key in ('csp_sync', 'ps_sync', 'sai2_sync', 'udm_sync'))
    sync.sai2_version = '2'
    sync.update_versions()
    assert 'sai2_sync' not in vars(sync)
    assert sync.sai2_sync is sync.sai2_sync and 'ps_sync' not in vars(sync)


def test_picker_fingerprint_reuses_only_matching_valid_calibration(tmp_path):
    from core import gpu_calibration as gpu
    from ui.picker_renderer import Calibration
    key = [1, 'gpu', 3]
    path = tmp_path / 'gpu.json'
    sample = {0: Calibration(192 ** 2, 2e-8)}
    assert gpu.read(path, key, Calibration) is None
    gpu.write(path, key, sample)
    assert gpu.read(path, key, Calibration) == sample
    assert gpu.read(path, [1, 'gpu', 4], Calibration) is None
    gpu.write(path, key, {0: Calibration(-1, float('inf'))})
    assert gpu.read(path, key, Calibration) is None
    gpu.write(path, key, {})
    assert gpu.read(path, key, Calibration) == {}
    path.write_bytes(b'bad')
    assert gpu.read(path, key, Calibration) is None


def test_main_column_does_not_reparent_slider_children_for_grip_only_changes(tmp_path):
    _window_case(tmp_path, '''
w.open_workspace()
slider = w.panel_host.widget_for('sliders.rgb')
frame = slider.parentWidget()
w.finish_workspace()
assert slider.parentWidget() is frame and frame.title_bar.isHidden()
assert w.panel_host.frame_for('sliders.rgb') is None
assert slider.isVisible()
w.open_workspace()
assert slider.parentWidget() is frame and frame.title_bar.isVisible()
w.finish_workspace()
''')


def test_settings_transaction_preserves_late_workspace_edit(monkeypatch, tmp_path):
    writer = config.ConfigWriter()
    monkeypatch.setattr(config, '_writer', writer)
    monkeypatch.setattr(config, 'get_user_data_dir', lambda: str(tmp_path))
    screen = {'openAtLogin': False, 'drawingStartupPaths': [], 'width': 342}
    config.save_hotkey_config_checked(screen)
    config.begin_startup_edit()
    config.save_hotkey_config(dict(screen, width=410))
    result = dict(screen, openAtLogin=True)
    config.save_hotkey_config_checked(result)
    config.complete_startup_edit(result)
    # A last event can arrive before delivery of the queued Qt signal.
    config.save_hotkey_config(dict(screen, width=412))
    assert config.flush_pending_writes()
    config.acknowledge_startup_edit()
    assert config.load_hotkey_config()['openAtLogin']
    assert config.load_hotkey_config()['width'] == 412


def test_reading_host_colors_does_not_load_painting_backends(tmp_path):
    code = '''
import sys
from core.csp_brush_link import get_csp_theme
get_csp_theme()
assert 'core.csp_brush_link.process' not in sys.modules
from core.csp_brush_link import CSPSync
assert CSPSync is sys.modules['core.csp_brush_link'].CSPSync
'''
    subprocess.run([sys.executable, '-c', code], check=True,
                   env=dict(os.environ, APPDATA=str(tmp_path), USERPROFILE=str(tmp_path)))


def test_activation_restores_hidden_window_and_only_raises_visible_window(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    import main
    foreground = Mock()
    monkeypatch.setattr(main, 'bring_process_to_foreground', foreground)
    window = Mock()
    jobs = SimpleNamespace(window=window)
    window.isVisible.return_value = False
    main._StartupJobs._activate(jobs, ['Colorink.exe'])
    window.toggle_visibility.assert_called_once_with()
    window.isVisible.return_value = True
    window.isMinimized.return_value = False
    main._StartupJobs._activate(jobs, ['Colorink.exe', '中文 路径'])
    window.toggle_visibility.assert_called_once_with()
    assert foreground.call_count == 2
    foreground.assert_called_with(os.getpid())


def test_tray_hard_exit_drains_config_and_geometry(tmp_path):
    _window_case(tmp_path, '''
config.start_config_writer()
for i in range(100):
    w.cfg['stage1Probe'] = i
    config.save_hotkey_config(w.cfg)
''')
    data = tmp_path / 'Colorink'
    assert json.loads((data / config.HOTKEY_CFG_NAME).read_bytes())['stage1Probe'] == 99
    assert json.loads((data / config.CFG_NAME).read_bytes())


def test_real_preset_selection_restores_three_windows(tmp_path):
    _window_case(tmp_path, '''
from scripts.bench_open_latency import save_presets, check_preset
for i, pid in enumerate(('history', 'mixer', 'sliders.rgb')):
    assert w.float_panel(pid, position=QPoint(100 + 180*i, 80))
app.processEvents()
e = w.open_workspace()
app.processEvents()
keys, states, handles = save_presets(w, e)
for key in keys:
    e.switcher.select_preset(key)
    app.processEvents()
    check_preset(w, states[key], handles)
w.move(w.x()+23, w.y()+11)
e.switcher.select_preset(keys[0])
app.processEvents()
check_preset(w, states[keys[0]], handles)
w.finish_workspace()
''')


def test_benchmark_isolates_before_import_and_requires_restore():
    import inspect
    from scripts import bench_open_latency as bench
    source = inspect.getsource(bench.run)
    assert source.index('USERPROFILE') < source.index('from core import config')
    assert 'wake.restored' in inspect.getsource(bench._validate)


def test_config_writer_path_scoped_receipt_and_retry(tmp_path, monkeypatch):
    w = config.ConfigWriter()
    monkeypatch.setattr(config, '_writer', w)
    monkeypatch.setattr(config, 'get_user_data_dir', lambda: str(tmp_path))
    window, settings = tmp_path / config.CFG_NAME, tmp_path / config.HOTKEY_CFG_NAME
    write = config._atomic_write_json

    def fail_window(path, data):
        if Path(path) == window:
            raise PermissionError('locked')
        write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(config, '_atomic_write_json', fail_window)
        config.save_window_config({'x': 1})
        with pytest.raises(PermissionError):
            w.flush()
        config.save_hotkey_config_checked({'zoom': 9})
        assert config._checked_settings()[2]['zoom'] == 9
        assert w.pending(window) == {'x': 1}
        assert not config.flush_pending_writes()
    w.retry(window)
    w.flush()
    assert json.loads(window.read_bytes()) == {'x': 1}
    assert json.loads(settings.read_bytes())['zoom'] == 9


@pytest.mark.parametrize('reset,fail', [(False, 0), (True, 0), (False, 1), (True, 2)])
def test_real_transaction_rebases_and_reports_only_after_receipt(tmp_path, reset, fail):
    _window_case(tmp_path, f'reset,fail={reset},{fail}\n' + '''
from core import drawing_startup, system_state
from threading import Event
from pathlib import Path
import json
config.start_config_writer()
service = system_state.install(app)
service.join()
assert w.float_panel('history', position=QPoint(120,100))
app.processEvents()
s = w.settings_sidebar
s.nav.setCurrentRow(6)
w.cfg.update(pickerZoom=7, noFocusMode=False, obsolete=1, floatingWindowHotkeys={'history': {'tab_key': 'F2'}})
config.save_hotkey_config_checked(w.cfg)
s.refresh_ui()
assert s._floating_hotkey_entries['history']['btn_tab'].val == 'F2'
path = Path(config.get_user_data_dir()) / config.HOTKEY_CFG_NAME
entered, release = Event(), Event()
write = config._atomic_write_json
errors, successes = [], []
s._refresh_autostart_status = lambda *args: errors.extend(args)
writes = []
def block(path, data):
    writes.append(data)
    if not entered.is_set():
        entered.set()
        assert release.wait(5)
    if len(writes) == fail:
        raise PermissionError('denied')
    write(path, data)
config._atomic_write_json = block
drawing_startup.autostart.is_autostart_supported = lambda: False
kwargs = {} if reset else dict(imported=dict(pickerZoom=15, obsolete=3, floatingPanels=w.cfg["floatingPanels"], floatingWindowHotkeys={'history': {'tab_key':'F8'}}))
operation = drawing_startup.reset_config if reset else drawing_startup.import_config
assert not s._commit_startup(operation, on_success=lambda: successes.append(json.loads(path.read_bytes())), **kwargs)
assert entered.wait(5) and not successes
w.cfg.update(noFocusMode=True, newField=42)
del w.cfg['obsolete']
config.save_hotkey_config(w.cfg)
release.set()
service.join()
app.processEvents()
assert s.cfg is w.cfg
assert bool(successes) == (not fail) and bool(errors) == bool(fail), (len(successes),errors)
zoom = 7 if fail else 6 if reset else 15
if successes:
    assert successes[0]['pickerZoom'] == zoom and successes[0]['noFocusMode']
if reset and not fail:
    assert not w.floating_windows() and not s._floating_hotkey_entries
else:
    actual = s._floating_hotkey_entries['history']['btn_tab'].val
    assert actual == ('F2' if fail else 'F8'), actual
s._on_check_updates_toggled(False)
s.cmb_language.setCurrentIndex(s.cmb_language.findData('en'))
s.refresh_ui()
config.save_hotkey_config(w.cfg)
assert config.flush_pending_writes()
for state in (w.cfg, config.export_settings(s.cfg)['config'], json.loads(path.read_bytes())):
    assert state['pickerZoom'] == zoom and state['noFocusMode'] and state['newField'] == 42
    assert 'obsolete' not in state and state['language']=='en' and state['checkUpdatesOnStartup'] is False
    hotkey = state.get('floatingWindowHotkeys', {}).get('history', {}).get('tab_key')
    assert hotkey == ('F2' if fail else None if reset else 'F8'), hotkey
''')


def test_abandoned_before_endpoint_and_exiting_handoff(tmp_path):
    from core import instance
    from uuid import uuid4
    key = 'ColorinkTest' + uuid4().hex
    # Keep the named object alive across the owner's abrupt termination.
    name = 'Local\\' + key + '_wake'
    keeper = instance._mutex(None, False, name)
    try:
        subprocess.run([sys.executable, '-c', '''
import sys, os
from core import instance
h = instance._mutex(None, False, sys.argv[1])
assert instance._wait(h, 0) == 0
os._exit(0)
''', name], check=True)
        primary = instance.acquire(key, ['recovered'])
        assert primary and primary.hwnd
        primary.begin_exit()
        with subprocess.Popen([sys.executable, '-c', '''
import sys
from core import instance
original = instance._wait_many
def wait(*args):
    print('waiting', flush=True)
    return original(*args)
instance._wait_many = wait
next_owner = instance.acquire(sys.argv[1], ['handoff'])
assert next_owner
next_owner.close()
''', key], stdout=subprocess.PIPE) as child:
            try:
                assert child.stdout.readline().strip() == b'waiting'
                assert child.poll() is None
            finally:
                primary.close()
            assert child.wait(timeout=10) == 0
    finally:
        instance._close(keeper)


@pytest.mark.parametrize('error,exception', [(5, PermissionError), (1460, TimeoutError), (0, OSError)])
def test_activation_requires_bounded_ack(monkeypatch, error, exception):
    from core import instance
    from uuid import uuid4
    key = 'ColorinkTest' + uuid4().hex
    primary = instance.acquire(key, ['test'])
    calls = []

    def reject(*args):
        calls.append(args)
        instance.c.set_last_error(error)
        return int(not error)  # success with LRESULT=0 is a negative acknowledgement

    monkeypatch.setattr(instance, '_send', reject)
    def wake():
        with pytest.raises(exception):
            instance.acquire(key, ['hello'])
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(1) as pool:
            pool.submit(wake).result(8)
        assert len(calls) == 1 and 0 < calls[0][5] <= 5000
    finally:
        primary.close()


@pytest.mark.parametrize('entry', ['update', 'tray', 'admin'])
def test_handoff_waits_for_writer_and_aborts_on_failure(tmp_path, entry):
    _window_case(tmp_path, f'entry={entry!r}\n' + '''
from threading import Event, Thread
from PyQt6.QtWidgets import QMessageBox
from unittest.mock import Mock
import os, ctypes
s = w.settings_sidebar
editor = w.open_workspace()
app.processEvents()
w.workspace_set_option('showColorValueReadout',not w.cfg.get('showColorValueReadout'))
app.processEvents()
assert editor._edit_history.can_undo
config.start_config_writer()
started, release = Event(), Event()
real = config._atomic_write_json
warnings = []
QMessageBox.warning = lambda *args: warnings.append(args)
exit_fn, win_dll = os._exit, ctypes.WinDLL
os._exit = Mock()
ctypes.WinDLL = Mock()
def fail(path, data):
    started.set()
    assert release.wait(5)
    raise PermissionError('simulated lock')
config._atomic_write_json = fail
w.cfg['exitProbe'] = 1
config.save_hotkey_config(w.cfg)
assert started.wait(5)
observed = []
def unblock():
    cv = config._writer._cv
    with cv:
        if cv.wait_for(lambda: any(k.endswith(config.CFG_NAME) for k in config._writer._latest), 5):
            observed.append(not os._exit.called and not ctypes.WinDLL.called)
    release.set()
t = Thread(target=unblock)
t.start()
if entry == 'update':
    try:
        s._flush_state_before_update()
    except OSError:
        warnings.append(True)
elif entry == 'tray':
    w._finish_quit()
else:
    w._relaunch_as_admin()
t.join()
assert observed == [True] and warnings and not os._exit.called and not ctypes.WinDLL.called
assert w.isVisible() and w.isEnabled() and w.cfg['exitProbe'] == 1
assert w.editor_for(None) is editor and editor._edit_history.can_undo
os._exit, ctypes.WinDLL = exit_fn, win_dll
config._atomic_write_json = real
w.cfg['exitProbe'] = 2
''')
    data = tmp_path / 'Colorink'
    assert json.loads((data / config.HOTKEY_CFG_NAME).read_bytes())['exitProbe'] == 2


def test_late_system_service_and_passive_sync(tmp_path):
    _window_case(tmp_path, '''
from core import system_state
s = w.settings_sidebar
seen = []
s._refresh_autostart_status = lambda: seen.append(1)
s.nav.setCurrentRow(6)
service = system_state.install(app)
seen.clear()
service.watcherChanged.emit()
assert seen == [1]
s.show()
from copy import deepcopy
w.cfg.pop('grayscaleFilterRegions', None)
w.cfg.pop('grayscaleFilterRegion', None)
baseline = deepcopy(w.cfg)
w._sync_sidebar_grayscale_ui()
s.refresh_ui()
assert s.cfg is w.cfg and w.cfg == baseline and 'filter' not in s._built_pages
w.sync_thread.software_mode = 'companion'
w.on_sync_status_changed('companion', True)
w.on_sync_error_changed('companion', '', False)
assert 'sync' not in s._built_pages
''')


def test_watcher_rearms_after_directory_disappears(tmp_path, monkeypatch):
    from core import system_state, drawing_startup
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtTest import QSignalSpy
    app = QApplication.instance() or QApplication([])
    service = system_state.SystemState(app)
    root = tmp_path / 'watcher'
    root.mkdir()
    exe = root / 'ColorinkWatcher.exe'
    exe.write_bytes(b'ok')
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    monkeypatch.setattr(drawing_startup, 'support_error', lambda: None if exe.exists() else 'missing')
    service.refresh_watcher()
    service.join()
    try:
        assert Path(tmp_path) in map(Path, service._watch.directories())
        for expected in ('missing', None):
            spy = QSignalSpy(service.watcherChanged)
            if expected:
                exe.unlink()
                root.rmdir()
            else:
                root.mkdir()
                exe.write_bytes(b'ok')
            assert spy.wait(3000)
            service.join()
            assert service.watcher_error == expected
        assert exe in map(Path, service._watch.files())
    finally:
        service.shutdown()


@pytest.mark.parametrize('reason', ['resume', 'unlock'])
def test_resume_requeries_native_topology(reason, monkeypatch):
    from core import system_state, dcomp_grayscale, global_hotkeys
    from PyQt6.QtWidgets import QApplication
    from ui.window.hotkey_mixin import HotkeyMixin
    from types import SimpleNamespace
    app = QApplication.instance() or QApplication([])
    service = system_state.SystemState(app)
    monkeypatch.setattr(system_state, 'current', lambda: service)
    monkeypatch.setattr(dcomp_grayscale, '_enumerate_native_screens', lambda: [{'name': 'new'}])
    monkeypatch.setattr(global_hotkeys, 'recover_hooks', lambda **kw: None)
    assert service.displays() == []
    try:
        HotkeyMixin._on_system_resume_or_unlock(SimpleNamespace(_reset_transient_interactions=lambda **kw: None), reason)
        service.join()
        assert service.displays() == [{'name': 'new'}]
    finally:
        service.shutdown()


def test_panel_actions_commit_history_at_business_boundary(tmp_path):
    _window_case(tmp_path, '''
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from ui.panels import drag, tree
w.save_panel_layout(tree.Split(tree.HORIZONTAL, (tree.Tabs(('history','mixer')), tree.Leaf('sliders.rgb'))))
w.refresh_slider_visibility_and_order()
e = w.open_workspace()
app.processEvents()
h = w.panel_host
history = e._edit_history
bar = h._tabs[0][0].tabBar()
assert history.can_undo is False
height = w.height()
QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(1).center())
app.processEvents()
assert w.height() == height
assert history.can_undo and e.undo.isEnabled() and len(history.past) == 2
assert h._tabs[0][0].currentIndex()==1
e._undo()
app.processEvents()
assert h._tabs[0][0].currentIndex()==0 and e.redo.isEnabled()
e._redo()
app.processEvents()
assert h._tabs[0][0].currentIndex()==1
split = h._splitters[0][0]
split.moveSplitter(110, 1)
app.processEvents()
assert len(history.past)==3, len(history.past)
drag._begin_panel_drag('history')
drag._begin_panel_drag('history')
bar = h._tabs[0][0].tabBar()
bar.moveTab(0,1)
h._commit_tab_reorder(bar)
drag._end_panel_drag('history')
app.processEvents()
assert len(history.past)==3
drag._end_panel_drag('history')
app.processEvents()
assert len(history.past)==4, len(history.past)
w.workspace_set_option('showColorValueReadout',not w.cfg.get('showColorValueReadout'))
app.processEvents()
assert len(history.past)==5
assert w.float_panel('history', position=QPoint(120, 100))
app.processEvents()
assert len(history.past)==6, len(history.past)
assert w.dock_panel('history')
app.processEvents()
assert len(history.past)==7, len(history.past)
assert not e._settle.isActive()
w.finish_workspace()
''')


def test_grouped_float_preset_respects_locks_and_display_fallback(tmp_path):
    _window_case(tmp_path, '''
from ui.workspace_presets import current_snapshot
from ui.panels import tree
from copy import deepcopy
snap = current_snapshot(w)
rect = [120,80,340,260]
snap['floatingPanels']={'history': {'rect': rect, 'onTop': True, 'tree': tree.Tabs(('history','mixer')).to_json()},
                        'mixer': {'rect': rect, 'onTop': True, 'group':'history'}}
w.workspace_apply(snap)
app.processEvents()
w._save_floating_state()
win = w.floating_windows()['history']
assert win is w.floating_windows()['mixer']
state = current_snapshot(w)
main = w.main_window_rect()
w.cfg['lockWindowSize'] = True
state['windowRect'][2] += 41
for rec in state['floatingPanels'].values():
    rec['rect'][0] = 48000
w.workspace_apply(state)
app.processEvents()
assert w.main_window_rect()[2] == main[2] and win is w.floating_windows()['history']
assert any(s.geometry().intersects(win.geometry()) for s in app.screens())
''')


def test_hung_receiver_does_not_block_secondary(monkeypatch):
    from uuid import uuid4
    from core import instance
    primary = instance.acquire(uuid4().hex, ['owner'])
    entered, resume = threading.Event(), threading.Event()

    def hang(argv):
        entered.set()
        resume.wait(5)

    primary.bind(hang)
    monkeypatch.setattr(instance, '_IPC_MS', 250)
    try:
        with pytest.raises(TimeoutError):
            instance._deliver(primary.hwnd, ['wake'])
        assert entered.is_set()
    finally:
        resume.set()
        primary.close()


def test_float_drag_geometry_is_session_history_not_shared_preset(tmp_path):
    _window_case(tmp_path, '''
assert w.float_panel('history', position=QPoint(120, 100))
win = w.floating_windows()['history']
e = w.open_workspace(win)
app.processEvents()
start = win.geometry_record()
win.move(win.x() + 24, win.y() + 17)
end = win.geometry_record()
win.geometry_changed.emit(win.panel_id)
app.processEvents()
assert len(e._edit_history.past) == 2 and e.undo.isEnabled()
assert 'rect' not in e.session.workspace_float_snapshot()
e._undo()
app.processEvents()
assert win.geometry_record() == start
e._redo()
app.processEvents()
assert win.geometry_record() == end
w.finish_workspace(win)
''')


def test_exit_consumes_transaction_before_queued_delivery(tmp_path):
    _window_case(tmp_path, '''
from core import drawing_startup, system_state
from threading import Event, Thread
from ui.window.exit_state import prepare_exit, cancel_exit
from pathlib import Path
import json
config.start_config_writer()
service = system_state.install(app)
service.join()
s = w.settings_sidebar
s.nav.setCurrentRow(6)
w.cfg.update(pickerZoom=7, noFocusMode=False)
config.save_hotkey_config_checked(w.cfg)
s.refresh_ui()
started, release = Event(), Event()
original = config._atomic_write_json
def block(path, data):
    started.set()
    assert release.wait(5)
    original(path, data)
config._atomic_write_json = block
drawing_startup.autostart.is_autostart_supported = lambda: False
assert not s._commit_startup(drawing_startup.import_config, imported={'pickerZoom': 15})
assert started.wait(5)
w.cfg['noFocusMode'] = True
config.save_hotkey_config(w.cfg)
observed = []
def unblock():
    writer = config._writer
    with writer._cv:
        if writer._cv.wait_for(lambda: writer._collector is not None and any(k.endswith(config.CFG_NAME) for k in writer._latest), 5):
            try:
                writer.submit('unused', {})
            except RuntimeError:
                observed.append(True)
    release.set()
t = Thread(target=unblock)
t.start()
prepare_exit(w)
t.join()
assert observed == [True] and s._transaction is None and config._writer.frozen
path = Path(config.get_user_data_dir()) / config.HOTKEY_CFG_NAME
for cfg in [json.loads(path.read_bytes()), w.cfg, s.cfg]:
    assert cfg['pickerZoom'] == 15 and cfg['noFocusMode']
cancel_exit(w)
app.processEvents()
assert s.isEnabled() and s.cfg is w.cfg
''')


def test_preset_geometry_on_negative_second_screen(monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtCore import QRect
    from ui.window import workspace, floating_mixin
    left = SimpleNamespace(geometry=lambda: QRect(-1920, 0, 1920, 1080),
                           availableGeometry=lambda: QRect(-1920, 0, 1920, 1040))
    right = SimpleNamespace(geometry=lambda: QRect(0, 0, 1920, 1080),
                            availableGeometry=lambda: QRect(0, 0, 1920, 1040))
    app = SimpleNamespace(screens=lambda: [right, left])
    monkeypatch.setattr(workspace, 'QApplication', app)
    monkeypatch.setattr(floating_mixin, 'QApplication', app)
    rect = (-900, 300, 350, 400)
    assert workspace._clamp_main_window_rect(*rect) == rect
    host = floating_mixin.FloatingPanelsMixin()
    host.cfg = {'floatingPanels': {'history': {'rect': list(rect), 'onTop': True}}}
    assert floating_mixin.FloatingPanelsMixin._floating_geometry(host, 'history', None, None) == rect
