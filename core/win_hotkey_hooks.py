"""Resilient Windows low-level keyboard/mouse hook transport for global hotkeys.

Why this module exists (first principles):
The third-party ``keyboard`` (0.13.5) and ``mouse`` (0.7.1) packages have four
structural defects on Windows that cause global hotkeys to silently and
permanently stop working after hibernation, sleep, Modern Standby, or screen
lock/unlock:

1. Broken Win32 message pump in both ``keyboard._winkeyboard.listen`` and
   ``mouse._winmouse.listen``:
       msg = LPMSG()                       # NULL pointer, NOT a real MSG!
       while not GetMessage(msg, 0, 0, 0): # Inverted: exits on >0 or -1!
   The moment *any* queued message is posted to the hook thread (which Windows
   does on power/session/display/IME transitions), ``GetMessageW`` writes to
   NULL, throws ``OSError: exception: access violation``, and kills
   ``listening_thread`` permanently while ``_listener.listening`` stays True.
2. Silent kernel hook eviction (``LowLevelHooksTimeout``): during S4
   hibernation / S3 sleep suspend & resume, threads are frozen and paged out
   while GIL contention spikes. If a callback stalls past the OS timeout,
   Windows silently removes the ``WH_KEYBOARD_LL`` / ``WH_MOUSE_LL`` hook
   without notifying the process. Neither ``keyboard`` nor ``mouse`` retains
   the ``HHOOK`` handle or supports re-installing it.
3. Stuck key/modifier state across Winlogon Secure Desktop transitions (lock
   screen, sleep/hibernate, Ctrl+Alt+Del, UAC): ``KEY_UP`` is delivered to the
   secure desktop and never seen by our hook, leaving orphaned scan codes in
   ``keyboard._pressed_events`` so ``tuple(sorted(_pressed_events))`` never
   matches any hotkey again.
4. High-frequency ``WM_MOUSEMOVE`` GIL traffic in ``mouse._winmouse`` (up to
   1000 Hz from mice/tablets) increases ``LowLevelHooksTimeout`` risk even
   though Colorink only binds mouse *button* events.

This module replaces only the Win32 ``listen()`` transport of ``keyboard`` and
``mouse`` with properly-typed, 64-bit-safe ``WH_KEYBOARD_LL`` / ``WH_MOUSE_LL``
loops that:
- allocate a real ``MSG()`` struct and pump ``while GetMessageW(...) > 0``,
- store the live ``HHOOK`` handle and support atomic in-thread reinstallation
  via ``PostThreadMessageW(tid, WM_APP_REHOOK, 0, 0)``,
- respawn a dead listening thread without wiping registered hotkeys,
- reset all stuck key/modifier state on suspend/resume/unlock/rehook and prune
  ghost keys in real time via ``GetAsyncKeyState``,
- ignore ``WM_MOUSEMOVE``/``WM_MOUSEWHEEL`` on the fast path in ``WH_MOUSE_LL``,
- expose ``query_unbiased_interrupt_seconds()`` so a lightweight watchdog can
  detect any sleep/hibernation gap even if OS window broadcasts are missed.
"""
from __future__ import annotations

import atexit
import ctypes
from ctypes import POINTER, Structure, c_int, c_long, c_ssize_t, c_uint, c_uint32, c_uint64, c_void_p
from ctypes import wintypes
import logging
import sys
import threading
import time

from core.logging_utils import get_logger, log_throttled

_logger = get_logger("win_hooks")

# Custom thread message asking a live hook thread to atomically unhook and
# reinstall its WH_KEYBOARD_LL / WH_MOUSE_LL handle in place.
WM_APP_REHOOK = 0x8000 + 0x41  # WM_APP + 0x41
WM_QUIT = 0x0012

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
PM_NOREMOVE = 0x0000

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105

WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_RBUTTONDBLCLK = 0x0206
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MBUTTONDBLCLK = 0x0209
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
WM_XBUTTONDBLCLK = 0x020D

LLKHF_EXTENDED = 0x00000001
LLKHF_INJECTED = 0x00000010
LLKHF_ALTDOWN = 0x00000020
VK_PACKET = 0xE7
VK_SHIFT = 0x10
VK_NUMLOCK = 0x90
VK_CAPITAL = 0x14
VK_SCROLL = 0x91

# Minimum age (seconds) before a previously-tracked key whose physical state
# reads UP via GetAsyncKeyState is pruned as a ghost/stuck key. High enough
# never to disturb rapid multi-key SendInput macros, short enough to heal
# immediately after any lock-screen / UAC / sleep transition.
GHOST_KEY_MIN_AGE_SEC = 0.15

LRESULT = c_ssize_t


class _KBDLLHOOKSTRUCT(Structure):
    _fields_ = [
        ("vk_code", wintypes.DWORD),
        ("scan_code", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", c_void_p),
    ]


class _MSLLHOOKSTRUCT(Structure):
    _fields_ = [
        ("x", c_long),
        ("y", c_long),
        ("data", c_uint32),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", c_void_p),
    ]


_WIN32_APIS_READY = False
_user32 = None
_kernel32 = None
_HOOKPROC = None


def _init_win32_apis() -> bool:
    global _WIN32_APIS_READY, _user32, _kernel32, _HOOKPROC
    if _WIN32_APIS_READY:
        return True
    if sys.platform != "win32":
        return False

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, c_int, wintypes.WPARAM, wintypes.LPARAM)

    user32.SetWindowsHookExW.argtypes = [c_int, c_void_p, wintypes.HINSTANCE, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = wintypes.HHOOK

    user32.CallNextHookEx.argtypes = [wintypes.HHOOK, c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = LRESULT

    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL

    user32.GetMessageW.argtypes = [POINTER(wintypes.MSG), wintypes.HWND, c_uint, c_uint]
    user32.GetMessageW.restype = c_int

    user32.PeekMessageW.argtypes = [POINTER(wintypes.MSG), wintypes.HWND, c_uint, c_uint, c_uint]
    user32.PeekMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT

    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, c_uint, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL

    user32.GetAsyncKeyState.argtypes = [c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short

    user32.GetKeyState.argtypes = [c_int]
    user32.GetKeyState.restype = ctypes.c_short

    user32.GetDoubleClickTime.argtypes = []
    user32.GetDoubleClickTime.restype = c_uint

    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    if hasattr(kernel32, "QueryUnbiasedInterruptTime"):
        kernel32.QueryUnbiasedInterruptTime.argtypes = [POINTER(c_uint64)]
        kernel32.QueryUnbiasedInterruptTime.restype = wintypes.BOOL

    _user32 = user32
    _kernel32 = kernel32
    _WIN32_APIS_READY = True
    return True


def query_unbiased_interrupt_seconds() -> float | None:
    """Return Windows unbiased interrupt time in seconds.

    Unlike ``time.monotonic()`` (which on Windows uses ``GetTickCount64`` and
    keeps advancing across sleep/hibernation), ``QueryUnbiasedInterruptTime``
    pauses while the OS is suspended or hibernated. Comparing its delta against
    ``time.monotonic()`` therefore detects every sleep/hibernation gap
    deterministically, even if power broadcast messages were missed.
    """
    if not _init_win32_apis():
        return None
    fn = getattr(_kernel32, "QueryUnbiasedInterruptTime", None)
    if fn is None:
        return None
    ticks = c_uint64(0)
    if not fn(ctypes.byref(ticks)):
        return None
    # Units are 100-nanosecond intervals (1e7 per second).
    return ticks.value / 1e7


class _ManagedWinHook:
    """Lifecycle wrapper for a single WH_KEYBOARD_LL or WH_MOUSE_LL thread."""

    def __init__(self, name: str, hook_id: int) -> None:
        self.name = name
        self.hook_id = hook_id
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._tid: int = 0
        self._hhook: int = 0
        self._generation: int = 0
        self._handler_factory = None
        self._ready = threading.Event()
        self._rehook_done = threading.Event()
        self._rehook_count = 0
        self._stopped_explicitly = False

    @property
    def is_alive(self) -> bool:
        with self._lock:
            t = self._thread
        return bool(t is not None and t.is_alive())

    @property
    def hhook(self) -> int:
        with self._lock:
            return self._hhook

    @property
    def thread_id(self) -> int:
        with self._lock:
            return self._tid

    @property
    def rehook_count(self) -> int:
        with self._lock:
            return self._rehook_count

    def _install_hook_on_thread(self, proc_ref) -> int:
        assert _user32 is not None and _kernel32 is not None
        if proc_ref is None:
            return 0
        try:
            proc_ptr = ctypes.cast(proc_ref, c_void_p)
        except (TypeError, ctypes.ArgumentError):
            # Unit tests may monkeypatch _HOOKPROC and _user32 with plain Python
            # callables that are not ctypes _CFuncPtr objects.
            proc_ptr = proc_ref
        hmod = _kernel32.GetModuleHandleW(None)
        hhook = _user32.SetWindowsHookExW(self.hook_id, proc_ptr, hmod, 0)
        if not hhook:
            # Vista+ allows NULL hMod for WH_KEYBOARD_LL / WH_MOUSE_LL.
            hhook = _user32.SetWindowsHookExW(self.hook_id, proc_ptr, None, 0)
        if not hhook:
            err = ctypes.get_last_error()
            _logger.warning("SetWindowsHookExW(%s) failed: winerr=%s", self.name, err)
            return 0
        return int(hhook)

    @staticmethod
    def _uninstall_hook_handle(hhook: int) -> None:
        assert _user32 is not None
        if hhook:
            try:
                _user32.UnhookWindowsHookEx(hhook)
            except Exception:
                pass

    def run_on_current_thread(self, handler_factory) -> None:
        """Run the Win32 hook message loop on the caller's thread.

        Used directly by ``keyboard._os_keyboard.listen`` and
        ``mouse._os_mouse.listen`` when their GenericListener starts
        ``listening_thread``.
        """
        if not _init_win32_apis():
            return
        assert _user32 is not None and _kernel32 is not None and _HOOKPROC is not None

        cur_thread = threading.current_thread()
        # Keep the WINFUNCTYPE callback and HHOOK strictly thread-local so a
        # superseded thread's callback cannot be GC'd while still installed in
        # the kernel and its exit cleanup can never unhook a newer thread's HHOOK.
        local_proc_ref = _HOOKPROC(handler_factory())
        local_hhook = 0

        with self._lock:
            self._generation += 1
            my_gen = self._generation
            self._handler_factory = handler_factory
            self._thread = cur_thread
            self._tid = 0
            self._hhook = 0
            self._stopped_explicitly = False
            self._ready.clear()

        try:
            # Ensure this thread has a Win32 message queue before exposing _tid.
            msg = wintypes.MSG()
            _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
            local_tid = int(_kernel32.GetCurrentThreadId())
            local_hhook = self._install_hook_on_thread(local_proc_ref)

            with self._lock:
                if self._generation != my_gen:
                    # Superseded while starting up; exit cleanly so finally
                    # unhooks our own handle without touching the newer generation.
                    return
                self._tid = local_tid
                self._hhook = local_hhook
                self._ready.set()

            while True:
                res = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    # 0 == WM_QUIT, -1 == error; exit cleanly.
                    break
                if msg.message == WM_APP_REHOOK:
                    self._uninstall_hook_handle(local_hhook)
                    local_hhook = self._install_hook_on_thread(local_proc_ref)
                    with self._lock:
                        if self._generation == my_gen:
                            self._hhook = local_hhook
                            if local_hhook:
                                self._rehook_count += 1
                    self._rehook_done.set()
                    continue
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._uninstall_hook_handle(local_hhook)
            local_hhook = 0
            # Keep local_proc_ref alive until UnhookWindowsHookEx has returned.
            del local_proc_ref
            with self._lock:
                if self._generation == my_gen:
                    self._tid = 0
                    self._hhook = 0
                    self._thread = None
            self._rehook_done.set()

    def rehook(self, *, listener=None, respawn_target=None, wait: bool = False, timeout: float = 1.0) -> bool:
        """Reinstall the OS hook in-place, or respawn the hook thread if dead."""
        if not _init_win32_apis():
            return False
        assert _user32 is not None

        # If GenericListener just started its listening_thread milliseconds ago,
        # give it a brief moment to finish initializing its Win32 message queue
        # so we rehook in place instead of spawning a duplicate thread.
        if listener is not None:
            lt = getattr(listener, "listening_thread", None)
            if lt is not None and lt.is_alive() and not self._ready.is_set():
                self._ready.wait(timeout=min(0.5, timeout))

        attempted_thread: threading.Thread | None = None
        ready: threading.Event | None = None
        tid = 0
        with self._lock:
            t = self._thread
            if t is not None and t.is_alive():
                if self._tid:
                    attempted_thread = t
                    tid = self._tid
                    self._rehook_done.clear()
                else:
                    # Another respawn/startup thread is already initializing;
                    # do not spawn a duplicate thread.
                    ready = self._ready

        if attempted_thread is not None and tid:
            posted = bool(_user32.PostThreadMessageW(tid, WM_APP_REHOOK, 0, 0))
            if posted:
                if wait:
                    self._rehook_done.wait(timeout=timeout)
                return True
        elif ready is not None:
            if wait:
                ready.wait(timeout=timeout)
            return True

        # Thread died, never completed startup, or PostThreadMessageW failed.
        # Serialize respawn under self._lock so concurrent callers spawn at most
        # one replacement thread without calling listener.init() (which would
        # wipe registered hotkeys).
        with self._lock:
            cur_t = self._thread
            if cur_t is not None and cur_t.is_alive() and (
                cur_t is not attempted_thread or self._tid == 0
            ):
                ready = self._ready
            else:
                factory = self._handler_factory
                if respawn_target is not None:
                    new_thread = threading.Thread(
                        target=respawn_target,
                        name=f"colorink-{self.name}-hook",
                        daemon=True,
                    )
                elif factory is not None:
                    new_thread = threading.Thread(
                        target=self.run_on_current_thread,
                        args=(factory,),
                        name=f"colorink-{self.name}-hook",
                        daemon=True,
                    )
                else:
                    return False

                self._generation += 1
                self._thread = new_thread
                self._tid = 0
                self._hhook = 0
                self._stopped_explicitly = False
                self._ready.clear()
                if listener is not None:
                    listener.listening_thread = new_thread
                new_thread.start()
                ready = self._ready

        if wait and ready is not None:
            ready.wait(timeout=timeout)
        return True

    def stop(self, timeout: float = 0.5) -> None:
        """Gracefully exit the hook message loop and unhook."""
        with self._lock:
            self._stopped_explicitly = True
            t = self._thread
            tid = self._tid
        if not _WIN32_APIS_READY or _user32 is None:
            return
        if t is not None and t.is_alive() and tid:
            try:
                _user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
            if t is not threading.current_thread():
                t.join(timeout=timeout)


_kb_hook = _ManagedWinHook("keyboard", WH_KEYBOARD_LL)
_mouse_hook = _ManagedWinHook("mouse", WH_MOUSE_LL)

# Maps scan_code -> (vk_code, monotonic_ts) for real hardware KEY_DOWN events
# seen by our WH_KEYBOARD_LL hook, enabling real-time ghost-key pruning.
_pressed_key_meta: dict[int, tuple[int, float]] = {}
_pressed_key_meta_lock = threading.Lock()

_previous_mouse_button_mono: float | None = None
_installed_patches = False


def prune_stale_pressed_keys(
    current_scan_code: int,
    *,
    now: float | None = None,
    get_async_key_state=None,
) -> list[int]:
    """Prune orphaned scan codes from ``keyboard._pressed_events`` whose
    authoritative Windows physical key state is UP.

    Returns the list of pruned scan codes.
    """
    import keyboard

    if now is None:
        now = time.monotonic()
    if get_async_key_state is None:
        if not _init_win32_apis() or _user32 is None:
            return []
        get_async_key_state = _user32.GetAsyncKeyState

    pruned: list[int] = []
    with keyboard._pressed_events_lock:
        tracked = list(keyboard._pressed_events.keys())
        for sc in tracked:
            if sc == current_scan_code:
                continue
            with _pressed_key_meta_lock:
                meta = _pressed_key_meta.get(sc)
            if meta is None:
                continue
            prev_vk, prev_ts = meta
            if now - prev_ts < GHOST_KEY_MIN_AGE_SEC:
                continue
            try:
                physically_down = bool(get_async_key_state(prev_vk) & 0x8000)
            except Exception:
                continue
            if not physically_down:
                keyboard._pressed_events.pop(sc, None)
                keyboard._logically_pressed_keys.pop(sc, None)
                listener = getattr(keyboard, "_listener", None)
                if listener is not None:
                    active_mods = getattr(listener, "active_modifiers", None)
                    if isinstance(active_mods, set):
                        active_mods.discard(sc)
                with _pressed_key_meta_lock:
                    _pressed_key_meta.pop(sc, None)
                pruned.append(sc)
    return pruned


def reset_input_state() -> None:
    """Clear all shadow pressed-key and modifier state across keyboard/mouse.

    Safe to call from any thread on suspend, resume, session lock/unlock, or
    hook reinstallation.
    """
    global _previous_mouse_button_mono
    _previous_mouse_button_mono = None

    with _pressed_key_meta_lock:
        _pressed_key_meta.clear()

    try:
        import keyboard

        with keyboard._pressed_events_lock:
            keyboard._pressed_events.clear()
            keyboard._logically_pressed_keys.clear()
            listener = getattr(keyboard, "_listener", None)
            if listener is not None:
                active_mods = getattr(listener, "active_modifiers", None)
                if isinstance(active_mods, set):
                    active_mods.clear()
                mod_states = getattr(listener, "modifier_states", None)
                if isinstance(mod_states, dict):
                    mod_states.clear()

        winkb = getattr(keyboard, "_os_keyboard", None)
        if winkb is not None:
            for attr in ("shift_is_pressed", "altgr_is_pressed", "ignore_next_right_alt"):
                if hasattr(winkb, attr):
                    setattr(winkb, attr, False)
    except Exception:
        pass

    try:
        import mouse as _mouse

        winms = getattr(_mouse, "_os_mouse", None)
        if winms is not None and hasattr(winms, "previous_button_event"):
            winms.previous_button_event = None
    except Exception:
        pass


_MODIFIER_TUPLES: tuple[tuple[str, ...], ...] = tuple(
    tuple(
        name
        for bit, name in (
            (1, "shift"),
            (2, "alt gr"),
            (4, "num lock"),
            (8, "caps lock"),
            (16, "scroll lock"),
        )
        if mask & bit
    )
    for mask in range(32)
)


def _make_keyboard_hook_handler(callback):
    """Build a 64-bit-safe WH_KEYBOARD_LL callback feeding ``keyboard``."""
    import keyboard._winkeyboard as winkb
    from keyboard._keyboard_event import KEY_DOWN, KEY_UP, KeyboardEvent

    winkb._setup_name_tables()
    kb_event_types = {
        WM_KEYDOWN: KEY_DOWN,
        WM_KEYUP: KEY_UP,
        WM_SYSKEYDOWN: KEY_DOWN,
        WM_SYSKEYUP: KEY_UP,
    }
    shift_vks = winkb.shift_vks
    to_name = winkb.to_name
    keypad_keys = winkb.keypad_keys
    fake_alt = LLKHF_INJECTED | LLKHF_ALTDOWN
    monotonic = time.monotonic

    def _low_level_keyboard_handler(nCode, wParam, lParam):
        u32 = _user32
        assert u32 is not None
        if nCode < 0:
            return u32.CallNextHookEx(None, nCode, wParam, lParam)
        event_type = kb_event_types.get(wParam)
        if event_type is None:
            return u32.CallNextHookEx(None, nCode, wParam, lParam)

        try:
            info = _KBDLLHOOKSTRUCT.from_address(lParam)
            vk = info.vk_code
            flags = info.flags
            if vk != VK_PACKET and (flags & fake_alt) != fake_alt:
                is_extended = bool(flags & LLKHF_EXTENDED)
                scan_code = info.scan_code
                eff_sc = scan_code or -vk

                # Pressing AltGr also generates an extra Right Alt event.
                if vk == 0xA5 and winkb.ignore_next_right_alt:
                    winkb.ignore_next_right_alt = False
                    return u32.CallNextHookEx(None, nCode, wParam, lParam)

                # Heal stuck Shift state if Shift's KEY_UP was lost on a secure desktop.
                if vk not in shift_vks and winkb.shift_is_pressed:
                    if not (u32.GetAsyncKeyState(VK_SHIFT) & 0x8000):
                        winkb.shift_is_pressed = False

                is_injected = bool(flags & LLKHF_INJECTED)
                if event_type == KEY_DOWN:
                    now = monotonic()
                    need_prune = False
                    with _pressed_key_meta_lock:
                        if _pressed_key_meta:
                            for prev_sc, (_prev_vk, prev_ts) in _pressed_key_meta.items():
                                if prev_sc != eff_sc and (now - prev_ts) >= GHOST_KEY_MIN_AGE_SEC:
                                    need_prune = True
                                    break
                        if not is_injected:
                            _pressed_key_meta[eff_sc] = (int(vk), now)
                    if need_prune:
                        prune_stale_pressed_keys(eff_sc, now=now)
                elif _pressed_key_meta:
                    with _pressed_key_meta_lock:
                        _pressed_key_meta.pop(eff_sc, None)

                mod_mask = (
                    (1 if winkb.shift_is_pressed else 0)
                    | (2 if winkb.altgr_is_pressed else 0)
                    | (4 if (u32.GetKeyState(VK_NUMLOCK) & 1) else 0)
                    | (8 if (u32.GetKeyState(VK_CAPITAL) & 1) else 0)
                    | (16 if (u32.GetKeyState(VK_SCROLL) & 1) else 0)
                )
                entry = (scan_code, vk, is_extended, _MODIFIER_TUPLES[mod_mask])
                names = to_name.get(entry)
                if names is None:
                    names = list(winkb.get_event_names(*entry))
                    to_name[entry] = names
                name = names[0] if names else None

                if vk in shift_vks:
                    winkb.shift_is_pressed = (event_type == KEY_DOWN)
                if scan_code == 541 and vk == 162:
                    winkb.ignore_next_right_alt = True
                    winkb.altgr_is_pressed = (event_type == KEY_DOWN)

                is_keypad = (scan_code, vk, is_extended) in keypad_keys
                should_continue = callback(
                    KeyboardEvent(
                        event_type=event_type,
                        scan_code=eff_sc,
                        name=name,
                        is_keypad=is_keypad,
                    )
                )
                if not should_continue:
                    return 1
        except Exception as exc:
            log_throttled(_logger, "kb_hook_err", "Error in keyboard hook: %s", exc,
                          interval=30.0, level=logging.WARNING)

        return u32.CallNextHookEx(None, nCode, wParam, lParam)

    return _low_level_keyboard_handler


def _make_mouse_hook_handler(queue):
    """Build a 64-bit-safe WH_MOUSE_LL callback feeding ``mouse``'s queue.

    Fast-paths out WM_MOUSEMOVE / WM_MOUSEWHEEL without touching the queue so
    high-DPI mice and drawing tablets do not churn the GIL inside the hook.
    Attaches physical screen ``(x, y)`` from ``MSLLHOOKSTRUCT.pt`` onto a
    ``ButtonEvent`` subclass so downstream observers (e.g. stroke-commit
    history) get exact click coordinates without DPI drift or cursor lag.
    """
    from mouse._mouse_event import ButtonEvent, DOUBLE, DOWN, LEFT, MIDDLE, RIGHT, UP, X, X2

    class _PositionedButtonEvent(ButtonEvent):
        def __new__(cls, event_type, button, time_val, x=None, y=None):
            obj = super().__new__(cls, event_type, button, time_val)
            obj.x = x
            obj.y = y
            return obj

    buttons_by_wm = {
        WM_LBUTTONDOWN: (DOWN, LEFT),
        WM_LBUTTONUP: (UP, LEFT),
        WM_LBUTTONDBLCLK: (DOUBLE, LEFT),
        WM_RBUTTONDOWN: (DOWN, RIGHT),
        WM_RBUTTONUP: (UP, RIGHT),
        WM_RBUTTONDBLCLK: (DOUBLE, RIGHT),
        WM_MBUTTONDOWN: (DOWN, MIDDLE),
        WM_MBUTTONUP: (UP, MIDDLE),
        WM_MBUTTONDBLCLK: (DOUBLE, MIDDLE),
        WM_XBUTTONDOWN: (DOWN, X),
        WM_XBUTTONUP: (UP, X),
        WM_XBUTTONDBLCLK: (DOUBLE, X),
    }

    def _low_level_mouse_handler(nCode, wParam, lParam):
        global _previous_mouse_button_mono
        assert _user32 is not None
        if nCode < 0 or wParam not in buttons_by_wm:
            return _user32.CallNextHookEx(None, nCode, wParam, lParam)

        try:
            event_type, button = buttons_by_wm[wParam]
            px = None
            py = None
            if lParam:
                info = _MSLLHOOKSTRUCT.from_address(lParam)
                px = int(info.x)
                py = int(info.y)
                if wParam >= WM_XBUTTONDOWN:
                    xbutton = (info.data >> 16) & 0xFFFF
                    if xbutton == 1:
                        button = X
                    elif xbutton == 2:
                        button = X2
                    else:
                        return _user32.CallNextHookEx(None, nCode, wParam, lParam)
            elif wParam >= WM_XBUTTONDOWN:
                return _user32.CallNextHookEx(None, nCode, wParam, lParam)

            t = time.time()
            mono_now = time.monotonic()
            if event_type == DOWN and _previous_mouse_button_mono is not None:
                dt = mono_now - _previous_mouse_button_mono
                if 0.0 <= dt <= (_user32.GetDoubleClickTime() / 1000.0):
                    event_type = DOUBLE
            event = _PositionedButtonEvent(event_type, button, t, x=px, y=py)
            _previous_mouse_button_mono = mono_now
            queue.put(event)
        except Exception as exc:
            log_throttled(_logger, "ms_hook_err", "Error in mouse hook: %s", exc,
                          interval=30.0, level=logging.WARNING)

        return _user32.CallNextHookEx(None, nCode, wParam, lParam)

    return _low_level_mouse_handler


def _patched_keyboard_listen(callback) -> None:
    _kb_hook.run_on_current_thread(lambda: _make_keyboard_hook_handler(callback))


def _patched_mouse_listen(queue) -> None:
    _mouse_hook.run_on_current_thread(lambda: _make_mouse_hook_handler(queue))


def install_resilient_win_hooks() -> bool:
    """Monkey-patch ``keyboard`` and ``mouse`` Windows transports once."""
    global _installed_patches
    if _installed_patches:
        return True
    if sys.platform != "win32":
        return False
    if not _init_win32_apis():
        return False

    try:
        import keyboard
        import mouse as _mouse

        keyboard._os_keyboard.listen = _patched_keyboard_listen
        _mouse._os_mouse.listen = _patched_mouse_listen
        _installed_patches = True
        atexit.register(shutdown_hooks)
        return True
    except Exception as exc:
        _logger.warning("Failed to install resilient Win32 hook transport: %s", exc)
        return False


def _listener_hook_alive(listener, managed_hook: _ManagedWinHook) -> bool:
    """True when either our managed hook is live or its listener thread is starting."""
    if managed_hook.is_alive:
        return True
    lt = getattr(listener, "listening_thread", None)
    return bool(lt is not None and lt.is_alive() and not managed_hook._ready.is_set())


def are_hooks_alive(*, need_keyboard: bool = False, need_mouse: bool = False) -> bool:
    """Return True iff every active OS hook thread is currently alive."""
    if sys.platform != "win32":
        return True
    try:
        import keyboard
        import mouse as _mouse
    except Exception:
        return True

    kb_listener = keyboard._listener
    if need_keyboard or getattr(kb_listener, "listening", False):
        if not _listener_hook_alive(kb_listener, _kb_hook):
            return False
    ms_listener = _mouse._listener
    if need_mouse or getattr(ms_listener, "listening", False):
        if not _listener_hook_alive(ms_listener, _mouse_hook):
            return False
    return True


def ensure_hooks_alive(*, check_keyboard: bool = True, check_mouse: bool = True, wait: bool = False) -> bool:
    """Revive any active hook whose thread died unexpectedly, without losing bindings."""
    if sys.platform != "win32":
        return True
    install_resilient_win_hooks()
    ok = True
    if check_keyboard:
        try:
            import keyboard

            kb_listener = keyboard._listener
            kb_listening = bool(getattr(kb_listener, "listening", False))
            if (
                kb_listening
                and not _kb_hook._stopped_explicitly
                and not _listener_hook_alive(kb_listener, _kb_hook)
            ):
                ok = _kb_hook.rehook(
                    listener=kb_listener,
                    respawn_target=lambda: _patched_keyboard_listen(kb_listener.direct_callback),
                    wait=wait,
                ) and ok
        except Exception as exc:
            _logger.warning("Failed to revive keyboard hook: %s", exc)
            ok = False

    if check_mouse:
        try:
            import mouse as _mouse

            ms_listener = _mouse._listener
            ms_listening = bool(getattr(ms_listener, "listening", False))
            if (
                ms_listening
                and not _mouse_hook._stopped_explicitly
                and not _listener_hook_alive(ms_listener, _mouse_hook)
            ):
                ok = _mouse_hook.rehook(
                    listener=ms_listener,
                    respawn_target=lambda: _patched_mouse_listen(ms_listener.queue),
                    wait=wait,
                ) and ok
        except Exception as exc:
            _logger.warning("Failed to revive mouse hook: %s", exc)
            ok = False

    return ok


def recover_hooks(*, reason: str = "", wait: bool = False) -> bool:
    """Clear stuck key/modifier state and atomically reinstall active OS hooks.

    Safe to call on hibernation/sleep resume, Modern Standby display-on,
    session unlock, or watchdog detection. Preserves all registered hotkeys.
    """
    reset_input_state()
    if sys.platform != "win32":
        return True
    install_resilient_win_hooks()

    recovered_any = False
    ok = True

    try:
        import keyboard

        kb_listener = keyboard._listener
        if getattr(kb_listener, "listening", False) and not _kb_hook._stopped_explicitly:
            res = _kb_hook.rehook(
                listener=kb_listener,
                respawn_target=lambda: _patched_keyboard_listen(kb_listener.direct_callback),
                wait=wait,
            )
            ok = ok and res
            recovered_any = True
    except Exception as exc:
        _logger.warning("Failed to recover keyboard hook (%s): %s", reason, exc)
        ok = False

    try:
        import mouse as _mouse

        ms_listener = _mouse._listener
        if getattr(ms_listener, "listening", False) and not _mouse_hook._stopped_explicitly:
            res = _mouse_hook.rehook(
                listener=ms_listener,
                respawn_target=lambda: _patched_mouse_listen(ms_listener.queue),
                wait=wait,
            )
            ok = ok and res
            recovered_any = True
    except Exception as exc:
        _logger.warning("Failed to recover mouse hook (%s): %s", reason, exc)
        ok = False

    if recovered_any:
        tag = f" ({reason})" if reason else ""
        _logger.info("Recovered OS input hooks%s", tag)
    return ok


def shutdown_hooks() -> None:
    """Cleanly stop our managed hook threads and unhook their HHOOK handles."""
    _kb_hook.stop()
    _mouse_hook.stop()
    reset_input_state()


# ── OS power / session resume notification helpers ─────────────────────────

WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMESTANDBY = 0x0008
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013

WM_WTSSESSION_CHANGE = 0x02B1
WTS_CONSOLE_CONNECT = 0x0001
WTS_REMOTE_CONNECT = 0x0003
WTS_SESSION_LOCK = 0x0007
WTS_SESSION_UNLOCK = 0x0008

NOTIFY_FOR_THIS_SESSION = 0
DEVICE_NOTIFY_WINDOW_HANDLE = 0


class _GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    def as_bytes(self) -> bytes:
        return bytes(self)


def _make_guid(d1: int, d2: int, d3: int, d4: tuple[int, ...]) -> _GUID:
    return _GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4))


# GUID_CONSOLE_DISPLAY_STATE {6FE69556-704A-47A0-8F24-C28D936FDA47}
GUID_CONSOLE_DISPLAY_STATE = _make_guid(
    0x6FE69556, 0x704A, 0x47A0, (0x8F, 0x24, 0xC2, 0x8D, 0x93, 0x6F, 0xDA, 0x47)
)
# GUID_SESSION_DISPLAY_STATUS {2B84C20E-AD23-4DDF-93DB-05FFBD7EFCA5}
GUID_SESSION_DISPLAY_STATUS = _make_guid(
    0x2B84C20E, 0xAD23, 0x4DDF, (0x93, 0xDB, 0x05, 0xFF, 0xBD, 0x7E, 0xFC, 0xA5)
)
_DISPLAY_STATE_GUID_BYTES = {
    GUID_CONSOLE_DISPLAY_STATE.as_bytes(),
    GUID_SESSION_DISPLAY_STATUS.as_bytes(),
}


class _POWERBROADCAST_SETTING_HEADER(Structure):
    _fields_ = [
        ("PowerSetting", _GUID),
        ("DataLength", wintypes.DWORD),
    ]


def classify_win32_power_session_message(
    msg_id: int, wparam: int, lparam: int = 0
) -> str | None:
    """Classify a Win32 MSG into a hotkey lifecycle action, or None.

    Returns ``"suspend"`` when entering sleep/lock (clear shadow key state),
    ``"resume:<reason>"`` when waking/unlocking/reconnecting (clear state and
    reinstall OS input hooks), or ``None`` for unrelated messages.
    """
    if msg_id == WM_POWERBROADCAST:
        if wparam == PBT_APMSUSPEND:
            return "suspend"
        if wparam == PBT_APMRESUMEAUTOMATIC:
            return "resume:power_automatic"
        if wparam in (PBT_APMRESUMESUSPEND, PBT_APMRESUMESTANDBY):
            return "resume:power_resume"
        if wparam == PBT_POWERSETTINGCHANGE and lparam:
            try:
                hdr = _POWERBROADCAST_SETTING_HEADER.from_address(int(lparam))
                if (
                    hdr.PowerSetting.as_bytes() in _DISPLAY_STATE_GUID_BYTES
                    and hdr.DataLength >= 4
                ):
                    data_offset = ctypes.sizeof(_POWERBROADCAST_SETTING_HEADER)
                    display_state = c_uint32.from_address(int(lparam) + data_offset).value
                    if display_state == 0:
                        return "suspend"
                    if display_state == 1:
                        return "resume:display_on"
            except Exception:
                return None
    elif msg_id == WM_WTSSESSION_CHANGE:
        if wparam == WTS_SESSION_LOCK:
            return "suspend"
        if wparam == WTS_SESSION_UNLOCK:
            return "resume:session_unlock"
        if wparam in (WTS_CONSOLE_CONNECT, WTS_REMOTE_CONNECT):
            return "resume:session_connect"
    return None


def register_window_resume_notifications(hwnd: int) -> dict:
    """Register a top-level HWND for WTS session and Modern Standby notifications."""
    handles = {
        "hwnd": 0,
        "wts_registered": False,
        "power_setting_handles": [],
        "suspend_resume_handle": None,
    }
    if sys.platform != "win32" or not hwnd:
        return handles
    handles["hwnd"] = int(hwnd)

    try:
        wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
        wtsapi32.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
        wtsapi32.WTSRegisterSessionNotification.restype = wintypes.BOOL
        if wtsapi32.WTSRegisterSessionNotification(hwnd, NOTIFY_FOR_THIS_SESSION):
            handles["wts_registered"] = True
    except Exception:
        pass

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if hasattr(user32, "RegisterPowerSettingNotification"):
            user32.RegisterPowerSettingNotification.argtypes = [
                wintypes.HANDLE, POINTER(_GUID), wintypes.DWORD
            ]
            user32.RegisterPowerSettingNotification.restype = c_void_p
            for guid in (GUID_CONSOLE_DISPLAY_STATE, GUID_SESSION_DISPLAY_STATUS):
                h = user32.RegisterPowerSettingNotification(
                    hwnd, ctypes.byref(guid), DEVICE_NOTIFY_WINDOW_HANDLE
                )
                if h:
                    handles["power_setting_handles"].append(h)

        if hasattr(user32, "RegisterSuspendResumeNotification"):
            user32.RegisterSuspendResumeNotification.argtypes = [
                wintypes.HANDLE, wintypes.DWORD
            ]
            user32.RegisterSuspendResumeNotification.restype = c_void_p
            h_sr = user32.RegisterSuspendResumeNotification(
                hwnd, DEVICE_NOTIFY_WINDOW_HANDLE
            )
            if h_sr:
                handles["suspend_resume_handle"] = h_sr
    except Exception:
        pass

    return handles


def unregister_window_resume_notifications(handles: dict | None) -> None:
    """Release WTS and power notification registrations obtained earlier."""
    if sys.platform != "win32" or not isinstance(handles, dict):
        return

    hwnd = handles.get("hwnd") or 0
    if handles.get("wts_registered") and hwnd:
        try:
            wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
            wtsapi32.WTSUnRegisterSessionNotification.argtypes = [wintypes.HWND]
            wtsapi32.WTSUnRegisterSessionNotification.restype = wintypes.BOOL
            wtsapi32.WTSUnRegisterSessionNotification(hwnd)
        except Exception:
            pass

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if hasattr(user32, "UnregisterPowerSettingNotification"):
            user32.UnregisterPowerSettingNotification.argtypes = [c_void_p]
            user32.UnregisterPowerSettingNotification.restype = wintypes.BOOL
            for h in handles.get("power_setting_handles") or ():
                if h:
                    user32.UnregisterPowerSettingNotification(h)
        h_sr = handles.get("suspend_resume_handle")
        if h_sr and hasattr(user32, "UnregisterSuspendResumeNotification"):
            user32.UnregisterSuspendResumeNotification.argtypes = [c_void_p]
            user32.UnregisterSuspendResumeNotification.restype = wintypes.BOOL
            user32.UnregisterSuspendResumeNotification(h_sr)
    except Exception:
        pass

