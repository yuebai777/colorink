#!/usr/bin/env python3

"""UDM Paint active brush-color synchronization.

Attaches to a running UDM Paint process (``UDMPaintPRO.exe``,
``UDMPaintEX.exe``, or any other ``UDMPaint*.exe`` SKU) and mirrors the
in-memory brush color slots, translating between the host's packed
u32-per-channel encoding and regular RGB triples.

Address resolution strategy:

1. **Dynamic AOB signature scan (default)** — parses the target process's
   PE ``.text`` section once per binary (cached by on-disk identity) and
   locates ``ColorManager::Instance()`` and its global singleton pointer
   RVA automatically.  This works across all UDM Paint 2.x/3.x/4.x PRO
   and EX builds without requiring exact per-patch hardcoded offsets.
2. **Profile fallback** — if the signature scan cannot run (e.g. a
   restricted/mocked handle or custom build) or the user explicitly pinned
   ``baseoffset`` in ``config.ini``, falls back to the static profile RVA
   and validates the dereferenced ``ColorManager`` structure before use.
3. **Absolute mode** — bypasses pointer chasing entirely and reads/writes
   fixed addresses supplied via ``config.ini``.
"""

from __future__ import annotations

import configparser
import ctypes
from ctypes import wintypes
import math
import os
import re
import struct
import sys
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

try:
    from pymem import Pymem
    from pymem.process import module_from_name
except ImportError:  # pragma: no cover
    Pymem = None  # type: ignore[assignment]
    module_from_name = None  # type: ignore[assignment]

try:
    from core.brush_color_spaces import (
        SPACE_ORDER,
        any_space_has_nonzero_raws,
        build_space_addresses,
        build_space_offsets,
        decode_space_raws,
        encode_space_values,
        encode_space_values_float,
        format_space_values,
        resolve_active_rgb,
        rgb_to_space_values,
        space_to_rgb_float,
    )
except ImportError:
    from brush_color_spaces import (
        SPACE_ORDER,
        any_space_has_nonzero_raws,
        build_space_addresses,
        build_space_offsets,
        decode_space_raws,
        encode_space_values,
        encode_space_values_float,
        format_space_values,
        resolve_active_rgb,
        rgb_to_space_values,
        space_to_rgb_float,
    )

# ---------------------------------------------------------------------------
# Build-specific technical constants (objective facts from UDMPaint binaries)
# ---------------------------------------------------------------------------
SECTION_NAME        = "UDMPaint"
DEFAULT_VERSION_KEY = "udm4.0"

# Values that mean "auto-detect whichever UDM Paint process/build is running"
# rather than pinning a specific profile.
AUTO_VERSION_KEYS: frozenset[str] = frozenset({"", "auto"})

# Default per-channel offsets inside the UDM color struct.  The same
# layout applies to both UDMPaintPRO.exe and UDMPaintEX.exe builds.
_DEFAULT_RED_OFFSET   = 0x20
_DEFAULT_GREEN_OFFSET = 0x24
_DEFAULT_BLUE_OFFSET  = 0x28

# Sub-color slot stride and transparent / active-slot flag offsets.
_SUB_OFFSET_DELTA      = 0x58
_TRANSPARENT_FLAG_OFFS = 0x08
_TRANSPARENT_FLAG_ON   = 0xFFFFFFFF

# User-mode 64-bit pointer sanity bounds on Windows x64.
_MIN_USER_PTR = 0x10000
_MAX_USER_PTR = 0x00007FFFFFFFFFFF

# Win32 constants for minimal-privilege process access and enumeration.
_PROCESS_VM_OPERATION      = 0x0008
_PROCESS_VM_READ           = 0x0010
_PROCESS_VM_WRITE          = 0x0020
_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_QUERY_LIMITED     = 0x1000
_PROCESS_ACCESS_RW = (
    _PROCESS_VM_OPERATION
    | _PROCESS_VM_READ
    | _PROCESS_VM_WRITE
    | _PROCESS_QUERY_INFORMATION
)
_TH32CS_SNAPPROCESS  = 0x00000002
_TH32CS_SNAPMODULE   = 0x00000008
_TH32CS_SNAPMODULE32 = 0x00000010
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_ERROR_ACCESS_DENIED  = 5
_IMAGE_SCN_MEM_EXECUTE = 0x20000000

_UDM_PERM_ERROR_MSG = (
    "检测到优动漫 PAINT 权限高于 Colorink（可能以管理员身份运行），"
    "无法读取 / 写入画笔颜色。请以管理员身份运行 Colorink，或取消优动漫的管理员权限设置。"
)
_UDM_LAYOUT_ERROR_MSG = (
    "检测到优动漫 PAINT 进程，但当前版本内存布局未能自动定位。"
    "请更新 Colorink 或导出诊断报告反馈。"
)


# ---------------------------------------------------------------------------
# Per-build profile
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _UDMBuildProfile:
    """Static fallback configuration for known UDM Paint builds.

    Runtime AOB scanning resolves ``base_offset`` dynamically across any
    UDM Paint version; these static RVAs serve as fallbacks when scanning
    is skipped or unavailable.
    """

    key: str
    process_name: str
    base_offset: int


_PROFILES: tuple[_UDMBuildProfile, ...] = (
    _UDMBuildProfile("udm4.0",    "UDMPaintPRO.exe", 0x04AE73B0),
    _UDMBuildProfile("udm4.0-ex", "UDMPaintEX.exe",  0x04CD03B0),
)
_PROFILE_INDEX: dict[str, _UDMBuildProfile] = {p.key: p for p in _PROFILES}


def _normalize_version_key(raw: object) -> str:
    """Coerce arbitrary user input into one of the known profile keys."""
    text = str(raw or "").strip().lower()
    if text in ("udm4.0-ex", "udm40ex", "udm4.0ex", "udm4-ex"):
        return "udm4.0-ex"
    return "udm4.0"


def _is_auto_version(raw: object) -> bool:
    return str(raw or "").strip().lower() in AUTO_VERSION_KEYS


def _profile_key_for_process_name(name: str) -> str:
    lower = os.path.basename(name or "").lower()
    if "ex" in lower and "udmpaint" in lower:
        return "udm4.0-ex"
    return "udm4.0"


def _is_udm_exe_name(name: str) -> bool:
    lower = os.path.basename(name or "").lower()
    return lower.startswith("udmpaint") and lower.endswith(".exe")


# ---------------------------------------------------------------------------
# Logging + paths
# ---------------------------------------------------------------------------
_DEBUG = os.environ.get("COLORINK_UDM_DEBUG", "").strip().lower() not in (
    "", "0", "false", "no", "off",
)


from core.logging_utils import get_logger

_logger = get_logger("udm")


def _log(message: str) -> None:
    if _DEBUG:
        _logger.info("[UDMSync] %s", message)


def _parse_int(text: str) -> int:
    return int(str(text).strip(), 0)


def _resolve_config_file() -> str:
    """Pick the config.ini to read user overrides from.

    Search order: $UDM_SYNC_CONFIG env var, then the file next to the
    frozen exe (PyInstaller bundle), then the file next to this script,
    then a config.ini in the current working directory.
    """
    env_path = os.environ.get("UDM_SYNC_CONFIG", "").strip()
    if env_path:
        return env_path

    if getattr(sys, "frozen", False):
        app_dir = os.path.dirname(sys.executable)
    else:
        app_dir = os.path.dirname(os.path.abspath(__file__))

    local_cfg = os.path.join(app_dir, "config.ini")
    if os.path.exists(local_cfg):
        return local_cfg

    return os.path.abspath("config.ini")


# ---------------------------------------------------------------------------
# Cross-version PE & AOB signature resolver
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ResolvedUDMLayout:
    """Result of dynamically locating UDM's ColorManager global pointer."""

    base_offset: int
    sub_offset_delta: int = _SUB_OFFSET_DELTA
    strategy: str = "static"


# Pattern 1a: exact ColorManager::Instance() call + slot address math (stride 0x58):
#   E8 <rel32>            call ColorManager::Instance
#   48 63 48 08           movsxd rcx, dword ptr [rax + 0x08]
#   48 6B D1 58           imul rdx, rcx, 0x58
#   48 83 C0 10           add rax, 0x10
#   48 03 D0              add rdx, rax
_RE_CALL_SLOT_EXACT = re.compile(
    rb"\xe8(....)\x48\x63\x48\x08\x48\x6b\xd1\x58\x48\x83\xc0\x10\x48\x03\xd0",
    re.DOTALL,
)

# Pattern 1b: slot-index bounds check before ColorManager::Instance():
#   83 FF 01 77 ??        cmp edi, 1; ja +??
#   E8 <rel32>            call ColorManager::Instance
#   48 6B D7 58           imul rdx, rdi, 0x58
#   48 83 C2 10           add rdx, 0x10
#   48 03 D0              add rdx, rax
_RE_CALL_SLOT_BOUNDED = re.compile(
    rb"\x83\xff\x01\x77.\xe8(....)\x48\x6b\xd7\x58\x48\x83\xc2\x10\x48\x03\xd0",
    re.DOTALL,
)

# Pattern 2a / 2b: compiler-resilient call-site majority vote for
# ColorManager::Instance() (100% precision even across CSP 5.2.1!).
# Accepts any destination register for ``movsxd <reg>, dword ptr [rax + 0x08]``.
_RE_CALL_MOVSXD_SLOT = re.compile(
    rb"\xe8(....)[\x48\x4c]\x63[\x40\x48\x50\x58\x60\x68\x70\x78]\x08",
    re.DOTALL,
)
_RE_CALL_CMP_TRANS = re.compile(rb"\xe8(....)\x83\x78\x08\xff", re.DOTALL)

# Inside ColorManager::Instance(): load global pointer & null check.
# Skips __security_cookie load because it requires test rax, rax + jz/jnz.
_RE_INSTANCE_GPTR = re.compile(
    rb"\x48\x8b\x05(....)(?:\x48\x85\xc0|\x48\x83\xf8\x00)(?:\x74|\x75|\x0f\x84|\x0f\x85)",
    re.DOTALL,
)
# Fallback for older MSVC unchecked singleton getter: ``mov rax, [rip+disp32]; [add rsp, imm8]; ret``
_RE_INSTANCE_GPTR_SIMPLE = re.compile(
    rb"\x48\x8b\x05(....)(?:\x48\x83\xc4.)?\xc3",
    re.DOTALL,
)

# Pattern 3a: direct RIP-relative ColorManager singleton read (inlined fallback):
#   48 8B 0D <disp32>     mov rcx, [rip + disp32]
#   48 85 C9 74 12        test rcx, rcx; jz +0x12
#   8B 91 48 01 00 00     mov edx, [rcx + 0x148]
#   4C 8D 81 50 01 00 00  lea r8, [rcx + 0x150]
#   E9 <rel32> C3         jmp rel32; ret
_RE_DIRECT_GETTER = re.compile(
    rb"\x48\x8b\x0d(....)\x48\x85\xc9\x74\x12"
    rb"\x8b\x91\x48\x01\x00\x00\x4c\x8d\x81\x50\x01\x00\x00\xe9....\xc3",
    re.DOTALL,
)

# Pattern 3b: direct RIP-relative ColorManager singleton store in constructor:
#   44 89 BB 40 02 00 00  mov [rbx + 0x240], r15d
#   44 89 BB 48 01 00 00  mov [rbx + 0x148], r15d
#   44 89 BB 80 01 00 00  mov [rbx + 0x180], r15d
#   EB 06 45 33 FF 41 8B DF
#   48 89 1D <disp32>     mov [rip + disp32], rbx
_RE_DIRECT_INIT = re.compile(
    rb"\x44\x89\xbb\x40\x02\x00\x00"
    rb"\x44\x89\xbb\x48\x01\x00\x00"
    rb"\x44\x89\xbb\x80\x01\x00\x00"
    rb"\xeb\x06\x45\x33\xff\x41\x8b\xdf\x48\x89\x1d(....)",
    re.DOTALL,
)

# Cache resolved layouts by on-disk exe identity (path, size, mtime_ns)
# so reconnecting to the same binary (or polling an unrecognized binary)
# never re-scans .text repeatedly.
_CACHE_MISS = object()
_LAYOUT_CACHE: dict[tuple[str, int, int], ResolvedUDMLayout | None] = {}


def _is_valid_data_rva(rva: int, text_va: int, text_size: int, image_size: int) -> bool:
    if rva <= 0:
        return False
    if image_size > 0 and rva >= image_size:
        return False
    if text_va <= rva < text_va + text_size:
        return False
    return True


def _extract_gptr_from_instance(
    text: bytes,
    text_va: int,
    fn_rva: int,
    image_size: int,
) -> int | None:
    """Inspect ``ColorManager::Instance()`` body and return its global ptr RVA."""
    fn_off = fn_rva - text_va
    if fn_off < 0 or fn_off >= len(text) - 8:
        return None
    body = text[fn_off : fn_off + 96]
    m = _RE_INSTANCE_GPTR.search(body) or _RE_INSTANCE_GPTR_SIMPLE.search(body[:24])
    if not m:
        return None
    disp = struct.unpack("<i", m.group(1))[0]
    gptr_rva = fn_rva + m.start() + 7 + disp
    if not _is_valid_data_rva(gptr_rva, text_va, len(text), image_size):
        return None
    return gptr_rva


def _detect_stride_after_movsxd(tail: bytes) -> int | None:
    """Infer sub-slot stride from instructions right after ``movsxd <reg>, [rax+8]``."""
    # imul <reg64>, <reg64>, imm8 (REX.W [48/49/4C/4D] 6B ModRM(C0..FF) <imm8>)
    if len(tail) >= 4 and tail[0] in (0x48, 0x49, 0x4C, 0x4D) and tail[1] == 0x6B and 0xC0 <= tail[2] <= 0xFF:
        stride = tail[3]
        if 0x30 <= stride <= 0x7F:
            return stride
    # lea rdx, [rcx + rcx*2]; shl rdx, 5 -> 0x60 (CSP 5.1+)
    if len(tail) >= 8 and tail[0:8] == b"\x48\x8d\x14\x49\x48\xc1\xe2\x05":
        return 0x60
    return None


def resolve_udm_layout_from_code(
    text: bytes,
    text_va: int,
    image_size: int = 0,
) -> ResolvedUDMLayout | None:
    """Resolve UDM's ColorManager global pointer RVA and slot stride from ``.text``.

    Pure function over raw x64 machine code so it can be unit-tested offline
    and verified directly against on-disk PE binaries.
    """
    text_len = len(text)
    if text_len < 32:
        return None

    # Strategy 1a & 1b: exact slot-stride call sites -> ColorManager::Instance()
    for strategy_name, pat, call_delta in (
        ("aob:call-slot-exact", _RE_CALL_SLOT_EXACT, 0),
        ("aob:call-slot-bounded", _RE_CALL_SLOT_BOUNDED, 5),
    ):
        candidates: dict[int, int] = {}
        for m in pat.finditer(text):
            call_pos = m.start() + call_delta
            rel = struct.unpack("<i", m.group(1))[0]
            fn_rva = text_va + call_pos + 5 + rel
            gptr = _extract_gptr_from_instance(text, text_va, fn_rva, image_size)
            if gptr is not None:
                candidates[gptr] = candidates.get(gptr, 0) + 1
        if candidates:
            best_gptr = max(candidates.items(), key=lambda kv: kv[1])[0]
            return ResolvedUDMLayout(
                base_offset=best_gptr,
                sub_offset_delta=_SUB_OFFSET_DELTA,
                strategy=strategy_name,
            )

    # Strategy 2: majority vote across [call; movsxd rcx,[rax+8]] and
    # [call; cmp dword [rax+8], -1] — survives compiler / stride changes.
    movsxd_hits: dict[int, list[int]] = {}
    for m in _RE_CALL_MOVSXD_SLOT.finditer(text):
        rel = struct.unpack("<i", m.group(1))[0]
        fn_rva = text_va + m.start() + 5 + rel
        movsxd_hits.setdefault(fn_rva, []).append(m.end())

    trans_counts: dict[int, int] = {}
    for m in _RE_CALL_CMP_TRANS.finditer(text):
        rel = struct.unpack("<i", m.group(1))[0]
        fn_rva = text_va + m.start() + 5 + rel
        trans_counts[fn_rva] = trans_counts.get(fn_rva, 0) + 1

    scored: list[tuple[int, int, int]] = []
    for fn_rva in set(movsxd_hits) | set(trans_counts):
        c_mov = len(movsxd_hits.get(fn_rva, ()))
        c_trn = trans_counts.get(fn_rva, 0)
        both = 1 if (c_mov > 0 and c_trn > 0) else 0
        total = c_mov + c_trn
        if both or total >= 3:
            scored.append((both, total, fn_rva))
    scored.sort(reverse=True)

    for _both, _total, fn_rva in scored:
        gptr = _extract_gptr_from_instance(text, text_va, fn_rva, image_size)
        if gptr is None:
            continue
        stride_votes: dict[int, int] = {}
        for tail_off in movsxd_hits.get(fn_rva, ()):
            detected = _detect_stride_after_movsxd(text[tail_off : tail_off + 12])
            if detected is not None:
                stride_votes[detected] = stride_votes.get(detected, 0) + 1
        stride = (
            max(stride_votes.items(), key=lambda kv: kv[1])[0]
            if stride_votes
            else _SUB_OFFSET_DELTA
        )
        return ResolvedUDMLayout(
            base_offset=gptr,
            sub_offset_delta=stride,
            strategy="aob:call-vote",
        )

    # Strategy 3: direct RIP-relative references (works even if Instance() inlined)
    for strategy_name, pat, instr_offset in (
        ("aob:direct-getter", _RE_DIRECT_GETTER, 0),
        ("aob:direct-init", _RE_DIRECT_INIT, 29),
    ):
        for m in pat.finditer(text):
            disp = struct.unpack("<i", m.group(1))[0]
            gptr = text_va + m.start() + instr_offset + 7 + disp
            if _is_valid_data_rva(gptr, text_va, text_len, image_size):
                return ResolvedUDMLayout(
                    base_offset=gptr,
                    sub_offset_delta=_SUB_OFFSET_DELTA,
                    strategy=strategy_name,
                )

    return None


def parse_pe_code_sections(header_bytes: bytes) -> tuple[int, list[tuple[str, int, int, int, int]]]:
    """Parse x64 PE headers and return ``(size_of_image, code_sections)``.

    Each code section entry is ``(name, virtual_addr, virtual_size, raw_addr, raw_size)``
    with ``.text`` ordered first.
    """
    if len(header_bytes) < 0x40 or header_bytes[0:2] != b"MZ":
        return 0, []
    e_lfanew = struct.unpack_from("<I", header_bytes, 0x3C)[0]
    if e_lfanew + 24 > len(header_bytes):
        return 0, []
    sig, _machine, num_sec, _ts, _psym, _nsym, opt_size, _chars = struct.unpack_from(
        "<IHHIIIHH", header_bytes, e_lfanew
    )
    if sig != 0x00004550:  # "PE\0\0"
        return 0, []
    opt_off = e_lfanew + 24
    if opt_off + 64 > len(header_bytes):
        return 0, []
    magic = struct.unpack_from("<H", header_bytes, opt_off)[0]
    if magic != 0x20B:  # PE32+ (x64)
        return 0, []
    size_of_image = struct.unpack_from("<I", header_bytes, opt_off + 56)[0]
    sec_off = opt_off + opt_size
    sections: list[tuple[str, int, int, int, int]] = []
    for i in range(num_sec):
        entry_off = sec_off + i * 40
        if entry_off + 40 > len(header_bytes):
            break
        raw_name, vsize, vaddr, rsize, raddr, _, _, _, _, schars = struct.unpack_from(
            "<8sIIIIIIHHI", header_bytes, entry_off
        )
        name = raw_name.rstrip(b"\x00").decode("latin1", errors="ignore")
        if name == ".text" or (schars & _IMAGE_SCN_MEM_EXECUTE):
            sections.append((name, vaddr, vsize, raddr, rsize))
    sections.sort(key=lambda s: (0 if s[0] == ".text" else 1, s[1]))
    return size_of_image, sections


def resolve_udm_layout_from_file(exe_path: str) -> ResolvedUDMLayout | None:
    """Scan an on-disk UDM PE executable and resolve its ColorManager pointer."""
    try:
        st = os.stat(exe_path)
    except OSError:
        return None
    cache_key = (os.path.normcase(os.path.abspath(exe_path)), st.st_size, st.st_mtime_ns)
    cached = _LAYOUT_CACHE.get(cache_key, _CACHE_MISS)
    if cached is not _CACHE_MISS:
        return cached  # type: ignore[return-value]
    try:
        with open(exe_path, "rb") as f:
            header = f.read(0x2000)
            size_of_image, code_sections = parse_pe_code_sections(header)
            for _name, vaddr, vsize, raddr, rsize in code_sections:
                read_len = min(vsize, rsize) if (vsize and rsize) else max(vsize, rsize)
                if read_len <= 0 or read_len > 256 * 1024 * 1024:
                    continue
                f.seek(raddr)
                code = f.read(read_len)
                resolved = resolve_udm_layout_from_code(code, vaddr, size_of_image)
                if resolved is not None:
                    _LAYOUT_CACHE[cache_key] = resolved
                    return resolved
        _LAYOUT_CACHE[cache_key] = None
    except OSError as exc:
        _log(f"resolve_udm_layout_from_file({exe_path}) failed: {exc}")
    return None


# ---------------------------------------------------------------------------
# Win32 minimal-privilege process discovery & memory handle
# ---------------------------------------------------------------------------
class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize",              wintypes.DWORD),
        ("cntUsage",            wintypes.DWORD),
        ("th32ProcessID",       wintypes.DWORD),
        ("th32DefaultHeapID",   ctypes.c_void_p),
        ("th32ModuleID",        wintypes.DWORD),
        ("cntThreads",          wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase",      ctypes.c_long),
        ("dwFlags",             wintypes.DWORD),
        ("szExeFile",           wintypes.WCHAR * 260),
    ]


class _MODULEENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize",        wintypes.DWORD),
        ("th32ModuleID",  wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage",  wintypes.DWORD),
        ("ProccntUsage",  wintypes.DWORD),
        ("modBaseAddr",   ctypes.c_void_p),
        ("modBaseSize",   wintypes.DWORD),
        ("hModule",       wintypes.HMODULE),
        ("szModule",      wintypes.WCHAR * 256),
        ("szExePath",     wintypes.WCHAR * 260),
    ]


_kernel32 = None
_user32 = None
if sys.platform == "win32":
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    _kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32NextW.restype = wintypes.BOOL
    _kernel32.Module32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MODULEENTRY32W)]
    _kernel32.Module32FirstW.restype = wintypes.BOOL
    _kernel32.Module32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MODULEENTRY32W)]
    _kernel32.Module32NextW.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = ctypes.c_void_p
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.ReadProcessMemory.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    _kernel32.ReadProcessMemory.restype = wintypes.BOOL
    _kernel32.WriteProcessMemory.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    _kernel32.WriteProcessMemory.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = ctypes.c_void_p
    _user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.EnumWindows.argtypes = (_WNDENUMPROC, ctypes.c_void_p)
    _user32.EnumWindows.restype = wintypes.BOOL


def _enumerate_udm_processes(extra_names: Sequence[str] = ()) -> list[tuple[int, str]]:
    """Return ``[(pid, exe_name), ...]`` for all running UDM Paint processes."""
    if _kernel32 is None:
        return []
    wanted_exact = {n.lower() for n in extra_names if n}
    snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return []
    found: list[tuple[int, str]] = []
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        if _kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                exe = pe.szExeFile
                low = exe.lower()
                if _is_udm_exe_name(exe) or low in wanted_exact:
                    found.append((int(pe.th32ProcessID), exe))
                if not _kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        _kernel32.CloseHandle(snap)
    return found


def _visible_window_pids() -> tuple[int | None, set[int]]:
    """Return ``(foreground_pid, set_of_pids_with_visible_windows)``."""
    if _user32 is None:
        return None, set()
    fg_pid: int | None = None
    try:
        fg_hwnd = _user32.GetForegroundWindow()
        if fg_hwnd:
            pid = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(pid))
            if pid.value:
                fg_pid = int(pid.value)
    except Exception:
        pass

    visible: set[int] = set()
    try:
        def _cb(hwnd, _lparam):
            if _user32.IsWindowVisible(hwnd):
                pid = wintypes.DWORD(0)
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value:
                    visible.add(int(pid.value))
            return True

        cb = _WNDENUMPROC(_cb)
        _user32.EnumWindows(cb, 0)
    except Exception:
        pass
    return fg_pid, visible


class _VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [
        ("dwSignature",        wintypes.DWORD),
        ("dwStrucVersion",     wintypes.DWORD),
        ("dwFileVersionMS",    wintypes.DWORD),
        ("dwFileVersionLS",    wintypes.DWORD),
        ("dwProductVersionMS", wintypes.DWORD),
        ("dwProductVersionLS", wintypes.DWORD),
        ("dwFileFlagsMask",    wintypes.DWORD),
        ("dwFileFlags",        wintypes.DWORD),
        ("dwFileOS",           wintypes.DWORD),
        ("dwFileType",         wintypes.DWORD),
        ("dwFileSubtype",      wintypes.DWORD),
        ("dwFileDateMS",       wintypes.DWORD),
        ("dwFileDateLS",       wintypes.DWORD),
    ]


_version_dll = None
if sys.platform == "win32":
    try:
        _version_dll = ctypes.WinDLL("version", use_last_error=True)
        _version_dll.GetFileVersionInfoSizeW.argtypes = [
            wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        _version_dll.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        _version_dll.GetFileVersionInfoW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        ]
        _version_dll.GetFileVersionInfoW.restype = wintypes.BOOL
        _version_dll.VerQueryValueW.argtypes = [
            wintypes.LPCVOID, wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT),
        ]
        _version_dll.VerQueryValueW.restype = wintypes.BOOL
    except Exception:
        _version_dll = None


def _query_exe_file_version(path: str | None) -> str:
    """Return dotted 4-part Win32 file version string for ``path``, or ``""``."""
    if not path or _version_dll is None:
        return ""
    try:
        scratch = wintypes.DWORD(0)
        size = _version_dll.GetFileVersionInfoSizeW(path, ctypes.byref(scratch))
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not _version_dll.GetFileVersionInfoW(path, 0, size, buf):
            return ""
        val_ptr = ctypes.c_void_p()
        val_len = wintypes.UINT(0)
        if not _version_dll.VerQueryValueW(buf, "\\", ctypes.byref(val_ptr), ctypes.byref(val_len)):
            return ""
        fixed = ctypes.cast(val_ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        return (
            f"{(fixed.dwFileVersionMS >> 16) & 0xFFFF}."
            f"{fixed.dwFileVersionMS & 0xFFFF}."
            f"{(fixed.dwFileVersionLS >> 16) & 0xFFFF}."
            f"{fixed.dwFileVersionLS & 0xFFFF}"
        )
    except Exception:
        return ""


def _query_process_image_path(handle: int) -> str | None:
    if _kernel32 is None or not handle:
        return None
    size = wintypes.DWORD(32768)
    buf = ctypes.create_unicode_buffer(size.value)
    if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
        return None
    return buf.value or None


def _get_module_info_win32(pid: int, module_name: str) -> tuple[int | None, int | None]:
    """Return ``(base_addr, image_size)`` for ``module_name`` in ``pid``."""
    if _kernel32 is None:
        return None, None
    snap = _kernel32.CreateToolhelp32Snapshot(
        _TH32CS_SNAPMODULE | _TH32CS_SNAPMODULE32, pid
    )
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return None, None
    target_low = module_name.lower()
    first_exe: tuple[int, int] | None = None
    try:
        me = _MODULEENTRY32W()
        me.dwSize = ctypes.sizeof(me)
        if _kernel32.Module32FirstW(snap, ctypes.byref(me)):
            while True:
                mod_name = me.szModule.lower()
                base = int(me.modBaseAddr or 0)
                size = int(me.modBaseSize or 0)
                if mod_name == target_low and base:
                    return base, size
                if first_exe is None and mod_name.endswith(".exe") and base:
                    first_exe = (base, size)
                if not _kernel32.Module32NextW(snap, ctypes.byref(me)):
                    break
    finally:
        _kernel32.CloseHandle(snap)
    return first_exe if first_exe is not None else (None, None)


class _Win32ProcessHandle:
    """Minimal-privilege Win32 process handle compatible with Pymem's API."""

    def __init__(self, pid: int, handle: int) -> None:
        self.process_id: int = pid
        self.process_handle: int = handle

    def read_bytes(self, address: int, length: int) -> bytes:
        if _kernel32 is None or not self.process_handle:
            raise OSError("process handle closed")
        buf = ctypes.create_string_buffer(length)
        read = ctypes.c_size_t(0)
        ok = _kernel32.ReadProcessMemory(
            self.process_handle,
            ctypes.c_void_p(address),
            buf,
            length,
            ctypes.byref(read),
        )
        if not ok or read.value < length:
            err = ctypes.get_last_error()
            raise OSError(f"ReadProcessMemory(0x{address:X}, {length}) failed (err={err})")
        return buf.raw

    def read_int(self, address: int) -> int:
        return struct.unpack("<i", self.read_bytes(address, 4))[0]

    def read_longlong(self, address: int) -> int:
        return struct.unpack("<q", self.read_bytes(address, 8))[0]

    def write_bytes(self, address: int, data: bytes, length: int | None = None) -> None:
        if _kernel32 is None or not self.process_handle:
            raise OSError("process handle closed")
        n = len(data) if length is None else length
        written = ctypes.c_size_t(0)
        ok = _kernel32.WriteProcessMemory(
            self.process_handle,
            ctypes.c_void_p(address),
            data,
            n,
            ctypes.byref(written),
        )
        if not ok or written.value < n:
            err = ctypes.get_last_error()
            raise OSError(f"WriteProcessMemory(0x{address:X}, {n}) failed (err={err})")

    def write_int(self, address: int, value: int) -> None:
        self.write_bytes(address, struct.pack("<i", int(value)), 4)

    def close_process(self) -> None:
        if _kernel32 is not None and self.process_handle:
            try:
                _kernel32.CloseHandle(self.process_handle)
            finally:
                self.process_handle = 0


def _read_process_memory_resilient(
    pm: Any,
    base: int,
    size: int,
    chunk_size: int = 0x400000,
) -> bytes | None:
    """Read a potentially large region (e.g. ``.text``) in chunks, tolerating guard pages."""
    if size <= 0 or size > 256 * 1024 * 1024:
        return None
    out = bytearray(size)
    any_ok = False
    offset = 0
    while offset < size:
        n = min(chunk_size, size - offset)
        try:
            data = pm.read_bytes(base + offset, n)
            out[offset : offset + len(data)] = data
            any_ok = True
        except Exception:
            # Retry at 64KB granularity so one unreadable page doesn't discard 4MB.
            sub_off = 0
            while sub_off < n:
                sub_n = min(0x10000, n - sub_off)
                try:
                    sub_data = pm.read_bytes(base + offset + sub_off, sub_n)
                    out[offset + sub_off : offset + sub_off + len(sub_data)] = sub_data
                    any_ok = True
                except Exception:
                    pass
                sub_off += sub_n
        offset += n
    return bytes(out) if any_ok else None


def _resolve_layout_from_process(
    pm: Any,
    module_base: int,
    exe_path: str | None = None,
) -> ResolvedUDMLayout | None:
    """Resolve UDM's ColorManager layout from cache, live memory, or on-disk exe."""
    cache_key: tuple[str, int, int] | None = None
    if exe_path:
        try:
            st = os.stat(exe_path)
            cache_key = (os.path.normcase(os.path.abspath(exe_path)), st.st_size, st.st_mtime_ns)
            cached = _LAYOUT_CACHE.get(cache_key, _CACHE_MISS)
            if cached is not _CACHE_MISS:
                return cached  # type: ignore[return-value]
        except OSError:
            pass

    # 1. Preferred: scan live process .text via ReadProcessMemory (handles
    #    any on-disk packer / protector transparently).
    try:
        header = pm.read_bytes(module_base, 0x1000)
        size_of_image, code_sections = parse_pe_code_sections(header)
        for _name, vaddr, vsize, _raddr, rsize in code_sections:
            read_len = vsize or rsize
            if read_len <= 0 or read_len > 256 * 1024 * 1024:
                continue
            code = _read_process_memory_resilient(pm, module_base + vaddr, read_len)
            if not code:
                continue
            resolved = resolve_udm_layout_from_code(code, vaddr, size_of_image)
            if resolved is not None:
                if cache_key is not None:
                    _LAYOUT_CACHE[cache_key] = resolved
                return resolved
    except Exception as exc:
        _log(f"in-memory PE scan failed: {exc}")

    # 2. Fallback: scan the on-disk exe directly.
    if exe_path:
        resolved = resolve_udm_layout_from_file(exe_path)
        if resolved is not None:
            return resolved
    elif cache_key is not None:
        _LAYOUT_CACHE[cache_key] = None

    return None


# ---------------------------------------------------------------------------
# u32 codec helpers (used by the inspector methods)
# ---------------------------------------------------------------------------
def _clamp_byte(value: int) -> int:
    return max(0, min(255, int(value)))


def _u32_to_signed(value: int) -> int:
    """Convert an unsigned 32-bit value to its signed two's-complement form."""
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value > 0x7FFFFFFF else value


def _decode_u16x2_duplicate(raw: int) -> int | None:
    """Decode a u32 that stores an 8-bit channel as two copies of a 16-bit value.

    UDM pads an 8-bit channel into a 32-bit slot by writing the same 16-bit
    pattern into both the low and high halves, so ``low == high`` is the
    validity check; anything else means the slot wasn't written in this form.
    """
    low  = raw & 0xFFFF
    high = (raw >> 16) & 0xFFFF
    if low != high:
        return None
    return _clamp_byte(round((low / 65535.0) * 255.0))


def _decode_u8x4_duplicate(raw: int) -> int | None:
    """Decode a u32 that stores an 8-bit channel as four copies of one byte.

    All four bytes must agree; otherwise the encoding isn't this form.
    """
    b0 = raw & 0xFF
    b1 = (raw >> 8) & 0xFF
    b2 = (raw >> 16) & 0xFF
    b3 = (raw >> 24) & 0xFF
    if b0 == b1 == b2 == b3:
        return b0
    return None


def _decode_float32(raw: int, scale: str) -> int | None:
    """Interpret a u32 bit pattern as a single-precision float and scale to 0..255."""
    f = struct.unpack("<f", struct.pack("<I", raw & 0xFFFFFFFF))[0]
    if not math.isfinite(f):
        return None
    if scale == "unit":
        if -0.001 <= f <= 1.001:
            return _clamp_byte(round(f * 255.0))
        return None
    if scale == "byte":
        if -0.5 <= f <= 255.5:
            return _clamp_byte(round(f))
        return None
    return None


def _detect_encoding(raws: list[int]) -> tuple[str, str, list[int]]:
    """Best-effort guess at how a triple of u32 raws encodes an RGB triple."""
    u16_attempt = [_decode_u16x2_duplicate(v) for v in raws]
    if all(v is not None for v in u16_attempt):
        return "u16x2_dup", "byte", [int(v) for v in u16_attempt if v is not None]

    u8_attempt = [_decode_u8x4_duplicate(v) for v in raws]
    if all(v is not None for v in u8_attempt):
        return "u8x4_dup", "byte", [int(v) for v in u8_attempt if v is not None]

    f_unit = [_decode_float32(v, "unit") for v in raws]
    if all(v is not None for v in f_unit):
        return "float32", "unit", [int(v) for v in f_unit if v is not None]

    f_byte = [_decode_float32(v, "byte") for v in raws]
    if all(v is not None for v in f_byte):
        return "float32", "byte", [int(v) for v in f_byte if v is not None]

    return "unknown", "byte", [0, 0, 0]


# ---------------------------------------------------------------------------
# Public facade
# ---------------------------------------------------------------------------
class UDMSync:
    """Memory-sync backend for UDM Paint's active brush color.

    All persistent state lives on the instance; opening a process and
    closing it again is wholly contained inside :meth:`connect` and
    :meth:`_drop_connection` so a failing probe can't leave a dangling
    handle.  When absolute-address mode is enabled (``use_abs``), the
    pointer chase and signature scan are bypassed in favor of user-supplied
    absolute addresses for each color channel.
    """

    def __init__(self) -> None:
        # Live process attachment — None when not connected.
        self.pm: Any = None
        self.pid: int | None = None
        self.module_base: int | None = None
        self.target: int | None = None
        self.resolve_strategy: str = "static"
        self.exe_version: str = ""

        # Failure diagnostics surfaced to MemorySyncThread -> UI.
        self.last_error: str = ""
        self.permission_issue: bool = False

        # Currently selected build profile and version selection mode.
        self._profile: _UDMBuildProfile = _PROFILE_INDEX[DEFAULT_VERSION_KEY]
        self._version_mode: str = "auto"
        self.current_version: str = self._profile.key
        self.process_name: str = self._profile.process_name
        self.base_offset: int = self._profile.base_offset
        self._custom_base_offset: bool = False
        self._custom_process_name: str | None = None

        # Per-channel layout (configurable via config.ini).
        self.r_off: int = _DEFAULT_RED_OFFSET
        self.g_off: int = _DEFAULT_GREEN_OFFSET
        self.b_off: int = _DEFAULT_BLUE_OFFSET
        self.sub_offset_delta: int = _SUB_OFFSET_DELTA
        self.space_offsets = build_space_offsets(self.r_off)
        self.sub_space_offsets = build_space_offsets(self.r_off + self.sub_offset_delta)
        self._last_hsv_h: float = 0.0
        self._last_hsv_s: float = 0.0
        # 连续解析失败计数：目标进程退出后达到阈值即主动断开重连。
        self._resolve_fail_count: int = 0
        self._RESOLVE_FAIL_LIMIT = 30  # ≈3 秒（100ms 轮询）

        # Absolute-address mode overrides.
        self.use_abs: bool = False
        self.abs_r: int = 0
        self.abs_g: int = 0
        self.abs_b: int = 0
        self.abs_mode: str = "auto"

        env_ver = os.environ.get("UDM_SYNC_VERSION", "")
        if _is_auto_version(env_ver):
            self._version_mode = "auto"
            self._apply_profile(DEFAULT_VERSION_KEY)
        else:
            self._version_mode = _normalize_version_key(env_ver)
            self._apply_profile(self._version_mode)
        self._load_user_config()

    # ----- profile management ---------------------------------------------
    def _apply_profile(self, key: str) -> None:
        profile = _PROFILE_INDEX.get(key, _PROFILE_INDEX[DEFAULT_VERSION_KEY])
        self._profile = profile
        self.current_version = profile.key
        self.process_name = profile.process_name
        self.base_offset = profile.base_offset
        self.sub_offset_delta = _SUB_OFFSET_DELTA
        self.sub_space_offsets = build_space_offsets(self.r_off + self.sub_offset_delta)

    def _load_user_config(self) -> None:
        path = _resolve_config_file()
        parser = configparser.ConfigParser()
        parser.read(path, encoding="utf-8")
        if not parser.has_section(SECTION_NAME):
            return
        sec = parser[SECTION_NAME]
        if self.current_version == DEFAULT_VERSION_KEY:
            if "processname" in sec and sec.get("processname", "").strip():
                self.process_name = sec.get("processname", self.process_name).strip()
                self._custom_process_name = self.process_name
            if "baseoffset" in sec and sec.get("baseoffset", "").strip():
                self.base_offset = _parse_int(sec.get("baseoffset", hex(self.base_offset)))
                self._custom_base_offset = True
        self.r_off = _parse_int(sec.get("redoffset",   hex(self.r_off)))
        self.g_off = _parse_int(sec.get("greenoffset", hex(self.g_off)))
        self.b_off = _parse_int(sec.get("blueoffset",  hex(self.b_off)))
        self.use_abs = sec.getboolean("useabsolute", fallback=False)
        self.abs_r = _parse_int(sec.get("absolutered",   "0"))
        self.abs_g = _parse_int(sec.get("absolutegreen", "0"))
        self.abs_b = _parse_int(sec.get("absoluteblue",  "0"))
        self.abs_mode = sec.get("absolutemode", "auto").strip().lower()
        self.space_offsets = build_space_offsets(self.r_off)
        self.sub_space_offsets = build_space_offsets(self.r_off + self.sub_offset_delta)
        _log(
            "Config loaded: "
            f"Path={path} Version={self.current_version} Process={self.process_name} "
            f"Base=0x{self.base_offset:X} R=0x{self.r_off:X} G=0x{self.g_off:X} B=0x{self.b_off:X} "
            f"UseAbs={self.use_abs} AbsR=0x{self.abs_r:X} AbsG=0x{self.abs_g:X} AbsB=0x{self.abs_b:X} "
            f"AbsMode={self.abs_mode} Layout={self.space_offsets} SubLayout={self.sub_space_offsets}"
        )

    def set_version(self, key: str) -> bool:
        """Switch to a different UDM build profile. Returns True if it changed.

        ``"auto"`` (and empty string) means auto-detect from the running UDM
        process: it must NOT tear down a live connection (e.g. an attached
        ``UDMPaintEX.exe`` session) when settings are re-applied.
        """
        if _is_auto_version(key):
            self._version_mode = "auto"
            return False
        normalized = _normalize_version_key(key)
        self._version_mode = normalized
        if normalized == self.current_version:
            return False
        self._apply_profile(normalized)
        self._drop_connection()
        _log(f"Version switched to {normalized}, process={self.process_name}, base=0x{self.base_offset:X}")
        return True

    # ----- structural sanity check ----------------------------------------
    def _is_plausible_color_manager(
        self,
        pm: Any,
        target: int,
        module_base: int = 0,
        module_size: int = 0,
    ) -> bool:
        """Verify ``target`` looks like a live UDM ColorManager heap object."""
        if not (_MIN_USER_PTR <= target <= _MAX_USER_PTR) or (target & 0x7) != 0:
            return False
        try:
            # ColorManager has a virtual destructor, so +0x00 holds its vtable
            # pointer inside the main UDM executable image.
            if module_base and module_size:
                vtable = int(pm.read_longlong(target))
                if not (module_base <= vtable < module_base + module_size):
                    return False
            # +0x08 is the active slot index (0=main, 1=sub) or 0xFFFFFFFF (transparent).
            flag = int(pm.read_int(target + _TRANSPARENT_FLAG_OFFS)) & 0xFFFFFFFF
            if flag not in (0, 1, _TRANSPARENT_FLAG_ON):
                return False
            # Both main and sub color slots must be readable.
            _ = int(pm.read_int(target + self.r_off))
            _ = int(pm.read_int(target + self.g_off))
            _ = int(pm.read_int(target + self.b_off))
            _ = int(pm.read_int(target + self.r_off + self.sub_offset_delta))
            return True
        except Exception:
            return False

    # ----- connection management -----------------------------------------
    def _discover_candidate_processes(self) -> list[tuple[int, str]]:
        """Enumerate running UDM processes ordered by foreground / visible priority."""
        extra = [p.process_name for p in _PROFILES]
        if self._custom_process_name:
            extra.append(self._custom_process_name)
        procs = _enumerate_udm_processes(extra)
        if not procs:
            return []

        fg_pid, visible_pids = _visible_window_pids()
        preferred_name = (
            self._profile.process_name.lower()
            if self._version_mode != "auto"
            else ""
        )

        def _sort_key(item: tuple[int, str]) -> tuple[int, int, int, int]:
            pid, exe = item
            low = exe.lower()
            is_fg = 0 if (fg_pid is not None and pid == fg_pid) else 1
            is_vis = 0 if pid in visible_pids else 1
            name_pref = 0 if (preferred_name and low == preferred_name) else 1
            # Prefer newer PIDs when everything else ties (zombies are older).
            return (is_fg, is_vis, name_pref, -pid)

        procs.sort(key=_sort_key)
        return procs

    def _try_open_pid(self, pid: int, exe_name: str) -> tuple[bool, bool, bool]:
        """Try attaching to a specific ``(pid, exe_name)``.

        Returns ``(connected, access_denied, layout_mismatch)``.
        """
        if _kernel32 is None:
            return False, False, False
        handle = _kernel32.OpenProcess(_PROCESS_ACCESS_RW, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            if err == _ERROR_ACCESS_DENIED:
                _log(f"OpenProcess(pid={pid}, {exe_name}) ACCESS_DENIED")
                return False, True, False
            _log(f"OpenProcess(pid={pid}, {exe_name}) failed err={err}")
            return False, False, False

        pm = _Win32ProcessHandle(pid, handle)
        try:
            module_base, module_size = _get_module_info_win32(pid, exe_name)
            if not module_base:
                pm.close_process()
                return False, False, False

            exe_path = _query_process_image_path(handle)
            exe_ver = _query_exe_file_version(exe_path)
            if exe_ver:
                self.exe_version = exe_ver
            profile_key = _profile_key_for_process_name(exe_name)
            fallback_profile = _PROFILE_INDEX[profile_key]

            resolved: ResolvedUDMLayout | None = None
            if not self.use_abs and not self._custom_base_offset:
                resolved = _resolve_layout_from_process(pm, module_base, exe_path)

            if resolved is not None:
                base_offset = resolved.base_offset
                sub_delta = resolved.sub_offset_delta
                strategy = resolved.strategy
            elif self._custom_base_offset:
                base_offset = self.base_offset
                sub_delta = self.sub_offset_delta
                strategy = "config"
            else:
                base_offset = fallback_profile.base_offset
                sub_delta = _SUB_OFFSET_DELTA
                strategy = "static-fallback"

            target: int | None = None
            if not self.use_abs:
                ptr_addr = module_base + base_offset
                raw_ptr = int(pm.read_longlong(ptr_addr))
                if raw_ptr:
                    # Temporarily check plausibility with candidate sub_delta.
                    prev_delta = self.sub_offset_delta
                    self.sub_offset_delta = sub_delta
                    plausible = self._is_plausible_color_manager(
                        pm, raw_ptr, module_base=module_base, module_size=module_size or 0
                    )
                    self.sub_offset_delta = prev_delta
                    if plausible:
                        target = raw_ptr
                    elif strategy == "static-fallback":
                        # Hardcoded RVA does not point at a valid ColorManager
                        # on this build; refuse to attach to garbage memory.
                        _log(
                            f"static fallback 0x{base_offset:X} invalid on "
                            f"{exe_name} (pid={pid}, ptr=0x{raw_ptr:X})"
                        )
                        pm.close_process()
                        return False, False, True
                elif strategy == "static-fallback":
                    # Without AOB confirmation, a zero pointer could mean either
                    # wrong version offset or process still starting; keep trying
                    # other PIDs first before giving up.
                    _log(
                        f"static fallback 0x{base_offset:X} read NULL on "
                        f"{exe_name} (pid={pid})"
                    )
                    pm.close_process()
                    return False, False, True

            self._apply_profile(profile_key)
            self.process_name = exe_name
            self.base_offset = base_offset
            self.sub_offset_delta = sub_delta
            self.sub_space_offsets = build_space_offsets(self.r_off + self.sub_offset_delta)
            self.resolve_strategy = strategy
            self.pm = pm
            self.pid = pid
            self.module_base = module_base
            self.target = target
            self.exe_version = exe_ver
            self._resolve_fail_count = 0
            self.last_error = ""
            self.permission_issue = False
            self._log_connect_status()
            return True, False, False
        except Exception as exc:
            _log(f"_try_open_pid(pid={pid}, {exe_name}) exception: {exc}")
            pm.close_process()
            return False, False, False

    def connect(self) -> bool:
        """Attach to a running UDM Paint process with cross-version AOB support.

        Enumerates all running ``UDMPaint*.exe`` processes (prioritizing the
        foreground / visible window over background zombie processes), opens
        with minimal required memory rights, and resolves the ColorManager
        pointer dynamically via PE ``.text`` signature scanning.
        """
        self.last_error = ""
        self.permission_issue = False

        # 1. Preferred Win32 path: multi-PID enumeration + minimal rights + AOB.
        candidates = self._discover_candidate_processes()
        if candidates:
            saw_denied = False
            saw_layout_mismatch = False
            # If multiple candidates exist, prefer one whose ColorManager pointer
            # is already initialized (non-NULL), keeping a booting visible process
            # as fallback if every live process is still initializing.
            booting_fallback: tuple[int, str] | None = None
            for pid, exe_name in candidates:
                ok, denied, mismatch = self._try_open_pid(pid, exe_name)
                if ok:
                    if self.target is not None or self.use_abs:
                        return True
                    # AOB succeeded but ColorManager* is still NULL (UDM booting
                    # or zombie). Remember the first one and check remaining PIDs.
                    if booting_fallback is None:
                        booting_fallback = (pid, exe_name)
                    self._drop_connection()
                if denied:
                    saw_denied = True
                if mismatch:
                    saw_layout_mismatch = True

            if booting_fallback is not None:
                ok, _, _ = self._try_open_pid(*booting_fallback)
                if ok:
                    return True

            if saw_denied:
                self.permission_issue = True
                self.last_error = _UDM_PERM_ERROR_MSG
            elif saw_layout_mismatch:
                self.last_error = _UDM_LAYOUT_ERROR_MSG
            return False

        # 2. Legacy Pymem fallback (primarily for non-Win32 test mocks / custom setups).
        if Pymem is None or module_from_name is None:
            return False

        requested = self._profile
        profile_candidates = [requested] + [p for p in _PROFILES if p is not requested]
        errors = []
        for candidate in profile_candidates:
            self._apply_profile(candidate.key)
            if self._try_open_with(candidate):
                if candidate is not requested:
                    _log(f"Auto-detected version {candidate.key} from process {candidate.process_name}")
                self._log_connect_status()
                return True
            errors.append(f"{candidate.process_name}: connection refused")

        self._apply_profile(requested.key)
        _log(f"connect failed: {' | '.join(errors) if errors else 'unknown error'}")
        return False

    def _try_open_with(self, profile: _UDMBuildProfile) -> bool:
        """Attempt a legacy Pymem connection against ``profile``."""
        try:
            self.pm = Pymem(profile.process_name)
            self.pid = self.pm.process_id
            mod = module_from_name(self.pm.process_handle, profile.process_name)
            if mod is None:
                raise ValueError("module not found")
            module_base = mod.lpBaseOfDll
            self.module_base = module_base
            ptr_addr = module_base + profile.base_offset
            raw_ptr = int(self.pm.read_longlong(ptr_addr))
            self.target = raw_ptr if raw_ptr else None
            self.resolve_strategy = "pymem-static"
            return True
        except Exception:
            if self.pm is not None:
                try:
                    self.pm.close_process()
                except Exception:
                    pass
            self.pm = None
            self.pid = None
            self.module_base = None
            self.target = None
            return False

    def _log_connect_status(self) -> None:
        target_str = f"0x{self.target:X}" if self.target is not None else "NULL"
        if self.use_abs:
            _log(
                f"Connected to {self.process_name}: "
                f"PID={self.pid} Version={self.current_version} "
                f"Strategy={self.resolve_strategy} "
                f"BaseOffset=0x{self.base_offset:X} Target={target_str} "
                f"AbsR=0x{self.abs_r:X} AbsG=0x{self.abs_g:X} AbsB=0x{self.abs_b:X} "
                f"AbsMode={self.abs_mode}"
            )
        else:
            _log(
                f"Connected to {self.process_name}: "
                f"PID={self.pid} Version={self.current_version} "
                f"Strategy={self.resolve_strategy} "
                f"BaseOffset=0x{self.base_offset:X} SubDelta=0x{self.sub_offset_delta:X} "
                f"Target={target_str} "
                f"R_off=0x{self.r_off:X} G_off=0x{self.g_off:X} B_off=0x{self.b_off:X}"
            )

    def _drop_connection(self) -> None:
        if self.pm is not None:
            try:
                self.pm.close_process()
            except Exception:
                pass
        self.pm = None
        self.pid = None
        self.module_base = None
        self.target = None
        self._resolve_fail_count = 0

    # ----- memory accessors ----------------------------------------------
    def _read_u32(self, address: int) -> int:
        assert self.pm is not None
        return int(self.pm.read_int(address)) & 0xFFFFFFFF

    def _write_u32(self, address: int, value: int) -> None:
        assert self.pm is not None
        self.pm.write_int(address, _u32_to_signed(value))

    def _snapshot_color_slot(self, base_addr: int) -> dict[str, dict[str, Any]]:
        snapshots: dict[str, dict[str, Any]] = {}
        for space_name, offsets in self.space_offsets.items():
            raws = tuple(self._read_u32(base_addr + off) for off in offsets)
            snapshots[space_name] = {
                "offsets": offsets,
                "raws": raws,
                "values": decode_space_raws(space_name, raws),
            }
        return snapshots

    def _resolve_space_addresses(self) -> dict[str, tuple[int, ...]] | None:
        """Re-resolve the color slot pointer (or honor absolute-address mode).

        Pointer mode re-reads the anchor pointer on every call and only
        adopts a new target when it points at plausible data, so a
        transient zero-initialized buffer (e.g. while UDM's color wheel
        is mid-drag) can't hijack the slot pointer.  Absolute-address
        mode bypasses the pointer chase entirely and returns whatever
        addresses the user configured.
        """
        if self.pm is None:
            return None

        if self.use_abs:
            if self.abs_r and self.abs_g and self.abs_b:
                addrs = build_space_addresses(self.abs_r)
                # 配置提供的是三个独立通道地址：RGB 三通道使用各自的
                # 绝对地址（可能不连续）；HSV/HLS/CMYK 仍以 abs_r 为
                # 结构锚点连续排布（配置只给通道级地址）。
                rgb_addrs = list(addrs["rgb"])
                rgb_addrs[1] = self.abs_g
                rgb_addrs[2] = self.abs_b
                addrs["rgb"] = tuple(rgb_addrs)
                self._resolve_fail_count = 0
                return addrs
            self._resolve_fail_count += 1
            if self._resolve_fail_count >= self._RESOLVE_FAIL_LIMIT:
                _log("_resolve_space_addresses: abs addresses invalid for too long — dropping")
                self._drop_connection()
            return None

        if self.module_base is None:
            return None

        try:
            fresh_pointer = int(self.pm.read_longlong(self.module_base + self.base_offset))
            if fresh_pointer:
                try:
                    probe = self._snapshot_color_slot(fresh_pointer)
                    if any_space_has_nonzero_raws(probe) or self.target is None:
                        self.target = fresh_pointer
                except Exception:
                    pass
        except Exception:
            pass

        if self.target is None:
            self._count_resolve_failure()
            return None

        # Validate the cached target is still readable.
        try:
            self._snapshot_color_slot(self.target)
        except Exception as exc:
            _log(f"_resolve_space_addresses: target 0x{self.target:X} unreadable: {exc}")
            self.target = None
            self._count_resolve_failure()
            return None

        self._resolve_fail_count = 0
        return {
            name: tuple(self.target + off for off in offsets)
            for name, offsets in self.space_offsets.items()
        }

    def _count_resolve_failure(self) -> None:
        """Increment the failure counter; drop the connection when the
        target process is very likely gone, so the next access reconnects
        (pm 残留非 None 时重连入口永远不触发，UDM 重启后一直未连接)."""
        self._resolve_fail_count += 1
        if self._resolve_fail_count >= self._RESOLVE_FAIL_LIMIT:
            _log(f"_resolve_space_addresses: {self._resolve_fail_count} consecutive "
                 f"failures — dropping connection")
            self._drop_connection()

    def _read_transparent_flag(self) -> bool:
        """Return True when UDM's current drawing color is transparent."""
        if self.pm is None or self.target is None:
            if not self.connect() or self.target is None:
                return False
        try:
            return self._read_u32(self.target + _TRANSPARENT_FLAG_OFFS) == _TRANSPARENT_FLAG_ON
        except Exception:
            return False

    def _write_transparent_flag(self, transparent: bool) -> bool:
        """Set or clear the transparent flag in UDM memory."""
        if self.pm is None or self.target is None:
            if not self.connect() or self.target is None:
                return False
        try:
            self._write_u32(
                self.target + _TRANSPARENT_FLAG_OFFS,
                _TRANSPARENT_FLAG_ON if transparent else 0,
            )
            _log(f"set_color: transparent={transparent}")
            return True
        except Exception as exc:
            _log(f"_write_transparent_flag: exception: {exc}")
            return False

    def get_active_slot_index(self) -> int | None:
        """Current active-slot index: 0 = main (fg), 1 = sub (bg).

        Returns None while the active slot is transparent (_TRANSPARENT_FLAG_ON).
        """
        if self.pm is None or self.target is None:
            if not self.connect() or self.target is None:
                return None
        try:
            raw = self._read_u32(self.target + _TRANSPARENT_FLAG_OFFS)
        except Exception:
            return None
        if raw == _TRANSPARENT_FLAG_ON:
            return None
        return int(raw & 0xFF)

    # ----- public color access -------------------------------------------
    def get_color(self) -> dict[str, int] | None:
        if self.pm is None and not self.connect():
            return None

        space_addrs = self._resolve_space_addresses()
        if not space_addrs:
            _log("get_color: no usable addresses resolved")
            return None

        snapshots: dict[str, dict[str, Any]] = {}
        try:
            for space_name, addresses in space_addrs.items():
                raws = tuple(self._read_u32(addr) for addr in addresses)
                if self.target is not None and not self.use_abs:
                    offsets = tuple(addr - self.target for addr in addresses)
                else:
                    offsets = addresses
                snapshots[space_name] = {
                    "offsets": offsets,
                    "raws": raws,
                    "values": decode_space_raws(space_name, raws),
                }
        except Exception as exc:
            _log(f"get_color: read error: {exc}")
            self.target = None
            self._count_resolve_failure()
            return None

        source_space, rgb, source_values = resolve_active_rgb(snapshots)
        if source_space == "hsv":
            h_val = source_values.get("h", 0)
            s_val = source_values.get("s", 0)
            if h_val > 0 or s_val > 1:
                self._last_hsv_h = h_val
            if source_values.get("v", 0) > 1:
                self._last_hsv_s = s_val
        source_raws = snapshots[source_space]["raws"]
        rgb["transparent"] = 1 if self._read_transparent_flag() else 0
        rgb["index"] = 0
        _log(
            "get_color: "
            f"source={source_space} "
            f"offsets={snapshots[source_space]['offsets']} "
            f"raw={[f'0x{raw:08X}' for raw in source_raws]} "
            f"values={format_space_values(source_space, source_values)} "
            f"-> RGB=[{rgb['r']}, {rgb['g']}, {rgb['b']}]"
        )
        return rgb

    def get_sub_color(self) -> dict[str, int] | None:
        """Read the UDM sub-color (background) slot as 8-bit RGB."""
        if self.pm is None and not self.connect():
            return None

        if self.target is None:
            space_addrs = self._resolve_space_addresses()
            if not space_addrs or self.target is None:
                return None

        try:
            snapshots: dict[str, dict[str, Any]] = {}
            for space_name, offsets in self.sub_space_offsets.items():
                raws = tuple(self._read_u32(self.target + off) for off in offsets)
                snapshots[space_name] = {
                    "offsets": offsets,
                    "raws": raws,
                    "values": decode_space_raws(space_name, raws),
                }

            source_space, rgb, source_values = resolve_active_rgb(snapshots)
            return {
                "r": _clamp_byte(rgb["r"]),
                "g": _clamp_byte(rgb["g"]),
                "b": _clamp_byte(rgb["b"]),
                "transparent": 0,
                "index": 1,
            }
        except Exception as exc:
            _log(f"get_sub_color: exception: {exc}")
            return None

    def set_color(
        self,
        r: int,
        g: int,
        b: int,
        source_space: str | None = None,
        source_values: Mapping[str, float] | None = None,
        transparent: bool = False,
        color_index: int = 0,
        *,
        activate: bool = True,
    ) -> bool:
        if self.pm is None and not self.connect():
            return False

        if transparent:
            # Transparent belongs to the ACTIVE slot: activate the target slot first,
            # then set the transparent flag.
            try:
                if self.target is not None:
                    self._write_u32(self.target + _TRANSPARENT_FLAG_OFFS, 1 if color_index == 1 else 0)
                return self._write_transparent_flag(True)
            except Exception as exc:
                _log(f"set_color (transparent): exception: {exc}")
                return False

        if color_index == 1:
            # Sub slot (background)
            if self.target is None and not self._resolve_space_addresses():
                return False
            if self.target is None:
                return False
            rgb = {"r": _clamp_byte(r), "g": _clamp_byte(g), "b": _clamp_byte(b)}
            try:
                if source_space and source_values and source_space in SPACE_ORDER:
                    source_rgb_float = space_to_rgb_float(source_space, source_values)
                    source_rgb = {
                        "r": int(round(source_rgb_float["r"])),
                        "g": int(round(source_rgb_float["g"])),
                        "b": int(round(source_rgb_float["b"])),
                    }
                else:
                    source_rgb = rgb
                    source_space = None

                hsv_vals = rgb_to_space_values("hsv", source_rgb)
                for space_name in SPACE_ORDER:
                    if space_name == source_space and source_values:
                        encoded = encode_space_values_float(space_name, source_values)
                    elif space_name == "hsv":
                        encoded = encode_space_values(space_name, hsv_vals)
                    else:
                        encoded = encode_space_values(space_name, rgb_to_space_values(space_name, source_rgb))
                    for off, raw in zip(self.sub_space_offsets[space_name], encoded):
                        self._write_u32(self.target + off, raw)

                # Activate the sub slot (writing 1 to +0x08) only when requested
                if activate:
                    self._write_u32(self.target + _TRANSPARENT_FLAG_OFFS, 1)
                _log(f"set_color (sub): RGB=[{rgb['r']}, {rgb['g']}, {rgb['b']}]")
                return True
            except Exception as exc:
                _log(f"set_color (sub): exception: {exc}")
                return False

        # Main slot (color_index == 0)
        space_addrs = self._resolve_space_addresses()
        if not space_addrs or self.target is None:
            _log("set_color: no usable addresses resolved")
            return False

        rgb = {"r": _clamp_byte(r), "g": _clamp_byte(g), "b": _clamp_byte(b)}
        try:
            if source_space and source_values and source_space in SPACE_ORDER:
                source_rgb_float = space_to_rgb_float(source_space, source_values)
                source_rgb = {
                    "r": int(round(source_rgb_float["r"])),
                    "g": int(round(source_rgb_float["g"])),
                    "b": int(round(source_rgb_float["b"])),
                }
            else:
                source_rgb = rgb
                source_space = None

            hsv_vals: dict[str, Any] = rgb_to_space_values("hsv", source_rgb)
            if hsv_vals["s"] < 1:
                hsv_vals["h"] = self._last_hsv_h
            else:
                self._last_hsv_h = hsv_vals["h"]
            if hsv_vals["v"] < 1:
                hsv_vals["s"] = self._last_hsv_s
            else:
                self._last_hsv_s = hsv_vals["s"]

            for space_name in SPACE_ORDER:
                if space_name == source_space and source_values:
                    encoded = encode_space_values_float(space_name, source_values)
                elif space_name == "hsv":
                    values = hsv_vals
                    encoded = encode_space_values(space_name, values)
                else:
                    values = rgb_to_space_values(space_name, source_rgb)
                    encoded = encode_space_values(space_name, values)
                for addr, raw in zip(space_addrs[space_name], encoded):
                    self._write_u32(addr, raw)

            # Activate main slot (writing 0 to +0x08, clearing transparent flag) only when requested
            if activate:
                self._write_u32(self.target + _TRANSPARENT_FLAG_OFFS, 0)
            _log(
                "set_color (main): "
                f"RGB=[{rgb['r']}, {rgb['g']}, {rgb['b']}] "
                f"synced_spaces={list(SPACE_ORDER)}"
            )
            return True
        except Exception as exc:
            _log(f"set_color (main): exception: {exc}")
            return False

    # ----- introspection --------------------------------------------------
    def status_lite(self) -> dict[str, object]:
        """Non-blocking diagnostic snapshot (never triggers connect/scan)."""
        connected = self.pm is not None and (self.target is not None or self.use_abs)
        return {
            "connected": bool(connected),
            "processName": self.process_name,
            "version": self.current_version,
            "exeVersion": self.exe_version,
            "strategy": self.resolve_strategy,
            "baseOffset": f"0x{self.base_offset:X}",
            "subDelta": f"0x{self.sub_offset_delta:X}",
            "pid": self.pid if connected else None,
            "lastError": self.last_error,
            "permissionIssue": self.permission_issue,
        }

    def status(self) -> dict[str, object]:
        if self.pm is None:
            self.connect()
        space_addrs = self._resolve_space_addresses() if self.pm is not None else None
        connected = (
            self.pm is not None
            and (self.target is not None or self.use_abs)
            and space_addrs is not None
        )
        return {
            "connected": bool(connected),
            "pid": self.pid if connected else None,
            "baseOffset": f"0x{self.base_offset:X}",
            "subDelta": f"0x{self.sub_offset_delta:X}",
            "strategy": self.resolve_strategy,
            "target": f"0x{self.target:X}" if connected and self.target is not None else None,
            "version": self.current_version,
            "exeVersion": self.exe_version,
            "processName": self.process_name,
            "lastError": self.last_error,
            "permissionIssue": self.permission_issue,
        }

    def dump(self) -> dict[str, object]:
        """Diagnostic snapshot of the color slot for debugging."""
        if self.pm is None and not self.connect():
            return {"error": "not connected"}
        if self._resolve_space_addresses() is None or self.target is None:
            return {"error": "not connected"}
        assert self.pm is not None
        assert self.target is not None

        samples = []
        for off in range(0, 0x60, 0x8):
            addr = self.target + off
            raw = self.pm.read_bytes(addr, 8)
            lo = struct.unpack("<f", raw[:4])[0]
            hi = struct.unpack("<f", raw[4:])[0]
            f64 = struct.unpack("<d", raw)[0]
            u64 = struct.unpack("<Q", raw)[0]
            samples.append({
                "offset": hex(off),
                "f32_lo": lo,
                "f32_hi": hi,
                "f64":    f64,
                "hex":    f"0x{u64:016X}",
            })

        snapshots = self._snapshot_color_slot(self.target)
        spaces = []
        for space_name in SPACE_ORDER:
            snapshot = snapshots[space_name]
            spaces.append({
                "space":    space_name,
                "offsets":  [hex(off) for off in snapshot["offsets"]],
                "raw_hex":  [f"0x{raw:08X}" for raw in snapshot["raws"]],
                "values":   snapshot["values"],
                "asText":   format_space_values(space_name, snapshot["values"]),
            })
        return {"target": f"0x{self.target:X}", "spaces": spaces, "samples": samples}

    # ----- debugging probes ----------------------------------------------
    def poke_abs(self, addr: int, value: int) -> bool:
        """Write a single u32 to an absolute address (testing helper)."""
        if self.pm is None and not self.connect():
            return False
        try:
            self._write_u32(addr, value)
            return True
        except Exception as exc:
            _log(f"poke_abs: {exc}")
            return False

    def poke_trio(self, addr: int, vr: int, vg: int, vb: int) -> bool:
        """Write three consecutive u32s starting at ``addr`` (testing helper)."""
        if self.pm is None and not self.connect():
            return False
        try:
            self._write_u32(addr + 0, vr)
            self._write_u32(addr + 4, vg)
            self._write_u32(addr + 8, vb)
            return True
        except Exception as exc:
            _log(f"poke_trio: {exc}")
            return False

    def find_rgb(
        self,
        r: int,
        g: int,
        b: int,
        scan_size: int = 0x800,
        max_results: int = 10,
    ) -> dict[str, object]:
        """Scan the first ``scan_size`` bytes of the slot for trio offsets."""
        if self.pm is None and not self.connect():
            return {"error": "not connected"}
        if self._resolve_space_addresses() is None or self.target is None:
            return {"error": "not connected"}
        assert self.pm is not None
        assert self.target is not None

        expected = [_clamp_byte(r), _clamp_byte(g), _clamp_byte(b)]
        candidates = []
        for off in range(0, max(0, scan_size - 8), 4):
            addrs = [self.target + off, self.target + off + 4, self.target + off + 8]
            raws = [self._read_u32(addrs[0]), self._read_u32(addrs[1]), self._read_u32(addrs[2])]
            mode_name, scale_name, recovered = _detect_encoding(raws)
            if mode_name == "unknown":
                continue
            distance = (
                abs(recovered[0] - expected[0])
                + abs(recovered[1] - expected[1])
                + abs(recovered[2] - expected[2])
            )
            penalty = {"u16x2_dup": 0, "u8x4_dup": 5, "float32": 10}.get(mode_name, 30)
            candidates.append({
                "score":     distance + penalty,
                "dist":      distance,
                "mode":      mode_name,
                "scale":     scale_name,
                "offsets":   [off, off + 4, off + 8],
                "addresses": addrs,
                "rgb":       recovered,
                "raw_hex":   [f"0x{raws[0]:08X}", f"0x{raws[1]:08X}", f"0x{raws[2]:08X}"],
            })
        candidates.sort(key=lambda x: (x["score"], x["dist"]))
        return {
            "target":      f"0x{self.target:X}",
            "expected":    {"r": expected[0], "g": expected[1], "b": expected[2]},
            "count":       len(candidates),
            "candidates":  candidates[: max(1, max_results)],
        }
