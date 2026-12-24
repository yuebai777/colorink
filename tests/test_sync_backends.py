"""Unit tests for core.sync_backends protocol, adapters, and MemorySyncThread delegation."""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication

from core.memory_sync import MemorySyncThread
from core.sync_backends import (
    BackendCapabilities,
    PollResult,
    WritePayload,
    build_default_backends,
)

_APP: QApplication | None = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _APP = QApplication.instance() or QApplication([])
    return _APP


def test_default_backends_expose_all_six_modes_and_capabilities():
    owner = SimpleNamespace()
    backends = build_default_backends(owner)
    assert set(backends) == {"csp", "sai", "udm", "ps", "photocraft", "companion"}
    for mode, backend in backends.items():
        assert isinstance(backend.capabilities, BackendCapabilities)
        assert backend.capabilities.mode == mode
        assert isinstance(backend.poll_state, type(backend.poll_state))

    assert backends["ps"].capabilities.dual_slot_write is True
    assert backends["photocraft"].capabilities.dual_slot_write is True
    assert backends["sai"].capabilities.dual_slot_write is True
    assert backends["csp"].capabilities.transparent_write is False
    assert backends["companion"].capabilities.hsv_echo_dedup is True


def test_write_payload_from_dict_and_dynamic_stub_swap(qapp):
    payload = WritePayload.from_dict({
        "rgb": (10, 20, 30),
        "transparent": True,
        "slot_change": True,
    })
    assert payload.rgb == (10, 20, 30)
    assert payload.transparent is True
    assert payload.slot_change is True

    calls = []

    class FakePs:
        last_write_was_noop = True

        def set_slot_color(self, r, g, b, color_index=0, transparent=False, slot_change=False):
            calls.append((r, g, b, color_index, transparent, slot_change))
            return True

        def status(self):
            return {"connected": True, "pid": 1234}

        def get_color(self):
            return None

        def get_bg_color(self):
            return None

        def cleanup_runtime_flags(self):
            pass

        def reset_slot_mapping(self, _hint):
            pass

    st = MemorySyncThread()
    st.set_software_mode("ps")
    st.ps_sync = FakePs()  # swapped AFTER construction
    assert st.get_active_pid() == 1234
    st._backends["ps"].write_single(0, payload)
    assert calls == [(10, 20, 30, 0, True, True)]


def test_csp_5_1_unsupported_reason_stays_emitted_without_clearing(qapp):
    class FakeCsp51:
        pm = None
        pid = None
        unsupported_reason = "CSP 5.1 memory sync removed"

        def get_color(self):
            return None

        def status(self):
            return {"connected": False, "unsupported_reason": self.unsupported_reason}

    st = MemorySyncThread()
    st.set_software_mode("csp")
    st.csp_sync = FakeCsp51()

    errors = []
    st.signals.error_changed.connect(lambda mode, text, perm: errors.append((mode, text, perm)))

    st.start()
    try:
        t0 = time.time()
        while time.time() - t0 < 1.0 and not errors:
            qapp.processEvents()
            time.sleep(0.02)
        assert errors == [("csp", "CSP 5.1 memory sync removed", False)]
        # Wait another cycle to confirm error_changed is not immediately cleared back to ""
        time.sleep(0.25)
        qapp.processEvents()
        assert errors == [("csp", "CSP 5.1 memory sync removed", False)]
    finally:
        st.stop()


def test_poll_result_defaults():
    res = PollResult()
    assert res.connected is False
    assert res.colors == []
    assert res.error_text == ""
    assert res.permission_issue is False
    assert res.transparent_updates == []
    assert res.active_slot_changed_to is None
    assert res.clear_write_ts is False
    assert res.companion_reconnect_reason is None


def test_inactive_slot_write_preserves_ps_active_slot_and_foreground(qapp):
    from core.photoshop_color_sync import PhotoshopSync

    calls = []

    class FakeBridge:
        def send_color(self, token, pid, color_index, r, g, b):
            calls.append(("color", pid, color_index, r, g, b))
            return True

        def send_both_colors(self, token, pid, r0, g0, b0, r1, g1, b1):
            calls.append(("both", pid, r0, g0, b0, r1, g1, b1))
            return True

        def send_swap(self, token, pid):
            calls.append(("swap", pid))
            return True

    ps = PhotoshopSync()
    ps._bridge = FakeBridge()
    ps._pid = 4242
    ps._ensure_bridge = lambda: True
    seed = ps.coordinator.seed_palette((255, 0, 0), (0, 0, 255), active_slot=0)
    ps.coordinator.commit_write(seed)

    st = MemorySyncThread()
    st.set_software_mode("ps")
    st.ps_sync = ps
    st._desired_active_slot = 0
    st._last_active_slot = 0

    st.write_color(0, 255, 0, color_index=1, activate=False)
    assert st._desired_active_slot == 0
    assert st._dispatch_pending_write(st._backends["ps"]) is True

    assert calls == [("color", 4242, 1, 0, 255, 0)]
    assert ps.coordinator.active_slot == 0
    assert ps.coordinator._raw_main == (255, 0, 0)
    assert ps.coordinator._raw_sub == (0, 255, 0)
    assert st._desired_active_slot == 0
    assert st._last_active_slot == 0


def test_inactive_slot_write_preserves_sai2_and_photocraft_active_slot(qapp):
    from core.photocraft_color_sync import PhotoCraftSync
    from core.sai2_brush_link import SAI2Sync

    sai = SAI2Sync()
    sai_plans = []
    seed = sai.coordinator.seed_palette((255, 0, 0), (0, 0, 255), active_slot=0)
    sai.coordinator.commit_write(seed)

    def fake_apply(plan, *, main_source=None, sub_source=None):
        sai_plans.append((plan, main_source, sub_source))
        sai.coordinator.commit_write(plan)
        return True

    sai.apply_write_plan = fake_apply
    assert sai.set_slot_color(
        0, 255, 0, color_index=1, picker_source=("rgb", {"r": 0.0, "g": 255.0, "b": 0.0}), activate=False
    ) is True
    assert sai.coordinator.active_slot == 0
    assert sai.coordinator._raw_main == (255, 0, 0)
    assert sai.coordinator._raw_sub == (0, 255, 0)
    plan, main_src, sub_src = sai_plans[0]
    assert plan.write_main is False and plan.write_sub is True and plan.swap_picker is False
    assert main_src is None and sub_src is not None

    pc = PhotoCraftSync()
    pc_rpcs = []
    pc_seed = pc.coordinator.seed_palette((255, 0, 0), (0, 0, 255), active_slot=0)
    pc.coordinator.commit_write(pc_seed)
    pc._rpc = lambda method, params, allow_retry=False: (pc_rpcs.append((method, params)) or (True, {}))
    assert pc.set_color(0, 255, 0, color_index=1, activate=False) is True
    assert pc.coordinator.active_slot == 0
    assert len(pc_rpcs) == 1
    assert pc_rpcs[0][1]["command"] == "tools.setColors"
    assert set(pc_rpcs[0][1]["params"].keys()) == {"background"}

    csp_calls = []

    class FakeCsp:
        def set_color(self, *args, **kwargs):
            csp_calls.append((args, kwargs))
            return True

    st = MemorySyncThread()
    st.set_software_mode("csp")
    st.csp_sync = FakeCsp()
    st.write_color(0, 255, 0, color_index=1, activate=False)
    assert st._dispatch_pending_write(st._backends["csp"]) is True
    assert csp_calls == []


def test_hotkey_inactive_slot_eyedropper_passes_activate_false(qapp):
    from ui.window.hotkey_mixin import HotkeyMixin

    calls = []

    class FakeSyncThread:
        def isRunning(self):
            return True

        def write_color(self, *args, **kwargs):
            calls.append((args, kwargs))

        def flush_pending_writes(self, timeout=0):
            pass

    class Host(HotkeyMixin):
        pass

    host = Host()
    host.sync_thread = FakeSyncThread()
    host.active_slot = "fg"
    host._apply_picked_color_to_inactive_slot(10, 200, 30, "bg")

    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == (10, 200, 30)
    assert kwargs["color_index"] == 1
    assert kwargs["activate"] is False


def test_software_switch_mid_poll_discards_stale_results(qapp):
    import threading
    from PyQt6.QtCore import Qt
    from core.sync_backends.base import BackendCapabilities, BaseSyncBackend

    t = MemorySyncThread()
    entered_poll = threading.Event()
    release_poll = threading.Event()
    ps_polls = []
    emitted_status = []
    emitted_colors = []
    emitted_sessions = []

    class SlowCspBackend(BaseSyncBackend):
        capabilities = BackendCapabilities(mode="csp")
        _client_attr = "csp_sync"

        def poll_state(self):
            entered_poll.set()
            release_poll.wait(2.0)
            return PollResult(connected=True, colors=[{"r": 12, "g": 34, "b": 56, "index": 0}])

    class CountingPsBackend(BaseSyncBackend):
        capabilities = BackendCapabilities(mode="ps")
        _client_attr = "ps_sync"

        def poll_state(self):
            ps_polls.append(1)
            return PollResult(connected=False, colors=[])

    t._backends["csp"] = SlowCspBackend(t)
    t._backends["ps"] = CountingPsBackend(t)
    t.software_mode = "csp"
    t.sync_enabled = True
    t.signals.status_changed.connect(
        lambda m, c: emitted_status.append((m, c)), Qt.ConnectionType.DirectConnection
    )
    t.signals.color_changed.connect(
        lambda r, g, b, idx: emitted_colors.append((r, g, b, idx)), Qt.ConnectionType.DirectConnection
    )
    t.signals.session_event.connect(
        lambda gen, mode, kind, args: emitted_sessions.append((gen, mode, kind, args)),
        Qt.ConnectionType.DirectConnection,
    )

    def runner():
        t.running = True
        t._wake_event.set()
        t.run()

    th = threading.Thread(target=runner)
    th.start()
    try:
        assert entered_poll.wait(1.0)
        t.set_software_mode("ps")
        t.running = False
        release_poll.set()
    finally:
        th.join(2.0)

    assert ps_polls == []
    assert emitted_status == []
    assert emitted_colors == []
    assert emitted_sessions == []
    assert t._last_synced_color == {}


def test_sync_mixin_drops_queued_stale_session_events(qapp):
    from ui.window.sync_mixin import SyncMixin

    delivered = []

    class Host(SyncMixin):
        pass

    host = Host()
    host.sync_thread = SimpleNamespace(sync_generation=3, software_mode="ps")
    host.on_external_color_changed = lambda *a: delivered.append(("color", a))
    host.on_sync_status_changed = lambda *a: delivered.append(("status", a))

    # Stale generation and stale mode must be dropped.
    host._on_sync_session_event(2, "ps", "color_changed", (1, 2, 3, 0))
    host._on_sync_session_event(3, "csp", "status_changed", ("csp", True))
    assert delivered == []

    # Current session event is delivered.
    host._on_sync_session_event(3, "ps", "color_changed", (10, 20, 30, 0))
    host._on_sync_session_event(3, "ps", "status_changed", ("ps", True))
    assert delivered == [("color", (10, 20, 30, 0)), ("status", ("ps", True))]


def test_companion_write_failure_clears_echo_guard_and_reconciles_immediately(qapp):
    from PyQt6.QtCore import Qt

    t = MemorySyncThread()
    t.set_software_mode("companion")
    t.sync_enabled = True
    emitted = []
    t.signals.color_changed.connect(
        lambda r, g, b, idx: emitted.append((r, g, b, idx)), Qt.ConnectionType.DirectConnection
    )
    t._last_synced_color[0] = (255, 0, 0)
    t._last_companion_hsv = (0.0, 100.0, 100.0)

    class FailingCompanion:
        def set_color(self, r, g, b, hsv_u32=None, transparent=False, color_index=0):
            return False

    t.companion_sync = FailingCompanion()
    backend = t._backends["companion"]

    t.write_color(0, 255, 0, color_index=0)
    assert t._dispatch_pending_write(backend) is True
    assert 0 not in t._last_synced_color
    assert t._last_companion_hsv is None

    t.companion_hsv = (0.0, 100.0, 100.0)
    t._process_polled_colors(backend, [{"r": 255, "g": 0, "b": 0, "index": 0}])
    assert emitted == [(255, 0, 0, 0)]
    assert t._last_synced_color[0] == (255, 0, 0)


def test_companion_silent_reject_does_not_poison_hsv_dedup_cache(qapp):
    from PyQt6.QtCore import Qt

    t = MemorySyncThread()
    t.set_software_mode("companion")
    t.sync_enabled = True
    emitted = []
    t.signals.color_changed.connect(
        lambda r, g, b, idx: emitted.append((r, g, b, idx)), Qt.ConnectionType.DirectConnection
    )
    t._last_synced_color[0] = (255, 0, 0)
    t._last_companion_hsv = (0.0, 100.0, 100.0)

    class SilentDropCompanion:
        def set_color(self, r, g, b, hsv_u32=None, transparent=False, color_index=0):
            return True

    t.companion_sync = SilentDropCompanion()
    backend = t._backends["companion"]

    t.write_color(0, 255, 0, color_index=0)
    assert t._dispatch_pending_write(backend) is True
    assert t._last_synced_color[0] == (0, 255, 0)
    assert t._last_companion_hsv == pytest.approx((120.0, 100.0, 100.0), abs=0.5)

    # First stale red readback at dt=0.2s is suppressed, MUST NOT poison _last_companion_hsv.
    t._last_write_ts[0] = time.time() - 0.2
    t.companion_hsv = (0.0, 100.0, 100.0)
    t._process_polled_colors(backend, [{"r": 255, "g": 0, "b": 0, "index": 0}])
    assert emitted == []
    assert t._last_companion_hsv == pytest.approx((120.0, 100.0, 100.0), abs=0.5)

    # After the echo window expires (dt=2.0s), red reconciles cleanly.
    t._last_write_ts[0] = time.time() - 2.0
    t.companion_hsv = (0.0, 100.0, 100.0)
    t._process_polled_colors(backend, [{"r": 255, "g": 0, "b": 0, "index": 0}])
    assert emitted == [(255, 0, 0, 0)]
    assert t._last_synced_color[0] == (255, 0, 0)


def test_companion_disconnect_write_failure_reconnect_reconciles(qapp):
    from PyQt6.QtCore import Qt

    t = MemorySyncThread()
    t.set_software_mode("companion")
    t.sync_enabled = True
    emitted = []
    t.signals.color_changed.connect(
        lambda r, g, b, idx: emitted.append((r, g, b, idx)), Qt.ConnectionType.DirectConnection
    )

    class ReconnectingCompanion:
        def __init__(self):
            self._connected = False

        def set_color(self, r, g, b, hsv_u32=None, transparent=False, color_index=0):
            return False

        def has_session(self):
            return True

        def get_color_hsv(self):
            if not self._connected:
                return None
            return {"r": 255, "g": 0, "b": 0, "h": 0.0, "s": 100.0, "v": 100.0, "index": 0}

        def status_lite(self):
            return {"connected": self._connected}

    comp = ReconnectingCompanion()
    t.companion_sync = comp
    backend = t._backends["companion"]

    # Pick green while disconnected -> write fails -> caches cleared.
    t.write_color(0, 255, 0, color_index=0)
    assert t._dispatch_pending_write(backend) is True
    assert 0 not in t._last_synced_color

    # CSP reconnects still holding red -> first poll reconciles UI to red.
    comp._connected = True
    poll = backend.poll_state()
    assert poll.connected is True
    t._process_polled_colors(backend, poll.colors)
    assert emitted == [(255, 0, 0, 0)]
    assert t._last_synced_color[0] == (255, 0, 0)
