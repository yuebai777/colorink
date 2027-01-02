"""Regression tests for Workstream 3: host app sync backends & polling audit fixes."""

from __future__ import annotations

import ctypes
import json
import os
import select
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6.QtWidgets import QApplication

_APP: QApplication | None = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _APP = QApplication.instance() or QApplication([])
    return _APP


# ---------------------------------------------------------------------------
# 1. CSP Companion TCP framing, buffer cap, EOF, HSV parsing & companion_hsv
# ---------------------------------------------------------------------------


class _FakeSelectSocket:
    """Scripted socket for testing CSPCompanionSync._recv_messages framing & EOF."""

    def __init__(self, chunks: list[bytes | Exception]):
        self._chunks = list(chunks)
        self.closed = False
        self.shutdown_called = False
        self.timeout = None

    def settimeout(self, t):
        self.timeout = t

    def recv(self, _n: int) -> bytes:
        if not self._chunks:
            raise socket.timeout()
        nxt = self._chunks.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def shutdown(self, _how):
        self.shutdown_called = True

    def close(self):
        self.closed = True


def test_companion_recv_preserves_partial_fragment_and_handles_empty_terms(monkeypatch):
    from core.csp_companion_sync import (
        CSPCompanionSync,
        _TERM,
        _build_message,
    )

    msg1 = _build_message("SyncColorCircleUIState", {"HSVColorMainH": 10})
    msg2 = _build_message("SyncColorCircleUIState", {"HSVColorMainH": 20})
    split_at = len(msg2) // 2
    first_chunk = _TERM + _TERM + msg1 + msg2[:split_at]
    second_chunk = msg2[split_at:]

    sock = _FakeSelectSocket([first_chunk, second_chunk])
    monkeypatch.setattr(select, "select", lambda r, w, x, t: ([], [], []))

    c = CSPCompanionSync()
    c._sock = sock
    c._connected = True

    got1 = c._recv_messages(timeout=0.1)
    assert len(got1) == 1
    assert json.loads(got1[0][2])["HSVColorMainH"] == 10
    assert c._recv_buf == msg2[:split_at]

    got2 = c._recv_messages(timeout=0.1)
    assert len(got2) == 1
    assert json.loads(got2[0][2])["HSVColorMainH"] == 20
    assert c._recv_buf == b""


def test_companion_recv_buffer_cap_disconnects_on_overflow(monkeypatch):
    from core import csp_companion_sync as ccs

    max_buf = getattr(ccs, "_MAX_RECV_BUF", 256 * 1024)
    huge = b"X" * (max_buf + 4096)
    sock = _FakeSelectSocket([huge])
    monkeypatch.setattr(select, "select", lambda r, w, x, t: ([], [], []))

    c = ccs.CSPCompanionSync()
    c._sock = sock
    c._connected = True

    assert c._recv_messages(timeout=0.1) == []
    assert c._connected is False
    assert c._sock is None
    assert c._recv_buf == b""
    assert sock.closed is True


def test_companion_recv_drain_loop_eof_disconnects(monkeypatch):
    from core.csp_companion_sync import CSPCompanionSync

    sock = _FakeSelectSocket([b"partial-no-term", b""])
    select_calls = {"n": 0}

    def fake_select(r, w, x, t):
        select_calls["n"] += 1
        return (r, [], []) if select_calls["n"] == 1 else ([], [], [])

    monkeypatch.setattr(select, "select", fake_select)

    c = CSPCompanionSync()
    c._sock = sock
    c._connected = True

    msgs = c._recv_messages(timeout=0.1)
    assert msgs == []
    assert c._connected is False
    assert c._sock is None
    assert sock.closed is True


def test_companion_parse_hsv_metadata_only_returns_none_while_true_black_parses():
    from core.csp_companion_sync import CSPCompanionSync

    c = CSPCompanionSync()
    assert c._parse_hsv_response({"CurrentColorIndex": 1}, 1) is None
    assert c._parse_hsv_response({"ColorSelectionModel": "HSV", "CurrentColorIndex": 1}, 1) is None
    assert c._parse_hsv_response({"IsManipulating": False}, 0) is None

    black = c._parse_hsv_response(
        {"HSVColorMainH": 0, "HSVColorMainS": 0, "HSVColorMainV": 0, "CurrentColorIndex": 0},
        0,
    )
    assert black is not None
    assert (black["r"], black["g"], black["b"]) == (0, 0, 0)


def test_companion_get_color_hsv_updates_dedup_cache_so_rewrite_not_dropped():
    from core.csp_companion_sync import CSPCompanionSync, _MAX_U32, _TYPE_SUCCESS

    c = CSPCompanionSync()
    c._connected = True
    c._last_heartbeat = time.time()
    c._last_local_activity = time.time()
    sent: list[bytes] = []
    c._send_raw = lambda data: sent.append(data)
    c._ensure_heartbeat = lambda force_reset_idle=False: True
    c._recv_messages = lambda timeout=0.5: []

    assert c.set_color(255, 0, 0, color_index=0) is True
    assert len(sent) == 1

    # Simulate external pick to blue (H=240, S=100, V=100) read via get_color_hsv()
    blue_payload = json.dumps({
        "CurrentColorIndex": 0,
        "ColorSelectionModel": "HSV",
        "HSVColorMainH": int(240 / 360 * _MAX_U32),
        "HSVColorMainS": _MAX_U32,
        "HSVColorMainV": _MAX_U32,
        "IsCurrentColorTransparent": False,
    })
    recv_seq = [[], [(_TYPE_SUCCESS, "SyncColorCircleUIState", blue_payload)]]
    c._recv_messages = lambda timeout=0.5: recv_seq.pop(0) if recv_seq else []

    polled = c.get_color_hsv()
    assert polled is not None
    assert (polled["r"], polled["g"], polled["b"]) == (0, 0, 255)

    # Re-writing red (255, 0, 0) without explicit hsv_u32 MUST NOT be dropped
    sent.clear()
    c._recv_messages = lambda timeout=0.5: []
    assert c.set_color(255, 0, 0, color_index=0) is True
    assert len(sent) == 1


def test_companion_save_session_uses_atomic_replace(tmp_path, monkeypatch):
    from core.csp_companion_sync import CSPCompanionSync

    sess_path = str(tmp_path / "csp_companion_session.json")
    monkeypatch.setattr(CSPCompanionSync, "_session_path", staticmethod(lambda: sess_path))

    replace_calls: list[tuple[str, str]] = []
    orig_replace = os.replace

    def spy_replace(src, dst):
        replace_calls.append((str(src), str(dst)))
        return orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)

    c = CSPCompanionSync()
    c._host = "127.0.0.1"
    c._port = 12345
    c._password = "secret"
    c._save_session()

    assert len(replace_calls) == 1
    assert replace_calls[0][1] == sess_path
    assert json.loads(Path(sess_path).read_text(encoding="utf-8"))["port"] == 12345
    assert list(tmp_path.glob("*.tmp")) == []


def test_companion_sock_lock_guards_abort_vs_connect(monkeypatch):
    from core.csp_companion_sync import CSPCompanionSync

    c = CSPCompanionSync()
    assert hasattr(c, "_sock_lock")

    created: list[MagicMock] = []

    class _AbortMidSocket:
        def __init__(self, *_a, **_kw):
            self.closed = False
            created.append(self)
            # Trigger abort right after socket construction, before _sock assignment
            c.abort()

        def settimeout(self, _t):
            pass

        def connect(self, _addr):
            raise AssertionError("connect() must not be called after abort()")

        def shutdown(self, _how):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(socket, "socket", _AbortMidSocket)
    assert c.connect(host="127.0.0.1", port=54321, password="pw") is False
    assert c._sock is None
    assert created and created[0].closed is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only Win32 ctypes check")
def test_companion_scan_qr_from_hwnd_declares_64bit_win32_prototypes():
    from core import csp_companion_sync as ccs

    # Helper/module Win32 libs must expose explicit 64-bit prototypes.
    getter = getattr(ccs, "_get_qr_win32_libs", None)
    assert callable(getter), "Expected _get_qr_win32_libs() with 64-bit GDI/User32 prototypes"
    user32, gdi32 = getter()
    assert user32.GetWindowDC.restype == wintypes.HDC
    assert user32.PrintWindow.restype == wintypes.BOOL
    assert gdi32.CreateCompatibleDC.restype == wintypes.HDC
    assert gdi32.CreateCompatibleBitmap.restype == wintypes.HBITMAP
    assert gdi32.SelectObject.restype == wintypes.HGDIOBJ
    assert gdi32.DeleteObject.restype == wintypes.BOOL
    assert gdi32.DeleteDC.restype == wintypes.BOOL


def test_companion_hsv_paired_with_rgb_prevents_race(qapp):
    from core.memory_sync import MemorySyncThread
    from ui.window.sync_mixin import SyncMixin

    st = MemorySyncThread()
    st.set_software_mode("companion")
    assert hasattr(st, "get_companion_hsv")
    assert hasattr(st, "set_companion_hsv")

    # Sync thread polls black with hue=120, sat=70
    st.set_companion_hsv((120.0, 70.0, 0.0), (0, 0, 0), color_index=0)
    assert st.get_companion_hsv((0, 0, 0), 0) == (120.0, 70.0, 0.0)
    assert st.get_companion_hsv((255, 0, 0), 0) is None

    # Before UI processes (0, 0, 0), sync thread overwrites companion_hsv with red (0, 100, 100)
    st.set_companion_hsv((0.0, 100.0, 100.0), (255, 0, 0), color_index=0)

    projected: list[tuple] = []

    class _DummyState:
        current = None

        def preview(self, space, vals):
            return SimpleNamespace(space=space, vals=vals, rgb=(0, 0, 0), source_space=space)

        def remember_hue_edit(self, color):
            pass

    class _Host(SyncMixin):
        pass

    host = _Host()
    host.sync_thread = st
    host.active_slot = "fg"
    host._fg_transparent = False
    host._bg_transparent = False
    host.color_state = _DummyState()
    host._record_color_history = lambda: None
    host._project_color = lambda color, source="", hsv=None: projected.append((color, source, hsv))

    # Late UI callback for (0, 0, 0) must NOT receive red's (0.0, 100.0, 100.0) HSV!
    host.on_external_color_changed(0, 0, 0, 0)
    assert len(projected) == 1
    assert projected[0][2] is None


# ---------------------------------------------------------------------------
# 2. CSP memory sync dead-handle reconnect, CSP 5.1 short-circuit & theme SQLite
# ---------------------------------------------------------------------------


def test_csp_resolve_space_addresses_drops_dead_handle_after_limit():
    from core.csp_brush_link import CSPSync

    sync = CSPSync()
    sync._RESOLVE_FAIL_LIMIT = 3
    dropped = {"count": 0}
    orig_drop = sync._drop_connection

    def spy_drop():
        dropped["count"] += 1
        orig_drop()

    sync._drop_connection = spy_drop

    class _DeadPm:
        def read_longlong(self, _addr):
            raise OSError("dead handle")

        def close_process(self):
            pass

    sync.pm = _DeadPm()
    sync.module_base = 0x100000
    sync.target = None

    assert sync._resolve_space_addresses() is None
    assert sync._resolve_fail_count == 1
    assert dropped["count"] == 0

    assert sync._resolve_space_addresses() is None
    assert sync._resolve_fail_count == 2
    assert dropped["count"] == 0

    assert sync._resolve_space_addresses() is None
    assert dropped["count"] == 1
    assert sync.pm is None
    assert sync._resolve_fail_count == 0


def test_csp_unsupported_reason_short_circuits_get_and_set_color():
    from core.csp_brush_link import CSPSync

    sync = CSPSync()
    sync.unsupported_reason = "CSP 5.1 removed"
    sync.connect = MagicMock(side_effect=AssertionError("must not call connect() when unsupported"))

    assert sync.get_color() is None
    assert sync.set_color(10, 20, 30) is False
    sync.connect.assert_not_called()


def test_csp_get_color_catches_read_u32_failure_and_counts_failure():
    from core.csp_brush_link import CSPSync

    sync = CSPSync()
    sync.pm = object()
    sync.module_base = 0x1000
    sync.target = 0x2000
    sync._resolve_space_addresses = lambda: {"rgb": (0x2000, 0x2004, 0x2008)}
    sync._read_u32 = MagicMock(side_effect=OSError("process exited"))

    assert sync.get_color() is None
    assert sync.target is None
    assert sync._resolve_fail_count == 1


def test_csp_theme_opens_readonly_catches_query_error_and_uses_reg_context(tmp_path, monkeypatch):
    from core.csp_brush_link import theme

    pref = tmp_path / "CELSYS" / "CLIPStudioPaintVer1_5_0" / "Preference"
    pref.mkdir(parents=True)
    db_path = pref / "Config.sqlite"
    # Create an empty DB without the Interface table so the query fails
    sqlite3.connect(str(db_path)).close()

    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.delenv("USERPROFILE", raising=False)

    connect_calls: list[tuple[tuple, dict]] = []
    orig_connect = sqlite3.connect

    def spy_connect(*args, **kwargs):
        connect_calls.append((args, kwargs))
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(theme.sqlite3, "connect", spy_connect)

    res = theme.get_csp_theme()
    assert connect_calls, "sqlite3.connect should have been called"
    args, kwargs = connect_calls[0]
    assert kwargs.get("uri") is True
    assert "mode=ro" in str(args[0])
    assert res["theme"] == "gray"
    assert "error" in res

    # Verify winreg.OpenKey is used as a context manager (closes key even when QueryValueEx fails)
    exited = {"ok": False}

    class _FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            exited["ok"] = True

    fake_winreg = SimpleNamespace(
        HKEY_CURRENT_USER=1,
        OpenKey=lambda *_a: _FakeKey(),
        QueryValueEx=lambda *_a: (_ for _ in ()).throw(OSError("missing value")),
        CloseKey=lambda *_a: None,
    )
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
    assert theme._resolve_is_dark(0) is True
    assert exited["ok"] is True


# ---------------------------------------------------------------------------
# 3. PhotoCraft restart reset, non-blocking abort, status_lite, swap_slots, rfile
# ---------------------------------------------------------------------------


def test_photocraft_pid_change_resets_coordinator(tmp_path, monkeypatch):
    import core.photocraft_color_sync as pcs

    pc = pcs.PhotoCraftSync()
    pc._pid = 111
    seed = pc.coordinator.seed_palette((10, 20, 30), (40, 50, 60), active_slot=1)
    pc.coordinator.commit_write(seed)
    assert pc.coordinator.active_slot == 1

    fake_sock = MagicMock()
    fake_rfile = MagicMock()
    monkeypatch.setattr(
        pc, "_detect_instances",
        lambda force=False: [pcs.PhotoCraftInstance(pid=222, exe_path="pc.exe", config_dir=str(tmp_path))],
    )
    monkeypatch.setattr(
        pcs, "read_agent_connection",
        lambda _dir: {"pid": 222, "port": 55555, "token": "aa" * 32, "app": "1.0"},
    )
    monkeypatch.setattr(pc, "_open_authenticated_socket", lambda _p, _t: (fake_sock, fake_rfile))

    assert pc.connect() is True
    assert pc.coordinator.active_slot == 0
    assert not hasattr(pc, "_active_slot")
    assert not hasattr(pc, "_cached_raw_fg")
    assert not hasattr(pc, "_cached_raw_bg")


def test_photocraft_abort_is_nonblocking_while_io_lock_held():
    import core.photocraft_color_sync as pcs

    pc = pcs.PhotoCraftSync()
    fake_sock = MagicMock()
    fake_rfile = MagicMock()
    pc._sock = fake_sock
    pc._rfile = fake_rfile

    entered = threading.Event()
    release = threading.Event()

    def hold_io():
        with pc._io_lock:
            entered.set()
            release.wait(timeout=5.0)

    t = threading.Thread(target=hold_io, daemon=True)
    t.start()
    assert entered.wait(timeout=1.0)
    try:
        done = threading.Event()

        def run_abort():
            pc.abort()
            done.set()

        at = threading.Thread(target=run_abort, daemon=True)
        at.start()
        assert done.wait(timeout=0.5), "PhotoCraftSync.abort() blocked on _io_lock!"
        fake_sock.shutdown.assert_called_once()
        fake_sock.close.assert_called_once()
        fake_rfile.close.assert_called_once()
    finally:
        release.set()
        t.join(timeout=1.0)


def test_memory_sync_set_sync_enabled_false_releases_state_lock_before_on_disable(qapp):
    from core.memory_sync import MemorySyncThread

    st = MemorySyncThread()
    lock_free_during_disable = {"ok": False}

    class _ProbeBackend:
        def on_disable(self):
            # Try acquiring _state_lock from a DIFFERENT thread (RLock is reentrant on same thread!)
            res = {"acquired": False}

            def try_lock():
                if st._state_lock.acquire(blocking=False):
                    res["acquired"] = True
                    st._state_lock.release()

            t = threading.Thread(target=try_lock)
            t.start()
            t.join(timeout=1.0)
            lock_free_during_disable["ok"] = res["acquired"]

    st._backends["probe"] = _ProbeBackend()
    st.set_sync_enabled(False)
    assert lock_free_during_disable["ok"] is True


def test_photocraft_open_authenticated_socket_closes_rfile_on_auth_error(monkeypatch):
    import core.photocraft_color_sync as pcs

    closed = {"rfile": False, "sock": False}

    class _FakeRFile:
        def close(self):
            closed["rfile"] = True

    class _FakeSock:
        def settimeout(self, _t):
            pass

        def setsockopt(self, *_a):
            pass

        def connect(self, _addr):
            pass

        def makefile(self, _mode):
            return _FakeRFile()

        def close(self):
            closed["sock"] = True

    monkeypatch.setattr(socket, "socket", lambda *_a, **_kw: _FakeSock())
    pc = pcs.PhotoCraftSync()
    monkeypatch.setattr(pc, "_authenticate", MagicMock(side_effect=PermissionError("bad auth")))

    with pytest.raises(PermissionError):
        pc._open_authenticated_socket(12345, "aa" * 32)

    assert closed["rfile"] is True
    assert closed["sock"] is True


def test_photocraft_swap_slots_flips_active_slot_and_preserves_slot_colors():
    import core.photocraft_color_sync as pcs

    pc = pcs.PhotoCraftSync()
    pc._rpc = lambda _m, _p, allow_retry=False: (True, {})
    assert pc.set_both_colors(10, 20, 30, 200, 150, 100, active_slot=0) is True
    assert pc.coordinator.active_slot == 0
    u0_before = list(pc._cached_slot_units[0])
    u1_before = list(pc._cached_slot_units[1])

    assert pc.swap_slots() is True
    assert pc.coordinator.active_slot == 1
    assert pc._cached_fg == {"r": 10, "g": 20, "b": 30, "index": 0}
    assert pc._cached_bg == {"r": 200, "g": 150, "b": 100, "index": 1}
    assert pc._cached_slot_units[0] == u0_before
    assert pc._cached_slot_units[1] == u1_before
    assert pc.coordinator._raw_main == (200, 150, 100)
    assert pc.coordinator._raw_sub == (10, 20, 30)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only Win32 ctypes check")
def test_photocraft_graceful_close_declares_ctypes_prototypes():
    import core.photocraft_color_sync as pcs

    getter = getattr(pcs, "_get_close_user32", None)
    assert callable(getter), "Expected _get_close_user32() declaring 64-bit Win32 prototypes"
    u32, _proc_type = getter()
    assert u32.EnumWindows.restype == wintypes.BOOL
    assert u32.GetWindowThreadProcessId.restype == wintypes.DWORD
    assert u32.IsWindowVisible.restype == wintypes.BOOL
    assert u32.PostMessageW.restype == wintypes.BOOL


def test_photocraft_status_lite_avoids_process_iter_and_mutation(monkeypatch):
    import core.photocraft_color_sync as pcs

    monkeypatch.setattr(
        pcs,
        "detect_photocraft_instances",
        MagicMock(side_effect=AssertionError("status_lite must not run process_iter on UI thread")),
    )
    monkeypatch.setattr(
        pcs.psutil,
        "process_iter",
        MagicMock(side_effect=AssertionError("status_lite must not run psutil.process_iter")),
    )

    pc = pcs.PhotoCraftSync()
    snap = pc.status_lite()
    assert snap["connected"] is False
    assert snap["bridgeState"] == "not_running"
    assert pc._pid is None


# ---------------------------------------------------------------------------
# 4. Photoshop atomic swap_and_set, ExtendScript quoting, throttles & status_lite
# ---------------------------------------------------------------------------


def test_photoshop_swap_and_set_atomic_command_and_apply_write_plan(tmp_path):
    from core.photoshop_color_sync import PhotoshopSync
    from core.photoshop_script_bridge import CMD_FILENAME, PhotoshopScriptBridge
    from core.swap_slot_coordinator import SwapWritePlan

    bridge = PhotoshopScriptBridge()
    bridge.dir = str(tmp_path)
    assert hasattr(bridge, "send_swap_and_color")
    assert bridge.send_swap_and_color("tok-9", 4242, 11, 22, 33) is True
    assert (tmp_path / CMD_FILENAME).read_text(encoding="ascii") == "tok-9|4242|swap_and_set|11|22|33"

    ps = PhotoshopSync()
    ps._pid = 4242
    ps._bridge = bridge
    ps._ensure_bridge = lambda: True

    calls: list[str] = []
    orig_swap_and_color = bridge.send_swap_and_color

    def spy_swap_and_color(tok, pid, r, g, b):
        calls.append(f"swap_and_set:{r},{g},{b}")
        return orig_swap_and_color(tok, pid, r, g, b)

    bridge.send_swap_and_color = spy_swap_and_color
    bridge.send_swap = MagicMock(side_effect=AssertionError("must use atomic send_swap_and_color"))
    bridge.send_color = MagicMock(side_effect=AssertionError("must not clobber swap with send_color"))

    plan = SwapWritePlan(
        target_active_slot=1,
        main_rgb=(12, 34, 56),
        sub_rgb=None,
        main_transparent=False,
        sub_transparent=False,
        write_main=True,
        write_sub=False,
        swap_picker=True,
    )
    assert ps._apply_write_plan(plan) is True
    assert calls == ["swap_and_set:12,34,56"]


def test_photoshop_panel_swap_and_set_apostrophe_path_and_same_mtime_token():
    from core.photoshop_script_bridge import _INDEX_TEMPLATE

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required to exercise CEP panel JS")

    script = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const html = require("node:fs").readFileSync(0, "utf8");
const panelCode = html.split("<script>")[1].split("</script>")[0];

function runScenario(useNodeFs) {
    const dir = "C:/Users/O'Brien/AppData/Roaming/ColorinkBridge";
    const files = new Map();
    let now = 1700000000000, timer, interval;
    class Clock extends Date {
        constructor() { super(now); }
        static now() { return now; }
    }
    const fixedMtime = new Clock();
    function put(name, data, keepMtime = false) {
        const mod = keepMtime ? fixedMtime : new Clock();
        files.set(name, { data, modified: mod, mtimeMs: mod.getTime() });
    }
    class File {
        constructor(path) {
            assert.ok(path.startsWith(dir + "/"), "unexpected path: " + path);
            this.name = path.slice(dir.length + 1);
        }
        get exists() { return files.has(this.name); }
        get modified() { return files.get(this.name).modified; }
        remove() { files.delete(this.name); }
        open() {}
        close() {}
        read() { return files.get(this.name).data; }
        write(data) { put(this.name, data); }
    }
    const app = {
        documents: [],
        foregroundColor: { rgb: { red: 100, green: 110, blue: 120 } },
        backgroundColor: { rgb: { red: 10, green: 20, blue: 30 } },
    };
    const host = vm.createContext({ Date: Clock, File, app, $: { pid: 7 } });
    const nodeFs = {
        existsSync(p) { return files.has(p.slice(dir.length + 1)); },
        statSync(p) {
            const f = files.get(p.slice(dir.length + 1));
            return { mtimeMs: f.mtimeMs, mtime: f.modified };
        },
        readFileSync(p) { return files.get(p.slice(dir.length + 1)).data; },
        writeFileSync(p, data) { put(p.slice(dir.length + 1), String(data)); },
        unlinkSync(p) { files.delete(p.slice(dir.length + 1)); },
    };
    const cepFs = {
        readFile(p) {
            const name = p.slice(dir.length + 1);
            return files.has(name) ? { err: 0, data: files.get(name).data } : { err: 3 };
        },
        stat(p) {
            const name = p.slice(dir.length + 1);
            return files.has(name) ? { err: 0, data: { mtime: files.get(name).mtimeMs } } : { err: 3 };
        },
    };
    const adobe = {
        getSystemPath: () => dir,
        getHostEnvironment: () => ({ appPid: 7 }),
        evalScript(s, cb) { cb(vm.runInContext(s, host)); },
        dispatchEvent() {},
    };
    vm.runInNewContext(panelCode, {
        Date: Clock,
        require: useNodeFs ? (() => nodeFs) : (() => { throw new Error("no node"); }),
        window: { __adobe_cep__: adobe, cep: useNodeFs ? undefined : { fs: cepFs } },
        setInterval(fn, ms) { timer = fn; interval = ms; },
    });
    now += 3000;
    put("client_alive.txt", String(now));
    // 1. Atomic swap_and_set: old FG (100,110,120) must move to BG, new FG becomes (5,6,7)
    put("cmd.txt", "t1|7|swap_and_set|5|6|7", true);
    now += interval;
    timer();
    assert.equal(files.get("state_7.txt")?.data, "5|6|7|100|110|120|0", "swap_and_set failed (nodeFs=" + useNodeFs + ")");

    // 2. Same mtimeMs, new token: must still detect & apply!
    put("cmd.txt", "t2|7|0|88|77|66", true);
    now += interval;
    timer();
    assert.equal(files.get("state_7.txt")?.data, "88|77|66|100|110|120|0", "same-mtime token change missed (nodeFs=" + useNodeFs + ")");
}
runScenario(true);
runScenario(false);
"""
    proc = subprocess.run(
        [node, "-e", script],
        input=_INDEX_TEMPLATE,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_photoshop_bridge_throttles_client_alive_and_drawing_writes(tmp_path, monkeypatch):
    import core.photoshop_script_bridge as psb

    fake_now = {"t": 100.0}
    monkeypatch.setattr(psb.time, "monotonic", lambda: fake_now["t"])

    bridge = psb.PhotoshopScriptBridge()
    bridge.dir = str(tmp_path)

    writes: list[str] = []
    orig_replace = os.replace

    def spy_replace(src, dst):
        writes.append(os.path.basename(str(dst)))
        return orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)

    # Rapid client_alive calls within 1.0s should only write once
    for _ in range(5):
        bridge.touch_client_alive()
        fake_now["t"] += 0.1
    assert writes.count(psb.CLIENT_ALIVE_FILENAME) == 1

    # Advancing past 1.0s interval triggers a refresh write
    fake_now["t"] += 1.0
    bridge.touch_client_alive()
    assert writes.count(psb.CLIENT_ALIVE_FILENAME) == 2

    # Rapid set_drawing(True) writes atomically once until near TTL
    writes.clear()
    for _ in range(5):
        bridge.set_drawing(True)
        fake_now["t"] += 0.05
    assert writes.count(psb.DRAWING_FILENAME) == 1

    # Advancing near TTL (>=0.7s) refreshes drawing.txt
    fake_now["t"] += 0.8
    bridge.set_drawing(True)
    assert writes.count(psb.DRAWING_FILENAME) == 2

    # Transition to False removes file once; repeated False does nothing
    bridge.set_drawing(False)
    assert not (tmp_path / psb.DRAWING_FILENAME).exists()
    remove_spy = MagicMock(side_effect=AssertionError("redundant os.remove on unchanged False"))
    monkeypatch.setattr(os, "remove", remove_spy)
    bridge.set_drawing(False)


def test_photoshop_status_lite_avoids_psutil_process_iter_on_openprocess_denied(tmp_path, monkeypatch):
    import core.photoshop_color_sync as pcs
    from core.photoshop_instances import SCRIPT_BRIDGE_KIND
    from core.photoshop_script_bridge import PANEL_VERSION, PhotoshopScriptBridge

    bridge = PhotoshopScriptBridge()
    bridge.dir = str(tmp_path)
    (tmp_path / "CSXS").mkdir()
    (tmp_path / "CSXS" / "manifest.xml").touch()
    (tmp_path / "heartbeat_4242.txt").write_text(str(int(time.time() * 1000)))
    (tmp_path / "panel_version_4242.txt").write_text(str(PANEL_VERSION))

    ps = pcs.PhotoshopSync()
    ps._pid = 4242
    ps._bridge = bridge
    ps.backend = SCRIPT_BRIDGE_KIND
    ps.K32 = SimpleNamespace(OpenProcess=lambda *a: 0, CloseHandle=lambda *a: 1)

    # First sync-thread status() check populates cached liveness via process_iter
    monkeypatch.setattr(
        pcs.psutil,
        "process_iter",
        lambda attrs=None: iter([SimpleNamespace(info={"pid": 4242})]),
    )
    assert ps.status()["connected"] is True

    # Now UI-thread status_lite() must NOT call psutil.process_iter!
    monkeypatch.setattr(
        pcs.psutil,
        "process_iter",
        MagicMock(side_effect=AssertionError("status_lite must not run psutil.process_iter")),
    )
    lite = ps.status_lite()
    assert lite["connected"] is True
    assert lite["pid"] == 4242


# ---------------------------------------------------------------------------
# 5. Polling storms, 64-bit GDI ctypes, SAI2/UDM safety & UI-thread blocking
# ---------------------------------------------------------------------------


def test_udm_poll_state_cooldown_prevents_connect_storm(qapp):
    from core.memory_sync import MemorySyncThread
    from core.udm_brush_link import UDMSync

    st = MemorySyncThread()
    st.set_software_mode("udm")
    udm = UDMSync()
    connect_calls = {"n": 0}

    def fake_connect():
        connect_calls["n"] += 1
        return False

    udm.connect = fake_connect
    st.udm_sync = udm
    backend = st._backends["udm"]

    for _ in range(5):
        res = backend.poll_state()
        assert res.connected is False

    assert connect_calls["n"] == 1


def test_sai2_poll_state_cooldown_prevents_aob_scan_storm(qapp):
    from core.memory_sync import MemorySyncThread
    from core.sai2_brush_link import SAI2Sync

    st = MemorySyncThread()
    st.set_software_mode("sai")
    sai = SAI2Sync()
    connect_calls = {"n": 0}

    def fake_connect():
        connect_calls["n"] += 1
        sai.last_error = "no_signature"
        return False

    sai._connect = fake_connect
    st.sai2_sync = sai
    backend = st._backends["sai"]

    for _ in range(5):
        res = backend.poll_state()
        assert res.connected is False

    assert connect_calls["n"] == 1


def test_csp_memory_poll_state_cooldown_prevents_connect_storm(qapp):
    from core.csp_brush_link import CSPSync
    from core.memory_sync import MemorySyncThread

    st = MemorySyncThread()
    st.set_software_mode("csp")
    csp = CSPSync()
    connect_calls = {"n": 0}

    def fake_connect():
        connect_calls["n"] += 1
        return False

    csp.connect = fake_connect
    st.csp_sync = csp
    backend = st._backends["csp"]

    for _ in range(5):
        res = backend.poll_state()
        assert res.connected is False

    assert connect_calls["n"] == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only Win32 ctypes check")
def test_sai2_ui_refresh_declares_64bit_gdi_prototypes_and_updates_dirty_previous():
    from core.sai2_ui_refresh import SAIUiRefresher, Win32Backend

    wb = Win32Backend()
    assert wb._user32.GetDC.restype == wintypes.HDC
    assert wb._user32.ReleaseDC.argtypes == (wintypes.HWND, wintypes.HDC)
    assert wb._gdi32.CreateCompatibleDC.restype == wintypes.HDC
    assert wb._gdi32.CreateCompatibleBitmap.restype == wintypes.HBITMAP
    assert wb._gdi32.SelectObject.restype == wintypes.HGDIOBJ
    assert wb._gdi32.DeleteObject.restype == wintypes.BOOL
    assert wb._gdi32.DeleteDC.restype == wintypes.BOOL

    now = {"t": 10.0}
    refresher = SAIUiRefresher(backend=MagicMock(), min_interval=0.5, clock=lambda: now["t"])
    refresher._last_refresh = 10.0
    now["t"] = 10.1  # within min_interval -> coalesced
    assert refresher.refresh(1234, (10, 20, 30), previous=(99, 88, 77)) is False
    assert refresher._dirty_rgb == (10, 20, 30)
    assert refresher._dirty_previous == (99, 88, 77)


def test_sai2_ui_sync_rechecks_slider_magic_before_cached_write(monkeypatch):
    from core import sai2_brush_link
    from core import sai2_ui_sync as ui

    obj_addr = 0x5000000
    val_addr = obj_addr + 0x8C
    track_hwnd = 0x1111
    panel = {
        "structural": True,
        "tracks": {"h": track_hwnd},
        "readouts": {},
        "slider_value_addrs": {"h": (track_hwnd, val_addr)},
    }
    writes: list[tuple[int, bytes]] = []

    monkeypatch.setattr(ui._user32, "IsWindow", lambda h: h == track_hwnd)
    monkeypatch.setattr(ui._user32, "IsWindowVisible", lambda _h: True)
    monkeypatch.setattr(ui._user32, "InvalidateRect", lambda *a: 1)
    # Corrupted magic at obj_addr (freed/reallocated object)
    monkeypatch.setattr(sai2_brush_link, "_read_memory", lambda _h, addr, size: b"\x00" * size)
    monkeypatch.setattr(ui, "_resolve_slider_value_addr", lambda *_a: None)
    monkeypatch.setattr(
        sai2_brush_link, "_write_memory", lambda _h, addr, data: writes.append((addr, data)) or True
    )

    fake = SimpleNamespace(_handle=0x1234)
    fields = ui.fields_for("hsv", (133, 82, 0))
    ui.SAI2UiSync._sync_sliders_and_readouts(fake, panel, "hsv", (133, 82, 0), fields, keep_hue=False)

    assert writes == []
    assert "h" not in panel["slider_value_addrs"]


def test_sai2_ui_sync_poll_native_color_enforces_observe_cooldown():
    from core import sai2_ui_sync as ui

    s = ui.SAI2UiSync("auto")
    s.observe_interval = 2.0
    observe_calls = {"n": 0}

    def fake_observe(_sync, *, external_rgb=None):
        observe_calls["n"] += 1
        s._resolved = "hsv"
        return "hsv"

    s.observe = fake_observe
    s._read_fields = lambda _sync: (0.9, 0.9, 0.0)  # bright red
    s._read_panel_mode = lambda _sync: None

    fake = SimpleNamespace(_pid=1234)
    # Slot is pure blue -> mismatch against bright red on every poll
    for _ in range(5):
        assert s.poll_native_color(fake, (0, 0, 255)) == (None, False)

    assert observe_calls["n"] == 1


def test_sai2_brush_link_handles_closed_plausibility_and_status_lite(monkeypatch):
    from core import sai2_brush_link as sl

    # 1. _find_process closes snapshot even if Process32First raises
    closed_handles: list[int] = []
    fake_k32 = SimpleNamespace(
        CreateToolhelp32Snapshot=lambda *_a: 0xBEEF,
        Process32First=MagicMock(side_effect=RuntimeError("boom")),
        Module32First=MagicMock(side_effect=RuntimeError("boom")),
        CloseHandle=lambda h: closed_handles.append(h),
    )
    monkeypatch.setattr(sl, "_kernel32", fake_k32)
    with pytest.raises(RuntimeError):
        sl._find_process("sai2.exe")
    assert closed_handles == [0xBEEF]

    closed_handles.clear()
    with pytest.raises(RuntimeError):
        sl._get_module_info(1234, "sai2.exe")
    assert closed_handles == [0xBEEF]

    # 2. KNOWN_OFFSETS plausibility rejects machine code & zeroed .bss, accepts valid BGRA
    sync = sl.SAI2Sync("auto")
    monkeypatch.setattr(sl, "_scan_pattern_masked", lambda *_a: None)
    monkeypatch.setattr(sl, "_scan_universal_fallbacks", lambda *_a: None)
    base = 0x140000000
    off_addr = base + sl.KNOWN_OFFSETS["default"]

    # Machine code bytes (alpha byte = 0x24) -> rejected
    monkeypatch.setattr(
        sl, "_read_memory",
        lambda _h, addr, sz: b"\x48\x89\x5C\x24\x08\x57\x48\x83"[:sz] if addr == off_addr else None,
    )
    assert sync._resolve_color_address(0x1, base, 0x600000) is None

    # All-zero 8-byte .bss -> rejected
    monkeypatch.setattr(
        sl, "_read_memory",
        lambda _h, addr, sz: b"\x00\x00\x00\x00\x00\x00\x00\x00"[:sz] if addr == off_addr else None,
    )
    assert sync._resolve_color_address(0x1, base, 0x600000) is None

    # Valid opaque BGRA main + sub -> accepted
    monkeypatch.setattr(
        sl, "_read_memory",
        lambda _h, addr, sz: b"\x10\x20\x30\xff\x40\x50\x60\xff"[:sz] if addr == off_addr else None,
    )
    resolved = sync._resolve_color_address(0x1, base, 0x600000)
    assert resolved == (off_addr, "offset:default")

    # 3. status_lite() exists, is lock-safe, and never triggers _connect()
    assert hasattr(sync, "status_lite")
    sync._connect = MagicMock(side_effect=AssertionError("status_lite must never call _connect()"))
    lite = sync.status_lite()
    assert lite["connected"] is False
    assert "reason" in lite


def test_udm_brush_link_error_wrapping_and_enumwindows_prototype():
    from core import udm_brush_link as udl

    if sys.platform == "win32":
        assert udl._user32.EnumWindows.restype == wintypes.BOOL
        assert udl._user32.EnumWindows.argtypes is not None

    udm = udl.UDMSync()
    udm.pm = object()
    udm.module_base = 0x1000
    udm.target = 0x2000
    udm._resolve_space_addresses = lambda: {"rgb": (0x2000, 0x2004, 0x2008)}
    udm._read_u32 = MagicMock(side_effect=OSError("read failed"))
    assert udm.get_color() is None
    assert udm._resolve_fail_count == 1

    udm.target = 0x2000
    udm._write_u32 = MagicMock(side_effect=OSError("write failed"))
    assert udm.set_color(10, 20, 30, transparent=True) is False


def test_backends_on_stop_cleanup_and_record_brush_clear_guard(qapp):
    from core.memory_sync import MemorySyncThread

    st = MemorySyncThread()

    # PhotoshopBackend.on_stop() cleans runtime flags AND resets/closes proc handle
    ps_calls: list[str] = []
    st.ps_sync = SimpleNamespace(
        cleanup_runtime_flags=lambda: ps_calls.append("cleanup"),
        _reset=lambda: ps_calls.append("reset"),
    )
    st._backends["ps"].on_stop()
    assert ps_calls == ["cleanup", "reset"]

    # Sai2Backend.on_stop() closes handle via _reset_cache(close_handle=True)
    sai_calls: list[bool] = []
    st.sai2_sync = SimpleNamespace(
        _reset_cache=lambda close_handle=True: sai_calls.append(close_handle),
    )
    st._backends["sai"].on_stop()
    assert sai_calls == [True]

    # UdmBackend.on_stop() drops connection handle
    udm_calls: list[str] = []
    st.udm_sync = SimpleNamespace(_drop_connection=lambda: udm_calls.append("drop"))
    st._backends["udm"].on_stop()
    assert udm_calls == ["drop"]

    # _record_brush_clear must NOT clobber _last_read_transparent[index] when ok=False
    st.set_software_mode("ps")
    st._last_read_transparent[0] = True
    st._record_brush_clear(0, enabled=False, ok=False)
    assert st._last_read_transparent[0] is True


def test_sync_mixin_restart_photocraft_off_ui_thread_and_relaunch_as_admin(qapp, monkeypatch):
    from core import photocraft_color_sync as pcs
    from ui.window.sync_mixin import SyncMixin

    class _Host(SyncMixin):
        pass

    host = _Host()
    worker_tid: list[int] = []
    done = threading.Event()
    main_tid = threading.get_ident()

    monkeypatch.setattr(
        pcs, "detect_photocraft_instances",
        lambda: [pcs.PhotoCraftInstance(pid=999, exe_path="", config_dir="")],
    )

    def fake_close(_pid, timeout=8.0):
        worker_tid.append(threading.get_ident())
        done.set()
        return "closed"

    monkeypatch.setattr(pcs, "graceful_close_photocraft", fake_close)
    pc = SimpleNamespace(enable_bridge=lambda: (True, "ok"))

    host._restart_photocraft_fallback(pc)
    assert done.wait(timeout=2.0), "_restart_photocraft_fallback did not execute graceful_close_photocraft"
    assert worker_tid and worker_tid[0] != main_tid, "graceful_close_photocraft ran on UI main thread!"

    # Test _relaunch_as_admin: list2cmdline, ShellExecuteW prototypes, sync_thread.stop() before exit
    events: list[tuple] = []
    fake_shell_calls: list[tuple] = []

    class _FakeShellFn:
        argtypes = None
        restype = None

        def __call__(self, *args):
            fake_shell_calls.append(args)
            return 42

    fake_shell_fn = _FakeShellFn()
    fake_shell32 = SimpleNamespace(ShellExecuteW=fake_shell_fn)

    host.sync_thread = SimpleNamespace(stop=lambda: events.append(("stop",)))
    monkeypatch.setattr(sys, "argv", ["app.py", "--flag", 'val with "quotes" and space'])
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **kw: fake_shell32 if name == "shell32" else ctypes.WinDLL(name, **kw))
    monkeypatch.setattr(os, "_exit", lambda code: events.append(("exit", code)))

    host._relaunch_as_admin()

    assert fake_shell_fn.argtypes is not None
    assert fake_shell_fn.restype is not None
    assert len(fake_shell_calls) == 1
    expected_args = subprocess.list2cmdline(["app.py", "--flag", 'val with "quotes" and space'])
    assert fake_shell_calls[0][3] == expected_args
    assert events == [("stop",), ("exit", 0)]
