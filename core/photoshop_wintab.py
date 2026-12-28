"""Restore a foreground application's obscured WinTab pressure context after a wheel gesture.

Issue #5（https://github.com/yuebai777/colorink/issues/5）色轮选色后首笔失压。
Win10、PS 2025、Wacom 6.4.10-3、WinTab、Windows Ink 关闭时，旧版 10 组
首笔都异常。前台和键盘焦点始终在 PS，同一个压感上下文却从置顶 (4) 变为
被遮挡 (2)，首笔按下后约 29–139 ms 才再次观测到置顶。第二笔通常正常。
谁遮挡了 PS 仍未知。只检查窗口焦点会漏掉这种情况，模拟点击还会误落笔。

CSP 5.2.1 的 WinTab 色轮测试也观察到相同的上下文降级。色轮松开后，
趁下一笔尚未开始，最多尝试一次恢复前台绘画窗口的上下文顺序。
不读取、清空或重建笔数据队列。屏幕取色走独立路径，CSP 5.1.4 取色后
无法落笔的问题仍待验证。其他软件共用松开后的检查，不依赖颜色同步通道。
"""

import ctypes as ct
import os
import sys
import time
from ctypes import wintypes as wt
from functools import lru_cache
from typing import NamedTuple

from core.foreground import (
    _GUI_MENU_FLAGS, _GUITHREADINFO, _focus_debug, _resolve_process_exe, focus_guard,
    is_known_non_drawing_exe,
)

_CXS_OBSCURED = 2
_CXS_ONTOP = 4
_PK_NORMAL_PRESSURE = 0x400
# 150 ms 是允许执行的最晚时限，防止界面卡顿后旧回调干扰新笔画。
# 正常释放只等 Qt 处理完当前事件，50 ms 仅用于下方第 07 组的捕获滞留。
_MAX_DELAY = 0.150
_CAPTURE_GRACE_MS = 50
# Shared across wheels; all callbacks run on the Qt GUI thread.
_pending = None


class _Target(NamedTuple):
    hwnd: int
    pid: int
    focus: int
    captured: bool = False


class _LogContext(ct.Structure):
    # LOGCONTEXTW (wintab.h). WTGetW writes the whole structure.
    _fields_ = [
        ('name', wt.WCHAR * 40), ('options', wt.UINT), ('status', wt.UINT),
        ('locks', wt.UINT), ('msg_base', wt.UINT), ('device', wt.UINT),
        ('rate', wt.UINT), ('packet_data', wt.DWORD),
        ('packet_mode', wt.DWORD), ('move_mask', wt.DWORD), ('button_masks', wt.DWORD * 2),
        ('in_origin', wt.LONG * 3), ('in_extent', wt.LONG * 3),
        ('out_origin', wt.LONG * 3), ('out_extent', wt.LONG * 3),
        ('sensitivity', wt.DWORD * 3), ('system_mode', wt.BOOL),
        ('system_origin', wt.INT * 2), ('system_extent', wt.INT * 2),
        ('system_sensitivity', wt.DWORD * 2),
    ]


@lru_cache(maxsize=1)
def _private_user32():
    """Return a private user32 WinDLL with explicit 64-bit prototypes."""
    u32 = ct.WinDLL('user32', use_last_error=True)
    u32.GetGUIThreadInfo.argtypes = (wt.DWORD, ct.POINTER(_GUITHREADINFO))
    u32.GetGUIThreadInfo.restype = wt.BOOL
    return u32


def _user32():
    """Return the private WinDLL in production, or honor test stubs replacing ct.windll."""
    windll = getattr(ct, 'windll', None)
    if windll is not None:
        if not isinstance(windll, ct.LibraryLoader):
            return windll.user32
        u32 = windll.__dict__.get('user32')
        if u32 is not None and not isinstance(u32, ct.WinDLL):
            return u32
    return _private_user32()


def _foreground():
    import win32gui
    import win32process

    hwnd = win32gui.GetForegroundWindow()
    if (not hwnd or not win32gui.IsWindowEnabled(hwnd) or win32gui.IsIconic(hwnd)
            or not win32gui.IsWindowVisible(hwnd)):
        return None
    tid, pid = win32process.GetWindowThreadProcessId(hwnd)
    info = _GUITHREADINFO()
    info.cbSize = ct.sizeof(info)
    # 按下时仅容许 PS 焦点窗口自身暂留捕获。其他窗口持有捕获、菜单或
    # 移动窗口都可能是用户正在操作别的控件，不能替它调整输入顺序。
    if (not _user32().GetGUIThreadInfo(tid, ct.byref(info))
            or info.hwndActive != hwnd or not info.hwndFocus
            or (info.hwndCapture and info.hwndCapture != info.hwndFocus)
            or info.flags & _GUI_MENU_FLAGS or info.hwndMenuOwner or info.hwndMoveSize
            or win32process.GetWindowThreadProcessId(info.hwndFocus)[1] != pid):
        return None
    return _Target(hwnd, pid, info.hwndFocus, bool(info.hwndCapture))


def _enabled():
    return sys.platform == 'win32' and focus_guard.enabled() and not focus_guard.forced()


def _eligible(target):
    # 色轮可能在 Colorink 自己的主窗、停靠面板或浮窗里获得焦点。
    if target.pid == os.getpid():
        return False
    exe = _resolve_process_exe(target.pid)
    if (not exe or is_known_non_drawing_exe(exe)
            or exe in ('clipstudio.exe', 'clipstudiopaint-helper.exe', 'photocraft-cli.exe')):
        return False
    if exe == 'photoshop.exe':
        return os.getenv('COLORINK_PS_WINTAB', '1') == '1'
    if target.captured:
        return False  # 只有 PS 使用 50 ms 捕获滞留例外。
    if exe == 'clipstudiopaint.exe':
        return target.focus == target.hwnd and os.getenv('COLORINK_CSP_WINTAB', '1') == '1'
    # 其他应用可由同进程的画布子窗口持有焦点。是否恢复由 _hand_back
    # 按实际窗口归属、压感能力和上下文状态判断，无需登记软件名或版本。
    return True


def capture_wheel_target():
    """Remember the foreground window without probing WinTab on press."""
    global _pending
    _pending = None  # Even an ineligible new press invalidates the last release.
    if not _enabled():
        return None
    try:
        target = _foreground()
        if target and _eligible(target):
            _focus_debug('wheel WinTab: press', target, time.time_ns())
            return target
        _focus_debug('wheel WinTab: skipped press (no eligible drawing target)', target)
    except Exception as exc:
        _focus_debug('wheel target unavailable:', exc)
    return None


@lru_cache(maxsize=1)
def _driver():
    import win32api

    try:
        dll = ct.WinDLL(os.path.join(win32api.GetSystemDirectory(), 'Wintab32.dll'))
        enum_proc = ct.WINFUNCTYPE(wt.BOOL, wt.HANDLE, wt.LPARAM)
        for name, result, args in (
            ('WTMgrOpen', wt.HANDLE, (wt.HWND, wt.UINT)),
            ('WTMgrClose', wt.BOOL, (wt.HANDLE,)),
            ('WTMgrContextEnum', wt.BOOL, (wt.HANDLE, enum_proc, wt.LPARAM)),
            ('WTMgrContextOwner', wt.HWND, (wt.HANDLE, wt.HANDLE)),
            ('WTGetW', wt.BOOL, (wt.HANDLE, ct.POINTER(_LogContext))),
            ('WTOverlap', wt.BOOL, (wt.HANDLE, wt.BOOL)),
        ):
            api = getattr(dll, name)
            api.restype, api.argtypes = result, args
        return dll, enum_proc
    except (OSError, AttributeError):
        return None


def _idle(target, deadline):
    import win32api
    import win32gui

    if not _enabled() or time.monotonic() > deadline or not _eligible(target):
        _focus_debug('wheel WinTab: disabled or expired')
        return False
    if target.captured or win32gui.GetCapture() or _foreground() != target:
        _focus_debug('wheel WinTab: capture or focus changed')
        return False
    if any(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 4, 5, 6, 16, 17, 18)):
        _focus_debug('wheel WinTab: button or modifier held')
        return False
    return time.monotonic() <= deadline


def _hand_back(api, enum_proc, manager, target, deadline):
    # 驱动重启后旧句柄可能失效，每次重新枚举。多板或多文档时仅凭进程名
    # 无法选定画布，必须由目标 HWND 唯一持有，且明确订阅了笔尖压感。
    handles = []

    @enum_proc
    def collect(handle, _):
        handles.append(handle)
        return True

    if not api.WTMgrContextEnum(manager, collect, 0):
        return 'enumeration failed'
    owned = [h for h in handles if api.WTMgrContextOwner(manager, h) == target.hwnd]
    if len(owned) != 1:
        return 'no unique context'
    ctx = owned[0]
    info = _LogContext()
    if (not api.WTGetW(ctx, ct.byref(info)) or info.status != _CXS_OBSCURED
            or not info.packet_data & _PK_NORMAL_PRESSURE):
        return 'not an obscured pressure context'
    # 枚举驱动期间用户可能已切窗或落笔。即使 _restore 入口检查过，
    # 调用 WTOverlap 前仍须再核对归属和空闲状态。失败就放弃，不能循环抢占。
    if (api.WTMgrContextOwner(manager, ctx) != target.hwnd or not _idle(target, deadline)):
        return 'cancelled'
    if not api.WTOverlap(ctx, True):
        return 'driver declined'
    # restored 只说明驱动回读为置顶，实际压感仍要看真笔笔迹。
    if not api.WTGetW(ctx, ct.byref(info)) or info.status != _CXS_ONTOP:
        return 'unconfirmed'
    return 'restored'


def _restore(target, deadline):
    try:
        import win32con
        import win32gui

        if not _idle(target, deadline):
            _focus_debug('wheel WinTab: cancelled before probe')
            return
        driver = _driver()
        if not driver:
            _focus_debug('wheel WinTab: unavailable')
            return
        api, enum_proc = driver
        # Private message-only window: no activation and no Qt message IDs.
        hwnd = win32gui.CreateWindow('STATIC', '', 0, 0, 0, 0, 0, win32con.HWND_MESSAGE, 0, 0, None)
        try:
            manager = api.WTMgrOpen(hwnd, 0x7FF0)
            if not manager:
                _focus_debug('wheel WinTab: no manager')
                return
            try:
                result = _hand_back(api, enum_proc, manager, target, deadline)
                _focus_debug('wheel WinTab:', target, result, time.time_ns())
            finally:
                api.WTMgrClose(manager)
        finally:
            win32gui.DestroyWindow(hwnd)
    except Exception as exc:
        _focus_debug('wheel WinTab: unavailable:', exc)


def release_wheel_target(target):
    # Qt must finish dispatching the release and relinquish mouse capture.
    from PyQt6.QtCore import QTimer

    global _pending
    deadline = time.monotonic() + _MAX_DELAY
    _focus_debug('wheel WinTab: release', target, time.time_ns())
    # Issue #5，v1 第 07 组是唯一漏掉的首笔。按下色轮时 PS 的焦点窗口
    # 仍持有上一笔的捕获，v1 因此丢弃目标。松开色轮约 32 ms 后才观测到
    # 捕获已清除。此处给它一次 50 ms 的机会，时间取自该样本，非驱动保证。
    # _replace 只构造期望值，不释放任何窗口的捕获。两次 _idle 都必须
    # 看到原 HWND、PID 和焦点不变且捕获清零。见 test_07_capture_lingers_past_release。
    delay = _CAPTURE_GRACE_MS if target.captured else 0
    expected = target._replace(captured=False)
    token = _pending = object()

    def finish():
        global _pending
        # 快速连续选色时，旧回调即便看到相同的绘画窗口也已过期。
        if _pending is not token:
            return
        _pending = None
        _restore(expected, deadline)

    QTimer.singleShot(delay, finish)
