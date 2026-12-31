"""Shared cross-process Win32 overlay hit-testing helpers for live tests."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import subprocess
import sys

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOREDIRECTIONBITMAP = 0x00200000
WS_EX_NOACTIVATE = 0x08000000

WM_NCHITTEST = 0x0084
WM_MOUSEACTIVATE = 0x0021
HTTRANSPARENT = -1
MA_NOACTIVATE = 3
WDA_EXCLUDEFROMCAPTURE = 0x00000011

REQUIRED_OVERLAY_EX_STYLE = (
    WS_EX_TOPMOST
    | WS_EX_TOOLWINDOW
    | WS_EX_TRANSPARENT
    | WS_EX_LAYERED
    | WS_EX_NOACTIVATE
)

_CHILD_SCRIPT = r"""
import ctypes, ctypes.wintypes as wt, sys, threading

x, y, w, h = (int(v) for v in sys.argv[1:5])
cx, cy = x + w // 2, y + h // 2

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

try:
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

try:
    imm32 = ctypes.WinDLL("imm32", use_last_error=True)
    imm32.ImmDisableIME.argtypes = [wt.DWORD]
    imm32.ImmDisableIME.restype = wt.BOOL
    imm32.ImmDisableIME(0)
except Exception:
    pass

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HCURSOR),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]

class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wt.HDC),
        ("fErase", wt.BOOL),
        ("rcPaint", wt.RECT),
        ("fRestore", wt.BOOL),
        ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_ubyte * 32),
    ]

user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wt.ATOM
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wt.HDC
user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.EndPaint.restype = wt.BOOL
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
user32.FillRect.restype = ctypes.c_int
user32.InvalidateRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT), wt.BOOL]
user32.InvalidateRect.restype = wt.BOOL
user32.UpdateWindow.argtypes = [wt.HWND]
user32.UpdateWindow.restype = wt.BOOL
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.WindowFromPoint.argtypes = [wt.POINT]
user32.WindowFromPoint.restype = wt.HWND
user32.DestroyWindow.argtypes = [wt.HWND]
user32.DestroyWindow.restype = wt.BOOL
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = wt.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.TranslateMessage.restype = wt.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE
gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL

WM_PAINT = 0x000F
WM_DESTROY = 0x0002
WM_APP_TOGGLE = 0x8001
WM_APP_HIT = 0x8002
WM_APP_QUIT = 0x8003

state = {"toggle": False}
brushes = [
    gdi32.CreateSolidBrush(0x002828DC),  # RGB(220, 40, 40)
    gdi32.CreateSolidBrush(0x00DCDC28),  # RGB(40, 220, 220)
]

@WNDPROC
def wnd_proc(hwnd, msg, wp, lp):
    if msg == WM_PAINT:
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        rc = wt.RECT(0, 0, w, h)
        user32.FillRect(hdc, ctypes.byref(rc), brushes[1 if state["toggle"] else 0])
        user32.EndPaint(hwnd, ctypes.byref(ps))
        return 0
    if msg == WM_APP_TOGGLE:
        state["toggle"] = not state["toggle"]
        user32.InvalidateRect(hwnd, None, True)
        user32.UpdateWindow(hwnd)
        print("PAINTED", flush=True)
        return 0
    if msg == WM_APP_HIT:
        hit = user32.WindowFromPoint(wt.POINT(cx, cy)) or 0
        print(f"HIT {int(hit)}", flush=True)
        return 0
    if msg == WM_APP_QUIT:
        user32.DestroyWindow(hwnd)
        return 0
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wp, lp)

hinst = kernel32.GetModuleHandleW(None)
wc = WNDCLASSW()
wc.lpfnWndProc = wnd_proc
wc.hInstance = hinst
wc.lpszClassName = "ColorinkCrossProcTargetClass"
user32.RegisterClassW(ctypes.byref(wc))

hwnd = user32.CreateWindowExW(
    0x00000008,  # WS_EX_TOPMOST so stray desktop windows do not cover the probe
    wc.lpszClassName,
    "ColorinkCrossProcTarget",
    0x90000000,  # WS_POPUP | WS_VISIBLE
    x, y, w, h,
    None, None, hinst, None,
)
user32.UpdateWindow(hwnd)
print(f"READY {int(hwnd)}", flush=True)

def read_cmds():
    for line in sys.stdin:
        cmd = line.strip()
        if cmd == "TOGGLE":
            user32.PostMessageW(hwnd, WM_APP_TOGGLE, 0, 0)
        elif cmd == "HIT":
            user32.PostMessageW(hwnd, WM_APP_HIT, 0, 0)
        elif cmd == "QUIT":
            user32.PostMessageW(hwnd, WM_APP_QUIT, 0, 0)
            return
    user32.PostMessageW(hwnd, WM_APP_QUIT, 0, 0)

threading.Thread(target=read_cmds, daemon=True).start()

msg = wt.MSG()
while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    user32.TranslateMessage(ctypes.byref(msg))
    user32.DispatchMessageW(ctypes.byref(msg))

for br in brushes:
    gdi32.DeleteObject(br)
"""


def _user32():
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    u.GetWindowLongW.restype = ctypes.c_long
    u.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u.SendMessageW.restype = ctypes.c_ssize_t
    u.GetWindowDisplayAffinity.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u.GetWindowDisplayAffinity.restype = wt.BOOL
    u.IsWindowVisible.argtypes = [wt.HWND]
    u.IsWindowVisible.restype = wt.BOOL
    u.GetForegroundWindow.argtypes = []
    u.GetForegroundWindow.restype = wt.HWND
    u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u.GetWindowThreadProcessId.restype = wt.DWORD
    u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.GetWindowTextW.restype = ctypes.c_int
    u.EnumWindows.argtypes = [
        ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM),
        wt.LPARAM,
    ]
    u.EnumWindows.restype = wt.BOOL
    return u


def enum_visible_pid_windows_by_title(pid: int, title: str) -> list[int]:
    u = _user32()
    found: list[int] = []
    buf = ctypes.create_unicode_buffer(256)

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def callback(hwnd, _lp):
        if not u.IsWindowVisible(hwnd):
            return True
        win_pid = wt.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
        if int(win_pid.value) != pid:
            return True
        n = u.GetWindowTextW(hwnd, buf, len(buf))
        if n > 0 and buf.value == title:
            found.append(int(hwnd))
        return True

    u.EnumWindows(callback, 0)
    return found


def get_ex_style(hwnd: int) -> int:
    return int(_user32().GetWindowLongW(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF


def send_message(hwnd: int, msg: int, wparam: int = 0, lparam: int = 0) -> int:
    return int(_user32().SendMessageW(hwnd, msg, wparam, lparam))


def get_display_affinity(hwnd: int) -> int:
    affinity = wt.DWORD(0)
    ok = _user32().GetWindowDisplayAffinity(hwnd, ctypes.byref(affinity))
    if not ok:
        raise OSError(ctypes.get_last_error(), "GetWindowDisplayAffinity failed")
    return int(affinity.value)


def get_foreground_window() -> int:
    return int(_user32().GetForegroundWindow() or 0)


class CrossProcessTargetWindow:
    """Spawns a separate-process topmost target window for real Win32 hit testing."""

    def __init__(self, x: int = 120, y: int = 120, w: int = 260, h: int = 200):
        self._proc = subprocess.Popen(
            [sys.executable, "-c", _CHILD_SCRIPT, str(x), str(y), str(w), str(h)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert self._proc.stdout is not None
        line = self._proc.stdout.readline().strip()
        if not line.startswith("READY "):
            err = self._proc.stderr.read() if self._proc.stderr else ""
            self.close()
            raise RuntimeError(f"Cross-process target failed to start: {line!r} {err!r}")
        self.hwnd = int(line.split()[1])

    def _send_and_read(self, cmd: str) -> str:
        assert self._proc.stdin is not None and self._proc.stdout is not None
        self._proc.stdin.write(cmd + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline().strip()
        if not line:
            raise RuntimeError(f"Cross-process target exited unexpectedly on {cmd}")
        return line

    def hit_test(self) -> int:
        reply = self._send_and_read("HIT")
        assert reply.startswith("HIT "), f"Unexpected reply: {reply!r}"
        return int(reply.split()[1])

    def toggle_color(self) -> None:
        reply = self._send_and_read("TOGGLE")
        assert reply == "PAINTED", f"Unexpected reply: {reply!r}"

    def close(self) -> None:
        if self._proc.poll() is None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.write("QUIT\n")
                    self._proc.stdin.flush()
            except OSError:
                pass
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=2)

    def __enter__(self) -> CrossProcessTargetWindow:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
