from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import atexit
import json
import threading
from copy import deepcopy
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Callable

from core import perf_trace as _perf
from core.color_groups import (
    DEFAULT_COLS as COLOR_GROUPS_DEFAULT_COLS,
    DEFAULT_ROWS as COLOR_GROUPS_DEFAULT_ROWS,
    DEFAULT_STYLE as COLOR_GROUPS_DEFAULT_STYLE,
    COLOR_GROUPS_FILENAME,
    sanitize_cols as sanitize_color_groups_cols,
    sanitize_rows as sanitize_color_groups_rows,
    sanitize_style as sanitize_color_groups_style,
)
from core.color_modules import (
    BAR_ELEMENTS,
    DEFAULT_SV_LOCK_SPACE,
    PICKER_OPTIONS,
    SLIDER_CHANNELS_KEY,
    SLIDER_SPACES,
    WHEEL_ELEMENTS,
    WHEEL_ORDER,
    clean_bar_elements,
    clean_picker_options,
    clean_slider_channels,
    clean_wheel_elements,
    normalize_lab_visualizer_order,
    normalize_sv_lock_space,
)

from core.logging_utils import get_logger

_logger = get_logger("config")
CFG_NAME = "window-config.json"
HOTKEY_CFG_NAME = "hotkey-config.json"

# Schema version stamped into every saved hotkey/settings config. Bump this
# when the shape of the config changes and register a migration below; old
# configs are migrated forward on load instead of relying on ad-hoc key pops.
CONFIG_SCHEMA_KEY = "schemaVersion"
CONFIG_SCHEMA_VERSION = 10

# Built-in drawing apps that may carry their own appearance override. This is
# deliberately a closed list: per-app appearance is not arbitrary exe matching.
APP_APPEARANCE_IDS: tuple[str, ...] = ("csp", "ps", "sai", "udm", "photocraft")

_VALID_UI_THEMES = frozenset({"auto", "eyedropper", "gray", "white", "black"})
_VALID_SLIDER_STYLES = frozenset({"default", "csp", "sai", "ps"})
_VALID_BORDER_STYLES = frozenset({"auto", "default", "csp", "sai", "ps"})

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

# Envelope marker for the settings backup/restore JSON export.
SETTINGS_EXPORT_FORMAT = "colorink-settings"

# Canonical slider groups, in their default display order. Every place that
# reasons about slider order (main window layout, settings sidebar moves,
# config normalization) must go through this list and the helpers below so
# the default values and tie-breaks can never drift apart.
SLIDER_GROUPS = ["SwatchBar", *SLIDER_SPACES, "History", "Mixer", "ShadingRamp", "MixingPad"]
# Single source of truth for non-slider tool panels and opt-in defaults so
# layout, ownership, theme and workspace code never drift apart.
TOOL_GROUPS = ("SwatchBar", "History", "Mixer", "ShadingRamp", "MixingPad")
DEFAULT_HIDDEN_GROUPS = ("SwatchBar", "ShadingRamp", "MixingPad")


def default_group_visible(group: str) -> bool:
    return group not in DEFAULT_HIDDEN_GROUPS


def get_color_groups_path() -> str:
    """Path to the standalone palette library JSON file."""
    return os.path.join(get_user_data_dir(), COLOR_GROUPS_FILENAME)


def slider_order_key(group: str) -> str:
    """Config key holding a slider group's display order."""
    if group == "SwatchBar":
        return "orderSlidersSwatchBar"
    if group == "History":
        return "orderSlidersHistory"
    if group == "Mixer":
        return "orderSlidersMixer"
    return f"orderSliders{group}"


def get_slider_order(cfg, group: str) -> int:
    """Read a group's order value, falling back to its canonical position.

    The standalone swatch bar defaults to order 0 (above every colour-space
    block) even when an older config predates its order key.
    """
    default = 0 if group == "SwatchBar" else SLIDER_GROUPS.index(group) + 1
    try:
        return int(cfg.get(slider_order_key(group), default))
    except (TypeError, ValueError):
        return default


def sorted_slider_groups(cfg):
    """Return the slider groups ordered by their config order values.

    Ties are broken by the canonical group order, so the result is always a
    strict, stable total order.
    """
    return sorted(SLIDER_GROUPS, key=lambda g: (get_slider_order(cfg, g), SLIDER_GROUPS.index(g)))


def rebase_fields(base, edited, target):
    """Apply additions, replacements and deletions since base, not a stale document."""
    merged = dict(target)
    for key in base.keys() - edited.keys():
        merged.pop(key, None)
    for key, value in edited.items():
        if key not in base or value != base[key]:
            merged[key] = value
    return merged


class ConfigConflictError(OSError):
    """Disk no longer matches the document this client edited."""


_UNREADABLE = object()


def _disk_baseline(path):
    try:
        return _read_if_present(Path(path))
    except OSError:
        return _UNREADABLE


_preimages = ContextVar('settings_preimages', default=None)


def _mutex_name(directory):
    # Bind ownership to the data directory, never to the executable or its
    # single-instance namespace (the development and packaged apps differ).
    import hashlib
    identity = os.path.normcase(os.path.realpath(directory))
    return 'Global\\Colorink.Settings.' + hashlib.sha256(os.fsencode(identity)).hexdigest()


@contextmanager
def _commit_lock(directory):
    """Serialize the pair without materializing files on read-only startup."""
    with ExitStack() as release:
        if os.name == 'nt':
            import pywintypes
            import win32event
            try:
                mutex = win32event.CreateMutex(None, False, _mutex_name(directory))
                release.callback(mutex.Close)
                status = win32event.WaitForSingleObject(mutex, win32event.INFINITE)
            except pywintypes.error as exc:
                raise OSError('Cannot lock settings directory') from exc
            # WAIT_ABANDONED also grants ownership. Never infer a valid disk
            # state from either result: callers validate *after* acquisition.
            if status not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
                raise OSError(f'Cannot lock settings directory ({status})')
            release.callback(win32event.ReleaseMutex, mutex)
        else:
            import fcntl
            fd = os.open(directory, os.O_RDONLY)
            release.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
        expected = {}
        release.callback(_preimages.reset, _preimages.set(expected))
        yield expected


def _check_disk(path, current, baseline):
    try:
        if current is _UNREADABLE or current != baseline:
            raise ValueError
        if current is not None:
            data = json.loads(current.decode('utf-8-sig'))
            version = data.get(CONFIG_SCHEMA_KEY, 0) if isinstance(data, dict) else None
            if isinstance(version, str):
                version = int(version)
            if type(version) is not int or not 0 <= version <= CONFIG_SCHEMA_VERSION:
                raise ValueError
    except (ValueError, RecursionError):
        raise ConfigConflictError(f'Settings conflict: {path} changed or cannot be validated') from None


_write_token = ContextVar('settings_write_token', default=None)


@contextmanager
def write_scope(token):
    previous = _write_token.set(token)
    try:
        yield
    finally:
        _write_token.reset(previous)


class ConfigWriter:
    """One disk owner. Receipts belong to a path and revision, never the queue."""

    def __init__(self):
        self._cv = threading.Condition()
        self._pending = {}
        self._latest = {}
        self._committed = {}
        # Raw bytes are the exact disk identity; the migrated/UI representation
        # is separate so normalizing an old document is not itself a user edit.
        self._disk = {}
        self._saved = {}
        self.restored = False
        self._thread = None
        self.frozen = False
        self._collector = None
        self._startup_path = self._startup_token = None
        self._baseline = self._deferred = self._published = self._translated = None

    @staticmethod
    def _key(path):
        return os.path.normcase(os.path.abspath(path))

    def observe(self, path, raw, document):
        key = self._key(path)
        with self._cv:
            # A later sidebar read must never authorize publishing a stale model.
            if key not in self._latest and self._disk.setdefault(key, raw) == raw:
                if document is not None and key not in self._saved:
                    self._saved[key] = deepcopy(document)

    def observe_startup(self, path, raw, document, window):
        self.observe(path, raw, document)
        self.observe(path.parent / CFG_NAME, window, None)

    def begin_startup(self, path, baseline):
        with self._cv:
            if self.restored or self.frozen or self._collector is not None:
                raise ValueError('Settings closed for handoff')
            if self._startup_path is not None or self._published is not None:
                raise ValueError('Startup transaction already in progress')
            self._startup_path = self._key(path)
            self._baseline = deepcopy(baseline)
            self._deferred = self._translated = None
            self._startup_token = object()
            return self._startup_token

    def rebase(self, target):
        with self._cv:
            if self._deferred is None:
                return target
            return rebase_fields(self._baseline, self._deferred, target)

    def complete_startup(self, result):
        with self._cv:
            path = self._startup_path
            self._startup_path = self._startup_token = None
            if isinstance(result, dict):
                # Until Qt receives the result, callers still edit the original
                # model. Translate those snapshots, including an exit before Qt.
                self._published = path, deepcopy(result)
            if self._deferred is not None:
                if self._published is None or self.rebase(result) != self._translated:
                    with write_scope(self._collector):
                        self.submit(path, self._deferred)
            elif isinstance(result, Exception):
                # Never expose or retry a rejected speculative document. Keep
                # the last accepted model as the data for explicit recovery.
                failed = self._latest.get(path)
                if failed and failed[3] is not None:
                    self._latest[path] = failed[0], self._baseline, None, failed[3]
            self._deferred = None
            self._cv.notify_all()

    def acknowledge(self):
        with self._cv:
            self._published = self._baseline = self._translated = None

    def submit(self, path, document, *, checked=False):
        key = self._key(path)
        snapshot = deepcopy(document)
        with self._cv:
            token = _write_token.get()
            finishing = (checked and key == self._startup_path and token is not None
                         and token is self._startup_token)
            if self.restored:
                raise RuntimeError('Backup restored; restart Colorink before saving changes')
            if self.frozen or (self._collector is not None and token is not self._collector and not finishing):
                raise RuntimeError('Settings closed for handoff')
            if key == self._startup_path and not checked:
                self._deferred = snapshot
                return
            if self._published and key == self._published[0] and not checked:
                snapshot = rebase_fields(self._baseline, snapshot, self._published[1])
                self._translated = snapshot
            # Checked revisions are immutable queue boundaries. Only an
            # outstanding asynchronous tail may be superseded.
            previous = self._latest.get(key)
            version = previous[0] + 1 if previous else 1
            if previous and not previous[2]:
                self._pending.pop((key, previous[0]), None)
            receipt = Future() if checked else None
            self._latest[key] = version, snapshot, receipt, None
            self._pending[key, version] = path, snapshot, receipt
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name='ConfigWriter', daemon=True)
                self._thread.start()
            self._cv.notify_all()
        if receipt:
            receipt.result()
            with self._cv:
                if key == self._startup_path:
                    self._translated = snapshot
        return version

    def _commit(self, key, path, snapshot):
        # Only the single writer enters here. A clean exit need not even open
        # the lock file. A startup transaction must still validate before Run.
        unchanged = self._saved.get(key) == snapshot
        if unchanged and key != self._startup_path:
            return
        with _commit_lock(Path(path).parent) as expected:
            current = _disk_baseline(path)
            _check_disk(path, current, self._disk.setdefault(key, current))
            if unchanged:
                return
            data = snapshot
            if Path(path).name == CFG_NAME and current is not None:
                # Geometry is a projection, not authority to drop extension keys.
                data = {**json.loads(current.decode('utf-8-sig')), **snapshot}
            expected[Path(path)] = current
            _atomic_write_json(path, data)
            self._disk[key] = expected[Path(path)]
            self._saved[key] = snapshot

    def _run(self):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._pending)
                key, version = next(iter(self._pending))
                path, snapshot, receipt = self._pending.pop((key, version))
            try:
                self._commit(key, path, snapshot)
            except Exception as exc:
                error = exc
                _logger.error('Failed to persist %s revision %s: %s', path, version, exc)
            else:
                error = None
            with self._cv:
                if error is None:
                    self._committed[key] = version
                if self._latest[key][0] == version:
                    self._latest[key] = version, snapshot if error else None, None, error
                if receipt:
                    if error:
                        receipt.set_exception(error)
                    else:
                        receipt.set_result(version)
                self._cv.notify_all()

    def pending(self, path):
        key = self._key(path)
        with self._cv:
            if key == self._startup_path and self._deferred is not None:
                return deepcopy(self._deferred)
            if key in self._latest:
                return deepcopy(self._latest[key][1])

    def retry(self, path):
        with self._cv:
            state = self._latest.get(self._key(path))
            if state and state[3] is not None:
                self.submit(path, state[1])

    def flush(self, path=None, *, exiting=False):
        key = self._key(path) if path is not None else None
        with self._cv:
            if exiting:
                self._cv.wait_for(lambda: self._startup_path is None)
            def settled():
                return all(self._committed.get(k) == v or error is not None
                           for k, (v, _, _, error) in self._latest.items() if key is None or k == key)
            self._cv.wait_for(settled)
            for k, (_, _, _, error) in self._latest.items():
                if (key is None or k == key) and error is not None:
                    raise error


_writer = None
_startup_read = None


def backup_owns_disk():
    return _writer is not None and _writer.restored


def queued_writes_enabled():
    return _writer is not None


def start_config_writer():
    """Enable queued persistence for the app lifetime (not standalone file tools)."""
    global _writer, _startup_read
    if _writer is None:
        _writer = ConfigWriter()
        if _startup_read is not None:
            _writer.observe_startup(*_startup_read)
            _startup_read = None
        atexit.register(flush_pending_writes)


def rollback_settings(path, raw):
    """A failed startup transaction may undo only its own commit."""
    with _commit_lock(path.parent) as expected:
        if _writer is not None:
            key = _writer._key(path)
            _check_disk(path, _disk_baseline(path), _writer._disk[key])
            expected[path] = _writer._disk[key]
        if raw is None:
            path.unlink(missing_ok=True)
        else:
            _atomic_write_bytes(path, raw)
        if _writer is not None:
            _writer._disk[key] = raw
            _writer._saved[key] = merge_imported_config(json.loads(raw) if raw else {})


def retry_settings():
    """An explicit user retry may recover the last rejected settings write."""
    if _writer is not None:
        _writer.retry(os.path.join(get_user_data_dir(), HOTKEY_CFG_NAME))


def begin_startup_edit(baseline=None):
    if _writer is not None:
        path = os.path.join(get_user_data_dir(), HOTKEY_CFG_NAME)
        return _writer.begin_startup(path, load_hotkey_config() if baseline is None else baseline)


def startup_document(target):
    return _writer.rebase(target) if _writer is not None else target


def confirm_startup_document(merged):
    """Consume the exact disk outcome. A second save must not hide a failure."""
    if _writer is None or _writer._published is None:
        return
    path = _writer._published[0]
    _writer.flush(path)
    # A GUI-only edit (e.g. a live slider preview) may not have been queued.
    if merged != _writer._translated:
        save_hotkey_config_checked(merged)


def complete_startup_edit(result):
    if _writer is not None:
        _writer.complete_startup(result)


def acknowledge_startup_edit():
    if _writer is not None:
        _writer.acknowledge()


def begin_handoff():
    """Admit only the GUI collector and completion of the existing transaction."""
    if _writer is not None:
        with _writer._cv:
            if _writer._collector is not None:
                raise RuntimeError('Exit already in progress')
            _writer._collector = object()
            return _writer._collector


def finish_writes():
    """Close admission atomically with the all-path barrier, not after launch."""
    if _writer is not None:
        with _writer._cv:
            _writer._cv.wait_for(lambda: _writer._startup_path is None)
            _writer.frozen = True
            _writer.flush()


def resume_writes():
    if _writer is not None:
        with _writer._cv:
            _writer.frozen = False
            _writer._collector = None


def flush_pending_writes():
    if _writer is not None:
        try:
            _writer.flush(exiting=True)
        except Exception:
            _logger.exception('Pending settings could not be saved')
            return False
    return True


def _save(path, cfg, *, checked=False):
    if _writer is None:
        _atomic_write_json(path, cfg)
    else:
        _writer.submit(path, cfg, checked=checked)


def get_user_data_dir():
    appdata = os.getenv("APPDATA") or os.path.expanduser("~")
    path = os.path.join(appdata, "Colorink")
    os.makedirs(path, exist_ok=True)
    return path

def _atomic_write_json(path, data):
    """Write JSON atomically (tmp + os.replace): a crash mid-write must not
    truncate the config and silently wipe all user settings on next load."""
    _atomic_write_bytes(Path(path), json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    if _perf.ENABLED:
        started = _perf.now()
    tmp = NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False)
    try:
        with tmp:
            tmp.write(data)
            tmp.flush()
            if _perf.ENABLED:
                sync = _perf.now()
            os.fsync(tmp.fileno())
            if _perf.ENABLED:
                _perf.mark('fsync', sync)
        # Even a non-cooperating editor may have replaced the target while
        # we were serializing or syncing. Recheck at the point of publication.
        expected = _preimages.get()
        if expected is not None and path in expected and _disk_baseline(path) != expected[path]:
            raise ConfigConflictError(f'Settings conflict: {path} changed during commit')
        os.replace(tmp.name, path)
        if expected is not None and path in expected:
            expected[path] = data
    finally:
        Path(tmp.name).unlink(missing_ok=True)
        if _perf.ENABLED:
            _perf.mark('atomic_write', started, file=path.name)


def _backup_corrupt_file(path: str) -> None:
    """Copy an unreadable/corrupt config file aside before falling back."""
    try:
        if not os.path.isfile(path):
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = f"{path}.corrupt-{stamp}.bak"
        suffix = 1
        while os.path.exists(backup):
            backup = f"{path}.corrupt-{stamp}-{suffix}.bak"
            suffix += 1
        shutil.copy2(path, backup)
    except OSError:
        pass


def load_window_config():
    path = os.path.join(get_user_data_dir(), CFG_NAME)
    if _writer is not None and (pending := _writer.pending(path)) is not None:
        return pending
    # The main window is constructed after the strict startup read. Use the
    # same pair until the first local commit, not half of a concurrent restore.
    if _writer is not None and (key := _writer._key(path)) in _writer._disk:
        raw = _writer._disk[key]
    else:
        raw = _disk_baseline(path)
    try:
        if raw is _UNREADABLE:
            raise OSError('Unreadable window settings')
        loaded = {} if raw is None else json.loads(raw.decode('utf-8-sig'))
        if not isinstance(loaded, dict):
            raise ValueError('Expected a JSON object')
    except (OSError, ValueError, RecursionError) as exc:
        _backup_corrupt_file(path)
        _logger.warning('Failed to load %s (%s); falling back to empty dict', CFG_NAME, exc)
        loaded = {}
    if _writer is not None:
        _writer.observe(path, raw, loaded)
    return loaded


def save_window_config(cfg):
    path = os.path.join(get_user_data_dir(), CFG_NAME)
    try:
        _save(path, cfg)
    except Exception as exc:
        _logger.warning("Failed to save %s: %s", CFG_NAME, exc)


_HOTKEY_DEFAULTS_VERSION = 2
DEFAULT_HOTKEYS = {
    "pickKey": "Ctrl+Shift+1",
    "followMouseKey": "Ctrl+Shift+2",
    "hideWindowKey": "Ctrl+Shift+3",
    "toggleTitleBarKey": "Ctrl+Shift+4",
    "grayscaleFilterKey": "Ctrl+Shift+5",
    "regionGrayscaleKey": "Ctrl+Shift+6",
    "inspectionQuickPickerKey": "",
    "toggleLabGlobalKey": "Ctrl+Shift+7",
    "toggleLabKey": "Space",          # 悬停时切换标签页
    "toggleLabLocalKey": "",          # 翻转悬停分组
    "popupMainWindowKey": "",         # 主窗口笔尖弹出
    "toggleWheelTabGlobalKey": "",
    "toggleSliderTabGlobalKey": "",
    "colorUndoKey": "",
    "colorRedoKey": "",
}

_PREVIOUS_GLOBAL_HOTKEYS = {
    "pickKey": "Ctrl+Alt+Q",
    "followMouseKey": "Ctrl+Alt+J",
    "hideWindowKey": "Ctrl+Alt+Y",
    "toggleTitleBarKey": "Ctrl+Alt+K",
    "grayscaleFilterKey": "Ctrl+Alt+D",
    "regionGrayscaleKey": "Ctrl+Alt+G",
    "toggleLabGlobalKey": "Ctrl+Alt+L",
}


def default_hotkey_config():
    """Return a fresh copy of the default hotkey/settings config."""
    return {
        **DEFAULT_HOTKEYS,
        "hotkeyDefaultsVersion": _HOTKEY_DEFAULTS_VERSION,
        "popupBlockOutsideClick": False,   # 弹回时拦截面板外的整次点击或落笔
        "floatingWindowHotkeys": {},      # 各独立浮窗的跟随设置与独立快捷键: {panel_id: {...}}
        "showLabToggleButton": True,      # 主取色区未分组时的色轮/LAB 切换按钮
        "showLabShapeButton": True,       # 显示/隐藏 LAB 视图形状切换按钮
        "showLabHarmonyButton": True,     # 显示/隐藏 LAB 调和模式按钮
        "showSvLockButton": True,         # 显示/隐藏太阳锁按钮
        "showColorCompare": True,         # 显示/隐藏调色时的上一色对比月牙
        "svLockEnabled": False,           # 太阳锁开关状态
        "svLockSpace": DEFAULT_SV_LOCK_SPACE,  # OKLCh / CIELAB
        "oklchChromaClipGamut": True,     # OKLCh 色度滑块裁剪超色域不可选区
        "oklchFixedChromaScale": False,   # OKLCh 色图 X 轴按实际色度比例显示
        "showLabCheckerboard": True,      # 显示/隐藏 LAB 视图灰白网格背景
        # 正交的取色器显隐开关：主窗口色轮 / LAB 视图 / 浮窗范围 / 色块。
        "showColorWheel": True,
        "showLabVisualizer": True,
        "workspaceView": "wheel",  # Preferred pane when both views are available.
        "hideWheelAffectsFloating": False,
        "showPickerSwatches": True,
        # Reserved for Batch 2 (swatch bar); kept in the v9 schema so the
        # version does not have to move again for those keys.
        "showSlidersSwatchBar": False,
        "swatchBarWideForeground": False,
        BAR_ELEMENTS: {},
        "orderSlidersSwatchBar": 0,
        "showTitleBar": True,             # 显示/隐藏标题栏（隐藏后顶部边框与四周一致）
        "showWindowBorder": True,         # 显示/隐藏窗口外边框（主窗口与浮出面板外框）
        "grayscaleFilterScreen": "all",
        "grayscaleFilterMode": "oklch",
        "regionGrayscaleFilterMode": "oklch",
        # dcomp = DirectComposition 硬件加速（支持 OKLCh / Luma 及多区域，推荐）；
        # mag = Windows 系统颜色矩阵（仅 Luma，作用于全部屏幕）
        "grayscaleFilterBackend": "dcomp",
        "grayscaleDcompPresentMode": "gdi",
        "grayscaleFilterRegion": None,    # 兼容旧版：主自定义区域 {"x", "y", "width", "height"}，None 表示默认最大化无边框窗口
        "grayscaleFilterRegions": [],     # 区域灰度滤镜多区域列表 [{"x", "y", "width", "height", "enabled", ...}]
        "showTaskbarIcon": False,
        "lockWindowSize": False,
        "lockWindowPosition": False,
        "onlyShowInCsp": True,
        "hideOnPopupMenu": False,
        "openAtLogin": False,
        "drawingStartupPaths": [],
        "checkUpdatesOnStartup": True,
        # Latest release tag the user chose to skip, so the startup tray
        # notification is not re-shown for that version ("" = never skipped).
        "skippedUpdateVersion": "",
        "previewBoxPosition": "top-left",
        "cspVersion": "auto",
        "sai2Version": "auto",
        # SAI2 colour-panel mode for the UI sync (picker-field mirror write):
        # "auto" detects it from SAI, or pin it to vhsv/hsv/hsl to match the
        # mode selected inside SAI's colour panel.
        "sai2PanelMode": "auto",
        # SAI 界面刷新只有一种模式（full：重绘色块 + 点击刷新笔刷预览条），
        # 由代码恒定启用、不再提供用户选项，因此配置里没有对应键。
        "udmVersion": "auto",
        "ui-theme": "auto",
        # Per-app appearance overrides (built-in drawing apps only). Disabled
        # by default so existing behaviour is untouched.
        "perAppAppearanceEnabled": False,
        "appAppearanceOverrides": {},
        "language": "auto",
        "showSlidersRGB": False,
        "showSlidersHSV": True,
        "showSlidersVHSV": False,
        "showSlidersHSL": False,
        "showSlidersLAB": False,
        "orderSlidersRGB": 1,
        "orderSlidersHSV": 2,
        "orderSlidersVHSV": 3,
        "orderSlidersHSL": 4,
        "orderSlidersLAB": 5,
        "showSlidersOKLab": True,
        "showSlidersOKLCh": True,
        "orderSlidersOKLab": 6,
        "orderSlidersOKLCh": 7,
        "visualizerMode": "oklab",
        "labViewShape": "square",
        "labHarmonyMode": "analogous",
        "colorSpaceModule": "hsv",          # "hsv" | "vhsv" | "hls" | "rgb" | "lch"
        "showModuleSwitchButton": True,     # show/hide picker module tab bar
        "wheelModuleTabs": list(WHEEL_ORDER),
        "wheelModuleOrder": list(WHEEL_ORDER),
        "labVisualizerOrder": ["lab", "oklab"],
        "labVisualizerTabs": ["oklab"],
        "floatingWheelShowSwatches": True,  # floating colour map: fg/bg + transparent
        "floatingWheelShowButtons": True,   # legacy default for the SV lock
        "floatingWheelPageOptions": {},     # legacy overrides; never restore an embedded LAB view
        "sliderScrollStep": 1,
        "sliderSameSpace": 6,
        "sliderDiffSpace": 8,
        "panelTopGap": 6,
        "showSlidersHistory": True,
        "orderSlidersHistory": 8,
        "historyColumns": 8,
        "historyRows": 2,
        "historyColors": [],
        "historyRecordOnStroke": False,
        "showSlidersMixer": True,
        "orderSlidersMixer": 9,
        "mixerRows": 4,
        "mixerRowHeight": 16,
        "mixerRowSpacing": 2,
        "mixerColorSpace": "srgb",
        "mixerStepped": False,
        "mixerSteps": 5,
        "mixerColors": [
            [[230, 65, 65], [25, 165, 25]],
            [[255, 255, 255], [40, 185, 175]],
            [[80, 95, 75], [255, 255, 255]],
            [[85, 105, 105], [85, 235, 210]],
        ],
        "showSlidersColorGroups": False,
        "orderSlidersColorGroups": 10,
        "showSlidersShadingRamp": False,
        "orderSlidersShadingRamp": 10,
        "shadingRampSteps": 7,
        "shadingRampPreset": "warm_light",
        "shadingRampHueShift": 28,
        "shadingRampLightnessSpan": 0.36,
        "shadingRampChromaCurve": 0.15,
        "showSlidersMixingPad": False,
        "orderSlidersMixingPad": 11,
        "mixingPadColorSpace": "pigment",
        "mixingPadStepped": False,
        "mixingPadGridSize": 5,
        "mixingPadCorners": [
            [255, 224, 60],
            [35, 95, 225],
            [235, 70, 85],
            [248, 245, 238],
        ],
        "colorGroupsCols": COLOR_GROUPS_DEFAULT_COLS,
        "colorGroupsRows": COLOR_GROUPS_DEFAULT_ROWS,
        "colorGroupsStyle": COLOR_GROUPS_DEFAULT_STYLE,
        "colorGroupsAllowDuplicates": False,
        "sliderStyle": "default",
        # 边框主题（窗口外框 / 分组框 / 数值框）。"auto" = 跟随滑块样式配对，
        # 其余取值见 ui/border_themes.py 的 BORDER_THEMES。
        "borderStyle": "auto",
        "followMouseEnabled": False,
        # 鼠标键全局热键在任务栏/托盘/系统菜单区域内不触发（放行给系统，
        # 避免置顶窗口压住原生右键菜单）；键盘热键不受此开关影响。
        "mouseHotkeyZoneFilter": True,
        "noFocusMode": True,
        "showLabLightnessSlider": False,
        "slidersTabs": False,                # 滑块组分页签叠放（B-4）
        "panelDrag": False,                  # 面板抓手：拖拽重排（B-4）
        # 浮出成独立窗口的面板 → 几何 {id: [x, y, w, h]}（B-5）。停靠树里
        # 仍然留着它们的位置，所以收回来能回到原处。
        "floatingPanels": {},
        "syncSoftware": "auto",
        "companionAutoPrompt": True,
        "psVersion": "auto",
        "uiScale": 100,
        "fontSize": 100,
        # 窗口背景 / 边框的不透明度（百分比，100 = 完全不透明）。只作用于
        # 窗口底色、外框与标题栏那一条 chrome，滑块 / 色轮 / 色块等内容
        # 永远不透明，取值范围见 ui/chrome_opacity.py。
        "backgroundOpacity": 100,
        "flipColorWheelHorizontally": True,
        "pickerRenderer": "auto",
        "uiAnimationMode": "standard",
        "pickerZoom": 6,
        "pickerSampleSize": 1,
        "pickerShowShortcutsHint": True,
        "hideHueRing": False,
        "ringlessControlsSide": "right",
        "ringlessControlBarPosition": "top",
        "showColorValueReadout": True,
        "colorValueReadoutMode": "rgb",
        CONFIG_SCHEMA_KEY: CONFIG_SCHEMA_VERSION,
    }


# ── Per-app appearance helpers ─────────────────────────────────────────────


def normalize_app_appearance_id(app_id: str | None) -> str | None:
    """Normalize a drawing-app id, mapping the CSP companion alias to ``csp``.

    Returns ``None`` for anything outside :data:`APP_APPEARANCE_IDS` so callers
    can never accidentally introduce arbitrary exe matching.
    """
    if not isinstance(app_id, str):
        return None
    norm = app_id.strip().lower()
    if norm == "companion":
        norm = "csp"
    return norm if norm in APP_APPEARANCE_IDS else None


def _coerce_app_point(raw):
    """Return ``{"x": int, "y": int}`` for a valid point, else ``None``."""
    if not isinstance(raw, dict):
        return None
    try:
        x_raw = raw["x"]
        y_raw = raw["y"]
    except (KeyError, TypeError):
        return None
    if isinstance(x_raw, bool) or isinstance(y_raw, bool):
        return None
    try:
        return {"x": int(x_raw), "y": int(y_raw)}
    except (TypeError, ValueError, OverflowError):
        return None


def _sanitize_app_appearance_overrides(raw) -> dict[str, dict]:
    """Validate and normalize the per-app appearance override mapping.

    Unknown apps and unknown/invalid fields are dropped rather than coerced,
    so a hand-edited config cannot smuggle an unsupported theme into the UI.
    Empty per-app entries are pruned.
    """
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict] = {}
    for app_key, entry in raw.items():
        app_id = normalize_app_appearance_id(app_key)
        if app_id is None or not isinstance(entry, dict):
            continue
        clean_entry: dict = {}
        theme = entry.get("ui-theme")
        if isinstance(theme, str) and theme in _VALID_UI_THEMES:
            clean_entry["ui-theme"] = theme
        slider = entry.get("sliderStyle")
        if isinstance(slider, str) and slider in _VALID_SLIDER_STYLES:
            clean_entry["sliderStyle"] = slider
        border = entry.get("borderStyle")
        if isinstance(border, str) and border in _VALID_BORDER_STYLES:
            clean_entry["borderStyle"] = border
        for field in ("dropperColorBar", "dropperColorBg"):
            value = entry.get(field)
            if isinstance(value, str) and _HEX_COLOR_RE.fullmatch(value):
                clean_entry[field] = value.lower()
        for field in ("dropperPointBar", "dropperPointBg"):
            point = _coerce_app_point(entry.get(field))
            if point is not None:
                clean_entry[field] = point
        if clean_entry:
            cleaned[app_id] = clean_entry
    return cleaned


def get_app_appearance_override(cfg: dict | None, app_id: str | None) -> dict:
    """Return a shallow copy of one app's override, or ``{}``."""
    norm = normalize_app_appearance_id(app_id)
    if norm is None or not isinstance(cfg, dict):
        return {}
    raw = cfg.get("appAppearanceOverrides")
    if not isinstance(raw, dict):
        return {}
    entry = raw.get(norm)
    return dict(entry) if isinstance(entry, dict) else {}


def set_app_appearance_field(
    cfg: dict | None, app_id: str | None, field: str, value
) -> None:
    """Set (or clear, for ``None`` / ``""`` / ``"inherit"``) one override field."""
    if not isinstance(cfg, dict):
        return
    norm = normalize_app_appearance_id(app_id)
    if norm is None:
        return
    raw = cfg.get("appAppearanceOverrides")
    all_overrides = dict(raw) if isinstance(raw, dict) else {}
    entry = dict(all_overrides.get(norm)) if isinstance(
        all_overrides.get(norm), dict) else {}
    if value in (None, "", "inherit"):
        entry.pop(field, None)
    else:
        entry[field] = value
    if entry:
        all_overrides[norm] = entry
    else:
        all_overrides.pop(norm, None)
    cfg["appAppearanceOverrides"] = all_overrides


def clear_app_appearance_override(cfg: dict | None, app_id: str | None) -> None:
    """Remove every override field for one app, pruning the entry."""
    if not isinstance(cfg, dict):
        return
    norm = normalize_app_appearance_id(app_id)
    if norm is None:
        return
    raw = cfg.get("appAppearanceOverrides")
    all_overrides = dict(raw) if isinstance(raw, dict) else {}
    all_overrides.pop(norm, None)
    cfg["appAppearanceOverrides"] = all_overrides


def has_active_app_appearance_overrides(cfg: dict | None) -> bool:
    """Whether the master toggle is on and any app overrides a style field."""
    if not bool((cfg or {}).get("perAppAppearanceEnabled", False)):
        return False
    raw = (cfg or {}).get("appAppearanceOverrides")
    if not isinstance(raw, dict):
        return False
    style_fields = ("ui-theme", "sliderStyle", "borderStyle")
    for entry in raw.values():
        if isinstance(entry, dict) and any(field in entry for field in style_fields):
            return True
    return False


def normalize_slider_orders(cfg):
    """Make the slider-order keys unique 0..N values.

    Legacy configs could carry duplicate order values (for example the old
    History default collided with RGB). The move up/down controls in the
    settings UI need a strict total order, so duplicates are resolved by
    their existing relative position. Numbering starts at 0 because the
    standalone swatch bar's default order is 0 (above every colour group);
    the legacy colour groups keep their relative positions either way.
    """
    values = {key: get_slider_order(cfg, key) for key in SLIDER_GROUPS}
    if len(set(values.values())) == len(SLIDER_GROUPS):
        return cfg
    ordered = sorted(SLIDER_GROUPS, key=lambda k: (values[k], SLIDER_GROUPS.index(k)))
    for i, key in enumerate(ordered):
        cfg[slider_order_key(key)] = i
    return cfg


def _migrate_0_to_1(cfg: dict) -> dict:
    """Migrate a legacy config to v1: drop dead keys and the obsolete
    ringless control-bar toggle.

    These removals used to live inline in ``load_hotkey_config``; keeping them
    as the first migration makes the forward-compat path explicit and leaves a
    place for future structural migrations.
    """
    cfg.pop("showRinglessControlBar", None)
    for dead_key in ("injectionKey", "colorPickingEnabled", "cspAutoClick", "cspClickDelayMs"):
        cfg.pop(dead_key, None)
    return cfg


def _migrate_1_to_2(cfg: dict) -> dict:
    """Drop the obsolete ``saiUiRefresh`` mode knob.

    The key briefly defaulted to ``"full"``, was demoted to ``"repaint"`` to
    stop injecting input by default, and is now gone entirely: SAI UI refresh
    is a single always-on full mode (swatch repaint + verified preview click)
    with no user-facing choice. Old values are removed rather than mapped, so
    a stale "off"/"repaint" can never silently resurrect a partial-refresh
    session.
    """
    cfg.pop("saiUiRefresh", None)
    return cfg


def _migrate_2_to_3(cfg: dict) -> dict:
    """Drop ``labVisualizerMaxVal``, which was write-only.

    The settings-reload path stamped this key on every load but nothing ever
    read it back: the LAB/OKLab plane's axis limit is owned by
    ``LabSquare.set_render_mode`` (110.0 / 0.3), and the stored oklab value
    (0.4) did not even match. Removing it keeps saved configs honest about
    which keys actually drive behaviour.
    """
    cfg.pop("labVisualizerMaxVal", None)
    return cfg


def _migrate_3_to_4(cfg: dict) -> dict:
    """Drop ``slidersSplit``; custom multi-column layouts are handled via drag-and-drop."""
    cfg.pop("slidersSplit", None)
    return cfg


def _migrate_4_to_5(cfg: dict) -> dict:
    """Drop the retired ``saiUiRefresh`` mode knob from current-schema files.

    The single-mode change removed the selector, but configs saved by the
    three-mode era at schema 4 still carry the key. No code reads it any
    more; this just keeps saved files honest.
    """
    cfg.pop("saiUiRefresh", None)
    return cfg


def _migrate_5_to_6(cfg: dict) -> dict:
    """Promote legacy single ``grayscaleFilterRegion`` into ``grayscaleFilterRegions``."""
    legacy = cfg.get("grayscaleFilterRegion")
    existing = cfg.get("grayscaleFilterRegions")
    if isinstance(legacy, dict) and not existing:
        try:
            rx = int(legacy.get("x", 0))
            ry = int(legacy.get("y", 0))
            rw = int(legacy.get("width", legacy.get("w", 0)))
            rh = int(legacy.get("height", legacy.get("h", 0)))
            if rw > 0 and rh > 0:
                cfg["grayscaleFilterRegions"] = [{
                    "x": rx,
                    "y": ry,
                    "width": rw,
                    "height": rh,
                    "enabled": True,
                }]
        except (TypeError, ValueError):
            pass
    return cfg


def _migrate_6_to_7(cfg: dict) -> dict:
    """Drop retired ``colorWheelMode``/``historySwatchSize`` and migrate ``native`` grayscale to ``dcomp``."""
    cfg.pop("colorWheelMode", None)
    cfg.pop("historySwatchSize", None)
    if cfg.get("grayscaleFilterBackend") == "native":
        cfg["grayscaleFilterBackend"] = "dcomp"
    return cfg


def _migrate_7_to_8(cfg: dict) -> dict:
    """Forward migration for the per-app appearance schema.

    v8 only *adds* optional keys (the default-off master toggle and the empty
    override map), so old configs need no structural rewrite: the normal
    default back-fill handles them. Kept as an explicit no-op so the schema
    history stays complete and future v8 cleanups have a home.
    """
    return cfg


def _migrate_8_to_9(cfg: dict) -> dict:
    """Forward migration for the orthogonal picker visibility schema.

    v9 adds only optional boolean keys (main wheel / LAB visibility, floating
    scope and picker swatches) plus the reserved swatch-bar order key. The
    normal default back-fill supplies them, so no structural rewrite is
    needed; this stays explicit so the schema history remains complete.
    """
    return cfg


def _migrate_9_to_10(cfg: dict) -> dict:
    # Earlier versions had no UI through which a user could confirm a path.
    cfg["drawingStartupPaths"] = []
    return cfg


# Registered migrations, keyed by the target schema version they produce.
_CONFIG_MIGRATIONS: dict[int, Callable[[dict], dict]] = {
    1: _migrate_0_to_1,
    2: _migrate_1_to_2,
    3: _migrate_2_to_3,
    4: _migrate_3_to_4,
    5: _migrate_4_to_5,
    6: _migrate_5_to_6,
    7: _migrate_6_to_7,
    8: _migrate_7_to_8,
    9: _migrate_8_to_9,
    10: _migrate_9_to_10,
}


def migrate_config(cfg: dict) -> dict:
    """Bring *cfg* forward to the current schema version, in place.

    Configs without a ``schemaVersion`` are treated as version 0 and run every
    migration. Returns the same dict (mutated) for convenience.
    """
    try:
        from_version = int(cfg.get(CONFIG_SCHEMA_KEY, 0) or 0)
    except (TypeError, ValueError):
        from_version = 0
    for target in range(from_version + 1, CONFIG_SCHEMA_VERSION + 1):
        migrator = _CONFIG_MIGRATIONS.get(target)
        if migrator is not None:
            cfg = migrator(cfg)
    cfg[CONFIG_SCHEMA_KEY] = CONFIG_SCHEMA_VERSION
    return cfg


def normalize_hotkey(value: object) -> str:
    """Discard legacy left-click bindings without changing the keyboard Left arrow."""
    if not isinstance(value, str) or value.strip().casefold() == "leftbutton":
        return ""
    return value


def _upgrade_default_hotkeys(cfg: dict) -> None:
    """Move unchanged bindings once, without taking a custom shortcut."""
    version = cfg.get("hotkeyDefaultsVersion")
    if isinstance(version, int) and version >= _HOTKEY_DEFAULTS_VERSION:
        return

    def shortcut(value):
        return frozenset(part.strip() for part in normalize_hotkey(value).casefold().split("+"))

    occupied = {shortcut(cfg.get(key)) for key in DEFAULT_HOTKEYS}
    for prefs in cfg.get("floatingWindowHotkeys", {}).values():
        if isinstance(prefs, dict):
            occupied.update(shortcut(prefs.get(k)) for k in ("tab_key", "popup_key"))

    def reserve_groups(groups):
        if isinstance(groups, list):
            occupied.update(shortcut(g.get("hotkey")) for g in groups if isinstance(g, dict))

    def reserve_workspace(workspace):
        reserve_groups(workspace.get("workspaceFlips"))
        floats = workspace.get("floatingWorkspaces")
        if isinstance(floats, dict):
            for window in floats.values():
                if isinstance(window, dict):
                    reserve_groups(window.get("groups"))

    reserve_workspace(cfg)
    presets = cfg.get("workspacePresets")
    if isinstance(presets, dict):
        for preset in presets.values():
            if isinstance(preset, dict):
                reserve_workspace(preset)

    for key, old in _PREVIOUS_GLOBAL_HOTKEYS.items():
        new = DEFAULT_HOTKEYS[key]
        if shortcut(new) in occupied:
            cfg.setdefault(key, "")
        elif cfg.get(key) == old:
            cfg[key] = new
    cfg["hotkeyDefaultsVersion"] = _HOTKEY_DEFAULTS_VERSION


def _merge_with_defaults(loaded: dict) -> dict:
    """Back-fill missing keys from the default config, preserving user values."""
    for key, value in default_hotkey_config().items():
        if key not in loaded:
            loaded[key] = value
        elif key.endswith("Key"):
            loaded[key] = normalize_hotkey(loaded[key])
    return loaded


# Keys whose values must be real booleans / ints. Hand-edited or legacy
# configs may carry strings ("false", "abc") that would silently break the
# UI (e.g. ``cfg["uiScale"] / 100.0`` raising TypeError). Invalid values are
# dropped so _merge_with_defaults re-fills the default.
_BOOL_KEYS = frozenset({
    "showSlidersRGB", "showSlidersHSV", "showSlidersVHSV", "showSlidersHSL", "showSlidersLAB",
    "showSlidersOKLab", "showSlidersOKLCh", "showSlidersHistory", "showSlidersMixer",
    "showSlidersColorGroups", "colorGroupsAllowDuplicates",
    "historyRecordOnStroke", "mixerStepped",
    "showTitleBar", "showWindowBorder", "showTaskbarIcon", "lockWindowSize", "lockWindowPosition",
    "onlyShowInCsp", "hideOnPopupMenu", "openAtLogin", "checkUpdatesOnStartup",
    "companionAutoPrompt",
    "followMouseEnabled", "noFocusMode", "showLabLightnessSlider",
    "mouseHotkeyZoneFilter", "popupBlockOutsideClick",
    "slidersTabs", "panelDrag",
    "flipColorWheelHorizontally", "hideHueRing", "showModuleSwitchButton",
    "showLabToggleButton", "showLabShapeButton", "showLabHarmonyButton",
    "showSvLockButton", "showColorCompare", "svLockEnabled", "oklchChromaClipGamut",
    "oklchFixedChromaScale",
    "showLabCheckerboard", "floatingWheelShowSwatches", "floatingWheelShowButtons",
    "showColorValueReadout", "pickerShowShortcutsHint",
    "perAppAppearanceEnabled",
    "showColorWheel", "showLabVisualizer", "hideWheelAffectsFloating",
    "showPickerSwatches", "showSlidersSwatchBar", "swatchBarWideForeground",
    "showSlidersShadingRamp", "showSlidersMixingPad", "mixingPadStepped",
})
_INT_KEYS = frozenset({
    "uiScale", "fontSize", "pickerZoom", "pickerSampleSize", "historyColumns", "historyRows",
    "mixerRows", "mixerRowHeight", "mixerRowSpacing", "mixerSteps",
    "shadingRampSteps", "shadingRampHueShift", "mixingPadGridSize",
    "colorGroupsCols", "colorGroupsRows",
    "sliderScrollStep", "sliderSameSpace",
    "sliderDiffSpace", "panelTopGap", "backgroundOpacity",
})
_VALID_READOUT_MODES = frozenset({
    "rgb", "hsv", "hls", "lab", "oklab", "oklch", "hex", "contrast",
})
_VALID_MIXER_SPACES = frozenset({
    "srgb", "oklab", "lab", "oklch", "pigment",
})


def _sanitize_types(cfg: dict) -> dict:
    """Coerce known keys to bool/int/enum, dropping values that cannot convert."""
    if BAR_ELEMENTS in cfg:
        cfg[BAR_ELEMENTS] = clean_bar_elements(cfg[BAR_ELEMENTS])
    if PICKER_OPTIONS in cfg:
        options = clean_picker_options(cfg.pop(PICKER_OPTIONS))
        if options:
            cfg[PICKER_OPTIONS] = options
    if WHEEL_ELEMENTS in cfg:
        overrides = clean_wheel_elements(cfg.pop(WHEEL_ELEMENTS))
        if overrides:
            cfg[WHEEL_ELEMENTS] = overrides
    if SLIDER_CHANNELS_KEY in cfg:
        channels = clean_slider_channels(cfg.pop(SLIDER_CHANNELS_KEY))
        if channels:
            cfg[SLIDER_CHANNELS_KEY] = channels
    for key in _BOOL_KEYS:
        value = cfg.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and value in (0, 1):
            cfg[key] = bool(value)
        elif key in cfg:
            cfg.pop(key, None)  # 非法值删除 → merge 回填默认
    if cfg.get("drawingStartupPaths") and cfg.get("openAtLogin") is not True:
        from core.drawing_targets import normalize_paths
        cfg["drawingStartupPaths"] = normalize_paths(cfg["drawingStartupPaths"])
    else:
        cfg["drawingStartupPaths"] = []
    _int_bounds = {
        "uiScale": (50, 200),
        "fontSize": (50, 150),
        "backgroundOpacity": (0, 100),
        "pickerZoom": (2, 20),
        "historyColumns": (3, 24),
        "historyRows": (1, 48),
        "sliderScrollStep": (1, 10),
        "sliderSameSpace": (2, 20),
        "sliderDiffSpace": (2, 30),
        "panelTopGap": (0, 30),
    }
    for key in _INT_KEYS:
        value = cfg.get(key)
        if isinstance(value, bool):
            cfg.pop(key, None)
            continue
        if not isinstance(value, int):
            try:
                value = int(value)
            except (TypeError, ValueError):
                cfg.pop(key, None)
                continue
        bounds = _int_bounds.get(key)
        if bounds is not None:
            lo, hi = bounds
            value = max(lo, min(hi, value))
        cfg[key] = value
    if "colorValueReadoutMode" in cfg:
        mode = cfg.get("colorValueReadoutMode")
        if isinstance(mode, str) and mode.lower() in _VALID_READOUT_MODES:
            cfg["colorValueReadoutMode"] = mode.lower()
        else:
            cfg.pop("colorValueReadoutMode", None)
    if "mixerColorSpace" in cfg:
        space = cfg.get("mixerColorSpace")
        if isinstance(space, str) and space.lower() in _VALID_MIXER_SPACES:
            cfg["mixerColorSpace"] = space.lower()
        else:
            cfg.pop("mixerColorSpace", None)
    if "svLockSpace" in cfg:
        cfg["svLockSpace"] = normalize_sv_lock_space(cfg["svLockSpace"])
    if "mixerRows" in cfg:
        cfg["mixerRows"] = max(1, min(20, int(cfg["mixerRows"])))
    if "mixerRowHeight" in cfg:
        cfg["mixerRowHeight"] = max(12, min(28, int(cfg["mixerRowHeight"])))
    if "mixerRowSpacing" in cfg:
        cfg["mixerRowSpacing"] = max(0, min(16, int(cfg["mixerRowSpacing"])))
    if "mixerSteps" in cfg:
        raw_steps = int(cfg["mixerSteps"])
        if "mixerStepped" not in cfg:
            cfg["mixerStepped"] = raw_steps >= 2
        cfg["mixerSteps"] = 5 if raw_steps <= 1 else min(32, raw_steps)
    if "mixerColors" in cfg and not isinstance(cfg.get("mixerColors"), list):
        cfg.pop("mixerColors", None)
    if "shadingRampSteps" in cfg:
        if cfg["shadingRampSteps"] not in (5, 7, 9):
            cfg["shadingRampSteps"] = 7
    if "shadingRampPreset" in cfg:
        preset = cfg.get("shadingRampPreset")
        if isinstance(preset, str) and preset.lower() in ("warm_light", "cool_light", "neutral", "custom"):
            cfg["shadingRampPreset"] = preset.lower()
        else:
            cfg["shadingRampPreset"] = "warm_light"
    if "shadingRampHueShift" in cfg:
        cfg["shadingRampHueShift"] = max(-90, min(90, int(cfg["shadingRampHueShift"])))
    if "shadingRampLightnessSpan" in cfg:
        try:
            span = float(cfg["shadingRampLightnessSpan"])
            if isinstance(cfg["shadingRampLightnessSpan"], bool):
                raise ValueError
            cfg["shadingRampLightnessSpan"] = max(0.12, min(0.55, span))
        except (TypeError, ValueError):
            cfg.pop("shadingRampLightnessSpan", None)
    if "shadingRampChromaCurve" in cfg:
        try:
            curve = float(cfg["shadingRampChromaCurve"])
            if isinstance(cfg["shadingRampChromaCurve"], bool):
                raise ValueError
            cfg["shadingRampChromaCurve"] = max(0.0, min(0.4, curve))
        except (TypeError, ValueError):
            cfg.pop("shadingRampChromaCurve", None)
    if "mixingPadColorSpace" in cfg:
        pspace = cfg.get("mixingPadColorSpace")
        if isinstance(pspace, str) and pspace.lower() in ("pigment", "oklab", "srgb"):
            cfg["mixingPadColorSpace"] = pspace.lower()
        else:
            cfg["mixingPadColorSpace"] = "pigment"
    if "mixingPadGridSize" in cfg:
        cfg["mixingPadGridSize"] = max(3, min(9, int(cfg["mixingPadGridSize"])))
    if "mixingPadCorners" in cfg:
        raw_corners = cfg.get("mixingPadCorners")
        valid_corners: list[list[int]] = []
        if isinstance(raw_corners, list) and len(raw_corners) == 4:
            for item in raw_corners:
                if isinstance(item, (list, tuple)) and len(item) >= 3:
                    try:
                        if any(isinstance(v, bool) for v in item[:3]):
                            raise ValueError
                        valid_corners.append([max(0, min(255, int(round(float(v))))) for v in item[:3]])
                    except (TypeError, ValueError):
                        break
        if len(valid_corners) == 4:
            cfg["mixingPadCorners"] = valid_corners
        else:
            cfg.pop("mixingPadCorners", None)
    if "colorGroupsCols" in cfg:
        cfg["colorGroupsCols"] = sanitize_color_groups_cols(cfg["colorGroupsCols"])
    if "colorGroupsRows" in cfg:
        cfg["colorGroupsRows"] = sanitize_color_groups_rows(cfg["colorGroupsRows"])
    if "colorGroupsStyle" in cfg:
        cfg["colorGroupsStyle"] = sanitize_color_groups_style(cfg["colorGroupsStyle"])
    if "pickerRenderer" in cfg and cfg["pickerRenderer"] not in ("auto", "gpu", "cpu"):
        cfg["pickerRenderer"] = "auto"
    if "uiAnimationMode" in cfg and cfg["uiAnimationMode"] not in ("standard", "fast", "off"):
        cfg["uiAnimationMode"] = "standard"
    if "grayscaleFilterBackend" in cfg:
        if cfg.get("grayscaleFilterBackend") not in ("dcomp", "mag"):
            cfg["grayscaleFilterBackend"] = "dcomp"
    if "grayscaleDcompPresentMode" in cfg:
        if cfg.get("grayscaleDcompPresentMode") not in ("gdi", "swapchain"):
            cfg["grayscaleDcompPresentMode"] = "gdi"
    if "cycleInspectionModeKey" in cfg:
        legacy_cycle = cfg.pop("cycleInspectionModeKey", "")
        if legacy_cycle and not cfg.get("inspectionQuickPickerKey"):
            cfg["inspectionQuickPickerKey"] = legacy_cycle
    if "grayscaleFilterMode" in cfg:
        from core.dcomp_grayscale import VALID_INSPECTION_MODES

        if cfg.get("grayscaleFilterMode") not in VALID_INSPECTION_MODES:
            cfg["grayscaleFilterMode"] = "oklch"
    if "regionGrayscaleFilterMode" in cfg:
        from core.dcomp_grayscale import VALID_INSPECTION_MODES

        if cfg.get("regionGrayscaleFilterMode") not in VALID_INSPECTION_MODES:
            cfg["regionGrayscaleFilterMode"] = "oklch"
    if "pickerSampleSize" in cfg:
        if cfg.get("pickerSampleSize") not in (1, 3, 5):
            cfg["pickerSampleSize"] = 1
    if "floatingWindowHotkeys" in cfg and not isinstance(cfg.get("floatingWindowHotkeys"), dict):
        cfg.pop("floatingWindowHotkeys", None)
    if "appAppearanceOverrides" in cfg:
        cfg["appAppearanceOverrides"] = _sanitize_app_appearance_overrides(
            cfg.get("appAppearanceOverrides"))
    if "grayscaleFilterRegions" in cfg:
        raw_regions = cfg.get("grayscaleFilterRegions")
        if not isinstance(raw_regions, list):
            cfg.pop("grayscaleFilterRegions", None)
        else:
            from core.region_grayscale import normalize_region_entries
            cfg["grayscaleFilterRegions"] = normalize_region_entries(raw_regions)
    return cfg


def get_floating_window_hotkeys(cfg: dict | None, window_id: str) -> dict:
    """Return normalized follow/hotkey settings for floating window *window_id*."""
    raw = ((cfg or {}).get("floatingWindowHotkeys") or {}).get(window_id)
    if not isinstance(raw, dict):
        raw = {}
    return {
        "follow_global_wheel_tab": bool(raw.get("follow_global_wheel_tab", False)),
        "follow_global_slider_tab": bool(raw.get("follow_global_slider_tab", False)),
        "tab_key": normalize_hotkey(raw.get("tab_key")),
        "lab_key": normalize_hotkey(raw.get("lab_key")),
        "popup_key": normalize_hotkey(raw.get("popup_key")),
    }


def set_floating_window_hotkey_field(
    cfg: dict | None,
    window_id: str,
    field: str,
    value,
) -> None:
    """Persist one per-floating-window follow flag or dedicated hotkey into *cfg*."""
    if cfg is None or not window_id:
        return
    all_prefs = dict(cfg.get("floatingWindowHotkeys") or {})
    entry = dict(all_prefs.get(window_id) or {})
    entry[field] = value
    if not any((
        bool(entry.get("follow_global_wheel_tab", False)),
        bool(entry.get("follow_global_slider_tab", False)),
        bool(entry.get("tab_key", "")),
        bool(entry.get("lab_key", "")),
        bool(entry.get("popup_key", "")),
    )):
        all_prefs.pop(window_id, None)
    else:
        all_prefs[window_id] = entry
    cfg["floatingWindowHotkeys"] = all_prefs


class StartupConfigError(Exception):
    """Startup must stop before any settings can be saved."""

    def __init__(self, reason, path, language=None):
        super().__init__(f"{reason}: {path}")
        self.reason = reason
        self.path = path
        self.language = language


def _read_if_present(path: Path) -> bytes | None:
    """An empty or inaccessible file is not the same as a missing one."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _backup_before_workspace(backup: Path, raw: bytes, window) -> None:
    if (backup / HOTKEY_CFG_NAME).is_file():
        return
    # Publish the whole snapshot at once. A failed copy must not look like
    # a completed backup on retry, or replace an existing snapshot.
    with TemporaryDirectory(dir=backup.parent, prefix=".before-workspace-") as tmp:
        pending = Path(tmp)
        (pending / HOTKEY_CFG_NAME).write_bytes(raw)
        if window is _UNREADABLE:
            raise OSError('Unreadable window settings')
        if window is not None:
            (pending / CFG_NAME).write_bytes(window)
        pending.rename(backup)


def get_before_workspace_backup_dir() -> Path:
    """Return the path to the automatic pre-workspace backup directory."""
    return Path(get_user_data_dir()) / "before-workspace"


def has_before_workspace_backup() -> bool:
    """Return True when a readable pre-workspace hotkey backup exists."""
    return (get_before_workspace_backup_dir() / HOTKEY_CFG_NAME).is_file()


def _publish_safety_copy(directory, previous):
    """Never publish a partial backup or mix files from separate generations."""
    safety = directory / 'before-restore'
    with TemporaryDirectory(dir=directory, prefix='.before-restore-') as tmp:
        staging = Path(tmp)
        for path, raw in previous.items():
            if raw is not None:
                _atomic_write_bytes(staging / path.name, raw)
        if safety.is_dir():
            safety.rename(directory / staging.name.lstrip('.'))
        staging.rename(safety)


def _restore_pair(hotkey, window, previous, raw_hk, raw_win):
    # Preallocate the undo before publishing anything. A full disk on the
    # second write must not require another write to undo the first.
    with TemporaryDirectory(dir=hotkey.parent, prefix='.restore-undo-') as tmp:
        undo = Path(tmp) / hotkey.name
        if previous is not None and raw_win is not None:
            _atomic_write_bytes(undo, previous)
        _atomic_write_bytes(hotkey, raw_hk)
        if raw_win is not None:
            try:
                _atomic_write_bytes(window, raw_win)
            except OSError:
                _check_disk(hotkey, _disk_baseline(hotkey), raw_hk)
                if previous is None:
                    hotkey.unlink()
                else:
                    os.replace(undo, hotkey)
                raise


def restore_before_workspace_backup(*, prepared=False) -> tuple[bool, str]:
    """Validate and atomically restore ``before-workspace`` settings files.

    Saves a ``before-restore`` copy of the current live settings first so the
    operation itself is reversible. Returns ``(ok, detail)``.
    """
    backup = get_before_workspace_backup_dir()
    src_hk = backup / HOTKEY_CFG_NAME
    if not src_hk.is_file():
        return False, "backup_missing"
    try:
        raw_hk = src_hk.read_bytes()
        _check_disk(src_hk, raw_hk, raw_hk)
        raw_win = _read_if_present(backup / CFG_NAME)
        if raw_win is not None:
            _check_disk(backup / CFG_NAME, raw_win, raw_win)
    except (OSError, ValueError, TypeError) as exc:
        _logger.warning("Pre-workspace backup validation failed: %s", exc)
        return False, "backup_invalid"

    data_dir = backup.parent
    acquired = False
    try:
        if _writer is not None:
            if not prepared:
                begin_handoff()
                acquired = True
                finish_writes()
            if not _writer.frozen or _writer.restored:
                raise RuntimeError('Restore requires an exclusive handoff')
        with _commit_lock(data_dir) as preimages:
            hotkey, window = data_dir / HOTKEY_CFG_NAME, data_dir / CFG_NAME
            previous = {p: _read_if_present(p) for p in (hotkey, window)}
            preimages.update(previous)
            for path, raw in previous.items():
                expected = _writer._disk.get(_writer._key(path), raw) if _writer else raw
                _check_disk(path, raw, expected)
            _publish_safety_copy(data_dir, previous)
            _restore_pair(hotkey, window, previous[hotkey], raw_hk, raw_win)
            if _writer is not None:
                _writer._disk[_writer._key(hotkey)] = raw_hk
                _writer._disk[_writer._key(window)] = raw_win if raw_win is not None else previous[window]
                _writer.restored = True
    except (OSError, RuntimeError) as exc:
        _logger.warning('Failed to restore pre-workspace backup: %s', exc)
        return False, str(exc)
    finally:
        if acquired:
            resume_writes()
    return True, str(backup)


def _checked_settings(*, drain=True) -> tuple[Path, bytes | None, dict]:
    """Read the original bytes and validated object together for atomic rollback."""
    path = None
    language = None
    try:
        path = Path(get_user_data_dir()) / HOTKEY_CFG_NAME
        if drain and _writer is not None:
            _writer.flush(path)
        raw = _read_if_present(path)
        if raw is None:
            return path, None, {}
        loaded = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(loaded, dict):
            raise TypeError("Expected a settings object")
        language = loaded.get("language")
        version = loaded.get(CONFIG_SCHEMA_KEY, 0)
        if isinstance(version, str):
            version = int(version)
        if type(version) is not int or version < 0:
            raise ValueError("Invalid schema version")
        if version > CONFIG_SCHEMA_VERSION:
            raise StartupConfigError("newer", path, language)
        return path, raw, loaded
    except ConfigConflictError:
        raise
    except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise StartupConfigError("read", path or exc, language) from exc


_startup_conflict = False


def startup_conflict_detected() -> bool:
    """Report the last strict startup read without persisting a warning flag."""
    return _startup_conflict


def load_startup_config() -> dict:
    """Strict load for the lock holder only, before the first settings write."""
    global _startup_conflict, _startup_read
    _startup_conflict = False
    if _perf.ENABLED:
        _perf.mark('config_read', startup=True)
    if _writer is not None:
        _writer.flush()
    try:
        with _commit_lock(Path(get_user_data_dir())):
            path, raw, loaded = _checked_settings(drain=False)
            window = _disk_baseline(path.parent / CFG_NAME)
    except OSError as exc:
        raise StartupConfigError('read', exc, None) from exc
    language = loaded.get("language")
    try:
        cfg = merge_imported_config(loaded)
    except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise StartupConfigError("read", path, language) from exc
    _startup_conflict = bool(cfg["openAtLogin"] and loaded.get("drawingStartupPaths"))
    # Pre-workspace releases also used schema 9. Inspect the original
    # keys, not the result of back-filling defaults.
    if raw is not None and "workspaceView" not in loaded:
        backup = path.parent / "before-workspace"
        try:
            _backup_before_workspace(backup, raw, window)
        except OSError as exc:
            raise StartupConfigError("backup", backup, language) from exc
    if _writer is None:
        _startup_read = path, raw, deepcopy(cfg), window
    else:
        _writer.observe_startup(path, raw, cfg, window)
    return cfg


def load_hotkey_config():
    if _perf.ENABLED:
        _perf.mark('config_load')
    path = os.path.join(get_user_data_dir(), HOTKEY_CFG_NAME)
    if _writer is not None and (pending := _writer.pending(path)) is not None:
        return pending
    raw = _UNREADABLE
    try:
        raw = _read_if_present(Path(path))
        if raw is None:
            cfg = normalize_slider_orders(migrate_config(dict(default_hotkey_config())))
        else:
            if _perf.ENABLED:
                _perf.mark('config_read', startup=False)
            loaded = json.loads(raw.decode('utf-8-sig'))
            if not isinstance(loaded, dict):
                raise ValueError('Expected a JSON object')
            cfg = merge_imported_config(loaded)
    except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        _backup_corrupt_file(path)
        _logger.warning('Failed to load %s (%s); falling back to defaults', HOTKEY_CFG_NAME, exc)
        cfg = dict(default_hotkey_config())
    if _writer is not None:
        _writer.observe(path, raw, cfg)
    return cfg


def save_hotkey_config_checked(cfg: dict) -> None:
    """Save atomically and let callers handle I/O or serialization failures."""
    cfg.setdefault(CONFIG_SCHEMA_KEY, CONFIG_SCHEMA_VERSION)
    path = os.path.join(get_user_data_dir(), HOTKEY_CFG_NAME)
    _save(path, cfg, checked=True)


def save_hotkey_config(cfg):
    try:
        cfg.setdefault(CONFIG_SCHEMA_KEY, CONFIG_SCHEMA_VERSION)
        _save(os.path.join(get_user_data_dir(), HOTKEY_CFG_NAME), cfg)
    except Exception as exc:
        _logger.warning("Failed to save %s: %s", HOTKEY_CFG_NAME, exc)


# ── Settings export / import (backup & restore) ────────────────────────────


def export_settings(cfg: dict) -> dict:
    """Build a self-describing export envelope for the hotkey/settings config.

    The envelope is what gets written to disk for backup; the ``config`` field
    holds the raw settings so ``import_settings`` can re-run merge/migration
    against it exactly like a normal load.
    """
    return {
        "format": SETTINGS_EXPORT_FORMAT,
        "schemaVersion": CONFIG_SCHEMA_VERSION,
        "exportedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "config": {k: v for k, v in cfg.items() if k != "drawingStartupPaths"},
    }


def _normalize_window_hotkeys(cfg: dict) -> dict:
    """Migrate legacy shared hide/follow bindings into followMouseEnabled."""
    hide = cfg.get("hideWindowKey")
    follow = cfg.get("followMouseKey")
    if (isinstance(hide, str) and isinstance(follow, str)
            and hide.strip() and hide.strip().lower() == follow.strip().lower()):
        cfg["followMouseEnabled"] = True
        cfg["followMouseKey"] = ""
    cfg.pop("separateWindowKeys", None)
    return cfg


def merge_imported_config(imported: dict) -> dict:
    """Migrate + sanitize + back-fill + normalize a raw config dict for import."""
    # Existing configs predating ``labVisualizerTabs`` kept both LAB/OKLab
    # tabs available. Preserve that setup rather than applying today's fresh
    # single-OKLab default; a truly empty import still gets the defaults.
    legacy_lab_tabs = bool(imported) and "labVisualizerTabs" not in imported
    merged = migrate_config(dict(imported))
    merged = _sanitize_types(merged)
    if legacy_lab_tabs and "labVisualizerTabs" not in merged:
        merged["labVisualizerTabs"] = normalize_lab_visualizer_order(
            merged.get("labVisualizerOrder"))
    _normalize_window_hotkeys(merged)
    _upgrade_default_hotkeys(merged)
    return normalize_slider_orders(_merge_with_defaults(merged))


def import_settings(data) -> dict:
    """Parse an exported envelope into a merged, migrated config.

    ``data`` may be an envelope dict or its JSON string. Raises ``ValueError``
    for anything that is not a Colorink settings export.
    """
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ValueError("文件不是有效的 JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("导入内容不是有效的设置数据")
    if data.get("format") != SETTINGS_EXPORT_FORMAT:
        raise ValueError("这不是 Colorink 的设置备份文件")
    imported = data.get("config")
    if not isinstance(imported, dict):
        raise ValueError("备份文件中缺少设置内容")
    return merge_imported_config({k: v for k, v in imported.items() if k != "drawingStartupPaths"})


def export_settings_to_file(cfg: dict, path: str) -> None:
    """Write the settings export envelope to *path* atomically as UTF-8 JSON."""
    _atomic_write_json(path, export_settings(cfg))


def import_settings_from_file(path: str) -> dict:
    """Load and validate a settings export from *path*."""
    with open(path, "r", encoding="utf-8") as f:
        return import_settings(json.load(f))
