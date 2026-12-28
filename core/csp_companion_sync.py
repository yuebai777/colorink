#!/usr/bin/env python3

"""CSP Companion Mode (TCP-based) color sync backend.

Connects to CLIP STUDIO PAINT's built-in Companion Mode server — the same
protocol CSP's official mobile app uses.  No memory scanning, no pymem,
no version-specific offsets: pure TCP with XOR-authenticated JSON framing.

Usage::

    cspc = CSPCompanionSync()
    cspc.connect(host="127.0.0.1", port=54321, password="abc123")
    rgb = cspc.get_color()          # -> {"r": 128, "g": 64, "b": 32} or None
    cspc.set_color(255, 0, 0)       # -> True

QR-code auto-discovery (optional — needs pyzbar)::

    info = CSPCompanionSync.scan_qr_code()
    cspc.connect(**info)

Matches the CSPSync / PhotoshopSync interface for drop-in compatibility
with MemorySyncThread.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import ipaddress
import json
import os
import select
import socket
import sys
import tempfile
import threading
import time
from typing import Callable, NotRequired, TypedDict
from urllib.parse import parse_qs, urlparse

from core.logging_utils import get_logger

_logger = get_logger("csp_companion")


# ---------------------------------------------------------------------------
# Protocol constants — compatible with CSP's companion protocol
# (G#1:2022.12).  These are identical across all CSP builds.
# ---------------------------------------------------------------------------

# XOR keys (7-byte cycling)
_REMOTE_KEY = bytes([0x74, 0xB2, 0x92, 0x5B, 0x4A, 0x21, 0xDA])
_AUTH_KEY   = bytes([0xB6, 0xD5, 0x92, 0xC4, 0xA7, 0x83, 0xE1])

# TCP message framing
_TYPE_CLIENT  = 0x01
_TYPE_SUCCESS = 0x06
_TYPE_ERROR   = 0x15
_RS  = b"\x1E"   # Record Separator
_TERM = b"\x00"  # Terminator

# Header preamble
_HEADER_PREAMBLE = b"$tcp_remote_command_protocol_version=1.0"

# Reconnection
_RECONNECT_MARKER = b"{{(([[reconnection request marker]]))}}\r\n"

# Maximum buffered TCP payload before treating the stream as corrupt/unbounded
_MAX_RECV_BUF = 256 * 1024

_QR_WIN32_LIBS = None


def _get_qr_win32_libs():
    """Return private (user32, gdi32) WinDLLs with explicit 64-bit GDI/User32 prototypes."""
    global _QR_WIN32_LIBS
    if _QR_WIN32_LIBS is None:
        wt = ctypes.wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        g32 = ctypes.WinDLL("gdi32", use_last_error=True)

        u32.IsWindow.argtypes = (wt.HWND,)
        u32.IsWindow.restype = wt.BOOL
        u32.IsWindowVisible.argtypes = (wt.HWND,)
        u32.IsWindowVisible.restype = wt.BOOL
        u32.GetWindowRect.argtypes = (wt.HWND, ctypes.c_void_p)
        u32.GetWindowRect.restype = wt.BOOL
        u32.GetWindowDC.argtypes = (wt.HWND,)
        u32.GetWindowDC.restype = wt.HDC
        u32.ReleaseDC.argtypes = (wt.HWND, wt.HDC)
        u32.ReleaseDC.restype = ctypes.c_int
        u32.PrintWindow.argtypes = (wt.HWND, wt.HDC, wt.UINT)
        u32.PrintWindow.restype = wt.BOOL

        g32.CreateCompatibleDC.argtypes = (wt.HDC,)
        g32.CreateCompatibleDC.restype = wt.HDC
        g32.CreateCompatibleBitmap.argtypes = (wt.HDC, ctypes.c_int, ctypes.c_int)
        g32.CreateCompatibleBitmap.restype = wt.HBITMAP
        g32.SelectObject.argtypes = (wt.HDC, wt.HGDIOBJ)
        g32.SelectObject.restype = wt.HGDIOBJ
        g32.GetDIBits.argtypes = (
            wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT,
            ctypes.c_void_p, ctypes.c_void_p, wt.UINT,
        )
        g32.GetDIBits.restype = ctypes.c_int
        g32.DeleteObject.argtypes = (wt.HGDIOBJ,)
        g32.DeleteObject.restype = wt.BOOL
        g32.DeleteDC.argtypes = (wt.HDC,)
        g32.DeleteDC.restype = wt.BOOL

        _QR_WIN32_LIBS = (u32, g32)
    return _QR_WIN32_LIBS

# U32 scaling
_MAX_U32 = 4294967295

# Heartbeat interval (seconds)
_HEARTBEAT_INTERVAL = 3.0

# User inactivity threshold (seconds) before Companion Mode switches to
# passive keepalive (IdleTimerResetRequested=False + paused Sync* polling),
# allowing CSP's built-in 2-minute work-time auto-pause to trigger normally.
_IDLE_THRESHOLD = 15.0

# Debug logging
_DEBUG = False


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("dwTime", ctypes.c_uint32),
    ]


def _get_system_idle_seconds() -> float:
    """Return seconds elapsed since the last OS mouse/keyboard/stylus input.

    Uses Win32 ``GetLastInputInfo`` + ``GetTickCount`` (32-bit wrap-safe).
    Fails open (returns ``0.0``, meaning active) on non-Windows or if the API
    call is unavailable so color sync is never stuck idle.
    """
    if sys.platform != "win32":
        return 0.0
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return 0.0
        now_ms = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
        elapsed_ms = (now_ms - (lii.dwTime & 0xFFFFFFFF)) & 0xFFFFFFFF
        return elapsed_ms / 1000.0
    except Exception:
        return 0.0


def _is_csp_or_self_foreground() -> bool:
    """True when CSP or Colorink owns the foreground window (fail-open).

    Prevents mouse/keyboard activity in unrelated apps (e.g. a browser) from
    resetting CSP's idle timer while CSP sits in the background.
    """
    if sys.platform != "win32":
        return True
    try:
        import win32gui
        import win32process
        from core.foreground import _resolve_process_exe, identify_drawing_app

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return True
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid or pid == os.getpid():
            return True
        exe = _resolve_process_exe(pid)
        if not exe:
            return True
        return identify_drawing_app(exe_name=exe) == "csp"
    except Exception:
        return True


# ---------------------------------------------------------------------------
# TypedDicts for CSP protocol data
# ---------------------------------------------------------------------------

class QRInfo(TypedDict):
    """QR code connection parameters."""
    host: str
    hosts: NotRequired[list[str]]
    port: int
    password: str
    generation: str


class ColorHSV(TypedDict):
    """Normalized HSV + RGB color from CSP."""
    h: float
    s: float
    v: float
    r: int
    g: int
    b: int
    # True when CSP reports the current drawing color is transparent
    # (IsCurrentColorTransparent). Channel values are meaningless then.
    transparent: bool
    # CSP's active color slot: 0 = main color, 1 = sub color
    # (CurrentColorIndex).
    index: int


class _CSPColorState(TypedDict, total=False):
    """Fields we extract from CSP's SyncColorCircleUIState JSON response.

    Using ``total=False`` so ``.get()`` returns ``ValueType | None`` for
    optional keys — matching the actual JSON shape where only the active
    colour model's fields are present.
    """
    CurrentColorIndex: int
    ColorSelectionModel: str
    HSVColorMainH: int
    HSVColorMainS: int
    HSVColorMainV: int
    HSVColorSubH: int
    HSVColorSubS: int
    HSVColorSubV: int
    HSVColorH: int
    HSVColorS: int
    HSVColorV: int
    HLSColorMainH: int
    HLSColorMainS: int
    HLSColorMainL: int
    HLSColorSubH: int
    HLSColorSubS: int
    HLSColorSubL: int
    IsCurrentColorTransparent: bool


class _SessionData(TypedDict, total=False):
    """Fields persisted in csp_companion_session.json."""
    host: str
    port: int
    password: str
    generation: str


def _log(msg: str) -> None:
    if _DEBUG:
        _logger.info("[CSPCompanion] %s", msg)


# ---------------------------------------------------------------------------
# XOR helpers
# ---------------------------------------------------------------------------

def _xor_cycle(data: bytes, key: bytes) -> bytes:
    """XOR *data* with a cycling *key*."""
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def _xor_hex(text: str, key: bytes) -> str:
    """XOR *text* (UTF-8 bytes) with cycling *key*, return hex string."""
    return _xor_cycle(text.encode("utf-8"), key).hex()


# ---------------------------------------------------------------------------
# QR code URL decoding
# ---------------------------------------------------------------------------

def _prioritize_qr_hosts(ips_str: str) -> list[str]:
    """Parse and rank comma-separated candidate IPs from CSP's QR payload.

    Prefer loopback and standard LAN IPv4 addresses ahead of virtual/VPN TUN
    adapters (e.g. Clash 198.18.0.0/15, link-local 169.254.0.0/16), and append
    127.0.0.1 as a final local fallback.
    """
    raw_hosts = [part.strip() for part in ips_str.split(",") if part.strip()]
    if not raw_hosts:
        return []

    def _rank(ip_text: str) -> int:
        try:
            addr = ipaddress.ip_address(ip_text)
        except ValueError:
            return 5
        if addr.version != 4:
            return 4
        if addr.is_loopback:
            return 0
        if addr.is_link_local:
            return 4
        # RFC 2544 benchmark range (198.18.0.0/15), commonly used by Clash/VPN TUN
        if addr in ipaddress.IPv4Network("198.18.0.0/15"):
            return 4
        if addr in ipaddress.IPv4Network("192.168.0.0/16") or addr in ipaddress.IPv4Network("10.0.0.0/8"):
            return 1
        if addr in ipaddress.IPv4Network("172.16.0.0/12"):
            return 2
        return 3

    ranked = sorted(raw_hosts, key=_rank)
    deduped: list[str] = []
    for h in ranked:
        if h not in deduped:
            deduped.append(h)
    if "127.0.0.1" not in deduped:
        deduped.append("127.0.0.1")
    return deduped


def _decode_qr_url(url: str) -> QRInfo | None:
    """Decode a CSP Companion QR URL into connection parameters.

    URL format: ``https://companion.clip-studio.com/rc/zh-tw?s=<hex>``
    The ``s=`` param is hex-encoded ciphertext XOR'd with REMOTE_KEY.
    Decrypted plaintext is tab-separated: ``ips\tport\tpassword\tgeneration``.
    """
    cleaned = (url or "").strip().strip('"').strip("'")
    if not cleaned:
        return None
    hex_part = ""
    try:
        parsed = urlparse(cleaned)
        qs = parse_qs(parsed.query)
        if qs.get("s"):
            hex_part = qs["s"][0].strip()
    except Exception:
        hex_part = ""
    if not hex_part:
        if "?s=" in cleaned:
            hex_part = cleaned.split("?s=", 1)[1].split("&", 1)[0].strip()
        elif "&s=" in cleaned:
            hex_part = cleaned.split("&s=", 1)[1].split("&", 1)[0].strip()
        else:
            return None
    try:
        raw = bytes.fromhex(hex_part)
        plain = _xor_cycle(raw, _REMOTE_KEY).decode("utf-8", errors="replace")
        parts = plain.split("\t")
        if len(parts) < 4:
            _log(f"QR decode: expected 4 fields, got {len(parts)}: {plain!r}")
            return None
        ips_str, port_str, password, generation = parts[0], parts[1], parts[2], parts[3]
        hosts = _prioritize_qr_hosts(ips_str)
        if not hosts:
            return None
        return {
            "host": hosts[0],
            "hosts": hosts,
            "port": int(port_str),
            "password": password,
            "generation": generation,
        }
    except Exception as exc:
        _log(f"QR decode failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# TCP message framing
# ---------------------------------------------------------------------------

def _build_message(command: str, detail: object, serial: int = 0) -> bytes:
    """Build a single TCP message following CSP's companion wire format.

    Wire format::

        <TYPE:1> <HEADER_PREAMBLE> <RS> $command=<NAME> <RS> $serial=<N> <RS> $detail=<JSON> <RS> <TERM>
    """
    detail_str = json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    body = (
        _HEADER_PREAMBLE
        + _RS
        + f"$command={command}".encode("utf-8")
        + _RS
        + f"$serial={serial}".encode("utf-8")
        + _RS
        + f"$detail={detail_str}".encode("utf-8")
        + _RS
    )
    return bytes([_TYPE_CLIENT]) + body + _TERM


def _parse_messages(data: bytes) -> list[tuple[int, str, str]]:
    """Parse one or more CSP companion messages from raw TCP bytes.

    Returns list of ``(type_byte, command_name, detail_json_str)`` tuples.
    Coalesced records (multiple messages in one recv() chunk) are handled.
    """
    if not data:
        return []
    # Split on TERM byte
    raw_msgs = data.split(_TERM)
    results: list[tuple[int, str, str]] = []
    for raw in raw_msgs:
        if not raw or len(raw) < 2:
            continue
        type_byte = raw[0]
        body = raw[1:]
        # Strip any leading RS from the body end (detail field ends with RS)
        body = body.rstrip(_RS)

        command = ""
        detail = ""
        for part in body.split(_RS):
            part_str = part.decode("utf-8", errors="replace")
            if part_str.startswith("$command="):
                command = part_str[len("$command="):]
            elif part_str.startswith("$serial="):
                pass  # Ignored
            elif part_str.startswith("$detail="):
                detail = part_str[len("$detail="):]
            # Skip preamble and unknown fields
        results.append((type_byte, command, detail))
    return results


# ---------------------------------------------------------------------------
# HSV <-> RGB conversion with CSP uint32 scaling
# ---------------------------------------------------------------------------

def _hsv_to_rgb_u32(h_u32: int, s_u32: int, v_u32: int) -> tuple[int, int, int]:
    """Convert CSP's uint32-scaled HSV to 8-bit RGB."""
    h = (h_u32 / _MAX_U32) * 360.0
    s = s_u32 / _MAX_U32
    v = v_u32 / _MAX_U32

    h = h % 360.0
    c = v * s
    x = c * (1.0 - abs((h / 60.0) % 2.0 - 1.0))
    m = v - c

    if h < 60:
        r1, g1, b1 = c, x, 0.0
    elif h < 120:
        r1, g1, b1 = x, c, 0.0
    elif h < 180:
        r1, g1, b1 = 0.0, c, x
    elif h < 240:
        r1, g1, b1 = 0.0, x, c
    elif h < 300:
        r1, g1, b1 = x, 0.0, c
    else:
        r1, g1, b1 = c, 0.0, x

    return (
        max(0, min(255, round((r1 + m) * 255.0))),
        max(0, min(255, round((g1 + m) * 255.0))),
        max(0, min(255, round((b1 + m) * 255.0))),
    )


def _rgb_to_hsv_u32(r: int, g: int, b: int) -> tuple[int, int, int]:
    """Convert 8-bit RGB to CSP's uint32-scaled HSV."""
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    cmax = max(rf, gf, bf)
    cmin = min(rf, gf, bf)
    delta = cmax - cmin

    if delta < 1e-9:
        h_f = 0.0
    elif cmax == rf:
        h_f = 60.0 * (((gf - bf) / delta) % 6.0)
    elif cmax == gf:
        h_f = 60.0 * (((bf - rf) / delta) + 2.0)
    else:
        h_f = 60.0 * (((rf - gf) / delta) + 4.0)

    if h_f < 0:
        h_f += 360.0

    s_f = 0.0 if cmax < 1e-9 else delta / cmax
    v_f = cmax

    return (
        max(0, min(_MAX_U32, round((h_f / 360.0) * _MAX_U32))),
        max(0, min(_MAX_U32, round(s_f * _MAX_U32))),
        max(0, min(_MAX_U32, round(v_f * _MAX_U32))),
    )


# ---------------------------------------------------------------------------
# CSPCompanionSync — the main backend class
# ---------------------------------------------------------------------------

class CSPCompanionSync:
    """TCP client for CSP's built-in Companion Mode color sync.

    Implements the same contract as CSPSync / PhotoshopSync / SAI2Sync /
    UDMSync so it can be dropped into MemorySyncThread unchanged:
    ``connect()``, ``get_color()``, ``set_color()``, ``status()``,
    ``set_version()``, ``dump()``.
    """

    def __init__(self) -> None:
        self._sock_lock = threading.RLock()
        self._sock: socket.socket | None = None
        self._recv_buf: bytes = b""
        self._serial: int = 0
        self._connected: bool = False
        self._aborting: bool = False
        self._last_heartbeat: float = 0.0
        self._was_idle: bool = False
        self._last_local_activity: float = 0.0
        self._host: str = ""
        self._candidate_hosts: list[str] = []
        self._port: int = 0
        self._password: str = ""
        self._generation: str = "G#1:2022.12"
        # 最近写入颜色去重缓存——按槽位（color_index）独立存储：主槽写过的
        # 颜色再次写副槽必须照常发送 SetCurrentColor，否则 CSP 副槽不更新。
        self._current_color: dict[int, dict[str, int]] = {}
        self._last_status: dict[str, bool | str | int | None] = {"connected": False}
        self._last_hue_u32: int = 0     # survives grayscale writes
        self._last_sat_u32: int = 0     # survives black writes

        # Backend contract fields
        self.current_version: str = "auto"
        self.process_name: str = "CLIPStudioPaint.exe"
        self.pid: int | None = None
        self.pm: None = None  # Compat with CSPSync attribute checks
        self.last_error: str = ""
        self.consecutive_failures: int = 0
        self.ever_connected: bool = False

        # Load saved session for fast reconnect
        self._load_session()

    # ------------------------------------------------------------------
    # Session persistence
    # ------------------------------------------------------------------

    @staticmethod
    def _session_path() -> str:
        """Path to session.json in user data directory."""
        appdata = os.environ.get("APPDATA", "")
        if not appdata:
            appdata = os.path.expanduser("~")
        d = os.path.join(appdata, "Colorink")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, "csp_companion_session.json")

    def _load_session(self) -> None:
        path = self._session_path()
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data: _SessionData = json.load(f)
                self._host = data.get("host", "")
                self._port = int(data.get("port", 0))
                self._password = data.get("password", "")
                self._generation = data.get("generation", "G#1:2022.12")
                _log(f"Session loaded: {self._host}:{self._port}")
            except Exception as exc:
                _log(f"Session load failed: {exc}")

    def _save_session(self) -> None:
        path = self._session_path()
        tmp_path: str | None = None
        try:
            parent = os.path.dirname(path) or "."
            os.makedirs(parent, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=parent,
                prefix=".csp_companion_session_",
                suffix=".tmp",
                delete=False,
            ) as f:
                tmp_path = f.name
                json.dump({
                    "host": self._host,
                    "port": self._port,
                    "password": self._password,
                    "generation": self._generation,
                }, f, ensure_ascii=False, indent=2)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            os.replace(tmp_path, path)
            tmp_path = None
            _log("Session saved.")
        except Exception as exc:
            _log(f"Session save failed: {exc}")
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def clear_session(self) -> bool:
        """Disconnect and erase both in-memory and persisted Companion pairing."""
        self._disconnect()
        self._host = ""
        self._port = 0
        self._password = ""
        self._candidate_hosts = []
        self.consecutive_failures = 0
        self.ever_connected = False
        self.last_error = ""
        path = self._session_path()
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError as exc:
                _log(f"Session clear failed: {exc}")
        _log("Session cleared.")
        return True

    # ------------------------------------------------------------------
    # QR code scanning (optional — requires pyzbar + Pillow)
    # ------------------------------------------------------------------

    @staticmethod
    def is_qr_scan_available() -> bool:
        """Return True when mss, Pillow and pyzbar can be imported."""
        try:
            import mss  # noqa: F401
            from PIL import Image  # noqa: F401
            from pyzbar.pyzbar import decode  # noqa: F401
            return True
        except ImportError:
            return False

    @staticmethod
    def _decode_qr_from_image(img, zbar_decode) -> QRInfo | None:
        def _try(candidate) -> QRInfo | None:
            for code in zbar_decode(candidate):
                url = code.data.decode("utf-8", errors="replace")
                _log(f"QR found: {url[:80]}...")
                info = _decode_qr_url(url)
                if info:
                    return info
            return None

        info = _try(img)
        if info:
            return info

        # Fallback preprocessing for tiny, low-contrast, or tight-cropped QR images
        try:
            from PIL import Image as _PILImage
            from PIL import ImageOps

            gray = ImageOps.autocontrast(img.convert("L"))
            info = _try(gray)
            if info:
                return info

            w, h = gray.size
            if 0 < w <= 1600 and 0 < h <= 1600:
                padded = ImageOps.expand(gray, border=16, fill=255)
                if min(w, h) < 420:
                    resample = getattr(
                        getattr(_PILImage, "Resampling", _PILImage), "NEAREST", 0
                    )
                    padded = padded.resize((padded.width * 2, padded.height * 2), resample)
                info = _try(padded)
                if info:
                    return info
        except Exception:
            pass
        return None

    @staticmethod
    def scan_qr_from_image(img) -> QRInfo | None:
        """Decode a CSP Companion QR code directly from a PIL Image."""
        if img is None:
            return None
        try:
            from pyzbar.pyzbar import decode as zbar_decode
        except ImportError:
            _log("QR image decode skipped: install pyzbar")
            return None
        try:
            return CSPCompanionSync._decode_qr_from_image(img, zbar_decode)
        except Exception as exc:
            _log(f"QR image decode error: {exc}")
            return None

    @staticmethod
    def scan_qr_from_hwnd(hwnd: int) -> QRInfo | None:
        """Capture a specific Win32 window bitmap via PrintWindow and scan for QR.

        Captures without hiding Colorink windows or waiting for DWM repaints,
        dramatically shrinking the capture latency for short-lived CSP dialogs.
        Returns ``None`` on non-Windows, invalid HWNDs, blank captures, or miss.
        """
        if sys.platform != "win32" or not hwnd:
            return None
        try:
            from PIL import Image
            from pyzbar.pyzbar import decode as zbar_decode
        except ImportError:
            return None

        user32, gdi32 = _get_qr_win32_libs()
        if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
            return None

        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_uint32),
                ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32),
                ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32),
            ]

        rect = _RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w < 50 or h < 50 or w > 4096 or h > 4096:
            return None

        win_dc = None
        mem_dc = None
        bmp = None
        old_obj = None
        try:
            win_dc = user32.GetWindowDC(hwnd)
            if not win_dc:
                return None
            mem_dc = gdi32.CreateCompatibleDC(win_dc)
            if not mem_dc:
                return None
            bmp = gdi32.CreateCompatibleBitmap(win_dc, w, h)
            if not bmp:
                return None
            old_obj = gdi32.SelectObject(mem_dc, bmp)
            # PW_RENDERFULLCONTENT (0x2) captures DWM-composited/WebView content too.
            ok = bool(user32.PrintWindow(hwnd, mem_dc, 0x00000002))
            if not ok:
                ok = bool(user32.PrintWindow(hwnd, mem_dc, 0))
            if not ok:
                return None

            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h  # top-down DIB
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0  # BI_RGB
            buf = ctypes.create_string_buffer(w * h * 4)
            lines = gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
            if lines <= 0:
                return None
            img = Image.frombytes("RGB", (w, h), buf.raw, "raw", "BGRX")
            return CSPCompanionSync._decode_qr_from_image(img, zbar_decode)
        except Exception as exc:
            _log(f"PrintWindow QR scan skipped: {exc}")
            return None
        finally:
            if mem_dc and old_obj:
                try:
                    gdi32.SelectObject(mem_dc, old_obj)
                except Exception:
                    pass
            if bmp:
                try:
                    gdi32.DeleteObject(bmp)
                except Exception:
                    pass
            if mem_dc:
                try:
                    gdi32.DeleteDC(mem_dc)
                except Exception:
                    pass
            if win_dc:
                try:
                    user32.ReleaseDC(hwnd, win_dc)
                except Exception:
                    pass

    @staticmethod
    def scan_qr_code(
        target_rect: tuple[int, int, int, int] | None = None,
    ) -> QRInfo | None:
        """Capture the screen and scan for CSP's companion QR code.

        When *target_rect* ``(left, top, right, bottom)`` is provided, that
        region is scanned first before falling back to all attached monitors.

        Returns ``{"host": ..., "port": ..., "password": ..., "generation": ...}``
        on success, ``None`` if no QR found or dependencies missing.
        """
        try:
            import mss
            from PIL import Image
            from pyzbar.pyzbar import decode as zbar_decode
        except ImportError:
            _log("QR scan skipped: install mss + pyzbar + Pillow")
            return None

        try:
            with mss.mss() as sct:
                if target_rect is not None:
                    tl, tt, tr, tb = target_rect
                    if tr > tl and tb > tt:
                        try:
                            pad = 8
                            region = {
                                "left": int(tl - pad),
                                "top": int(tt - pad),
                                "width": int((tr - tl) + pad * 2),
                                "height": int((tb - tt) + pad * 2),
                            }
                            shot = sct.grab(region)
                            img = Image.frombytes(
                                "RGB", shot.size, shot.bgra, "raw", "BGRX"
                            )
                            info = CSPCompanionSync._decode_qr_from_image(img, zbar_decode)
                            if info:
                                return info
                        except Exception as exc:
                            _log(f"QR target-rect grab skipped: {exc}")

                monitors = sct.monitors[1:] if len(sct.monitors) > 1 else sct.monitors
                for monitor in monitors:
                    screenshot = sct.grab(monitor)
                    img = Image.frombytes(
                        "RGB", screenshot.size, screenshot.bgra, "raw", "BGRX"
                    )
                    info = CSPCompanionSync._decode_qr_from_image(img, zbar_decode)
                    if info:
                        return info
        except Exception as exc:
            _log(f"QR scan error: {exc}")
        return None

    @staticmethod
    def decode_qr_text(url: str) -> QRInfo | None:
        """Decode a CSP companion QR URL string directly (no camera needed).

        If you can read CSP's QR text (shown alongside the QR code in CSP's
        dialog), pass it here.
        """
        return _decode_qr_url(url)

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def connect(self, host: str = "", port: int = 0, password: str = "",
                generation: str = "") -> bool:
        """Connect to CSP's Companion Mode TCP server.

        If *host*/*port*/*password* are provided, use them directly.
        Otherwise, attempt reconnection with the saved session.
        """
        if getattr(self, "_aborting", False):
            return False

        if host:
            self._host = host
            self._port = int(port)
            self._password = password
            if generation:
                self._generation = generation

        if not self._host or not self._port or not self._password:
            _log("connect: no session info — scan QR or provide manual params")
            self.last_error = "no_session"
            return False

        # If already connected, check if still alive
        if self._connected and self._sock is not None:
            try:
                self._send_heartbeat(reset_idle=self._is_user_active())
                return True
            except Exception:
                self._disconnect()

        try:
            candidates: list[str] = [self._host]
            extra_hosts = getattr(self, "_candidate_hosts", None) or []
            if extra_hosts and self._host in extra_hosts:
                for cand in extra_hosts:
                    if cand and cand not in candidates:
                        candidates.append(cand)

            sock: socket.socket | None = None
            last_exc: Exception | None = None
            per_host_timeout = 0.8 if len(candidates) > 1 else 1.2
            for cand_host in candidates:
                if getattr(self, "_aborting", False):
                    self._disconnect()
                    return False
                _log(f"Connecting to {cand_host}:{self._port}...")
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                with self._sock_lock:
                    if getattr(self, "_aborting", False):
                        try:
                            s.close()
                        except Exception:
                            pass
                        self._disconnect()
                        return False
                    self._sock = s
                s.settimeout(per_host_timeout)
                try:
                    s.connect((cand_host, self._port))
                    self._host = cand_host
                    sock = s
                    break
                except Exception as exc:
                    last_exc = exc
                    try:
                        s.close()
                    except Exception:
                        pass
                    with self._sock_lock:
                        if self._sock is s:
                            self._sock = None
                    continue

            if sock is None:
                raise last_exc or OSError("connect failed")
            if getattr(self, "_aborting", False):
                self._disconnect()
                return False
            sock.settimeout(0.5)  # Non-blocking-ish for polling
            self._recv_buf = b""
            self._serial = 0

            # Try reconnection marker first; if it fails, do fresh auth
            if not self._try_reconnect():
                if getattr(self, "_aborting", False) or not self._authenticate():
                    _log("connect: auth failed")
                    self.last_error = "auth_failed"
                    self.consecutive_failures = getattr(self, "consecutive_failures", 0) + 1
                    self._disconnect()
                    return False

            if getattr(self, "_aborting", False):
                self._disconnect()
                return False

            # Activation ritual
            self._activate()

            self._connected = True
            self._last_heartbeat = time.time()
            self._last_local_activity = time.time()
            self._was_idle = False
            self.last_error = ""
            self.consecutive_failures = 0
            self.ever_connected = True
            self._save_session()
            _log("connect: OK")
            return True

        except Exception as exc:
            _log(f"connect failed: {exc}")
            self.last_error = "timeout" if isinstance(exc, socket.timeout) else "connect_failed"
            self.consecutive_failures = getattr(self, "consecutive_failures", 0) + 1
            self._disconnect()
            return False

    def abort(self) -> None:
        """Abort any in-flight blocking socket operation immediately (thread-safe)."""
        with self._sock_lock:
            self._aborting = True
            self._disconnect()

    def reset_abort(self) -> None:
        """Clear the abort flag so future connections can proceed."""
        with self._sock_lock:
            self._aborting = False

    def _disconnect(self) -> None:
        with self._sock_lock:
            self._connected = False
            sock = self._sock
            self._sock = None
            self._recv_buf = b""
            self._current_color = {}
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

    def _try_reconnect(self) -> bool:
        """Attempt reconnection with the saved session marker.

        CSP accepts ``reconnect_marker`` as currentAuthToken and the
        existing password as newAuthToken for session resumption.
        """
        if not self._password or getattr(self, "_aborting", False):
            return False
        try:
            curr_token = _xor_hex(
                _RECONNECT_MARKER.decode("utf-8", errors="replace"), _AUTH_KEY
            )
            new_token = _xor_hex(self._password, _AUTH_KEY)
            self._send_raw(_build_message("Authenticate", [
                self._generation,
                curr_token,
                new_token,
            ]))
            msgs = self._recv_messages(timeout=1.5)
            for _type, _cmd, _detail in msgs:
                if _type == _TYPE_SUCCESS and _cmd == "Authenticate":
                    _log("Reconnect: OK")
                    return True
            if getattr(self, "_aborting", False):
                self._disconnect()
                return False
            _log("Reconnect: server rejected marker, falling back to fresh auth")
            # Reconnect failed — close and reopen for fresh auth
            self._disconnect()
            if getattr(self, "_aborting", False):
                return False
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._sock = sock
            sock.settimeout(2.0)
            sock.connect((self._host, self._port))
            if getattr(self, "_aborting", False):
                self._disconnect()
                return False
            sock.settimeout(0.5)
            self._recv_buf = b""
        except Exception as exc:
            _log(f"Reconnect attempt failed: {exc}")
            self._disconnect()
        return False

    def _authenticate(self) -> bool:
        """Perform fresh authentication with CSP."""
        if getattr(self, "_aborting", False):
            return False
        try:
            curr_token = _xor_hex(self._password, _AUTH_KEY)
            new_token = _xor_hex(self._password, _AUTH_KEY)
            self._send_raw(_build_message("Authenticate", [
                self._generation,
                curr_token,
                new_token,
            ]))
            msgs = self._recv_messages(timeout=2.0)
            for _type, _cmd, _detail in msgs:
                if _type == _TYPE_SUCCESS and _cmd == "Authenticate":
                    _log("Auth: OK")
                    return True
                elif _type == _TYPE_ERROR:
                    try:
                        err = json.loads(_detail)
                        _log(f"Auth error: {err}")
                    except Exception:
                        _log(f"Auth error (raw): {_detail}")
            _log("Auth: no success response")
        except Exception as exc:
            _log(f"Auth exception: {exc}")
        return False

    def _activate(self) -> None:
        """Send activation ritual after successful auth.

        CSP requires a specific sequence of commands to enable full
        bidirectional sync.
        """
        self._send_heartbeat()
        self._send_raw(_build_message("GetModifyKeyString", {
            "CtrlPushed": False,
            "AltPushed": False,
            "ShiftPushed": False,
        }))
        self._send_raw(_build_message("GetServerSelectedTabKind", {}))
        self._send_raw(_build_message("SetServerSelectedTabKind", {}))
        self._send_heartbeat()
        _log("Activation ritual done")

    def _is_user_active(self) -> bool:
        """True when the user is actively interacting with CSP or Colorink.

        Returns False once there has been no input for ``_IDLE_THRESHOLD``
        seconds, or when another unrelated app is in the foreground (unless
        Colorink itself just wrote a color).
        """
        if time.time() - getattr(self, "_last_local_activity", 0.0) < _IDLE_THRESHOLD:
            return True
        if _get_system_idle_seconds() >= _IDLE_THRESHOLD:
            return False
        return _is_csp_or_self_foreground()

    def _send_heartbeat(self, reset_idle: bool = True) -> None:
        """Send TellHeartbeat, optionally resetting CSP's idle timer.

        When actively syncing, ``IdleTimerResetRequested: true`` keeps CSP
        returning full Sync* payloads. While the user is idle (or away in
        another app), sending ``IdleTimerResetRequested: false`` keeps the TCP
        session alive without preventing CSP's 2-minute work-time auto-pause.
        """
        self._send_raw(_build_message("TellHeartbeat", {
            "IdleTimerResetRequested": bool(reset_idle),
        }))

    def _ensure_heartbeat(self, *, force_reset_idle: bool = False) -> bool:
        """Send heartbeat if interval has elapsed (or waking up from idle).

        Returns whether the user is currently active.
        """
        active = True if force_reset_idle else self._is_user_active()
        was_idle = getattr(self, "_was_idle", False)
        waking_up = active and was_idle
        self._was_idle = not active

        if self._connected and (
            waking_up or time.time() - self._last_heartbeat > _HEARTBEAT_INTERVAL
        ):
            try:
                self._send_heartbeat(reset_idle=active)
                self._last_heartbeat = time.time()
            except Exception:
                self.last_error = "disconnected"
                self._disconnect()
        return active

    # ------------------------------------------------------------------
    # Raw I/O
    # ------------------------------------------------------------------

    def _send_raw(self, data: bytes) -> None:
        sock = self._sock
        if sock is None or getattr(self, "_aborting", False):
            raise ConnectionError("Not connected")
        sock.sendall(data)

    def _recv_messages(self, timeout: float = 0.5) -> list[tuple[int, str, str]]:
        """Read and parse available messages from the socket.

        Non-blocking within *timeout*; returns all parsed messages.
        Always parses any buffered data (even on timeout / no new data).
        """
        sock = self._sock
        if sock is None or getattr(self, "_aborting", False):
            return []
        try:
            sock.settimeout(timeout)
            chunk = sock.recv(65536)
        except socket.timeout:
            chunk = None
        except Exception as exc:
            _log(f"recv error: {exc}")
            self._connected = False
            return []
        if getattr(self, "_aborting", False):
            return []
        # A graceful close by the peer (user closed CSP's "connect smartphone"
        # dialog, CSP exited) arrives as an empty recv, NOT as an exception.
        # Falling through as "no data" left _connected True, so status() kept
        # reporting a healthy link and every read silently returned None until
        # a later heartbeat sendall finally raised — and the dead socket was
        # never closed. Treat EOF as the disconnect it is.
        if chunk == b"":
            _log("recv: peer closed the connection (EOF)")
            self._disconnect()
            return []
        # Always drain any additional fragments, then parse whatever we have.
        chunk = chunk or b""
        eof_seen = False
        try:
            if chunk:
                self._recv_buf += chunk
                if len(self._recv_buf) > _MAX_RECV_BUF:
                    _log(f"recv: buffer exceeded {_MAX_RECV_BUF} bytes — disconnecting")
                    self._disconnect()
                    return []
            # Collect any remaining fragmented TCP data non-blockingly without stalling
            while True:
                sock = self._sock
                if sock is None or getattr(self, "_aborting", False):
                    break
                rlist, _, _ = select.select([sock], [], [], 0)
                if not rlist:
                    break
                more = sock.recv(65536)
                if not more:
                    _log("recv: peer closed the connection during drain (EOF)")
                    eof_seen = True
                    break
                self._recv_buf += more
                if len(self._recv_buf) > _MAX_RECV_BUF:
                    _log(f"recv: buffer exceeded {_MAX_RECV_BUF} bytes — disconnecting")
                    self._disconnect()
                    return []
        except Exception:
            pass  # Best-effort drain; parse what we already have

        # Parse only complete TERM-delimited frames; preserve any trailing partial
        # fragment for the next recv() and handle leading/consecutive empty TERMs.
        last_term = self._recv_buf.rfind(_TERM)
        if last_term >= 0:
            complete = self._recv_buf[:last_term + 1]
            self._recv_buf = self._recv_buf[last_term + 1:]
            msgs = _parse_messages(complete)
        else:
            msgs = []
        if eof_seen:
            self._disconnect()
        return msgs

    # ------------------------------------------------------------------
    # Color I/O — the public API
    # ------------------------------------------------------------------

    def get_color(self) -> dict[str, int] | None:
        """Read CSP's current brush color, returning 8-bit RGB.

        For native HSV (no precision loss), use :meth:`get_color_hsv`.
        """
        hsv = self.get_color_hsv()
        if hsv is None:
            return None
        return {"r": hsv["r"], "g": hsv["g"], "b": hsv["b"]}

    def get_color_hsv(self) -> ColorHSV | None:
        """Read CSP's brush color, returning native HSV + RGB.

        Uses ``SyncColorCircleUIState`` — the canonical read command per
        the CSP Companion Protocol (PROTOCOL.md).  A deliberately stale
        (all-zero) state is sent in the request detail so that CSP always
        detects a diff and returns the **full** current color payload.
        """
        if not self._connected:
            if not self.connect():
                return None

        # Drain any lingering activation/heartbeat responses before sending our
        # color request. (LumaPaletteCSP does this inside activate() itself;
        # we defer it here to keep the activation fast.)
        stale_msgs = self._recv_messages(timeout=0.05)
        if stale_msgs:
            _log(f"get_color_hsv: drained {len(stale_msgs)} stale msgs before request")

        active = self._ensure_heartbeat()
        if not self._connected or not active:
            return None

        try:
            # SyncColorCircleUIState is *the* read command (not GetCurrentColor).
            # Send zero stale-state to force CSP to return full current color.
            # Ref: LumaPaletteCSP PROTOCOL.md § "Stale-state request trick"
            self._send_raw(_build_message("SyncColorCircleUIState", {
                "IsManipulating": False,
                "HSVColorMainH": 0,
                "HSVColorMainS": 0,
                "HSVColorMainV": 0,
                "CurrentColorIndex": 0,
                "ColorSelectionModel": "HSV",
            }))

            # Read with retries: CSP may take a moment to process the request.
            hsv = None
            for attempt in range(3):
                msgs = self._recv_messages(timeout=0.3)
                if msgs and _DEBUG:
                    cmds = [m[1] for m in msgs]
                    _log(f"get_color_hsv attempt {attempt}: recv {len(msgs)} msgs: {cmds}")
                hsv = self._parse_color_response_hsv(msgs)
                if hsv is not None:
                    break

            if hsv:
                _log(f"get_color_hsv: H={hsv['h']:.1f} S={hsv['s']:.1f} V={hsv['v']:.1f} → RGB=[{hsv['r']}, {hsv['g']}, {hsv['b']}]")
                # Keep the per-slot write-dedup cache synchronized with CSP's
                # externally polled color so re-writing a previously sent color
                # after an external pick is never silently dropped.
                idx = int(hsv.get("index", 0))
                self._current_color[idx] = {
                    "r": int(hsv["r"]),
                    "g": int(hsv["g"]),
                    "b": int(hsv["b"]),
                    "transparent": int(bool(hsv.get("transparent", False))),
                }
                # Update hue/sat memory so zero-saturation writes preserve the
                # current hue (set_color falls back to _last_hue_u32 for gray).
                if hsv["s"] > 0.5:
                    self._last_hue_u32 = int(hsv["h"] / 360.0 * _MAX_U32)
                    self._last_sat_u32 = int(hsv["s"] / 100.0 * _MAX_U32)
            elif _DEBUG:
                _log("get_color_hsv: no color in response after 3 attempts")
            return hsv
        except Exception as exc:
            _log(f"get_color error: {exc}")
            self._disconnect()
            return None

    def _parse_color_response_hsv(self, msgs: list[tuple[int, str, str]]) -> ColorHSV | None:
        """Extract native HSV + RGB from SyncColorCircleUIState response.

        CSP can be in either HSV or HLS colour model — the response fields
        and their prefixes differ.  We normalise everything to HSV + 8-bit
        RGB for the rest of the app.
        """
        for _type, _cmd, detail_json in msgs:
            if _cmd in ("SyncColorCircleUIState", "SetCurrentColor"):
                try:
                    d: _CSPColorState = json.loads(detail_json)
                    if not d or d == {}:
                        continue
                    idx = d.get("CurrentColorIndex", 0)
                    model = d.get("ColorSelectionModel", "HSV")

                    if model == "HLS":
                        return self._parse_hls_response(d, idx)
                    else:
                        return self._parse_hsv_response(d, idx)
                except Exception as exc:
                    _log(f"Parse color response error: {exc}")
        return None

    def _parse_hsv_response(self, d: _CSPColorState, idx: int) -> ColorHSV | None:
        """Parse HSV-color-model response from CSP."""
        if idx == 0:
            primary_keys = ("HSVColorMainH", "HSVColorMainS", "HSVColorMainV")
        else:
            primary_keys = ("HSVColorSubH", "HSVColorSubS", "HSVColorSubV")
        fallback_keys = ("HSVColorH", "HSVColorS", "HSVColorV")
        if not any(k in d for k in primary_keys) and not any(k in d for k in fallback_keys):
            return None
        if any(k in d for k in primary_keys):
            h_u32 = d.get(primary_keys[0], d.get("HSVColorH", 0))
            s_u32 = d.get(primary_keys[1], d.get("HSVColorS", 0))
            v_u32 = d.get(primary_keys[2], d.get("HSVColorV", 0))
        else:
            h_u32 = d.get("HSVColorH", 0)
            s_u32 = d.get("HSVColorS", 0)
            v_u32 = d.get("HSVColorV", 0)
        h_deg = (h_u32 / _MAX_U32) * 360.0
        s_pct = (s_u32 / _MAX_U32) * 100.0
        v_pct = (v_u32 / _MAX_U32) * 100.0
        r, g, b = _hsv_to_rgb_u32(h_u32, s_u32, v_u32)
        return {"h": h_deg, "s": s_pct, "v": v_pct,
                "r": r, "g": g, "b": b,
                "transparent": bool(d.get("IsCurrentColorTransparent", False)),
                "index": idx}

    def _parse_hls_response(self, d: _CSPColorState, idx: int) -> ColorHSV | None:
        """Parse HLS-color-model response from CSP, convert to HSV+RGB.

        Uses the direct HLS→HSV formula (no RGB intermediate):
          V = L + S_hls × min(L, 1−L)
          S_hsv = 2 × (1 − L/V)   (V > 0)
          H is identical in both models.
        """
        if idx == 0:
            keys = ("HLSColorMainH", "HLSColorMainL", "HLSColorMainS")
        else:
            keys = ("HLSColorSubH", "HLSColorSubL", "HLSColorSubS")
        # Skip responses that carry no HLS fields at all (CSP reported the HLS
        # model but sent an unrelated payload). Testing the VALUES for all-zero
        # instead would discard pure black, which in HLS is exactly
        # H=0, L=0, S=0 — black then never reached the UI while CSP's colour
        # wheel was in HLS mode. The HSV parser makes the same distinction.
        if not any(k in d for k in keys):
            return None
        h_u32 = d.get(keys[0], 0)
        l_u32 = d.get(keys[1], 0)
        s_u32 = d.get(keys[2], 0)
        # CSP uint32 → 0..1
        h_norm = h_u32 / _MAX_U32
        l_norm = l_u32 / _MAX_U32
        s_hls  = s_u32 / _MAX_U32
        # Direct HLS→HSV
        v_norm = l_norm + s_hls * min(l_norm, 1.0 - l_norm)
        if v_norm > 0.0:
            s_hsv = 2.0 * (1.0 - l_norm / v_norm)
        else:
            s_hsv = 0.0
        # HSV → RGB via existing uint32 pipeline
        h_u32_out = int(h_norm * _MAX_U32)
        s_u32_out = int(s_hsv  * _MAX_U32)
        v_u32_out = int(v_norm * _MAX_U32)
        r, g, b = _hsv_to_rgb_u32(h_u32_out, s_u32_out, v_u32_out)
        _log(f"parse_hls: HLS=({h_norm*360:.1f}°,{l_norm*100:.1f}%,{s_hls*100:.1f}%) → HSV=({h_norm*360:.1f}°,{s_hsv*100:.1f}%,{v_norm*100:.1f}%) → RGB=[{r},{g},{b}]")
        return {"h": h_norm * 360.0,
                "s": s_hsv  * 100.0,
                "v": v_norm * 100.0,
                "r": r, "g": g, "b": b,
                "transparent": bool(d.get("IsCurrentColorTransparent", False)),
                "index": idx}

    def set_color(self, r: int, g: int, b: int, hsv_u32: tuple[int, int, int] | None = None,
                  transparent: bool = False, color_index: int = 0) -> bool:
        """Write a color to CSP's brush via Companion protocol.

        If *hsv_u32* ``(h, s, v)`` is provided (all uint32-scaled), those
        values are used directly instead of converting from RGB.  This
        preserves saturation when V=0 (black RGB carries no S info).

        When *transparent* is ``True`` the ``IsColorTransparent`` flag is
        set on the wire, switching CSP's current drawing color to
        transparent (the channel values are then ignored by CSP).

        *color_index* selects the target slot: 0 = main color, 1 = sub
        color.
        """
        if not self._connected:
            if not self.connect():
                return False

        self._last_local_activity = time.time()
        self._ensure_heartbeat(force_reset_idle=True)
        if not self._connected:
            return False

        # Skip if same as last set color for THIS slot (dedup is per-slot:
        # a single shared cache would wrongly suppress the sub-slot write
        # when both slots are set to the same RGB).
        # But always send when explicit HSV is provided — the RGB may
        # be identical (e.g., black) while the HSV values changed.
        # Transparent requests must always go through: the flag changed
        # even when the RGB payload did not. That cuts BOTH ways — the
        # cache therefore also remembers the transparent flag, because
        # toggling transparency never changes the slot's RGB. Without it a
        # transparent→opaque clear (transparent tile toggled off, or an
        # fg/bg swatch click restoring an opaque slot) matched the cached
        # RGB and returned early, so CSP kept IsColorTransparent=ON and the
        # next poll snapped the UI tile straight back to transparent.
        if not transparent and hsv_u32 is None:
            cr = self._current_color.get(color_index)
            if (cr is not None and cr["r"] == r and cr["g"] == g and cr["b"] == b
                    and not cr.get("transparent")):
                return True

        try:
            if hsv_u32 is not None:
                h_u32, s_u32, v_u32 = hsv_u32
            else:
                h_u32, s_u32, v_u32 = _rgb_to_hsv_u32(r, g, b)

            # Preserve hue when saturation drops to ~0 (grayscale).
            # Only needed when hue was derived from RGB (h=0 for gray).
            # If the caller passed explicit hsv_u32, trust their hue.
            if s_u32 >= _MAX_U32 * 0.005:
                self._last_hue_u32 = h_u32
            elif hsv_u32 is None:
                h_u32 = self._last_hue_u32

            # Preserve saturation when value drops to ~0 (black).
            # rgb_to_hsv returns s=0 for black — unless the caller
            # passed explicit HSV values (user actively changed S).
            if v_u32 >= _MAX_U32 * 0.005:
                self._last_sat_u32 = s_u32
            elif hsv_u32 is None:
                s_u32 = self._last_sat_u32
            elif hsv_u32 is not None:
                # CSP reads explicit hue and saturation directly at V=0.
                self._last_sat_u32 = s_u32

            self._send_raw(_build_message("SetCurrentColor", {
                "ColorSpaceKind": "HSV",
                "IsColorTransparent": bool(transparent),
                "HSVColorH": h_u32,
                "HSVColorS": s_u32,
                "HSVColorV": v_u32,
                "ColorIndex": int(color_index),
            }))
            _ = self._recv_messages(timeout=0.2)
            self._current_color[color_index] = {
                "r": r, "g": g, "b": b, "transparent": int(bool(transparent)),
            }
            _log(f"set_color: RGB=[{r}, {g}, {b}] transparent={transparent} index={color_index} -> H={h_u32} S={s_u32} V={v_u32}")
            return True
        except Exception as exc:
            _log(f"set_color error: {exc}")
            self._disconnect()
            return False

    # ------------------------------------------------------------------
    # Status / introspection
    # ------------------------------------------------------------------

    def status(self) -> dict[str, bool | str | int | None]:
        if not self._connected:
            # Try reconnecting once
            _ = self.connect()
        return self.status_lite()

    def status_lite(self) -> dict[str, bool | str | int | None]:
        """Return connection status without triggering a blocking connect()."""
        return {
            "connected": self._connected,
            "host": self._host if self._connected else None,
            "port": self._port if self._connected else None,
            "version": self.current_version,
            "processName": self.process_name,
            "hasSession": self._has_session(),
            "consecutiveFailures": getattr(self, "consecutive_failures", 0),
            "everConnected": getattr(self, "ever_connected", False),
            "lastError": getattr(self, "last_error", ""),
        }

    def needs_reconnect(self) -> bool:
        """True when a saved session failed to connect or dropped unexpectedly."""
        if self._connected or not self._has_session():
            return False
        return bool(
            getattr(self, "ever_connected", False)
            or getattr(self, "last_error", "") == "auth_failed"
            or getattr(self, "consecutive_failures", 0) >= 2
        )

    def reset_reconnect_tracking(self) -> None:
        """Clear accumulated failure counters before a fresh reconnect cycle."""
        self.consecutive_failures = 0
        self.last_error = ""

    def set_version(self, version: str) -> bool:
        version = str(version or "auto").strip()
        if version == self.current_version:
            return False
        self.current_version = version
        self._disconnect()
        return True

    def dump(self) -> dict[str, str | int | bool | None | dict[str, int]]:
        color = self.get_color()
        if color is None:
            return {"error": "not connected", "session": self._has_session()}
        return {
            "host": self._host,
            "port": self._port,
            "connected": self._connected,
            "version": self.current_version,
            "color": color,
        }

    def has_session(self) -> bool:
        """True if host, port, and password session parameters are set."""
        return bool(self._host and self._port and self._password)

    def _has_session(self) -> bool:
        return self.has_session()

    # ------------------------------------------------------------------
    # Connection setup / reconnect dialog
    # ------------------------------------------------------------------

    @staticmethod
    def _position_dialog_clear_of_qr(
        dlg,
        qr_rect: tuple[int, int, int, int] | None = None,
    ) -> None:
        """Compatibility wrapper delegating to ``ui.companion_dialog``."""
        from ui.companion_dialog import position_dialog_clear_of_qr

        position_dialog_clear_of_qr(dlg, qr_rect=qr_rect)

    @staticmethod
    def create_companion_dialog(
        parent=None,
        *,
        reconnect_mode: bool = False,
        auto_show_without_activating: bool = False,
        auto_prompt_enabled: bool = True,
        on_auto_prompt_changed_cb: Callable[[bool], None] | None = None,
        hide_for_scan_cb: Callable | None = None,
        restore_after_scan_cb: Callable | None = None,
        find_qr_window_cb: Callable[[], tuple[int, tuple[int, int, int, int]] | None] | None = None,
        sync_overlap_cb: Callable[[tuple[int, int, int, int] | None], None] | None = None,
        on_connected_cb: Callable[[], None] | None = None,
        on_dismissed_cb: Callable[[bool], None] | None = None,
    ):
        """Compatibility wrapper delegating to ``ui.companion_dialog``."""
        from ui.companion_dialog import create_companion_dialog

        return create_companion_dialog(
            parent,
            reconnect_mode=reconnect_mode,
            auto_show_without_activating=auto_show_without_activating,
            auto_prompt_enabled=auto_prompt_enabled,
            on_auto_prompt_changed_cb=on_auto_prompt_changed_cb,
            hide_for_scan_cb=hide_for_scan_cb,
            restore_after_scan_cb=restore_after_scan_cb,
            find_qr_window_cb=find_qr_window_cb,
            sync_overlap_cb=sync_overlap_cb,
            on_connected_cb=on_connected_cb,
            on_dismissed_cb=on_dismissed_cb,
        )

    @staticmethod
    def show_setup_dialog(
        parent=None,
        *,
        reconnect_mode: bool = False,
    ) -> bool:
        """Compatibility wrapper delegating to ``ui.companion_dialog``."""
        from ui.companion_dialog import show_setup_dialog

        return show_setup_dialog(parent, reconnect_mode=reconnect_mode)


# ---------------------------------------------------------------------------
# Quick test entry point (run directly: python -m core.csp_companion_sync)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    cspc = CSPCompanionSync()
    print("Session loaded:", cspc._has_session())
    print("Status:", cspc.status())

    # Try auto-scan QR
    print("Scanning for QR code...")
    info = CSPCompanionSync.scan_qr_code()
    if info:
        print(f"QR found: {info['host']}:{info['port']}")
        _ = cspc.connect(**info)
        color = cspc.get_color()
        if color:
            print(f"Current brush color: RGB({color['r']}, {color['g']}, {color['b']})")
    else:
        print("No QR found. Provide host/port/password manually:")
        print("  cspc.connect(host='127.0.0.1', port=54321, password='...')")
