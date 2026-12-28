#!/usr/bin/env python3

"""SAI2 color synchronization via direct process memory access.

Reads and writes the active brush color of PaintTool SAI2 by attaching to
the running process. Pattern-based signature scanning resolves the color
slot address across SAI2 builds, with a fixed fallback offset for older
known binaries. The connection is cached and lazily re-established when
the cached handle stops being readable.
"""

import ctypes
import os
import struct
import sys
from ctypes import wintypes
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional, Tuple

from core import sai2_ui_refresh
from core.swap_slot_coordinator import (
    PhysicalPaletteSnapshot,
    SwapPollResult,
    SwapSlotCoordinator,
    SwapWritePlan,
)

# Windows API constants for process memory access
PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
PROCESS_VM_OPERATION = 0x0008
PROCESS_QUERY_INFORMATION = 0x0400
TH32CS_SNAPPROCESS = 0x2
TH32CS_SNAPMODULE = 0x8
TH32CS_SNAPMODULE32 = 0x10

# Build-specific instruction signatures used to locate the color slot.
# The signature is the instruction that writes the active brush color
# into a globally-preserved slot. The matching address resolves a
# [rip+disp32] operand to recover the actual color address.
#
# pre-2024:   B9 03 00 00 00 88 05 ?? ?? ?? ??
# after-2024: E8 ?? ?? ?? ?? B9 01 00 00 00 88 05 ?? ?? ?? ??
# after-2026: 8B C1 C1 E8 10 8B D1 88 0D ?? ?? ?? ??
DEFAULT_VERSION = "pre-2024-sai2"

SIGNATURES: dict[str, dict[str, Any]] = {
    "pre-2024-sai2": {
        "pattern": [0xB9, 0x03, 0x00, 0x00, 0x00, 0x88, 0x05, None, None, None, None],
        "disp_offset": 7,        # first byte of the [rip+disp32] operand
        "next_rip_offset": 11,   # RIP position after the matched instruction
    },
    "after-2024-sai2": {
        "pattern": [0xE8, None, None, None, None, 0xB9, 0x01, 0x00, 0x00, 0x00, 0x88, 0x05, None, None, None, None],
        "disp_offset": 12,
        "next_rip_offset": 16,
    },
    "after-2026-sai2": {
        "pattern": [0x8B, 0xC1, 0xC1, 0xE8, 0x10, 0x8B, 0xD1, 0x88, 0x0D, None, None, None, None],
        "disp_offset": 9,
        "next_rip_offset": 13,
    },
}

# Fallback fixed offsets for known builds, used only when pattern scan fails
KNOWN_OFFSETS: dict[str, int] = {
    "default": 0x303DC0,  # 2021.5.28 build
    "after-2026-sai2": 0x4786D0,  # 2026.09.21 build
}

from core.logging_utils import get_logger, log_throttled

_logger = get_logger("sai2")
DEBUG = False


def _log(msg: str) -> None:
    if DEBUG:
        _logger.info("[SAI2Sync] %s", msg)


def _normalize_version(version: str | None) -> str:
    s = str(version or "").strip().lower()
    if s in (
        "after-2026-sai2",
        "after2026sai2",
        "after-2026",
        "after2026",
        "2026",
        "2026.09",
    ):
        return "after-2026-sai2"
    if s in (
        "after-2024-sai2",
        "after2024sai2",
        "after-2024",
        "after2024",
        "sfter2024sai2",
    ):
        return "after-2024-sai2"
    return "pre-2024-sai2"


def _is_auto_version(version: object) -> bool:
    """True when the caller asked for automatic signature detection."""
    return str(version or "").strip().lower() in ("", "auto")


def _clamp8(value: int) -> int:
    return max(0, min(255, int(value)))


class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_char * 260),
    ]


class MODULEENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.POINTER(ctypes.c_byte)),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", ctypes.c_char * 256),
        ("szExePath", ctypes.c_char * 260),
    ]


_kernel32 = ctypes.windll.kernel32

# ── 64 位安全：显式声明参数/返回类型 ─────────────────────────────
# 不设 restype 时 OpenProcess/CreateToolhelp32Snapshot 的 HANDLE 按
# 32 位 c_int 截断返回，高句柄值下会得到错误句柄或误判失败。
_kernel32.OpenProcess.restype = ctypes.c_void_p
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
_kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
_kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
_kernel32.Process32First.argtypes = (ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32))
_kernel32.Process32Next.argtypes = (ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32))
_kernel32.Module32First.argtypes = (ctypes.c_void_p, ctypes.POINTER(MODULEENTRY32))
_kernel32.Module32Next.argtypes = (ctypes.c_void_p, ctypes.POINTER(MODULEENTRY32))
_kernel32.ReadProcessMemory.argtypes = (
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
)
_kernel32.ReadProcessMemory.restype = wintypes.BOOL
_kernel32.WriteProcessMemory.argtypes = (
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
)
_kernel32.WriteProcessMemory.restype = wintypes.BOOL


def _find_process(name: str) -> int | None:
    """Locate a process id by image name."""
    name_lower = name.lower().encode("utf-8")
    snapshot = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF, -1):
        return None

    pe = PROCESSENTRY32()
    pe.dwSize = ctypes.sizeof(PROCESSENTRY32)

    pid: int | None = None
    fallback_pid: int | None = None
    try:
        if _kernel32.Process32First(snapshot, ctypes.byref(pe)):
            while True:
                exe_lower = pe.szExeFile.lower()
                if exe_lower == name_lower:
                    pid = pe.th32ProcessID
                    break
                if fallback_pid is None and exe_lower.startswith(b"sai2") and exe_lower.endswith(b".exe"):
                    fallback_pid = pe.th32ProcessID
                if not _kernel32.Process32Next(snapshot, ctypes.byref(pe)):
                    break
    finally:
        _kernel32.CloseHandle(snapshot)
    return pid if pid is not None else fallback_pid


def _get_module_info(pid: int, module_name: str) -> tuple[int | None, int | None]:
    """Return (base_addr, module_size) for the named module inside the process."""
    name_lower = module_name.lower().encode("utf-8")
    snapshot = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
    if not snapshot or snapshot in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF, -1):
        return None, None

    me = MODULEENTRY32()
    me.dwSize = ctypes.sizeof(MODULEENTRY32)

    base_addr: int | None = None
    mod_size: int | None = None
    first_base: int | None = None
    first_size: int | None = None
    try:
        if _kernel32.Module32First(snapshot, ctypes.byref(me)):
            while True:
                cand_base = ctypes.cast(me.modBaseAddr, ctypes.c_void_p).value
                cand_size = me.modBaseSize
                if first_base is None:
                    first_base, first_size = cand_base, cand_size
                mod_lower = me.szModule.lower()
                if mod_lower == name_lower or (mod_lower.startswith(b"sai2") and mod_lower.endswith(b".exe")):
                    base_addr = cand_base
                    mod_size = cand_size
                    break
                if not _kernel32.Module32Next(snapshot, ctypes.byref(me)):
                    break
    finally:
        _kernel32.CloseHandle(snapshot)
    if base_addr is None and first_base is not None:
        return first_base, first_size
    return base_addr, mod_size


def _read_memory(handle, address: int, size: int) -> bytes | None:
    buffer = ctypes.create_string_buffer(size)
    bytes_read = ctypes.c_size_t()
    if _kernel32.ReadProcessMemory(handle, ctypes.c_void_p(address), buffer, size, ctypes.byref(bytes_read)):
        return buffer.raw[: bytes_read.value]
    return None


def _write_memory(handle, address: int, data) -> bool:
    buffer = ctypes.create_string_buffer(bytes(data))
    bytes_written = ctypes.c_size_t()
    result = _kernel32.WriteProcessMemory(handle, ctypes.c_void_p(address), buffer, len(data), ctypes.byref(bytes_written))
    # 必须校验实际写入字节数：部分写入（跨页/权限边缘）会返回成功但
    # 把 B/G/R 通道写错位，读回的是坏颜色。
    return result != 0 and bytes_written.value == len(data)


def _read_chunk_resilient(handle, base: int, offset: int, read_size: int) -> tuple[int, bytes] | None:
    """Read a memory chunk, skipping the 4KB PE header page if protected."""
    data = _read_memory(handle, base + offset, read_size)
    if data:
        return offset, data
    if offset == 0 and read_size > 0x1000:
        data = _read_memory(handle, base + 0x1000, read_size - 0x1000)
        if data:
            return 0x1000, data
    return None


@dataclass
class SAI2MemoryLayout:
    """Physical colour-block layout verified from SAI2's own swap routine.

    ``main_addr`` is always known; every other field is set only when the
    corresponding structure was actually verified in the binary.  Writing an
    unverified offset could corrupt an unknown future build, so unknowns stay
    ``None`` and :meth:`capabilities` reports only what is safe to use.
    """

    main_addr: int
    sub_addr: int | None = None
    main_alpha_addr: int | None = None
    sub_alpha_addr: int | None = None
    main_picker_addr: int | None = None
    sub_picker_addr: int | None = None
    main_picker_alpha_addr: int | None = None
    sub_picker_alpha_addr: int | None = None
    panel_mode_addr: int | None = None
    verified_by: str = "main-only"

    def capabilities(self) -> list[str]:
        """Subset of ``sub, transparent, picker, sub_picker, picker_alpha, panel_mode``."""
        out: list[str] = []
        if self.sub_addr is not None:
            out.append("sub")
        if self.main_alpha_addr is not None:
            out.append("transparent")
        if self.main_picker_addr is not None:
            out.append("picker")
        if self.sub_picker_addr is not None:
            out.append("sub_picker")
        if self.main_picker_alpha_addr is not None:
            out.append("picker_alpha")
        if self.panel_mode_addr is not None:
            out.append("panel_mode")
        return out


def _i32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<i", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def _x64_has_slot_writeback(
    data: bytes, chunk_base: int, start: int, main_addr: int, sub_addr: int,
    window: int = 48,
) -> bool:
    """True when a store to main/sub appears within *window* bytes of *start*.

    This is what separates the real ``SwapMainSubColor`` code site from the
    2026 x64 false positive at RVA ``0x1FA31C``, which loads the same two
    globals but never writes them back.
    """
    end = min(len(data) - 5, start + window + 1)
    for pos in range(max(0, start), max(0, end)):
        if data[pos:pos + 2] not in (b"\x89\x05", b"\x89\x0D"):
            continue
        target = chunk_base + pos + 6 + _i32(data, pos + 2)
        if target in (main_addr, sub_addr):
            return True
    return False


def _x86_has_slot_writeback(
    data: bytes, main_addr: int, sub_addr: int, start: int,
) -> bool:
    end = min(len(data) - 3, start + 41)
    for pos in range(max(0, start), max(0, end)):
        if data[pos:pos + 2] in (
            b"\x89\x05", b"\x89\x0D", b"\x89\x15", b"\x89\x1D",
            b"\x89\x25", b"\x89\x2D", b"\x89\x35", b"\x89\x3D",
        ) and pos + 6 <= len(data):
            target = _u32(data, pos + 2)
            if target in (main_addr, sub_addr):
                return True
        elif data[pos] == 0xA3 and pos + 5 <= len(data):
            target = _u32(data, pos + 1)
            if target in (main_addr, sub_addr):
                return True
    return False


def _layout_from_x64_site(
    data: bytes, chunk_base: int, pos: int, main_addr: int,
) -> SAI2MemoryLayout:
    main_picker = sub_picker = None
    main_alpha = sub_alpha = None
    main_picker_alpha = sub_picker_alpha = None
    start = max(0, pos - 32)
    end = min(len(data), pos + 96)

    for off in range(start, end):
        if off + 7 <= len(data) and data[off:off + 3] in (
            b"\x0F\x10\x0D", b"\x0F\x28\x05", b"\x0F\x29\x05", b"\x0F\x11\x0D",
        ):
            target = chunk_base + off + 7 + _i32(data, off + 3)
            if target == main_addr - 0x20:
                main_picker = target
            elif target == main_addr - 0x10:
                sub_picker = target
        if (off + 7 <= len(data) and data[off:off + 2] == b"\xC6\x05"
                and data[off + 6] == 0xFF):
            target = chunk_base + off + 7 + _i32(data, off + 2)
            if target == main_addr + 3:
                main_alpha = target
            elif target == main_addr + 7:
                sub_alpha = target
        if off + 8 <= len(data) and data[off:off + 4] == b"\xF3\x0F\x11\x05":
            target = chunk_base + off + 8 + _i32(data, off + 4)
            if target == main_addr - 0x14:
                main_picker_alpha = target
            elif target == main_addr - 0x04:
                sub_picker_alpha = target

    return SAI2MemoryLayout(
        main_addr=main_addr,
        sub_addr=main_addr + 4,
        main_alpha_addr=main_alpha,
        sub_alpha_addr=sub_alpha,
        main_picker_addr=main_picker,
        sub_picker_addr=sub_picker,
        main_picker_alpha_addr=main_picker_alpha,
        sub_picker_alpha_addr=sub_picker_alpha,
        verified_by="signature:x64-swap",
    )


def _layout_from_x86_site(
    data: bytes, pos: int, main_addr: int,
) -> SAI2MemoryLayout:
    main_picker = sub_picker = None
    main_picker_alpha = sub_picker_alpha = None
    start = max(0, pos - 32)
    end = min(len(data), pos + 96)

    for off in range(start, end):
        if off + 7 <= len(data) and data[off:off + 3] in (
            b"\x0F\x10\x0D", b"\x0F\x28\x05", b"\x0F\x29\x05", b"\x0F\x11\x0D",
        ):
            target = _u32(data, off + 3)
            if target == main_addr - 0x20:
                main_picker = target
            elif target == main_addr - 0x10:
                sub_picker = target
        if off + 8 <= len(data) and data[off:off + 4] == b"\xF3\x0F\x11\x05":
            target = _u32(data, off + 4)
            if target == main_addr - 0x14:
                main_picker_alpha = target
            elif target == main_addr - 0x04:
                sub_picker_alpha = target

    return SAI2MemoryLayout(
        main_addr=main_addr,
        sub_addr=main_addr + 4,
        main_alpha_addr=main_addr + 3,
        sub_alpha_addr=main_addr + 7,
        main_picker_addr=main_picker,
        sub_picker_addr=sub_picker,
        main_picker_alpha_addr=main_picker_alpha,
        sub_picker_alpha_addr=sub_picker_alpha,
        verified_by="signature:x86-swap",
    )


def _probe_panel_mode_addr(
    handle, base: int, size: int, main_picker_addr: int,
) -> int | None:
    """Locate SAI2's global colour-wheel mode byte (0=vhsv, 1=hsl, 2=hsv).

    Derived purely from x64 code references to *main_picker_addr* with zero
    hardcoded offsets:
      1. Find ``LEA reg, [rip+disp32]`` loading *main_picker_addr* followed
         within 32 bytes by an indirect ``CALL [rip+disp32]``; pick the
         most-referenced converter slot ``fn_ptr``.
      2. Find ``MOV byte ptr [rip+disp32], imm8`` (``C6 05`` with ``imm8`` in
         ``{0, 1, 2}``) followed within 24 bytes by ``MOV [rip+disp32], reg``
         writing to ``fn_ptr``.
      3. Accept an address only when all three mode values ``{0, 1, 2}`` are
         written to it beside stores to ``fn_ptr`` and its live byte is in
         ``(0, 1, 2)``.
    """
    if not handle or not main_picker_addr or size < 32:
        return None
    scan_limit = min(size, 0x800000)
    CHUNK_SIZE = 0x100000
    OVERLAP = 0x40
    step = max(1, CHUNK_SIZE - OVERLAP)

    chunks: list[tuple[int, bytes]] = []
    fn_ptr_counts: dict[int, int] = {}

    for offset in range(0, scan_limit, step):
        read_size = min(CHUNK_SIZE, scan_limit - offset)
        if read_size < 16:
            continue
        res = _read_chunk_resilient(handle, base, offset, read_size)
        if not res:
            continue
        eff_offset, data = res
        if len(data) < 16:
            continue
        chunk_base = base + eff_offset
        chunks.append((chunk_base, data))

        # Pass 1: 48 8D <modrm(rip)> <disp32 -> main_picker_addr> ... FF 15 <disp32 -> fn_ptr>
        start = 0
        limit = len(data) - 7
        while start < limit:
            pos = data.find(b"\x48\x8D", start)
            if pos == -1 or pos + 7 > len(data):
                break
            start = pos + 2
            if (data[pos + 2] & 0xC7) != 0x05:
                continue
            if chunk_base + pos + 7 + _i32(data, pos + 3) != main_picker_addr:
                continue
            call_end = min(len(data) - 6, pos + 32)
            call_pos = data.find(b"\xFF\x15", pos + 7, call_end + 6)
            if call_pos != -1 and call_pos + 6 <= len(data):
                fn_ptr = chunk_base + call_pos + 6 + _i32(data, call_pos + 2)
                fn_ptr_counts[fn_ptr] = fn_ptr_counts.get(fn_ptr, 0) + 1

    if not fn_ptr_counts:
        return None

    fn_ptr = max(fn_ptr_counts, key=fn_ptr_counts.__getitem__)
    mode_writes: dict[int, set[int]] = {}

    # Pass 2: C6 05 <disp32 -> mode_addr> <0|1|2> followed within 24B by 48/4C 89 <modrm(rip)> <disp32 -> fn_ptr>
    for chunk_base, data in chunks:
        start = 0
        limit = len(data) - 14
        while start < limit:
            pos = data.find(b"\xC6\x05", start)
            if pos == -1 or pos + 14 > len(data):
                break
            start = pos + 2
            imm = data[pos + 6]
            if imm not in (0, 1, 2):
                continue
            store_end = min(len(data) - 7, pos + 24)
            matched_fn_store = False
            for j in range(pos + 7, store_end + 1):
                if (data[j] in (0x48, 0x4C)
                        and data[j + 1] == 0x89
                        and (data[j + 2] & 0xC7) == 0x05):
                    if chunk_base + j + 7 + _i32(data, j + 3) == fn_ptr:
                        matched_fn_store = True
                        break
            if matched_fn_store:
                mode_addr = chunk_base + pos + 7 + _i32(data, pos + 2)
                mode_writes.setdefault(mode_addr, set()).add(imm)

    candidates = [addr for addr, vals in mode_writes.items() if vals == {0, 1, 2}]
    if len(candidates) != 1:
        return None
    mode_addr = candidates[0]
    try:
        live = _read_memory(handle, mode_addr, 1)
    except Exception:
        return None
    if not live or len(live) < 1 or live[0] not in (0, 1, 2):
        return None
    return mode_addr


def _probe_layout_from_binary(
    handle, base: int, size: int, main_addr: int,
) -> SAI2MemoryLayout:
    """Verify SAI2's 40-byte colour block from its swap routine.

    Scans the module for the ``SwapMainSubColor`` code site (x64 RIP-relative
    or x86 absolute).  A match must load ``main_addr`` and ``main_addr + 4``
    *and* write at least one of them back, which rejects the unrelated 2026
    x64 site at RVA ``0x1FA31C``.  When no site matches, only offsets proven
    by the 8-byte slot block itself are reported; unknown picker offsets are
    left ``None`` so they can never be written on an unknown build.
    """
    CHUNK_SIZE = 0x100000
    OVERLAP = 0x100
    step = max(1, CHUNK_SIZE - OVERLAP)
    sub_addr = main_addr + 4

    for offset in range(0, size, step):
        read_size = min(CHUNK_SIZE, size - offset)
        if read_size < 16:
            continue
        res = _read_chunk_resilient(handle, base, offset, read_size)
        if not res:
            continue
        eff_offset, data = res
        chunk_base = base + eff_offset
        if len(data) < 16:
            continue

        # x64: 8B 05 [main] 8B 0D [sub]
        start = 0
        while True:
            pos = data.find(b"\x8B\x05", start)
            if pos == -1 or pos + 14 > len(data):
                break
            if data[pos + 6:pos + 8] == b"\x8B\x0D":
                m_addr = chunk_base + pos + 6 + _i32(data, pos + 2)
                s_addr = chunk_base + pos + 12 + _i32(data, pos + 8)
                if (m_addr == main_addr and s_addr == sub_addr
                        and _x64_has_slot_writeback(
                            data, chunk_base, pos, m_addr, s_addr)):
                    layout = _layout_from_x64_site(
                        data, chunk_base, pos, main_addr)
                    if layout.main_picker_addr is not None:
                        layout.panel_mode_addr = _probe_panel_mode_addr(
                            handle, base, size, layout.main_picker_addr,
                        )
                    return layout
            start = pos + 1

        # x86: A1 [abs main] 8B 0D [abs main+4]
        start = 0
        while True:
            pos = data.find(b"\xA1", start)
            if pos == -1 or pos + 11 > len(data):
                break
            if data[pos + 5:pos + 7] == b"\x8B\x0D":
                m_addr = _u32(data, pos + 1)
                s_addr = _u32(data, pos + 7)
                if (m_addr == main_addr and s_addr == sub_addr
                        and _x86_has_slot_writeback(
                            data, m_addr, s_addr, pos)):
                    return _layout_from_x86_site(data, pos, main_addr)
            start = pos + 1

    # No verified swap routine: use only what the slot block itself proves.
    try:
        raw = _read_memory(handle, main_addr, 8)
    except Exception:
        raw = None
    if raw is not None and len(raw) == 8 and raw[3] in (0x00, 0xFF) and raw[7] in (0x00, 0xFF):
        return SAI2MemoryLayout(
            main_addr=main_addr,
            sub_addr=sub_addr,
            main_alpha_addr=main_addr + 3,
            sub_alpha_addr=main_addr + 7,
            verified_by="heuristic:8b-slot",
        )
    return SAI2MemoryLayout(main_addr=main_addr, verified_by="main-only")


def _scan_pattern_masked(handle, base: int, size: int, pattern: list[int | None]) -> int | None:
    """Scan a memory region for a byte pattern that allows wildcard bytes (None)."""
    CHUNK_SIZE = 0x100000  # 1MB
    pattern_len = len(pattern)
    if pattern_len <= 0:
        return None

    fixed_indices = [i for i, b in enumerate(pattern) if b is not None]
    if not fixed_indices:
        return None
    anchor_idx = fixed_indices[0]
    anchor_byte = pattern[anchor_idx]
    assert anchor_byte is not None  # anchor position is a fixed byte in every signature
    step = max(1, CHUNK_SIZE - pattern_len)

    for offset in range(0, size, step):
        read_size = min(CHUNK_SIZE, size - offset)
        if read_size < pattern_len:
            continue
        res = _read_chunk_resilient(handle, base, offset, read_size)
        if not res:
            continue
        eff_offset, data = res

        start = 0
        while True:
            pos = data.find(bytes([anchor_byte]), start)
            if pos == -1:
                break

            cand = pos - anchor_idx
            if cand < 0 or cand + pattern_len > len(data):
                start = pos + 1
                continue

            matched = True
            for i in fixed_indices:
                if data[cand + i] != pattern[i]:
                    matched = False
                    break
            if matched:
                return base + eff_offset + cand

            start = pos + 1

    return None


def _scan_universal_fallbacks(
    handle,
    base: int,
    size: int,
    seen: set[int],
) -> tuple[int, str] | None:
    """Scan for build-invariant x64/x86 SAI2 color-slot instruction patterns.

    Used before falling back to KNOWN_OFFSETS so that 2020–2023 x64 builds,
    32-bit (x86) builds, and misconfigured version selections still resolve
    the exact active brush color address instead of a stale fixed offset.
    """
    CHUNK_SIZE = 0x100000
    OVERLAP = 32
    step = max(1, CHUNK_SIZE - OVERLAP)

    for offset in range(0, size, step):
        read_size = min(CHUNK_SIZE, size - offset)
        if read_size < 20:
            continue
        res = _read_chunk_resilient(handle, base, offset, read_size)
        if not res:
            continue
        eff_offset, data = res
        if len(data) < 20:
            continue
        chunk_base = base + eff_offset

        # 1. Universal x64 UpdateColorSlotFromFloats epilogue:
        #    88 05 [disp32] E8 ?? ?? ?? ?? 48 83 C4 38 C3
        start = 0
        while True:
            pos = data.find(b"\x48\x83\xC4\x38\xC3", start)
            if pos == -1:
                break
            if pos >= 11 and data[pos - 11:pos - 9] == b"\x88\x05" and data[pos - 5] == 0xE8:
                disp = struct.unpack_from("<i", data, pos - 9)[0]
                cand = chunk_base + (pos - 11) + 6 + disp
                if base <= cand < base + size and cand not in seen:
                    seen.add(cand)
                    if _read_memory(handle, cand, 3):
                        return cand, "signature:universal-epilogue"
            start = pos + 1

        # 2. Universal x64 SetMainColorFromPackedRGB:
        #    8B C1 C1 E8 10 8B D1 88 0D [disp32]
        pos = data.find(b"\x8B\xC1\xC1\xE8\x10\x8B\xD1\x88\x0D")
        if pos != -1 and pos + 13 <= len(data):
            disp = struct.unpack_from("<i", data, pos + 9)[0]
            cand = chunk_base + pos + 13 + disp
            if base <= cand < base + size and cand not in seen:
                seen.add(cand)
                if _read_memory(handle, cand, 3):
                    return cand, "signature:after-2026-sai2"

        # 3. Universal x64 SwapMainSubColor (X-key handler):
        #    8B 05 [disp32_main] 8B 0D [disp32_sub] where sub == main + 4
        start = 0
        while True:
            pos = data.find(b"\x8B\x05", start)
            if pos == -1 or pos + 15 > len(data):
                break
            if data[pos + 6:pos + 8] == b"\x8B\x0D":
                d1 = struct.unpack_from("<i", data, pos + 2)[0]
                d2 = struct.unpack_from("<i", data, pos + 8)[0]
                m_addr = chunk_base + pos + 6 + d1
                s_addr = chunk_base + pos + 12 + d2
                tail2 = data[pos + 12:pos + 14]
                tail3 = data[pos + 12:pos + 15]
                acceptable = tail2 == b"\x89\x0D" or tail3 == b"\x48\x8B\x15"
                if not acceptable and tail3 == b"\x0F\x29\x05":
                    # 2026 stores the picker first (0F 29 05), then swaps the
                    # colour slots.  Require a real write-back so the
                    # unrelated 0x1FA31C site (same load pair, no store) is
                    # not mistaken for the X-key handler.
                    acceptable = _x64_has_slot_writeback(
                        data, chunk_base, pos, m_addr, s_addr, window=40)
                if acceptable:
                    if s_addr == m_addr + 4 and base <= m_addr < base + size and m_addr not in seen:
                        seen.add(m_addr)
                        if _read_memory(handle, m_addr, 3):
                            return m_addr, "signature:x64-swap"
            start = pos + 1

        # 4. Universal x86 (32-bit) UpdateColorSlotFromFloats:
        #    E8 ?? ?? ?? ?? 6A 03 A2 [abs32] E8
        start = 0
        while True:
            pos = data.find(b"\x6A\x03\xA2", start)
            if pos == -1 or pos + 8 > len(data):
                break
            if pos >= 5 and data[pos - 5] == 0xE8 and data[pos + 7] == 0xE8:
                cand = struct.unpack_from("<I", data, pos + 3)[0]
                if base <= cand < base + size and cand not in seen:
                    seen.add(cand)
                    if _read_memory(handle, cand, 3):
                        return cand, "signature:x86-pre2026"
            start = pos + 1

        # 5. Universal x86 (32-bit) SwapMainSubColor (X-key handler):
        #    A1 [abs32_main] 8B 0D [abs32_sub] where sub == main + 4
        start = 0
        while True:
            pos = data.find(b"\x8B\x0D", start)
            if pos == -1 or pos + 10 > len(data):
                break
            if pos >= 5 and data[pos - 5] == 0xA1:
                tail2 = data[pos + 6:pos + 8]
                tail4 = data[pos + 6:pos + 10]
                if tail2 == b"\x89\x0D" or tail4 == b"\xF3\x0F\x7E\x05":
                    m_addr = struct.unpack_from("<I", data, pos - 4)[0]
                    s_addr = struct.unpack_from("<I", data, pos + 2)[0]
                    if s_addr == m_addr + 4 and base <= m_addr < base + size and m_addr not in seen:
                        seen.add(m_addr)
                        if _read_memory(handle, m_addr, 3):
                            return m_addr, "signature:x86-swap"
            start = pos + 1

    return None


class SAI2Sync:
    """Memory-based active brush color sync with PaintTool SAI2.

    Maintains an open process handle and the resolved color slot address,
    refreshing both lazily once the cached state stops being readable.
    """

    PROCESS_NAME = "sai2.exe"

    def __init__(self, version: str | None = None) -> None:
        raw_version = version if version is not None else os.environ.get("SAI2_SYNC_VERSION")
        # "auto" (the default) means: try every known signature and keep the
        # first one that resolves to a readable slot. An explicit version pins
        # a single signature.
        self._auto_version: bool = _is_auto_version(raw_version)
        self.version: str = _normalize_version(raw_version or DEFAULT_VERSION)
        self.process_name: str = self.PROCESS_NAME
        self._handle = None
        self._pid: int | None = None
        self._color_addr: int | None = None
        self._base: int | None = None
        self._size: int | None = None
        # Diagnostics: why the last connection attempt failed and how the
        # colour slot was found (signature name or offset fallback).
        self.last_error: str = ""
        self.resolve_method: str | None = None
        # Writing the slot changes what SAI paints with, but SAI never learns
        # its own widgets went stale — the refresher nudges them. There is a
        # single refresh mode (full); no env escape hatch, so a stale
        # environment cannot silently disable the UI refresh.
        self.ui_refresher = sai2_ui_refresh.SAIUiRefresher(
            mode=sai2_ui_refresh.DEFAULT_MODE,
        )
        # Picker-field mirror write (core.sai2_ui_sync): SAI's own colour
        # panel (wheel picture, ring marker, square picker point, track
        # gradients) is driven by a separate picker state, so writing only the
        # colour slot leaves it stale. Slider thumbs and the numeric read-outs
        # are NOT driven by that state and cannot be moved without clicking
        # (see core/sai2_ui_sync's module docstring). "auto" resolves the panel
        # mode from SAI's own state; the synchroniser is created lazily and
        # every failure is swallowed.
        self.panel_mode: str = "auto"
        self._ui_picker = None
        # Verified physical colour-block layout (main + sub + pickers).  The
        # coordinator maps Colorink's virtual FG/BG slots onto SAI2's physical
        # main/sub swap model (see core.swap_slot_coordinator).
        self._layout: SAI2MemoryLayout | None = None
        self.coordinator = SwapSlotCoordinator()
        self.supports_transparent = True

    @property
    def layout(self) -> SAI2MemoryLayout | None:
        """Verified layout, or a minimal main-only one for direct test setups."""
        if self._layout is None and self._color_addr:
            self._layout = SAI2MemoryLayout(main_addr=self._color_addr)
        return self._layout

    def set_ui_refresh(self, mode: object) -> bool:
        """Configure how aggressively SAI's own widgets get refreshed."""
        return self.ui_refresher.set_mode(mode)

    def ui_picker(self):
        """Lazily create the picker-field synchroniser (None if unavailable).

        The synchroniser makes SAI's colour panel follow the colour that was
        just written to the slot (see :mod:`core.sai2_ui_sync`). It is
        optional: if the module or the panel controls are unavailable this
        returns ``None`` and colour syncing behaves exactly as before.
        """
        if self._ui_picker is None:
            try:
                from core import sai2_ui_sync  # noqa: PLC0415 - avoid import cycle
                self._ui_picker = sai2_ui_sync.SAI2UiSync(self.panel_mode)
            except Exception:  # noqa: BLE001 - optional feature
                self._ui_picker = False
        return self._ui_picker or None

    def set_panel_mode(self, mode: object) -> bool:
        """Set the SAI colour-panel mode targeted by the picker-field sync.

        Accepts ``auto`` (detect from SAI), ``vhsv``, ``hsv`` or ``hsl``
        (``hls`` is accepted as colorink's spelling). Returns True when the
        value changed.
        """
        normalized = str(mode or "auto").strip().lower() or "auto"
        changed = normalized != self.panel_mode
        self.panel_mode = normalized
        picker = self.ui_picker()
        if picker is not None:
            picker.set_mode(normalized)
        return changed

    def tick_ui_refresh(self) -> bool:
        """Deliver a refresh that was throttled or deferred (poll-loop hook)."""
        if self._pid is None:
            return False
        return self.ui_refresher.tick(self._pid)

    def note_colour(self, rgb) -> None:
        """Feed a polled slot colour to the refresher as discovery evidence."""
        refresher = getattr(self, "ui_refresher", None)
        if refresher is not None:
            try:
                refresher.note_colour(rgb)
            except Exception:  # noqa: BLE001 - observation must never break the poll
                pass

    def on_external_colour(self, rgb) -> None:
        """SAI changed its own colour (not the echo of our write).

        SAI re-renders its stroke-preview cache in that colour, so the
        refresher records it and retries the preview discovery immediately.
        """
        if self.panel_mode == "auto":
            try:
                picker = self.ui_picker()
                if picker is not None:
                    picker.observe(self, external_rgb=rgb)
            except Exception:
                pass  # A missing colour panel must not interrupt colour polling.
        refresher = getattr(self, "ui_refresher", None)
        if refresher is not None:
            try:
                refresher.on_external_colour(rgb)
            except Exception:  # noqa: BLE001 - see note_colour
                pass

    def read_main_picker_native(
        self, main_rgb: tuple[int, int, int],
    ) -> tuple[tuple[str, tuple[float, float, float]] | None, bool]:
        """Read SAI2's validated native picker coordinates for *main_rgb*."""
        picker = self.ui_picker()
        if picker is None or not self._handle or not self._color_addr:
            return None, False
        try:
            return picker.poll_native_color(self, main_rgb)
        except Exception:
            return None, False

    def set_version(self, version: str) -> bool:
        """Switch SAI2 signature mode. Returns True if the version changed.

        ``auto`` (or an empty value) re-enables automatic signature detection:
        every known signature is tried and the first readable hit is used.
        """
        auto = _is_auto_version(version)
        normalized = _normalize_version(version)
        changed = normalized != self.version or auto != self._auto_version
        self.version = normalized
        self._auto_version = auto
        if changed:
            self._reset_cache(close_handle=True)
        _log(f"Using signature mode: {'auto' if auto else normalized}")
        return changed

    def _reset_cache(self, close_handle: bool = True) -> None:
        if close_handle and self._handle:
            try:
                _kernel32.CloseHandle(self._handle)
            except Exception:
                pass
        self._handle = None
        self._pid = None
        self._color_addr = None
        self._base = None
        self._size = None
        self._layout = None
        try:
            self.coordinator.reset(0)
        except Exception:
            pass
        # SAI restarting (or a signature switch) invalidates the resolved
        # control handles as well, so discovery has to run again.
        refresher = getattr(self, "ui_refresher", None)
        if refresher is not None:
            refresher.reset()
        # SAI restarted (or a signature switch): cached panel controls and the
        # detected panel mode are stale as well.
        picker = self._ui_picker
        if picker:
            try:
                picker.reset()
            except Exception:
                pass

    def _connect(self) -> bool:
        """Attach to the running SAI2 process and locate the color slot.

        Every failure records a machine-readable reason in :attr:`last_error`
        (surfaced through :meth:`status`), so the diagnostics panel can tell
        "SAI is not running" apart from "running as a different user" or
        "signature not found in this build".
        """
        if self._handle and self._color_addr:
            try:
                color = _read_memory(self._handle, self._color_addr, 3)
                if color and len(color) == 3:
                    self.last_error = ""
                    return True
            except Exception:
                pass
            self._reset_cache(close_handle=True)

        pid = _find_process(self.PROCESS_NAME)
        if not pid:
            self.last_error = "not_running"
            return False

        handle = _kernel32.OpenProcess(
            PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION | PROCESS_QUERY_INFORMATION,
            False,
            pid,
        )
        if not handle:
            err = ctypes.get_last_error()
            self.last_error = "access_denied" if err == 5 else f"open_failed:{err}"
            return False

        base, size = _get_module_info(pid, self.PROCESS_NAME)
        if not base or size is None:
            _kernel32.CloseHandle(handle)
            self.last_error = "module_info_failed"
            return False

        resolved = self._resolve_color_address(handle, base, size)
        if resolved is None:
            _kernel32.CloseHandle(handle)
            self.last_error = "no_signature"
            return False
        color_addr, how = resolved

        self._handle = handle
        self._pid = pid
        self._color_addr = color_addr
        self._base = base
        self._size = size
        self.resolve_method = how
        # Verify the neighbouring sub slot / pickers from SAI2's own swap
        # routine before anything is allowed to write them.
        try:
            self._layout = _probe_layout_from_binary(
                handle, base, size, color_addr)
        except Exception as exc:  # noqa: BLE001 - layout probing is best effort
            _log(f"layout probe failed: {exc!r}")
            self._layout = SAI2MemoryLayout(main_addr=color_addr)
        self.supports_transparent = self._layout.main_alpha_addr is not None
        self.last_error = ""

        _log(f"Connected to SAI2 (PID: {pid}, Version: {self.version}, "
             f"Color: 0x{color_addr:X}, via {how}, "
             f"capabilities: {self._layout.capabilities()})")
        return True

    def _resolve_color_address(self, handle, base: int, size: int):
        """Find the colour slot address; returns ``(address, method)`` or None.

        In ``auto`` mode every known signature is tried in turn and the first
        one that resolves to a *readable* slot wins; an explicitly configured
        version tries only that signature. Known fixed offsets are used as a
        last resort, again with a readability check, so a stale offset entry
        can never beat a live signature hit.
        """
        versions = list(SIGNATURES) if self._auto_version else [self.version]
        seen: set[int] = set()
        for version in versions:
            signature = SIGNATURES.get(version)
            if not signature:
                continue
            _log(f"Scanning with signature mode: {version}")
            pattern_addr = _scan_pattern_masked(handle, base, size, signature["pattern"])
            if pattern_addr is None:
                _log(f"Pattern scan failed for {version}")
                continue
            rel_addr_data = _read_memory(handle, pattern_addr + signature["disp_offset"], 4)
            if not rel_addr_data or len(rel_addr_data) != 4:
                continue
            rel_addr = struct.unpack("<i", rel_addr_data)[0]
            color_addr = pattern_addr + signature["next_rip_offset"] + rel_addr
            if color_addr in seen:
                continue
            seen.add(color_addr)
            _log(f"Pattern matched at 0x{pattern_addr:X}, candidate 0x{color_addr:X}")
            if _read_memory(handle, color_addr, 3):
                return color_addr, f"signature:{version}"

        fallback = _scan_universal_fallbacks(handle, base, size, seen)
        if fallback is not None:
            return fallback

        def _plausible_bgra_pair(addr: int) -> bool:
            raw = _read_memory(handle, addr, 8)
            if not raw or len(raw) < 3:
                return False
            if len(raw) >= 8:
                # Reject zeroed .bss or non-BGRA machine code: SAI2's BGRA colour
                # slots carry alpha 0xFF (opaque) or 0x00 (transparent), and at least
                # one byte in the 8-byte main+sub pair must be non-zero (opaque alpha).
                if raw == b"\x00" * 8:
                    return False
                return raw[3] in (0x00, 0xFF) and raw[7] in (0x00, 0xFF)
            # Legacy 3-byte stubs (ReadProcessMemory returns either 8 bytes or None on Windows).
            return len(raw) == 3

        if not self._auto_version and self.version in KNOWN_OFFSETS:
            color_addr = base + KNOWN_OFFSETS[self.version]
            if color_addr not in seen and _plausible_bgra_pair(color_addr):
                _log(f"Using fixed offset {self.version} -> 0x{color_addr:X}")
                return color_addr, f"offset:{self.version}"

        for name, offset in KNOWN_OFFSETS.items():
            color_addr = base + offset
            if color_addr in seen:
                continue
            seen.add(color_addr)
            if _plausible_bgra_pair(color_addr):
                _log(f"Using fixed offset {name} -> 0x{color_addr:X}")
                return color_addr, f"offset:{name}"
        return None

    # -- verified layout / dual-slot support -----------------------------
    def read_palette(self) -> PhysicalPaletteSnapshot | None:
        """Read SAI2's physical main/sub colour block (``None`` on failure)."""
        if not self._handle or not self._color_addr:
            if not self._connect():
                return None
        layout = self.layout
        if layout is None:
            return None
        try:
            if layout.sub_addr is not None and layout.sub_addr == layout.main_addr + 4:
                data = _read_memory(self._handle, layout.main_addr, 8)
            else:
                data = _read_memory(self._handle, layout.main_addr, 3)
        except Exception:
            data = None
        if not data or len(data) < 3:
            self._reset_cache(close_handle=True)
            return None

        main_rgb = (data[2], data[1], data[0])
        if len(data) >= 8 and layout.sub_addr is not None:
            sub_rgb = (data[6], data[5], data[4])
            main_transparent = (
                data[3] == 0x00 if layout.main_alpha_addr is not None else False
            )
            sub_transparent = (
                data[7] == 0x00 if layout.sub_alpha_addr is not None else False
            )
        else:
            sub_rgb = None
            main_transparent = False
            sub_transparent = False
        return PhysicalPaletteSnapshot(
            main_rgb=main_rgb,
            sub_rgb=sub_rgb,
            main_transparent=bool(main_transparent),
            sub_transparent=bool(sub_transparent),
        )

    def _write_verified(self, handle, address: int, data: bytes) -> bool:
        """Write *data* and verify the read-back, retrying exactly once."""
        payload = bytes(data)
        try:
            ok = _write_memory(handle, address, payload)
        except Exception:
            self._reset_cache(close_handle=True)
            return False
        if not ok:
            return False
        try:
            current = _read_memory(handle, address, len(payload))
        except Exception:
            current = None
        if current == payload:
            return True

        _log("write read-back mismatch, retrying once")
        try:
            ok = _write_memory(handle, address, payload)
        except Exception:
            self._reset_cache(close_handle=True)
            return False
        if not ok:
            return False
        try:
            current = _read_memory(handle, address, len(payload))
        except Exception:
            current = None
        if current == payload:
            return True
        self.last_error = "write_verify_failed"
        _log("write read-back still mismatched")
        return False

    def apply_write_plan(self, plan: SwapWritePlan, *, main_source=None, sub_source=None) -> bool:
        """Execute a :class:`SwapWritePlan` and commit it on success."""
        if plan.is_noop:
            return True
        if not self._handle or not self._color_addr:
            if not self._connect():
                return False
        layout = self.layout
        if layout is None or self._handle is None:
            return False
        handle = self._handle
        self.supports_transparent = layout.main_alpha_addr is not None

        picker = self.ui_picker()

        previous: tuple[int, int, int] | None = None
        if plan.refresh_scope == "full":
            try:
                wants_previous = self.ui_refresher.wants_previous_color()
            except Exception:
                wants_previous = False
            if wants_previous:
                current = self.get_color()
                if current is not None:
                    previous = (current["r"], current["g"], current["b"])
                elif not self._connect():
                    return False
                else:
                    handle = self._handle
                    layout = self.layout
                    if layout is None or handle is None:
                        return False

        # Panel-mode detection must observe SAI's own colour before our write.
        if plan.write_main and not plan.main_transparent and picker is not None:
            try:
                picker.observe(self)
            except Exception:
                pass

        old_main_picker_16b: bytes | None = None
        if plan.swap_picker and layout.sub_picker_addr and layout.main_picker_addr:
            old_main_picker_16b = None
            if picker is not None:
                try:
                    old_main_picker_16b = picker.read_main_picker_raw(self)
                except Exception:
                    old_main_picker_16b = None
            if old_main_picker_16b is None:
                try:
                    candidate = _read_memory(handle, layout.main_picker_addr, 16)
                    if candidate is not None and len(candidate) == 16:
                        old_main_picker_16b = candidate
                except Exception:
                    old_main_picker_16b = None

        ok = False
        wrote_sub = False
        try:
            if (plan.write_main and plan.write_sub
                    and layout.sub_addr == layout.main_addr + 4
                    and plan.main_rgb is not None and plan.sub_rgb is not None):
                r0, g0, b0 = plan.main_rgb
                r1, g1, b1 = plan.sub_rgb
                buf = bytes((
                    b0 & 0xFF, g0 & 0xFF, r0 & 0xFF,
                    0x00 if plan.main_transparent else 0xFF,
                    b1 & 0xFF, g1 & 0xFF, r1 & 0xFF, 0xFF,
                ))
                ok = self._write_verified(handle, layout.main_addr, buf)
                wrote_sub = ok
            elif plan.write_main:
                if plan.main_rgb is None:
                    return False
                r0, g0, b0 = plan.main_rgb
                alpha = 0x00 if plan.main_transparent else 0xFF
                if layout.main_alpha_addr == layout.main_addr + 3:
                    buf = bytes((b0 & 0xFF, g0 & 0xFF, r0 & 0xFF, alpha))
                else:
                    buf = bytes((b0 & 0xFF, g0 & 0xFF, r0 & 0xFF))
                ok = self._write_verified(handle, layout.main_addr, buf)
            elif plan.main_transparent and not plan.write_sub:
                if layout.main_alpha_addr is not None:
                    ok = self._write_verified(
                        handle, layout.main_alpha_addr, b"\x00")
            elif (plan.write_sub and layout.sub_addr is not None
                  and plan.sub_rgb is not None):
                r1, g1, b1 = plan.sub_rgb
                ok = self._write_verified(
                    handle, layout.sub_addr,
                    bytes((b1 & 0xFF, g1 & 0xFF, r1 & 0xFF, 0xFF)))
                wrote_sub = ok
        except Exception:
            self._reset_cache(close_handle=True)
            return False

        if not ok:
            return False

        # Never record a sub colour the backend did not actually write: on an
        # unknown layout with no verified contiguous sub slot, the main-only
        # write above is all that happened.
        effective_plan = plan
        if plan.write_sub and not wrote_sub:
            effective_plan = replace(plan, write_sub=False, sub_rgb=None)
        self.coordinator.commit_write(effective_plan)

        # Picker alpha is a float, not the slot's alpha byte: keep it in step
        # with the native transparent state on the active slot.
        if (not (plan.write_sub and not plan.write_main and not plan.swap_picker)
                and layout.main_picker_alpha_addr is not None and picker is not None):
            try:
                picker.write_picker_alpha(self, plan.main_transparent)
            except Exception as exc:
                log_throttled(_logger, "sai2_picker_alpha", "write_picker_alpha failed: %s", exc)

        if (plan.swap_picker and wrote_sub and old_main_picker_16b is not None
                and layout.sub_picker_addr is not None and picker is not None):
            try:
                picker.write_sub_picker_raw(self, old_main_picker_16b)
            except Exception as exc:
                log_throttled(_logger, "sai2_sub_raw", "write_sub_picker_raw failed: %s", exc)
        elif (plan.write_sub and not plan.swap_picker and wrote_sub
              and plan.sub_rgb is not None and layout.sub_picker_addr is not None
              and picker is not None):
            try:
                picker.sync_sub_picker(self, plan.sub_rgb, picker_source=sub_source)
            except Exception as exc:
                log_throttled(_logger, "sai2_sub_sync", "sync_sub_picker failed: %s", exc)

        # UI refresh is best effort: the colour itself is already committed.
        # Update SAI2's colour wheel/tracks before brush-preview refresh/clicks.
        if plan.refresh_scope == "full" and plan.main_rgb is not None and self._pid:
            if picker is not None:
                try:
                    picker.sync(self, plan.main_rgb, picker_source=main_source)
                except Exception as exc:
                    log_throttled(_logger, "sai2_picker_sync", "picker.sync failed: %s", exc)
            try:
                self.ui_refresher.refresh(
                    self._pid, plan.main_rgb, previous=previous)
            except Exception as exc:
                log_throttled(_logger, "sai2_ui_refresh", "ui_refresher failed: %s", exc)
        elif plan.refresh_scope == "swatch_only" and self._pid:
            try:
                self.ui_refresher.refresh_swatch_only(self._pid)
            except Exception as exc:
                log_throttled(_logger, "sai2_ui_refresh", "ui_refresher failed: %s", exc)
        return ok

    def poll_slots(self) -> SwapPollResult | None:
        """Read the physical palette and fold it into the virtual mapping."""
        snapshot = self.read_palette()
        if snapshot is None:
            return None
        layout = self.layout
        supports = bool(layout is not None and layout.main_alpha_addr is not None)
        self.supports_transparent = supports
        return self.coordinator.ingest_poll(
            snapshot, supports_transparent=supports)

    def set_slot_color(
        self,
        r: int,
        g: int,
        b: int,
        *,
        color_index: int = 0,
        transparent: bool = False,
        slot_change: bool = False,
        picker_source=None,
        activate: bool = True,
    ) -> bool:
        """Write one virtual slot's colour through the swap coordinator."""
        plan = self.coordinator.plan_write(
            0 if int(color_index) == 0 else 1,
            (_clamp8(r), _clamp8(g), _clamp8(b)),
            transparent=bool(transparent),
            slot_change=bool(slot_change),
            activate=bool(activate),
        )
        return self.apply_write_plan(
            plan,
            main_source=picker_source if plan.write_main else None,
            sub_source=picker_source if (plan.write_sub and not plan.write_main) else None,
        )

    def set_both_colors(
        self,
        fg_r: int, fg_g: int, fg_b: int,
        bg_r: int, bg_g: int, bg_b: int,
        *,
        active_slot: int = 0,
        fg_transparent: bool = False,
        bg_transparent: bool = False,
        picker_sources=(None, None),
    ) -> bool:
        """Atomically seed both virtual slots (initial app attach/switch)."""
        plan = self.coordinator.seed_palette(
            (_clamp8(fg_r), _clamp8(fg_g), _clamp8(fg_b)),
            (_clamp8(bg_r), _clamp8(bg_g), _clamp8(bg_b)),
            active_slot=0 if int(active_slot) == 0 else 1,
            slot0_transparent=bool(fg_transparent),
            slot1_transparent=bool(bg_transparent),
        )
        active = plan.target_active_slot
        return self.apply_write_plan(plan, main_source=picker_sources[active],
                                     sub_source=picker_sources[1 - active])

    def reset_slot_mapping(self, active_slot: int = 0) -> None:
        """Forget the virtual slot mapping (software switch / reconnect)."""
        self.coordinator.reset(0 if int(active_slot) == 0 else 1)

    def get_color(self) -> dict[str, int] | None:
        if not self._handle or not self._color_addr:
            if not self._connect():
                return None
        assert self._handle is not None and self._color_addr is not None

        try:
            data = _read_memory(self._handle, self._color_addr, 3)
            if data and len(data) == 3:
                # SAI stores channels in memory order B, G, R
                return {"r": data[2], "g": data[1], "b": data[0]}
            # 进程退出/读失败：关闭句柄并清缓存，让下次访问重新 connect。
            # 否则 _handle 残留非 None，重连入口永远不触发（SAI2 重启后
            # 一直显示未连接），且每次失败都泄漏一个进程句柄。
            self._reset_cache(close_handle=True)
        except Exception:
            self._reset_cache(close_handle=True)

        return None

    def set_color(self, r: int, g: int, b: int) -> bool:
        if not self._handle or not self._color_addr:
            if not self._connect():
                return False
        assert self._handle is not None and self._color_addr is not None

        r = _clamp8(r)
        g = _clamp8(g)
        b = _clamp8(b)

        # SAI's pre-write colour identifies its stroke-preview control: that
        # control caches a sample stroke drawn in the colour SAI last rendered
        # it with. Reading 3 bytes is negligible, and only needed until the
        # refresher has confirmed its target.
        previous: tuple[int, int, int] | None = None
        if self.ui_refresher.wants_previous_color():
            current = self.get_color()
            if current is not None:
                previous = (current["r"], current["g"], current["b"])
            elif not self._connect():
                # The read failed, which drops the cached handle — the write
                # must not go ahead against a stale one.
                return False

        handle, address = self._handle, self._color_addr
        if not handle or not address:
            return False

        # Panel-mode detection must run while SAI's own colour is still in the
        # slot: after our write the picker fields no longer match the new
        # colour, so detection would always fail. Observation is cheap (two
        # small reads) and swallows its own errors.
        picker = self.ui_picker()
        if picker is not None:
            try:
                picker.observe(self)
            except Exception:
                pass

        # A real colour write always exits transparent mode.  Only do this
        # when the verified layout exposed the alpha byte; a 3-byte legacy
        # mock / unknown build keeps the exact old write shape.
        payload = [b, g, r]
        layout = self.layout
        if (layout is not None
                and layout.main_alpha_addr == address + 3):
            payload.append(0xFF)
        payload_bytes = bytes(payload)

        try:
            ok = _write_memory(handle, address, payload_bytes)
        except Exception:
            self._reset_cache(close_handle=True)
            return False

        if ok:
            # Read-back check: a partial write (page boundary) or SAI itself
            # overwriting the slot (user dragging its picker) would leave the
            # wrong colour in memory. One retry, then report the failure —
            # the caller keeps painting with whatever SAI actually has.
            if _read_memory(handle, address, len(payload_bytes)) != payload_bytes:
                _log("write read-back mismatch, retrying once")
                try:
                    ok = _write_memory(handle, address, payload_bytes)
                except Exception:
                    ok = False
                if ok and _read_memory(handle, address, len(payload_bytes)) != payload_bytes:
                    self.last_error = "write_verify_failed"
                    _log("write read-back still mismatched")
                    ok = False

        if ok and self._pid:
            # Picker-field mirror write runs before the stroke-preview refresher
            # so SAI's colour panel (wheel picture, markers, track gradients)
            # updates first. Failures are swallowed — the slot write is the
            # authoritative brush colour either way.
            try:
                picker = self.ui_picker()
                if picker is not None:
                    picker.sync(self, (r, g, b))
            except Exception:
                pass
            # Best-effort UI sync: SAI's brush swatch and stroke preview keep
            # showing the previous colour until they are nudged. The refresher
            # already guards itself, but the colour write has *succeeded* by
            # now — nothing beyond this point may change that outcome.
            try:
                self.ui_refresher.refresh(self._pid, (r, g, b), previous=previous)
            except Exception:
                pass
        return ok

    def status_lite(self) -> dict[str, object]:
        """Non-blocking snapshot safe for UI/diagnostics — never connects or reads memory."""
        connected = self._handle is not None and self._color_addr is not None
        layout = self.layout if connected else None
        return {
            "connected": connected,
            "pid": self._pid if connected else None,
            "colorAddr": f"0x{self._color_addr:X}" if connected and self._color_addr else None,
            "subAddr": (
                f"0x{layout.sub_addr:X}"
                if connected and layout is not None and layout.sub_addr is not None
                else None
            ),
            "capabilities": (
                layout.capabilities() if connected and layout is not None else []
            ),
            "version": self.version,
            "reason": "ok" if connected else (self.last_error or "unknown"),
            "resolvedBy": self.resolve_method if connected else None,
        }

    def status(self) -> dict[str, object]:
        if not self._handle or not self._color_addr:
            self._connect()

        connected = self._handle is not None and self._color_addr is not None
        if connected:
            if self.get_color() is None:
                connected = False
        layout = self.layout if connected else None

        return {
            "connected": connected,
            "pid": self._pid if connected else None,
            "colorAddr": f"0x{self._color_addr:X}" if connected and self._color_addr else None,
            "subAddr": (
                f"0x{layout.sub_addr:X}"
                if connected and layout is not None and layout.sub_addr is not None
                else None
            ),
            "capabilities": (
                layout.capabilities() if connected and layout is not None else []
            ),
            "version": self.version,
            # Machine-readable outcome for the diagnostics panel:
            # "ok" | not_running | access_denied | open_failed:N |
            # module_info_failed | no_signature | write_verify_failed
            "reason": "ok" if connected else (self.last_error or "unknown"),
            "resolvedBy": self.resolve_method if connected else None,
        }
