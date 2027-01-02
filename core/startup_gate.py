"""Single-instance startup state shared by the frozen hook and main.py."""
import os
from core import perf_trace as perf
if perf.ENABLED:
    perf.mark("entry")
import ctypes
import sys

SINGLE_INSTANCE_KEY = "ColorinkPaletteLitePyQt_SingleInstance_v1"
_bench = perf.ENABLED and os.environ.get("COLORINK_BENCH_ID", "")
if _bench:
    # Benchmark mode is only valid inside the isolated launcher namespace.
    if len(_bench) != 32 or any(ch not in '0123456789abcdef' for ch in _bench):
        raise SystemExit('Invalid benchmark namespace')
    kernel = ctypes.windll.kernel32
    kernel.OpenEventW.restype = ctypes.c_void_p
    ready = kernel.OpenEventW(0x100000, False, _bench + 'ready')
    if not ready:
        raise SystemExit('Missing benchmark launcher')
    kernel.CloseHandle(ctypes.c_void_p(ready))
    SINGLE_INSTANCE_KEY += "_bench_" + _bench
SOURCE_INSTANCE_KEY = SINGLE_INSTANCE_KEY + "_dev"
#: A packaged build may be auto-started at login (or left open from a test)
#: and hold the single-instance lock; a source run must not then silently
#: exit — that is how "用源码启动打不开" happens. Keep source launches on
#: their own lock so they can run side by side with a packaged instance.
if not getattr(sys, "frozen", False):
    SINGLE_INSTANCE_KEY = SOURCE_INSTANCE_KEY

_primary = None


def start():
    """Run before PyInstaller's Qt runtime hook as well as in source launches."""
    global _primary
    if _primary is not None or sys.platform != 'win32':
        return _primary
    from core import instance
    from core.autostart import LOGIN_AUTOSTART_ARG
    automatic = any(arg in ('--from-drawing-app', LOGIN_AUTOSTART_ARG) for arg in sys.argv[1:])
    try:
        _primary = instance.acquire(SINGLE_INSTANCE_KEY, sys.argv, activate=not automatic)
    except OSError as exc:
        if perf.ENABLED:
            perf.mark('activation.failed', reason=str(exc))
        raise SystemExit(f'Colorink: {exc}') from exc
    if perf.ENABLED:
        perf.mark('instance', primary=_primary is not None, heavy='PyQt6' in sys.modules or 'numpy' in sys.modules)
    if _primary is None:
        sys.exit(0)
    return _primary
