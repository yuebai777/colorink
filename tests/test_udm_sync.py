"""Unit tests for UDM Paint active brush-color memory synchronization."""

import time
import pytest
from PyQt6.QtWidgets import QApplication

from core.udm_brush_link import (
    UDMSync,
    _DEFAULT_RED_OFFSET,
    _SUB_OFFSET_DELTA,
    _TRANSPARENT_FLAG_OFFS,
    _TRANSPARENT_FLAG_ON,
)
from core.memory_sync import MemorySyncThread


@pytest.fixture()
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


class _StubPm:
    def __init__(self):
        self.u32 = {
            0x2000 + _TRANSPARENT_FLAG_OFFS: 0,
            # Main RGB (41, 76, 33) in u8x4 / u32
            0x2000 + 0x20: 0x29292929,
            0x2000 + 0x24: 0x4C4C4C4C,
            0x2000 + 0x28: 0x21212121,
            # Sub RGB (255, 255, 255) in u8x4 / u32
            0x2000 + 0x78: 0xFFFFFFFF,
            0x2000 + 0x7C: 0xFFFFFFFF,
            0x2000 + 0x80: 0xFFFFFFFF,
        }

    def read_longlong(self, address):
        return 0x2000

    def read_int(self, address):
        return self.u32.get(address, 0)

    def write_int(self, address, value):
        self.u32[address] = value & 0xFFFFFFFF

    def read_bytes(self, address, size):
        val = self.read_int(address)
        return val.to_bytes(size, "little")

    def write_bytes(self, address, value, size):
        val = int.from_bytes(value, "little")
        self.write_int(address, val)


def _make_stub_udm():
    sync = UDMSync.__new__(UDMSync)
    sync.pm = _StubPm()
    sync.pid = 12345
    sync.module_base = 0x1000
    sync.base_offset = 0x04AE73B0
    sync.target = 0x2000
    sync.current_version = "udm4.0"
    sync.process_name = "UDMPaintPRO.exe"
    sync.r_off = _DEFAULT_RED_OFFSET
    sync.g_off = 0x24
    sync.b_off = 0x28
    from core.brush_color_spaces import build_space_offsets
    sync.space_offsets = build_space_offsets(sync.r_off)
    sync.sub_space_offsets = build_space_offsets(sync.r_off + _SUB_OFFSET_DELTA)
    sync._last_hsv_h = 0.0
    sync._last_hsv_s = 0.0
    sync._resolve_fail_count = 0
    sync._RESOLVE_FAIL_LIMIT = 30
    sync.use_abs = False
    return sync


def test_udm_sub_offsets_stride():
    sync = _make_stub_udm()
    assert sync.sub_space_offsets["rgb"] == (0x78, 0x7C, 0x80)
    assert sync.sub_space_offsets["cmyk"] == (0x84, 0x88, 0x8C, 0x90)
    assert sync.sub_space_offsets["hsv"] == (0x94, 0x98, 0x9C)
    assert sync.sub_space_offsets["hls"] == (0xA0, 0xA4, 0xA8)


def test_udm_read_main_and_sub_color():
    sync = _make_stub_udm()
    main = sync.get_color()
    assert main is not None
    assert main["r"] == 41
    assert main["g"] == 76
    assert main["b"] == 33
    assert main["transparent"] == 0
    assert main["index"] == 0

    sub = sync.get_sub_color()
    assert sub is not None
    assert sub["r"] == 255
    assert sub["g"] == 255
    assert sub["b"] == 255
    assert sub["transparent"] == 0
    assert sub["index"] == 1


def test_udm_active_slot_index():
    sync = _make_stub_udm()
    # Initially main slot active
    assert sync.get_active_slot_index() == 0

    # Set sub slot active
    sync.pm.write_int(sync.target + _TRANSPARENT_FLAG_OFFS, 1)
    assert sync.get_active_slot_index() == 1

    # Set transparent active
    sync.pm.write_int(sync.target + _TRANSPARENT_FLAG_OFFS, _TRANSPARENT_FLAG_ON)
    assert sync.get_active_slot_index() is None
    assert sync._read_transparent_flag() is True


def test_udm_set_sub_color():
    sync = _make_stub_udm()
    # Write sub color: pure red
    assert sync.set_color(255, 0, 0, color_index=1)
    # Active slot should now be 1
    assert sync.get_active_slot_index() == 1
    # Read back sub color
    sub = sync.get_sub_color()
    assert sub == {"r": 255, "g": 0, "b": 0, "transparent": 0, "index": 1}


def test_udm_set_main_color_switches_back():
    sync = _make_stub_udm()
    # Write sub color first
    sync.set_color(255, 0, 0, color_index=1)
    assert sync.get_active_slot_index() == 1

    # Write main color: pure green
    assert sync.set_color(0, 255, 0, color_index=0)
    assert sync.get_active_slot_index() == 0
    main = sync.get_color()
    assert main == {"r": 0, "g": 255, "b": 0, "transparent": 0, "index": 0}


def test_udm_set_transparent():
    sync = _make_stub_udm()
    assert sync.set_color(0, 0, 0, transparent=True, color_index=0)
    assert sync.get_active_slot_index() is None
    assert sync._read_transparent_flag() is True
    assert sync.get_color()["transparent"] == 1

    # Normal write clears transparent flag
    assert sync.set_color(100, 100, 100, color_index=0)
    assert sync.get_active_slot_index() == 0
    assert sync._read_transparent_flag() is False
    assert sync.get_color()["transparent"] == 0


def test_udm_memory_sync_thread_poll(qapp):
    sync = _make_stub_udm()
    thread = MemorySyncThread()
    thread.udm_sync = sync
    thread.software_mode = "udm"

    active_events = []
    transparent_events = []
    color_events = []

    thread.signals.active_slot_changed.connect(lambda idx: active_events.append(idx))
    thread.signals.transparent_changed.connect(lambda idx, t: transparent_events.append((idx, t)))
    thread.signals.color_changed.connect(lambda r, g, b, idx: color_events.append((r, g, b, idx)))

    # Test write_color for sub slot
    thread.write_color(200, 50, 60, color_index=1)
    assert 1 in thread._pending_writes
    assert thread._pending_writes[1]["rgb"] == (200, 50, 60)

    # Test write_color with transparent=True
    thread.write_color(0, 0, 0, transparent=True, color_index=0)
    assert thread._pending_writes[0]["transparent"] is True


# ---------------------------------------------------------------------------
# Cross-version AOB resolution, zombie skipping, UAC errors, and EX auto-mode
# ---------------------------------------------------------------------------
import os
import struct
import core.udm_brush_link as udm_mod
from core.udm_brush_link import (
    resolve_udm_layout_from_code,
    resolve_udm_layout_from_file,
)


def _build_instance_body(fn_rva: int, cookie_rva: int, gptr_rva: int) -> bytes:
    """Emit realistic MSVC ColorManager::Instance() prologue with security cookie."""
    body = bytearray()
    # sub rsp, 0x108 (7 bytes)
    body += b"\x48\x81\xec\x08\x01\x00\x00"
    # mov rax, [rip + disp_cookie] (7 bytes) -> at fn_rva + 7
    disp_cookie = cookie_rva - (fn_rva + len(body) + 7)
    body += b"\x48\x8b\x05" + struct.pack("<i", disp_cookie)
    # xor rax, rsp; mov [rsp+0xf0], rax (11 bytes)
    body += b"\x48\x33\xc4\x48\x89\x84\x24\xf0\x00\x00\x00"
    # mov rax, [rip + disp_gptr] (7 bytes)
    disp_gptr = gptr_rva - (fn_rva + len(body) + 7)
    body += b"\x48\x8b\x05" + struct.pack("<i", disp_gptr)
    # test rax, rax; jz +0x18; ret
    body += b"\x48\x85\xc0\x74\x18\xc3"
    return bytes(body)


def test_aob_exact_call_slot_resolves_arbitrary_build_offset():
    text_va = 0x1000
    image_size = 0x06000000
    target_gptr = 0x05123450
    cookie_rva = 0x04900000

    buf = bytearray(b"\x90" * 0x400)
    fn_off = 0x200
    fn_rva = text_va + fn_off
    inst = _build_instance_body(fn_rva, cookie_rva, target_gptr)
    buf[fn_off : fn_off + len(inst)] = inst

    # Emit exact call-slot pattern at off=0x40
    call_off = 0x40
    rel = fn_rva - (text_va + call_off + 5)
    site = b"\xe8" + struct.pack("<i", rel) + b"\x48\x63\x48\x08\x48\x6b\xd1\x58\x48\x83\xc0\x10\x48\x03\xd0"
    buf[call_off : call_off + len(site)] = site

    resolved = resolve_udm_layout_from_code(bytes(buf), text_va, image_size)
    assert resolved is not None
    assert resolved.base_offset == target_gptr
    assert resolved.sub_offset_delta == 0x58
    assert resolved.strategy == "aob:call-slot-exact"


def test_aob_vote_strategy_resolves_different_stride():
    text_va = 0x1000
    image_size = 0x06000000
    target_gptr = 0x05888880
    cookie_rva = 0x04900000

    buf = bytearray(b"\x90" * 0x500)
    fn_off = 0x300
    fn_rva = text_va + fn_off
    inst = _build_instance_body(fn_rva, cookie_rva, target_gptr)
    buf[fn_off : fn_off + len(inst)] = inst

    # Call site 1: movsxd rcx, [rax+8]; lea rdx, [rcx+rcx*2]; shl rdx, 5 (stride 0x60)
    off1 = 0x40
    rel1 = fn_rva - (text_va + off1 + 5)
    site1 = b"\xe8" + struct.pack("<i", rel1) + b"\x48\x63\x48\x08\x48\x8d\x14\x49\x48\xc1\xe2\x05"
    buf[off1 : off1 + len(site1)] = site1

    # Call site 2: cmp dword ptr [rax+8], -1
    off2 = 0x80
    rel2 = fn_rva - (text_va + off2 + 5)
    site2 = b"\xe8" + struct.pack("<i", rel2) + b"\x83\x78\x08\xff"
    buf[off2 : off2 + len(site2)] = site2

    resolved = resolve_udm_layout_from_code(bytes(buf), text_va, image_size)
    assert resolved is not None
    assert resolved.base_offset == target_gptr
    assert resolved.sub_offset_delta == 0x60
    assert resolved.strategy == "aob:call-vote"


def test_aob_direct_getter_fallback_when_instance_inlined():
    text_va = 0x1000
    image_size = 0x06000000
    target_gptr = 0x04FEDC80

    buf = bytearray(b"\x90" * 0x200)
    off = 0x50
    disp = target_gptr - (text_va + off + 7)
    site = (
        b"\x48\x8b\x0d" + struct.pack("<i", disp)
        + b"\x48\x85\xc9\x74\x12"
        + b"\x8b\x91\x48\x01\x00\x00"
        + b"\x4c\x8d\x81\x50\x01\x00\x00"
        + b"\xe9\x11\x22\x33\x44\xc3"
    )
    buf[off : off + len(site)] = site

    resolved = resolve_udm_layout_from_code(bytes(buf), text_va, image_size)
    assert resolved is not None
    assert resolved.base_offset == target_gptr
    assert resolved.strategy == "aob:direct-getter"


def test_set_version_auto_preserves_live_ex_connection():
    sync = _make_stub_udm()
    sync._version_mode = "auto"
    sync._profile = udm_mod._PROFILE_INDEX["udm4.0-ex"]
    sync.current_version = "udm4.0-ex"
    sync.process_name = "UDMPaintEX.exe"
    sync.sub_offset_delta = _SUB_OFFSET_DELTA
    sync.last_error = ""
    sync.permission_issue = False
    original_pm = sync.pm

    changed = sync.set_version("auto")
    assert changed is False
    assert sync.current_version == "udm4.0-ex"
    assert sync.pm is original_pm


def test_plausible_color_manager_accepts_float_scaled_rgb_and_rejects_garbage():
    sync = _make_stub_udm()
    sync.sub_offset_delta = _SUB_OFFSET_DELTA
    # Valid vtable inside [module_base, module_base + module_size)
    module_base = 0x140000000
    module_size = 0x05000000
    target = 0x200000

    class _MemPm:
        def __init__(self, vtable, flag, r_raw):
            self.vtable = vtable
            self.u32 = {
                target + _TRANSPARENT_FLAG_OFFS: flag,
                target + 0x20: r_raw,
                target + 0x24: 0x33333333,
                target + 0x28: 0x44444444,
                target + 0x78: 0xFFFFFFFF,
            }

        def read_longlong(self, addr):
            assert addr == target
            return self.vtable

        def read_int(self, addr):
            return self.u32[addr]

    # Float-scaled u32 (low16 != high16) is valid when vtable and +0x08 flag match
    pm_ok = _MemPm(module_base + 0x03B00000, 0, 0x7BC36D28)
    assert sync._is_plausible_color_manager(pm_ok, target, module_base, module_size) is True

    # Invalid +0x08 flag -> rejected
    pm_bad_flag = _MemPm(module_base + 0x03B00000, 0x12345678, 0x7BC36D28)
    assert sync._is_plausible_color_manager(pm_bad_flag, target, module_base, module_size) is False

    # Vtable outside module -> rejected
    pm_bad_vt = _MemPm(0xDEADBEEF, 0, 0x7BC36D28)
    assert sync._is_plausible_color_manager(pm_bad_vt, target, module_base, module_size) is False


def test_connect_prioritizes_visible_window_and_skips_zombie(monkeypatch):
    sync = UDMSync()
    opened_order: list[int] = []

    monkeypatch.setattr(
        udm_mod,
        "_enumerate_udm_processes",
        lambda extra=(): [(100, "UDMPaintPRO.exe"), (200, "UDMPaintPRO.exe")],
    )
    monkeypatch.setattr(udm_mod, "_visible_window_pids", lambda: (None, {200}))

    def fake_try_open(pid, exe_name):
        opened_order.append(pid)
        if pid == 200:
            sync.pm = _StubPm()
            sync.pid = 200
            sync.module_base = 0x140000000
            sync.target = 0x200000
            sync.process_name = exe_name
            return True, False, False
        return False, False, False

    monkeypatch.setattr(sync, "_try_open_pid", fake_try_open)
    assert sync.connect() is True
    assert opened_order == [200]
    assert sync.pid == 200


def test_connect_surfaces_uac_permission_error(monkeypatch):
    sync = UDMSync()
    monkeypatch.setattr(
        udm_mod,
        "_enumerate_udm_processes",
        lambda extra=(): [(300, "UDMPaintPRO.exe")],
    )
    monkeypatch.setattr(udm_mod, "_visible_window_pids", lambda: (300, {300}))
    monkeypatch.setattr(sync, "_try_open_pid", lambda pid, exe: (False, True, False))

    assert sync.connect() is False
    assert sync.permission_issue is True
    assert "管理员" in sync.last_error


def test_aob_older_msvc_arbitrary_reg_and_simple_getter():
    text_va = 0x1000
    image_size = 0x06000000
    target_gptr = 0x03999900

    buf = bytearray(b"\x90" * 0x400)
    fn_off = 0x200
    fn_rva = text_va + fn_off
    # Simple unchecked getter: mov rax, [rip+disp32]; ret
    disp = target_gptr - (fn_rva + 7)
    inst = b"\x48\x8b\x05" + struct.pack("<i", disp) + b"\xc3"
    buf[fn_off : fn_off + len(inst)] = inst

    # Call site 1: movsxd rdx, [rax+8] (48 63 50 08) + imul rdx, rdx, 0x58 (48 6b d2 58)
    off1 = 0x40
    rel1 = fn_rva - (text_va + off1 + 5)
    site1 = b"\xe8" + struct.pack("<i", rel1) + b"\x48\x63\x50\x08\x48\x6b\xd2\x58"
    buf[off1 : off1 + len(site1)] = site1

    # Call site 2: cmp dword [rax+8], -1
    off2 = 0x80
    rel2 = fn_rva - (text_va + off2 + 5)
    site2 = b"\xe8" + struct.pack("<i", rel2) + b"\x83\x78\x08\xff"
    buf[off2 : off2 + len(site2)] = site2

    resolved = resolve_udm_layout_from_code(bytes(buf), text_va, image_size)
    assert resolved is not None
    assert resolved.base_offset == target_gptr
    assert resolved.sub_offset_delta == 0x58
    assert resolved.strategy == "aob:call-vote"


def test_local_udm_binary_resolves_known_offset_if_installed():
    exe = r"C:\Program Files (x86)\Unicorn\UDMPaint\UDMPaintPRO.exe"
    if not os.path.exists(exe):
        pytest.skip("Local UDMPaintPRO.exe not installed")
    resolved = resolve_udm_layout_from_file(exe)
    assert resolved is not None
    assert resolved.base_offset == 0x04AE73B0
    assert resolved.sub_offset_delta == 0x58
    assert udm_mod._query_exe_file_version(exe) == "4.0.5.0"

