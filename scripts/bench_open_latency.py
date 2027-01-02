"""Windows-only Stage 2 benchmark: real HWNDs on a separate, never switched desktop.

Run from repository root: python scripts/bench_open_latency.py scratch/stage2/trial -n 5
A fresh APPDATA and lock namespace per primary prevent interference with live apps.
"""
import json
import math
import os
import sys


def isolate(window_type):
    from core import drawing_startup, watcher_handoff, memory_sync
    from core.photoshop_script_bridge import PhotoshopScriptBridge
    from PyQt6.QtWidgets import QSystemTrayIcon

    def noop(*args, **kwargs):
        pass
    from core import global_hotkeys
    global_hotkeys.unbind_all = noop  # keyboard.unhook_all can initialize a listener.
    drawing_startup.sync_startup = noop
    watcher_handoff.signal_main_ready = noop
    PhotoshopScriptBridge.upgrade_if_installed = noop
    memory_sync.MemorySyncThread.start = noop
    window_type.init_hotkeys = window_type.update_hotkey_bindings = noop
    window_type._check_updates_silently = window_type._check_pen_notice = noop
    QSystemTrayIcon.show = noop


def handles(window):
    return {pid: int(win.winId()) for pid, win in {'main': window, **window.floating_windows()}.items()}


def save_presets(window, editor):
    from ui.workspace_presets import presets_by_id
    session = editor.switcher.session
    keys = []
    for name in ('A', 'B'):
        if keys:
            win = window.floating_windows()['history']
            win.move(win.x() + 40, win.y())
        window._save_floating_state(persist=False)
        session.save(name)
        keys.append(session.key)
    return keys, presets_by_id(window.cfg), handles(window)


def check_preset(window, state, original):
    live = {'main': window.main_window_rect(), **{
        pid: list(win.geometry_record()) for pid, win in window.floating_windows().items()}}
    expected = {'main': state['windowRect'], **{
        pid: rec['rect'] for pid, rec in state['floatingPanels'].items()}}
    if live != expected or handles(window) != original:
        raise AssertionError((live, expected, handles(window), original))


_OVERLAYS = ('picker', 'theme', 'quick', 'region', 'palette', 'sponsor', 'companion')


def _surfaces(app, window, advance):
    from PyQt6.QtCore import QEvent, QObject, Qt, QTimer
    import win32gui
    from core import perf_trace as trace
    from ui import color_picker_overlay as color
    from ui.theme_point_picker import ThemePointPickerSession, ThemePickContext
    from ui.inspection_quick_picker import InspectionQuickPicker
    from ui.region_grayscale_selector import RegionGrayscaleSelector
    from ui.palette_extractor_dialog import PaletteExtractorDialog
    from ui.sponsor_hall import SponsorHallDialog
    from ui.companion_dialog import create_companion_dialog

    # Never install a desktop input hook from the benchmark. Capture real
    # screens on the private desktop; do not store any screenshot contents.
    color._hook_dll = None
    from PyQt6.QtGui import QCursor
    trace.mark('screens', cursor_valid=app.screenAt(QCursor.pos()) is not None, sizes=[[sc.geometry().width(), sc.geometry().height(), sc.devicePixelRatio()]
                                 for sc in app.screens()])

    class Probe(QObject):
        target = None

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.Paint and type(obj).__name__ == self.target:
                self.target = None
                self.widget = obj
                trace.mark('surface.paint', start, **attrs)
                QTimer.singleShot(0, self.dispatch)
            return False

        def dispatch(self):
            trace.mark('surface.dispatch', start, hwnd=int(self.widget.winId()), **attrs)
            advance()

    probe = Probe(window)
    app.installEventFilter(probe)
    for op, cls in zip(_OVERLAYS, ('ColorPickerOverlay', '_ScreenPickerCanvas', 'InspectionQuickPicker',
                                    'RegionGrayscaleSelector', 'PaletteExtractorDialog', 'SponsorHallDialog', 'QDialog')):
        for index in range(4):
            attrs = dict(op=op, index=index, redraw=False)
            probe.target = cls
            start = trace.now()
            trace.mark('surface.start', **attrs)
            if op == 'picker':
                if not index:
                    obj = color.ColorPickerOverlay()
                obj.start()
                stop = obj.stop
            elif op == 'theme':
                if not index:
                    obj = ThemePointPickerSession()
                if not obj.start(ThemePickContext('bar', 'bar', 'default', 'pick')):
                    raise RuntimeError('No screen capture')
                stop = obj.cancel
            elif op == 'region':
                if not index:
                    obj = RegionGrayscaleSelector()
                obj.start_selection()
                stop = obj.stop_selection
            else:
                if op == 'quick':
                    if not index:
                        obj = InspectionQuickPicker()
                    obj.sync_state(backend='dcomp', fs_mode='oklch', rg_mode='oklch',
                                   fs_active=bool(index % 2), rg_active=False)
                elif op == 'palette':
                    obj = PaletteExtractorDialog()
                elif op == 'sponsor':
                    obj = SponsorHallDialog(auto_refresh=False)
                else:
                    obj = create_companion_dialog()
                obj.show()
                stop = obj.hide if op == 'quick' else obj.reject
            yield None
            yield 45
            attrs = dict(op=op, index=index, redraw=True)
            probe.target = cls
            start = trace.now()
            trace.mark('surface.start', **attrs)
            probe.widget.update()
            yield None
            if op in ('picker', 'theme'):
                # Redraw at the original cadence; validate complete snapshots
                # at teardown, not against an arbitrary time after first Paint.
                while obj._captures.pending:
                    if not obj._captures._timer.isActive():
                        raise RuntimeError(f'Stalled {op} screen capture')
                    yield 0
                shots = obj._shots if op == 'picker' else obj._snapshots
                if len(shots) != len(app.screens()):
                    raise RuntimeError(f'Incomplete {op} screen capture')
                trace.mark('capture.complete', op=op, index=index, screens=len(shots),
                           image_ready=obj._magnifier_img is not None if op == 'picker' else obj._current_grid is not None)
            if op == 'companion' and index == 3:
                yield 150
                native_enum = win32gui.EnumWindows
                calls = ticks = 0

                def count(*args, **kwargs):
                    nonlocal calls
                    calls += 1
                    return native_enum(*args, **kwargs)

                def pulse():
                    nonlocal prev, ticks
                    ticks += 1
                    trace.mark('idle.interval', prev)
                    prev = trace.now()

                timer = QTimer(window)
                timer.setTimerType(Qt.TimerType.PreciseTimer)
                timer.timeout.connect(pulse)
                win32gui.EnumWindows = count
                prev = origin = trace.now()
                trace.mark('idle.start')
                timer.start(5)
                try:
                    yield 2200
                finally:
                    timer.stop()
                    win32gui.EnumWindows = native_enum
                trace.mark('idle.end', origin, calls=calls, ticks=ticks)
            stop()
            if op in ('palette', 'sponsor', 'companion'):
                obj.deleteLater()
            yield 45
    app.removeEventFilter(probe)
    probe.deleteLater()


def _surface_rows(events, file, data, *, counted=False):
    rows = iter(e for e in events if e['event'].startswith(('surface.', 'idle.', 'screens')))
    header = next(rows)
    if (header['event'] != 'screens' or not header['sizes']
            or any(len(s) != 3 or not all(0 < n < math.inf for n in s) for s in header['sizes'])):
        raise ValueError(f'Missing screens: {file}')
    if counted:
        if type(header['cursor_valid']) is not bool:
            raise ValueError(f'Invalid cursor status: {file}')
        captures = []
        for e in events:
            if e['event'] == 'capture.complete':
                if (type(e['image_ready']) is not bool or type(e['screens']) is not int
                        or not e['image_ready'] and (e['op'] == 'theme' or header['cursor_valid'])):
                    raise ValueError(f'Invalid snapshot status: {file}')
                captures.append((e['op'], e['index'], e['screens']))
        if captures != [(op, i, len(header['sizes'])) for op in ('picker', 'theme') for i in range(4)]:
            raise ValueError(f'Incomplete screens: {file}')
    last = header['t_ms']
    for op in _OVERLAYS:
        for i in range(4):
            for redraw in (False, True):
                for key in ('start', 'paint', 'dispatch'):
                    e = next(rows)
                    if (e['ui'] is not True or not last <= e['t_ms'] < math.inf
                            or e['event'] != 'surface.' + key or e['op'] != op or e['index'] != i
                            or e['redraw'] is not redraw or not 0 <= e['ms'] < math.inf):
                        raise ValueError(f'Invalid surface trace: {file}')
                    last = e['t_ms']
                    if key == 'start':
                        origin = last
                    else:
                        if not math.isclose(last - origin, e['ms'], abs_tol=1.0):
                            raise ValueError(f'Invalid surface duration: {file}')
                        group = 'redraw' if redraw else ('first' if not i else 'repeat')
                        data[f'{op}.{group}.{key}'].append(e['ms'])
                    if key == 'dispatch' and (type(e['hwnd']) is not int or e['hwnd'] <= 0):
                        raise ValueError(f'Invalid handle: {file}')
    idle = next(rows)
    if idle['event'] != 'idle.start' or not last <= idle['t_ms'] < math.inf:
        raise ValueError(f'Missing idle: {file}')
    e = next(rows)
    last = idle['t_ms']
    ticks = []
    while e['event'] == 'idle.interval':
        if (e['ui'] is not True or not last <= e['t_ms'] < math.inf
                or not math.isclose(e['t_ms'] - last, e['ms'], abs_tol=1.0)):
            raise ValueError(f'Invalid idle interval: {file}')
        last = e['t_ms']
        ticks.append(e['ms'])
        e = next(rows)
    if (not ticks or e['event'] != 'idle.end' or next(rows, None) or not e['ms'] >= sum(ticks)
            or not last <= e['t_ms'] < math.inf or not math.isclose(
                e['t_ms'] - idle['t_ms'], e['ms'], abs_tol=1.0)
            or (counted and (type(e['ticks']) is not int or e['ticks'] != len(ticks)))
            or not all(0 <= t < math.inf for t in ticks) or type(e['calls']) is not int or e['calls'] < 0):
        raise ValueError(f'Invalid idle trace: {file}')
    data['idle.interval'].extend(ticks)
    data['idle.enum'].append(e['calls'])
    data['idle.duration'].append(e['ms'])


def exercise(app, window):
    from core import perf_trace as trace
    from PyQt6.QtCore import QEvent, QObject, QTimer, QPoint, Qt, QWinEventNotifier
    import win32event
    import win32con

    name = os.environ['COLORINK_BENCH_ID']
    ready, done = (win32event.OpenEvent(win32con.SYNCHRONIZE | 2, False, name + suffix)
                   for suffix in ('ready', 'done'))
    period = QTimer(window)
    period.setTimerType(Qt.TimerType.PreciseTimer)
    last = trace.now()

    def heartbeat():
        nonlocal last
        trace.mark('tick', last)
        last = trace.now()
    period.timeout.connect(heartbeat)
    period.start(5)

    class Probe(QObject):
        waiting = False
        target = None

        def eventFilter(self, obj, event):
            if self.waiting and obj is window and event.type() == QEvent.Type.Show:
                self.waiting = False
                QTimer.singleShot(0, advance)
            if obj is self.target and event.type() == QEvent.Type.Paint:
                self.target = None
                trace.mark('preset.paint')
                QTimer.singleShot(0, self.painted)
            return False

        def painted(self):
            trace.mark('preset.dispatch')
            advance()

    probe = Probe(window)
    window.installEventFilter(probe)
    original = int(window.winId())
    trace.mark('original', hwnd=original)
    restored = win32event.OpenEvent(2, False, name + 'restored')

    def steps():
        yield 1150
        period.stop()
        for index in range(3):
            window.hide()
            probe.waiting = True
            win32event.SetEvent(ready)
            yield None
            if not window.isVisible() or window.isMinimized() or int(window.winId()) != original:
                raise RuntimeError('Secondary did not restore original HWND')
            trace.mark('wake.restored', index=index, hwnd=original)
            win32event.SetEvent(restored)
        handoff = QWinEventNotifier(int(done), window)
        handoff.activated.connect(lambda _: advance())
        yield None
        handoff.setEnabled(False)
        if os.environ['COLORINK_BENCH_FULL'] == '1':
            for index in range(6):
                trace.mark('action', op='settings', index=index)
                window.toggle_settings_sidebar()
                yield 90
                if index == 0:
                    for j in range(14):
                        page = (j + 1) % 7
                        trace.mark('action', op='page', index=j)
                        start = trace.now()
                        window.settings_sidebar.nav.setCurrentRow(page)
                        trace.mark('page', start, page=page)
                        yield 60
                window.toggle_settings_sidebar()
                yield 55
            for kind in ('main', 'float'):
                if kind == 'float':
                    for x, pid in enumerate(('history', 'mixer', 'sliders.rgb')):
                        if not window.float_panel(pid, position=QPoint(100 + 320 * x, 80)):
                            raise RuntimeError(pid)
                    yield 110
                target = None if kind == 'main' else window.floating_windows()['history']
                for index in range(20 if target is None else 6):
                    trace.mark('action', op=kind, index=index)
                    window.open_workspace(target)
                    yield 85
                    trace.mark('close', op=kind, index=index)
                    window.finish_workspace(target)
                    yield 65
                    trace.mark('parked', op=kind, index=index,
                               count=len((target or window).panel_host._parked_frames))
            trace.mark('prepare.presets')
            editor = window.open_workspace()
            yield 110
            keys, states, original_handles = save_presets(window, editor)
            trace.mark('presets.saved', hwnds=original_handles)
            yield 90
            for index in range(8):
                key = keys[index % 2]
                trace.mark('action', op='preset', index=index)
                start = trace.now()
                editor.switcher.select_preset(key)
                trace.mark('preset', start, windows=len(set(window.floating_windows().values())))
                # Moving a native window need not invalidate its pixels. Request
                # the same update on both builds to measure Paint and Dispatch.
                target = probe.target = window.floating_windows()['history']
                target.installEventFilter(probe)
                target.update()
                yield None
                target.removeEventFilter(probe)
                trace.mark('verify', reused=handles(window) == original_handles, hwnds=handles(window))
                check_preset(window, states[key], original_handles)
                yield 90
            window.finish_workspace()
            yield 150
            yield from _surfaces(app, window, advance)
        trace.mark('complete')
        trace.flush()
        window._finish_quit()

    tasks = steps()

    def advance():
        try:
            delay = next(tasks)
        except StopIteration:
            return
        except Exception:
            sys.excepthook(*sys.exc_info())
            app.exit(2)
            return
        if delay is not None:
            QTimer.singleShot(delay, advance)
    QTimer.singleShot(0, advance)


def _actions():
    for op, count in (('settings', 6), ('main', 20), ('float', 6), ('preset', 8)):
        if op == 'preset':
            yield 'prepare.presets', {}
            yield 'WorkspaceEditor.paint', {}
            yield 'WorkspaceEditor.dispatch', {}
            yield 'presets.saved', {}
        for index in range(count):
            action = dict(op=op, index=index)
            yield 'action', action
            if op == 'preset':
                yield 'preset', {'windows': 3}
                yield 'preset.paint', {}
                yield 'preset.dispatch', {}
                yield 'verify', {'reused': True}
            elif op == 'settings':
                yield 'SettingsWindow.paint', {}
                yield 'SettingsWindow.dispatch', {}
                if index == 0:
                    for j in range(14):
                        yield 'action', dict(op='page', index=j)
                        yield 'page', dict(page=(j + 1) % 7)
            else:
                yield 'WorkspaceEditor.paint', {}
                yield 'WorkspaceEditor.dispatch', {}
                yield 'close', action
                yield 'parked', action


def _validate(events, startup_only, file):
    def require(ok, detail):
        if not ok:
            raise ValueError(f'{file}: {detail}')

    required = ['entry', 'instance', 'imports', 'qapp', 'pre_window', 'show', 'original', 'complete']
    require([e['event'] for e in events if e['event'] in required] == required, 'startup sequence')
    require(next(e['primary'] for e in events if e['event'] == 'instance') is True, 'missing primary')
    original = next(e['hwnd'] for e in events if e['event'] == 'original')
    require(type(original) is int and original > 0, 'invalid primary HWND')
    main = [e['event'] for e in events if e['event'] in ('MainWindow.paint', 'MainWindow.dispatch')]
    require(main == ['MainWindow.paint', 'MainWindow.dispatch'] * 4, 'unpaired main/wake paint')
    expected = [('wake.restored', dict(index=i, hwnd=original)) for i in range(3)]
    actions = list(_actions())
    keys = {name for name, _ in actions} | {'wake.restored', 'complete'}
    if not startup_only:
        expected.extend(actions)
    expected.append(('complete', {}))
    actual = [e for e in events if e['event'] in keys]
    require(len(expected) == len(actual), 'missing or extra action/event')
    handles = None
    last = next(e['t_ms'] for e in events if e['event'] == 'original')
    for (name, attrs), event in zip(expected, actual):
        require(event['event'] == name and all(event.get(k) == v for k, v in attrs.items()),
                f'expected {name} {attrs}, found {event}')
        require(math.isfinite(event['t_ms']) and event['t_ms'] >= last, 'invalid event timestamp')
        last = event['t_ms']
        if name in ('presets.saved', 'verify'):
            ids = event['hwnds']
            require(set(ids) == {'main', 'history', 'mixer', 'sliders.rgb'} and ids['main'] == original
                    and all(type(h) is int and h > 0 for h in ids.values()) and len(set(ids.values())) == 4
                    and (name == 'presets.saved' or (event['reused'] is True and ids == handles)), 'HWND mismatch')
            handles = ids


def summarize(out):
    try:
        return _summarize(out)
    except (KeyError, TypeError, OSError, StopIteration, AttributeError) as exc:
        raise ValueError(f'Incomplete trace in {out}: {exc}') from exc


def _summarize(out):
    from collections import defaultdict, Counter
    manifest = json.loads((out / 'manifest.json').read_text())
    runs, startup_only = manifest['runs'], manifest['startup_only']
    if (type(runs) is not int or runs < 1 or type(startup_only) is not bool
            or {f.parent.name for f in out.glob('*/primary.jsonl')} != set(map(str, range(runs)))):
        raise ValueError(f'Invalid run set: {out}')
    data = defaultdict(list)
    for file in sorted(out.glob('*/primary.jsonl')):
        events = [json.loads(line) for line in file.read_text(encoding='utf8').splitlines()]
        _validate(events, startup_only, file)
        stage = manifest.get('stage')
        if stage != 2 and (stage is not None or 'counted' in manifest
                           or any(e['event'].startswith(('screens', 'idle.', 'surface.')) for e in events)):
            raise ValueError(f'Invalid stage: {file}')
        if stage == 2 and not startup_only:
            _surface_rows(events, file, data, counted=manifest.get('counted', False))
        first = next(e for e in events if e['event'] == 'MainWindow.paint')
        startup = Counter(e['event'] for e in events if e['t_ms'] <= first['t_ms'])
        for key in ('config_read', 'set_tree', 'MainWindow.apply_style'):
            data['startup.' + key].append(startup[key])
        counts = Counter(e['event'] for e in events if e['ui'])
        for key in ('fsync', 'watcher_sha', 'display_query'):
            data['ui.' + key].append(counts[key])
        for key in ('entry', 'imports', 'qapp', 'show', 'MainWindow.paint', 'MainWindow.dispatch'):
            data[key].append(next(e['t_ms'] for e in events if e['event'] == key))
        for key in ('MainWindow._prepare_grayscale_backend', 'tick'):
            data[key].append(max((e['ms'] for e in events if e['event'] == key and e['ui']), default=0))
        start = next(e['t_ms'] for e in events if e['event'] == 'pre_window')
        data['T800.tick'].append(max((e['ms'] for e in events if e['event'] == 'tick'
                                      and 700 <= e['t_ms'] - start <= 1000), default=0))
        action = None
        for e in events:
            key = e['event']
            if key == 'action':
                action = e
                op = e['op']
                label = op + ('.cold' if e['index'] < (7 if op == 'page' else 1) else '.hot')
                mounts = 0
            elif key in ('page', 'preset'):
                data[label if key == 'page' else key].append(e['ms'])
                if key == 'preset':
                    if e['windows'] != 3:
                        raise ValueError(f'Expected three floating windows: {file}')
            elif key in ('preset.paint', 'preset.dispatch'):
                data[key].append(e['t_ms'] - action['t_ms'])
            elif key == 'parked' and e['op'] == 'main':
                data['parked'].append(e['count'])
            elif action and key == 'set_tree':
                mounts += 1
            elif action and key in ('SettingsWindow.paint', 'WorkspaceEditor.paint',
                                    'SettingsWindow.dispatch', 'WorkspaceEditor.dispatch'):
                data[label + '.' + key.split('.')[-1]].append(e['t_ms'] - action['t_ms'])
                if key.endswith('dispatch'):
                    data[label + '.mounts'].append(mounts)
                    action = None
        origins = json.loads((file.parent / 'origins.json').read_text())
        if (set(origins) != {'primary', 'wake0', 'wake1', 'wake2'}
                or {p.name for p in file.parent.glob('wake*.jsonl')} != {f'wake{i}.jsonl' for i in range(3)}):
            raise ValueError(f'Invalid wake set: {file}')
        wakes = [e for e in events if e['event'] == 'wake.restored']
        if len(wakes) != 3 or len({e['hwnd'] for e in wakes}) != 1:
            raise ValueError(f'Missing primary window restorations: {file}')
        for index in range(3):
            wake = file.parent / f'wake{index}.jsonl'
            records = [json.loads(line) for line in wake.read_text().splitlines()]
            if [e['event'] for e in records] != ['entry', 'instance']:
                raise ValueError(f'Incomplete wake trace: {wake}')
            lock = records[1]
            if lock['primary'] is not False or lock['t_ms'] < records[0]['t_ms']:
                raise ValueError(f'Wake spawned another primary: {wake}')
            entry = next(e['t_ms'] for e in records if e['event'] == 'entry')
            data['wake.restored'].append(wakes[index]['t_ms'] - (origins[f'wake{index}'] - origins['primary']) / 1e6)
            data['wake.entry'].append(entry)
            data['wake.python'].append(lock['t_ms'] - entry)
            data['wake'].append(lock['t_ms'])
            data['wake.heavy'].append(int(lock['heavy']))
    (out / 'samples.json').write_text(json.dumps(data))
    lines = ['| metric (ms or count) | n | p50 | p95 | max |', '|---|---:|---:|---:|---:|']
    for key, values in data.items():
        values.sort()
        quantiles = [values[math.ceil(len(values) * p) - 1] for p in (.5, .95, 1)]
        lines.append(f'| {key} | {len(values)} | ' + ' | '.join(f'{v:.3f}' for v in quantiles) + ' |')
    table = '\n'.join(lines)
    print(table)
    (out / 'summary.md').write_text(table, encoding='utf8')


def run():
    import argparse
    import subprocess
    import uuid
    from pathlib import Path
    from time import perf_counter_ns
    import win32event
    import win32service
    import win32process
    import win32con
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--exe', type=Path)
    parser.add_argument('-n', type=int, default=5)
    parser.add_argument('--startup-only', action='store_true')
    parser.add_argument('--summary', action='store_true')
    args = parser.parse_args()
    out = args.out.resolve()
    if args.summary:
        return summarize(out)
    out.mkdir(exist_ok=False, parents=True)
    (out / 'manifest.json').write_text(json.dumps({'runs': args.n, 'startup_only': args.startup_only, 'stage': 2, 'counted': True}))
    cmd = [str(args.exe.resolve())] if args.exe else [sys.executable, str(root / 'main.py')]
    (out / 'command.txt').write_text(subprocess.list2cmdline([sys.executable, *sys.argv]), encoding='utf8')
    desktop_id = 'ColorinkPerf' + uuid.uuid4().hex
    desktop = win32service.CreateDesktop(desktop_id, 0, 0x000F01FF, None)
    startup = win32process.STARTUPINFO()
    startup.lpDesktop = desktop_id
    for i in range(args.n):
        folder = out / str(i)
        folder.mkdir()
        name = uuid.uuid4().hex
        ready, restored, done = (win32event.CreateEvent(None, False, False, name + suffix)
                                 for suffix in ('ready', 'restored', 'done'))
        os.environ.update(APPDATA=str(folder), LOCALAPPDATA=str(folder), USERPROFILE=str(folder),
                          TEMP=str(folder), TMP=str(folder))
        from core import config
        cfg = config.default_hotkey_config()
        cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, panelDrag=False, companionAutoPrompt=False,
                   showSlidersHistory=True, showSlidersMixer=True, showSlidersRGB=True)
        config.save_hotkey_config_checked(cfg)

        def launch(log):
            env = dict(os.environ, COLORINK_PERF_TRACE='1', COLORINK_BENCH_ID=name,
                       COLORINK_PERF_TRACE_FILE=str(folder / (log + '.jsonl')),
                       COLORINK_BENCH_FULL=str(int(not args.startup_only)), PYTHONUTF8='1')
            origins[log] = perf_counter_ns()
            env['COLORINK_PERF_ORIGIN'] = str(origins[log])
            proc, thread, _, _ = win32process.CreateProcess(None, subprocess.list2cmdline(cmd), None, None,
                                                           False, win32con.CREATE_NO_WINDOW, env, str(root), startup)
            thread.Close()
            return proc

        def check(proc):
            if win32event.WaitForSingleObject(proc, 60000) != 0 or win32process.GetExitCodeProcess(proc):
                raise RuntimeError((folder, win32process.GetExitCodeProcess(proc)))
            proc.Close()

        origins = {}
        primary = launch('primary')
        try:
            for j in range(3):
                if win32event.WaitForMultipleObjects([ready, primary], False, 60000) != 0:
                    raise RuntimeError(f'Primary failed: {folder}')
                check(launch('wake' + str(j)))
                if win32event.WaitForMultipleObjects([restored, primary], False, 10000) != 0:
                    raise RuntimeError(f'Wake failed: {folder}')
            (folder / 'origins.json').write_text(json.dumps(origins))
        finally:
            win32event.SetEvent(done)
        check(primary)
        print('finished', i, flush=True)
    desktop.CloseDesktop()
    summarize(out)


if __name__ == '__main__':
    run()
