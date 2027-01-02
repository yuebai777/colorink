"""DirectComposition 显存直通 OKLCh 灰度后端控制器.

基于 D3D11 + DXGI Desktop Duplication + DirectComposition 实现零拷贝、零延迟全屏灰度。
通过 ctypes 直接加载 native_dcomp/dcomp_filter.dll，与主程序同进程运行，无需外部子进程。
"""
from __future__ import annotations

import ctypes
import os
import re
import sys
import weakref
from pathlib import Path

if sys.platform == "win32":
    from ctypes import wintypes as _wintypes
else:
    _wintypes = None


class _RegionRect(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("w", ctypes.c_int),
        ("h", ctypes.c_int),
    ]


_TRAILING_DIGITS_RE = re.compile(r"(\d+)$")
_QUERY_DLL_CACHE: object = None
_QUERY_DLL_CHECKED: bool = False


def _natural_display_number(device_name: str) -> int:
    match = _TRAILING_DIGITS_RE.search((device_name or "").strip())
    if match:
        try:
            return int(match.group(1))
        except ValueError:
            pass
    return 0xFFFFFFFF


def _canonical_monitor_sort_key(
    rect: tuple[int, int, int, int],
    device_name: str = "",
    *,
    is_primary: bool | None = None,
) -> tuple[bool, int, str, int, int]:
    """Canonical display order matching ``native_dcomp::canonical_output_sort_key``."""
    primary = is_primary if is_primary is not None else (rect[0] == 0 and rect[1] == 0)
    dev = (device_name or "").strip()
    return (not primary, _natural_display_number(dev), dev.upper(), int(rect[0]), int(rect[1]))


def _query_display_friendly_names() -> dict[str, str]:
    """Map active Win32 GDI display names (``\\\\.\\DISPLAYx``) to EDID monitor names."""
    if sys.platform != "win32" or _wintypes is None:
        return {}
    try:
        wt = _wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)

        QDC_ONLY_ACTIVE_PATHS = 2
        DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
        DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2

        class _LUID(ctypes.Structure):
            _fields_ = [("LowPart", wt.DWORD), ("HighPart", wt.LONG)]

        class _PATH_SOURCE_INFO(ctypes.Structure):
            _fields_ = [
                ("adapterId", _LUID),
                ("id", wt.UINT),
                ("modeInfoIdx", wt.UINT),
                ("statusFlags", wt.UINT),
            ]

        class _RATIONAL(ctypes.Structure):
            _fields_ = [("Numerator", wt.UINT), ("Denominator", wt.UINT)]

        class _PATH_TARGET_INFO(ctypes.Structure):
            _fields_ = [
                ("adapterId", _LUID),
                ("id", wt.UINT),
                ("modeInfoIdx", wt.UINT),
                ("outputTechnology", wt.UINT),
                ("rotation", wt.UINT),
                ("scaling", wt.UINT),
                ("refreshRate", _RATIONAL),
                ("scanLineOrdering", wt.UINT),
                ("targetAvailable", wt.BOOL),
                ("statusFlags", wt.UINT),
            ]

        class _PATH_INFO(ctypes.Structure):
            _fields_ = [
                ("sourceInfo", _PATH_SOURCE_INFO),
                ("targetInfo", _PATH_TARGET_INFO),
                ("flags", wt.UINT),
            ]

        class _MODE_INFO(ctypes.Structure):
            _fields_ = [
                ("infoType", wt.UINT),
                ("id", wt.UINT),
                ("adapterId", _LUID),
                ("pad", ctypes.c_byte * 48),
            ]

        class _DEVICE_INFO_HEADER(ctypes.Structure):
            _fields_ = [
                ("type", wt.UINT),
                ("size", wt.UINT),
                ("adapterId", _LUID),
                ("id", wt.UINT),
            ]

        class _SOURCE_DEVICE_NAME(ctypes.Structure):
            _fields_ = [
                ("header", _DEVICE_INFO_HEADER),
                ("viewGdiDeviceName", wt.WCHAR * 32),
            ]

        class _TARGET_DEVICE_NAME(ctypes.Structure):
            _fields_ = [
                ("header", _DEVICE_INFO_HEADER),
                ("flags", wt.UINT),
                ("outputTechnology", wt.UINT),
                ("edidManufactureId", wt.WORD),
                ("edidProductCodeId", wt.WORD),
                ("connectorInstance", wt.UINT),
                ("monitorFriendlyDeviceName", wt.WCHAR * 64),
                ("monitorDevicePath", wt.WCHAR * 128),
            ]

        u32.GetDisplayConfigBufferSizes.argtypes = (
            wt.UINT, ctypes.POINTER(wt.UINT), ctypes.POINTER(wt.UINT),
        )
        u32.GetDisplayConfigBufferSizes.restype = wt.LONG
        u32.QueryDisplayConfig.argtypes = (
            wt.UINT,
            ctypes.POINTER(wt.UINT),
            ctypes.c_void_p,
            ctypes.POINTER(wt.UINT),
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        u32.QueryDisplayConfig.restype = wt.LONG
        u32.DisplayConfigGetDeviceInfo.argtypes = (ctypes.c_void_p,)
        u32.DisplayConfigGetDeviceInfo.restype = wt.LONG

        num_paths = wt.UINT(0)
        num_modes = wt.UINT(0)
        if u32.GetDisplayConfigBufferSizes(
            QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)
        ) != 0 or num_paths.value == 0:
            return {}

        paths = (_PATH_INFO * num_paths.value)()
        modes = (_MODE_INFO * max(1, num_modes.value))()
        from core import perf_trace
        if perf_trace.ENABLED:
            perf_trace.mark('display_query')
        if u32.QueryDisplayConfig(
            QDC_ONLY_ACTIVE_PATHS,
            ctypes.byref(num_paths),
            paths,
            ctypes.byref(num_modes),
            modes,
            None,
        ) != 0:
            return {}

        mapping: dict[str, str] = {}
        for i in range(num_paths.value):
            p = paths[i]
            src = _SOURCE_DEVICE_NAME()
            src.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            src.header.size = ctypes.sizeof(src)
            src.header.adapterId = p.sourceInfo.adapterId
            src.header.id = p.sourceInfo.id
            if u32.DisplayConfigGetDeviceInfo(ctypes.byref(src)) != 0:
                continue
            gdi = (src.viewGdiDeviceName or "").strip()
            if not gdi:
                continue

            tgt = _TARGET_DEVICE_NAME()
            tgt.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME
            tgt.header.size = ctypes.sizeof(tgt)
            tgt.header.adapterId = p.targetInfo.adapterId
            tgt.header.id = p.targetInfo.id
            if u32.DisplayConfigGetDeviceInfo(ctypes.byref(tgt)) != 0:
                continue
            friendly = (tgt.monitorFriendlyDeviceName or "").strip()
            if friendly and gdi.upper() not in mapping:
                mapping[gdi.upper()] = friendly
        return mapping
    except Exception:
        return {}


def _configure_screen_query_exports(dll) -> None:
    if hasattr(dll, "dcomp_filter_get_screen_count"):
        dll.dcomp_filter_get_screen_count.argtypes = []
        dll.dcomp_filter_get_screen_count.restype = ctypes.c_int
    if hasattr(dll, "dcomp_filter_get_screen_info"):
        dll.dcomp_filter_get_screen_info.argtypes = [
            ctypes.c_int,
            ctypes.POINTER(_RegionRect),
            ctypes.c_wchar_p,
            ctypes.c_int,
        ]
        dll.dcomp_filter_get_screen_info.restype = ctypes.c_bool


def _get_query_dll():
    """Return a lightweight handle to dcomp_filter.dll for read-only screen queries."""
    global _QUERY_DLL_CACHE, _QUERY_DLL_CHECKED
    if _QUERY_DLL_CACHE is not None:
        return _QUERY_DLL_CACHE
    if _QUERY_DLL_CHECKED:
        return None
    _QUERY_DLL_CHECKED = True
    if sys.platform != "win32":
        return None
    dll_path = DCompGrayscaleController._find_dll()
    if not dll_path:
        return None
    try:
        dll = ctypes.CDLL(dll_path)
        _configure_screen_query_exports(dll)
        _QUERY_DLL_CACHE = dll
        return dll
    except Exception:
        return None


def _friendly_label_for_device(device_name: str, friendly_map: dict[str, str], index: int) -> str:
    dev = (device_name or "").strip()
    if dev:
        hit = friendly_map.get(dev.upper()) or friendly_map.get(dev)
        if hit:
            return hit
        stripped = dev.replace("\\\\.\\", "").strip()
        if stripped:
            return stripped
    return f"DISPLAY{index + 1}"


def _enumerate_win32_screens(friendly_map: dict[str, str]) -> list[dict]:
    """Enumerate monitors via Win32 in the exact same canonical order as native_dcomp."""
    if sys.platform != "win32":
        return []
    rows: list[tuple[tuple[int, int, int, int], str, bool]] = []
    try:
        import win32api
        for hmon, _hdc, _rect in win32api.EnumDisplayMonitors():
            info = win32api.GetMonitorInfo(hmon)
            mon = info.get("Monitor")
            if not mon or len(mon) != 4:
                continue
            ml, mt, mr, mb = (int(v) for v in mon)
            if mr <= ml or mb <= mt:
                continue
            rect = (ml, mt, mr - ml, mb - mt)
            dev = str(info.get("Device") or "").strip()
            flags = int(info.get("Flags", 0))
            is_primary = bool(flags & 1) if flags else (ml == 0 and mt == 0)
            rows.append((rect, dev, is_primary))
    except Exception:
        return []

    if not rows:
        return []
    rows.sort(key=lambda item: _canonical_monitor_sort_key(item[0], item[1], is_primary=item[2]))
    out: list[dict] = []
    for i, (rect, dev, _primary) in enumerate(rows):
        out.append({
            "index": i,
            "device": dev,
            "name": _friendly_label_for_device(dev, friendly_map, i),
            "rect": rect,
        })
    return out


def enumerate_native_screens(dll=None) -> list[dict]:
    """Return screens in the exact canonical index order used by ``dcomp_filter_set_target``."""
    if dll is None:
        from core.system_state import current
        state = current()
        if state is not None:
            return state.displays()
    return _enumerate_native_screens(dll)


def _enumerate_native_screens(dll=None):
    friendly_map = _query_display_friendly_names()
    target_dll = dll if dll is not None else _get_query_dll()
    if (
        target_dll is not None
        and hasattr(target_dll, "dcomp_filter_get_screen_count")
        and hasattr(target_dll, "dcomp_filter_get_screen_info")
    ):
        try:
            count = int(target_dll.dcomp_filter_get_screen_count())
            if count > 0:
                screens: list[dict] = []
                for i in range(count):
                    rect = _RegionRect()
                    name_buf = ctypes.create_unicode_buffer(64)
                    if not target_dll.dcomp_filter_get_screen_info(
                        i, ctypes.byref(rect), name_buf, len(name_buf)
                    ):
                        break
                    dev = (name_buf.value or "").strip()
                    screens.append({
                        "index": i,
                        "device": dev,
                        "name": _friendly_label_for_device(dev, friendly_map, i),
                        "rect": (int(rect.x), int(rect.y), int(rect.w), int(rect.h)),
                    })
                if screens:
                    return screens
        except Exception:
            pass

    return _enumerate_win32_screens(friendly_map)


def _format_qt_screens(app) -> list[str]:
    screens = ["all"]
    for i, screen in enumerate(app.screens()):
        geo = screen.geometry()
        dpr = screen.devicePixelRatio()
        name = screen.name().replace("\\\\.\\", "")
        pw = int(round(geo.width() * dpr))
        ph = int(round(geo.height() * dpr))
        screens.append(f"{i}: {name} ({pw}x{ph})")
    return screens


def _parse_region_rect(
    region: tuple[int, int, int, int] | list[int] | dict | None,
) -> tuple[int, int, int, int] | None:
    if isinstance(region, dict):
        try:
            rx = int(region.get("x", 0))
            ry = int(region.get("y", 0))
            rw = int(region.get("width", region.get("w", 0)))
            rh = int(region.get("height", region.get("h", 0)))
            if rw > 0 and rh > 0:
                return (rx, ry, rw, rh)
        except (TypeError, ValueError):
            return None
        return None
    if isinstance(region, (tuple, list)) and len(region) == 4:
        try:
            rx, ry, rw, rh = (int(v) for v in region)
            if rw > 0 and rh > 0:
                return (rx, ry, rw, rh)
        except (TypeError, ValueError):
            return None
    return None


_logger_placeholder = None  # keep module stdlib-only

INSPECTION_MODES: tuple[tuple[str, int, str], ...] = (
    ("oklch", 0, "OKLCh (感知均匀)"),
    ("luma", 1, "Luma (BT.709 标准)"),
    ("posterize_3", 2, "3 阶明度分层"),
    ("posterize_5", 3, "5 阶明度分层"),
    ("posterize_7", 4, "7 阶明度分层"),
    ("chroma_heatmap", 5, "饱和度热力图 (Chroma)"),
    ("cvd_protan", 6, "色盲模拟 · 红色盲 (Protan)"),
    ("cvd_deutan", 7, "色盲模拟 · 绿色盲 (Deutan)"),
    ("cvd_tritan", 8, "色盲模拟 · 蓝色盲 (Tritan)"),
    ("mirror_h", 9, "实时水平镜像"),
)
INSPECTION_MODE_CODES: dict[str, int] = {key: code for key, code, _ in INSPECTION_MODES}
VALID_INSPECTION_MODES: tuple[str, ...] = tuple(key for key, _, _ in INSPECTION_MODES)

INSPECTION_MODE_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("明度灰度", (
        ("oklch", "OKLCh 灰度"),
        ("luma", "Luma 灰度"),
        ("posterize_3", "3 阶明度"),
        ("posterize_5", "5 阶明度"),
        ("posterize_7", "7 阶明度"),
    )),
    ("色彩检视", (
        ("chroma_heatmap", "饱和度热力图"),
        ("cvd_protan", "红色盲"),
        ("cvd_deutan", "绿色盲"),
        ("cvd_tritan", "蓝色盲"),
    )),
    ("构图检视", (
        ("mirror_h", "水平镜像"),
    )),
)
INSPECTION_MODE_SHORT_LABELS: dict[str, str] = {
    key: short for _, items in INSPECTION_MODE_GROUPS for key, short in items
}

DCOMP_PRESENT_MODES: tuple[tuple[str, int, str], ...] = (
    ("gdi", 0, "标准分层 (GDI 兼容，默认)"),
    ("swapchain", 1, "显存直通 (DirectComposition SwapChain)"),
)
DCOMP_PRESENT_MODE_CODES: dict[str, int] = {key: code for key, code, _ in DCOMP_PRESENT_MODES}
VALID_DCOMP_PRESENT_MODES: tuple[str, ...] = tuple(key for key, _, _ in DCOMP_PRESENT_MODES)

_DCOMP_ERROR_MESSAGES: dict[int, str] = {
    1: "当前系统不支持 WDA_EXCLUDEFROMCAPTURE 窗口防自捕获（需 Windows 10 2004+），已拒绝显示以免死循环，请切换至「系统 Luma (Mag)」",
    2: "DComp 屏幕捕获失败（可能是 HDR 屏幕、远程桌面或图形驱动限制）",
    3: "DComp 渲染设备初始化失败",
    4: "DComp 画面呈现失败（可尝试切换 DComp 呈现方式或使用 Mag 后端）",
    5: "DComp 后端响应超时（可能是多显示器驱动阻塞或全屏独占冲突），已自动停止以避免界面卡死，可切换「系统 Luma (Mag)」或在设置中指定单个目标屏幕",
}
_NON_RETRYABLE_DCOMP_ERRORS: frozenset[int] = frozenset({1, 5})


def prewarm_device():
    """Initialize only the DLL's mutex-protected D3D resources, never a Qt widget."""
    path = DCompGrayscaleController._find_dll()
    if path:
        from core import perf_trace
        try:
            dll = ctypes.CDLL(path)
            dll.dcomp_filter_init.restype = ctypes.c_bool
            if perf_trace.ENABLED:
                start = perf_trace.now()
            dll.dcomp_filter_init()
            if perf_trace.ENABLED:
                perf_trace.mark('dcomp_init', start)
        except (AttributeError, OSError):
            # The controller checks availability and falls back on first use.
            return


class DCompGrayscaleController:
    """基于 DirectComposition 显存直通的零延迟 OKLCh 灰度滤镜控制器."""

    _dll_clients: weakref.WeakSet[DCompGrayscaleController] = weakref.WeakSet()
    _active_owner: weakref.ref[DCompGrayscaleController] | None = None
    _ACTIVATION_HEALTH_WAIT_S = 0.55
    _STATIC_TIMEOUT_MIN_WAIT_S = 0.15

    def __init__(self, mode: str = "oklch"):
        self._dll = None
        self._dll_path = self._find_dll()
        self._mode = mode if mode in INSPECTION_MODE_CODES else "oklch"
        self._present_mode = "gdi"
        self._target = "all"
        self._target_index = -1
        self._region: tuple[int, int, int, int] | None = None
        self._regions: list[tuple[int, int, int, int]] = []
        self._session_claimed = False
        self.last_error = ""

        if self._dll_path:
            try:
                self._load_dll(self._dll_path)
                DCompGrayscaleController._dll_clients.add(self)
            except Exception as exc:
                self.last_error = f"DComp DLL 加载失败: {exc}"
        else:
            self.last_error = "未找到 dcomp_filter.dll"

    @staticmethod
    def _find_dll() -> str | None:
        if getattr(sys, "frozen", False):
            base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        else:
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        candidates = [
            Path(base) / "native_dcomp" / "dcomp_filter.dll",
            Path(base) / "native_dcomp" / "target" / "release" / "dcomp_filter.dll",
            Path(base) / "dcomp_filter.dll",
        ]
        for p in candidates:
            if p.exists():
                return str(p.resolve())
        return None

    def _load_dll(self, path: str) -> None:
        dll = ctypes.CDLL(path)

        # 声明导出函数签名
        dll.dcomp_filter_init.argtypes = []
        dll.dcomp_filter_init.restype = ctypes.c_bool

        dll.dcomp_filter_set_active.argtypes = [ctypes.c_bool]
        dll.dcomp_filter_set_active.restype = ctypes.c_bool

        dll.dcomp_filter_set_mode.argtypes = [ctypes.c_int]
        dll.dcomp_filter_set_mode.restype = None

        dll.dcomp_filter_set_target.argtypes = [ctypes.c_int]
        dll.dcomp_filter_set_target.restype = ctypes.c_bool

        dll.dcomp_filter_is_active.argtypes = []
        dll.dcomp_filter_is_active.restype = ctypes.c_bool

        dll.dcomp_filter_is_healthy.argtypes = []
        dll.dcomp_filter_is_healthy.restype = ctypes.c_bool

        dll.dcomp_filter_cleanup.argtypes = []
        dll.dcomp_filter_cleanup.restype = None

        if hasattr(dll, "dcomp_filter_raise_overlays"):
            dll.dcomp_filter_raise_overlays.argtypes = []
            dll.dcomp_filter_raise_overlays.restype = None

        if hasattr(dll, "dcomp_filter_get_stats"):
            dll.dcomp_filter_get_stats.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
            dll.dcomp_filter_get_stats.restype = None

        if hasattr(dll, "dcomp_filter_get_mode_count"):
            dll.dcomp_filter_get_mode_count.argtypes = []
            dll.dcomp_filter_get_mode_count.restype = ctypes.c_int

        if hasattr(dll, "dcomp_filter_set_present_mode"):
            dll.dcomp_filter_set_present_mode.argtypes = [ctypes.c_int]
            dll.dcomp_filter_set_present_mode.restype = ctypes.c_bool

        if hasattr(dll, "dcomp_filter_get_present_mode"):
            dll.dcomp_filter_get_present_mode.argtypes = []
            dll.dcomp_filter_get_present_mode.restype = ctypes.c_int

        if hasattr(dll, "dcomp_filter_get_last_error"):
            dll.dcomp_filter_get_last_error.argtypes = []
            dll.dcomp_filter_get_last_error.restype = ctypes.c_uint32

        if hasattr(dll, "dcomp_filter_set_region"):
            dll.dcomp_filter_set_region.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
            ]
            dll.dcomp_filter_set_region.restype = ctypes.c_bool

        if hasattr(dll, "dcomp_filter_set_regions"):
            dll.dcomp_filter_set_regions.argtypes = [
                ctypes.POINTER(_RegionRect),
                ctypes.c_int,
            ]
            dll.dcomp_filter_set_regions.restype = ctypes.c_bool

        _configure_screen_query_exports(dll)

        self._dll = dll

    def _is_owned_by_other(self) -> bool:
        """Return True when another live controller instance actively owns the shared DLL."""
        owner_ref = DCompGrayscaleController._active_owner
        owner = owner_ref() if owner_ref is not None else None
        if owner is None or owner is self:
            return False
        if not getattr(owner, "_session_claimed", False) or owner._dll is None:
            return False
        if hasattr(owner._dll, "dcomp_filter_is_active"):
            try:
                if not bool(owner._dll.dcomp_filter_is_active()):
                    owner._session_claimed = False
                    DCompGrayscaleController._active_owner = None
                    return False
            except Exception:
                pass
        return True

    @property
    def is_available(self) -> bool:
        return self._dll is not None

    @property
    def is_active(self) -> bool:
        if not self._dll:
            return False
        try:
            active = bool(self._dll.dcomp_filter_is_active())
        except Exception:
            return False
        if not active:
            if getattr(self, "_session_claimed", False):
                self._session_claimed = False
                owner_ref = DCompGrayscaleController._active_owner
                if owner_ref is not None and owner_ref() is self:
                    DCompGrayscaleController._active_owner = None
            return False
        return not self._is_owned_by_other()

    @property
    def is_healthy(self) -> bool:
        if not self._dll:
            return False
        try:
            return bool(self._dll.dcomp_filter_is_healthy())
        except Exception:
            return False

    def raise_overlays(self) -> None:
        """Request a Z-order update on the renderer that owns the windows."""
        request = getattr(self._dll, "dcomp_filter_raise_overlays", None)
        if self._session_claimed and request is not None:
            request()

    def prepare(self) -> None:
        """后台预热：初始化 D3D11 和 DirectComposition 设备与着色器."""
        if not self._dll:
            return
        try:
            from core import perf_trace
            if perf_trace.ENABLED:
                start = perf_trace.now()
            ok = self._dll.dcomp_filter_init()
            if perf_trace.ENABLED:
                perf_trace.mark('dcomp_init', start)
            if not ok:
                self.last_error = "DComp 渲染设备初始化失败"
        except Exception as exc:
            self.last_error = f"DComp 预热异常: {exc}"

    def supported_mode_count(self) -> int:
        """Return the number of filter modes supported by the loaded DLL."""
        getter = getattr(self._dll, "dcomp_filter_get_mode_count", None)
        if getter is not None:
            try:
                count = int(getter())
                if count > 0:
                    return count
            except Exception:
                pass
        return 2

    @property
    def present_mode(self) -> str:
        return self._present_mode

    def _sync_present_mode(self) -> None:
        setter = getattr(self._dll, "dcomp_filter_set_present_mode", None)
        if setter is not None:
            setter(DCOMP_PRESENT_MODE_CODES.get(self._present_mode, 0))

    def set_present_mode(self, mode: str) -> None:
        if mode not in DCOMP_PRESENT_MODE_CODES:
            raise ValueError(f"DComp 后端不支持呈现方式: {mode!r}")
        self._present_mode = mode
        if not self._dll or self._is_owned_by_other():
            return
        try:
            self._sync_present_mode()
        except Exception as exc:
            self.last_error = f"设置 DComp 呈现方式失败: {exc}"

    def get_last_error_code(self) -> int:
        getter = getattr(self._dll, "dcomp_filter_get_last_error", None)
        if getter is None or not self._dll:
            return 0
        try:
            return int(getter())
        except Exception:
            return 0

    def status_lite(self) -> dict:
        return {
            "available": self.is_available,
            "active": self.is_active,
            "healthy": self.is_healthy,
            "mode": self._mode,
            "presentMode": self._present_mode,
            "target": self._target,
            "errorCode": self.get_last_error_code(),
            "lastError": self.last_error,
            "stats": self.get_stats(),
        }

    def set_mode(self, mode: str) -> None:
        if mode not in INSPECTION_MODE_CODES:
            raise ValueError(f"DComp 后端不支持模式: {mode!r}")
        self._mode = mode
        if not self._dll or self._is_owned_by_other():
            return
        try:
            mode_code = INSPECTION_MODE_CODES[mode]
            self._dll.dcomp_filter_set_mode(mode_code)
        except Exception as exc:
            self.last_error = f"设置滤镜模式失败: {exc}"

    def set_target(self, target: str | int) -> None:
        target_str = str(target or "all").strip()
        if target_str != "all" and ":" in target_str:
            target_str = target_str.split(":", 1)[0].strip()
        self._target = target_str

        idx = -1
        if target_str != "all":
            try:
                idx = int(target_str)
            except ValueError:
                idx = -1
        self._target_index = idx

        if not self._dll or self._is_owned_by_other():
            return
        try:
            self._dll.dcomp_filter_set_target(idx)
        except Exception as exc:
            self.last_error = f"切换目标屏幕失败: {exc}"

    @property
    def target(self) -> str:
        return self._target

    @property
    def region(self) -> tuple[int, int, int, int] | None:
        regions = getattr(self, "_regions", None)
        if regions:
            return regions[0]
        return self._region

    @property
    def regions(self) -> list[tuple[int, int, int, int]]:
        regions = getattr(self, "_regions", None)
        if regions is not None:
            return list(regions)
        return [self._region] if self._region is not None else []

    def set_region(self, region: tuple[int, int, int, int] | list | dict | None) -> bool:
        """设置灰度窗口区域 (x, y, width, height) 或区域列表，传 None 恢复最大化铺满."""
        if isinstance(region, list) and (len(region) != 4 or any(isinstance(v, (dict, list, tuple)) for v in region)):
            return self.set_regions(region)
        parsed = _parse_region_rect(region)
        self._regions = [parsed] if parsed is not None else []
        self._region = parsed
        return self._sync_region()

    def set_regions(self, regions: list | tuple | None) -> bool:
        """设置多个灰度窗口区域，传空列表或 None 恢复最大化铺满."""
        parsed_list: list[tuple[int, int, int, int]] = []
        if regions:
            single = _parse_region_rect(regions)
            if single is not None and not (
                isinstance(regions, (list, tuple))
                and any(isinstance(item, (dict, list, tuple)) for item in regions)
            ):
                parsed_list = [single]
            elif isinstance(regions, (list, tuple)):
                for item in regions:
                    if isinstance(item, dict) and item.get("enabled") is False:
                        continue
                    rect = _parse_region_rect(item)
                    if rect is not None:
                        parsed_list.append(rect)
        self._regions = parsed_list
        self._region = parsed_list[0] if parsed_list else None
        return self._sync_region()

    def clear_region(self) -> bool:
        """清除自定义区域，恢复默认最大化无边框窗口."""
        return self.set_regions([])

    def clear_regions(self) -> bool:
        """清除所有自定义区域，恢复默认最大化无边框窗口."""
        return self.set_regions([])

    def _sync_region(self, *, force: bool = False) -> bool:
        if not self._dll:
            return False
        if not force and self._is_owned_by_other():
            return True
        regions = self.regions
        try:
            if len(regions) > 1 and hasattr(self._dll, "dcomp_filter_set_regions"):
                arr = (_RegionRect * len(regions))(
                    *(_RegionRect(rx, ry, rw, rh) for rx, ry, rw, rh in regions)
                )
                return bool(self._dll.dcomp_filter_set_regions(arr, len(regions)))
            if hasattr(self._dll, "dcomp_filter_set_region"):
                if regions:
                    rx, ry, rw, rh = regions[0]
                    return bool(self._dll.dcomp_filter_set_region(rx, ry, rw, rh))
                return bool(self._dll.dcomp_filter_set_region(0, 0, 0, 0))
            return False
        except Exception as exc:
            self.last_error = f"设置灰度区域失败: {exc}"
            return False

    def _apply_dll_params(self) -> None:
        """Push this controller's mode, present mode, target, and region to the DLL."""
        if not self._dll:
            return
        mode_code = INSPECTION_MODE_CODES.get(self._mode, 0)
        self._dll.dcomp_filter_set_mode(mode_code)
        self._sync_present_mode()
        self._dll.dcomp_filter_set_target(self._target_index)
        self._sync_region(force=True)

    @staticmethod
    def available_screens() -> list[str]:
        try:
            from PyQt6.QtGui import QGuiApplication
            app = QGuiApplication.instance()
            # Honor synthetic QGuiApplication subclasses injected in unit tests.
            if (
                app is not None
                and isinstance(app, QGuiApplication)
                and not type(app).__module__.startswith("PyQt6.")
            ):
                return _format_qt_screens(app)
        except Exception:
            app = None

        native_screens = enumerate_native_screens()
        if native_screens:
            return ["all"] + [
                f"{s['index']}: {s['name']} ({s['rect'][2]}x{s['rect'][3]})"
                for s in native_screens
            ]

        try:
            from PyQt6.QtGui import QGuiApplication
            app = QGuiApplication.instance()
            if isinstance(app, QGuiApplication):
                return _format_qt_screens(app)
        except Exception:
            pass
        return ["all"]

    def set_active(self, active: bool, mode: str | None = None) -> bool:
        if mode is not None:
            self.set_mode(mode)

        if not self._dll:
            self.last_error = "DComp 后端不可用"
            return False

        try:
            if active:
                prev_ref = DCompGrayscaleController._active_owner
                prev_owner = prev_ref() if prev_ref is not None else None
                prev_owner_live = False
                if (
                    prev_owner is not None
                    and prev_owner is not self
                    and getattr(prev_owner, "_session_claimed", False)
                    and prev_owner._dll is not None
                ):
                    try:
                        prev_owner_live = bool(prev_owner._dll.dcomp_filter_is_active())
                    except Exception:
                        prev_owner_live = False

                def _rollback_failed_activation() -> None:
                    if prev_owner_live and prev_owner is not None:
                        try:
                            prev_owner._apply_dll_params()
                        except Exception:
                            pass
                    else:
                        self._release_ownership()

                # Only allow destructive cleanup/re-init recovery when no other
                # controller currently owns a live shared-DLL session.
                can_recover = (
                    not prev_owner_live
                    and hasattr(self._dll, "dcomp_filter_cleanup")
                    and hasattr(self._dll, "dcomp_filter_init")
                )
                import time

                for attempt in range(2 if can_recover else 1):
                    if attempt > 0:
                        # One-shot post-hibernation / TDR recovery: an idle session
                        # created before sleep can hold a stale D3D11/DXGI device
                        # whose first wake fails health check. Tear down and re-init
                        # cleanly once before declaring DComp broken and falling back
                        # to Mag.
                        try:
                            self._dll.dcomp_filter_cleanup()
                        except Exception:
                            pass
                        if not bool(self._dll.dcomp_filter_init()):
                            _rollback_failed_activation()
                            self.last_error = "DComp 渲染设备恢复初始化失败"
                            return False

                    self._apply_dll_params()

                    initial_stats = self.get_stats()
                    initial_presents = initial_stats.get("present_frames", 0)
                    initial_present_errors = initial_stats.get("present_errors", 0)
                    initial_timeouts = initial_stats.get("capture_timeouts", 0)
                    initial_captures = initial_stats.get("capture_frames", 0)

                    ok = bool(self._dll.dcomp_filter_set_active(True))
                    if not ok:
                        err_code = self.get_last_error_code()
                        if attempt == 0 and can_recover and err_code not in _NON_RETRYABLE_DCOMP_ERRORS:
                            continue
                        _rollback_failed_activation()
                        self.last_error = _DCOMP_ERROR_MESSAGES.get(
                            err_code, "激活 DComp 灰度滤镜失败"
                        )
                        return False
                    self._apply_dll_params()

                    # 快速验证后台抓取与呈现是否健康：避免静态超时或呈现失败被误判为成功
                    t0 = time.monotonic()
                    unhealthy_early = False
                    while time.monotonic() - t0 < self._ACTIVATION_HEALTH_WAIT_S:
                        if not self.is_healthy:
                            unhealthy_early = True
                            break
                        stats = self.get_stats()
                        if stats.get("present_frames", 0) > initial_presents:
                            break
                        if (
                            stats.get("capture_timeouts", 0) > initial_timeouts
                            and stats.get("present_errors", 0) == initial_present_errors
                            and stats.get("capture_frames", 0) == initial_captures
                            and time.monotonic() - t0 >= self._STATIC_TIMEOUT_MIN_WAIT_S
                        ):
                            break
                        time.sleep(0.015)

                    post_stats = self.get_stats()
                    present_failed = (
                        post_stats.get("present_frames", 0) <= initial_presents
                        and post_stats.get("present_errors", 0) > initial_present_errors
                    )
                    dll_inactive = (
                        hasattr(self._dll, "dcomp_filter_is_active")
                        and not bool(self._dll.dcomp_filter_is_active())
                    )

                    if unhealthy_early or not self.is_healthy or present_failed or dll_inactive:
                        err_code = self.get_last_error_code()
                        if attempt == 0 and can_recover and err_code not in _NON_RETRYABLE_DCOMP_ERRORS:
                            try:
                                self._dll.dcomp_filter_set_active(False)
                            except Exception:
                                pass
                            continue
                        if err_code in _DCOMP_ERROR_MESSAGES:
                            self.last_error = _DCOMP_ERROR_MESSAGES[err_code]
                        elif present_failed:
                            self.last_error = _DCOMP_ERROR_MESSAGES[4]
                        else:
                            self.last_error = (
                                "DComp 屏幕捕获失败（可能是 HDR 屏幕或图形驱动限制）"
                                if unhealthy_early
                                else "DComp 屏幕捕获异常，已停止滤镜"
                            )
                        if prev_owner_live and not dll_inactive:
                            _rollback_failed_activation()
                        else:
                            self._release_ownership()
                            try:
                                self._dll.dcomp_filter_set_active(False)
                            except Exception:
                                pass
                        return False

                    # Activation succeeded and passed health verification — only
                    # now transfer shared-DLL ownership from the previous owner.
                    if prev_owner is not None and prev_owner is not self:
                        prev_owner._session_claimed = False
                    self._session_claimed = True
                    DCompGrayscaleController._active_owner = weakref.ref(self)
                    return True
            else:
                if self._is_owned_by_other():
                    self._session_claimed = False
                    return True
                self._release_ownership()
                self._dll.dcomp_filter_set_active(False)
                return True
        except Exception as exc:
            self._release_ownership()
            self.last_error = f"控制 DComp 灰度失败: {exc}"
            return False

    def _release_ownership(self) -> None:
        self._session_claimed = False
        owner_ref = DCompGrayscaleController._active_owner
        if owner_ref is not None and owner_ref() is self:
            DCompGrayscaleController._active_owner = None

    def toggle(self) -> bool:
        return self.set_active(not self.is_active, self._mode)

    def stop(self) -> None:
        self.set_active(False)

    def close(self) -> None:
        self.stop()
        DCompGrayscaleController._dll_clients.discard(self)
        if self._dll:
            if not DCompGrayscaleController._dll_clients:
                try:
                    self._dll.dcomp_filter_cleanup()
                except Exception:
                    pass
            self._dll = None

    def get_stats(self) -> dict[str, int]:
        """获取底层实时渲染与捕获帧数统计."""
        if not self._dll or not hasattr(self._dll, "dcomp_filter_get_stats"):
            return {
                "capture_frames": 0,
                "capture_timeouts": 0,
                "capture_with_tex": 0,
                "capture_no_tex": 0,
                "present_frames": 0,
                "present_errors": 0,
            }
        buf = (ctypes.c_uint64 * 6)()
        self._dll.dcomp_filter_get_stats(buf)
        return {
            "capture_frames": buf[0],
            "capture_timeouts": buf[1],
            "capture_with_tex": buf[2],
            "capture_no_tex": buf[3],
            "present_frames": buf[4],
            "present_errors": buf[5],
        }
