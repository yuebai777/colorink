#!/usr/bin/env python3

"""SAI2 dual-slot (main/sub) and native transparency tests.

Uses synthetic module images built from the real instruction shapes of the
2024 / 2026 x64 and x86 ``SwapMainSubColor`` routines, then exercises the
memory backend and the memory-sync polling loop without a running SAI.
"""

from __future__ import annotations

import struct
import sys
import threading
import time

import pytest

if not sys.platform.startswith("win"):  # pragma: no cover - CI runs on Windows
    pytest.skip("sai2_brush_link requires the Windows API", allow_module_level=True)

from PyQt6.QtWidgets import QApplication  # noqa: E402

from core import sai2_brush_link as sl  # noqa: E402
from core.memory_sync import MemorySyncThread  # noqa: E402
from core.sai2_ui_refresh import MODE_FULL  # noqa: E402
from core.swap_slot_coordinator import (  # noqa: E402
    PhysicalPaletteSnapshot,
    SwapSlotCoordinator,
)


FG = (200, 30, 40)
BG = (10, 120, 240)


# ── synthetic memory ──────────────────────────────────────────────────────
class FakeMemory:
    """Address-space stand-in that returns chunks and honours writes."""

    def __init__(self, *chunks: tuple[int, bytes]) -> None:
        self.chunks = [(start, bytearray(data)) for start, data in chunks]

    def read(self, _handle, address: int, size: int) -> bytes | None:
        for start, data in self.chunks:
            if start <= address < start + len(data):
                offset = address - start
                return bytes(data[offset:offset + size])
        return None

    def write(self, _handle, address: int, data) -> bool:
        payload = bytes(data)
        for start, target in self.chunks:
            if start <= address and address + len(payload) <= start + len(target):
                offset = address - start
                target[offset:offset + len(payload)] = payload
                return True
        return False


def _emit(code: bytearray, code_abs: int, prefix: bytes, target: int,
          imm: bytes = b"") -> None:
    """Append a RIP-relative instruction to *code*."""
    rip = code_abs + len(code) + len(prefix) + 4 + len(imm)
    code += prefix + struct.pack("<i", target - rip) + imm


def _x64_swap_image(base: int, main: int, *, code_off: int = 0x200) -> bytes:
    code = bytearray()
    code_abs = base + code_off
    _emit(code, code_abs, b"\x8B\x05", main)
    _emit(code, code_abs, b"\x8B\x0D", main + 4)
    _emit(code, code_abs, b"\x0F\x29\x05", main - 0x20)
    _emit(code, code_abs, b"\x0F\x11\x0D", main - 0x10)
    _emit(code, code_abs, b"\x89\x05", main + 4)
    _emit(code, code_abs, b"\x89\x0D", main)
    _emit(code, code_abs, b"\xC6\x05", main + 3, b"\xFF")
    _emit(code, code_abs, b"\xC6\x05", main + 7, b"\xFF")
    _emit(code, code_abs, b"\xF3\x0F\x11\x05", main - 0x14)
    _emit(code, code_abs, b"\xF3\x0F\x11\x05", main - 0x04)
    return bytes(b"\x90" * code_off + code + b"\x90" * 64)


def _x64_decoy(base: int, main: int, *, code_off: int = 0x200) -> bytes:
    """The 0x1FA31C false positive: same two loads, no slot write-back."""
    code = bytearray()
    code_abs = base + code_off
    _emit(code, code_abs, b"\x8B\x05", main)
    _emit(code, code_abs, b"\x8B\x0D", main + 4)
    code += b"\x0F\x29\x74\x24\x20\x3B\xC1"
    code += b"\x90" * 64
    return bytes(b"\x90" * code_off + code + b"\x90" * 64)


def _x86_swap_image(base: int, main: int, *, code_off: int = 0x200) -> bytes:
    code = bytearray()
    code += b"\xA1" + struct.pack("<I", main)
    code += b"\x8B\x0D" + struct.pack("<I", main + 4)
    code += b"\x89\x0D" + struct.pack("<I", main)
    code += b"\x0F\x29\x05" + struct.pack("<I", main - 0x20)
    code += b"\x0F\x29\x05" + struct.pack("<I", main - 0x10)
    code += b"\xF3\x0F\x11\x05" + struct.pack("<I", main - 0x14)
    code += b"\xF3\x0F\x11\x05" + struct.pack("<I", main - 0x04)
    return bytes(b"\x90" * code_off + code + b"\x90" * 64)


def _slot_bytes(main=FG, sub=BG, main_alpha=0xFF, sub_alpha=0xFF) -> bytes:
    return bytes((
        main[2], main[1], main[0], main_alpha,
        sub[2], sub[1], sub[0], sub_alpha,
    ))


def _full_layout(main: int) -> sl.SAI2MemoryLayout:
    return sl.SAI2MemoryLayout(
        main_addr=main,
        sub_addr=main + 4,
        main_alpha_addr=main + 3,
        sub_alpha_addr=main + 7,
        main_picker_addr=main - 0x20,
        sub_picker_addr=main - 0x10,
        main_picker_alpha_addr=main - 0x14,
        sub_picker_alpha_addr=main - 0x04,
        verified_by="signature:x64-swap",
    )


# ── layout probing ────────────────────────────────────────────────────────
def test_probe_2024_x64_finds_the_complete_colour_block(monkeypatch):
    base, main = 0x140000000, 0x140321700
    image = _x64_swap_image(base, main)
    memory = FakeMemory((base, image), (main, _slot_bytes()))
    monkeypatch.setattr(sl, "_read_memory", memory.read)

    layout = sl._probe_layout_from_binary(0x1, base, 0x4000, main)
    assert layout.main_addr == main
    assert layout.sub_addr == main + 4
    assert layout.main_alpha_addr == main + 3
    assert layout.sub_alpha_addr == main + 7
    assert layout.main_picker_addr == main - 0x20
    assert layout.sub_picker_addr == main - 0x10
    assert layout.main_picker_alpha_addr == main - 0x14
    assert layout.sub_picker_alpha_addr == main - 0x04
    assert layout.capabilities() == [
        "sub", "transparent", "picker", "sub_picker", "picker_alpha",
    ]


def test_probe_2026_x64_rejects_the_1fa31c_decoy(monkeypatch):
    base, main = 0x140000000, 0x1404786D0
    decoy = _x64_decoy(base, main, code_off=0x200)
    real = _x64_swap_image(base, main, code_off=0x800)
    image = bytearray(b"\x90" * 0x1000)
    image[0x200:0x200 + len(decoy) - 0x200] = decoy[0x200:]
    image[0x800:0x800 + len(real) - 0x800] = real[0x800:]
    memory = FakeMemory((base, bytes(image)), (main, _slot_bytes()))
    monkeypatch.setattr(sl, "_read_memory", memory.read)

    layout = sl._probe_layout_from_binary(0x1, base, 0x1000, main)
    assert layout.verified_by == "signature:x64-swap"
    assert layout.sub_addr == main + 4
    assert layout.main_picker_addr == main - 0x20


def test_probe_decoy_only_degrades_to_the_slot_heuristic(monkeypatch):
    base, main = 0x140000000, 0x1404786D0
    image = _x64_decoy(base, main)
    memory = FakeMemory((base, image), (main, _slot_bytes()))
    monkeypatch.setattr(sl, "_read_memory", memory.read)

    layout = sl._probe_layout_from_binary(0x1, base, 0x4000, main)
    assert layout.verified_by == "heuristic:8b-slot"
    assert layout.sub_addr == main + 4
    assert layout.main_alpha_addr == main + 3
    assert layout.sub_picker_addr is None
    assert layout.main_picker_alpha_addr is None


def test_probe_panel_mode_addr_finds_verified_three_way_setter(monkeypatch):
    base, main = 0x140000000, 0x140321700
    picker = main - 0x20
    fn_ptr = base + 0x3203B0
    mode_addr = base + 0x3207AE

    image = bytearray(_x64_swap_image(base, main, code_off=0x100))
    if len(image) < 0x1000:
        image.extend(b"\x90" * (0x1000 - len(image)))

    # Callsite at 0x400: 48 8D 0D <picker> ; FF 15 <fn_ptr>
    pos = 0x400
    image[pos:pos + 3] = b"\x48\x8D\x0D"
    image[pos + 3:pos + 7] = struct.pack("<i", picker - (base + pos + 7))
    pos += 7
    image[pos:pos + 2] = b"\xFF\x15"
    image[pos + 2:pos + 6] = struct.pack("<i", fn_ptr - (base + pos + 6))

    # 3-way setter at 0x500 writing {0, 2, 1} to mode_addr right before storing fn_ptr
    pos = 0x500
    for mode_val in (0, 2, 1):
        image[pos:pos + 2] = b"\xC6\x05"
        image[pos + 2:pos + 6] = struct.pack("<i", mode_addr - (base + pos + 7))
        image[pos + 6] = mode_val
        pos += 7
        image[pos:pos + 3] = b"\x48\x89\x05"
        image[pos + 3:pos + 7] = struct.pack("<i", fn_ptr - (base + pos + 7))
        pos += 7

    memory = FakeMemory((base, bytes(image)), (main, _slot_bytes()), (mode_addr, b"\x00"))
    monkeypatch.setattr(sl, "_read_memory", memory.read)

    layout = sl._probe_layout_from_binary(0x1, base, len(image), main)
    assert layout.panel_mode_addr == mode_addr
    assert "panel_mode" in layout.capabilities()

    # Invalid live byte (e.g. 9) must reject the candidate
    memory_bad = FakeMemory((base, bytes(image)), (main, _slot_bytes()), (mode_addr, b"\x09"))
    monkeypatch.setattr(sl, "_read_memory", memory_bad.read)
    layout_bad = sl._probe_layout_from_binary(0x1, base, len(image), main)
    assert layout_bad.panel_mode_addr is None
    assert "panel_mode" not in layout_bad.capabilities()


def test_universal_swap_fallback_accepts_2026_tail_and_rejects_decoy(monkeypatch):
    base, main = 0x140000000, 0x1404786D0
    decoy = _x64_decoy(base, main, code_off=0x200)
    real = _x64_swap_image(base, main, code_off=0x800)
    image = bytearray(b"\x90" * 0x1000)
    image[0x200:len(decoy)] = decoy[0x200:]
    image[0x800:len(real)] = real[0x800:]
    memory = FakeMemory((base, bytes(image)), (main, bytes((30, 20, 10))))
    monkeypatch.setattr(sl, "_read_memory", memory.read)

    assert sl._scan_universal_fallbacks(0x1, base, 0x500000, set()) == (
        main, "signature:x64-swap")


def test_universal_swap_fallback_rejects_decoy_only(monkeypatch):
    base, main = 0x140000000, 0x1404786D0
    memory = FakeMemory((base, _x64_decoy(base, main)),
                        (main, bytes((30, 20, 10))))
    monkeypatch.setattr(sl, "_read_memory", memory.read)

    assert sl._scan_universal_fallbacks(0x1, base, 0x1000, set()) is None


def test_probe_x86_32bit_build(monkeypatch):
    base, main = 0x400000, 0x6AB340
    image = _x86_swap_image(base, main)
    memory = FakeMemory((base, image), (main, _slot_bytes()))
    monkeypatch.setattr(sl, "_read_memory", memory.read)

    layout = sl._probe_layout_from_binary(0x1, base, 0x4000, main)
    assert layout.verified_by == "signature:x86-swap"
    assert layout.sub_addr == main + 4
    assert layout.main_alpha_addr == main + 3
    assert layout.sub_alpha_addr == main + 7
    assert layout.main_picker_addr == main - 0x20
    assert layout.sub_picker_addr == main - 0x10


def test_probe_unknown_build_without_eight_readable_bytes_is_main_only(monkeypatch):
    base, main = 0x140000000, 0x140321700
    image = _x64_decoy(base, main)
    memory = FakeMemory((base, image), (main, bytes((30, 20, 10))))
    monkeypatch.setattr(sl, "_read_memory", memory.read)

    layout = sl._probe_layout_from_binary(0x1, base, 0x4000, main)
    assert layout.verified_by == "main-only"
    assert layout.capabilities() == []


def test_probe_rejects_invalid_alpha_bytes(monkeypatch):
    base, main = 0x140000000, 0x140321700
    memory = FakeMemory(
        (base, _x64_decoy(base, main)),
        (main, bytes((30, 20, 10, 0x12, 60, 50, 40, 0xFF))),
    )
    monkeypatch.setattr(sl, "_read_memory", memory.read)

    layout = sl._probe_layout_from_binary(0x1, base, 0x4000, main)
    assert layout.verified_by == "main-only"
    assert layout.sub_addr is None


# ── read_palette / status ─────────────────────────────────────────────────
def test_read_palette_returns_both_slots_and_alpha(monkeypatch):
    main = 0x140321700
    layout = _full_layout(main)
    memory = FakeMemory((main, _slot_bytes(main_alpha=0x00)))
    sync = _make_sync(monkeypatch, memory, layout)

    snap = sync.read_palette()
    assert snap is not None
    assert snap.main_rgb == FG
    assert snap.sub_rgb == BG
    assert snap.main_transparent is True
    assert snap.sub_transparent is False


def test_read_palette_without_sub_uses_three_bytes(monkeypatch):
    main = 0x140321700
    layout = sl.SAI2MemoryLayout(main_addr=main)
    memory = FakeMemory((main, _slot_bytes()))
    sync = _make_sync(monkeypatch, memory, layout)

    snap = sync.read_palette()
    assert snap is not None
    assert snap.main_rgb == FG
    assert snap.sub_rgb is None
    assert snap.main_transparent is False


def test_read_palette_failure_returns_none(monkeypatch):
    main = 0x140321700
    sync = _make_sync(
        monkeypatch, FakeMemory(), sl.SAI2MemoryLayout(main_addr=main))

    assert sync.read_palette() is None


def test_status_includes_sub_addr_and_capabilities(monkeypatch):
    main = 0x140321700
    layout = _full_layout(main)
    memory = FakeMemory((main, _slot_bytes()))
    sync = _make_sync(monkeypatch, memory, layout)

    status = sync.status()
    assert status["connected"] is True
    assert status["subAddr"] == f"0x{main + 4:X}"
    assert status["capabilities"] == [
        "sub", "transparent", "picker", "sub_picker", "picker_alpha",
    ]


# ── write plans ───────────────────────────────────────────────────────────
class RecordingRefresher:
    mode = MODE_FULL

    def __init__(self, wants_previous: bool = True) -> None:
        self.wants = wants_previous
        self.refresh_calls = []
        self.swatch_calls = []
        self.resets = 0

    def wants_previous_color(self):
        return self.wants

    def refresh(self, pid, rgb, force=False, previous=None):
        self.refresh_calls.append((pid, tuple(rgb), previous))
        return True

    def refresh_swatch_only(self, pid):
        self.swatch_calls.append(pid)
        return True

    def tick(self, _pid):
        return False

    def reset(self):
        self.resets += 1

    def set_mode(self, mode):
        self.mode = mode
        return True

    def note_colour(self, rgb):
        pass

    def on_external_colour(self, rgb):
        pass


class FakePicker:
    def __init__(self) -> None:
        self.observed = 0
        self.main_raw = bytes(range(12)) + b"\x00\x00\x80\x3F"
        self.alpha = None
        self.sub_raw = None
        self.sub_rgb = None
        self.synced = None
        self.written_fields = []

    def observe(self, _sync):
        self.observed += 1
        return "hsv"

    def read_main_picker_raw(self, _sync):
        return self.main_raw

    def write_picker_alpha(self, _sync, transparent):
        self.alpha = bool(transparent)
        return True

    def write_sub_picker_raw(self, _sync, raw16):
        self.sub_raw = bytes(raw16)
        return True

    def sync_sub_picker(self, _sync, rgb, *, picker_source=None):
        self.sub_source = picker_source
        self.sub_rgb = tuple(rgb)
        return True

    def sync(self, _sync, rgb, *, picker_source=None):
        self.main_source = picker_source
        self.synced = tuple(rgb)
        return True


def _make_sync(monkeypatch, memory, layout, *, pid=4321, wants_previous=True):
    sync = sl.SAI2Sync()
    sync._handle = 0x1234
    sync._pid = pid
    sync._color_addr = layout.main_addr
    sync._layout = layout
    sync.ui_refresher = RecordingRefresher(wants_previous)
    sync._ui_picker = FakePicker()
    monkeypatch.setattr(sl, "_read_memory", memory.read)
    monkeypatch.setattr(sl, "_write_memory", memory.write)
    return sync


def test_set_both_colors_writes_one_atomic_eight_byte_block(monkeypatch):
    main = 0x140321700
    layout = _full_layout(main)
    memory = FakeMemory((main, _slot_bytes(main=(1, 1, 1), sub=(2, 2, 2))))
    sync = _make_sync(monkeypatch, memory, layout)
    writes = []
    real_write = memory.write

    def recording_write(handle, address, data):
        if address == main:
            writes.append((address, bytes(data)))
        return real_write(handle, address, data)

    monkeypatch.setattr(sl, "_write_memory", recording_write)

    assert sync.set_both_colors(*FG, *BG, active_slot=0) is True
    assert writes == [(main, bytes((FG[2], FG[1], FG[0], 0xFF,
                                    BG[2], BG[1], BG[0], 0xFF)))]
    assert memory.read(0x1, main, 8) == writes[0][1]
    assert sync.coordinator.active_slot == 0
    assert sync._ui_picker.sub_rgb == BG
    assert sync.ui_refresher.refresh_calls[-1][1] == FG


def test_set_both_colors_active_bg_puts_bg_in_main(monkeypatch):
    main = 0x140321700
    layout = _full_layout(main)
    memory = FakeMemory((main, _slot_bytes()))
    sync = _make_sync(monkeypatch, memory, layout)

    assert sync.set_both_colors(*FG, *BG, active_slot=1) is True
    data = memory.read(0x1, main, 8)
    assert data[:3] == bytes((BG[2], BG[1], BG[0]))
    assert data[4:7] == bytes((FG[2], FG[1], FG[0]))


def test_picker_source_follows_active_slot_even_for_two_blacks(monkeypatch):
    main = 0x140321700
    sync = _make_sync(monkeypatch, FakeMemory((main, _slot_bytes())), _full_layout(main))
    fg = ("vhsv", dict(h=103, s=100, v=0))
    bg = ("hsv", dict(h=127, s=46, v=0))
    assert sync.set_both_colors(0, 0, 0, 0, 0, 0, active_slot=1, picker_sources=(fg, bg))
    assert sync._ui_picker.main_source == bg
    assert sync._ui_picker.sub_source == fg
    assert sync.set_slot_color(0, 0, 0, color_index=0, slot_change=True, picker_source=fg)
    assert sync._ui_picker.main_source == fg


def test_switch_slot_writes_both_slots_and_swaps_the_picker(monkeypatch):
    main = 0x140321700
    layout = _full_layout(main)
    memory = FakeMemory((main, _slot_bytes()))
    sync = _make_sync(monkeypatch, memory, layout)
    assert sync.set_both_colors(*FG, *BG, active_slot=0) is True
    old_raw = sync._ui_picker.main_raw
    sync._ui_picker.sub_raw = None

    assert sync.set_slot_color(*BG, color_index=1, slot_change=True) is True
    data = memory.read(0x1, main, 8)
    assert data[:3] == bytes((BG[2], BG[1], BG[0]))
    assert data[4:7] == bytes((FG[2], FG[1], FG[0]))
    assert sync.coordinator.active_slot == 1
    assert sync._ui_picker.sub_raw is not None
    assert sync._ui_picker.sub_raw[:12] == old_raw[:12]
    assert struct.unpack("<f", sync._ui_picker.sub_raw[12:16])[0] == pytest.approx(1.0)


def test_transparent_toggle_writes_alpha_byte_and_picker_float(monkeypatch):
    main = 0x140321700
    layout = _full_layout(main)
    memory = FakeMemory((main, _slot_bytes()))
    sync = _make_sync(monkeypatch, memory, layout)
    assert sync.set_both_colors(*FG, *BG, active_slot=0) is True
    sync.ui_refresher.swatch_calls.clear()
    sync.ui_refresher.refresh_calls.clear()

    assert sync.set_slot_color(*FG, color_index=0, transparent=True) is True
    data = memory.read(0x1, main, 8)
    assert data[:3] == bytes((FG[2], FG[1], FG[0]))   # RGB untouched
    assert data[3] == 0x00
    assert sync._ui_picker.alpha is True
    assert sync.coordinator._main_transparent is True
    assert sync.ui_refresher.swatch_calls == [4321]
    assert sync.ui_refresher.refresh_calls == []


def test_opaque_edit_restores_alpha_byte(monkeypatch):
    main = 0x140321700
    layout = _full_layout(main)
    memory = FakeMemory((main, _slot_bytes(main_alpha=0x00)))
    sync = _make_sync(monkeypatch, memory, layout)
    assert sync.set_both_colors(*FG, *BG, active_slot=0) is True
    assert sync.set_slot_color(*FG, color_index=0, transparent=True) is True

    assert sync.set_slot_color(1, 2, 3, color_index=0) is True
    data = memory.read(0x1, main, 8)
    assert data[:4] == bytes((3, 2, 1, 0xFF))
    assert sync._ui_picker.alpha is False


def test_plan_refresh_scope_controls_full_vs_swatch_refresh(monkeypatch):
    main = 0x140321700
    layout = _full_layout(main)
    memory = FakeMemory((main, _slot_bytes()))
    sync = _make_sync(monkeypatch, memory, layout)
    assert sync.set_both_colors(*FG, *BG, active_slot=0) is True
    assert sync.ui_refresher.refresh_calls

    sync.ui_refresher.refresh_calls.clear()
    sync.ui_refresher.swatch_calls.clear()
    assert sync.set_slot_color(*FG, color_index=0, transparent=True) is True
    assert sync.ui_refresher.refresh_calls == []
    assert sync.ui_refresher.swatch_calls == [4321]


def test_set_color_keeps_three_byte_write_for_main_only_layout(monkeypatch):
    main = 0x140321700
    layout = sl.SAI2MemoryLayout(main_addr=main)
    memory = FakeMemory((main, bytes((1, 2, 3))))
    sync = _make_sync(monkeypatch, memory, layout)
    writes = []
    real_write = memory.write

    def recording_write(handle, address, data):
        writes.append(bytes(data))
        return real_write(handle, address, data)

    monkeypatch.setattr(sl, "_write_memory", recording_write)

    assert sync.set_color(10, 20, 30) is True
    assert writes == [bytes((30, 20, 10))]


# ── MemorySyncThread integration ─────────────────────────────────────────
class FakeSai:
    """A coordinator-backed stand-in with the real SAI2Sync surface."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.coordinator = SwapSlotCoordinator()
        self.coordinator.commit_write(
            self.coordinator.seed_palette(FG, BG, active_slot=0))
        self.physical_main = FG
        self.physical_sub = BG
        self.transparent = False
        self.poll_count = 0
        self.set_slot_calls = []
        self.set_both_calls = []
        self.color_writes = 0
        self.note_calls = []
        self.external_calls = []

    # write surface
    def _apply(self, plan):
        with self._lock:
            self.color_writes += 1
            if plan.main_rgb is not None:
                self.physical_main = plan.main_rgb
            if plan.write_sub and plan.sub_rgb is not None:
                self.physical_sub = plan.sub_rgb
            self.transparent = bool(plan.main_transparent)
            self.coordinator.commit_write(plan)
            return True

    def set_slot_color(self, r, g, b, *, color_index=0, transparent=False,
                       slot_change=False, picker_source=None):
        self.set_slot_calls.append((color_index, (r, g, b), transparent, slot_change))
        plan = self.coordinator.plan_write(
            color_index, (r, g, b), transparent=transparent,
            slot_change=slot_change)
        return self._apply(plan)

    def set_both_colors(self, fr, fg_, fb, br, bg_, bb, *, active_slot=0,
                        fg_transparent=False, bg_transparent=False, picker_sources=None):
        self.set_both_calls.append(
            ((fr, fg_, fb), (br, bg_, bb), active_slot,
             fg_transparent, bg_transparent))
        plan = self.coordinator.seed_palette(
            (fr, fg_, fb), (br, bg_, bb), active_slot=active_slot,
            slot0_transparent=fg_transparent,
            slot1_transparent=bg_transparent)
        return self._apply(plan)

    # read surface
    def poll_slots(self):
        with self._lock:
            self.poll_count += 1
            snap = PhysicalPaletteSnapshot(
                self.physical_main, self.physical_sub, self.transparent, False)
            return self.coordinator.ingest_poll(snap)

    def get_color(self):
        with self._lock:
            return {"r": self.physical_main[0], "g": self.physical_main[1],
                    "b": self.physical_main[2]}

    def status(self):
        return {"connected": True, "pid": 999}

    def note_colour(self, rgb):
        self.note_calls.append(tuple(rgb))

    def on_external_colour(self, rgb):
        self.external_calls.append(tuple(rgb))

    def tick_ui_refresh(self):
        return False

    def reset_slot_mapping(self, active_slot=0):
        self.coordinator.reset(active_slot)

    # test helper: an X press inside SAI2 (atomic from the poll's view)
    def external_swap(self):
        with self._lock:
            self.transparent = False
            self.physical_main, self.physical_sub = (
                self.physical_sub, self.physical_main)


@pytest.fixture()
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


class _Harness:
    def __init__(self, qapp, fake: FakeSai) -> None:
        self.qapp = qapp
        self.fake = fake
        self.thread = MemorySyncThread()
        self.thread.software_mode = "sai"
        self.thread.sai2_sync = fake
        self.events: list[str] = []
        self.thread.signals.color_changed.connect(
            lambda r, g, b, i: self.events.append(f"color({r},{g},{b},{i})"))
        self.thread.signals.transparent_changed.connect(
            lambda i, t: self.events.append(f"transp({i},{t})"))
        self.thread.signals.active_slot_changed.connect(
            lambda i: self.events.append(f"active({i})"))

    def start(self):
        self.thread.start()

    def drain(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end:
            self.qapp.processEvents()
            time.sleep(0.02)

    def wait_for(self, predicate, timeout: float = 3.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return True
            self.qapp.processEvents()
            time.sleep(0.02)
        return False

    def settle_initial(self):
        """Wait for the first poll and its initial colour signals to drain."""
        assert self.wait_for(
            lambda: self.fake.poll_count > 0 and len(self.events) >= 2,
            2.0,
        ), (self.fake.poll_count, self.events)
        self.drain(0.15)
        self.qapp.processEvents()
        self.events.clear()

    def stop(self):
        self.thread.stop()


def test_sai_sync_forwards_picker_sources_per_slot(qapp):
    fake = FakeSai()
    h = _Harness(qapp, fake)
    fg = dict(h=127, s=46, v=0)
    bg = dict(h=103, s=100, v=50)
    calls = []
    fake.set_both_colors = lambda *rgb, **opts: calls.append(opts) or True
    fake.set_slot_color = lambda *rgb, **opts: calls.append(opts) or True
    h.thread.write_color(0, 0, 0, source_space="hsv", source_values=fg)
    h.thread.write_color(0, 128, 0, source_space="vhsv", source_values=bg, color_index=1)
    h.start()
    try:
        assert h.wait_for(lambda: len(calls) == 1)
        assert calls[0]["picker_sources"] == (("hsv", fg), ("vhsv", bg))
        assert calls[0]["active_slot"] == 1
        h.thread.write_color(0, 0, 0, source_space="hsv", source_values=fg)
        assert h.wait_for(lambda: len(calls) == 2)
        assert calls[1]["picker_source"] == ("hsv", fg)
    finally:
        h.stop()


def test_sai_click_bg_paints_with_bg_immediately(qapp):
    fake = FakeSai()
    h = _Harness(qapp, fake)
    h.start()
    try:
        h.settle_initial()
        h.thread.write_color(*BG, color_index=1, slot_change=True)
        assert h.wait_for(lambda: fake.physical_main == BG), fake.set_slot_calls
        assert fake.coordinator.active_slot == 1
        assert fake.physical_sub == FG
    finally:
        h.stop()


def test_sai_external_x_swap_moves_highlight_without_echo(qapp):
    fake = FakeSai()
    h = _Harness(qapp, fake)
    h.start()
    try:
        h.settle_initial()
        writes_before = fake.color_writes
        fake.external_swap()
        assert h.wait_for(lambda: "active(1)" in h.events, 2.0), h.events
        h.drain(0.3)
        assert fake.color_writes == writes_before
        # The swatch colours did not shuffle: no RGB change was emitted.
        assert not any(event.startswith("color(") for event in h.events)
    finally:
        h.stop()


def test_sai_transparent_toggle_and_external_clear(qapp):
    fake = FakeSai()
    h = _Harness(qapp, fake)
    h.start()
    try:
        h.settle_initial()
        # Local Colorink toggle -> native SAI2 transparent state.
        h.thread.write_color(*FG, color_index=0, transparent=True)
        assert h.wait_for(lambda: fake.transparent is True), fake.set_slot_calls

        # External SAI2 clear -> Colorink mirrors it once.
        h.events.clear()
        fake.transparent = False
        assert h.wait_for(lambda: "transp(0,False)" in h.events, 2.0), h.events

        # External SAI2 set -> Colorink mirrors it back.
        h.events.clear()
        fake.transparent = True
        assert h.wait_for(lambda: "transp(0,True)" in h.events, 2.0), h.events
    finally:
        h.stop()


def test_sai_swap_clears_old_transparent_highlight(qapp):
    fake = FakeSai()
    h = _Harness(qapp, fake)
    h.start()
    try:
        h.settle_initial()
        h.thread.write_color(*FG, color_index=0, transparent=True)
        assert h.wait_for(lambda: fake.transparent is True), fake.set_slot_calls

        fake.external_swap()
        assert h.wait_for(lambda: "transp(0,False)" in h.events, 2.0), h.events
    finally:
        h.stop()


def test_sai_mode_switch_uses_atomic_dual_write(qapp):
    fake = FakeSai()
    h = _Harness(qapp, fake)
    palette = {
        0: {"rgb": FG, "transparent": False},
        1: {"rgb": BG, "transparent": False},
        "active_slot": 1,
    }
    h.thread.set_software_mode("sai", initial_palette=palette)
    h.start()
    try:
        assert h.wait_for(lambda: bool(fake.set_both_calls), 2.0), fake.set_both_calls
        fg_rgb, bg_rgb, active, _fg_t, _bg_t = fake.set_both_calls[0]
        assert (fg_rgb, bg_rgb, active) == (FG, BG, 1)
        assert fake.physical_main == BG
        assert fake.physical_sub == FG
    finally:
        h.stop()
