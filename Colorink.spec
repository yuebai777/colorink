# -*- mode: python ; coding: utf-8 -*-

import os
import sys
import site
from build_pyqt import watcher_datas

spec_root = os.path.abspath(SPECPATH)

# Helper: only add data file if it exists (avoid build failures for unbuilt overlays)
def _add_if_exists(path_rel, dest_dir, datas_list, label=""):
    # SPECPATH resolution is unreliable in PyInstaller subprocess —
    # use cwd (project root via build_pyqt.py) as fallback.
    for base in (spec_root, os.getcwd()):
        full = os.path.join(base, path_rel)
        if os.path.exists(full):
            datas_list.append((path_rel, dest_dir))
            if label:
                print(f"  -> Including {label}: {full}")
            return
    print(f"  WARNING: {path_rel} not found — skipping{' (' + label + ')' if label else ''}")


def _find_site_file(package, filename):
    for sp in site.getsitepackages() + [site.getusersitepackages()]:
        path = os.path.join(sp, package, filename)
        if os.path.exists(path):
            return path
    return None


_UNUSED_BIN_NAMES = {
    'opengl32sw.dll',
    'qt6pdf.dll',
    'qt6network.dll',
    'qt6svg.dll',
    'qpdf.dll',
    'qsvg.dll',
    'qsvgicon.dll',
    'qicns.dll',
    'qtga.dll',
    'qwbmp.dll',
    'qtuiotouchplugin.dll',
}

_UNUSED_BIN_PREFIXES = (
    'PIL/_avif.',
    'PIL/_webp.',
    'PIL/_imagingcms.',
    'PIL/_imagingmath.',
    'PIL/_imagingtk.',
    'numpy/fft/',
    'numpy/_core/_multiarray_tests.',
)


def _trim_unused(a):
    """Drop binaries the app never touches (kept small, no behavior change)."""
    def _keep(item):
        dest = item[0].replace('\\', '/')
        name = dest.rsplit('/', 1)[-1].lower()
        if name in _UNUSED_BIN_NAMES:
            return False
        return not any(
            dest.lower().startswith(prefix.lower())
            for prefix in _UNUSED_BIN_PREFIXES
        )
    a.binaries = [b for b in a.binaries if _keep(b)]
    a.datas = [d for d in a.datas if _keep(d)]
    return a


_binaries = []
for _zbar_name in ('libzbar-64.dll', 'libiconv.dll'):
    _zbar_path = _find_site_file('pyzbar', _zbar_name)
    if _zbar_path:
        _binaries.append((_zbar_path, 'pyzbar'))
        print(f"  -> Including pyzbar runtime DLL: {_zbar_path}")
    else:
        print(f"  WARNING: {_zbar_name} not found — QR scanning may be unavailable")

_datas = watcher_datas(SPECPATH, workpath)
_add_if_exists('icons/icon.ico', 'icons', _datas, 'app icon')
_add_if_exists('icons/onboarding-landscape.png', 'icons', _datas, 'onboarding photo')
_add_if_exists('icons/onboarding-landscape.txt', 'icons', _datas, 'onboarding photo license')
_add_if_exists('icons/checkbox_check.png', 'icons', _datas, 'checkbox check icon')
_add_if_exists('icons/arrow_down_dark.png', 'icons', _datas, 'arrow down dark icon')
_add_if_exists('icons/arrow_down_light.png', 'icons', _datas, 'arrow down light icon')
_add_if_exists('icons/arrow_down_accent.png', 'icons', _datas, 'arrow down accent icon')
_add_if_exists('core/picker_hook.dll', 'core', _datas, 'picker hook DLL')
_add_if_exists('core/data/sponsors.json', 'core/data', _datas, 'sponsor list')
_AVATAR_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp')
for _base in (spec_root, os.getcwd()):
    _avatar_dir = os.path.join(_base, 'core', 'data', 'avatars')
    if os.path.isdir(_avatar_dir):
        for _fname in sorted(os.listdir(_avatar_dir)):
            if _fname.lower().endswith(_AVATAR_EXTS):
                _full = os.path.join(_avatar_dir, _fname)
                if os.path.isfile(_full):
                    _datas.append((_full, 'core/data/avatars'))
                    print(f"  -> Including sponsor avatar: {_full}")
        break
_add_if_exists('mag_overlay/build/mag_filter.exe', 'mag_overlay/build', _datas, 'Mag filter')
_add_if_exists('native_dcomp/dcomp_filter.dll', 'native_dcomp', _datas, 'DComp grayscale filter DLL')

a = Analysis(
    ['main.py'],
    pathex=['core'],
    binaries=_binaries,
    datas=_datas,
    hiddenimports=[
        # CSP Companion QR scanning uses delayed imports.
        'mss',
        'mss.base',
        'mss.screenshot',
        'mss.windows',
        'pyzbar',
        'pyzbar.pyzbar',
        'PIL',
        'PIL.Image',
        'numpy.ma',  # D3D11 calibration via numpy.percentile
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['scripts/pyi_rth_instance.py'],
    excludes=[
        'Pythonwin',
        'pywin.debugger',
        'PyQt6.QtPdf',
        'PyQt6.QtNetwork',
        'PyQt6.QtSvg',
        'numpy.fft',
        'numpy.polynomial',
        'numpy.testing',
        'numpy.matlib',
        'numpy.rec',
        'PIL.AvifImagePlugin',
        'PIL.WebPImagePlugin',
        'PIL.ImageCms',
        'PIL.ImageMath',
        'PIL.ImageTk',
        'yaml',
        'charset_normalizer',
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

# Filter out unnecessary pywin32 binaries (Pythonwin IDE, debugger)
a.binaries = [b for b in a.binaries if 'Pythonwin' not in b[0] and 'pythonwin' not in b[0].lower()]
a.datas = [d for d in a.datas if 'Pythonwin' not in d[0] and 'pythonwin' not in d[0].lower()]

# Drop Qt/Pillow/numpy payloads the app does not load.
a = _trim_unused(a)

# Keep only zh_CN, zh_TW, en Qt6 translations
KEEP_TRANS = ('qt_zh_CN.qm', 'qt_zh_TW.qm', 'qt_en.qm',
              'qtbase_zh_CN.qm', 'qtbase_zh_TW.qm', 'qtbase_en.qm',
              'qt_help_zh_CN.qm', 'qt_help_zh_TW.qm', 'qt_help_en.qm')
a.datas = [d for d in a.datas
           if not (d[0].endswith('.qm') and 'translations' in d[0] and os.path.basename(d[0]) not in KEEP_TRANS)]

exe = EXE(
    pyz,
    a.scripts,
    [],
    [],
    [],
    exclude_binaries=True,
    name='Colorink',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='file_version_info.txt',
    icon=['icons\\icon.ico'],
)

# onedir — collects all files into dist/Colorink/ folder
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=['ColorinkWatcher.exe'],
    name='Colorink',
)
