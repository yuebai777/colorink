"""Calibration for the default hardware device selected by D3D11CreateDevice(NULL)."""
import ctypes as c
import hashlib
import json
import math
from pathlib import Path
from uuid import UUID

from core import config


class _Desc(c.Structure):
    _fields_ = [('name', c.c_wchar * 128), ('vendor', c.c_uint), ('device', c.c_uint),
                ('subsystem', c.c_uint), ('revision', c.c_uint), ('video', c.c_size_t),
                ('system', c.c_size_t), ('shared', c.c_size_t), ('luid', c.c_uint32 * 2),
                ('flags', c.c_uint)]


def _call(obj, slot, *types):
    table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
    return c.WINFUNCTYPE(c.c_long, c.c_void_p, *types)(table[slot])


def fingerprint(library):
    # IDXGIFactory1::EnumAdapters1(0), IDXGIAdapter1::GetDesc1 and
    # IDXGIAdapter::CheckInterfaceSupport(IID_IDXGIDevice) for driver version.
    ptr = c.c_void_p
    factory, adapter = ptr(), ptr()
    try:
        factory_iid = UUID('770aae78-f26f-4dba-a829-253c83d1b387').bytes_le
        device_iid = UUID('54ec77fa-1377-44e6-8c32-88fd5f44c84c').bytes_le
        if c.windll.dxgi.CreateDXGIFactory1(factory_iid, c.byref(factory)) < 0:
            return None
        if _call(factory, 12, c.c_uint, ptr)(factory, 0, c.byref(adapter)) < 0:
            return None
        desc, driver = _Desc(), c.c_uint64()
        if _call(adapter, 10, ptr)(adapter, c.byref(desc)) < 0:
            return None
        if _call(adapter, 9, ptr, ptr)(adapter, device_iid, c.byref(driver)) < 0 or not driver.value:
            return None
        # Onefile extracts a new DLL with a fresh mtime at each launch.
        # Identify the shader implementation by content, not extraction time.
        shader = hashlib.sha256(Path(library).read_bytes()).hexdigest()
        return [1, desc.vendor, desc.device, desc.subsystem, desc.revision, *desc.luid,
                driver.value, shader]
    except (OSError, AttributeError):
        return None
    finally:
        for obj in (adapter, factory):
            if obj:
                _call(obj, 2)(obj)  # Release


def read(path, key, calibration):
    try:
        data = json.loads(path.read_bytes())
        if not key or data['key'] != key or not isinstance(data['profiles'], dict):
            return None
        profiles = {}
        for kind, (area, cpu) in data['profiles'].items():
            if (kind not in ('0', '6', '9') or type(area) is not int or not 0 < area <= 640**2
                    or not isinstance(cpu, float) or not math.isfinite(cpu) or cpu <= 0):
                return None
            profiles[int(kind)] = calibration(area, cpu)
        return profiles
    except (OSError, TypeError, KeyError, ValueError, RecursionError):
        return None


def write(path, key, profiles):
    try:
        config._atomic_write_json(path, {'key': key, 'profiles': {
            family: [p.min_area, p.cpu_seconds_per_pixel] for family, p in profiles.items()}})
    except OSError:
        pass  # An unwritable cache must not disable a working GPU.
