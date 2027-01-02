"""Optional D3D11 textures for live pickers. Standalone images stay on CPU."""
from __future__ import annotations

import ctypes as ct
import logging
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from statistics import median

import numpy as np

log = logging.getLogger(__name__)

# Must match native_dcomp/src/picker.hlsl.
HSV, HSL, VHSV, HLS_TRIANGLE, RGB, OKLCH, LAB, OKLAB, LAB_DISC, OKLAB_DISC = range(10)


@lru_cache(maxsize=1)
def _load_library():
    # Cache only successful loads. A startup or resume retry must be able
    # to recover from a temporarily unavailable DLL.
    from core.dcomp_grayscale import DCompGrayscaleController

    path = DCompGrayscaleController._find_dll()
    if not path:
        raise FileNotFoundError("Picker DLL not installed")
    return ct.CDLL(path)


@lru_cache(maxsize=1)
def _limits_function(dll):
    func = getattr(dll, "picker_lab_limits", None)
    if func is not None:
        func.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t, ct.c_double, ct.c_double]
        func.restype = ct.c_bool
    return func


def native_lab_limits(levels, a, b):
    """No graphics device required. Older DLLs can use NumPy instead."""
    from ui.color_conversions import LAB_TO_LINEAR_MATRIX
    try:
        func = _limits_function(_load_library())
    except OSError:
        return None
    if func is None:
        return None
    result = np.array(levels, dtype=np.float64, order="C", copy=True)
    if func(LAB_TO_LINEAR_MATRIX.ctypes.data, result.ctypes.data, result.size, a, b):
        return result
    return None


@lru_cache(maxsize=1)
def _disc_function(dll):
    func = getattr(dll, "picker_disc_limits", None)
    if func is not None:
        func.argtypes = [ct.c_void_p, ct.c_bool, ct.c_double, ct.c_void_p,
                         ct.c_void_p, ct.c_void_p, ct.c_size_t]
        func.restype = ct.c_bool
    return func


def native_disc_limits(lightness, mode, a, b):
    """Batch all directions on the CPU, including on systems without D3D11."""
    from ui.color_conversions import LAB_TO_LINEAR_MATRIX, OKLAB_TO_LINEAR_MATRICES
    try:
        func = _disc_function(_load_library())
    except OSError:
        return None
    if func is None:
        return None
    ok = mode == "oklab"
    matrix = OKLAB_TO_LINEAR_MATRICES if ok else LAB_TO_LINEAR_MATRIX
    a = np.ascontiguousarray(a, dtype=np.float64)
    b = np.ascontiguousarray(b, dtype=np.float64)
    if a.shape != b.shape:
        raise ValueError("Disc direction arrays must match")
    result = np.empty_like(a)
    if func(matrix.ctypes.data, ok, lightness, a.ctypes.data, b.ctypes.data,
            result.ctypes.data, result.size):
        return result
    return None


class NativePicker:
    def __init__(self):
        self.dll = dll = _load_library()
        dll.picker_create.argtypes = []
        dll.picker_create.restype = ct.c_void_p
        dll.picker_render.argtypes = [ct.c_void_p, ct.c_uint, ct.c_uint, ct.c_uint,
                                     ct.c_void_p, ct.c_size_t, ct.c_void_p, ct.c_size_t]
        dll.picker_render.restype = ct.c_bool
        dll.picker_destroy.argtypes = [ct.c_void_p]
        dll.picker_destroy.restype = None
        # This export was introduced with the interpolating disc shader.
        # An older picker library still supports square and wheel textures.
        self._disc_interpolation = hasattr(dll, "picker_disc_limits")
        self.handle = dll.picker_create()
        if not self.handle:
            raise OSError("D3D11 hardware or shader unavailable")

    def __del__(self):
        if getattr(self, "handle", None):
            self.dll.picker_destroy(self.handle)

    def render(self, width, height, mode, params):
        if mode >= LAB_DISC and not self._disc_interpolation:
            return None
        data = np.ascontiguousarray(params, dtype=np.float32)
        output = np.empty((height, width, 4), dtype=np.uint8)
        if not self.dll.picker_render(self.handle, width, height, mode,
                                      data.ctypes.data, data.size, output.ctypes.data, output.nbytes):
            raise OSError("D3D11 picker render failed")
        # Keep the NumPy allocation alive until Qt has consumed the pixels.
        return memoryview(output).cast("B").toreadonly()


@dataclass
class Calibration:
    min_area: int
    cpu_seconds_per_pixel: float
    slow_frames: int = 0
    cooldown_until: float = 0.


def _family(kind):
    if kind <= HLS_TRIANGLE:
        return HSV
    return LAB if kind <= OKLAB else OKLAB_DISC


def _probe_case(kind, size):
    from ui.slice_prewarm import SlicePrewarmRequest, render_slice
    from ui.lab_prewarm import LabPrewarmRequest, render_lab_plane, _cached_chroma_profile

    if kind == HSV:
        req = SlicePrewarmRequest(0, "hsv-square", 30, size, size,
                                  (size / 2 + 2.01) * 1.414, 1.)
        return render_slice, req, (0, 0, 0, 0, 1, .5, 0, 0)
    if kind == LAB:
        req = LabPrewarmRequest(0, "lab", 50., size, -110, 110, -110, 110, 1.)
        return render_lab_plane, req, (-110, 110, 110, -110, 50, 0, 0, 0)
    req = LabPrewarmRequest(0, "oklab", 50., size, 0, 0, 0, 0, 1., "disc")
    params = np.zeros(2056, dtype=np.float32)
    params[4] = .5
    params[8:] = _cached_chroma_profile(.5, "oklab")
    return render_lab_plane, req, params


def _auto_threshold(device, kind=HSV):
    """Measure each family after warmup, including staging and readback."""
    # Below ~0.2 ms the fixed driver cost and scheduler jitter dominate a
    # simple square. Lab and polar conversions already cost more at 128 px.
    for size in (192 if kind == HSV else 128, 320, 640):
        draw, request, params = _probe_case(kind, size)
        cpu, gpu = [], []
        for _ in range(9):
            start = time.perf_counter()
            reference = draw(request)
            mid = time.perf_counter()
            pixels = device.render(size, size, kind, params)
            if pixels is None:
                return None
            end = time.perf_counter()
            cpu.append(mid - start)
            gpu.append(end - mid)
        expected = np.frombuffer(reference.image_bytes, np.uint8)
        actual = np.frombuffer(pixels, np.uint8)
        if expected.size != actual.size:
            raise OSError("D3D11 picker self-test failed: image size")
        # Shader rounding and antialiasing may differ at isolated edge pixels.
        diff = np.abs(expected.reshape(-1, 4)[::31].astype(np.int16)
                      - actual.reshape(-1, 4)[::31])
        if (np.percentile(diff[:, :3], 99.9) > 1 or diff[:, :3].mean() > .25
                or diff[:, 3].mean() > .5):
            raise OSError("D3D11 picker self-test failed")
        cpu_time = median(cpu[2:])
        if median(gpu[2:]) < .85 * cpu_time:
            return Calibration(size * size, cpu_time / (size * size))
    return None


class PickerRenderer:
    """One device shared across panels. Probes never hold the drawing lock."""
    _RETRY_DELAYS = (2., 10., 60.)

    def __init__(self):
        self.mode = "cpu"
        self.status = "cpu"
        self.frames = 0
        self._device = None
        self._worker = None
        self._generation = 0
        self._profiles = {}
        self._failures = 0
        self._retry_at = float("inf")
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()

    def configure(self, mode):
        mode = mode if mode in ("auto", "gpu", "cpu") else "auto"
        with self._state_lock:
            if self.mode != mode:
                self.mode = mode
                self._failures = 0
                self._restart_locked()

    def suspend(self):
        """Drop the GPU handle before sleep/display-off so wake repaints use CPU."""
        with self._state_lock:
            self._generation += 1
            self._device = None
            self._profiles = {}
            self._retry_at = float("inf")
            if self.mode != "cpu":
                self.status = "fallback"

    def resume(self):
        """A settled OS wake allows a fresh probe, even after exhausted retries."""
        with self._state_lock:
            if self.mode == "cpu" or self.status == "starting":
                return
            if self._worker is not None and self._worker.is_alive():
                return
            self._failures = 0
            self._restart_locked()

    def _restart_locked(self):
        self._generation += 1
        self._device = None
        self._profiles = {}
        self._retry_at = float("inf")
        if self.mode == "cpu":
            self.status = "cpu"
            return
        self.status = "starting"
        # Finish native calls before Python unloads ctypes and the graphics
        # library, including when a window closes during the initial probe.
        self._worker = threading.Thread(target=self._start, args=(self._generation, self.mode),
                                        name="Picker-D3D11", daemon=False)
        self._worker.start()

    def _failed_locked(self):
        self._device = None
        self.status = "fallback"
        if self._failures < len(self._RETRY_DELAYS):
            self._retry_at = time.monotonic() + self._RETRY_DELAYS[self._failures]
            self._failures += 1

    def _start(self, generation, mode):
        profiles = {}
        try:
            device = NativePicker()
            if mode == "auto":
                from pathlib import Path
                from core import config, gpu_calibration, perf_trace
                if perf_trace.ENABLED:
                    start = perf_trace.now()
                library = getattr(getattr(device, 'dll', None), '_name', None)
                key = gpu_calibration.fingerprint(library) if library else None
                if key:
                    path = Path(config.get_user_data_dir()) / 'picker-calibration.json'
                    profiles = gpu_calibration.read(path, key, Calibration)
                hit = bool(key) and profiles is not None
                if not hit:
                    profiles = {}
                    for kind in (HSV, LAB, OKLAB_DISC):
                        if generation != self._generation:
                            return
                        profile = _auto_threshold(device, kind)
                        if profile is not None:
                            profiles[kind] = profile
                    if key and generation == self._generation:
                        gpu_calibration.write(path, key, profiles)
                if perf_trace.ENABLED:
                    perf_trace.mark('picker_calibration', start, hit=hit, keyed=bool(key))
        except Exception as exc:
            from core import perf_trace
            if perf_trace.ENABLED:
                perf_trace.mark('picker_fallback', error=str(exc))
            with self._state_lock:
                if generation == self._generation:
                    self._failed_locked()
                    log.warning("GPU picker unavailable, using CPU", exc_info=True)
            return
        with self._state_lock:
            if generation != self._generation:
                return
            if mode == "auto" and not profiles:
                self.status = "cpu"
            else:
                self._profiles = profiles
                self._device = device
                self.status = "gpu"

    def wait_ready(self):
        if self._worker:
            self._worker.join(timeout=10)

    @property
    def cooling_down(self):
        now = time.monotonic()
        return self.status == "gpu" and any(p.cooldown_until > now for p in self._profiles.values())

    def backend_for(self, mode, width, height):
        """Predict the live path without starting a probe or acquiring the device."""
        if self._device is None or max(width, height) > 4096:
            return "cpu"
        if self.mode == "auto":
            profile = self._profiles.get(_family(mode))
            if (profile is None or width * height < profile.min_area
                    or time.monotonic() < profile.cooldown_until):
                return "cpu"
        return "gpu"

    def render(self, width, height, mode, params):
        if min(width, height) <= 0 or max(width, height) > 4096:
            return None
        with self._state_lock:
            device = self._device
            if device is None:
                # Retry only on demand. Never wake a sleeping GPU for a hidden panel.
                if (self.status == "fallback" and time.monotonic() >= self._retry_at
                        and not (self._worker is not None and self._worker.is_alive())):
                    self._restart_locked()
                return None
            profile = self._profiles.get(_family(mode))
            area = width * height
            if self.backend_for(mode, width, height) != "gpu":
                return None
        if not self._lock.acquire(blocking=False):
            return None
        try:
            started = time.perf_counter()
            pixels = device.render(width, height, mode, params)
            if pixels is None:
                return None
            if profile is not None:
                # Avoid oscillation on single spikes, or sending a slow large
                # texture to an even slower CPU path.
                budget = max(.007, area * profile.cpu_seconds_per_pixel * 1.2)
                slow = time.perf_counter() - started > budget
                profile.slow_frames = profile.slow_frames + 1 if slow else 0
                if profile.slow_frames >= 3:
                    profile.cooldown_until = time.monotonic() + 2.
                    profile.slow_frames = 0
            with self._state_lock:
                if device is not self._device:
                    return None
                self._failures = 0
                self.frames += 1
            return pixels
        except Exception:
            with self._state_lock:
                if device is self._device:
                    self._failed_locked()
            log.warning("GPU picker failed, retrying frame on CPU", exc_info=True)
            return None
        finally:
            self._lock.release()


renderer = PickerRenderer()
