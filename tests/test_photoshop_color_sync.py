"""Unit tests for PhotoshopSync target selection, liveness fallback, and unified CEP bridge."""

import types
from unittest.mock import MagicMock

from core.photoshop_color_sync import PhotoshopSync
from core.photoshop_instances import (
    SCRIPT_BRIDGE_KIND,
    PhotoshopInstance,
)


def _inst(label="X", pid=1):
    return PhotoshopInstance(
        kind=SCRIPT_BRIDGE_KIND,
        label=label,
        exe_path=r"D:\X\Photoshop.exe",
        pid=pid,
    )


class TestSetVersion:
    def test_set_version_stores_label_and_resets(self):
        ps = PhotoshopSync()
        ps._reset = MagicMock()
        assert ps.set_version("Adobe Photoshop 2020 (同步桥)") is True
        assert ps.current_version == "Adobe Photoshop 2020 (同步桥)"
        ps._reset.assert_called_once()

    def test_set_version_same_value_is_noop(self):
        ps = PhotoshopSync()
        ps._reset = MagicMock()
        # current_version starts as "auto" -> same-value call must be a no-op
        assert ps.set_version("auto") is False
        ps._reset.assert_not_called()

    def test_set_version_empty_falls_back_to_auto(self):
        ps = PhotoshopSync()
        ps.set_version("")
        assert ps.current_version == "auto"


class TestRecheck:
    def test_recheck_forces_detection_then_connects(self):
        ps = PhotoshopSync()
        calls = []

        def _fake_detect(force=False):
            calls.append(force)
            return []

        ps._detect = _fake_detect
        ps.connect = MagicMock(return_value=True)
        assert ps.recheck() is True
        assert calls == [True]
        ps.connect.assert_called_once()


class TestProcessAliveFallback:
    """OpenProcess is denied cross-elevation (elevated PS vs normal
    Colorink); the liveness check must fall back to process enumeration
    instead of reporting the process dead."""

    def test_openprocess_denied_falls_back_to_enumeration(self, monkeypatch):
        import core.photoshop_color_sync as pcs

        ps = PhotoshopSync()
        ps._pid = 1234
        ps.K32 = types.SimpleNamespace(OpenProcess=lambda *a: 0)  # type: ignore[assignment]

        class _Proc:
            def __init__(self, pid):
                self.info = {"pid": pid}

        monkeypatch.setattr(
            pcs.psutil, "process_iter",
            lambda attrs=None: iter([_Proc(1234), _Proc(5678)]),
        )
        assert ps._is_process_alive() is True

    def test_openprocess_denied_and_process_gone(self, monkeypatch):
        import core.photoshop_color_sync as pcs

        ps = PhotoshopSync()
        ps._pid = 9999
        ps.K32 = types.SimpleNamespace(OpenProcess=lambda *a: 0)  # type: ignore[assignment]

        class _Proc:
            def __init__(self, pid):
                self.info = {"pid": pid}

        monkeypatch.setattr(
            pcs.psutil, "process_iter",
            lambda attrs=None: iter([_Proc(1234)]),
        )
        assert ps._is_process_alive() is False


class TestUnifiedBridge:
    """Every Photoshop edition shares ONE sync path: the user-level CEP bridge."""

    def test_connect_routes_instance_to_bridge_without_com_backend(self):
        ps = PhotoshopSync()
        assert not hasattr(ps, "_connect_com")
        inst = _inst("Adobe Photoshop 2024 (同步桥)", pid=42)
        ps._detect = lambda force=False: [inst]
        ps._connect_bridge = MagicMock(return_value=True)
        assert ps.connect() is True
        ps._connect_bridge.assert_called_once_with(inst)
        assert ps._pid == 42

    def test_no_instances_sets_error(self):
        ps = PhotoshopSync()
        ps._detect = lambda force=False: []
        assert ps.connect() is False
        assert "未检测到" in ps.last_error

    def test_drawing_window_methods_delegate_to_bridge(self):
        ps = PhotoshopSync()
        mock_bridge = MagicMock()
        mock_bridge.assume_drawing_active.return_value = True
        ps._bridge = mock_bridge

        ps.note_color_applied(600)
        mock_bridge.note_color_applied.assert_called_once_with(600)

        assert ps.assume_drawing_active() is True
        mock_bridge.assume_drawing_active.assert_called_once()


class _FakeAsyncBridge:
    """In-memory stand-in for PhotoshopScriptBridge with controllable apply lag."""

    def __init__(self, fg=(220, 40, 40), bg=(30, 100, 230)):
        self.fg = fg
        self.bg = bg
        self.pending = None  # (fg, bg) queued until flush()
        self.cmds = []
        self._deployed = True
        self._assume_until = 0.0

    def is_deployed(self):
        return self._deployed

    def is_alive(self, pid):
        return True

    def panel_version(self, pid):
        from core.photoshop_script_bridge import PANEL_VERSION
        return PANEL_VERSION

    def read_state(self, pid):
        return {
            "fg": {"r": self.fg[0], "g": self.fg[1], "b": self.fg[2]},
            "bg": {"r": self.bg[0], "g": self.bg[1], "b": self.bg[2]},
        }

    def send_color(self, token, pid, color_index, r, g, b):
        self.cmds.append(("color", color_index, (r, g, b)))
        if color_index == 0:
            self.pending = ((r, g, b), self.bg)
        else:
            self.pending = (self.fg, (r, g, b))
        return True

    def send_both_colors(self, token, pid, fg_r, fg_g, fg_b, bg_r, bg_g, bg_b):
        self.cmds.append(("both", (fg_r, fg_g, fg_b), (bg_r, bg_g, bg_b)))
        self.pending = ((fg_r, fg_g, fg_b), (bg_r, bg_g, bg_b))
        return True

    def send_swap(self, token, pid):
        self.cmds.append(("swap",))
        self.pending = (self.bg, self.fg)
        return True

    def flush(self):
        if self.pending is not None:
            self.fg, self.bg = self.pending
            self.pending = None

    def touch_client_alive(self):
        pass

    def set_drawing(self, is_drawing):
        pass

    def note_color_applied(self, window_ms=1500):
        import time
        self._assume_until = time.monotonic() + window_ms / 1000.0

    def assume_drawing_active(self):
        import time
        return time.monotonic() < self._assume_until

    def cleanup_runtime_flags(self):
        pass


def _wired_ps(fg=(220, 40, 40), bg=(30, 100, 230)):
    from core.photoshop_instances import SCRIPT_BRIDGE_KIND
    ps = PhotoshopSync()
    bridge = _FakeAsyncBridge(fg=fg, bg=bg)
    ps._pid = 4242
    ps._bridge = bridge
    ps.backend = SCRIPT_BRIDGE_KIND
    ps._is_process_alive = lambda: True
    return ps, bridge


def test_clear_brush_mailbox_and_late_readback(tmp_path):
    from core.photoshop_script_bridge import PANEL_VERSION, PhotoshopScriptBridge
    from core.memory_sync import MemorySyncThread

    ps, _ = _wired_ps()
    bridge = ps._bridge = PhotoshopScriptBridge()
    bridge.dir = str(tmp_path)
    (tmp_path / "panel_version_4242.txt").write_text(str(PANEL_VERSION))
    state = tmp_path / "state_4242.txt"
    state.write_text("10|20|30|40|50|60|0")
    ps.poll_slots()
    thread = MemorySyncThread()
    thread.ps_sync = ps
    thread.set_software_mode("ps")
    thread.write_color(10, 20, 30, transparent=True)
    thread.start()
    try:
        thread.flush_pending_writes(timeout=1)
        cmd = tmp_path / "cmd.txt"
        assert cmd.exists()
        assert cmd.read_text().endswith("|4242|clear")
        assert ps.poll_slots() is None  # same RGB, but CEP has not applied Clear
        state.write_text("10|20|30|40|50|60|1")
        assert ps.poll_slots().colors[0]["transparent"]
        thread.write_color(10, 20, 30)
        thread.flush_pending_writes(timeout=1)
        assert cmd.read_text().endswith("|4242|paint")
        assert ps.poll_slots() is None
        state.write_text("10|20|30|40|50|60|0")
        assert not ps.poll_slots().colors[0]["transparent"]
        thread.write_color(20, 40, 60)
        thread.flush_pending_writes(timeout=1)
        thread.write_color(20, 40, 60, transparent=True)
        thread.flush_pending_writes(timeout=1)
        assert cmd.read_text().endswith("|4242|0|20|40|60|clear")
    finally:
        thread.stop()


def test_clear_brush_dual_seed_and_old_panel(tmp_path):
    from core.photoshop_script_bridge import PANEL_VERSION, PhotoshopScriptBridge

    ps, _ = _wired_ps()
    bridge = ps._bridge = PhotoshopScriptBridge()
    bridge.dir = str(tmp_path)
    assert not ps.set_slot_color(1, 2, 3, transparent=True)
    assert not (tmp_path / "cmd.txt").exists()
    (tmp_path / "panel_version_4242.txt").write_text(str(PANEL_VERSION))
    assert ps.set_both_colors(1, 2, 3, 4, 5, 6, active_slot=1, transparent=True)
    assert (tmp_path / "cmd.txt").read_text().endswith("|both|4|5|6|1|2|3|clear")


def test_connection_tracks_heartbeat_without_redeploying_or_losing_target(tmp_path):
    import os
    import time
    from core.photoshop_script_bridge import PhotoshopScriptBridge, PANEL_VERSION

    ps, _ = _wired_ps()
    bridge = PhotoshopScriptBridge()
    bridge.dir = str(tmp_path)
    ps._bridge = bridge
    (tmp_path / "CSXS").mkdir()
    (tmp_path / "CSXS" / "manifest.xml").touch()
    ps.connect = MagicMock(side_effect=AssertionError("already deployed"))

    def check(connected):
        for snapshot in (ps.status_lite(), ps.status()):
            assert snapshot["connected"] is connected
            assert snapshot["bridgeAlive"] is connected
            assert snapshot["pid"] == 4242
            assert snapshot["panelStale"] is False
            assert bool(snapshot["lastError"]) is not connected
        assert bool(ps.last_error) is not connected

    check(False)
    # Portable hosts can only publish the shared heartbeat.
    beat = tmp_path / "heartbeat.txt"
    (tmp_path / "panel_version.txt").write_text(str(PANEL_VERSION))
    beat.touch()
    check(True)
    old = time.time() - 10
    os.utime(beat, (old, old))
    check(False)
    beat.touch()
    check(True)
    ps._is_process_alive = lambda: False
    assert ps.status_lite()["connected"] is False
    assert ps.status_lite()["bridgeAlive"] is False


class TestPhotoshopSwapSlotCoordinator:
    """Photoshop shares the exact same virtual active-slot UX as SAI2 & PhotoCraft:
    clicking BG paints with BG immediately, and pressing X in PS moves only
    Colorink's active highlight ring without swapping FG/BG swatch positions."""

    def test_click_bg_promotes_bg_to_ps_foreground_and_suppresses_stale_echo(self):
        ps, bridge = _wired_ps(fg=(220, 40, 40), bg=(30, 100, 230))
        first = ps.poll_slots()
        assert first is not None and first.active_slot == 0

        # User clicks BG (slot 1) in Colorink -> atomic both-write puts BG in PS fg
        assert ps.set_slot_color(30, 100, 230, color_index=1, slot_change=True)
        assert ps.active_slot == 1
        assert bridge.cmds[-1] == ("both", (30, 100, 230), (220, 40, 40))

        # Before CEP applies cmd.txt, state.txt STILL shows (Red, Blue) — must be
        # suppressed and NEVER mistaken for an external X-swap back to slot 0!
        assert ps.poll_slots() is None
        assert ps.active_slot == 1

        # Once CEP applies cmd.txt -> target lands, inflight guard clears cleanly
        bridge.flush()
        landed = ps.poll_slots()
        assert landed is not None
        assert landed.active_slot == 1
        assert landed.active_slot_changed is False

        # Editing BG while active writes ONLY PS physical foreground (slot 0)
        assert ps.set_slot_color(40, 200, 80, color_index=1)
        assert bridge.cmds[-1] == ("color", 0, (40, 200, 80))
        bridge.flush()
        ps.poll_slots()

        # User presses X in Photoshop -> physical fg/bg swap, Colorink flips
        # active_slot 1 -> 0 WITHOUT swapping slot 0 / slot 1 swatch colours!
        bridge.fg, bridge.bg = bridge.bg, bridge.fg
        swapped = ps.poll_slots()
        assert swapped is not None
        assert swapped.active_slot_changed is True
        assert swapped.active_slot == 0
        by_idx = {c["index"]: (c["r"], c["g"], c["b"]) for c in swapped.colors}
        assert by_idx[0] == (220, 40, 40)
        assert by_idx[1] == (40, 200, 80)

    def test_same_slot_identical_slot_change_is_noop(self):
        ps, bridge = _wired_ps(fg=(220, 40, 40), bg=(30, 100, 230))
        ps.poll_slots()
        assert ps.set_slot_color(220, 40, 40, color_index=0, slot_change=True)
        assert ps.last_write_was_noop is True
        assert bridge.cmds == []

    def test_set_both_colors_respects_active_slot_and_suppresses_pre_switch_state(self):
        ps, bridge = _wired_ps(fg=(1, 2, 3), bg=(4, 5, 6))
        assert ps.set_both_colors(200, 10, 20, 10, 200, 250, active_slot=1)
        # Active slot 1 (BG) goes into PS physical foreground
        assert bridge.cmds[-1] == ("both", (10, 200, 250), (200, 10, 20))
        assert ps.active_slot == 1
        # Stale pre-switch state (1,2,3)/(4,5,6) is suppressed while in flight
        assert ps.poll_slots() is None
        bridge.flush()
        res = ps.poll_slots()
        assert res is not None and res.active_slot == 1

    def test_memory_sync_thread_ps_x_swap_moves_active_slot_not_swatches(self):
        import time
        from PyQt6.QtWidgets import QApplication
        from core.memory_sync import MemorySyncThread

        app = QApplication.instance() or QApplication([])
        ps, bridge = _wired_ps(fg=(220, 40, 40), bg=(30, 100, 230))
        thread = MemorySyncThread()
        thread.software_mode = "ps"
        thread.ps_sync = ps
        events = []
        thread.signals.color_changed.connect(
            lambda r, g, b, i: events.append(f"color({r},{g},{b},{i})")
        )
        thread.signals.active_slot_changed.connect(
            lambda i: events.append(f"active({i})")
        )
        thread.start()
        try:
            t0 = time.time()
            while time.time() - t0 < 2.0:
                app.processEvents()
                if "color(220,40,40,0)" in events and "color(30,100,230,1)" in events:
                    break
                time.sleep(0.02)
            events.clear()

            # Simulate user pressing X in Photoshop
            bridge.fg, bridge.bg = bridge.bg, bridge.fg
            t0 = time.time()
            while time.time() - t0 < 2.0:
                app.processEvents()
                if "active(1)" in events:
                    break
                time.sleep(0.02)

            assert "active(1)" in events, events
            # Swatches MUST NOT swap positions!
            assert not any(e.startswith("color(") for e in events), events
        finally:
            thread.stop()

