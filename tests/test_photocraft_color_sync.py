"""Comprehensive tests for PhotoCraft image editor integration.

Covers:
- photocraft-control-v1 HMAC-SHA256 challenge-response handshake (and refusal
  on bad server proof without leaking the bearer token)
- Loopback TCP RPCs: tools.setColors (fg/bg/atomic dual), tools.swapColors,
  ui.inspect (fg/bg + popup menus + theme), ui.focus, float RGB precision
- Discovery: PHOTOCRAFT_CONFIG_DIR, portable markers, standard %APPDATA%,
  agent-connection.json, AI-MCP feature flag, surgical config.toml edits
- Foreground detection, CLI exclusion, auto-sync resolution, StylusFocusGuard
- MemorySyncThread integration: echo suppression, atomic dual write, X-swap
- SettingsSidebar PhotoCraft bridge banner & diagnostics report (token-free)
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import threading
import time
from typing import Any

import pytest

from core import diagnostics, i18n
from core import photocraft_color_sync as pcs
from core.foreground import (
    StylusFocusGuard,
    identify_drawing_app,
    resolve_auto_sync_mode,
)
from core.memory_sync import MemorySyncThread


# ── Mock PhotoCraft TCP control server ──────────────────────────────────


class _MockPhotoCraftServer:
    """In-process loopback TCP server speaking ``photocraft-control-v1``."""

    def __init__(
        self,
        token: str,
        *,
        bad_server_proof: bool = False,
        support_ui_set: bool = True,
    ) -> None:
        self.token = token.lower()
        self.bad_server_proof = bad_server_proof
        self.support_ui_set = support_ui_set
        self.fg = [0.2, 0.4, 0.6, 1.0]
        self.bg = [1.0, 1.0, 1.0, 1.0]
        self.color_panel_bg: bool = False
        self.ui_set_calls: list[dict[str, Any]] = []
        self.brush_picker: Any = None
        self.tool = None  # older builds omit brush state
        self.clear = False
        self.mode = "Multiply"
        self.canvas_menu: Any = None
        self.theme_dark = True
        self.theme = "craft.artcraft"
        self.requests: list[dict[str, Any]] = []
        self.raw_frames: list[str] = []
        self.focus_calls = 0

        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(4)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _accept_loop(self) -> None:
        self._srv.settimeout(0.1)
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._serve_client, args=(conn,), daemon=True)
            t.start()

    def _serve_client(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(2.0)
            rfile = conn.makefile("rb")
            authenticated = False
            challenge: tuple[str, str] | None = None
            while not self._stop.is_set():
                try:
                    raw = rfile.readline()
                except OSError:
                    break
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").strip()
                self.raw_frames.append(text)
                req = json.loads(text)
                req_id = req.get("id")
                method = req.get("method")
                params = req.get("params") or {}

                if not authenticated:
                    if method == "auth.challenge":
                        cn = str(params.get("clientNonce", ""))
                        sn = secrets.token_hex(32)
                        challenge = (cn, sn)
                        if self.bad_server_proof:
                            sp = "0" * 64
                        else:
                            sp = pcs.compute_handshake_proof(self.token, "server", cn, sn)
                        self._send(conn, {"id": req_id, "ok": True, "result": {"serverNonce": sn, "serverProof": sp}})
                    elif method == "auth" and challenge is not None:
                        cn, sn = challenge
                        expected = pcs.compute_handshake_proof(self.token, "client", cn, sn)
                        if params.get("proof") == expected:
                            authenticated = True
                            self._send(conn, {"id": req_id, "ok": True, "result": {"authenticated": True}})
                        else:
                            self._send(conn, {"id": req_id, "ok": False, "error": "authentication required"})
                            break
                    else:
                        self._send(conn, {"id": req_id, "ok": False, "error": "authentication required"})
                        break
                    continue

                self.requests.append(req)
                if method == "ui.inspect":
                    self._send(conn, {
                        "id": req_id,
                        "ok": True,
                        "result": {
                            "session": {
                                "active": 0,
                                "documents": [],
                                "foreground": list(self.fg),
                                "background": list(self.bg),
                            },
                            "brushPicker": self.brush_picker,
                            **({"document": {"activeLayer": 2}, "tool": self.tool,
                                "toolOptions": {"brush_clear": self.clear}}
                               if self.tool is not None else {}),
                            "brushModeMenu": None,
                            "layerMenu": None,
                            "canvasToolMenu": self.canvas_menu,
                            "themeDark": self.theme_dark,
                            "theme": self.theme,
                        },
                    })
                elif method == "ui.key" and params.get("shift") and params.get("alt"):
                    self.clear = params["key"] == "R"
                    if params["key"] == "N":
                        self.mode = "Normal"
                    self._send(conn, {"id": req_id, "ok": True, "result": None})
                elif method == "engine.execute":
                    cmd = params.get("command")
                    cparams = params.get("params") or {}
                    if cmd == "tools.setColors":
                        if "foreground" in cparams and isinstance(cparams["foreground"], list):
                            c = cparams["foreground"]
                            self.fg = [float(c[0]), float(c[1]), float(c[2]), 1.0]
                        if "background" in cparams and isinstance(cparams["background"], list):
                            c = cparams["background"]
                            self.bg = [float(c[0]), float(c[1]), float(c[2]), 1.0]
                        self._send(conn, {"id": req_id, "ok": True, "result": None})
                    elif cmd in ("brush.get", "tools.setBrush"):
                        self.mode = cparams.get("mode", self.mode)
                        self._send(conn, {"id": req_id, "ok": True, "result": {
                            "mode": self.mode, "behind": False,
                        }})
                    elif cmd == "tools.swapColors":
                        self.fg, self.bg = self.bg, self.fg
                        self._send(conn, {"id": req_id, "ok": True, "result": None})
                    else:
                        self._send(conn, {"id": req_id, "ok": False, "error": f"unknown command {cmd}"})
                elif method == "ui.set" and self.support_ui_set:
                    self.ui_set_calls.append(dict(params))
                    cp = params.get("colorPanel")
                    if isinstance(cp, dict) and isinstance(cp.get("background"), bool):
                        self.color_panel_bg = cp["background"]
                    self._send(conn, {"id": req_id, "ok": True, "result": None})
                elif method == "ui.focus":
                    self.focus_calls += 1
                    self._send(conn, {"id": req_id, "ok": True, "result": None})
                else:
                    self._send(conn, {"id": req_id, "ok": False, "error": f"unknown method {method}"})

    @staticmethod
    def _send(conn: socket.socket, obj: dict[str, Any]) -> None:
        conn.sendall((json.dumps(obj) + "\n").encode("utf-8"))


def _write_live_connection(tmp_path, port: int, token: str, pid: int | None = None) -> str:
    cfg_dir = tmp_path / "Photocraft"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    tok_path = cfg_dir / pcs.TOKEN_FILE
    tok_path.write_text(token + "\n", encoding="utf-8")
    conn_path = cfg_dir / pcs.CONNECTION_FILE
    conn_path.write_text(
        json.dumps({
            "version": 1,
            "pid": pid or os.getpid(),
            "port": port,
            "tokenFile": str(tok_path),
            "app": "0.24.3 (test)",
        }),
        encoding="utf-8",
    )
    return str(cfg_dir)


# ── Protocol & Handshake tests ──────────────────────────────────────────


class TestPhotoCraftProtocol:
    def test_clear_brush_keeps_colors_and_restores_mode(self, tmp_path, monkeypatch, qapp):
        srv = _MockPhotoCraftServer(secrets.token_hex(32))
        srv.tool = "Brush"
        srv.fg[0] = 0.2001
        thread = MemorySyncThread()
        pc = thread.photocraft_sync
        cfg = _write_live_connection(tmp_path, srv.port, srv.token)
        monkeypatch.setattr(pc, "_detect_instances", lambda: [
            pcs.PhotoCraftInstance(pid=os.getpid(), exe_path="photocraft.exe", config_dir=cfg)])
        thread.set_software_mode("photocraft")
        before = (list(srv.fg), list(srv.bg))
        try:
            thread.write_color(51, 102, 153, transparent=True)
            thread.start()
            thread.flush_pending_writes(timeout=1)
            assert srv.clear
            assert (srv.fg, srv.bg) == before
            assert pc.poll_colors(force=True)[0]["transparent"]
            thread.write_color(51, 102, 153)
            thread.flush_pending_writes(timeout=1)
            assert not srv.clear
            assert (srv.fg, srv.bg) == before  # no rounding on an off/on cycle
            thread.write_color(51, 102, 153, transparent=True)
            thread.flush_pending_writes(timeout=1)
            assert srv.clear
            thread.write_color(10, 20, 30)
            thread.flush_pending_writes(timeout=1)
            assert not srv.clear
            assert srv.mode == "Multiply"
            assert srv.fg[0] == pytest.approx(10 / 255)
            srv.tool = "Move"
            assert not pc.set_color(10, 20, 30, transparent=True)
            assert not srv.clear
        finally:
            thread.stop()
            srv.close()

    def test_challenge_handshake_and_color_roundtrip(self, tmp_path, monkeypatch):
        token = secrets.token_hex(32)
        srv = _MockPhotoCraftServer(token)
        try:
            cfg_dir = _write_live_connection(tmp_path, srv.port, token)
            monkeypatch.setattr(
                pcs,
                "detect_photocraft_instances",
                lambda: [pcs.PhotoCraftInstance(pid=os.getpid(), exe_path="photocraft.exe", config_dir=cfg_dir)],
            )
            client = pcs.PhotoCraftSync()
            monkeypatch.setattr(client, "_is_pid_alive", lambda _pid: True)
            assert client.connect() is True
            assert client.is_connected is True
            assert client.bridge_state == "connected"

            # Secret token must never appear in plaintext on the wire
            assert all(token not in frame for frame in srv.raw_frames)
            # Secret token must never leak in status_lite / dump
            lite = client.status_lite()
            assert token not in json.dumps(lite)
            assert lite["connected"] is True
            assert lite["port"] == srv.port

            # Poll initial colors
            polled = client.poll_colors(force=True)
            assert polled is not None
            fg, bg = polled
            assert fg == {"r": 51, "g": 102, "b": 153, "index": 0}
            assert bg == {"r": 255, "g": 255, "b": 255, "index": 1}

            # Single-slot fg write with float precision passthrough
            assert client.set_color(
                128, 64, 32, color_index=0,
                source_space="rgb", source_values={"r": 127.75, "g": 64.25, "b": 32.0},
            )
            assert abs(srv.fg[0] - (127.75 / 255.0)) < 1e-5
            assert abs(srv.fg[1] - (64.25 / 255.0)) < 1e-5

            # Atomic dual write updates fg and bg in one command
            req_count_before = len(srv.requests)
            assert client.set_both_colors(10, 20, 30, 200, 150, 100)
            assert len(srv.requests) == req_count_before + 1
            assert abs(srv.fg[0] - 10 / 255.0) < 1e-5
            assert abs(srv.bg[2] - 100 / 255.0) < 1e-5

            # Swap slots
            assert client.swap_slots()
            assert abs(srv.fg[0] - 200 / 255.0) < 1e-5
            assert abs(srv.bg[0] - 10 / 255.0) < 1e-5

            # Popup menu & theme metadata captured from ui.inspect
            srv.brush_picker = {"pos": [100, 200]}
            srv.theme_dark = False
            client.poll_colors(force=True)
            assert client.is_popup_menu_open is True
            assert client.theme_dark is False

            # ui.focus helper
            assert client.focus_window() is True
            assert srv.focus_calls == 1

            client.abort()
            assert client.is_connected is False
        finally:
            srv.close()

    def test_bad_server_proof_refused_without_sending_auth(self, tmp_path, monkeypatch):
        token = secrets.token_hex(32)
        srv = _MockPhotoCraftServer(token, bad_server_proof=True)
        try:
            cfg_dir = _write_live_connection(tmp_path, srv.port, token)
            monkeypatch.setattr(
                pcs,
                "detect_photocraft_instances",
                lambda: [pcs.PhotoCraftInstance(pid=os.getpid(), exe_path="photocraft.exe", config_dir=cfg_dir)],
            )
            client = pcs.PhotoCraftSync()
            assert client.connect() is False
            assert client.is_connected is False
            assert client.bridge_state == "connect_failed"
            # Only auth.challenge was sent; client never sent auth or token
            assert len(srv.raw_frames) == 1
            assert '"auth.challenge"' in srv.raw_frames[0]
            assert token not in srv.raw_frames[0]
        finally:
            srv.close()

    def test_active_slot_foreground_mapping_and_external_x_swap(self, tmp_path, monkeypatch):
        token = "ef" * 32
        srv = _MockPhotoCraftServer(token)
        # Initial PhotoCraft: fg=(51, 102, 153), bg=(255, 255, 255)
        cfg_dir = _write_live_connection(tmp_path, srv.port, token)
        pc = pcs.PhotoCraftSync()
        monkeypatch.setattr(
            pc,
            "_detect_instances",
            lambda force=False: [
                pcs.PhotoCraftInstance(pid=os.getpid(), exe_path="", config_dir=cfg_dir)
            ],
        )
        try:
            assert pc.connect()
            polled = pc.poll_colors(force=True)
            assert polled == (
                {"r": 51, "g": 102, "b": 153, "index": 0},
                {"r": 255, "g": 255, "b": 255, "index": 1},
            )
            assert pc.active_slot == 0

            # 1) Clicking BG slot (index=1) in Colorink promotes BG (white) into
            #    PhotoCraft's foreground (active brush color!) and parks FG in background.
            assert pc.set_color(255, 255, 255, color_index=1, force_slot_sync=True)
            assert pc.active_slot == 1
            assert pcs.float_rgba_to_rgb8(srv.fg) == (255, 255, 255)
            assert pcs.float_rgba_to_rgb8(srv.bg) == (51, 102, 153)
            # Color Panel stays on foreground (which now holds Colorink's active BG slot!)
            assert srv.color_panel_bg is False

            # Polling back maps PhotoCraft foreground -> Colorink slot 1, background -> slot 0
            # so Colorink's two swatches stay completely stable.
            assert pc.poll_colors(force=True) == (
                {"r": 51, "g": 102, "b": 153, "index": 0},
                {"r": 255, "g": 255, "b": 255, "index": 1},
            )
            assert pc.active_slot == 1

            # 2) Picking a new colour (Blue) while BG slot is active writes straight to
            #    PhotoCraft's foreground (brush immediately paints Blue) without touching FG slot.
            ui_set_count_before = len(srv.ui_set_calls)
            assert pc.set_color(40, 120, 220, color_index=1)
            assert pcs.float_rgba_to_rgb8(srv.fg) == (40, 120, 220)
            assert pcs.float_rgba_to_rgb8(srv.bg) == (51, 102, 153)
            assert len(srv.ui_set_calls) == ui_set_count_before

            # 3) Switching back to FG slot (index=0) moves FG back to PhotoCraft foreground
            #    and parks the newly edited Blue BG in PhotoCraft background.
            assert pc.set_color(51, 102, 153, color_index=0, force_slot_sync=True)
            assert pc.active_slot == 0
            assert pcs.float_rgba_to_rgb8(srv.fg) == (51, 102, 153)
            assert pcs.float_rgba_to_rgb8(srv.bg) == (40, 120, 220)

            # 4) Pressing X in PhotoCraft swaps raw fg/bg -> poll_colors detects external X-swap
            #    and flips pc.active_slot 0 -> 1 while keeping Colorink slot 0 & slot 1 colours intact!
            srv.fg, srv.bg = srv.bg, srv.fg
            polled_after_x = pc.poll_colors(force=True)
            assert pc.active_slot == 1
            assert polled_after_x == (
                {"r": 51, "g": 102, "b": 153, "index": 0},
                {"r": 40, "g": 120, "b": 220, "index": 1},
            )

            # Echo slot_change write from Colorink's on_external_active_slot_changed(1)
            # must be a no-op on tools.setColors (no ping-pong swap!).
            set_colors_before = sum(
                1 for r in srv.requests
                if r.get("method") == "engine.execute"
                and (r.get("params") or {}).get("command") == "tools.setColors"
            )
            assert pc.set_color(40, 120, 220, color_index=1, force_slot_sync=True)
            set_colors_after = sum(
                1 for r in srv.requests
                if r.get("method") == "engine.execute"
                and (r.get("params") or {}).get("command") == "tools.setColors"
            )
            assert set_colors_after == set_colors_before
            assert pc.active_slot == 1

            # 5) Eyedropping Green in PhotoCraft while BG slot (1) is active updates slot 1
            #    and keeps slot 0 intact!
            srv.fg = [0.0, 200.0 / 255.0, 0.0, 1.0]
            assert pc.poll_colors(force=True) == (
                {"r": 51, "g": 102, "b": 153, "index": 0},
                {"r": 0, "g": 200, "b": 0, "index": 1},
            )
            assert pc.active_slot == 1

            # 6) Identical fg == bg must NEVER spuriously oscillate active_slot on poll
            assert pc.set_both_colors(128, 128, 128, 128, 128, 128, active_slot=1)
            assert pc.active_slot == 1
            for _ in range(3):
                assert pc.poll_colors(force=True) == (
                    {"r": 128, "g": 128, "b": 128, "index": 0},
                    {"r": 128, "g": 128, "b": 128, "index": 1},
                )
                assert pc.active_slot == 1

            # 7) Atomic dual write with active_slot=1 puts slot 1 in PhotoCraft foreground
            #    and slot 0 in PhotoCraft background.
            assert pc.set_both_colors(10, 20, 30, 200, 180, 160, active_slot=1)
            assert pc.active_slot == 1
            assert pcs.float_rgba_to_rgb8(srv.fg) == (200, 180, 160)
            assert pcs.float_rgba_to_rgb8(srv.bg) == (10, 20, 30)

            # 8) Standalone set_active_slot switches foreground/background atomically
            assert pc.set_active_slot(0, force=True)
            assert pc.active_slot == 0
            assert pcs.float_rgba_to_rgb8(srv.fg) == (10, 20, 30)
            assert pcs.float_rgba_to_rgb8(srv.bg) == (200, 180, 160)
        finally:
            pc.abort()
            srv.close()

    def test_color_panel_unsupported_degrades_gracefully(self, tmp_path, monkeypatch):
        token = "aa" * 32
        srv = _MockPhotoCraftServer(token, support_ui_set=False)
        cfg_dir = _write_live_connection(tmp_path, srv.port, token)
        pc = pcs.PhotoCraftSync()
        monkeypatch.setattr(
            pc,
            "_detect_instances",
            lambda force=False: [
                pcs.PhotoCraftInstance(pid=os.getpid(), exe_path="", config_dir=cfg_dir)
            ],
        )
        try:
            assert pc.connect()
            assert pc.set_color(12, 34, 56, color_index=1)
            assert pc.is_connected is True
            # First write discovered ui.set is unsupported; subsequent writes skip ui.set
            ui_sets_after_first = [r for r in srv.requests if r.get("method") == "ui.set"]
            assert len(ui_sets_after_first) == 1
            assert pc.set_color(78, 90, 12, color_index=0)
            ui_sets_after_second = [r for r in srv.requests if r.get("method") == "ui.set"]
            assert len(ui_sets_after_second) == 1
        finally:
            pc.abort()
            srv.close()


# ── Discovery, config.toml editing, AI-MCP flag, theme ──────────────────


class TestPhotoCraftConfigAndDiscovery:
    def test_resolve_config_dir_priority(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PHOTOCRAFT_CONFIG_DIR", raising=False)
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))

        # 1) Standard %APPDATA%\Photocraft
        assert pcs.resolve_config_dir() == str(tmp_path / "Roaming" / "Photocraft")

        # 2) Portable mode marker next to photocraft.exe
        portable_dir = tmp_path / "PortableApp"
        portable_dir.mkdir()
        (portable_dir / "portable.txt").write_text("", encoding="utf-8")
        exe_path = str(portable_dir / "photocraft.exe")
        assert pcs.resolve_config_dir(exe_path) == str(portable_dir / "PhotoCraftData")

        # 3) Explicit env override wins over portable
        override = str(tmp_path / "CustomConfig")
        monkeypatch.setenv("PHOTOCRAFT_CONFIG_DIR", override)
        assert pcs.resolve_config_dir(exe_path) == override

    def test_surgical_config_toml_enable_and_disable_preserves_other_sections(self, tmp_path):
        cfg_dir = tmp_path / "Photocraft"
        cfg_dir.mkdir()
        toml_path = cfg_dir / "config.toml"
        original = (
            'schema_version = 2\n'
            'selectedTool = "Brush"\n'
            '\n'
            '[integrations]\n'
            'allowAgentControl = false\n'
            'connectAgents = false\n'
            'controlPort = 0\n'
            'whenAppClosed = "launch"\n'
            '\n'
            '[interface]\n'
            'appearanceMode = "dark"\n'
            'darkTheme = "craft.artcraft"\n'
        )
        toml_path.write_text(original, encoding="utf-8")

        ok, _ = pcs.set_connect_agents_in_config(str(cfg_dir), True)
        assert ok is True
        icfg = pcs.read_integrations_config(str(cfg_dir))
        assert icfg["connect_agents"] is True
        assert icfg["allow_agent_control"] is True
        updated_text = toml_path.read_text(encoding="utf-8")
        assert 'selectedTool = "Brush"' in updated_text
        assert 'whenAppClosed = "launch"' in updated_text
        assert 'darkTheme = "craft.artcraft"' in updated_text

        # Disable cleanly reverts connectAgents to false
        ok, _ = pcs.set_connect_agents_in_config(str(cfg_dir), False)
        assert ok is True
        icfg2 = pcs.read_integrations_config(str(cfg_dir))
        assert icfg2["connect_agents"] is False

    def test_set_connect_agents_creates_missing_file_and_section(self, tmp_path):
        cfg_dir = tmp_path / "FreshPC"
        ok, path = pcs.set_connect_agents_in_config(str(cfg_dir), True)
        assert ok is True
        assert os.path.isfile(path)
        assert pcs.read_integrations_config(str(cfg_dir))["connect_agents"] is True

        # File without [integrations] section
        cfg_dir2 = tmp_path / "NoSection"
        cfg_dir2.mkdir()
        (cfg_dir2 / "config.toml").write_text('schema_version = 2\n', encoding="utf-8")
        ok2, _ = pcs.set_connect_agents_in_config(str(cfg_dir2), True)
        assert ok2 is True
        assert pcs.read_integrations_config(str(cfg_dir2))["connect_agents"] is True

    def test_ai_mcp_flag_detection(self, tmp_path, monkeypatch):
        flags_file = tmp_path / "flags.toml"
        monkeypatch.setenv("CRAFT_FLAGS_FILE", str(flags_file))
        monkeypatch.delenv("CRAFT_FLAGS", raising=False)
        assert pcs.is_ai_mcp_flag_enabled() is False

        flags_file.write_text("[flags]\nAI-MCP = true\n", encoding="utf-8")
        assert pcs.is_ai_mcp_flag_enabled() is True

        # Env override wins over file
        monkeypatch.setenv("CRAFT_FLAGS", "-AI-MCP")
        assert pcs.is_ai_mcp_flag_enabled() is False

        monkeypatch.setenv("CRAFT_FLAGS", "AI-MCP=1")
        assert pcs.is_ai_mcp_flag_enabled() is True

    def test_get_photocraft_theme_reads_dark_and_light(self, tmp_path):
        cfg_dir = tmp_path / "ThemePC"
        cfg_dir.mkdir()
        (cfg_dir / "config.toml").write_text(
            '[interface]\nappearanceMode = "dark"\ndarkTheme = "craft.artcraft"\n',
            encoding="utf-8",
        )
        t_dark = pcs.get_photocraft_theme(str(cfg_dir))
        assert t_dark is not None
        assert t_dark["bg"] == "#535353"
        assert t_dark["theme"] == "photocraft-dark"

        (cfg_dir / "config.toml").write_text(
            '[interface]\nappearanceMode = "light"\nlightTheme = "craft.pro"\n',
            encoding="utf-8",
        )
        t_light = pcs.get_photocraft_theme(str(cfg_dir))
        assert t_light is not None
        assert t_light["bg"] == "#f0f0f0"
        assert t_light["theme"] == "photocraft-light"


# ── Foreground detection & StylusFocusGuard ─────────────────────────────


class TestPhotoCraftForegroundDetection:
    def test_exe_matching_includes_gui_excludes_cli(self):
        assert identify_drawing_app(exe_name="photocraft.exe") == "photocraft"
        assert identify_drawing_app(exe_name="PhotoCraft.exe") == "photocraft"
        assert identify_drawing_app(exe_name=r"C:\Apps\PhotoCraft\photocraft.exe") == "photocraft"
        assert identify_drawing_app(exe_name="photocraft-cli.exe") is None
        assert identify_drawing_app(exe_name="photocraft-cli") is None

    def test_title_matching_and_browser_rejection(self):
        assert identify_drawing_app(title="PhotoCraft") == "photocraft"
        assert identify_drawing_app(title="Untitled.psd — PhotoCraft") == "photocraft"
        assert identify_drawing_app(title="sketch.pcraft - PhotoCraft") == "photocraft"
        assert identify_drawing_app(title="PhotoCraft - Google Chrome") is None
        assert identify_drawing_app(exe_name="notepad.exe", title="PhotoCraft") is None

    def test_resolve_auto_sync_mode(self):
        assert resolve_auto_sync_mode("photocraft") == "photocraft"

    def test_stylus_focus_guard_recognizes_photocraft(self, monkeypatch):
        monkeypatch.setattr("core.foreground._resolve_process_exe", lambda _pid: "photocraft.exe")
        assert StylusFocusGuard._is_drawing_app(12345) is True


# ── MemorySyncThread integration ────────────────────────────────────────


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _FakePhotoCraftSync:
    def __init__(self) -> None:
        self.is_connected = True
        self.pid = 7777
        self.last_error = ""
        self.fg = {"r": 10, "g": 20, "b": 30, "index": 0}
        self.bg = {"r": 240, "g": 230, "b": 220, "index": 1}
        self.dual_writes: list[tuple[int, int, int, int, int, int]] = []
        self.dual_active_slots: list[int | None] = []
        self.single_writes: list[tuple[int, int, int, int]] = []
        self.single_force_syncs: list[bool] = []
        self.active_slot_calls: list[tuple[int, bool]] = []
        self._focus_req = False

    def connect(self) -> bool:
        self.is_connected = True
        return True

    def disconnect(self) -> None:
        pass

    def abort(self) -> None:
        self.is_connected = False

    def reset_abort(self) -> None:
        pass

    def assume_drawing_active(self) -> bool:
        return False

    def consume_focus_restore(self) -> bool:
        if self._focus_req:
            self._focus_req = False
            return True
        return False

    def poll_colors(self, *, foreground_active: bool = True):
        return (dict(self.fg), dict(self.bg))

    def set_active_slot(self, color_index: int, *, force: bool = False) -> bool:
        self.active_slot_calls.append((int(color_index), bool(force)))
        return True

    def set_color(
        self,
        r,
        g,
        b,
        color_index=0,
        source_space=None,
        source_values=None,
        *,
        force_slot_sync: bool = False,
        transparent: bool = False,
    ):
        self.single_writes.append((r, g, b, color_index))
        self.single_force_syncs.append(bool(force_slot_sync))
        target = {"r": r, "g": g, "b": b, "index": color_index}
        if color_index == 0:
            self.fg = target
        else:
            self.bg = target
        return True

    def set_both_colors(
        self,
        fg_r,
        fg_g,
        fg_b,
        bg_r,
        bg_g,
        bg_b,
        fg_source=None,
        bg_source=None,
        *,
        active_slot: int | None = None,
        transparent: bool = False,
    ):
        self.dual_writes.append((fg_r, fg_g, fg_b, bg_r, bg_g, bg_b))
        self.dual_active_slots.append(active_slot)
        self.fg = {"r": fg_r, "g": fg_g, "b": fg_b, "index": 0}
        self.bg = {"r": bg_r, "g": bg_g, "b": bg_b, "index": 1}
        return True

    def status_lite(self) -> dict[str, object]:
        return {"connected": self.is_connected, "pid": self.pid, "bridgeState": "connected"}


def test_memory_sync_thread_photocraft_atomic_dual_and_x_swap(qapp):
    fake_pc = _FakePhotoCraftSync()
    thread = MemorySyncThread()
    thread.photocraft_sync = fake_pc  # type: ignore[assignment]
    thread.set_software_mode("photocraft")
    events: list[tuple[int, int, int, int]] = []
    thread.signals.color_changed.connect(lambda r, g, b, i: events.append((r, g, b, i)))

    thread.start()
    try:
        # Wait for initial observation
        t0 = time.time()
        while time.time() - t0 < 1.5 and len(events) < 2:
            qapp.processEvents()
            time.sleep(0.02)
        assert (10, 20, 30, 0) in events
        assert (240, 230, 220, 1) in events
        assert thread.get_active_pid() == 7777

        # Dual write merges fg + bg into one set_both_colors call
        events.clear()
        thread.write_color(100, 110, 120, color_index=0)
        thread.write_color(200, 210, 220, color_index=1)
        thread.flush_pending_writes(timeout=1.0)
        assert fake_pc.dual_writes == [(100, 110, 120, 200, 210, 220)]

        # External X-swap in PhotoCraft right after write must emit both slots
        fake_pc.fg = {"r": 200, "g": 210, "b": 220, "index": 0}
        fake_pc.bg = {"r": 100, "g": 110, "b": 120, "index": 1}
        t0 = time.time()
        while time.time() - t0 < 1.5 and (
            (200, 210, 220, 0) not in events or (100, 110, 120, 1) not in events
        ):
            qapp.processEvents()
            time.sleep(0.02)
        assert (200, 210, 220, 0) in events
        assert (100, 110, 120, 1) in events
    finally:
        thread.stop()


def test_memory_sync_thread_photocraft_active_slot_sync(qapp):
    fake_pc = _FakePhotoCraftSync()
    thread = MemorySyncThread()
    thread.photocraft_sync = fake_pc  # type: ignore[assignment]
    palette = {
        0: {"rgb": (10, 20, 30), "transparent": False},
        1: {"rgb": (200, 210, 220), "transparent": False},
        "active_slot": 1,
    }
    thread.set_software_mode("photocraft", initial_palette=palette)
    thread.start()
    try:
        thread.flush_pending_writes(timeout=1.0)
        assert fake_pc.dual_writes == [(10, 20, 30, 200, 210, 220)]
        assert fake_pc.dual_active_slots == [1]

        # Explicit slot_change write forwards force_slot_sync=True
        thread.write_color(10, 20, 30, color_index=0, slot_change=True)
        thread.flush_pending_writes(timeout=1.0)
        assert fake_pc.single_writes[-1] == (10, 20, 30, 0)
        assert fake_pc.single_force_syncs[-1] is True

        # Standalone sync_active_slot dispatches set_active_slot(force=True)
        thread.sync_active_slot(1)
        thread.flush_pending_writes(timeout=1.0)
        assert fake_pc.active_slot_calls == [(1, True)]

        # Rapid FG then BG writes merged into dual write keep last slot (1) as active
        thread.write_color(11, 22, 33, color_index=0, slot_change=True)
        thread.write_color(44, 55, 66, color_index=1, slot_change=True)
        thread.flush_pending_writes(timeout=1.0)
        assert fake_pc.dual_active_slots[-1] == 1

        # External active-slot flip (e.g. X key in PhotoCraft) emits active_slot_changed
        slot_events: list[int] = []
        thread.signals.active_slot_changed.connect(lambda idx: slot_events.append(idx))
        fake_pc.active_slot = 0
        t0 = time.time()
        while time.time() - t0 < 1.5 and 0 not in slot_events:
            qapp.processEvents()
            time.sleep(0.02)
        assert slot_events == [0]
    finally:
        thread.stop()


def test_color_slots_mixin_reclick_active_slot_calls_sync_active_slot(qapp):
    from PyQt6.QtGui import QColor
    from ui.window.color_slots_mixin import ColorSlotsMixin

    class _FakePreview:
        def __init__(self):
            self.fg_color = QColor(10, 20, 30)
            self.bg_color = QColor(200, 210, 220)
            self.borders: list[str] = []

        def set_transparent(self, slot, transparent):
            pass

        def update_slot_borders(self, slot):
            self.borders.append(slot)

    class _FakeSyncThread:
        def __init__(self):
            self.synced_slots: list[int] = []

        def isRunning(self):
            return True

        def sync_active_slot(self, idx: int):
            self.synced_slots.append(idx)

    class _Host(ColorSlotsMixin):
        def __init__(self):
            self.active_slot = "fg"
            self._fg_transparent = False
            self._bg_transparent = False
            self._source_space = "rgb"
            self._source_values = {"r": 10.0, "g": 20.0, "b": 30.0}
            self._fg_source_space = "rgb"
            self._fg_source_values = {"r": 10.0, "g": 20.0, "b": 30.0}
            self._bg_source_space = "rgb"
            self._bg_source_values = {"r": 200.0, "g": 210.0, "b": 220.0}
            self.preview_box = _FakePreview()
            self.sync_thread = _FakeSyncThread()
            self.projected: list[str] = []

        def _color_from_source(self, space, values, fallback_rgb):
            return fallback_rgb

        def _project_color(self, color, source=""):
            self.projected.append(source)

    host = _Host()
    # Re-clicking already-active FG triggers sync_active_slot(0) without projecting
    host.select_fg_slot()
    assert host.sync_thread.synced_slots == [0]
    assert host.projected == []

    # Switching FG -> BG goes through normal slot_change projection
    host.select_bg_slot()
    assert host.active_slot == "bg"
    assert host.projected == ["slot_change"]

    # Re-clicking already-active BG triggers sync_active_slot(1)
    host.select_bg_slot()
    assert host.sync_thread.synced_slots == [0, 1]


# ── Settings UI & Diagnostics ───────────────────────────────────────────


def test_settings_sidebar_photocraft_ui_and_diagnostics(qapp, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QWidget
    from core import config
    from ui.settings_sidebar import SettingsSidebar

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    i18n.set_language(i18n.LANG_ZH)

    class StubPC:
        def __init__(self, state: dict[str, object]):
            self._state = state

        def status_lite(self):
            return dict(self._state)

    class StubCompanion:
        def _has_session(self):
            return False

        def _disconnect(self):
            pass

    class StubSyncThread:
        def __init__(self):
            self.software_mode = "photocraft"
            self.companion_sync = StubCompanion()
            self.photocraft_sync = StubPC({
                "connected": False,
                "running": True,
                "pid": 4242,
                "configEnabled": False,
                "allowAgentControl": True,
                "mcpFlag": False,
                "bridgeState": "bridge_disabled",
                "lastError": "尚未启用 PhotoCraft 本地控制通道",
            })

    class StubMain(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.load_hotkey_config()
            self.cfg["syncSoftware"] = "photocraft"
            self.cfg.setdefault("ui-theme", "auto")
            self.cfg.setdefault("fontSize", 100)
            self.sync_thread = StubSyncThread()
            self._sync_status = ("photocraft", False)
            self._sync_error = ("photocraft", "尚未启用 PhotoCraft 本地控制通道", False)

        def on_settings_saved(self):
            pass

        def zoom_ui(self, *a, **k):
            pass

        def update_window_flags(self):
            pass

        def update_no_focus_policies(self):
            pass

    parent = StubMain()
    sidebar = SettingsSidebar(parent)
    sidebar.setVisible(False)
    parent.settings_sidebar = sidebar

    idx = sidebar.combo_software.findData("photocraft")
    assert idx >= 0
    sidebar.combo_software.setCurrentIndex(idx)
    sidebar.update_version_visibility()

    assert sidebar.row_photocraft_bridge_widget.isHidden() is False
    assert sidebar.btn_pc_bridge_enable.isHidden() is False
    assert sidebar.btn_pc_bridge_restart.isHidden() is True

    # Simulate connected state
    parent.sync_thread.photocraft_sync._state.update({
        "connected": True,
        "configEnabled": True,
        "bridgeState": "connected",
        "app": "0.24.3 (abc)",
        "lastError": "",
    })
    sidebar._refresh_photocraft_bridge_status()
    assert "PhotoCraft 已连接" in sidebar.lbl_pc_bridge_status.text()
    assert sidebar.btn_pc_bridge_enable.isHidden() is True
    assert sidebar.btn_pc_bridge_disable.isHidden() is False

    # Diagnostics report includes PhotoCraft cleanly
    report = diagnostics.collect_diagnostics(parent.sync_thread, parent.cfg, parent)
    assert "当前软件: PhotoCraft" in report
    assert "PhotoCraft: connected=True" in report
