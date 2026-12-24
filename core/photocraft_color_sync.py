#!/usr/bin/env python3
"""PhotoCraft image editor colour sync via its local JSON-lines control protocol.

PhotoCraft (the native Rust image editor in the ArtCraft suite) exposes a
loopback-only TCP JSON-lines control server authenticated with a
challenge-response HMAC-SHA256 handshake (``photocraft-control-v1``).
The bearer token never crosses the wire.

Discovery follows PhotoCraft's own ``app_dirs`` + ``agent-connection.json``
rules:
1. ``PHOTOCRAFT_CONFIG_DIR`` override, if set.
2. Portable mode: ``<exe_dir>/PhotoCraftData`` when ``portable.txt`` or
   ``PhotoCraft.portable`` sits beside ``photocraft.exe``.
3. Standard Windows directory: ``%APPDATA%\\Photocraft``.

Supports both colour slots independently:
- ``color_index == 0`` -> foreground colour
- ``color_index == 1`` -> background colour
- ``set_both_colors`` updates foreground and background atomically in one
  ``tools.setColors`` command (zero Undo history entries, works even when no
  document is open).

The transparent swatch controls the desktop brush's Clear mode.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any

from core.swap_slot_coordinator import (
    PhysicalPaletteSnapshot,
    SwapSlotCoordinator,
    rgb_close,
)

import psutil

from core.logging_utils import get_logger

_logger = get_logger("photocraft")

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

# ---- constants -----------------------------------------------------------

PROCESS_NAME = "photocraft.exe"
CONNECTION_FILE = "agent-connection.json"
TOKEN_FILE = "agent-control.token"
CONFIG_FILE = "config.toml"
LEGACY_PREFS_FILE = "preferences.json"
PORTABLE_MARKERS = ("portable.txt", "PhotoCraft.portable")
PORTABLE_DATA_DIR = "PhotoCraftData"

# PhotoCraft closes idle control connections after 30 s (`IO_TIMEOUT`).
# Reconnect proactively at 24 s so a write never lands on a half-closed socket.
IDLE_RECONNECT_S = 24.0
CONNECT_TIMEOUT_S = 1.5
IO_TIMEOUT_S = 2.0
MAX_LINE_BYTES = 8 * 1024 * 1024  # matches PhotoCraft's 8 MiB reply cap
MIN_ACTIVE_POLL_S = 0.15
MAX_ACTIVE_POLL_S = 1.0
BACKGROUND_POLL_S = 1.0
# PhotoCraft's `ui.inspect` does not expose `colorPanel.background`, so re-assert
# the active well if more than this interval passed since the last sync (while
# avoiding extra RPCs during normal picking / eyedropper bursts).
COLOR_PANEL_RESYNC_S = 5.0

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")

DEBUG = False


def log(msg: str) -> None:
    if DEBUG:
        _logger.info("[PhotoCraftSync] %s", msg)


def clamp8(v: int | float) -> int:
    return max(0, min(255, int(round(v))))


def clamp_unit(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else float(v))


def is_hex256(text: object) -> bool:
    return isinstance(text, str) and bool(_HEX64_RE.match(text))


def compute_handshake_proof(
    token: str,
    role: str,
    client_nonce: str,
    server_nonce: str,
) -> str:
    """Compute the ``photocraft-control-v1`` HMAC-SHA256 handshake proof.

    Keyed by the 64 lowercase ASCII hex characters of *token*, over
    ``<label>\\n<client_nonce>\\n<server_nonce>`` with lowercase nonces.
    """
    if role == "server":
        label = b"photocraft-control-v1 server"
    elif role == "client":
        label = b"photocraft-control-v1 client"
    else:
        raise ValueError(f"unknown handshake role: {role!r}")

    key = token.strip().lower().encode("ascii")
    payload = (
        label
        + b"\n"
        + client_nonce.strip().lower().encode("ascii")
        + b"\n"
        + server_nonce.strip().lower().encode("ascii")
    )
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def float_rgba_to_rgb8(raw: Any) -> tuple[int, int, int] | None:
    """Convert a PhotoCraft ``[r, g, b, ...]`` (0..1 floats) list to 8-bit RGB."""
    if not isinstance(raw, (list, tuple)) or len(raw) < 3:
        return None
    try:
        r = clamp8(clamp_unit(float(raw[0])) * 255.0)
        g = clamp8(clamp_unit(float(raw[1])) * 255.0)
        b = clamp8(clamp_unit(float(raw[2])) * 255.0)
    except (TypeError, ValueError):
        return None
    return (r, g, b)


def _raw_unit_list(raw: Any) -> list[float] | None:
    """Extract a clamped ``[r, g, b]`` 0..1 float list from a PhotoCraft colour."""
    if not isinstance(raw, (list, tuple)) or len(raw) < 3:
        return None
    try:
        return [
            clamp_unit(float(raw[0])),
            clamp_unit(float(raw[1])),
            clamp_unit(float(raw[2])),
        ]
    except (TypeError, ValueError):
        return None


def _rgb_close_8(
    a: tuple[int, int, int] | None,
    b: tuple[int, int, int] | None,
    tolerance: int = 2,
) -> bool:
    return rgb_close(a, b, tol=tolerance)


def rgb_to_unit_list(
    r: int | float,
    g: int | float,
    b: int | float,
    source_space: str | None = None,
    source_values: dict[str, Any] | None = None,
) -> list[float]:
    """Encode RGB into PhotoCraft's ``[r, g, b]`` 0..1 float array.

    When Colorink passes float RGB ``source_values``, preserve that higher
    precision instead of truncating through 8-bit integers.
    """
    if source_space == "rgb" and isinstance(source_values, dict):
        try:
            rf = float(source_values["r"])
            gf = float(source_values["g"])
            bf = float(source_values["b"])
            if (
                abs(round(rf) - int(round(r))) <= 1
                and abs(round(gf) - int(round(g))) <= 1
                and abs(round(bf) - int(round(b))) <= 1
            ):
                return [
                    clamp_unit(rf / 255.0),
                    clamp_unit(gf / 255.0),
                    clamp_unit(bf / 255.0),
                ]
        except (KeyError, TypeError, ValueError):
            pass
    return [
        clamp_unit(float(r) / 255.0),
        clamp_unit(float(g) / 255.0),
        clamp_unit(float(b) / 255.0),
    ]


# ---- discovery & configuration helpers -----------------------------------


@dataclass(frozen=True)
class PhotoCraftInstance:
    pid: int
    exe_path: str
    config_dir: str


def resolve_config_dir(exe_path: str | None = None) -> str:
    """Resolve PhotoCraft's settings directory in PhotoCraft's exact order."""
    override = os.environ.get("PHOTOCRAFT_CONFIG_DIR", "").strip()
    if override:
        return override

    if exe_path:
        exe_dir = os.path.dirname(os.path.abspath(exe_path))
        for marker in PORTABLE_MARKERS:
            if os.path.exists(os.path.join(exe_dir, marker)):
                return os.path.join(exe_dir, PORTABLE_DATA_DIR)

    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        return os.path.join(appdata, "Photocraft")
    return os.path.join(os.path.expanduser("~"), "AppData", "Roaming", "Photocraft")


def detect_photocraft_instances() -> list[PhotoCraftInstance]:
    """Return running ``photocraft.exe`` GUI instances (excluding ``photocraft-cli``)."""
    instances: list[PhotoCraftInstance] = []
    try:
        for proc in psutil.process_iter(["pid", "name", "exe"]):
            try:
                name = (proc.info.get("name") or "").strip().lower()
                if name != PROCESS_NAME:
                    continue
                pid = int(proc.info["pid"])
                exe = proc.info.get("exe") or ""
                if not exe:
                    try:
                        exe = proc.exe() or ""
                    except Exception:
                        exe = ""
                cfg_dir = resolve_config_dir(exe or None)
                instances.append(PhotoCraftInstance(pid=pid, exe_path=exe, config_dir=cfg_dir))
            except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError, TypeError, ValueError):
                continue
    except Exception:
        pass
    return instances


def _parse_flag_bool(value: str) -> bool | None:
    low = value.strip().lower()
    if low in ("1", "true", "on", "yes"):
        return True
    if low in ("0", "false", "off", "no"):
        return False
    return None


def _read_toml_dict(path: str) -> dict[str, Any]:
    """Read a TOML file into a dict; returns ``{}`` on missing/invalid input."""
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return {}
    if tomllib is not None:
        try:
            data = tomllib.loads(raw.decode("utf-8", errors="replace"))
            return data if isinstance(data, dict) else {}
        except Exception:
            pass
    # Minimal fallback parser for [section] + key = value when tomllib is absent
    return _fallback_parse_toml(raw.decode("utf-8", errors="replace"))


def _fallback_parse_toml(text: str) -> dict[str, Any]:
    """Lightweight fallback parser covering flat sections like [flags]/[integrations]."""
    root: dict[str, Any] = {}
    current = root
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]") and not line.startswith("[["):
            section = line[1:-1].strip()
            if "." not in section:
                current = root.setdefault(section, {})
            else:
                current = {}
            continue
        if "=" not in line:
            continue
        key, val = (part.strip() for part in line.split("=", 1))
        if not key:
            continue
        if val == "true":
            current[key] = True
        elif val == "false":
            current[key] = False
        elif re.fullmatch(r"-?\d+", val):
            current[key] = int(val)
        elif (val.startswith('"') and val.endswith('"')) or (
            val.startswith("'") and val.endswith("'")
        ):
            current[key] = val[1:-1]
    return root


def is_ai_mcp_flag_enabled() -> bool:
    """Return True when the ArtCraft suite's ``AI-MCP`` feature flag is enabled.

    Mirrors ``craft_flags::load().enabled(&AI_MCP)``:
    1. ``CRAFT_FLAGS`` environment variable wins per-flag.
    2. ``CRAFT_FLAGS_FILE`` or ``%LOCALAPPDATA%\\ArtCraft\\flags.toml``.
    3. Default is ``False``.
    """
    env_val = os.environ.get("CRAFT_FLAGS", "")
    if env_val.strip():
        env_map: dict[str, bool] = {}
        for word in re.split(r"[,;\s]+", env_val.strip()):
            if not word:
                continue
            if word.startswith("-"):
                env_map[word[1:]] = False
            elif "=" in word:
                k, v = word.split("=", 1)
                parsed = _parse_flag_bool(v)
                if parsed is not None:
                    env_map[k] = parsed
            else:
                env_map[word] = True
        if "AI-MCP" in env_map:
            return env_map["AI-MCP"]

    flags_file = os.environ.get("CRAFT_FLAGS_FILE", "").strip()
    if not flags_file:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            flags_file = os.path.join(local_app, "ArtCraft", "flags.toml")
    if flags_file and os.path.isfile(flags_file):
        data = _read_toml_dict(flags_file)
        flags_tbl = data.get("flags")
        if isinstance(flags_tbl, dict) and isinstance(flags_tbl.get("AI-MCP"), bool):
            return bool(flags_tbl["AI-MCP"])
    return False


def read_integrations_config(config_dir: str) -> dict[str, Any]:
    """Read PhotoCraft's ``[integrations]`` settings from ``config.toml`` or legacy JSON."""
    toml_path = os.path.join(config_dir, CONFIG_FILE)
    json_path = os.path.join(config_dir, LEGACY_PREFS_FILE)

    section: dict[str, Any] = {}
    exists = False
    if os.path.isfile(toml_path):
        exists = True
        parsed = _read_toml_dict(toml_path)
        raw_sec = parsed.get("integrations")
        if isinstance(raw_sec, dict):
            section = dict(raw_sec)
    elif os.path.isfile(json_path):
        exists = True
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                parsed = json.load(f)
            if isinstance(parsed, dict) and isinstance(parsed.get("integrations"), dict):
                section = dict(parsed["integrations"])
        except Exception:
            section = {}

    allow_ctrl = section.get("allowAgentControl")
    if not isinstance(allow_ctrl, bool):
        allow_ctrl = True

    raw_port = section.get("controlPort", 0)
    try:
        control_port = int(raw_port) if not isinstance(raw_port, bool) else 0
    except (TypeError, ValueError):
        control_port = 0

    raw_connect = section.get("connectAgents")
    if isinstance(raw_connect, bool):
        connect_agents = raw_connect
    else:
        # Mirrors PhotoCraft's `migrate_integrations`: an explicit saved port
        # without `connectAgents` counts as enabled.
        connect_agents = 1 <= control_port <= 65535

    return {
        "exists": exists,
        "config_path": toml_path,
        "allow_agent_control": allow_ctrl,
        "connect_agents": connect_agents,
        "control_port": control_port,
    }


def _atomic_write_text(path: str, text: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".colorink-pc-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def set_connect_agents_in_config(config_dir: str, enabled: bool) -> tuple[bool, str]:
    """Surgically set ``integrations.connectAgents`` in PhotoCraft's ``config.toml``.

    Preserves all other sections, keys, formatting, and comments. When enabling,
    also flips an explicit ``allowAgentControl = false`` back to ``true`` so the
    local control server can actually start.
    """
    toml_path = os.path.join(config_dir, CONFIG_FILE)
    bool_str = "true" if enabled else "false"
    try:
        if not os.path.isfile(toml_path):
            content = (
                "[integrations]\n"
                "allowAgentControl = true\n"
                f"connectAgents = {bool_str}\n"
            )
            _atomic_write_text(toml_path, content)
            return True, toml_path

        with open(toml_path, "r", encoding="utf-8") as f:
            original = f.read()

        newline = "\r\n" if "\r\n" in original else "\n"
        lines = original.splitlines()

        sec_start: int | None = None
        sec_end: int = len(lines)
        for idx, raw in enumerate(lines):
            stripped = raw.split("#", 1)[0].strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                if stripped == "[integrations]":
                    sec_start = idx
                elif sec_start is not None:
                    sec_end = idx
                    break

        if sec_start is None:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append("[integrations]")
            if enabled:
                lines.append("allowAgentControl = true")
            lines.append(f"connectAgents = {bool_str}")
        else:
            found_connect = False
            found_allow = False
            for idx in range(sec_start + 1, sec_end):
                code = lines[idx].split("#", 1)[0]
                if "=" not in code:
                    continue
                key = code.split("=", 1)[0].strip()
                if key == "connectAgents":
                    lines[idx] = f"connectAgents = {bool_str}"
                    found_connect = True
                elif key == "allowAgentControl":
                    found_allow = True
                    if enabled:
                        lines[idx] = "allowAgentControl = true"

            insert_at = sec_end
            # Insert before trailing blank lines of the section
            while insert_at > sec_start + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            to_insert: list[str] = []
            if enabled and not found_allow:
                to_insert.append("allowAgentControl = true")
            if not found_connect:
                to_insert.append(f"connectAgents = {bool_str}")
            for offset, new_line in enumerate(to_insert):
                lines.insert(insert_at + offset, new_line)

        updated = newline.join(lines) + (newline if original.endswith(("\n", "\r")) or not original else newline)
        _atomic_write_text(toml_path, updated)
        return True, toml_path
    except Exception as exc:
        return False, str(exc)


def read_agent_connection(config_dir: str) -> dict[str, Any] | None:
    """Read ``agent-connection.json`` and its referenced token file.

    Returns ``None`` when absent, malformed, unsupported version, or token missing.
    """
    conn_path = os.path.join(config_dir, CONNECTION_FILE)
    if not os.path.isfile(conn_path):
        return None
    try:
        with open(conn_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("version") != 1:
        return None

    pid = data.get("pid")
    port = data.get("port")
    token_file = data.get("tokenFile")
    app_ver = data.get("app") or ""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        return None
    if not isinstance(token_file, str) or not token_file.strip():
        return None

    if not os.path.isfile(token_file):
        return None
    try:
        with open(token_file, "r", encoding="utf-8") as tf:
            token = tf.read().strip()
    except OSError:
        return None
    if not is_hex256(token):
        return None

    return {
        "pid": pid,
        "port": port,
        "token": token.lower(),
        "token_file": token_file,
        "app": str(app_ver),
        "source": "agent-connection",
    }


def read_env_control_connection() -> dict[str, Any] | None:
    """Optional fallback when PhotoCraft was launched with explicit ``--control`` env vars."""
    port_raw = os.environ.get("PHOTOCRAFT_CONTROL_PORT", "").strip()
    if not port_raw:
        return None
    try:
        port = int(port_raw)
    except ValueError:
        return None
    if not (1 <= port <= 65535):
        return None

    token = os.environ.get("PHOTOCRAFT_CONTROL_TOKEN", "").strip()
    token_file = os.environ.get("PHOTOCRAFT_CONTROL_TOKEN_FILE", "").strip()
    if not token and token_file and os.path.isfile(token_file):
        try:
            with open(token_file, "r", encoding="utf-8") as tf:
                token = tf.read().strip()
        except OSError:
            return None
    if not is_hex256(token):
        return None
    return {
        "pid": None,
        "port": port,
        "token": token.lower(),
        "token_file": token_file,
        "app": "",
        "source": "env",
    }


# ---- theme reader (for "auto match drawing app theme") -------------------

_PHOTOCRAFT_DARK_THEMES: dict[str, tuple[str, str, str]] = {
    # (bg, barBg/border, text) sampled from PhotoCraft's crates/ui-egui/src/theme.rs
    "craft.artcraft": ("#535353", "#424242", "#eeeeee"),
    "proMedium": ("#535353", "#424242", "#eeeeee"),
    "craft.pro": ("#323232", "#262626", "#eeeeee"),
    "pro": ("#323232", "#262626", "#eeeeee"),
    "studio": ("#1e1e22", "#16161a", "#eeeeee"),
    "classic": ("#3c3c3c", "#2e2e2e", "#eeeeee"),
}

_PHOTOCRAFT_LIGHT_THEMES: dict[str, tuple[str, str, str]] = {
    "craft.pro-light-gray": ("#b8b8b8", "#a8a8a8", "#141414"),
    "proLightGray": ("#b8b8b8", "#a8a8a8", "#141414"),
    "craft.pro": ("#f0f0f0", "#e2e2e2", "#141414"),
    "proLight": ("#f0f0f0", "#e2e2e2", "#141414"),
    "studioLight": ("#f2f2f5", "#e2e2e8", "#1c1c20"),
}


def get_photocraft_theme(config_dir: str | None = None) -> dict[str, str] | None:
    """Read PhotoCraft's UI theme from ``config.toml`` for Colorink's auto theme."""
    cfg_dir = config_dir or resolve_config_dir()
    toml_path = os.path.join(cfg_dir, CONFIG_FILE)
    if not os.path.isfile(toml_path):
        return None
    parsed = _read_toml_dict(toml_path)
    iface = parsed.get("interface")
    if not isinstance(iface, dict):
        return None

    appearance = str(iface.get("appearanceMode", "dark") or "dark").strip().lower()
    if appearance == "light":
        is_dark = False
    elif appearance == "dark":
        is_dark = True
    else:
        # "system" / "auto" -> check Windows AppsUseLightTheme
        is_dark = True
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                is_dark = int(val) == 0
        except Exception:
            is_dark = True

    if is_dark:
        theme_id = str(iface.get("darkTheme", "craft.artcraft") or "craft.artcraft")
        bg, edge, text = _PHOTOCRAFT_DARK_THEMES.get(theme_id, ("#535353", "#424242", "#eeeeee"))
        label = "photocraft-dark"
    else:
        theme_id = str(iface.get("lightTheme", "craft.pro") or "craft.pro")
        bg, edge, text = _PHOTOCRAFT_LIGHT_THEMES.get(theme_id, ("#f0f0f0", "#e2e2e2", "#141414"))
        label = "photocraft-light"

    return {
        "theme": label,
        "bg": bg,
        "text": text,
        "barBg": edge,
        "border": f"1px solid {edge}",
    }


def graceful_close_photocraft(pid: int, timeout: float = 8.0) -> str:
    """Ask PhotoCraft to close via ``WM_CLOSE`` so unsaved documents prompt safely.

    Returns ``"closed"`` if the process exited, ``"not_running"`` if it was
    already gone, or ``"cancelled_or_timeout"`` if the user kept it open (e.g.
    clicked Cancel on PhotoCraft's Save dialog) or it stayed alive past *timeout*.
    """
    try:
        proc = psutil.Process(int(pid))
        if not proc.is_running():
            return "not_running"
    except (psutil.NoSuchProcess, ValueError):
        return "not_running"
    except psutil.AccessDenied:
        return "cancelled_or_timeout"

    WM_CLOSE = 0x0010
    sent_any = False
    try:
        user32 = ctypes.windll.user32
        hwnds: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        def _enum_cb(hwnd, _lparam):
            wpid = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value == pid and user32.IsWindowVisible(hwnd):
                hwnds.append(int(hwnd))
            return True

        user32.EnumWindows(_enum_cb, 0)
        for hwnd in hwnds:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            sent_any = True
    except Exception:
        pass

    if not sent_any:
        # No visible window to receive WM_CLOSE; fall back to clean terminate.
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return "not_running"

    try:
        proc.wait(timeout=timeout)
        return "closed"
    except psutil.NoSuchProcess:
        return "closed"
    except psutil.TimeoutExpired:
        return "cancelled_or_timeout"


# ---- PhotoCraftSync client -----------------------------------------------


class PhotoCraftSync:
    """Bidirectional foreground/background colour bridge to PhotoCraft.

    Usage::

        pc = PhotoCraftSync()
        pc.connect()
        fg, bg = pc.poll_colors()
        pc.set_color(255, 0, 0, color_index=0)
        pc.set_both_colors(255, 0, 0, 0, 0, 255)
    """

    def __init__(self) -> None:
        self._io_lock = threading.RLock()
        self._sock: socket.socket | None = None
        self._rfile: Any = None
        self._next_id: int = 1
        self._last_used: float = 0.0
        self._aborted: bool = False

        # Discovery & process state
        self._pid: int | None = None
        self._exe_path: str = ""
        self._config_dir: str = ""
        self._port: int | None = None
        self._token: str = ""
        self._app_version: str = ""
        self.process_name: str = PROCESS_NAME

        # Non-blocking status cache for UI thread & diagnostics
        self.bridge_state: str = "not_running"
        self.last_error: str = ""
        self._mcp_flag: bool = False
        self._config_enabled: bool = False
        self._allow_agent_control: bool = True

        # Adaptive polling & cached observation state
        self._last_detect_ts: float = 0.0
        self._instances: list[PhotoCraftInstance] = []
        self._last_poll_ts: float = 0.0
        self._last_inspect_rtt: float = 0.0
        self._cached_fg: dict[str, int] | None = None
        self._cached_bg: dict[str, int] | None = None
        # Shared virtual active-slot coordinator (same state machine as SAI2 &
        # Photoshop): PhotoCraft's brush ALWAYS paints with `session.foreground`.
        # We keep Colorink's active slot (0=fg or 1=bg) mapped onto PhotoCraft's
        # `foreground` and the inactive slot onto `background`, so clicking BG
        # in Colorink immediately makes PhotoCraft's brush paint with BG without
        # shuffling Colorink's own two swatches.
        self.coordinator = SwapSlotCoordinator()
        self._cached_slot_units: dict[int, list[float]] = {}
        self._brush_clear = False
        self._restore_behind = False
        self._popup_menu_open: bool = False
        self._theme_dark: bool | None = None
        self._theme_id: str = ""

        # Post-write quiet window (matches PhotoshopSync pattern so the very
        # first brush stroke after picking a colour never collides with inspect)
        self._post_write_until: float = 0.0
        self._focus_restore_requested: bool = False

        # Color Panel active well tracking (`ui.set {"colorPanel": {"background": ...}}`)
        self._last_color_panel_bg: bool | None = None
        self._last_color_panel_sync_ts: float = 0.0
        self._color_panel_supported: bool = True

    # -- lifecycle / abort --------------------------------------------------

    def abort(self) -> None:
        """Close the active socket immediately so shutdown never blocks."""
        self._aborted = True
        self._close_socket()

    def reset_abort(self) -> None:
        self._aborted = False

    def disconnect(self) -> None:
        """Drop the current TCP connection while preserving discovered metadata."""
        self._close_socket()
        self.coordinator.reset(0)
        self._cached_fg = None
        self._cached_bg = None
        self._cached_slot_units = {}
        self._popup_menu_open = False

    def _close_socket(self) -> None:
        with self._io_lock:
            rfile = self._rfile
            sock = self._sock
            self._rfile = None
            self._sock = None
            self._last_used = 0.0
            self._last_color_panel_bg = None
            self._last_color_panel_sync_ts = 0.0
            self._color_panel_supported = True
        if rfile is not None:
            try:
                rfile.close()
            except Exception:
                pass
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

    def _reset(self) -> None:
        self._close_socket()
        self._pid = None
        self._port = None
        self._token = ""
        self.coordinator.reset(0)
        self._cached_fg = None
        self._cached_bg = None
        self._cached_slot_units = {}
        self._popup_menu_open = False

    # -- process & config discovery -----------------------------------------

    def _detect_instances(self, force: bool = False) -> list[PhotoCraftInstance]:
        now = time.monotonic()
        if force or now - self._last_detect_ts > 1.5:
            self._instances = detect_photocraft_instances()
            self._last_detect_ts = now
        return self._instances

    def _is_pid_alive(self, pid: int | None) -> bool:
        if not pid:
            return False
        try:
            proc = psutil.Process(int(pid))
            return proc.is_running() and (proc.name() or "").lower() == PROCESS_NAME
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
            return False

    def _refresh_config_snapshot(self, config_dir: str) -> None:
        self._config_dir = config_dir
        self._mcp_flag = is_ai_mcp_flag_enabled()
        icfg = read_integrations_config(config_dir)
        self._config_enabled = bool(icfg["connect_agents"])
        self._allow_agent_control = bool(icfg["allow_agent_control"])

    def recheck(self) -> bool:
        """Force immediate re-detection of PhotoCraft process, config and control port."""
        self._last_detect_ts = 0.0
        self._last_poll_ts = 0.0
        self._reset()
        return self.connect()

    # -- low-level JSON-lines TCP + HMAC challenge handshake ----------------

    def _open_authenticated_socket(self, port: int, token: str) -> tuple[socket.socket, Any]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(CONNECT_TIMEOUT_S)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        try:
            sock.connect(("127.0.0.1", int(port)))
            sock.settimeout(IO_TIMEOUT_S)
            rfile = sock.makefile("rb")
            self._authenticate(sock, rfile, token)
            return sock, rfile
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise

    def _next_req_id(self) -> int:
        rid = self._next_id
        self._next_id += 1
        return rid

    def _send_and_recv(
        self,
        sock: socket.socket,
        rfile: Any,
        req_id: int,
        method: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        line = json.dumps(
            {"id": req_id, "method": method, "params": params},
            separators=(",", ":"),
        ).encode("utf-8") + b"\n"
        sock.sendall(line)

        while True:
            raw = rfile.readline(MAX_LINE_BYTES + 1)
            if not raw:
                raise ConnectionResetError("PhotoCraft control socket closed")
            if len(raw) > MAX_LINE_BYTES:
                raise ValueError("PhotoCraft control reply exceeded 8 MiB limit")
            resp = json.loads(raw.decode("utf-8"))
            if not isinstance(resp, dict):
                raise ValueError("PhotoCraft control reply is not a JSON object")
            if resp.get("id") == req_id or resp.get("id") is None:
                return resp

    def _authenticate(self, sock: socket.socket, rfile: Any, token: str) -> None:
        """Perform ``photocraft-control-v1`` challenge-response authentication."""
        client_nonce = secrets.token_hex(32)
        chal_id = self._next_req_id()
        chal_resp = self._send_and_recv(
            sock, rfile, chal_id, "auth.challenge", {"clientNonce": client_nonce}
        )
        if not chal_resp.get("ok"):
            err = chal_resp.get("error") or "challenge refused"
            raise PermissionError(f"auth.challenge failed: {err}")

        result = chal_resp.get("result")
        if not isinstance(result, dict):
            raise PermissionError("auth.challenge missing result object")
        server_nonce = result.get("serverNonce")
        server_proof = result.get("serverProof")
        if not is_hex256(server_nonce) or not is_hex256(server_proof):
            raise PermissionError("invalid server challenge payload")

        expected_server = compute_handshake_proof(token, "server", client_nonce, server_nonce)
        if not hmac.compare_digest(expected_server, server_proof.lower()):
            raise PermissionError("server proof mismatch (token not sent)")

        client_proof = compute_handshake_proof(token, "client", client_nonce, server_nonce)
        auth_id = self._next_req_id()
        auth_resp = self._send_and_recv(
            sock, rfile, auth_id, "auth", {"proof": client_proof}
        )
        if not auth_resp.get("ok"):
            err = auth_resp.get("error") or "authentication failed"
            raise PermissionError(f"auth failed: {err}")

    def _rpc(
        self,
        method: str,
        params: dict[str, Any],
        *,
        allow_retry: bool = False,
    ) -> tuple[bool, Any]:
        """Execute one JSON-lines RPC on the authenticated persistent connection."""
        if self._aborted:
            return False, "aborted"

        with self._io_lock:
            # Proactive reconnect before PhotoCraft's 30 s idle disconnect.
            if self._sock is not None and (time.monotonic() - self._last_used) >= IDLE_RECONNECT_S:
                self._close_socket()

            attempts = 2 if allow_retry else 1
            last_err = ""
            for attempt in range(attempts):
                if self._aborted:
                    return False, "aborted"
                if self._sock is None or self._rfile is None:
                    if not self.connect():
                        return False, self.last_error or "not connected"
                sock = self._sock
                rfile = self._rfile
                if sock is None or rfile is None:
                    return False, self.last_error or "not connected"
                try:
                    req_id = self._next_req_id()
                    resp = self._send_and_recv(sock, rfile, req_id, method, params)
                    self._last_used = time.monotonic()
                    if resp.get("ok"):
                        return True, resp.get("result")
                    return False, str(resp.get("error") or "command failed")
                except Exception as exc:
                    last_err = str(exc)
                    log(f"RPC {method} transport error (attempt {attempt + 1}): {exc}")
                    self._close_socket()
                    if attempt + 1 >= attempts:
                        self.last_error = f"PhotoCraft 连接中断：{last_err}"
                        self.bridge_state = "connect_failed"
                        return False, last_err
            return False, last_err

    # -- connect ------------------------------------------------------------

    def connect(self) -> bool:
        """Connect and authenticate to a running PhotoCraft desktop instance."""
        if self._aborted:
            return False

        with self._io_lock:
            if (
                self._sock is not None
                and self._rfile is not None
                and (time.monotonic() - self._last_used) < IDLE_RECONNECT_S
                and (self._pid is None or self._is_pid_alive(self._pid))
            ):
                self.bridge_state = "connected"
                self.last_error = ""
                return True

            self._close_socket()

            instances = self._detect_instances()
            if not instances:
                cfg_dir = self._config_dir or resolve_config_dir()
                self._refresh_config_snapshot(cfg_dir)
                self._pid = None
                self._exe_path = ""
                self._port = None
                self._token = ""
                self.bridge_state = "not_running"
                self.last_error = "未检测到运行中的 PhotoCraft 进程（请先启动 PhotoCraft）"
                return False

            # Prefer an instance whose settings folder currently has a valid
            # live agent-connection.json; otherwise pick the first running instance.
            running_pids = {inst.pid for inst in instances}
            chosen_inst = instances[0]
            conn: dict[str, Any] | None = None
            for inst in instances:
                candidate = read_agent_connection(inst.config_dir)
                if candidate is not None and candidate["pid"] in running_pids:
                    chosen_inst = inst
                    conn = candidate
                    break

            if conn is None:
                env_conn = read_env_control_connection()
                if env_conn is not None:
                    conn = env_conn

            prev_pid = self._pid
            self._pid = chosen_inst.pid
            self._exe_path = chosen_inst.exe_path
            self._refresh_config_snapshot(chosen_inst.config_dir)

            if conn is None:
                self._port = None
                self._token = ""
                self._classify_missing_connection()
                return False

            target_pid = conn.get("pid") or chosen_inst.pid
            port = int(conn["port"])
            token = str(conn["token"])
            try:
                sock, rfile = self._open_authenticated_socket(port, token)
            except Exception as exc:
                log(f"connect to 127.0.0.1:{port} failed: {exc}")
                self._port = None
                self._token = ""
                self.bridge_state = "connect_failed"
                self.last_error = f"无法连接 PhotoCraft 控制通道（端口 {port}）：{exc}"
                return False

            self._sock = sock
            self._rfile = rfile
            self._last_used = time.monotonic()
            if prev_pid is not None and prev_pid != int(target_pid):
                # Connected to a newly restarted PhotoCraft process: reset slot mapping.
                self._active_slot = 0
                self._cached_fg = None
                self._cached_bg = None
                self._cached_slot_units = {}
                self._cached_raw_fg = None
                self._cached_raw_bg = None
                self._brush_clear = self._restore_behind = False
            self._pid = int(target_pid)
            self._port = port
            self._token = token
            self._app_version = str(conn.get("app") or "")
            self.bridge_state = "connected"
            self.last_error = ""
            log(f"Connected to PhotoCraft PID={self._pid} on 127.0.0.1:{port}")
            return True

    def _classify_missing_connection(self) -> None:
        if not self._allow_agent_control:
            self.bridge_state = "control_refused"
            self.last_error = (
                "PhotoCraft 已禁用外部控制（allowAgentControl=false）："
                "请在「设置 → 同步」点击「启用同步桥」"
            )
        elif self._mcp_flag:
            self.bridge_state = "launcher_switch_required"
            self.last_error = (
                "请在 ArtCraft Launcher → 设置 → AI agents 中启用"
                "「Let AI agents use Craft apps」（无需重启）"
            )
        elif self._config_enabled:
            self.bridge_state = "awaiting_restart"
            self.last_error = "同步桥已启用：重启 PhotoCraft 后生效"
        else:
            self.bridge_state = "bridge_disabled"
            self.last_error = (
                "尚未启用 PhotoCraft 本地控制通道：请在「设置 → 同步」一键启用"
            )

    # -- colour readers -----------------------------------------------------

    def _observe_brush(self, state: dict) -> bool:
        options = state.get("toolOptions")
        available = (
            state.get("tool") == "Brush" and state.get("document") is not None
            and isinstance(options, dict) and isinstance(options.get("brush_clear"), bool)
        )
        self._brush_clear = available and options["brush_clear"]
        if available and not self._brush_clear:
            self._restore_behind = False
        return available

    def _set_brush_clear(self, enabled: bool) -> bool:
        if not enabled and not self._brush_clear:
            return True
        # Desktop strokes use toolOptions.brush_clear, not BrushSettings.erase.
        # Route the shortcut only to this instance and only with Brush active.
        ok, state = self._rpc("ui.inspect", {})
        if not ok or not isinstance(state, dict):
            return False
        if not self._observe_brush(state):
            return not enabled
        if self._brush_clear == enabled:
            return True
        ok, brush = self._rpc("engine.execute", {"command": "brush.get", "params": {}})
        if not ok or not isinstance(brush, dict) or not brush.get("mode"):
            return False
        # Clear retains the blend mode but drops Behind. Normal exits Clear
        # and resets the blend mode, so put the retained mode back afterwards.
        if enabled:
            self._restore_behind = bool(brush.get("behind"))
        key = "R" if enabled else ("Q" if self._restore_behind else "N")
        ok, _ = self._rpc("ui.key", {"key": key, "shift": True, "alt": True})
        if not ok:
            return False
        self._last_poll_ts = 0.0
        self.note_color_applied()
        ok, state = self._rpc("ui.inspect", {})
        if not ok or not isinstance(state, dict) or not self._observe_brush(state):
            return False
        if self._brush_clear != enabled:
            return False
        if key == "N" and brush["mode"] != "Normal":
            ok, _ = self._rpc("engine.execute", {
                "command": "tools.setBrush", "params": {"mode": brush["mode"]},
            })
        return ok

    def poll_colors(
        self,
        *,
        foreground_active: bool = True,
        force: bool = False,
    ) -> tuple[dict[str, int] | None, dict[str, int] | None] | None:
        """Read both foreground and background colours in one ``ui.inspect`` call.

        Uses adaptive throttling based on the last ``ui.inspect`` round-trip
        time so large multi-layer documents never experience UI stutter, while
        still staying well below PhotoCraft's 30 s idle socket timeout.
        """
        if not self.is_connected and not self.connect():
            return None

        now = time.monotonic()
        if not force and self._last_poll_ts > 0.0:
            if foreground_active:
                interval = max(
                    MIN_ACTIVE_POLL_S,
                    min(MAX_ACTIVE_POLL_S, self._last_inspect_rtt * 4.0),
                )
            else:
                interval = BACKGROUND_POLL_S
            if (now - self._last_poll_ts) < interval:
                return (self._cached_fg, self._cached_bg)

        t0 = time.monotonic()
        ok, res = self._rpc("ui.inspect", {}, allow_retry=True)
        elapsed = time.monotonic() - t0
        self._last_poll_ts = time.monotonic()
        if not ok or not isinstance(res, dict):
            return None

        self._last_inspect_rtt = elapsed
        self._observe_brush(res)

        # Update cached UI hints (zero extra RPCs!)
        self._popup_menu_open = bool(
            res.get("brushPicker") is not None
            or res.get("brushModeMenu") is not None
            or res.get("layerMenu") is not None
            or res.get("canvasToolMenu") is not None
        )
        theme_dark = res.get("themeDark")
        if isinstance(theme_dark, bool):
            self._theme_dark = theme_dark
        theme_name = res.get("theme")
        if isinstance(theme_name, str):
            self._theme_id = theme_name

        session = res.get("session")
        if not isinstance(session, dict):
            return (self._cached_fg, self._cached_bg)

        prev_raw_fg = self.coordinator._raw_main
        prev_raw_bg = self.coordinator._raw_sub
        raw_fg_rgb = float_rgba_to_rgb8(session.get("foreground"))
        raw_bg_rgb = float_rgba_to_rgb8(session.get("background"))
        raw_fg_unit = _raw_unit_list(session.get("foreground"))
        raw_bg_unit = _raw_unit_list(session.get("background"))

        if (prev_raw_fg is not None and raw_fg_rgb != prev_raw_fg) or (
            prev_raw_bg is not None and raw_bg_rgb != prev_raw_bg
        ):
            # External colour change in PhotoCraft: invalidate cached Color
            # panel active-well state so Colorink's next write re-aligns it.
            self._last_color_panel_bg = None

        if raw_fg_rgb is not None:
            poll_res = self.coordinator.ingest_poll(
                PhysicalPaletteSnapshot(main_rgb=raw_fg_rgb, sub_rgb=raw_bg_rgb),
                supports_transparent=False,
            )
            active = poll_res.active_slot
            by_idx = {
                int(entry["index"]): {
                    "r": int(entry["r"]),
                    "g": int(entry["g"]),
                    "b": int(entry["b"]),
                    "index": int(entry["index"]),
                }
                for entry in poll_res.colors
            }
            self._cached_fg = by_idx.get(0)
            self._cached_bg = by_idx.get(1)
            if "toolOptions" in res:
                by_idx[active]["transparent"] = self._brush_clear
            if raw_fg_unit is not None:
                self._cached_slot_units[active] = raw_fg_unit
            if raw_bg_unit is not None:
                self._cached_slot_units[1 - active] = raw_bg_unit
        else:
            active = self.coordinator.active_slot
            if raw_bg_rgb is not None:
                bg_idx = 1 - active
                bg_dict = {
                    "r": raw_bg_rgb[0], "g": raw_bg_rgb[1], "b": raw_bg_rgb[2],
                    "index": bg_idx,
                }
                if bg_idx == 0:
                    self._cached_fg = bg_dict
                else:
                    self._cached_bg = bg_dict
                if raw_bg_unit is not None:
                    self._cached_slot_units[bg_idx] = raw_bg_unit
        return (self._cached_fg, self._cached_bg)

    def get_color(self) -> dict[str, int] | None:
        """Read Colorink slot 0 (foreground) colour."""
        res = self.poll_colors(force=True)
        return res[0] if res is not None else None

    def get_bg_color(self) -> dict[str, int] | None:
        """Read Colorink slot 1 (background) colour."""
        res = self.poll_colors(force=True)
        return res[1] if res is not None else None

    # -- colour writers -----------------------------------------------------

    def _ensure_color_panel_foreground(self, *, force: bool = False) -> bool:
        """Keep PhotoCraft's Color Panel highlighting its Foreground chip
        (which always holds Colorink's active painting slot)."""
        if not self._color_panel_supported:
            return False
        now = time.monotonic()
        if (
            not force
            and self._last_color_panel_bg is False
            and (now - self._last_color_panel_sync_ts) < COLOR_PANEL_RESYNC_S
        ):
            return True
        ok, err = self._rpc(
            "ui.set",
            {"colorPanel": {"background": False}},
            allow_retry=True,
        )
        if ok:
            self._last_color_panel_bg = False
            self._last_color_panel_sync_ts = time.monotonic()
            return True
        err_lower = str(err or "").lower()
        if "unknown method" in err_lower or "unknown field" in err_lower:
            # Headless CLI server or older build without ui.set colorPanel:
            # stop repeating unsupported RPCs on this connection.
            self._color_panel_supported = False
        return False

    def _other_slot_unit(self, other_idx: int) -> list[float] | None:
        unit = self._cached_slot_units.get(other_idx)
        if unit is not None:
            return list(unit)
        cached = self._cached_fg if other_idx == 0 else self._cached_bg
        if cached is not None:
            return [
                clamp_unit(float(cached["r"]) / 255.0),
                clamp_unit(float(cached["g"]) / 255.0),
                clamp_unit(float(cached["b"]) / 255.0),
            ]
        if self.coordinator._raw_main is not None:
            return [
                clamp_unit(float(self.coordinator._raw_main[0]) / 255.0),
                clamp_unit(float(self.coordinator._raw_main[1]) / 255.0),
                clamp_unit(float(self.coordinator._raw_main[2]) / 255.0),
            ]
        return None

    def set_active_slot(self, color_index: int, *, force: bool = False) -> bool:
        """Activate Colorink slot 0 (fg) or 1 (bg) as PhotoCraft's painting foreground.

        Because PhotoCraft's brush always paints with ``session.foreground``,
        switching slots atomically moves the newly active slot into PhotoCraft's
        ``foreground`` (and parks the other slot in ``background``), while
        keeping PhotoCraft's Color panel focused on ``foreground``.
        """
        idx = 0 if int(color_index) == 0 else 1
        if idx != self.coordinator.active_slot:
            other_idx = 1 - idx
            new_fg_unit = self._cached_slot_units.get(idx)
            new_bg_unit = self._other_slot_unit(other_idx)
            if new_fg_unit is not None and new_bg_unit is not None:
                ok, _ = self._rpc(
                    "engine.execute",
                    {
                        "command": "tools.setColors",
                        "params": {
                            "foreground": list(new_fg_unit),
                            "background": list(new_bg_unit),
                        },
                    },
                    allow_retry=False,
                )
                if not ok:
                    return False
                fg_rgb = float_rgba_to_rgb8(new_fg_unit)
                bg_rgb = float_rgba_to_rgb8(new_bg_unit)
                if fg_rgb is not None and bg_rgb is not None:
                    plan = self.coordinator.seed_palette(
                        fg_rgb if idx == 0 else bg_rgb,
                        bg_rgb if idx == 0 else fg_rgb,
                        active_slot=idx,
                    )
                    self.coordinator.commit_write(plan)
                else:
                    self.coordinator.reset(idx)
            else:
                ok, _ = self._rpc(
                    "engine.execute",
                    {"command": "tools.swapColors", "params": {}},
                    allow_retry=False,
                )
                if not ok:
                    return False
                prev_main = self.coordinator._raw_main
                prev_sub = self.coordinator._raw_sub
                if prev_main is not None and prev_sub is not None:
                    plan = self.coordinator.seed_palette(
                        prev_sub if idx == 0 else prev_main,
                        prev_main if idx == 0 else prev_sub,
                        active_slot=idx,
                    )
                    self.coordinator.commit_write(plan)
                else:
                    self.coordinator.reset(idx)
            self.note_color_applied()
            self._ensure_color_panel_foreground(force=False)
            return True

        return self._ensure_color_panel_foreground(force=force)

    def set_color(
        self,
        r: int,
        g: int,
        b: int,
        color_index: int = 0,
        source_space: str | None = None,
        source_values: dict[str, Any] | None = None,
        *,
        force_slot_sync: bool = False,
        transparent: bool = False,
        activate: bool = True,
    ) -> bool:
        """Write Colorink slot 0 (fg) or 1 (bg).

        When *activate* is ``True`` (default), the slot becomes PhotoCraft's
        active painting ``foreground`` (parking the other slot in
        ``background``).  When *activate* is ``False`` for the non-active
        slot, only ``background`` is updated.
        """
        r8, g8, b8 = clamp8(r), clamp8(g), clamp8(b)
        idx = 0 if int(color_index) == 0 else 1
        if not activate and idx != self.coordinator.active_slot:
            if transparent:
                return False
            unit = rgb_to_unit_list(r, g, b, source_space, source_values)
            plan = self.coordinator.plan_write(
                idx, (r8, g8, b8), transparent=False, slot_change=False, activate=False,
            )
            if plan.is_noop:
                return True
            ok, _ = self._rpc(
                "engine.execute",
                {"command": "tools.setColors", "params": {"background": unit}},
                allow_retry=False,
            )
            if ok:
                self.coordinator.commit_write(plan)
                rgb_dict = {"r": r8, "g": g8, "b": b8, "index": idx}
                if idx == 0:
                    self._cached_fg = rgb_dict
                else:
                    self._cached_bg = rgb_dict
                self._cached_slot_units[idx] = list(unit)
                self.note_color_applied()
            return ok
        if transparent:
            if idx != self.active_slot and not self.set_active_slot(idx):
                return False
            return self._set_brush_clear(True)
        restore_only = (
            self._brush_clear and idx == self.active_slot and source_space is None
            and self.coordinator._raw_main == (r8, g8, b8)
        )
        if not self._set_brush_clear(False):
            return False
        if restore_only:
            return True  # retain the original floating-point colour
        unit = rgb_to_unit_list(r, g, b, source_space, source_values)
        plan = self.coordinator.plan_write(
            idx, (r8, g8, b8), transparent=False, slot_change=bool(force_slot_sync),
        )

        # Same active slot: if this is an unchanged slot-change echo (e.g.
        # after an external X-swap updated Colorink's UI), avoid redundant RPCs.
        if plan.is_noop and self.is_connected:
            self._ensure_color_panel_foreground(force=False)
            return True

        if idx != self.coordinator.active_slot:
            # Slot switch: move the newly selected slot to PhotoCraft's
            # foreground (active brush colour) and park the previous slot in
            # PhotoCraft's background — in one atomic tools.setColors call.
            other_idx = 1 - idx
            other_unit = self._other_slot_unit(other_idx)
            if other_unit is not None:
                params: dict[str, Any] = {
                    "foreground": unit,
                    "background": other_unit,
                }
            else:
                # No prior colour cached for the previous slot: swap first so
                # PhotoCraft preserves its existing foreground in background.
                self._rpc(
                    "engine.execute",
                    {"command": "tools.swapColors", "params": {}},
                    allow_retry=False,
                )
                params = {"foreground": unit}
            ok, _ = self._rpc(
                "engine.execute",
                {"command": "tools.setColors", "params": params},
                allow_retry=False,
            )
            if ok:
                self.coordinator.commit_write(plan)
                rgb_dict = {"r": r8, "g": g8, "b": b8, "index": idx}
                if idx == 0:
                    self._cached_fg = rgb_dict
                else:
                    self._cached_bg = rgb_dict
                self._cached_slot_units[idx] = list(unit)
                self.note_color_applied()
                self._ensure_color_panel_foreground(force=False)
            return ok

        ok, _ = self._rpc(
            "engine.execute",
            {"command": "tools.setColors", "params": {"foreground": unit}},
            allow_retry=False,
        )
        if ok:
            self.coordinator.commit_write(plan)
            rgb_dict = {"r": r8, "g": g8, "b": b8, "index": idx}
            if idx == 0:
                self._cached_fg = rgb_dict
            else:
                self._cached_bg = rgb_dict
            self._cached_slot_units[idx] = list(unit)
            self.note_color_applied()
            self._ensure_color_panel_foreground(force=False)
        return ok

    def set_both_colors(
        self,
        fg_r: int,
        fg_g: int,
        fg_b: int,
        bg_r: int,
        bg_g: int,
        bg_b: int,
        fg_source: tuple[str | None, dict[str, Any] | None] | None = None,
        bg_source: tuple[str | None, dict[str, Any] | None] | None = None,
        *,
        active_slot: int | None = None,
        transparent: bool = False,
    ) -> bool:
        """Atomically write both Colorink slots in one RPC, placing whichever
        slot is active into PhotoCraft's ``foreground`` (active brush colour)."""
        fg_sp, fg_vals = fg_source if fg_source else (None, None)
        if not transparent and not self._set_brush_clear(False):
            return False
        bg_sp, bg_vals = bg_source if bg_source else (None, None)
        slot0_unit = rgb_to_unit_list(fg_r, fg_g, fg_b, fg_sp, fg_vals)
        slot1_unit = rgb_to_unit_list(bg_r, bg_g, bg_b, bg_sp, bg_vals)
        target_slot = (
            self.coordinator.active_slot
            if active_slot is None
            else (0 if int(active_slot) == 0 else 1)
        )
        plan = self.coordinator.seed_palette(
            (clamp8(fg_r), clamp8(fg_g), clamp8(fg_b)),
            (clamp8(bg_r), clamp8(bg_g), clamp8(bg_b)),
            active_slot=target_slot,
        )
        raw_fg_unit, raw_bg_unit = (
            (slot0_unit, slot1_unit) if target_slot == 0 else (slot1_unit, slot0_unit)
        )

        params = {
            "foreground": raw_fg_unit,
            "background": raw_bg_unit,
        }
        ok, _ = self._rpc(
            "engine.execute",
            {"command": "tools.setColors", "params": params},
            allow_retry=False,
        )
        if ok:
            self.coordinator.commit_write(plan)
            self._cached_fg = {"r": clamp8(fg_r), "g": clamp8(fg_g), "b": clamp8(fg_b), "index": 0}
            self._cached_bg = {"r": clamp8(bg_r), "g": clamp8(bg_g), "b": clamp8(bg_b), "index": 1}
            self._cached_slot_units = {0: list(slot0_unit), 1: list(slot1_unit)}
            self.note_color_applied()
            if active_slot is not None:
                self._ensure_color_panel_foreground(force=False)
            if transparent:
                return self._set_brush_clear(True)
        return ok

    def swap_slots(self) -> bool:
        """Swap PhotoCraft's foreground and background colours (like pressing X)."""
        ok, _ = self._rpc(
            "engine.execute",
            {"command": "tools.swapColors", "params": {}},
            allow_retry=False,
        )
        if ok:
            self._cached_fg, self._cached_bg = self._cached_bg, self._cached_fg
            if self._cached_fg is not None:
                self._cached_fg = dict(self._cached_fg, index=0)
            if self._cached_bg is not None:
                self._cached_bg = dict(self._cached_bg, index=1)
            u0 = self._cached_slot_units.get(0)
            u1 = self._cached_slot_units.get(1)
            if u0 is not None or u1 is not None:
                new_units: dict[int, list[float]] = {}
                if u1 is not None:
                    new_units[0] = u1
                if u0 is not None:
                    new_units[1] = u0
                self._cached_slot_units = new_units
            if self._cached_fg is not None and self._cached_bg is not None:
                plan = self.coordinator.seed_palette(
                    (self._cached_fg["r"], self._cached_fg["g"], self._cached_fg["b"]),
                    (self._cached_bg["r"], self._cached_bg["g"], self._cached_bg["b"]),
                    active_slot=self.coordinator.active_slot,
                )
                self.coordinator.commit_write(plan)
            else:
                self.coordinator.reset(self.coordinator.active_slot)
            self._last_color_panel_bg = None
            self.note_color_applied()
        return ok

    def focus_window(self) -> bool:
        """Ask PhotoCraft to bring its main window to the foreground (``ui.focus``)."""
        if not self.is_connected:
            return False
        ok, _ = self._rpc("ui.focus", {}, allow_retry=False)
        return ok

    def request_focus_restore(self) -> None:
        """Non-blocking signal from the UI thread to ask PhotoCraft for focus."""
        self._focus_restore_requested = True

    def consume_focus_restore(self) -> bool:
        if not self._focus_restore_requested:
            return False
        self._focus_restore_requested = False
        return True

    def note_color_applied(self, window_ms: int = 300) -> None:
        """Pause read-back ``ui.inspect`` briefly right after a local write."""
        self._post_write_until = max(
            self._post_write_until,
            time.monotonic() + max(0.0, float(window_ms) / 1000.0),
        )

    def assume_drawing_active(self) -> bool:
        return time.monotonic() < self._post_write_until

    # -- one-click bridge configuration -------------------------------------

    def enable_bridge(self) -> tuple[bool, str]:
        """Enable ``integrations.connectAgents = true`` in PhotoCraft's ``config.toml``."""
        instances = self._detect_instances(force=True)
        cfg_dir = (
            instances[0].config_dir
            if instances
            else (self._config_dir or resolve_config_dir())
        )
        ok, info = set_connect_agents_in_config(cfg_dir, True)
        if ok:
            self._refresh_config_snapshot(cfg_dir)
            if instances and not self.is_connected:
                self._classify_missing_connection()
        return ok, info

    def disable_bridge(self) -> tuple[bool, str]:
        """Set ``integrations.connectAgents = false`` in PhotoCraft's ``config.toml``."""
        instances = self._detect_instances(force=True)
        cfg_dir = (
            instances[0].config_dir
            if instances
            else (self._config_dir or resolve_config_dir())
        )
        ok, info = set_connect_agents_in_config(cfg_dir, False)
        if ok:
            self._refresh_config_snapshot(cfg_dir)
            self._close_socket()
            if instances:
                self._classify_missing_connection()
        return ok, info

    # -- status & properties ------------------------------------------------

    @property
    def active_slot(self) -> int:
        """Active Colorink slot (0 = fg, 1 = bg) mapped to PhotoCraft's painting foreground."""
        return self.coordinator.active_slot

    @property
    def is_connected(self) -> bool:
        return self._sock is not None and self._rfile is not None

    @property
    def pid(self) -> int | None:
        return self._pid if self.is_connected else None

    @property
    def exe_path(self) -> str:
        return self._exe_path

    @property
    def is_popup_menu_open(self) -> bool:
        return bool(self.is_connected and self._popup_menu_open)

    @property
    def theme_dark(self) -> bool | None:
        return self._theme_dark

    def status(self) -> dict[str, object]:
        """Full status (may connect if not currently connected)."""
        connected = self.is_connected and (
            self._pid is None or self._is_pid_alive(self._pid)
        )
        if not connected:
            connected = self.connect()
        return self._build_status_dict(connected)

    def status_lite(self) -> dict[str, object]:
        """Non-blocking snapshot safe to call from the UI thread and diagnostics.

        Never opens TCP sockets and never exposes the bearer token.
        """
        connected = self.is_connected
        if not connected:
            instances = self._detect_instances(force=False)
            cfg_dir = (
                instances[0].config_dir
                if instances
                else (self._config_dir or resolve_config_dir())
            )
            self._refresh_config_snapshot(cfg_dir)
            running = bool(instances)
            if not running:
                bridge_state = "not_running"
                last_error = "未检测到运行中的 PhotoCraft 进程（请先启动 PhotoCraft）"
            else:
                self._pid = instances[0].pid
                self._exe_path = instances[0].exe_path
                conn = read_agent_connection(cfg_dir)
                if conn is not None and conn.get("pid") in {i.pid for i in instances}:
                    bridge_state = "ready_to_connect"
                    last_error = ""
                elif not self._allow_agent_control:
                    bridge_state = "control_refused"
                    last_error = (
                        "PhotoCraft 已禁用外部控制（allowAgentControl=false）："
                        "请在「设置 → 同步」点击「启用同步桥」"
                    )
                elif self._mcp_flag:
                    bridge_state = "launcher_switch_required"
                    last_error = (
                        "请在 ArtCraft Launcher → 设置 → AI agents 中启用"
                        "「Let AI agents use Craft apps」（无需重启）"
                    )
                elif self._config_enabled:
                    bridge_state = "awaiting_restart"
                    last_error = "同步桥已启用：重启 PhotoCraft 后生效"
                else:
                    bridge_state = "bridge_disabled"
                    last_error = (
                        "尚未启用 PhotoCraft 本地控制通道：请在「设置 → 同步」一键启用"
                    )
            return {
                "connected": False,
                "running": running,
                "pid": instances[0].pid if instances else None,
                "exePath": instances[0].exe_path if instances else "",
                "port": None,
                "app": self._app_version,
                "configDir": self._config_dir,
                "configEnabled": self._config_enabled,
                "allowAgentControl": self._allow_agent_control,
                "mcpFlag": self._mcp_flag,
                "bridgeState": bridge_state,
                "processName": self.process_name,
                "lastError": last_error,
            }
        return self._build_status_dict(True)

    def _build_status_dict(self, connected: bool) -> dict[str, object]:
        return {
            "connected": connected,
            "running": connected or bool(self._instances),
            "pid": self._pid if connected else (self._instances[0].pid if self._instances else None),
            "exePath": self._exe_path,
            "port": self._port if connected else None,
            "app": self._app_version,
            "configDir": self._config_dir,
            "configEnabled": self._config_enabled,
            "allowAgentControl": self._allow_agent_control,
            "mcpFlag": self._mcp_flag,
            "bridgeState": "connected" if connected else self.bridge_state,
            "processName": self.process_name,
            "lastError": "" if connected else self.last_error,
        }

    def dump(self) -> dict[str, object]:
        return self.status_lite()
