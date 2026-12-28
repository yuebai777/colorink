"""Regression tests for global hotkey survival across hibernation, sleep, and lock/unlock.

Covers every root cause identified from first principles:
1. Upstream keyboard/mouse Win32 message-loop crash (NULL LPMSG + inverted GetMessage).
2. Silent kernel WH_KEYBOARD_LL/WH_MOUSE_LL eviction (LowLevelHooksTimeout) recovery
   via atomic in-thread HHOOK reinstallation and dead-thread respawn.
3. Stuck key/modifier state across Winlogon Secure Desktop / lock / sleep, both on
   explicit reset and via real-time GetAsyncKeyState ghost-key pruning.
4. OS power/session resume handling (WM_POWERBROADCAST, PBT_POWERSETTINGCHANGE for
   Modern Standby display-on, WM_WTSSESSION_CHANGE) and QueryUnbiasedInterruptTime
   sleep-gap watchdog.
5. DCompGrayscaleController one-shot device-reset recovery retry on first activation
   after hibernation.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
import time
from types import SimpleNamespace

import pytest

from core import global_hotkeys, win_hotkey_hooks
from core.dcomp_grayscale import DCompGrayscaleController
from ui.window.hotkey_mixin import HotkeyMixin


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only low-level hook tests")
def test_win32_hook_threads_survive_queued_messages_and_rehook(qapp):
    """Queued Win32 thread messages must never crash keyboard/mouse hook threads,
    and recover_hooks() must atomically reinstall fresh OS HHOOK handles."""
    import keyboard
    import mouse as _mouse

    try:
        global_hotkeys.unbind_all()
        global_hotkeys.bind_hotkey("grayscaleFilterKey", "Ctrl+Alt+D")
        global_hotkeys.bind_mouse_hotkey("followMouseKey", "X1")

        assert win_hotkey_hooks._kb_hook._ready.wait(timeout=1.5)
        assert win_hotkey_hooks._mouse_hook._ready.wait(timeout=1.5)

        kb_tid = win_hotkey_hooks._kb_hook.thread_id
        ms_tid = win_hotkey_hooks._mouse_hook.thread_id
        kb_h1 = win_hotkey_hooks._kb_hook.hhook
        ms_h1 = win_hotkey_hooks._mouse_hook.hhook
        assert kb_tid and kb_h1
        assert ms_tid and ms_h1
        assert global_hotkeys.are_hooks_alive() is True

        # Post arbitrary queued messages to both hook threads — previously
        # crashed both threads with OSError: access violation on NULL LPMSG().
        user32 = ctypes.windll.user32
        assert user32.PostThreadMessageW(kb_tid, 0x0400, 0, 0)
        assert user32.PostThreadMessageW(ms_tid, 0x0400, 0, 0)
        time.sleep(0.15)

        assert win_hotkey_hooks._kb_hook.is_alive is True
        assert win_hotkey_hooks._mouse_hook.is_alive is True
        assert keyboard._listener.listening_thread.is_alive() is True
        assert _mouse._listener.listening_thread.is_alive() is True

        # Atomic in-thread rehook (recovers from silent LowLevelHooksTimeout eviction).
        kb_before = win_hotkey_hooks._kb_hook.rehook_count
        ms_before = win_hotkey_hooks._mouse_hook.rehook_count
        assert global_hotkeys.recover_hooks(reason="test_resume", wait=True) is True
        assert win_hotkey_hooks._kb_hook.rehook_count == kb_before + 1
        assert win_hotkey_hooks._mouse_hook.rehook_count == ms_before + 1
        assert win_hotkey_hooks._kb_hook.hhook != 0
        assert win_hotkey_hooks._mouse_hook.hhook != 0

        # If a hook thread exits unexpectedly (not via explicit .stop()),
        # are_hooks_alive() detects it and recover_hooks() respawns it
        # without wiping registered hotkeys.
        kb_thread = win_hotkey_hooks._kb_hook._thread
        assert user32.PostThreadMessageW(win_hotkey_hooks._kb_hook._tid, 0x0012, 0, 0)
        if kb_thread is not None:
            kb_thread.join(timeout=1.5)
        assert win_hotkey_hooks._kb_hook.is_alive is False
        assert global_hotkeys.are_hooks_alive() is False

        assert global_hotkeys.recover_hooks(reason="test_respawn", wait=True) is True
        assert win_hotkey_hooks._kb_hook.is_alive is True
        assert win_hotkey_hooks._kb_hook.hhook != 0
        assert "grayscaleFilterKey" in global_hotkeys._bound_hotkeys
    finally:
        global_hotkeys.unbind_all()
        global_hotkeys.shutdown_hooks()


def test_reset_input_state_heals_stuck_win_key_so_grayscale_hotkey_fires(qapp):
    """A stuck Win key (KEY_UP lost to lock screen / hibernation) blocks all
    hotkeys until reset_input_state() / recover_hooks() clears shadow state."""
    import keyboard
    from keyboard._keyboard_event import KEY_DOWN, KeyboardEvent

    fired = []
    signals = global_hotkeys.get_hotkey_signals()
    signals.triggered.connect(fired.append)
    try:
        global_hotkeys.unbind_all()
        global_hotkeys.bind_hotkey("grayscaleFilterKey", "Ctrl+Alt+D")
        if sys.platform == "win32":
            win_hotkey_hooks._kb_hook._ready.wait(timeout=1.5)

        # Simulate Win key stuck from Win+L / sleep transition (no KEY_UP).
        keyboard._listener.direct_callback(
            KeyboardEvent(KEY_DOWN, scan_code=91, name="left windows")
        )
        assert 91 in keyboard._pressed_events

        # Recovery clears the phantom key without dropping the hotkey binding.
        global_hotkeys.reset_input_state()
        assert keyboard._pressed_events == {}

        # Now Ctrl+Alt+D matches and emits grayscaleFilterKey.
        for sc, name in ((29, "ctrl"), (56, "alt"), (32, "d")):
            keyboard._listener.direct_callback(
                KeyboardEvent(KEY_DOWN, scan_code=sc, name=name)
            )
            time.sleep(0.02)
        time.sleep(0.1)
        qapp.processEvents()

        assert "grayscaleFilterKey" in fired
    finally:
        try:
            signals.triggered.disconnect(fired.append)
        except Exception:
            pass
        global_hotkeys.unbind_all()
        global_hotkeys.shutdown_hooks()


def test_prune_stale_pressed_keys_heals_ghosts_but_keeps_held_and_fresh_keys():
    """Real-time GetAsyncKeyState pruning removes aged ghost keys (UP in OS)
    while preserving genuinely held keys and brand-new chorded keys."""
    import keyboard
    from keyboard._keyboard_event import KEY_DOWN, KeyboardEvent

    try:
        win_hotkey_hooks.reset_input_state()
        now = 1000.0
        with keyboard._pressed_events_lock:
            keyboard._pressed_events[91] = KeyboardEvent(KEY_DOWN, scan_code=91, name="left windows")
            keyboard._pressed_events[29] = KeyboardEvent(KEY_DOWN, scan_code=29, name="ctrl")
            keyboard._pressed_events[56] = KeyboardEvent(KEY_DOWN, scan_code=56, name="alt")
            keyboard._listener.active_modifiers.update({91, 29, 56})
        with win_hotkey_hooks._pressed_key_meta_lock:
            # 91 (LWin): old & physically UP -> must be pruned
            win_hotkey_hooks._pressed_key_meta[91] = (0x5B, now - 5.0)
            # 29 (LCtrl): old & physically DOWN -> must be kept
            win_hotkey_hooks._pressed_key_meta[29] = (0xA2, now - 1.0)
            # 56 (LAlt): fresh (<150ms) even if GetAsyncKeyState reads 0 -> must be kept
            win_hotkey_hooks._pressed_key_meta[56] = (0xA4, now - 0.02)

        def fake_async_state(vk):
            return 0x8000 if vk == 0xA2 else 0

        pruned = win_hotkey_hooks.prune_stale_pressed_keys(
            current_scan_code=32, now=now, get_async_key_state=fake_async_state
        )

        assert pruned == [91]
        assert 91 not in keyboard._pressed_events
        assert 91 not in keyboard._listener.active_modifiers
        assert 29 in keyboard._pressed_events
        assert 56 in keyboard._pressed_events
    finally:
        win_hotkey_hooks.reset_input_state()


def test_classify_win32_power_and_session_messages():
    """All S3/S4 sleep, Modern Standby display-on, and lock/unlock Win32 messages
    classify into the right suspend/resume actions."""
    classify = win_hotkey_hooks.classify_win32_power_session_message

    assert classify(win_hotkey_hooks.WM_POWERBROADCAST, win_hotkey_hooks.PBT_APMSUSPEND) == "suspend"
    assert classify(
        win_hotkey_hooks.WM_POWERBROADCAST, win_hotkey_hooks.PBT_APMRESUMEAUTOMATIC
    ) == "resume:power_automatic"
    assert classify(
        win_hotkey_hooks.WM_POWERBROADCAST, win_hotkey_hooks.PBT_APMRESUMESUSPEND
    ) == "resume:power_resume"
    assert classify(
        win_hotkey_hooks.WM_WTSSESSION_CHANGE, win_hotkey_hooks.WTS_SESSION_LOCK
    ) == "suspend"
    assert classify(
        win_hotkey_hooks.WM_WTSSESSION_CHANGE, win_hotkey_hooks.WTS_SESSION_UNLOCK
    ) == "resume:session_unlock"
    assert classify(
        win_hotkey_hooks.WM_WTSSESSION_CHANGE, win_hotkey_hooks.WTS_CONSOLE_CONNECT
    ) == "resume:session_connect"

    # Build real POWERBROADCAST_SETTING payloads for Modern Standby display state.
    class _DisplaySettingPayload(ctypes.Structure):
        _fields_ = [
            ("PowerSetting", win_hotkey_hooks._GUID),
            ("DataLength", wintypes.DWORD),
            ("Data", ctypes.c_uint32),
        ]

    for guid in (
        win_hotkey_hooks.GUID_CONSOLE_DISPLAY_STATE,
        win_hotkey_hooks.GUID_SESSION_DISPLAY_STATUS,
    ):
        off_payload = _DisplaySettingPayload(guid, 4, 0)
        on_payload = _DisplaySettingPayload(guid, 4, 1)
        dim_payload = _DisplaySettingPayload(guid, 4, 2)

        assert classify(
            win_hotkey_hooks.WM_POWERBROADCAST,
            win_hotkey_hooks.PBT_POWERSETTINGCHANGE,
            ctypes.addressof(off_payload),
        ) == "suspend"
        assert classify(
            win_hotkey_hooks.WM_POWERBROADCAST,
            win_hotkey_hooks.PBT_POWERSETTINGCHANGE,
            ctypes.addressof(on_payload),
        ) == "resume:display_on"
        assert classify(
            win_hotkey_hooks.WM_POWERBROADCAST,
            win_hotkey_hooks.PBT_POWERSETTINGCHANGE,
            ctypes.addressof(dim_payload),
        ) is None


def test_hotkey_watchdog_detects_sleep_gap_and_dead_hook(monkeypatch, qapp):
    """Watchdog detects sleep/hibernation via monotonic-vs-unbiased time gap
    even without WM_POWERBROADCAST, and revives dead hook threads."""
    from PyQt6.QtCore import QObject

    class FakeHost(QObject, HotkeyMixin):
        pass

    host = FakeHost()
    recovered = []
    alive_state = {"alive": True}
    clock = {"mono": 100.0, "unbiased": 100.0}

    monkeypatch.setattr("ui.window.hotkey_mixin.time.monotonic", lambda: clock["mono"])
    monkeypatch.setattr(
        "ui.window.hotkey_mixin.win_hotkey_hooks.query_unbiased_interrupt_seconds",
        lambda: clock["unbiased"],
    )
    monkeypatch.setattr(
        "ui.window.hotkey_mixin.global_hotkeys.recover_hooks",
        lambda *, reason="", wait=False: recovered.append(reason) or True,
    )
    monkeypatch.setattr(
        "ui.window.hotkey_mixin.global_hotkeys.are_hooks_alive",
        lambda: alive_state["alive"],
    )

    host._init_hotkey_recovery()

    # Normal awake tick (both clocks advance 5s) -> no unnecessary rehook churn.
    clock["mono"] += 5.0
    clock["unbiased"] += 5.0
    host._check_hotkey_health()
    assert recovered == []

    # Simulate 60s hibernation: monotonic jumps +65s, unbiased only +5s -> 60s gap.
    clock["mono"] += 65.0
    clock["unbiased"] += 5.0
    host._check_hotkey_health()
    assert len(recovered) == 1
    assert recovered[0].startswith("sleep_gap:")
    assert host._hotkey_resume_settle_timer.isActive() is True

    # Settled follow-up timer triggers a second rehook once wake storm calms.
    host._on_resume_settle_timeout()
    assert recovered[-1].endswith(":settled")

    # Dead hook thread detection on normal awake tick.
    clock["mono"] += 5.0
    clock["unbiased"] += 5.0
    alive_state["alive"] = False
    host._check_hotkey_health()
    assert recovered[-1] == "watchdog_dead_hook"

    host._teardown_hotkey_recovery()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows MSG nativeEvent dispatch")
def test_main_window_native_event_routes_power_and_session_messages(monkeypatch):
    """MainWindow.nativeEvent must route WM_POWERBROADCAST and WM_WTSSESSION_CHANGE
    to HotkeyMixin suspend/resume handlers without consuming the message."""
    from ui.main_window import MainWindow

    events = []
    stub = SimpleNamespace(
        _on_system_suspend_or_lock=lambda: events.append("suspend"),
        _on_system_resume_or_unlock=lambda reason: events.append(f"resume:{reason}"),
    )

    msg = wintypes.MSG()
    msg.message = win_hotkey_hooks.WM_POWERBROADCAST
    msg.wParam = win_hotkey_hooks.PBT_APMSUSPEND
    msg.lParam = 0
    handled, result = MainWindow.nativeEvent(stub, b"windows_generic_MSG", ctypes.addressof(msg))
    assert (handled, result) == (False, 0)

    msg.message = win_hotkey_hooks.WM_POWERBROADCAST
    msg.wParam = win_hotkey_hooks.PBT_APMRESUMEAUTOMATIC
    handled, result = MainWindow.nativeEvent(stub, b"windows_generic_MSG", ctypes.addressof(msg))
    assert (handled, result) == (False, 0)

    msg.message = win_hotkey_hooks.WM_WTSSESSION_CHANGE
    msg.wParam = win_hotkey_hooks.WTS_SESSION_UNLOCK
    handled, result = MainWindow.nativeEvent(stub, b"windows_generic_MSG", ctypes.addressof(msg))
    assert (handled, result) == (False, 0)

    assert events == ["suspend", "resume:power_automatic", "resume:session_unlock"]


def test_dcomp_set_active_recovers_after_post_hibernation_device_reset():
    """If an idle DComp session fails health check on the first activation after
    hibernation (stale D3D11/DXGI device), DCompGrayscaleController tears down,
    re-initializes, and retries once instead of failing and downgrading to Mag."""
    class StaleAfterSleepDLL:
        def __init__(self):
            self.cleanup_calls = 0
            self.init_calls = 0
            self.activate_calls = 0
            self.healthy = False
            self.presents = 0

        def dcomp_filter_cleanup(self):
            self.cleanup_calls += 1

        def dcomp_filter_init(self):
            self.init_calls += 1
            self.healthy = True
            return True

        def dcomp_filter_set_mode(self, mode):
            pass

        def dcomp_filter_set_target(self, target):
            return True

        def dcomp_filter_set_region(self, x, y, w, h):
            return True

        def dcomp_filter_set_active(self, active):
            if active:
                self.activate_calls += 1
                if self.healthy:
                    self.presents += 1
            return True

        def dcomp_filter_is_healthy(self):
            return self.healthy

        def dcomp_filter_is_active(self):
            return self.healthy and self.activate_calls > 0

        def dcomp_filter_get_stats(self, buf):
            buf[4] = self.presents

    dll = StaleAfterSleepDLL()
    c = DCompGrayscaleController(mode="oklch")
    c._dll = dll

    assert c.set_active(True) is True
    assert dll.cleanup_calls == 1
    assert dll.init_calls == 1
    assert dll.activate_calls == 2
