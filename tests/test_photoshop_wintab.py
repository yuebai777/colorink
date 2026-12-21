"""WinTab hand-back: fake API only; no tablet input or running PS required."""
import ctypes
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

from core import photoshop_wintab as wt
from ui.color_wheel_interaction import ColorWheelInteractionMixin

TARGET = wt._Target(11, 222, 33)


@pytest.fixture
def wheel(monkeypatch):
    monkeypatch.setattr(wt, '_pending', None)
    monkeypatch.delenv('COLORINK_CSP_WINTAB', raising=False)
    monkeypatch.delenv('COLORINK_PS_WINTAB', raising=False)
    monkeypatch.delenv('COLORINK_FOCUS_GUARD', raising=False)
    monkeypatch.setattr(wt, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(wt, '_foreground', lambda: TARGET)
    monkeypatch.setattr(wt, '_resolve_process_exe', lambda pid: 'photoshop.exe')
    monkeypatch.setitem(sys.modules, 'win32gui', SimpleNamespace(GetCapture=lambda: 0))
    monkeypatch.setitem(sys.modules, 'win32api', SimpleNamespace(GetAsyncKeyState=lambda key: 0))


@pytest.mark.skipif(sys.platform != 'win32', reason='native Windows ABI')
def test_layout():
    assert ctypes.sizeof(wt._LogContext) == 212
    assert wt._LogContext.status.offset == 84
    assert wt._LogContext.packet_data.offset == 104


@pytest.mark.parametrize('case', ['force', '0', 'non_windows'])
def test_skip_before_foreground_probe(wheel, monkeypatch, case):
    if case == 'non_windows':
        monkeypatch.setattr(wt, 'sys', SimpleNamespace(platform='linux'))
    else:
        monkeypatch.setenv('COLORINK_FOCUS_GUARD', case)
    monkeypatch.setattr(wt, '_foreground', Mock(side_effect=AssertionError))
    assert wt.capture_wheel_target() is None
    wt._foreground.assert_not_called()


@pytest.mark.parametrize('exe', ['chrome.exe', 'explorer.exe', 'photocraft-cli.exe'])
def test_skip_known_non_drawing_apps(wheel, monkeypatch, exe):
    monkeypatch.setattr(wt, '_resolve_process_exe', lambda pid: exe)
    assert wt.capture_wheel_target() is None


def test_skip_own_window(wheel, monkeypatch):
    monkeypatch.setattr(wt, '_foreground', lambda: TARGET._replace(pid=wt.os.getpid()))
    monkeypatch.setattr(wt, '_resolve_process_exe', lambda pid: 'python.exe')
    assert wt.capture_wheel_target() is None


class Driver:
    def __init__(self):
        self.owners = {100: 0, 200: TARGET.hwnd}
        self.data = 0x400
        self.status = 2
        self.accept = True
        self.confirm = True
        self.calls = []

    def WTMgrContextEnum(self, manager, callback, param):
        return all(callback(h, param) for h in self.owners)

    def WTMgrContextOwner(self, manager, ctx):
        return self.owners[ctx]

    def WTGetW(self, ctx, ptr):
        ptr._obj.status = self.status
        ptr._obj.packet_data = self.data
        return True

    def WTOverlap(self, ctx, top):
        self.calls.append((ctx, top))
        if self.accept and self.confirm:
            self.status = 4
        return self.accept

    def run(self, deadline=float('inf')):
        return wt._hand_back(self, lambda cb: cb, 7, TARGET, deadline)


@pytest.mark.parametrize('accept,confirm,result', [(True, True, 'restored'),
                                                  (False, False, 'driver declined'),
                                                  (True, False, 'unconfirmed')])
def test_one_attempt_and_readback(wheel, accept, confirm, result):
    api = Driver()
    api.accept, api.confirm = accept, confirm
    assert api.run() == result
    assert api.calls == [(200, True)]


@pytest.mark.parametrize('owners,status,data', [({}, 2, 1024), ({1: 12}, 2, 1024),
    ({1: 11, 2: 11}, 2, 1024), ({1: 11}, 2, 3), ({1: 11}, 4, 1024), ({1: 11}, 1, 1024)])
def test_no_guessing(wheel, owners, status, data):
    api = Driver()
    api.owners, api.status, api.data = owners, status, data
    api.run()
    assert not api.calls


@pytest.mark.parametrize('change', ['expired', 'pressed', 'focus', 'capture', 'disabled', 'owner'])
def test_cancel_at_last_check(wheel, monkeypatch, change):
    api = Driver()
    if change == 'pressed':
        sys.modules['win32api'].GetAsyncKeyState = lambda vk: 0x8000 if vk == 1 else 0
    elif change == 'capture':
        sys.modules['win32gui'].GetCapture = lambda: 99
    elif change == 'focus':
        monkeypatch.setattr(wt, '_foreground', lambda: TARGET._replace(focus=44))
    elif change == 'disabled':
        monkeypatch.setenv('COLORINK_PS_WINTAB', '0')
    elif change == 'owner':
        api.WTMgrContextOwner = Mock(side_effect=[0, 11, 12])
    assert api.run(0 if change == 'expired' else float('inf')) == 'cancelled'
    assert not api.calls


@pytest.mark.parametrize('real', [False, True])
def test_release_once_not_cleanup(monkeypatch, real):
    release = Mock()
    monkeypatch.setattr(wt, 'release_wheel_target', release)
    obj = SimpleNamespace(_wintab_target=TARGET, dragging='ring', end_drag=Mock())
    event = SimpleNamespace(button=lambda: Qt.MouseButton.LeftButton)
    ColorWheelInteractionMixin.mouseReleaseEvent(obj, event if real else None)
    assert obj._wintab_target is None
    obj.end_drag.assert_called_once()
    ColorWheelInteractionMixin.mouseReleaseEvent(obj, event)
    if real:
        release.assert_called_once_with(TARGET)
    else:
        release.assert_not_called()

@pytest.mark.parametrize('capture', [0, 33, 99])
def test_identify_capture_on_focus_only(monkeypatch, capture):
    def read(tid, ptr):
        info = ptr._obj
        info.hwndActive, info.hwndFocus, info.hwndCapture = 11, 33, capture
        return 1

    gui = SimpleNamespace(GetForegroundWindow=lambda: 11, IsWindowEnabled=lambda h: True,
                          IsIconic=lambda h: False, IsWindowVisible=lambda h: True)
    monkeypatch.setitem(sys.modules, 'win32gui', gui)
    monkeypatch.setitem(sys.modules, 'win32process',
                        SimpleNamespace(GetWindowThreadProcessId=lambda h: (777, 222)))
    monkeypatch.setattr(wt.ct, 'windll', SimpleNamespace(
        user32=SimpleNamespace(GetGUIThreadInfo=read)), raising=False)
    expected = TARGET._replace(captured=bool(capture)) if capture != 99 else None
    assert wt._foreground() == expected


# Issue #5：v2 真笔色轮三次均为 captured=False。第 07 组的滞留时序取自 v1，
# 用模拟定时回调和窗口状态验证。只测正常抬笔会漏掉「一见捕获就丢弃目标」的回归。
@pytest.mark.parametrize('case', ['cleared', 'held', 'new_press', 'focus_changed', 'new_stroke', 'normal'])
def test_07_capture_lingers_past_release(wheel, monkeypatch, case):
    from PyQt6.QtCore import QTimer

    api = Driver()
    queue = []
    monkeypatch.setattr(QTimer, 'singleShot', lambda delay, cb: queue.append((delay, cb)))
    monkeypatch.setitem(sys.modules, 'win32con', SimpleNamespace(HWND_MESSAGE=-3))
    gui = sys.modules['win32gui']
    gui.CreateWindow, gui.DestroyWindow = Mock(return_value=81), Mock()
    api.WTMgrOpen, api.WTMgrClose = Mock(return_value=7), Mock()
    monkeypatch.setattr(wt, '_driver', lambda: (api, lambda cb: cb))
    captured = TARGET._replace(captured=case != 'normal')
    monkeypatch.setattr(wt, '_foreground', lambda: captured)
    target = wt.capture_wheel_target()
    assert target == captured
    wt.release_wheel_target(target)
    assert len(queue) == 1 and not api.calls
    delay, finish = queue[0]
    assert delay == (0 if case == 'normal' else 50)
    if case != 'held':
        monkeypatch.setattr(wt, '_foreground', lambda: TARGET)
    if case == 'new_press':
        wt.capture_wheel_target()
    if case == 'focus_changed':
        monkeypatch.setattr(wt, '_foreground', lambda: TARGET._replace(focus=44))
    if case == 'new_stroke':
        sys.modules['win32api'].GetAsyncKeyState = lambda vk: 0x8000 if vk == 1 else 0
    finish()
    finish()
    if case in ('cleared', 'normal'):
        assert api.calls == [(200, True)]
        api.WTMgrClose.assert_called_once_with(7)
        gui.DestroyWindow.assert_called_once_with(81)
    else:
        gui.CreateWindow.assert_not_called()
        assert not api.calls


CSP = wt._Target(11, 222, 11)


@pytest.mark.parametrize('exe,target', [('photoshop.exe', TARGET), ('clipstudiopaint.exe', CSP),
                                         ('krita.exe', TARGET)])
def test_no_wintab_driver_skips_manager_by_default(wheel, monkeypatch, exe, target):
    monkeypatch.setattr(wt, '_foreground', lambda: target)
    monkeypatch.setattr(wt, '_resolve_process_exe', lambda pid: exe)
    monkeypatch.setattr(wt, '_driver', Mock(return_value=None))
    monkeypatch.setitem(sys.modules, 'win32con', SimpleNamespace(HWND_MESSAGE=-3))
    gui = sys.modules['win32gui']
    gui.CreateWindow = Mock()
    assert wt.capture_wheel_target() == target
    wt._restore(target, float('inf'))
    wt._driver.assert_called_once_with()
    gui.CreateWindow.assert_not_called()


@pytest.mark.parametrize('exe,ps,csp,allowed', [
    ('clipstudiopaint.exe', '1', '0', False),
    ('clipstudiopaint.exe', '0', '1', True),
    ('clipstudiopaint.exe', '1', '1', True),
    ('clipstudio.exe', '1', '1', False),
    ('clipstudiopaint-helper.exe', '0', '1', False),
    ('photoshop.exe', '0', '1', False),
    ('photoshop.exe', '1', '1', True),
    ('sai2.exe', '0', '0', True),
    ('', '1', '1', False),
])
def test_independent_app_overrides(wheel, monkeypatch, exe, ps, csp, allowed):
    monkeypatch.setenv('COLORINK_PS_WINTAB', ps)
    monkeypatch.setenv('COLORINK_CSP_WINTAB', csp)
    monkeypatch.setattr(wt, '_foreground', lambda: CSP)
    monkeypatch.setattr(wt, '_resolve_process_exe', lambda pid: exe)
    assert wt.capture_wheel_target() == (CSP if allowed else None)


@pytest.mark.parametrize('target', [CSP._replace(captured=True), CSP._replace(focus=99)])
def test_csp_no_capture_or_child_focus_at_press(wheel, monkeypatch, target):
    monkeypatch.setattr(wt, '_foreground', lambda: target)
    monkeypatch.setattr(wt, '_resolve_process_exe', lambda pid: 'clipstudiopaint.exe')
    assert wt.capture_wheel_target() is None


@pytest.mark.parametrize('exe', ['sai.exe', 'sai2.exe', 'udmpaintpro.exe', 'udmpaintex.exe',
                                 'photocraft.exe', 'krita.exe', 'painter.exe', 'unlisted-canvas.exe'])
def test_generic_accepts_same_process_child_focus_but_not_capture(wheel, monkeypatch, exe):
    monkeypatch.setattr(wt, '_resolve_process_exe', lambda pid: exe)
    assert wt.capture_wheel_target() == TARGET
    monkeypatch.setattr(wt, '_foreground', lambda: TARGET._replace(captured=True))
    assert wt.capture_wheel_target() is None


@pytest.mark.parametrize('exe', ['clipstudiopaint.exe', 'unlisted-canvas.exe'])
@pytest.mark.parametrize('case', ['obscured', 'disabled_context', 'top', 'ink', 'no_pressure',
                                  'other_window', 'ambiguous', 'off', 'stroke', 'switch', 'held'])
def test_wheel_release_decisions(wheel, monkeypatch, case, exe):
    from PyQt6.QtCore import QTimer

    window = CSP if exe == 'clipstudiopaint.exe' else TARGET
    monkeypatch.setattr(wt, '_foreground', lambda: window)
    monkeypatch.setattr(wt, '_resolve_process_exe', lambda pid: exe)
    queue = []
    monkeypatch.setattr(QTimer, 'singleShot', lambda delay, cb: queue.append((delay, cb)))
    monkeypatch.setitem(sys.modules, 'win32con', SimpleNamespace(HWND_MESSAGE=-3))
    gui = sys.modules['win32gui']
    gui.CreateWindow, gui.DestroyWindow = Mock(return_value=81), Mock()
    api = Driver()
    api.WTMgrOpen, api.WTMgrClose = Mock(return_value=7), Mock()
    driver = Mock(return_value=(api, lambda cb: cb))
    monkeypatch.setattr(wt, '_driver', driver)
    target = wt.capture_wheel_target()
    assert target == window
    wt.release_wheel_target(target)
    driver.assert_not_called()
    assert len(queue) == 1 and queue[0][0] == 0 and not api.calls
    if case == 'disabled_context':
        api.status = 3
    elif case == 'top':
        api.status = 4
    elif case == 'ink':
        api.owners = {100: 0}
    elif case == 'no_pressure':
        api.data = 16
    elif case == 'other_window':
        api.owners = {200: 12}
    elif case == 'ambiguous':
        api.owners[300] = window.hwnd
    elif case == 'off':
        flag = 'COLORINK_CSP_WINTAB' if window == CSP else 'COLORINK_FOCUS_GUARD'
        monkeypatch.setenv(flag, '0')
    elif case == 'stroke':
        sys.modules['win32api'].GetAsyncKeyState = lambda vk: 0x8000 if vk == 1 else 0
    elif case == 'switch':
        monkeypatch.setattr(wt, '_foreground', lambda: window._replace(pid=333))
    elif case == 'held':
        monkeypatch.setattr(wt, '_foreground', lambda: window._replace(captured=True))
    finish = queue[0][1]
    finish()
    finish()
    assert api.calls == ([(200, True)] if case == 'obscured' else [])
    if case in ('off', 'stroke', 'switch', 'held'):
        gui.CreateWindow.assert_not_called()
    else:
        api.WTMgrClose.assert_called_once_with(7)
        gui.DestroyWindow.assert_called_once_with(81)
