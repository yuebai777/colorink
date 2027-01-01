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

    @staticmethod
    def _make_real_keyboard_pipeline(monkeypatch, *, cursor_pos_ref, own_window_rects):
        """Wire WH_KEYBOARD_LL -> keyboard._listener.direct_callback -> real Queue ->
        keyboard._listener.pre_process_event with deterministic clock & Win32 hit-testing.
        """
        import os
        import queue as _queue
        import keyboard
        from core import global_hotkeys as gh
        from core import win_hotkey_hooks as wh

        assert wh._init_win32_apis() is True
        if not hasattr(keyboard._listener, "nonblocking_hotkeys"):
            keyboard._listener.init()
        gh._ensure_event_context_hook()

        real_queue: _queue.Queue = _queue.Queue()
        monkeypatch.setattr(keyboard._listener, "queue", real_queue)
        monkeypatch.setattr(keyboard._listener, "start_if_necessary", lambda: None)
        monkeypatch.setattr(gh._win_hooks, "ensure_hooks_alive", lambda **kw: True)
        monkeypatch.setattr(wh._user32, "CallNextHookEx", lambda *a: 0)

        def fake_hook_get_cursor_pos(pt_ptr):
            pt = pt_ptr._obj
            pt.x, pt.y = cursor_pos_ref[0]
            return 1

        monkeypatch.setattr(wh._user32, "GetCursorPos", fake_hook_get_cursor_pos)

        wfp_queries: list[tuple[int, int]] = []
        own_pid = os.getpid()

        class _FakeCursorUser32:
            def GetCursorPos(self, pt_ptr):
                pt = pt_ptr._obj
                pt.x, pt.y = cursor_pos_ref[0]
                return 1

            def WindowFromPoint(self, pt):
                pos = (int(pt.x), int(pt.y))
                wfp_queries.append(pos)
                for x1, y1, x2, y2 in own_window_rects:
                    if x1 <= pos[0] < x2 and y1 <= pos[1] < y2:
                        return 0x1001
                return 0x2002

            def GetWindowThreadProcessId(self, hwnd, pid_ptr):
                pid_ptr._obj.value = own_pid if hwnd == 0x1001 else own_pid + 7777
                return 1

        monkeypatch.setattr(gh, "_get_cursor_user32", lambda: _FakeCursorUser32())

        handler = wh._make_keyboard_hook_handler(keyboard._listener.direct_callback)

        def drain_queue() -> list[object]:
            processed = []
            while not real_queue.empty():
                ev = real_queue.get_nowait()
                keyboard._listener.pre_process_event(ev)
                real_queue.task_done()
                processed.append(ev)
            return processed

        return wh, gh, keyboard, handler, real_queue, drain_queue, wfp_queries

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_async_queue_uses_press_time_cursor_pos_not_moved_cursor(self, monkeypatch):
        """Blocker 1: pressing Space outside Colorink then moving cursor into Colorink
        before the keyboard queue drains must NOT fire toggleLabKey; hook thread must
        never call WindowFromPoint."""
        clock = [100.0]
        cursor_pos = [(100, 100)]  # Outside Colorink (CSP canvas)
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, real_queue, drain_queue, wfp_queries = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh, "prune_stale_pressed_keys", lambda *a, **kw: [])

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Space")
            space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0)

            # 1. Press Space while cursor is on CSP canvas (100, 100).
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            assert real_queue.qsize() == 1
            # Low-level hook must NOT invoke WindowFromPoint (only non-blocking GetCursorPos).
            assert wfp_queries == []

            # 2. Cursor sweeps into Colorink (500, 500) BEFORE listener queue consumes event.
            cursor_pos[0] = (500, 500)
            processed = drain_queue()
            assert len(processed) == 1
            assert processed[0]._colorink_cursor_pos == (100, 100)
            assert wfp_queries == [(100, 100)]
            assert emitted == []
            assert gh._get_current_keyboard_event() is None

            # Release Space.
            clock[0] = 100.1
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()

            # 3. Press Space while cursor is INSIDE Colorink (500, 500), then move out before drain.
            clock[0] = 100.2
            cursor_pos[0] = (500, 500)
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            cursor_pos[0] = (100, 100)
            drain_queue()
            assert wfp_queries[-1] == (500, 500)
            assert emitted == ["toggleLabKey"]
            assert gh._get_current_keyboard_event() is None
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    @pytest.mark.parametrize("is_injected", [False, True])
    def test_hover_hotkey_filters_repeats_while_non_hover_preserves_repeats(
        self, monkeypatch, is_injected
    ):
        """Blocker 2: colorUndoKey (F8) keeps OS auto-repeat; toggleLabKey (Space)
        fires once per press (physical & injected), resets on KEY_UP, self-heals >1.25s,
        and held Ctrl repeats do not break Ctrl+Shift+1 chords."""
        clock = [200.0]
        cursor_pos = [(500, 500)]  # Inside Colorink
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(
            wh._user32,
            "GetAsyncKeyState",
            lambda vk: 0x8000 if vk in (0xA2, 0xA0, 0x10) else 0,
        )

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("colorUndoKey", "F8")
            gh.bind_hotkey("toggleLabKey", "Space")
            gh.bind_hotkey("pickKey", "Ctrl+Shift+1")

            flags = wh.LLKHF_INJECTED if is_injected else 0
            f8 = wh._KBDLLHOOKSTRUCT(vk_code=0x77, scan_code=66, flags=flags, time=0, dwExtraInfo=0)
            space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=flags, time=0, dwExtraInfo=0)

            # 1. Non-hover colorUndoKey (F8): 3 consecutive WM_KEYDOWN -> fires all 3 times.
            for t in (200.0, 200.4, 200.45):
                clock[0] = t
                handler(0, wh.WM_KEYDOWN, ctypes.addressof(f8))
                drain_queue()
            clock[0] = 200.5
            handler(0, wh.WM_KEYUP, ctypes.addressof(f8))
            drain_queue()
            assert emitted == ["colorUndoKey", "colorUndoKey", "colorUndoKey"]

            # 2. Hover toggleLabKey (Space): 3 consecutive WM_KEYDOWN -> fires only 1 time.
            emitted.clear()
            for t in (201.0, 201.4, 202.2):
                clock[0] = t
                handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
                drain_queue()
            assert emitted == ["toggleLabKey"]
            if is_injected:
                assert 57 not in wh._pressed_key_meta
            else:
                assert 57 in wh._pressed_key_meta

            # Release & press again -> fires a 2nd time.
            clock[0] = 202.25
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()
            assert (57, is_injected) not in wh._active_down_ts

            clock[0] = 202.30
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            drain_queue()
            assert emitted == ["toggleLabKey", "toggleLabKey"]

            # Orphaned state (lost KEY_UP) self-heals after >1.25s -> fires a 3rd time.
            clock[0] = 202.30 + wh._KEY_REPEAT_MAX_GAP_SEC + 0.05
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            drain_queue()
            assert emitted == ["toggleLabKey", "toggleLabKey", "toggleLabKey"]

            clock[0] += 0.05
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()

            # 3. Held Ctrl auto-repeating during Ctrl+Shift+1 chord still triggers normally.
            emitted.clear()
            ctrl = wh._KBDLLHOOKSTRUCT(vk_code=0xA2, scan_code=29, flags=0, time=0, dwExtraInfo=0)
            shift = wh._KBDLLHOOKSTRUCT(vk_code=0xA0, scan_code=42, flags=0, time=0, dwExtraInfo=0)
            one = wh._KBDLLHOOKSTRUCT(vk_code=0x31, scan_code=2, flags=0, time=0, dwExtraInfo=0)

            clock[0] = 210.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(ctrl))
            drain_queue()
            for t in (210.5, 210.55, 210.6):
                clock[0] = t
                handler(0, wh.WM_KEYDOWN, ctypes.addressof(ctrl))
                drain_queue()
            clock[0] = 210.65
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(shift))
            drain_queue()
            clock[0] = 210.70
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(one))
            drain_queue()
            assert emitted == ["pickKey"]
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_physical_and_injected_key_repeat_states_are_isolated(self, monkeypatch):
        """Suggestion 1: driver-injected Space down+up during a held physical Space
        must not clear physical Space's held state or unmask subsequent repeats."""
        clock = [300.0]
        cursor_pos = [(100, 100)]  # Start outside Colorink
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh, "prune_stale_pressed_keys", lambda *a, **kw: [])

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Space")
            phys_space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0)
            inj_space = wh._KBDLLHOOKSTRUCT(
                vk_code=0x20, scan_code=57, flags=wh.LLKHF_INJECTED, time=0, dwExtraInfo=0
            )

            # 1. Hold physical Space while cursor is outside Colorink.
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(phys_space))
            ev_phys_1 = drain_queue()[0]
            assert ev_phys_1._colorink_is_auto_repeat is False
            assert emitted == []

            # 2. Tablet driver injects synthetic Space down + up while physical Space stays held.
            clock[0] = 300.2
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(inj_space))
            drain_queue()
            clock[0] = 300.25
            handler(0, wh.WM_KEYUP, ctypes.addressof(inj_space))
            drain_queue()

            # Physical Space tracking must remain intact despite injected KEY_UP.
            assert (57, False) in wh._active_down_ts
            assert (57, True) not in wh._active_down_ts
            assert 57 in wh._pressed_key_meta

            # 3. Cursor moves over Colorink, then physical Space OS auto-repeat arrives.
            cursor_pos[0] = (500, 500)
            clock[0] = 300.5
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(phys_space))
            ev_phys_repeat = drain_queue()[0]
            assert ev_phys_repeat._colorink_is_auto_repeat is True
            assert emitted == []
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows cursor hit-testing")
    def test_cursor_over_own_process_boundaries_and_clear_all_hotkeys_survival(self, monkeypatch):
        """Suggestion 2: verify explicit pos (including negative multi-monitor coords),
        fail-closed on GetCursorPos/hwnd/pid==0, fail-open on Win32 exception, own
        main/float/child HWNDs, and context-hook survival across clear_all_hotkeys()."""
        import os
        from ctypes import wintypes
        from core import global_hotkeys as gh

        u32 = gh._get_cursor_user32()
        assert u32 is not ctypes.windll.user32
        assert u32.WindowFromPoint.argtypes == [wintypes.POINT]
        assert u32.WindowFromPoint.restype == wintypes.HWND

        own_pid = os.getpid()
        get_cursor_calls = 0
        wfp_points: list[tuple[int, int]] = []
        get_cursor_ok = [1]
        target_hwnd = [0x1001]
        target_tid = [42]
        target_pid = [own_pid]

        class _FakeUser32:
            def GetCursorPos(self, pt_ptr):
                nonlocal get_cursor_calls
                get_cursor_calls += 1
                if not get_cursor_ok[0]:
                    return 0
                pt = pt_ptr._obj
                pt.x, pt.y = 100, 200
                return 1

            def WindowFromPoint(self, pt):
                wfp_points.append((int(pt.x), int(pt.y)))
                return target_hwnd[0]

            def GetWindowThreadProcessId(self, _hwnd, pid_ptr):
                pid_ptr._obj.value = target_pid[0]
                return target_tid[0]

        monkeypatch.setattr(gh, "_get_cursor_user32", lambda: _FakeUser32())

        # Explicit negative multi-monitor coordinates bypass GetCursorPos and pass exact POINT.
        assert gh._cursor_over_own_process((-1200, -300)) is True
        assert get_cursor_calls == 0
        assert wfp_points[-1] == (-1200, -300)

        # Own-process main window, floating/popup window, and child control HWNDs all return True.
        for own_hwnd in (0x1001, 0x2002, 0x3003):
            target_hwnd[0] = own_hwnd
            target_pid[0] = own_pid
            target_tid[0] = 77
            assert gh._cursor_over_own_process((50, 60)) is True

        # Foreign process -> False.
        target_pid[0] = own_pid + 9999
        assert gh._cursor_over_own_process((50, 60)) is False

        # Fail-closed: pid == 0 or tid == 0 -> False.
        target_pid[0] = 0
        assert gh._cursor_over_own_process((50, 60)) is False
        target_pid[0] = own_pid
        target_tid[0] = 0
        assert gh._cursor_over_own_process((50, 60)) is False

        # Fail-closed: hwnd == 0 -> False.
        target_tid[0] = 42
        target_hwnd[0] = 0
        assert gh._cursor_over_own_process((50, 60)) is False

        # Fail-closed: pos is None and GetCursorPos returns 0 -> False.
        target_hwnd[0] = 0x1001
        get_cursor_ok[0] = 0
        assert gh._cursor_over_own_process(None) is False
        assert get_cursor_calls == 1

        # Fail-open: unexpected ctypes / Win32 exception -> True.
        def _boom():
            raise OSError("simulated Win32 failure")

        monkeypatch.setattr(gh, "_get_cursor_user32", _boom)
        assert gh._cursor_over_own_process((50, 60)) is True

        # Event context hook must survive keyboard.clear_all_hotkeys() + rebind.
        clock = [400.0]
        cursor_pos = [(100, 100)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh, "prune_stale_pressed_keys", lambda *a, **kw: [])

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Space")
            keyboard.clear_all_hotkeys()
            gh._bound_hotkeys.clear()
            gh._bound_hotkey_removers.clear()
            gh.bind_hotkey("toggleLabKey", "Space")

            space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0)
            # Press outside, move inside before drain -> context still captured -> blocked.
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            cursor_pos[0] = (500, 500)
            drain_queue()
            assert emitted == []

            # Repeat while inside -> context still sees _colorink_is_auto_repeat -> blocked.
            clock[0] = 400.4
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            drain_queue()
            assert emitted == []

            # Release & fresh press inside -> fires once.
            clock[0] = 400.45
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()
            clock[0] = 400.5
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            drain_queue()
            assert emitted == ["toggleLabKey"]
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_backlog_canvas_space_hold_then_ctrl_tap_inside_colorink_fires_zero(self, monkeypatch):
        """Backlog scenario 1: holding Space outside Colorink then tapping Ctrl inside
        Colorink while events queue up must trigger toggleLabKey 0 times."""
        clock = [500.0]
        cursor_pos = [(100, 100)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh, "prune_stale_pressed_keys", lambda *a, **kw: [])

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Space")

            space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0)
            ctrl = wh._KBDLLHOOKSTRUCT(vk_code=0xA2, scan_code=29, flags=0, time=0, dwExtraInfo=0)

            # Enqueue Space down on external canvas, then move over Colorink and tap Ctrl
            # before the listener queue drains anything.
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            cursor_pos[0] = (500, 500)
            clock[0] = 500.05
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(ctrl))
            clock[0] = 500.08
            handler(0, wh.WM_KEYUP, ctypes.addressof(ctrl))
            assert real_queue.qsize() == 3

            drain_queue()
            assert emitted == []
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_backlog_ctrl_space_both_queued_before_drain_fires_exactly_once(self, monkeypatch):
        """Backlog scenario 2: Ctrl down + Space down queued before dequeue for
        toggleLabKey='Ctrl+Space' must fire exactly once (never twice)."""
        clock = [510.0]
        cursor_pos = [(500, 500)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh, "prune_stale_pressed_keys", lambda *a, **kw: [])

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Ctrl+Space")

            ctrl = wh._KBDLLHOOKSTRUCT(vk_code=0xA2, scan_code=29, flags=0, time=0, dwExtraInfo=0)
            space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0)

            # Enqueue both Ctrl down and Space down before draining the queue.
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(ctrl))
            clock[0] = 510.02
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            assert real_queue.qsize() == 2

            processed = drain_queue()
            assert processed[0]._colorink_pressed_snapshot == frozenset({"ctrl"})
            assert processed[1]._colorink_pressed_snapshot == frozenset({"ctrl", "space"})
            assert emitted == ["toggleLabKey"]
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_backlog_fast_space_tap_down_and_up_before_drain_fires_exactly_once(self, monkeypatch):
        """Backlog scenario 3: fast Space down + up inside Colorink both processed by
        hook before dequeue (so keyboard._pressed_events is empty) must still fire once."""
        clock = [520.0]
        cursor_pos = [(500, 500)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh, "prune_stale_pressed_keys", lambda *a, **kw: [])

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Space")

            space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0)
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            clock[0] = 520.02
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))

            assert real_queue.qsize() == 2
            assert keyboard._pressed_events == {}

            processed = drain_queue()
            assert processed[0]._colorink_pressed_snapshot == frozenset({"space"})
            assert emitted == ["toggleLabKey"]
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_cursor_pos_capture_failure_sentinel_fails_closed_without_live_fallback(
        self, monkeypatch
    ):
        """Suggestion 1: GetCursorPos failure or exception in WH_KEYBOARD_LL attaches
        CURSOR_POS_FAILED and rejects toggleLabKey without falling back to live cursor,
        while synthetic events without _colorink_cursor_pos still fall back."""
        from keyboard._keyboard_event import KEY_DOWN, KeyboardEvent

        clock = [530.0]
        cursor_pos = [(500, 500)]  # Live cursor IS inside Colorink
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, wfp_queries = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh, "prune_stale_pressed_keys", lambda *a, **kw: [])

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Space")
            space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0)

            # 1. Hook GetCursorPos returns 0 -> CURSOR_POS_FAILED -> fail-closed (no live fallback).
            monkeypatch.setattr(wh._user32, "GetCursorPos", lambda _pt: 0)
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            ev_fail = drain_queue()[0]
            assert ev_fail._colorink_cursor_pos is wh.CURSOR_POS_FAILED
            assert wfp_queries == []
            assert emitted == []

            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()

            # 2. Hook GetCursorPos raises -> CURSOR_POS_FAILED -> fail-closed.
            def _raise_cursor(_pt):
                raise OSError("hook GetCursorPos boom")

            monkeypatch.setattr(wh._user32, "GetCursorPos", _raise_cursor)
            clock[0] = 530.1
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            ev_exc = drain_queue()[0]
            assert ev_exc._colorink_cursor_pos is wh.CURSOR_POS_FAILED
            assert wfp_queries == []
            assert emitted == []

            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()

            # 3. Synthetic KeyboardEvent without _colorink_cursor_pos (None) keeps live fallback.
            synthetic_ev = KeyboardEvent(KEY_DOWN, scan_code=57, name="space")
            keyboard._listener.pre_process_event(synthetic_ev)
            assert wfp_queries == [(500, 500)]
            assert emitted == ["toggleLabKey"]
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_prune_stale_injected_key_cleans_keyboard_pressed_events_safely(self, monkeypatch):
        """Suggestion 2: expired injected keys clean keyboard._pressed_events when no
        physical key with the same scan code is held, and preserve it when held."""
        clock = [540.0]
        cursor_pos = [(100, 100)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        try:
            wh.reset_input_state()
            inj_space = wh._KBDLLHOOKSTRUCT(
                vk_code=0x20, scan_code=57, flags=wh.LLKHF_INJECTED, time=0, dwExtraInfo=0
            )
            phys_space = wh._KBDLLHOOKSTRUCT(
                vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0
            )

            # Case 1: Injected Space down with lost KEY_UP -> pruned from both tables after >1.25s.
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(inj_space))
            drain_queue()
            assert (57, True) in wh._active_down_ts
            assert 57 in keyboard._pressed_events

            pruned = wh.prune_stale_pressed_keys(
                current_scan_code=30,
                now=540.0 + wh._KEY_REPEAT_MAX_GAP_SEC + 0.5,
                get_async_key_state=lambda _vk: 0,
            )
            assert 57 in pruned
            assert (57, True) not in wh._active_down_ts
            assert (57, True) not in wh._active_down_keys
            assert 57 not in keyboard._pressed_events

            # Case 2: Physical Space is also held -> stale injected key pruned from
            # _active_down_ts, but keyboard._pressed_events[57] is preserved.
            wh.reset_input_state()
            clock[0] = 550.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(phys_space))
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(inj_space))
            drain_queue()
            assert (57, False) in wh._active_down_ts
            assert (57, True) in wh._active_down_ts
            assert 57 in keyboard._pressed_events

            pruned_held = wh.prune_stale_pressed_keys(
                current_scan_code=30,
                now=550.0 + wh._KEY_REPEAT_MAX_GAP_SEC + 0.5,
                get_async_key_state=lambda vk: 0x8000 if vk == 0x20 else 0,
            )
            assert 57 not in pruned_held
            assert (57, True) not in wh._active_down_ts
            assert (57, False) in wh._active_down_ts
            assert 57 in keyboard._pressed_events
        finally:
            wh.reset_input_state()

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_rebind_preserves_held_key_repeat_state_while_reset_input_state_clears_it(
        self, monkeypatch
    ):
        """Suggestion 3: unbind_all()/clear_all_hotkeys() + rebind during a held Space
        must not wipe _active_down_ts/_active_down_keys so repeats stay suppressed;
        reset_input_state() (sleep recovery) still clears all held state."""
        clock = [560.0]
        cursor_pos = [(100, 100)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh, "prune_stale_pressed_keys", lambda *a, **kw: [])

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Space")

            space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0)
            # Hold Space outside Colorink.
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            drain_queue()
            assert (57, False) in wh._active_down_ts
            assert (57, False) in wh._active_down_keys
            assert emitted == []

            # Ordinary hotkey clear & rebind while Space is still held.
            gh.unbind_all()
            keyboard.clear_all_hotkeys()
            gh.bind_hotkey("toggleLabKey", "Space")
            assert (57, False) in wh._active_down_ts
            assert (57, False) in wh._active_down_keys

            # Cursor enters Colorink and Space OS auto-repeat arrives -> still suppressed.
            cursor_pos[0] = (500, 500)
            clock[0] = 560.4
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            ev_rep = drain_queue()[0]
            assert ev_rep._colorink_is_auto_repeat is True
            assert emitted == []

            # Sleep/lock recovery resets held state; next Space press inside Colorink fires.
            gh.reset_input_state()
            assert wh._active_down_ts == {}
            assert wh._active_down_keys == {}

            clock[0] = 560.5
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            ev_fresh = drain_queue()[0]
            assert ev_fresh._colorink_is_auto_repeat is False
            assert emitted == ["toggleLabKey"]
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_e2e_dropped_injected_keyup_auto_prunes_on_next_physical_key(self, monkeypatch):
        """3rd-review Blocker 1 E2E: an injected key that drops KEY_UP must be
        automatically pruned by the real hook entry on a subsequent physical key
        press (no manual prune_stale_pressed_keys call), so F8 keeps firing."""
        clock = [600.0]
        cursor_pos = [(100, 100)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh._user32, "GetAsyncKeyState", lambda _vk: 0)

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("colorUndoKey", "F8")

            inj_space = wh._KBDLLHOOKSTRUCT(
                vk_code=0x20, scan_code=57, flags=wh.LLKHF_INJECTED, time=0, dwExtraInfo=0
            )
            f8 = wh._KBDLLHOOKSTRUCT(vk_code=0x77, scan_code=66, flags=0, time=0, dwExtraInfo=0)

            # Injected Space KEY_DOWN with NO KEY_UP (physical _pressed_key_meta stays empty).
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(inj_space))
            drain_queue()
            assert wh._pressed_key_meta == {}
            assert (57, True) in wh._active_down_ts
            assert 57 in keyboard._pressed_events

            # At +2.0s and +3.0s, press physical F8 via real hook entry (no manual prune).
            for t in (602.0, 603.0):
                clock[0] = t
                handler(0, wh.WM_KEYDOWN, ctypes.addressof(f8))
                drain_queue()
                clock[0] = t + 0.05
                handler(0, wh.WM_KEYUP, ctypes.addressof(f8))
                drain_queue()

            assert emitted == ["colorUndoKey", "colorUndoKey"]
            assert (57, True) not in wh._active_down_ts
            assert (57, True) not in wh._active_down_keys
            assert 57 not in wh._active_injected_vk
            assert 57 not in keyboard._pressed_events
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_e2e_held_injected_ctrl_1_5s_plus_physical_shift_space_does_not_misfire(
        self, monkeypatch
    ):
        """3rd-review Blocker 2 E2E: holding an injected Ctrl for 1.5s without repeats
        must NOT be prematurely dropped from snapshot state when physical Shift+Space
        is pressed, and GetAsyncKeyState exceptions must conservatively keep all tables."""
        clock = [700.0]
        cursor_pos = [(500, 500)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])

        os_down_vks = {0xA2, 0x11}
        raise_async = [False]

        def fake_async_state(vk):
            if raise_async[0]:
                raise OSError("simulated GetAsyncKeyState failure")
            return 0x8000 if vk in os_down_vks else 0

        monkeypatch.setattr(wh._user32, "GetAsyncKeyState", fake_async_state)

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Shift+Space")

            inj_ctrl = wh._KBDLLHOOKSTRUCT(
                vk_code=0xA2, scan_code=29, flags=wh.LLKHF_INJECTED, time=0, dwExtraInfo=0
            )
            phys_shift = wh._KBDLLHOOKSTRUCT(
                vk_code=0xA0, scan_code=42, flags=0, time=0, dwExtraInfo=0
            )
            phys_space = wh._KBDLLHOOKSTRUCT(
                vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0
            )

            # t=0.0s: driver injects Ctrl KEY_DOWN (no repeats).
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(inj_ctrl))
            drain_queue()

            # t=1.0s: user holds physical Shift.
            os_down_vks.update({0xA0, 0x10})
            clock[0] = 701.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(phys_shift))
            drain_queue()

            # t=1.5s: user presses physical Space inside Colorink -> Ctrl must stay in snapshot!
            clock[0] = 701.5
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(phys_space))
            ev_space = drain_queue()[0]
            assert ev_space._colorink_pressed_snapshot == frozenset({"ctrl", "shift", "space"})
            assert emitted == []
            assert (29, True) in wh._active_down_ts
            assert (29, True) in wh._active_down_keys
            assert 29 in wh._active_injected_vk
            assert 29 in keyboard._pressed_events

            # Release Space, then verify GetAsyncKeyState exception keeps all 4 tables intact.
            clock[0] = 701.55
            handler(0, wh.WM_KEYUP, ctypes.addressof(phys_space))
            drain_queue()

            raise_async[0] = True
            clock[0] = 702.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(phys_space))
            ev_space_exc = drain_queue()[0]
            assert ev_space_exc._colorink_pressed_snapshot == frozenset({"ctrl", "shift", "space"})
            assert emitted == []
            assert (29, True) in wh._active_down_ts
            assert (29, True) in wh._active_down_keys
            assert 29 in wh._active_injected_vk
            assert 29 in keyboard._pressed_events

            # Restore GetAsyncKeyState, release Space & injected Ctrl -> Shift+Space fires once.
            raise_async[0] = False
            clock[0] = 702.05
            handler(0, wh.WM_KEYUP, ctypes.addressof(phys_space))
            drain_queue()

            os_down_vks.difference_update({0xA2, 0x11})
            clock[0] = 702.1
            handler(0, wh.WM_KEYUP, ctypes.addressof(inj_ctrl))
            drain_queue()

            clock[0] = 702.2
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(phys_space))
            ev_after = drain_queue()[0]
            assert ev_after._colorink_pressed_snapshot == frozenset({"shift", "space"})
            assert emitted == ["toggleLabKey"]
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_e2e_rebind_and_reset_isolate_previously_queued_events(self, monkeypatch):
        """3rd-review Suggestion E2E:
        - 3a: Events queued before hotkey rebind (both hover and non-hover) must not
          trigger the newly bound hotkey; subsequent new presses fire normally.
        - 3b: Events queued before reset_input_state() are dropped on dequeue;
          subsequent new presses still fire on existing bindings because _event_seq
          never resets to 0."""
        clock = [800.0]
        cursor_pos = [(500, 500)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh._user32, "GetAsyncKeyState", lambda _vk: 0)

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            # ── 3a (hover): bound to 'M', Space queued, rebound to 'Space' -> old=0, new=1 ──
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "M")

            space = wh._KBDLLHOOKSTRUCT(vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0)
            f8 = wh._KBDLLHOOKSTRUCT(vk_code=0x77, scan_code=66, flags=0, time=0, dwExtraInfo=0)

            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            clock[0] = 800.02
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            assert real_queue.qsize() == 2

            gh.unbind_all()
            gh.bind_hotkey("toggleLabKey", "Space")
            drain_queue()
            assert emitted == []

            clock[0] = 800.05
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            clock[0] = 800.07
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()
            assert emitted == ["toggleLabKey"]

            # ── 3a (non-hover): bound to 'M', F8 queued, rebound to 'F8' -> old=0, new=1 ──
            emitted.clear()
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("colorUndoKey", "M")

            clock[0] = 801.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(f8))
            assert real_queue.qsize() == 1

            gh.unbind_all()
            gh.bind_hotkey("colorUndoKey", "F8")
            drain_queue()
            assert emitted == []

            clock[0] = 801.05
            handler(0, wh.WM_KEYUP, ctypes.addressof(f8))
            drain_queue()
            clock[0] = 801.10
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(f8))
            drain_queue()
            assert emitted == ["colorUndoKey"]

            # ── 3b (reset): Space & F8 queued before reset_input_state() -> old=0, new=1 ──
            emitted.clear()
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Space")
            gh.bind_hotkey("colorUndoKey", "F8")

            clock[0] = 802.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            clock[0] = 802.01
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            clock[0] = 802.02
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(f8))
            assert real_queue.qsize() == 3

            seq_before_reset = wh.current_event_seq()
            epoch_before_reset = wh.current_reset_epoch()
            gh.reset_input_state()
            assert wh.current_event_seq() == seq_before_reset
            assert wh.current_reset_epoch() == epoch_before_reset + 1

            drain_queue()
            assert emitted == []

            # New presses after reset still trigger existing bindings.
            clock[0] = 802.1
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            clock[0] = 802.12
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()
            clock[0] = 802.15
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(f8))
            drain_queue()
            assert emitted == ["toggleLabKey", "colorUndoKey"]
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_e2e_physical_ctrl_lost_up_after_same_sc_injected_cycle_cleans_snapshot(
        self, monkeypatch
    ):
        """4th-review Issue 1: physical Ctrl held -> same-sc injected Ctrl down+up
        (which removes sc from keyboard._pressed_events) -> physical Ctrl drops KEY_UP
        -> OS reports Ctrl UP -> pressing Space at +2s and +4s must prune stale physical
        Ctrl from _pressed_key_meta so Space does NOT misfire Ctrl+Space."""
        clock = [900.0]
        cursor_pos = [(500, 500)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])

        os_down_vks: set[int] = {0xA2, 0x11}
        monkeypatch.setattr(
            wh._user32,
            "GetAsyncKeyState",
            lambda vk: 0x8000 if vk in os_down_vks else 0,
        )

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("toggleLabKey", "Space")
            gh.bind_hotkey("toggleLabLocalKey", "Ctrl+Space")

            phys_ctrl = wh._KBDLLHOOKSTRUCT(
                vk_code=0xA2, scan_code=29, flags=0, time=0, dwExtraInfo=0
            )
            inj_ctrl = wh._KBDLLHOOKSTRUCT(
                vk_code=0xA2, scan_code=29, flags=wh.LLKHF_INJECTED, time=0, dwExtraInfo=0
            )
            space = wh._KBDLLHOOKSTRUCT(
                vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0
            )

            # 1. Hold physical Ctrl.
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(phys_ctrl))
            drain_queue()
            assert 29 in wh._pressed_key_meta

            # 2. Same-scan-code injected Ctrl down + up removes 29 from keyboard._pressed_events,
            # while physical Ctrl loses its KEY_UP and remains in _pressed_key_meta.
            clock[0] = 900.05
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(inj_ctrl))
            drain_queue()
            clock[0] = 900.08
            handler(0, wh.WM_KEYUP, ctypes.addressof(inj_ctrl))
            drain_queue()
            assert 29 not in keyboard._pressed_events
            assert 29 in wh._pressed_key_meta

            # 3. OS now reports physical Ctrl is UP; press Space at +2s and +4s.
            os_down_vks.clear()
            for t in (902.0, 904.0):
                clock[0] = t
                handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
                ev = drain_queue()[0]
                assert ev._colorink_pressed_snapshot == frozenset({"space"})
                clock[0] = t + 0.05
                handler(0, wh.WM_KEYUP, ctypes.addressof(space))
                drain_queue()

            assert emitted == ["toggleLabKey", "toggleLabKey"]
            assert 29 not in wh._pressed_key_meta
            assert (29, False) not in wh._active_down_ts
            assert (29, False) not in wh._active_down_keys
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_e2e_normal_hotkey_f8_with_backlogged_space_tap_fires_once(self, monkeypatch):
        """4th-review Issue 2: fast Space down+up followed by F8 down all queued before
        dequeue must trigger colorUndoKey (F8) exactly 1 time, never 2 times."""
        clock = [910.0]
        cursor_pos = [(100, 100)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(wh._user32, "GetAsyncKeyState", lambda _vk: 0)

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("colorUndoKey", "F8")

            space = wh._KBDLLHOOKSTRUCT(
                vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0
            )
            f8 = wh._KBDLLHOOKSTRUCT(
                vk_code=0x77, scan_code=66, flags=0, time=0, dwExtraInfo=0
            )

            # Enqueue Space down, Space up, and F8 down before draining the queue.
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            clock[0] = 910.02
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            clock[0] = 910.04
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(f8))
            assert real_queue.qsize() == 3

            drain_queue()
            assert emitted == ["colorUndoKey"]
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_e2e_physical_prune_boundaries_held_exception_and_injected_layer_protection(
        self, monkeypatch
    ):
        """4th-review Issue 1 boundaries:
        - Truly held physical Ctrl (>2s, GetAsyncKeyState=0x8000) is preserved.
        - GetAsyncKeyState exception conservatively preserves physical Ctrl.
        - When stale physical Ctrl is pruned while a live same-sc injected Ctrl exists,
          only the physical layer is removed; injected layer & keyboard._pressed_events
          remain intact."""
        clock = [920.0]
        cursor_pos = [(500, 500)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])

        os_down_vks: set[int] = {0xA2, 0x11}
        raise_async = [False]

        def fake_async_state(vk):
            if raise_async[0]:
                raise OSError("simulated GetAsyncKeyState failure")
            return 0x8000 if vk in os_down_vks else 0

        monkeypatch.setattr(wh._user32, "GetAsyncKeyState", fake_async_state)
        try:
            wh.reset_input_state()
            phys_ctrl = wh._KBDLLHOOKSTRUCT(
                vk_code=0xA2, scan_code=29, flags=0, time=0, dwExtraInfo=0
            )
            inj_ctrl = wh._KBDLLHOOKSTRUCT(
                vk_code=0xA2, scan_code=29, flags=wh.LLKHF_INJECTED, time=0, dwExtraInfo=0
            )
            space = wh._KBDLLHOOKSTRUCT(
                vk_code=0x20, scan_code=57, flags=0, time=0, dwExtraInfo=0
            )

            # 1. Truly held physical Ctrl (>2s) is preserved when Space is pressed.
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(phys_ctrl))
            drain_queue()
            clock[0] = 922.5
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            ev_held = drain_queue()[0]
            assert ev_held._colorink_pressed_snapshot == frozenset({"ctrl", "space"})
            assert 29 in wh._pressed_key_meta
            assert (29, False) in wh._active_down_ts
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()

            # 2. GetAsyncKeyState raising an exception conservatively keeps physical Ctrl.
            os_down_vks.clear()
            raise_async[0] = True
            clock[0] = 925.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            ev_exc = drain_queue()[0]
            assert ev_exc._colorink_pressed_snapshot == frozenset({"ctrl", "space"})
            assert 29 in wh._pressed_key_meta
            assert (29, False) in wh._active_down_ts
            handler(0, wh.WM_KEYUP, ctypes.addressof(space))
            drain_queue()

            # 3. Stale physical Ctrl pruned while a fresh same-sc injected Ctrl is live:
            #    physical layer is removed, injected layer & keyboard._pressed_events stay.
            raise_async[0] = False
            clock[0] = 926.95  # Fresh (<0.15s before Space at 927.0)
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(inj_ctrl))
            drain_queue()

            clock[0] = 927.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(space))
            ev_prot = drain_queue()[0]
            assert ev_prot._colorink_pressed_snapshot == frozenset({"ctrl", "space"})
            assert 29 not in wh._pressed_key_meta
            assert (29, False) not in wh._active_down_ts
            assert (29, False) not in wh._active_down_keys
            assert (29, True) in wh._active_down_ts
            assert (29, True) in wh._active_down_keys
            assert 29 in wh._active_injected_vk
            assert 29 in keyboard._pressed_events
        finally:
            wh.reset_input_state()

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_e2e_normal_hotkey_boundaries_repeats_chords_extra_mods_and_fail_open(
        self, monkeypatch
    ):
        """4th-review Issue 2 boundaries:
        - F8 auto-repeat fires all 3 times through real hook + queue.
        - Normal chord Ctrl+Z fires on Ctrl+Z, does not fire on Ctrl+Shift+Z, and
          F8 does not fire on Ctrl+F8 (exact match consistent with keyboard.add_hotkey).
        - Synthetic events without _colorink_pressed_snapshot fail open.
        - Multi-step or exotic bindings skip snapshot validation safely."""
        from keyboard._keyboard_event import KEY_DOWN, KEY_UP, KeyboardEvent

        clock = [940.0]
        cursor_pos = [(100, 100)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(
            wh._user32,
            "GetAsyncKeyState",
            lambda vk: 0x8000 if vk in (0xA2, 0xA0, 0x10) else 0,
        )

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("colorUndoKey", "F8")
            gh.bind_hotkey("colorRedoKey", "Ctrl+Z")

            f8 = wh._KBDLLHOOKSTRUCT(vk_code=0x77, scan_code=66, flags=0, time=0, dwExtraInfo=0)
            ctrl = wh._KBDLLHOOKSTRUCT(vk_code=0xA2, scan_code=29, flags=0, time=0, dwExtraInfo=0)
            shift = wh._KBDLLHOOKSTRUCT(vk_code=0xA0, scan_code=42, flags=0, time=0, dwExtraInfo=0)
            z_key = wh._KBDLLHOOKSTRUCT(vk_code=0x5A, scan_code=44, flags=0, time=0, dwExtraInfo=0)

            # 1. F8 auto-repeat fires 3 times.
            for t in (940.0, 940.4, 940.45):
                clock[0] = t
                handler(0, wh.WM_KEYDOWN, ctypes.addressof(f8))
                drain_queue()
            clock[0] = 940.5
            handler(0, wh.WM_KEYUP, ctypes.addressof(f8))
            drain_queue()
            assert emitted == ["colorUndoKey", "colorUndoKey", "colorUndoKey"]

            # 2. Ctrl+F8 does NOT fire F8 (even if Ctrl releases before F8 dequeues).
            emitted.clear()
            clock[0] = 941.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(ctrl))
            clock[0] = 941.02
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(f8))
            clock[0] = 941.04
            handler(0, wh.WM_KEYUP, ctypes.addressof(ctrl))
            drain_queue()
            assert emitted == []
            clock[0] = 941.06
            handler(0, wh.WM_KEYUP, ctypes.addressof(f8))
            drain_queue()

            # 3. Ctrl+Z fires colorRedoKey, while Ctrl+Shift+Z does NOT.
            clock[0] = 942.0
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(ctrl))
            drain_queue()
            clock[0] = 942.02
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(z_key))
            drain_queue()
            assert emitted == ["colorRedoKey"]
            clock[0] = 942.04
            handler(0, wh.WM_KEYUP, ctypes.addressof(z_key))
            drain_queue()

            clock[0] = 942.10
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(shift))
            drain_queue()
            clock[0] = 942.12
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(z_key))
            drain_queue()
            assert emitted == ["colorRedoKey"]
            handler(0, wh.WM_KEYUP, ctypes.addressof(z_key))
            handler(0, wh.WM_KEYUP, ctypes.addressof(shift))
            handler(0, wh.WM_KEYUP, ctypes.addressof(ctrl))
            drain_queue()

            # 4. Synthetic event without _colorink_pressed_snapshot fails open.
            emitted.clear()
            syn_f8_down = KeyboardEvent(KEY_DOWN, scan_code=66, name="f8")
            syn_f8_up = KeyboardEvent(KEY_UP, scan_code=66, name="f8")
            keyboard._listener.direct_callback(syn_f8_down)
            drain_queue()
            keyboard._listener.direct_callback(syn_f8_up)
            drain_queue()
            assert emitted == ["colorUndoKey"]

            # 5. Unreliable / special bindings (multi-step sequence & exotic key) skip guard.
            assert gh._parse_reliable_normal_chord("Ctrl+A, B", "ctrl+a, b") is None
            assert gh._parse_reliable_normal_chord("Volume Up", "volume up") is None
            assert gh._parse_reliable_normal_chord(",", ",") == frozenset({","})
            assert gh._parse_reliable_normal_chord("Ctrl+,", "ctrl+,") == frozenset({"ctrl", ","})
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook pipeline")
    def test_e2e_normal_hotkey_plus_minus_symbols_and_keypad_plus_compat(self, monkeypatch):
        """5th-review patch: normal hotkeys bound to +/-/= and aliases must not be
        false-rejected when Shift/main-keyboard produces '_' or '=' in the snapshot."""
        clock = [960.0]
        cursor_pos = [(100, 100)]
        own_rects = [(400, 400, 700, 700)]
        wh, gh, keyboard, handler, _real_queue, drain_queue, _wfp = (
            self._make_real_keyboard_pipeline(
                monkeypatch, cursor_pos_ref=cursor_pos, own_window_rects=own_rects
            )
        )
        monkeypatch.setattr(wh.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(
            wh._user32,
            "GetAsyncKeyState",
            lambda vk: 0x8000 if vk in (0xA0, 0x10) else 0,
        )

        emitted: list[str] = []
        sig = gh.get_hotkey_signals().triggered
        sig.connect(emitted.append)
        saved_bound = dict(gh._bound_hotkeys)
        saved_removers = dict(gh._bound_hotkey_removers)
        saved_hover = dict(gh._bound_hover_hotkeys)
        try:
            left_shift = wh._KBDLLHOOKSTRUCT(
                vk_code=0xA0, scan_code=42, flags=0, time=0, dwExtraInfo=0
            )
            main_minus = wh._KBDLLHOOKSTRUCT(
                vk_code=0xBD, scan_code=12, flags=0, time=0, dwExtraInfo=0
            )
            main_equal_plus = wh._KBDLLHOOKSTRUCT(
                vk_code=0xBB, scan_code=13, flags=0, time=0, dwExtraInfo=0
            )
            keypad_plus = wh._KBDLLHOOKSTRUCT(
                vk_code=0x6B, scan_code=78, flags=0, time=0, dwExtraInfo=0
            )

            # 1. Normal hotkey 'Shift+-': left Shift + main keyboard VK 0xBD (sc 12) -> fires 1x.
            gh.unbind_all()
            wh.reset_input_state()
            gh.bind_hotkey("colorUndoKey", "Shift+-")
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(left_shift))
            drain_queue()
            clock[0] = 960.02
            handler(0, wh.WM_KEYDOWN, ctypes.addressof(main_minus))
            ev_minus = drain_queue()[0]
            assert ev_minus._colorink_canonical_key == "_"
            handler(0, wh.WM_KEYUP, ctypes.addressof(main_minus))
            handler(0, wh.WM_KEYUP, ctypes.addressof(left_shift))
            drain_queue()
            assert emitted == ["colorUndoKey"]

            # 2. Normal hotkeys '+' and 'plus': main keyboard VK 0xBB (sc 13, snap '=') -> 1x each.
            for spec in ("+", "plus"):
                emitted.clear()
                gh.unbind_all()
                wh.reset_input_state()
                gh.bind_hotkey("colorRedoKey", spec)
                clock[0] += 0.1
                handler(0, wh.WM_KEYDOWN, ctypes.addressof(main_equal_plus))
                ev_eq = drain_queue()[0]
                assert ev_eq._colorink_canonical_key == "="
                handler(0, wh.WM_KEYUP, ctypes.addressof(main_equal_plus))
                drain_queue()
                assert emitted == ["colorRedoKey"], f"Expected {spec!r} to trigger once"

            # 3. Control: keypad '+' (VK 0x6B, sc 78) on '+' and 'plus' -> fires 1x each.
            for spec in ("+", "plus"):
                emitted.clear()
                gh.unbind_all()
                wh.reset_input_state()
                gh.bind_hotkey("colorRedoKey", spec)
                clock[0] += 0.1
                handler(0, wh.WM_KEYDOWN, ctypes.addressof(keypad_plus))
                drain_queue()
                handler(0, wh.WM_KEYUP, ctypes.addressof(keypad_plus))
                drain_queue()
                assert emitted == ["colorRedoKey"], f"Expected keypad + on {spec!r} to trigger once"

            # 4. All unreliable symbol/alias bindings bypass snapshot guard (return None).
            for raw in (
                "+",
                "plus",
                "Shift++",
                "Shift + +",
                "Ctrl++",
                "Shift+-",
                "-",
                "minus",
                "=",
                "equal",
            ):
                assert gh._parse_reliable_normal_chord(raw, raw.lower().strip()) is None
        finally:
            try:
                sig.disconnect(emitted.append)
            except Exception:
                pass
            gh.unbind_all()
            wh.reset_input_state()
            keyboard._hotkeys.clear()
            gh._bound_hotkeys.update(saved_bound)
            gh._bound_hotkey_removers.update(saved_removers)
            gh._bound_hover_hotkeys.update(saved_hover)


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
