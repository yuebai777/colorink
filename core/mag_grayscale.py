"""MagSetFullscreenColorEffect 灰度后端 — C++ EXE via control file.

与 DCompGrayscaleController 接口兼容。

Mag 后端在 DWM 合成级应用 5x5 颜色矩阵（与 Windows 自带颜色滤镜同路径）：
- 零捕获、零覆盖窗口、无额外 GPU 开销，与 Win 自带滤镜一样流畅
- 不修改显示器 ICC profile，避免颜色管理路径导致的灰度偏色
- 鼠标光标不受矩阵影响（和 Windows 放大镜 API 一致）

仅提供 BT.709 Luma 灰度（线性矩阵无法表达 OKLCh 的立方根非线性，
编码空间线性近似的感知收益有限，故不提供 OKLCh 模式）。
"""
import ctypes
from ctypes import wintypes
from functools import lru_cache
import os
import subprocess
import sys
import threading
import time

_CTRL_FILE = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "Temp", "mag_filter_mode.txt")
_STOP_EVENT_NAME = r"Local\ColorinkMagFilterStop_v1"
_EVENT_MODIFY_STATE = 0x0002
MODE_DISABLED, MODE_ENABLED = 0, 1


@lru_cache(maxsize=1)
def _private_kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    k32.OpenEventW.restype = wintypes.HANDLE
    k32.SetEvent.argtypes = (wintypes.HANDLE,)
    k32.SetEvent.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


class MagFilterController:
    def __init__(self, mode: str = "oklch"):
        self._exe = self._find_exe()
        self._proc = None
        self._active = False
        self._mode = self._normalize_mode(mode)
        self.last_error = ""

    @staticmethod
    def _find_exe():
        import sys
        if getattr(sys, 'frozen', False):
            base = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
        else:
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(base, "mag_overlay", "build", "mag_filter.exe")
        return os.path.abspath(path) if os.path.exists(path) else None

    @staticmethod
    def _normalize_mode(mode: str) -> str:
        """Mag 后端仅提供 BT.709 Luma 灰度。"""
        return "luma"

    @property
    def is_available(self): return self._exe is not None
    @property
    def is_active(self): return self._active

    def _write_mode(self, mode: int) -> bool:
        """Atomically write the control file (temp + flush + os.replace);
        returns False (and records last_error) when the write fails — a silent
        swallow would leave is_active claiming the filter is on while the screen
        is unchanged."""
        tmp_path = None
        try:
            ctrl_dir = os.path.dirname(_CTRL_FILE)
            if ctrl_dir:
                os.makedirs(ctrl_dir, exist_ok=True)
            tmp_path = f"{_CTRL_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp_path, "w", encoding="ascii") as f:
                f.write(str(int(mode)))
                f.flush()
            last_perm_err: PermissionError | None = None
            for attempt in range(3):
                try:
                    os.replace(tmp_path, _CTRL_FILE)
                    tmp_path = None
                    last_perm_err = None
                    break
                except PermissionError as exc:
                    last_perm_err = exc
                    if attempt < 2:
                        time.sleep(0.01)
            if last_perm_err is not None:
                raise last_perm_err
            return True
        except Exception as exc:
            self.last_error = f"写入 Mag 控制文件失败: {exc}"
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            return False

    @staticmethod
    def _signal_stop_event() -> bool:
        """Signal mag_filter.exe's named stop event so it restores identity and exits cleanly."""
        if sys.platform != "win32":
            return False
        try:
            k32 = _private_kernel32()
            handle = k32.OpenEventW(_EVENT_MODIFY_STATE, False, _STOP_EVENT_NAME)
            if not handle:
                return False
            try:
                return bool(k32.SetEvent(handle))
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return False

    def set_mode(self, mode: str):
        self._mode = self._normalize_mode(mode)
        if self._active:
            if not self._write_mode(MODE_ENABLED):
                # 写失败：回滚激活状态，避免状态与真实滤镜不一致
                self._active = False

    def set_active(self, active: bool, mode: str | None = None):
        if mode is not None:
            self._mode = self._normalize_mode(mode)
        if active:
            if self._proc is None or self._proc.poll() is not None:
                self.start()
            if not self._write_mode(MODE_ENABLED):
                self._active = False
                return False
            self._active = True
            return True
        else:
            self._active = False
            return self._write_mode(MODE_DISABLED)

    def toggle(self):
        # 返回 set_active 结果：热键路径（hotkey_mixin）检查返回值
        # 为 False 时显示 last_error，让写控制文件失败可见。
        return self.set_active(not self._active, self._mode)

    def start(self):
        if self._proc and self._proc.poll() is None:
            return
        if not self._exe:
            raise FileNotFoundError("mag_filter.exe not found")
        self._write_mode(MODE_DISABLED)
        self._proc = subprocess.Popen(
            [self._exe],
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
        )
        # 不再 GUI 线程 sleep(0.3)：exe 每 200ms 轮询控制文件，
        # 启动后最多 ~200ms 内读到 set_active 写入的最新状态。

    def stop(self):
        was_active = self._active
        self._write_mode(MODE_DISABLED)
        self._active = False
        if self._proc:
            try:
                if self._proc.poll() is None:
                    signaled = self._signal_stop_event()
                    if signaled:
                        try:
                            self._proc.wait(timeout=1.5)
                        except subprocess.TimeoutExpired:
                            pass
                    elif was_active:
                        # Fallback for older mag_filter.exe without stop event:
                        # give one 200ms poll cycle to reset the color matrix.
                        time.sleep(0.25)
                if self._proc.poll() is None:
                    self._proc.terminate()
                    self._proc.wait(timeout=3)
                self._proc = None
            except Exception:
                # 终止失败：保留引用。下次 start() 会先检查 poll()——
                # 进程若已退出则正常重启新实例，避免双实例同时轮询。
                pass

    def close(self): self.stop()

    def set_target(self, t): pass
    @property
    def target(self): return "all"
    @staticmethod
    def available_screens(): return ["all"]
