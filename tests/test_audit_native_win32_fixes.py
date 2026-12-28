"""Audit regression tests for Workstream 4: Native Rust/C/C++ & Win32/Hooks/Grayscale fixes.

Strictly written test-first (TDD) to lock in every bugfix across:
1. core/win_hotkey_hooks.py & core/global_hotkeys.py
2. core/foreground.py & core/photoshop_wintab.py
3. core/dcomp_grayscale.py, core/mag_grayscale.py, core/region_grayscale.py
4. mag_overlay/main.cpp & core/picker_hook.c safety contracts
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ── 1. Win32 global hooks concurrency & duplicate callback leak ──────────────


class TestManagedWinHookConcurrency:
    def test_concurrent_rehook_spawns_only_one_thread(self, monkeypatch):
        from core import win_hotkey_hooks as wh

        monkeypatch.setattr(wh, "_init_win32_apis", lambda: True)
        fake_user32 = SimpleNamespace(
            PostThreadMessageW=lambda tid, msg, wp, lp: 0,
        )
        monkeypatch.setattr(wh, "_user32", fake_user32)

        hook = wh._ManagedWinHook("test_concurrent", wh.WH_KEYBOARD_LL)
        spawned: list[int] = []
        spawn_gate = threading.Event()
        barrier = threading.Barrier(2)

        def slow_respawn():
            spawned.append(threading.get_ident())
            spawn_gate.wait(timeout=1.0)

        results: list[bool] = []

        def worker():
            barrier.wait(timeout=2.0)
            ok = hook.rehook(respawn_target=slow_respawn, wait=False, timeout=0.5)
            results.append(ok)

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=2.0)
        time.sleep(0.05)
        spawn_gate.set()
        t2.join(timeout=2.0)

        assert all(results)
        assert len(spawned) == 1, f"Concurrent rehook spawned {len(spawned)} threads instead of 1"

    def test_rehook_wait_does_not_stall_when_hook_thread_exits(self, monkeypatch):
        from core import win_hotkey_hooks as wh

        monkeypatch.setattr(wh, "_init_win32_apis", lambda: True)
        monkeypatch.setattr(wh, "_HOOKPROC", lambda fn: fn)

        exit_event = threading.Event()

        class FakeUser32:
            def PeekMessageW(self, *_args):
                return 0

            def SetWindowsHookExW(self, *_args):
                return 0x1234

            def UnhookWindowsHookEx(self, _h):
                return 1

            def GetMessageW(self, *_args):
                # Block until PostThreadMessageW tells us to exit without processing WM_APP_REHOOK
                exit_event.wait(timeout=2.0)
                return 0  # WM_QUIT

            def PostThreadMessageW(self, _tid, _msg, _wp, _lp):
                exit_event.set()
                return 1

        class FakeKernel32:
            def GetCurrentThreadId(self):
                return 4242

            def GetModuleHandleW(self, _name):
                return 0x1000

        monkeypatch.setattr(wh, "_user32", FakeUser32())
        monkeypatch.setattr(wh, "_kernel32", FakeKernel32())

        hook = wh._ManagedWinHook("test_exit_wake", wh.WH_KEYBOARD_LL)
        t = threading.Thread(
            target=hook.run_on_current_thread,
            args=(lambda: (lambda *_a: 0),),
            daemon=True,
        )
        t.start()
        assert hook._ready.wait(timeout=1.0)

        t0 = time.monotonic()
        assert hook.rehook(wait=True, timeout=0.6) is True
        elapsed = time.monotonic() - t0
        t.join(timeout=1.0)

        assert elapsed < 0.35, f"rehook(wait=True) stalled for {elapsed:.3f}s instead of waking on exit"

    def test_old_thread_exit_does_not_unhook_new_thread_hhook(self, monkeypatch):
        from core import win_hotkey_hooks as wh

        monkeypatch.setattr(wh, "_init_win32_apis", lambda: True)
        monkeypatch.setattr(wh, "_HOOKPROC", lambda fn: fn)

        next_handle = iter([0x1111, 0x2222])
        unhooked: list[int] = []
        t1_allow_exit = threading.Event()
        t2_allow_exit = threading.Event()
        t2_installed = threading.Event()
        tids: dict[int, int] = {}

        class FakeUser32:
            def PeekMessageW(self, *_args):
                return 0

            def SetWindowsHookExW(self, *_args):
                h = next(next_handle)
                if h == 0x2222:
                    t2_installed.set()
                return h

            def UnhookWindowsHookEx(self, h):
                unhooked.append(int(h))
                return 1

            def GetMessageW(self, *_args):
                tid = threading.get_ident()
                if tids.get(tid) == 1:
                    t1_allow_exit.wait(timeout=2.0)
                else:
                    t2_allow_exit.wait(timeout=2.0)
                return 0

        class FakeKernel32:
            def GetCurrentThreadId(self):
                return 1000 + tids.get(threading.get_ident(), 0)

            def GetModuleHandleW(self, _name):
                return 0x1000

        monkeypatch.setattr(wh, "_user32", FakeUser32())
        monkeypatch.setattr(wh, "_kernel32", FakeKernel32())

        hook = wh._ManagedWinHook("test_local_hhook", wh.WH_KEYBOARD_LL)

        def run_one(idx: int):
            tids[threading.get_ident()] = idx
            hook.run_on_current_thread(lambda: (lambda *_a: 0))

        t1 = threading.Thread(target=run_one, args=(1,), daemon=True)
        t1.start()
        assert hook._ready.wait(timeout=1.0)
        assert hook.hhook == 0x1111

        t2 = threading.Thread(target=run_one, args=(2,), daemon=True)
        t2.start()
        assert t2_installed.wait(timeout=1.0)
        assert hook.hhook == 0x2222

        # Thread 1 now exits while Thread 2 owns 0x2222.
        t1_allow_exit.set()
        t1.join(timeout=1.0)

        try:
            assert 0x1111 in unhooked, f"Thread 1 failed to unhook its own handle: {unhooked}"
            assert 0x2222 not in unhooked, f"Thread 1 cross-unhooked Thread 2's live handle: {unhooked}"
            assert hook.hhook == 0x2222, f"Thread 1 clobbered Thread 2's live hhook: {hook.hhook:#x}"
        finally:
            t2_allow_exit.set()
            t2.join(timeout=1.0)

    def test_recover_hooks_skips_explicitly_stopped_hooks(self, monkeypatch):
        from core import win_hotkey_hooks as wh
        import keyboard
        import mouse as _mouse

        monkeypatch.setattr(wh, "install_resilient_win_hooks", lambda: True)
        monkeypatch.setattr(wh, "reset_input_state", lambda: None)

        kb_rehook_calls = 0
        ms_rehook_calls = 0

        def fake_kb_rehook(**_kw):
            nonlocal kb_rehook_calls
            kb_rehook_calls += 1
            return True

        def fake_ms_rehook(**_kw):
            nonlocal ms_rehook_calls
            ms_rehook_calls += 1
            return True

        monkeypatch.setattr(wh._kb_hook, "rehook", fake_kb_rehook)
        monkeypatch.setattr(wh._mouse_hook, "rehook", fake_ms_rehook)
        monkeypatch.setattr(keyboard._listener, "listening", True)
        monkeypatch.setattr(_mouse._listener, "listening", True)

        saved_kb = wh._kb_hook._stopped_explicitly
        saved_ms = wh._mouse_hook._stopped_explicitly
        try:
            wh._kb_hook._stopped_explicitly = True
            wh._mouse_hook._stopped_explicitly = True
            wh.recover_hooks(reason="late_power_event", wait=False)
            assert kb_rehook_calls == 0
            assert ms_rehook_calls == 0
        finally:
            wh._kb_hook._stopped_explicitly = saved_kb
            wh._mouse_hook._stopped_explicitly = saved_ms

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook handler")
    def test_keyboard_hook_handler_skips_prune_when_no_stale_keys(self, monkeypatch):
        from core import win_hotkey_hooks as wh

        assert wh._init_win32_apis() is True
        prune_calls: list[int] = []

        def spy_prune(sc, **kwargs):
            prune_calls.append(sc)
            return []

        monkeypatch.setattr(wh, "prune_stale_pressed_keys", spy_prune)
        monkeypatch.setattr(wh._user32, "CallNextHookEx", lambda *a: 0)

        wh.reset_input_state()
        handler = wh._make_keyboard_hook_handler(lambda _ev: True)

        info = wh._KBDLLHOOKSTRUCT(vk_code=0x41, scan_code=30, flags=0, time=0, dwExtraInfo=0)
        lparam = ctypes.addressof(info)

        # Rapid normal typing with no aged keys in _pressed_key_meta must not invoke
        # prune_stale_pressed_keys on every single KEY_DOWN.
        handler(0, wh.WM_KEYDOWN, lparam)
        handler(0, wh.WM_KEYUP, lparam)
        handler(0, wh.WM_KEYDOWN, lparam)
        handler(0, wh.WM_KEYUP, lparam)

        assert prune_calls == [], f"Expected fast path to skip pruning with no stale keys, got {prune_calls}"

    def test_bind_hotkey_same_key_rebind_removes_previous_callback(self, monkeypatch):
        from core import global_hotkeys as gh

        live_callbacks: list[object] = []

        def fake_add(spec, cb, suppress=False):
            live_callbacks.append(cb)

            def remover():
                if cb in live_callbacks:
                    live_callbacks.remove(cb)

            return remover

        def fake_remove(spec_or_remover):
            if callable(spec_or_remover):
                spec_or_remover()

        monkeypatch.setattr(gh.keyboard, "add_hotkey", fake_add)
        monkeypatch.setattr(gh.keyboard, "remove_hotkey", fake_remove)
        monkeypatch.setattr(gh._win_hooks, "ensure_hooks_alive", lambda **kw: True)

        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(getattr(gh, "_bound_hotkey_removers", {}))
        gh._bound_hotkeys.clear()
        if hasattr(gh, "_bound_hotkey_removers"):
            gh._bound_hotkey_removers.clear()
        try:
            gh.bind_hotkey("pickKey", "Ctrl+Alt+P")
            gh.bind_hotkey("pickKey", "Ctrl+Alt+P")
            gh.bind_hotkey("pickKey", "Ctrl+Alt+P")
            assert len(live_callbacks) == 1, (
                f"Expected 1 live callback after rebinding same key, found {len(live_callbacks)}"
            )
        finally:
            gh._bound_hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            if hasattr(gh, "_bound_hotkey_removers"):
                gh._bound_hotkey_removers.clear()
                gh._bound_hotkey_removers.update(saved_removers)


# ── 2. 64-bit ctypes prototypes, "sai" match, StylusFocusGuard ──────────────


class TestForegroundAndWinTabFixes:
    @pytest.mark.parametrize(
        "exe_name",
        [
            "corsair.exe",
            "iCUE_Corsair.exe",
            "mosaic.exe",
            "saintsrow.exe",
            "bonsai.exe",
            "sailfish.exe",
        ],
    )
    def test_identify_drawing_app_rejects_sai_substring_false_positives(self, exe_name):
        from core.foreground import identify_drawing_app

        assert identify_drawing_app(exe_name=exe_name) is None

    @pytest.mark.parametrize(
        "exe_name",
        [
            "sai.exe",
            "SAI.exe",
            "sai2.exe",
            "SAI2.EXE",
            "sai_v2.exe",
            "sai-2.exe",
            "sai2_x64.exe",
            "painttoolsai.exe",
            "painttool_sai.exe",
        ],
    )
    def test_identify_drawing_app_still_matches_valid_sai_exes(self, exe_name):
        from core.foreground import identify_drawing_app

        assert identify_drawing_app(exe_name=exe_name) == "sai"

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows ctypes prototypes")
    def test_foreground_and_wintab_use_private_windll_with_64bit_hwnd_prototypes(self):
        from core import foreground as fg
        from core import photoshop_wintab as pw

        # Private WinDLL helpers must exist and configure 64-bit HWND/HANDLE prototypes
        assert hasattr(fg, "_private_user32"), "core.foreground missing private user32 WinDLL helper"
        assert hasattr(fg, "_private_kernel32"), "core.foreground missing private kernel32 WinDLL helper"
        assert hasattr(pw, "_private_user32"), "core.photoshop_wintab missing private user32 WinDLL helper"

        fg_u32 = fg._private_user32()
        fg_k32 = fg._private_kernel32()
        pw_u32 = pw._private_user32()

        assert fg_u32 is not ctypes.windll.user32
        assert fg_k32 is not ctypes.windll.kernel32
        assert pw_u32 is not ctypes.windll.user32

        # Verify explicit 64-bit HWND/HANDLE argtypes & restype
        assert fg_k32.OpenProcess.restype is wintypes.HANDLE
        assert fg_k32.CloseHandle.argtypes == (wintypes.HANDLE,)
        assert fg_u32.GetWindow.argtypes == (wintypes.HWND, wintypes.UINT)
        assert fg_u32.GetWindow.restype is wintypes.HWND
        assert fg_u32.GetParent.argtypes == (wintypes.HWND,)
        assert fg_u32.GetParent.restype is wintypes.HWND
        assert fg_u32.SetForegroundWindow.argtypes == (wintypes.HWND,)
        assert fg_u32.GetMenuBarInfo.argtypes[0] is wintypes.HWND
        assert fg_u32.GetGUIThreadInfo.argtypes[0] is wintypes.DWORD
        assert pw_u32.GetGUIThreadInfo.argtypes[0] is wintypes.DWORD

    def test_stylus_focus_guard_restore_resolves_process_exe_only_once(self, monkeypatch):
        from core import foreground as fg
        from core import photoshop_script_bridge as psb

        resolve_calls: list[int] = []

        def counting_resolve(pid: int) -> str:
            resolve_calls.append(pid)
            return "photoshop.exe"

        monkeypatch.setattr(fg, "_resolve_process_exe", counting_resolve)
        monkeypatch.setattr(psb, "request_focus_restore", lambda pid: True)
        monkeypatch.delenv("COLORINK_FOCUS_GUARD", raising=False)

        our_pid = os.getpid()
        fake_gui = SimpleNamespace(
            IsWindow=lambda h: True,
            IsWindowVisible=lambda h: True,
            IsIconic=lambda h: False,
            IsWindowEnabled=lambda h: True,
            GetForegroundWindow=lambda: 100,  # Colorink holds foreground
            SetForegroundWindow=lambda h: None,  # Refused -> stays at 100, triggers CEP fallback
            GetGUIThreadInfo=lambda tid: SimpleNamespace(hwndFocus=100),
        )
        fake_proc = SimpleNamespace(
            GetWindowThreadProcessId=lambda h: (10, our_pid) if h == 100 else (20, 4242),
        )
        monkeypatch.setitem(sys.modules, "win32gui", fake_gui)
        monkeypatch.setitem(sys.modules, "win32process", fake_proc)
        monkeypatch.setitem(sys.modules, "win32api", SimpleNamespace(GetCurrentThreadId=lambda: 10))

        guard = fg.StylusFocusGuard()
        guard._hwnd = 200
        guard._tid = 20
        guard._pid = 4242

        guard.restore()
        assert len(resolve_calls) == 1, (
            f"StylusFocusGuard.restore() called _resolve_process_exe {len(resolve_calls)} times instead of 1"
        )


# ── 3. Grayscale controllers ────────────────────────────────────────────────


class TestGrayscaleControllerFixes:
    def test_dcomp_failed_activation_preserves_live_previous_owner(self, monkeypatch):
        from core.dcomp_grayscale import DCompGrayscaleController

        class FakeDLL:
            def __init__(self):
                self.active = False
                self.healthy = True
                self.mode = 0
                self.target = -1
                self.region = (0, 0, 0, 0)
                self.cleanup_calls = 0
                self.set_active_calls: list[bool] = []
                self.fail_next_activate = False

            def dcomp_filter_init(self):
                return True

            def dcomp_filter_set_active(self, active):
                self.set_active_calls.append(bool(active))
                if active and self.fail_next_activate:
                    return False
                self.active = bool(active)
                return True

            def dcomp_filter_set_mode(self, mode):
                self.mode = int(mode)

            def dcomp_filter_set_target(self, target):
                self.target = int(target)
                return True

            def dcomp_filter_set_region(self, x, y, w, h):
                self.region = (x, y, w, h)
                return True

            def dcomp_filter_is_active(self):
                return self.active

            def dcomp_filter_is_healthy(self):
                return self.healthy

            def dcomp_filter_get_last_error(self):
                return 2 if self.fail_next_activate else 0

            def dcomp_filter_get_stats(self, buf):
                buf[4] = 1

            def dcomp_filter_cleanup(self):
                self.cleanup_calls += 1
                self.active = False

        dll = FakeDLL()
        DCompGrayscaleController._dll_clients.clear()
        DCompGrayscaleController._active_owner = None
        monkeypatch.setattr(DCompGrayscaleController, "_find_dll", staticmethod(lambda: "fake.dll"))
        monkeypatch.setattr(DCompGrayscaleController, "_load_dll", lambda self, p: setattr(self, "_dll", dll))

        fs = DCompGrayscaleController(mode="oklch")
        reg = DCompGrayscaleController(mode="luma")
        reg.set_region((10, 20, 300, 200))

        assert fs.set_active(True) is True
        assert fs.is_active is True
        assert fs._session_claimed is True

        # Now region activation fails: must NOT steal/clear fs ownership or shut down fs!
        dll.fail_next_activate = True
        assert reg.set_active(True) is False
        assert fs._session_claimed is True
        assert DCompGrayscaleController._active_owner() is fs
        assert fs.is_active is True
        assert dll.cleanup_calls == 0
        assert False not in dll.set_active_calls
        assert dll.mode == 0  # fs's oklch mode restored
        assert dll.region == (0, 0, 0, 0)  # fs's fullscreen region restored

    def test_dcomp_available_screens_rounds_fractional_dpi(self, monkeypatch):
        from PyQt6.QtGui import QGuiApplication
        from core.dcomp_grayscale import DCompGrayscaleController

        class FakeGeo:
            def width(self):
                return 1097

            def height(self):
                return 617

        class FakeScreen:
            def geometry(self):
                return FakeGeo()

            def devicePixelRatio(self):
                return 1.75  # 1097 * 1.75 = 1919.75 -> 1920, 617 * 1.75 = 1079.75 -> 1080

            def name(self):
                return r"\\.\DISPLAY1"

        class FakeApp(QGuiApplication):
            pass

        fake_app = FakeApp.__new__(FakeApp)
        monkeypatch.setattr(QGuiApplication, "instance", staticmethod(lambda: fake_app))
        monkeypatch.setattr(FakeApp, "screens", lambda self: [FakeScreen()])

        screens = DCompGrayscaleController.available_screens()
        assert screens == ["all", "0: DISPLAY1 (1920x1080)"]

    def test_mag_grayscale_write_mode_uses_atomic_os_replace(self, tmp_path, monkeypatch):
        import core.mag_grayscale as mg

        ctrl = tmp_path / "mag_filter_mode.txt"
        monkeypatch.setattr(mg, "_CTRL_FILE", str(ctrl))

        replace_calls: list[tuple[str, str]] = []
        real_replace = os.replace

        def spy_replace(src, dst):
            replace_calls.append((str(src), str(dst)))
            return real_replace(src, dst)

        monkeypatch.setattr(mg.os, "replace", spy_replace)

        c = mg.MagFilterController()
        assert c._write_mode(mg.MODE_ENABLED) is True
        assert ctrl.read_text() == "1"
        assert len(replace_calls) == 1
        assert replace_calls[0][1] == str(ctrl)
        assert replace_calls[0][0] != str(ctrl)

    def test_mag_grayscale_stop_signals_named_event_before_terminate(self, tmp_path, monkeypatch):
        import core.mag_grayscale as mg

        ctrl = tmp_path / "mag_filter_mode.txt"
        monkeypatch.setattr(mg, "_CTRL_FILE", str(ctrl))
        c = mg.MagFilterController()

        signaled = []
        monkeypatch.setattr(c, "_signal_stop_event", lambda: signaled.append(True) or True)

        class CleanExitProc:
            def __init__(self):
                self.exited = False
                self.terminated = False

            def poll(self):
                return 0 if self.exited else None

            def wait(self, timeout=None):
                if signaled:
                    self.exited = True
                return 0

            def terminate(self):
                self.terminated = True

        proc = CleanExitProc()
        c._proc = proc
        c._active = True
        c.stop()

        assert signaled == [True]
        assert proc.terminated is False

    def test_windowed_mag_caches_monitor_bounds_between_frames(self, monkeypatch):
        import core.region_grayscale as rg

        enum_calls = 0

        def fake_enum(_u32=None):
            nonlocal enum_calls
            enum_calls += 1
            return [(0, 0, 1920, 1080)]

        monkeypatch.setattr(rg, "enumerate_physical_monitor_rects", fake_enum)

        mag = rg.WindowedMagGrayscale.__new__(rg.WindowedMagGrayscale)
        mag._user32 = None
        mag._target = "all"
        mag._target_index = -1
        mag._region = None
        mag._regions = []
        mag._cond = threading.Condition()

        for _ in range(10):
            assert mag._compute_bounds_list() == [(0, 0, 1920, 1078)]

        assert enum_calls == 1, f"Expected cached monitor bounds (1 call), got {enum_calls}"

    def test_windowed_mag_set_active_checks_ready_event_timeout(self):
        import core.region_grayscale as rg

        mag = rg.WindowedMagGrayscale.__new__(rg.WindowedMagGrayscale)
        mag._user32 = object()
        mag._kernel32 = object()
        mag._mag_dll = object()
        mag._is_active = False
        mag._running = False
        mag._init_ok = True  # Stale True from a previous session!
        mag.last_error = ""
        mag._cond = threading.Condition()
        mag._ready_event = threading.Event()
        mag._worker_thread = None

        release_worker = threading.Event()

        def stalled_worker():
            release_worker.wait(timeout=2.0)

        mag._worker_loop = stalled_worker
        # Speed up timeout for test via custom wait
        orig_wait = mag._ready_event.wait
        mag._ready_event.wait = lambda timeout=None: orig_wait(timeout=0.05)

        try:
            ok = mag.set_active(True)
            assert ok is False, "set_active(True) must fail when _ready_event.wait times out"
            assert mag._running is False
            assert mag.last_error != ""
        finally:
            release_worker.set()
            if mag._worker_thread is not None:
                mag._worker_thread.join(timeout=1.0)

    def test_region_grayscale_set_mode_handles_active_mag_to_dcomp_only_switch(self, monkeypatch):
        import core.region_grayscale as rg

        class FakeDComp:
            def __init__(self, mode="oklch"):
                self._mode = mode
                self.is_available = True
                self.is_active = False
                self.is_healthy = True
                self.last_error = ""
                self.activated_modes: list[str] = []

            def set_target(self, _t):
                pass

            def set_mode(self, mode):
                self._mode = mode

            def set_region(self, _r):
                pass

            def set_regions(self, _rs):
                pass

            def set_active(self, active, mode=None):
                if mode is not None:
                    self._mode = mode
                self.is_active = bool(active)
                if active:
                    self.activated_modes.append(self._mode)
                return True

            def clear_region(self):
                pass

            def close(self):
                pass

        class FakeMag:
            def __init__(self):
                self.is_available = True
                self.is_active = False
                self.is_healthy = True
                self.last_error = ""

            def set_target(self, _t):
                pass

            def set_region(self, _r):
                pass

            def set_regions(self, _rs):
                pass

            def set_active(self, active, mode=None):
                self.is_active = bool(active)
                return True

            def close(self):
                pass

        monkeypatch.setattr(rg, "DCompGrayscaleController", FakeDComp)
        monkeypatch.setattr(rg, "WindowedMagGrayscale", FakeMag)

        # Case A: auto backend currently running Mag -> switch to DComp-only mode promotes to DComp
        ctrl = rg.RegionGrayscaleController(mode="luma", backend="auto")
        ctrl._active_engine = ctrl._mag
        ctrl._mag.is_active = True
        ctrl.set_mode("posterize_5")
        assert ctrl._mag.is_active is False
        assert ctrl._active_engine is ctrl._dcomp
        assert ctrl._dcomp.is_active is True
        assert ctrl._dcomp.activated_modes == ["posterize_5"]

        # Case B: mag-only backend currently running Mag -> switch to DComp-only mode stops Mag + records error
        ctrl_mag = rg.RegionGrayscaleController(mode="luma", backend="mag")
        assert ctrl_mag.set_active(True) is True
        assert ctrl_mag._mag.is_active is True
        ctrl_mag.set_mode("chroma_heatmap")
        assert ctrl_mag._mag.is_active is False
        assert ctrl_mag.is_active is False
        assert "DComp" in ctrl_mag.last_error

    def test_enumerate_physical_monitor_rects_mixed_dpi_fallback(self, monkeypatch):
        from PyQt6.QtCore import QRect, QThread
        from PyQt6.QtGui import QGuiApplication
        import core.region_grayscale as rg

        # Simulate win32api returning no monitors so Qt mixed-DPI fallback runs
        monkeypatch.setitem(
            sys.modules,
            "win32api",
            SimpleNamespace(EnumDisplayMonitors=lambda: []),
        )

        class FakeScreen:
            def __init__(self, x, y, w, h, dpr):
                self._geo = QRect(x, y, w, h)
                self._dpr = dpr

            def geometry(self):
                return self._geo

            def devicePixelRatio(self):
                return self._dpr

        class FakeApp(QGuiApplication):
            pass

        cur_thread = QThread.currentThread()
        fake_app = FakeApp.__new__(FakeApp)
        monkeypatch.setattr(QGuiApplication, "instance", staticmethod(lambda: fake_app))
        monkeypatch.setattr(FakeApp, "thread", lambda self: cur_thread)

        # Case 1: Qt6 Windows physical-origin mixed DPI:
        # Primary 1920x1080 @ 100%, Secondary 3840x2160 @ 150% positioned at x=1920
        monkeypatch.setattr(
            FakeApp,
            "screens",
            lambda self: [
                FakeScreen(0, 0, 1920, 1080, 1.0),
                FakeScreen(1920, 0, 2560, 1440, 1.5),
            ],
        )
        rects1 = rg.enumerate_physical_monitor_rects()
        assert rects1 == [(0, 0, 1920, 1080), (1920, 0, 3840, 2160)]

        # Case 2: Logical-origin mixed DPI:
        # Primary 3840x2160 @ 200% (logical 1920x1080), Secondary 1920x1080 @ 100% at logical x=1920
        monkeypatch.setattr(
            FakeApp,
            "screens",
            lambda self: [
                FakeScreen(0, 0, 1920, 1080, 2.0),
                FakeScreen(1920, 0, 1920, 1080, 1.0),
            ],
        )
        rects2 = rg.enumerate_physical_monitor_rects()
        assert rects2 == [(0, 0, 3840, 2160), (3840, 0, 1920, 1080)]


# ── 5. Native C/C++ safety contracts ────────────────────────────────────────


class TestNativeCCppContracts:
    def test_mag_overlay_cpp_hardening_contract(self):
        src = (ROOT / "mag_overlay" / "main.cpp").read_text(encoding="utf-8")
        assert "INVALID_FILE_SIZE" in src
        assert "FILE_SHARE_DELETE" in src
        assert "ColorinkMagFilterStop_v1" in src
        assert "n <= 0" in src
        assert "GetFileSizeEx" in src or "kMaxLogBytes" in src
        assert "if (ApplyEffect(" in src

    def test_picker_hook_c_atomics_and_no_dead_debt_fields(self):
        src = (ROOT / "core" / "picker_hook.c").read_text(encoding="utf-8")
        assert "InterlockedExchangePointer" in src
        assert "g_left_debt_ms" not in src
        assert "g_right_debt_ms" not in src
        assert "DEBT_STALE_MS" not in src
