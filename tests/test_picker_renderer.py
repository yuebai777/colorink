"""CPU fallback and native D3D11 parity for the live picker textures."""
from dataclasses import replace

import numpy as np
import pytest

from core import config
from ui import picker_renderer as pr
from ui.slice_prewarm import SlicePrewarmRequest, render_slice
from ui.lab_prewarm import LabPrewarmRequest, render_lab_plane
from .test_ringless_support import make_wheel, qapp  # noqa: F401


def test_renderer_config():
    assert config.default_hotkey_config()["pickerRenderer"] == "auto"
    for key in ("cpu", "gpu", "auto", "unknown"):
        cfg = config._sanitize_types({"pickerRenderer": key})
        assert cfg["pickerRenderer"] == ("auto" if key == "unknown" else key)


def test_native_edge_matches_numpy_without_gpu():
    from ui.color_conversions import max_chroma_array
    levels = np.linspace(100, 0, 512)[1:-1]
    for angle in np.linspace(0, 2 * np.pi, 48, endpoint=False):
        u, v = np.cos(angle), np.sin(angle)
        actual = pr.native_lab_limits(levels, u, v)
        if actual is None:
            pytest.skip("Optional native library unavailable")
        assert np.array_equal(actual, max_chroma_array(levels, u, v, "lab"))


def test_cpu_skips_device_and_failure_retries_same_frame_on_cpu(monkeypatch):
    engine = pr.PickerRenderer()
    monkeypatch.setattr(pr, "renderer", engine)
    calls = []

    class Broken:
        def render(self, *args):
            calls.append(args[:2])
            raise OSError("device removed")

    monkeypatch.setattr(pr, "NativePicker", Broken)
    req = SlicePrewarmRequest(1, "rgb-slice", 174.0, 300, 300, 257, 1, live=True)
    engine.configure("cpu")
    expected = render_slice(req)
    assert not calls
    engine.configure("gpu")
    engine.wait_ready()
    assert render_slice(req) == expected
    assert render_slice(req) == expected
    assert len(calls) == 1
    assert engine.status == "fallback"
    engine.configure("cpu")
    assert engine.status == "cpu"


def test_missing_driver_is_nonfatal(monkeypatch):
    def missing():
        raise OSError("no DX11")
    monkeypatch.setattr(pr, "NativePicker", missing)
    engine = pr.PickerRenderer()
    engine.configure("auto")
    engine.wait_ready()
    assert engine.status == "fallback"
    assert engine.render(400, 400, 0, ()) is None


def test_temporary_library_failure_does_not_poison_recovery(monkeypatch):
    from core.dcomp_grayscale import DCompGrayscaleController
    path = DCompGrayscaleController._find_dll()
    if not path:
        pytest.skip("Optional native library unavailable")
    pr._load_library.cache_clear()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(DCompGrayscaleController, "_find_dll", staticmethod(lambda: None))
            assert pr.native_lab_limits([50.], 1., 0.) is None
        assert pr.native_lab_limits([50.], 1., 0.) is not None
    finally:
        pr._load_library.cache_clear()


def test_auto_respects_measured_crossover(monkeypatch):
    class Device:
        def render(self, *args):
            return b"hardware"
    monkeypatch.setattr(pr, "NativePicker", Device)
    monkeypatch.setattr(pr, "_auto_threshold", lambda device, kind: pr.Calibration(256 ** 2, 1e-8))
    engine = pr.PickerRenderer()
    engine.configure("auto")
    engine.wait_ready()
    assert engine.render(200, 200, 0, ()) is None
    assert engine.render(512, 512, 0, ()) == b"hardware"
    engine.configure("cpu")
    assert engine.render(512, 512, 0, ()) is None


def test_auto_rejects_corrupt_pixels():
    class BadTexture:
        def render(self, width, height, *_):
            return bytes([255]) * (4 * width * height)
    with pytest.raises(OSError, match="self-test"):
        pr._auto_threshold(BadTexture())


def test_auto_uses_cpu_if_transfer_is_too_slow(monkeypatch):
    from itertools import count
    from types import SimpleNamespace
    ticks = count()
    monkeypatch.setattr(pr, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))

    class Slow:
        def render(self, width, height, *_):
            req = SlicePrewarmRequest(0, "hsv-square", 30, width, height, (width / 2 + 2) * 1.414, 1)
            return render_slice(req).image_bytes
    assert pr._auto_threshold(Slow()) is None


def test_cpu_selection_cancels_inflight_probe(monkeypatch):
    from threading import Event
    release = Event()
    monkeypatch.setattr(pr, "NativePicker", lambda: release.wait(2))
    engine = pr.PickerRenderer()
    engine.configure("gpu")
    engine.configure("cpu")
    release.set()
    engine.wait_ready()
    assert engine.status == "cpu"
    assert engine.render(512, 512, 0, ()) is None


def test_auto_calibrates_each_family_and_recovers_after_overload(monkeypatch):
    from types import SimpleNamespace
    clock = SimpleNamespace(now=0.)
    monkeypatch.setattr(pr, "time", SimpleNamespace(monotonic=lambda: clock.now,
                                                   perf_counter=lambda: clock.now))

    class Device:
        def render(self, *args):
            clock.now += .02
            return b"frame"

    thresholds = {pr.HSV: None, pr.LAB: 128**2, pr.OKLAB_DISC: 256**2}
    monkeypatch.setattr(pr, "NativePicker", Device)
    monkeypatch.setattr(pr, "_auto_threshold", lambda device, kind: (
        pr.Calibration(thresholds[kind], 1e-8) if thresholds[kind] else None))
    engine = pr.PickerRenderer()
    engine.configure("auto")
    engine.wait_ready()
    assert engine.render(400, 400, pr.HLS_TRIANGLE, ()) is None
    assert engine.render(200, 200, pr.LAB_DISC, ()) is None
    for _ in range(3):
        assert engine.render(200, 200, pr.RGB, ()) == b"frame"
    assert engine.render(200, 200, pr.RGB, ()) is None
    assert engine.render(400, 400, pr.LAB_DISC, ()) == b"frame"
    clock.now += 10.
    assert engine.render(200, 200, pr.RGB, ()) == b"frame"


def test_recovery_is_bounded_and_respects_explicit_cpu(monkeypatch):
    from types import SimpleNamespace
    clock = SimpleNamespace(now=0.)
    monkeypatch.setattr(pr, "time", SimpleNamespace(monotonic=lambda: clock.now))
    attempts = []

    def unavailable():
        attempts.append(1)
        raise OSError("device lost")

    monkeypatch.setattr(pr, "NativePicker", unavailable)
    engine = pr.PickerRenderer()
    engine.configure("gpu")
    engine.wait_ready()
    for _ in range(8):
        clock.now += 120
        engine.render(128, 128, pr.HSV, ())
        engine.wait_ready()
    assert 1 < len(attempts) <= 4
    monkeypatch.setattr(pr, "NativePicker", object)
    engine.resume()
    engine.wait_ready()
    assert engine.status == "gpu"
    engine.configure("cpu")
    engine.resume()
    assert engine.status == "cpu"


def test_large_odd_surface_readback_preserves_every_row(gpu, monkeypatch):
    monkeypatch.setattr(pr, "renderer", gpu)
    for size in (769, 1025, 129):
        req = LabPrewarmRequest(1, "lab", 54., size, -80, 80, -90, 90, 1.)
        cpu = render_lab_plane(req)
        before = gpu.frames
        live = render_lab_plane(replace(req, live=True))
        assert gpu.frames == before + 1
        a, b = [np.frombuffer(result.image_bytes, np.uint8).reshape(size, size, 4).astype(int)
                for result in (cpu, live)]
        assert np.abs(a[:, :, :3] - b[:, :, :3]).max() <= 1
        assert np.abs(a[:, :, 3] - b[:, :, 3]).mean() < .1


@pytest.fixture(scope="module")
def gpu():
    engine = pr.PickerRenderer()
    engine.configure("gpu")
    engine.wait_ready()
    if engine.status != "gpu":
        pytest.skip("D3D11 hardware unavailable")
    yield engine
    engine.configure("cpu")


def test_live_wheel_uses_gpu_after_slow_cpu_startup(qapp, gpu, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pr, "renderer", gpu)
    wheel = make_wheel(512, 512)
    wheel.set_wheel_mode("rgb-slice")
    wheel.dragging = "hue"
    wheel._slice_cost_ms = 30
    wheel._slice_cost_backend = "cpu"
    before = gpu.frames
    wheel.show()  # Hidden widgets get a synthetic resize on each grab.
    wheel.grab()
    assert gpu.frames == before + 1
    assert wheel._cached_rgb_key[-1] == 1
    wheel.grab()
    assert gpu.frames == before + 1
    wheel.close()


def test_lab_reuses_full_gpu_frame(qapp, gpu, monkeypatch):  # noqa: F811
    from ui.lab_visualizer import LabSquare
    monkeypatch.setattr(pr, "renderer", gpu)
    widget = LabSquare()
    widget.resize(300, 300)
    widget._last_full_px = widget._plane_size()
    widget._resize_settles_at = 0.
    before = gpu.frames
    widget.prerender()
    assert gpu.frames == before + 1
    assert widget._cached_img is not None
    assert not widget._prewarm_timer.isActive()


@pytest.mark.parametrize("mode", ["hsv-square", "hsl-square", "vhsv-square", "hls-triangle",
                                  "rgb-slice", "oklch-slice", "lab", "oklab", "lab-disc", "oklab-disc"])
def test_native_texture_matches_cpu(gpu, monkeypatch, mode):
    monkeypatch.setattr(pr, "renderer", gpu)
    for hue in (12.4, 64, 150, 192.1, 241, 319):
        if mode.startswith(("lab", "oklab")):
            lab = mode.split("-")[0]
            extent = 110 if lab == "lab" else .35
            req = LabPrewarmRequest(1, lab, hue / 4 + 8, 193, -extent, extent,
                                    -extent, extent, 1.25, "disc" if "-" in mode else "square")
            draw = render_lab_plane
        else:
            req = SlicePrewarmRequest(1, mode, hue, 171.5, 178.1, 137.67, 1.25)
            draw = render_slice
        cpu = draw(req)
        count = gpu.frames
        native = draw(replace(req, live=True))
        assert gpu.frames == count + 1
        assert native.image_width == cpu.image_width and native.image_height == cpu.image_height
        a, b = [np.frombuffer(x.image_bytes, np.uint8).reshape(-1, 4).astype(int) for x in (cpu, native)]
        diff = np.abs(a - b)
        assert np.percentile(diff[:, :3], 99.9) <= 1
        assert diff[:, :3].mean() < .25
        if mode.startswith(("lab", "oklab")):
            assert np.mean(diff[:, 3]) < .5
        else:
            assert native.edge_x == cpu.edge_x
