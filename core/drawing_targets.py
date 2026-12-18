"""Local drawing executable selection. Never record window titles or process lists."""
from __future__ import annotations

import ntpath
import os
import re
import sys

# Foreground detection also accepts title fragments and launcher names. Neither
# is adequate for choosing a program that will trigger an automatic start.
_EDITORS = frozenset({
    "sai.exe", "sai2.exe", "photoshop.exe", "clipstudiopaint.exe",
    "udmpaint.exe", "udmpaintpro.exe", "udmpaintex.exe", "photocraft.exe",
})
_RESERVED = {"colorink.exe", "colorinkwatcher.exe"}


def normalize_paths(paths: object) -> list[str]:
    """Pure lexical check, also used when a previously chosen drive is offline."""
    if not isinstance(paths, list):
        return []
    unique = {}
    for item in paths:
        if not isinstance(item, str):
            continue
        path = item.replace("/", "\\").removeprefix("\\\\?\\")
        if not re.match(r"^[a-zA-Z]:\\", path) or not path.lower().endswith(".exe"):
            continue
        if re.search(r'[\x00-\x1f\x7f-\x9f<>:"|?*\ud800-\udfff]', path[3:]):
            continue
        parts = path[3:].split("\\")
        if any(not part or part.endswith((" ", ".")) for part in parts):
            continue
        if parts[-1].lower() in _RESERVED:
            continue
        unique.setdefault(path.lower(), path)
    return list(unique.values())


def _local_drive(path: str) -> bool:
    import win32file
    return win32file.GetDriveType(path[:3]) in (
        win32file.DRIVE_FIXED, win32file.DRIVE_REMOVABLE, win32file.DRIVE_RAMDISK,
    )


def validate_target(path: str) -> str:
    """Check a new choice before persisting it. Reject mapped shares and aliases."""
    candidates = normalize_paths([path])
    if candidates and _local_drive(candidates[0]):
        try:
            resolved = os.path.realpath(candidates[0], strict=True)
            if (normalize_paths([resolved]) and _local_drive(resolved)
                    and os.path.isfile(resolved)
                    and not (getattr(sys, "frozen", False)
                             and os.path.samefile(resolved, sys.executable))):
                return resolved
        except (OSError, ValueError):
            pass
    raise ValueError("Invalid drawing program")


def _visible_pids() -> list[int]:
    import pywintypes
    import win32gui
    import win32process

    # Preserve top-to-bottom window order without recording activity history.
    pids = {}

    def collect(hwnd, _):
        try:
            if win32gui.IsWindowVisible(hwnd):
                pids[win32process.GetWindowThreadProcessId(hwnd)[1]] = None
        except pywintypes.error:
            pass  # Window disappeared during enumeration.
        return True

    win32gui.EnumWindows(collect, None)
    pids.pop(os.getpid(), None)
    return list(pids)


def _process_names():
    import psutil
    for proc in psutil.process_iter(["name"]):
        yield proc.pid, proc.info["name"] or ""


def _owned_image(pid: int) -> str | None:
    """Check session and token, then query the image on the same process handle."""
    import ctypes
    from contextlib import closing
    from ctypes import wintypes

    import pywintypes
    import win32api
    import win32con
    import win32security
    import win32ts

    def user(process):
        with closing(win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)) as token:
            return win32security.GetTokenInformation(token, win32security.TokenUser)[0]

    try:
        if win32ts.ProcessIdToSessionId(pid) != win32ts.ProcessIdToSessionId(os.getpid()):
            return None
        with closing(win32api.OpenProcess(0x1000, False, pid)) as handle:
            if user(handle) != user(win32api.GetCurrentProcess()):
                return None
            query = ctypes.WinDLL("kernel32").QueryFullProcessImageNameW
            query.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                              ctypes.POINTER(wintypes.DWORD))
            query.restype = wintypes.BOOL
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if query(int(handle), 0, buf, ctypes.byref(size)):
                return buf.value
    except (OSError, pywintypes.error):
        pass
    return None


def running_targets() -> list[str]:
    """Called only on request by the settings picker, never by a timer."""
    if sys.platform != "win32":
        return []
    visible = _visible_pids()
    found = []
    names = dict(_process_names())
    for pid in visible:
        name = names.get(pid, "").lower()
        if name not in _EDITORS:
            continue
        path = _owned_image(pid)
        if path and ntpath.basename(path).lower() == name:
            found.append(path)
    return normalize_paths(found)
