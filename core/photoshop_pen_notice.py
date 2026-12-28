"""Advisory only. Never load WinTab, call Photoshop, or edit user settings."""

import json
import ntpath
import os
from pathlib import Path
import re
import sys
from typing import NamedTuple
import xml.etree.ElementTree as ET


class PenNotice(NamedTuple):
    product: str
    ps_ink: bool
    driver_ink: bool | None  # None means ask the user to check, never claim a mismatch.


def _wacom_ink(data: bytes, exe: str) -> bool | None:
    """Conservative reader for the observed Wacom 6.4 profile format."""
    text = data.decode('utf-8-sig')
    if '<!DOCTYPE' in text or '\x00' in text:
        return None
    root = ET.fromstring(text)
    maps = root.findall('./OSInterface/ApplicationMap')
    tablets = root.findall('./TabletArray/ArrayElement')
    if len(maps) != 1 or len(tablets) != 1:
        return None
    app_ids = set()
    matches = []

    def normalize(path):
        return ntpath.normcase(ntpath.normpath(path))

    for app in maps[0]:
        match = re.fullmatch(r'AppID(\d+)', app.tag)
        if not match or match[1] in app_ids:
            return None
        key = match[1]
        app_ids.add(key)
        # findtext alone silently picks the first of conflicting fields.
        if len(app.findall('ApplicationLongName')) > 1 or len(app.findall('ApplicationRemoved')) > 1:
            return None
        path = app.findtext('ApplicationLongName')
        if app.findtext('ApplicationRemoved') != 'false':
            if key == '0' or (path and normalize(path) == normalize(exe)):
                return None
            continue
        if key == '0':
            if path != '':
                return None
        elif not path or not ntpath.isabs(path):
            return None
        elif normalize(path) == normalize(exe):
            matches.append(key)
    if len(matches) > 1:
        return None
    # A known application override without a readable pen setting is not
    # evidence for the global default. Never borrow another PS version's value.
    selected = matches[0] if matches else '0'
    if selected not in app_ids:
        return None
    values = set()
    for pen in tablets[0].findall('./TabletTransducerArray/ArrayElement'):
        ink = pen.findall('WinUseInk')
        if not ink:
            continue
        if len(ink) != 1 or len(pen.findall('ApplicationAssociated')) != 1:
            return None
        key = pen.findtext('ApplicationAssociated')
        if key not in app_ids:
            return None
        if key == selected:
            values.add(ink[0].text)
    return True if values == {'true'} else False if values == {'false'} else None


def _read(path, limit):
    with path.open('rb') as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError('unexpected settings file size')
    return data


_HUION_PEN_FUNC_WIN_INK = 0x04  # Bit 2 of HuionTablet v20's PenFuncOpt bitmask.


def _huion_ink(data: bytes, exceptions: bytes) -> bool | None:
    """HuionTablet 20 stores model templates alongside configured devices.

    HuionTablet v20+ persists the live Windows Ink toggle in ``PenFuncOpt``
    (bit ``0x04``) and leaves the legacy factory-template ``WinInk`` boolean
    untouched; ``TabletDriver.exe`` only reads ``PenFuncOpt``.  Read
    ``PenFuncOpt`` first whenever present, and fall back to ``WinInk`` only
    for older profiles that do not carry ``PenFuncOpt``.
    """
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError('duplicate Huion setting')
        return fields

    def parse(raw):
        return json.loads(raw.removesuffix(b'\0').decode('utf-8-sig'), object_pairs_hook=unique_fields)

    profiles = parse(data)
    excluded = parse(exceptions)
    if not isinstance(profiles, dict) or not isinstance(excluded, dict):
        return None
    apps = excluded.get('Apps')
    if excluded.get('Using') not in (0, 1) or not isinstance(apps, list):
        return None
    if excluded['Using'] and any(
        not isinstance(app, str) or 'photoshop' in app.lower() for app in apps
    ):
        return None
    # Built-in templates also have WinInk, often with opposite values. Never
    # infer the active device by taking the first entry or the majority.
    devices = [profile for key, profile in profiles.items()
               if key.startswith('HUION_') and isinstance(profile, dict)
               and ('Apps' in profile or 'DPens' in profile or 'PenFuncOpt' in profile)]
    if len(devices) != 1:
        return None
    device = devices[0]
    if device.get('Apps') != [] or not isinstance(device.get('DPens'), dict) or not device['DPens']:
        return None  # App-specific profiles need a known mapping to this exact PS.
    if 'PenFuncOpt' in device:
        opt = device['PenFuncOpt']
        if isinstance(opt, int) and not isinstance(opt, bool) and opt >= 0:
            return bool(opt & _HUION_PEN_FUNC_WIN_INK)
        return None
    ink = device.get('WinInk')
    return ink if isinstance(ink, bool) else None


def _driver_ink(appdata: Path, exe: str) -> bool | None:
    import psutil

    try:
        names = {(p.info.get('name') or '').lower() for p in psutil.process_iter(['name'])}
        drivers = names & {'wacom_tabletuser.exe', 'huiontablet.exe', 'pentablet.exe', 'pentabletservice.exe'}
        if drivers == {'wacom_tabletuser.exe'}:
            return _wacom_ink(_read(appdata / 'WTablet' / 'Wacom_Tablet.dat', 8 * 1024 * 1024), exe)
        if drivers == {'huiontablet.exe'}:
            profile = Path(os.environ['LOCALAPPDATA']) / 'Huion' / 'data' / 'EKeySetting.dt'
            return _huion_ink(_read(profile, 8 * 1024 * 1024),
                              _read(appdata / 'HuionTablet' / 'DisableWinInk.cfg', 65536))
    except (OSError, ValueError, KeyError, ET.ParseError, psutil.Error, RecursionError):
        pass
    return None


def _product_name(exe: str) -> str | None:
    """Portable installs may rename the folder. Use Photoshop's own version resource."""
    import pywintypes
    import win32api

    try:
        translations = win32api.GetFileVersionInfo(exe, r'\VarFileInfo\Translation')
        for lang, codepage in translations or ():
            prefix = f'\\StringFileInfo\\{lang:04x}{codepage:04x}\\'
            for field in ('ProductName', 'FileDescription'):
                name = win32api.GetFileVersionInfo(exe, prefix + field)
                if name and re.fullmatch(r'Adobe Photoshop [\w .()-]+', name, re.I):
                    return name
    except pywintypes.error:
        pass
    return None


def _candidate(appdata: Path, exe: str, started: float) -> tuple[str, bool] | None:
    if ntpath.basename(exe).lower() != 'photoshop.exe':
        return None
    # Never scan for the newest PSUserConfig: it can belong to another instance.
    product = _product_name(exe) or ntpath.basename(ntpath.dirname(exe))
    if not re.fullmatch(r'Adobe Photoshop [\w .()-]+', product, re.I):
        return None
    cfg = appdata / 'Adobe' / product / (product + ' Settings') / 'PSUserConfig.txt'
    if not cfg.is_file() or cfg.stat().st_mtime >= started:
        return None  # May have been edited after this instance started.
    raw = _read(cfg, 65536)
    text = raw.decode('utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig')
    directives = [s.split() for s in text.lower().splitlines()
                  if s.lstrip().startswith('usesystemstylus')]
    if directives not in ([['usesystemstylus', '0']], [['usesystemstylus', '1']]):
        return None
    return product, directives[0][1] == '1'


def _loaded_wintab(pid):
    # Check only the connected Photoshop process, not Colorink or the OS DLL.
    import pywintypes
    import win32api
    import win32con
    import win32process

    handle = None
    try:
        access = win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ
        handle = win32api.OpenProcess(access, False, pid)
        for module in win32process.EnumProcessModules(handle):
            path = win32process.GetModuleFileNameEx(handle, module)
            if ntpath.basename(path).lower() == 'wintab32.dll':
                return True
        return False
    except pywintypes.error:
        return False
    finally:
        if handle is not None:
            handle.Close()


def check_pen_settings(pid: int) -> PenNotice | None:
    """Check explicit Photoshop settings off the GUI thread, without changing them."""
    if sys.platform != 'win32' or not pid:
        return None
    import psutil

    try:
        ps = psutil.Process(pid)
        appdata = Path(os.environ['APPDATA'])
        exe = ps.exe()
        candidate = _candidate(appdata, exe, ps.create_time())
        if not candidate or not ps.is_running():
            return None
        product, ps_ink = candidate
        driver_ink = _driver_ink(appdata, exe)
        if driver_ink == ps_ink or (ps_ink and driver_ink is None):
            return None
        if not ps_ink and not _loaded_wintab(pid):
            return None
        if ps.is_running():
            return PenNotice(product, ps_ink, driver_ink)
    except (OSError, ValueError, KeyError, psutil.Error, ImportError):
        return None
    return None
