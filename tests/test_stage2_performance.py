"""Stage 2 regressions: isolate native aborts in their own Python process."""
import os
import subprocess
import sys


def test_companion_destruction_during_cyclic_gc_and_pending_scan(tmp_path):
    code = '''
import gc
from PyQt6 import sip
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication, QWidget
from ui.companion_dialog import create_companion_dialog
app = QApplication([])
for visible in (False, True):
    dlg = create_companion_dialog(auto_show_without_activating=True, find_qr_window_cb=lambda: None)
    if visible:
        dlg.show()
        app.processEvents()
    dlg.reject()
    if visible:
        dlg.deleteLater()
    del dlg
    gc.collect()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not app._colorink_window_events.listeners
restored = []
dlg = create_companion_dialog(find_qr_window_cb=lambda: None,
    hide_for_scan_cb=lambda dialog: 'snapshot',
    restore_after_scan_cb=lambda snap, dialog: restored.append((snap, dialog)))
dlg.trigger_scan()
assert dlg.is_scanning()
sip.delete(dlg)
assert restored == [('snapshot', None)]
assert not app._colorink_window_events.listeners
class Host(QWidget):
    def restore(self, snapshot, dialog):
        restored.append((snapshot, dialog))
host = Host()
dlg = create_companion_dialog(host, find_qr_window_cb=lambda: None,
    hide_for_scan_cb=lambda dialog: 'owner', restore_after_scan_cb=host.restore)
dlg.trigger_scan()
sip.delete(host)
assert sip.isdeleted(dlg)
assert restored == [('snapshot', None)]
assert not app._colorink_window_events.listeners
'''
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
               LOCALAPPDATA=str(tmp_path), USERPROFILE=str(tmp_path))
    result = subprocess.run([sys.executable, '-X', 'faulthandler', '-c', code],
                            env=env, capture_output=True)
    assert result.returncode == 0, (result.returncode, result.stderr)


def test_companion_watch_before_deferred_delete(tmp_path):
    code = '''
import gc
import threading
import weakref
from PyQt6.QtCore import QEvent
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication
from ui.companion_dialog import create_companion_dialog
from ui.window_events import WindowWatch
app = QApplication([])
ticks = []
dlg = create_companion_dialog(find_qr_window_cb=lambda: ticks.append(1))
watch = dlg.findChild(WindowWatch)
watch.timeout.emit()
assert ticks == [1, 1]  # initial lookup and live watch
watch.setInterval(0)  # make the next real timer event due without waiting
refs = [weakref.ref(obj) for obj in (dlg, watch, dlg.watch_tick)]
spy = QSignalSpy(watch.timeout)
owners = [dlg]
del dlg, watch

def release():
    owners.clear()  # drop the last external reference on the collecting thread
    gc.collect()

worker = threading.Thread(target=release)
worker.start()
worker.join()
assert all(ref() is None for ref in refs)
assert app._colorink_window_events.listeners  # native timer still pending deletion
app.processEvents()
assert len(spy) == 1  # native timeout fired, but no call into the dead closure
assert ticks == [1, 1]
app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
assert not app._colorink_window_events.listeners
'''
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
               LOCALAPPDATA=str(tmp_path), USERPROFILE=str(tmp_path))
    result = subprocess.run([sys.executable, '-X', 'faulthandler', '-c', code],
                            env=env, capture_output=True)
    assert result.returncode == 0, (result.returncode, result.stderr)


def test_dialog_job_thread_affinity_supersession_and_owner_teardown(tmp_path):
    code = '''
from threading import current_thread, main_thread, Event
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication, QWidget
from PyQt6.QtCore import QEventLoop, QTimer
from ui.dialog_job import DialogJob
app = QApplication([])
owner = QWidget()
job = DialogJob(owner, 'test')
started, release = Event(), Event()
threads, results = [], []
def blocked():
    threads.append(current_thread())
    started.set()
    release.wait()
    return 1
loop = QEventLoop()
def result(value):
    results.append((current_thread(), value))
    loop.quit()
job.submit(blocked, result)
assert started.wait(5)
job.submit(lambda: 2, result)
job.submit(lambda: 3, result)
release.set()
QTimer.singleShot(5000, loop.quit)
loop.exec()
assert results == [(main_thread(), 3)] and threads[0] is not main_thread()
started.clear()
release.clear()
job.submit(blocked, result)
assert started.wait(5)
sip.delete(owner)
assert sip.isdeleted(job) and job._closed.is_set()
release.set()
threads[-1].join(5)
assert not threads[-1].is_alive()
app.processEvents()
assert results == [(main_thread(), 3)]
'''
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
               LOCALAPPDATA=str(tmp_path), USERPROFILE=str(tmp_path))
    result = subprocess.run([sys.executable, '-X', 'faulthandler', '-c', code],
                            env=env, capture_output=True)
    assert result.returncode == 0, (result.returncode, result.stderr)


def test_stage2_trace_damage():
    from collections import defaultdict
    from copy import deepcopy
    import pytest
    from scripts.bench_open_latency import _OVERLAYS, _surface_rows
    events = [dict(event='screens', t_ms=0, cursor_valid=True, sizes=[[100, 100, 1.5]])]
    for op in _OVERLAYS:
        for i in range(4):
            for redraw in (False, True):
                for n, key in enumerate(('start', 'paint', 'dispatch')):
                    events.append(dict(event='surface.' + key, op=op, index=i, redraw=redraw,
                                       t_ms=len(events), ms=n, ui=True, hwnd=42))
            if op in ('picker', 'theme'):
                events.append(dict(event='capture.complete', op=op, index=i, screens=1, image_ready=True))
    events.extend([dict(event='idle.start', t_ms=200),
                   dict(event='idle.interval', t_ms=205, ms=5, ui=True),
                   dict(event='idle.interval', t_ms=210, ms=5, ui=True),
                   dict(event='idle.end', t_ms=211, ms=11, calls=0, ticks=2)])
    data = defaultdict(list)
    _surface_rows(events, 'fixture', data, counted=True)
    assert data['picker.first.paint'] == [1] and data['idle.interval'] == [5, 5]
    for index, value in ((0, dict(sizes=[])), (2, dict(ms=float('nan'))),
                         (3, dict(hwnd=True)), (3, dict(t_ms=0)), (7, dict(screens=0)),
                         (7, dict(image_ready=False)),
                         (-2, dict(ms=1)), (-1, dict(ticks=1)), (-1, dict(calls=-1))):
        damaged = deepcopy(events)
        damaged[index].update(value)
        with pytest.raises(ValueError):
            _surface_rows(damaged, 'fixture', defaultdict(list), counted=True)


def test_screen_pixels_mixed_dpi_seams_and_box_average():
    from PyQt6.QtCore import QPoint, QRect
    from PyQt6.QtGui import QImage, QColor
    from ui.theme_point_picker import ScreenSnapshot, sample_snapshot_pixel, sample_snapshot_grid
    from ui.color_picker_overlay import ColorPickerOverlay, _extract_magnifier_image
    image = QImage(12, 12, QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(1.5)
    for x in range(12):
        for y in range(12):
            image.setPixelColor(x, y, QColor(x, y, 213))
    other = QImage(10, 10, QImage.Format.Format_RGB32)
    other.fill(QColor(25, 46, 99))
    snapshots = [ScreenSnapshot(QRect(-8, 0, 8, 8), 1.5, image, None),
                 ScreenSnapshot(QRect(0, 0, 8, 8), 1.25, other, None)]
    assert sample_snapshot_pixel(snapshots, QPoint(-5, 3)) == (5, 5, 213)
    assert sample_snapshot_pixel(snapshots, QPoint(-1, 7)) == (11, 11, 213)
    assert sample_snapshot_pixel(snapshots, QPoint(0, 0)) == (25, 46, 99)
    grid = sample_snapshot_grid(snapshots, QPoint(-8, 0), 2)
    assert grid[0][0] == (20, 20, 20) and grid[4][4] == (2, 2, 213)
    crop = _extract_magnifier_image(image, 0, 0, 2)
    assert crop.pixelColor(4, 4).getRgb() == (2, 2, 213, 255)
    assert _extract_magnifier_image(image, 6, 6, 2).devicePixelRatio() == 1
    assert ColorPickerOverlay._average_from_image(image, 0, 0, 5) == (1, 1, 213)
    assert ColorPickerOverlay._average_from_image(image, 6, 7, 3) == (6, 7, 213)
    assert ColorPickerOverlay._average_from_image(image, -4, 0, 3) is None


def test_screen_queue_starts_at_cursor_and_cancels(monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtCore import QPoint, QRect, QObject
    from ui import screen_capture
    screens = [SimpleNamespace(geometry=lambda x=x: QRect(x, 0, 10, 10)) for x in (-10, 0, 10)]
    monkeypatch.setattr(screen_capture, 'QApplication', SimpleNamespace(screens=lambda: screens))
    seen = []
    owner = QObject()
    q = screen_capture.ScreenQueue(owner, lambda i, screen: seen.append(i))
    q.begin(QPoint(16, 5))
    assert q.take() and seen == [2] and not q._timer.isActive()
    screens.pop(0)
    assert q.take() and seen == [2, 1]
    assert not q.take() and not q.pending
    q.begin(QPoint(0, 5))
    q.clear()
    q._next()
    assert seen == [2, 1]


def test_failed_initial_capture_never_substitutes_another_monitor(monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtCore import QPoint, QRect
    from ui import screen_capture, theme_point_picker as theme
    screens = [SimpleNamespace(geometry=lambda x=x: QRect(x, 0, 10, 10)) for x in (0, 10)]
    monkeypatch.setattr(screen_capture, 'QApplication', SimpleNamespace(screens=lambda: screens))
    attempted = []

    def fail(screens, first_index):
        attempted.append(first_index)
        return []

    monkeypatch.setattr(theme, 'capture_screen_snapshots', fail)
    session = theme.ThemePointPickerSession()
    context = theme.ThemePickContext('bar', 'bar', 'default', 'pick')
    assert not session.start(context, initial_pos=QPoint(14, 2))
    assert attempted == [1] and not session._captures.pending


def test_theme_nudge_stops_when_capture_cancels(monkeypatch):
    from PyQt6.QtCore import QPoint
    from ui.theme_point_picker import ThemePointPickerSession
    session = ThemePointPickerSession()
    session._active = True
    session._current_pos = QPoint(3, 4)
    session._captures.pending.append(None)
    monkeypatch.setattr(session._captures, 'take', lambda pos: session.cancel())
    calls = []
    monkeypatch.setattr(session, '_update_sample_at', lambda *a, **kw: calls.append(a))
    session.nudge_cursor(1, 0)
    assert not session._active and not calls


def test_window_watch_releases_during_parent_cyclic_gc(tmp_path):
    code = '''
import gc
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication, QWidget
from ui.window_events import WindowWatch
app = QApplication([])
for deferred in (False, True):
    parent = QWidget()
    parent.loop = parent
    parent.timer = WindowWatch(parent)
    parent.timer.start()
    assert len(app._colorink_window_events.listeners) == 1
    if deferred:
        parent.deleteLater()
    del parent
    gc.collect()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not app._colorink_window_events.listeners
'''
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
               LOCALAPPDATA=str(tmp_path), USERPROFILE=str(tmp_path))
    result = subprocess.run([sys.executable, '-X', 'faulthandler', '-c', code],
                            env=env, capture_output=True)
    assert result.returncode == 0, (result.returncode, result.stderr)


def test_surface_policy_dynamic_rounding_and_window_watch(tmp_path):
    code = '''
from types import SimpleNamespace
from PyQt6.QtWidgets import QApplication, QWidget
from PyQt6.QtCore import Qt
from ui import surface_policy as policy
from ui.window_events import WindowWatch, shutdown
from ui.inspection_quick_picker import InspectionQuickPicker
from ui.window.popup_shield import PopupClickShield
app = QApplication([])
widget = QWidget()
apply = policy.SurfacePolicy.apply
alpha = Qt.WidgetAttribute.WA_TranslucentBackground
for args, layered in [({},False),({'opacity':.5}, True),({},False),({'holes':True},True)]:
    apply(widget, **args)
    assert widget.testAttribute(alpha) == layered
class FakeWindows:
    platform = 'win32'
    build = 19045
    def getwindowsversion(self):return self
fake = FakeWindows()
policy.sys = fake
policy.QApplication = SimpleNamespace(platformName=lambda:'windows')
policy._native_corners = lambda hwnd,radius:True
assert apply(widget, radius=5)==5 and widget.testAttribute(alpha)
fake.build = 22631
assert apply(widget, radius=5)==0 and not widget.testAttribute(alpha)
policy._native_corners = lambda hwnd,radius:False
assert apply(widget, radius=5)==5 and widget.testAttribute(alpha)
policy.QApplication = QApplication
picker = InspectionQuickPicker()
for active in (True,False):
    picker.sync_state(backend='mag', fs_mode='luma', rg_mode='oklch',fs_active=active, rg_active=False)
    assert picker.mode_buttons['luma'].property('mode') == ('active' if active else 'default')
    assert not any(button.styleSheet() for button in picker.mode_buttons.values())
shield = PopupClickShield(widget,picker)
ids = [int(win.winId()) for win in shield.windows]
shield.dispose()
shield = PopupClickShield(widget,picker)
assert ids and [int(win.winId()) for win in shield.windows]==ids
shield.dispose()
a,b=WindowWatch(widget),WindowWatch(widget)
events=a._events
assert events is b._events
class API:
    fail=True
    def SetWinEventHook(self,lo,*args):
        if lo==3 and self.fail:raise OSError()
        return lo
    def UnhookWinEvent(self,handle):
        return not (handle==3 and self.fail)
api=API()
events._api,events._callback=api,object()
a.start()
assert len(events.handles)==3
api.fail=False
b.start()
assert len(events.handles)==4
calls=[]
a.timeout.connect(lambda:calls.append(1))
events._event(1,0x8002,5,1,1,0,0)
assert not events._pulse.isActive()
for i in range(12): events._event(1,3,5,0,0,0,0)
app.processEvents()
assert calls==[1]
a.stop()
assert len(events.handles)==4
api.fail=True
b.stop()
assert len(events.handles)==1
api.fail=False
shutdown()
assert not events.handles
'''
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
               LOCALAPPDATA=str(tmp_path), USERPROFILE=str(tmp_path))
    result = subprocess.run([sys.executable, '-X', 'faulthandler', '-c', code],
                            env=env, capture_output=True)
    assert result.returncode == 0, (result.returncode, result.stderr)


def test_editor_grips_float_pages_and_undo(tmp_path):
    from tests.test_stage1_performance import _window_case
    _window_case(tmp_path, '''
initial = w.main_window_rect()
for i in range(3):
    editor = w.open_workspace()
    app.processEvents()
    assert w.cfg['panelDrag'] and w.panel_host._drag_enabled
    assert not editor.undo.isEnabled()
    w.finish_workspace(cancel=True)
    app.processEvents()
    assert w.main_window_rect() == initial
assert w.float_panel('history', position=QPoint(100, 80))
f = w.floating_windows()['history']
local = w.open_workspace(f)
assert local.flips is not None and local._float_layout is not None
local.select(1)
assert local.pages.currentWidget() is local._float_layout
w.finish_workspace(f, cancel=True)
''')
