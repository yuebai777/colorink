"""End-to-end regressions for live colour, cache lifetime and output scale."""
import numpy as np
import pytest
from PyQt6.QtCore import QPointF

from ui import lab_prewarm as lp
from ui import picker_renderer as pr
from ui.color_conversions import max_chroma_array
from ui.color_model import Color
from ui.color_session import ColorSession
from ui.lab_visualizer import LabSquare
from .test_ringless_support import make_wheel, qapp as qapp
from .test_slice_edges import _paint


@pytest.fixture(params=["cpu", "gpu"])
def engine(request, monkeypatch):
    renderer = pr.PickerRenderer()
    monkeypatch.setattr(pr, "renderer", renderer)
    renderer.configure(request.param)
    renderer.wait_ready()
    if request.param == "gpu" and renderer.status != "gpu":
        pytest.skip("D3D11 hardware unavailable")
    yield renderer
    renderer.configure("cpu")


def test_disc_pixel_matches_pick_and_cursor(qapp, engine):
    square = LabSquare()
    square.resize(404, 410)
    square.set_shape("disc")
    square.set_render_mode("oklab")
    square.set_oklab(.45, 0, 0)
    square._last_full_px = square._plane_size()
    square.prerender()
    _, left, top, _ = square.plane_geometry()
    image = square._cached_img
    for x, y in [(214, 388), (215, 389), (180, 361), (254, 232)]:
        pixel = image.pixelColor(int(x - left), int(y - top)).getRgb()[:3]
        pos = QPointF(x + .5, y + .5)
        square.handle_mouse(pos)
        assert max(abs(a - b) for a, b in zip(pixel, square.get_current_rgb())) <= 1
        assert (square._disc_ab_to_screen(square.a, square.b) - pos).manhattanLength() < 1e-6
    if engine.mode == "gpu":
        assert engine.frames == 1


@pytest.mark.parametrize("mode", ["lab", "oklab"])
def test_disc_boundary_is_continuous_and_picks_are_in_gamut(qapp, mode):
    square = LabSquare()
    square.resize(404, 410)
    square.set_render_mode(mode)
    square.set_shape("disc")
    square.set_lightness(70.)
    cx, cy, radius = square._disc_metrics()
    for angle in np.arange(0., 360., 360 / 256):
        a, b = np.cos(np.deg2rad(angle)), np.sin(np.deg2rad(angle))
        pos = QPointF(cx + a * (radius + 1), cy - b * (radius + 1))
        assert square._is_in_gamut(*square._disc_screen_to_ab(pos))
        level = .7 if mode == "oklab" else 70.
        left = lp.smoothed_boundary_chroma(mode, level, angle - 1e-7)
        right = lp.smoothed_boundary_chroma(mode, level, angle + 1e-7)
        assert left == pytest.approx(right, abs=1e-6)


def test_high_lightness_yellow_does_not_cross_out_of_gamut(qapp, engine):
    square = LabSquare()
    square.resize(404, 410)
    square.set_shape("disc")
    square.set_lightness(97.)
    square._last_full_px = square._plane_size()
    square.prerender()
    image = square._cached_img
    _, left, top, _ = square.plane_geometry()
    for x, y in [(160, 5), (159, 6), (161, 4)]:
        square.handle_mouse(QPointF(left + x + .5, top + y + .5))
        picked = square.get_current_rgb()
        pixel = image.pixelColor(x, y).getRgb()[:3]
        assert max(abs(a - b) for a, b in zip(pixel, picked)) <= 1


@pytest.mark.parametrize("mode", ["lab", "oklab"])
def test_disc_white_after_near_white_is_neutral(mode, engine):
    for level in (99.8, 100.):
        request = lp.LabPrewarmRequest(0, mode, level, 128, 0, 0, 0, 0, 1, "disc", True)
        rgba = np.frombuffer(lp.render_lab_plane(request).image_bytes, np.uint8).reshape(-1, 4)
    assert np.all(rgba[rgba[:, 3] == 255, :3] == 255)


def test_linked_oklab_preview_changes_before_worker_finishes(qapp, engine):
    square = LabSquare()
    square.resize(301, 301)
    square.set_render_mode("oklab")
    square.set_shape("disc")
    square.show()
    for level, expected in [(.2, 22), (.8, 190)]:
        square.set_oklab(level, 0, 0)
        square.grab()
        image = square._prerender_img or square._cached_img
        assert abs(image.pixelColor(image.width() // 2, image.height() // 2).red() - expected) <= 2
    square.close()


def test_near_white_pick_retains_visible_tint(qapp, engine):
    square = LabSquare()
    square.resize(404, 410)
    square.set_shape("disc")
    square.set_render_mode("oklab")
    square.set_oklab(.97, 0, 0)
    square._last_full_px = square._plane_size()
    square.prerender()
    _, left, top, _ = square.plane_geometry()
    x, y = 203, 171
    square.handle_mouse(QPointF(left + x + .5, top + y + .5))
    pixel = square._cached_img.pixelColor(x, y).getRgb()[:3]
    picked = square.get_current_rgb()
    assert max(picked) > min(picked)
    assert max(abs(a - b) for a, b in zip(pixel, picked)) <= 1
    assert Color.from_space(*square.native_color_values()).rgb == picked


def test_plane_bounds_are_shared_and_lazy(qapp):
    lp.gamut_bbox.cache_clear()
    first, second = LabSquare(), LabSquare()
    assert lp.gamut_bbox.cache_info().misses == 0
    assert first._get_display_range() == second._get_display_range()
    assert lp.gamut_bbox.cache_info().misses == 1
    second.set_render_mode("oklab")
    assert second._get_display_range() != first._get_display_range()
    assert lp.gamut_bbox.cache_info().misses == 2


@pytest.mark.parametrize("mode", ["lab", "oklab"])
@pytest.mark.parametrize("shape", ["square", "disc"])
def test_cpu_strips_keep_full_frame_pixels(monkeypatch, mode, shape):
    span = 110 if mode == "lab" else .35
    request = lp.LabPrewarmRequest(0, mode, 53., 97, -span, span, -span, span, 1., shape)
    reference = lp.render_lab_plane(request)
    monkeypatch.setattr(lp, "_GRID_CACHE_SIDE", 64)
    monkeypatch.setattr(lp, "_STRIP_PIXELS", 97 * 12)  # last strip has one row
    assert lp.render_lab_plane(request).image_bytes == reference.image_bytes


def test_small_plane_fits_between_controls(qapp):
    square = LabSquare()
    square.resize(100, 100)
    square.set_avoid_top(6)
    square.set_avoid_bottom(38)
    square.prerender()
    assert square._cached_img.width() == 56


def test_same_logical_size_new_pixel_ratio(qapp, monkeypatch):
    square = LabSquare()
    square.resize(320, 320)
    wheel = make_wheel(400, 400)
    for ratio in (1., 2., 1.25):
        for widget in (square, wheel):
            monkeypatch.setattr(widget, "devicePixelRatioF", lambda: ratio)
            monkeypatch.setattr(widget, "devicePixelRatio", lambda: ratio)
        square.prerender()
        _paint(wheel, ratio)
        assert wheel._cached_img.devicePixelRatioF() == ratio
        assert (square._cached_img or square._prerender_img).width() == round(320 * ratio)


@pytest.mark.parametrize("mode", ["hsv-square", "vhsv-square", "hsl-square"])
def test_square_slider_release_restores_full_resolution(qapp, mode):
    wheel = make_wheel(360, 360)
    wheel.set_wheel_mode(mode)
    wheel._color_session = ColorSession()
    wheel._color_session.begin_interaction()
    wheel._slice_cost_ms = 20.
    preview = _paint(wheel, 1.)
    wheel._color_session.end_interaction()
    settled = _paint(wheel, 1.)
    wheel._invalidate_slice_caches()
    full = _paint(wheel, 1.)
    assert not np.array_equal(preview, full)
    assert np.array_equal(settled, full)


@pytest.mark.parametrize("mode", ["hsv-square", "vhsv-square", "hls-triangle", "rgb-slice", "oklch-slice"])
def test_release_reuses_full_slice(qapp, mode, monkeypatch):
    wheel = make_wheel(300, 300)
    wheel.set_wheel_mode(mode)
    wheel.dragging = "hue"
    preview = _paint(wheel, 1.)
    wheel.end_drag()
    monkeypatch.setattr(wheel, "_render_slice_image", lambda *a, **kw: pytest.fail("duplicate render"))
    assert np.array_equal(preview, _paint(wheel, 1.))


def test_background_prewarm_skips_resident_full_slice(qapp, monkeypatch):
    monkeypatch.setattr(pr, "renderer", pr.PickerRenderer())
    wheel = make_wheel(300, 300)
    _paint(wheel, 1.)
    queued = []
    monkeypatch.setattr(wheel._prewarm_pool, "submit", lambda req, draw: queued.append(req.mode))
    wheel.prewarm_all_slices()
    assert "hsv-square" not in queued
    assert "rgb-slice" in queued


def test_background_delivery_survives_a_deleted_panel(qapp):
    from PyQt6 import sip
    from PyQt6.QtCore import QThread
    from PyQt6.QtTest import QTest
    from ui.picker_prewarm import PrewarmPool
    from threading import Event

    finished, failed = [], []
    panel = LabSquare()
    pool = PrewarmPool(panel)
    pool.finished.connect(lambda result: finished.append((result, QThread.currentThread())))
    pool.failed.connect(lambda error: failed.append(error[0]))
    pool.submit(10, lambda n: n * 2)
    pool.submit(0, lambda n: 1 / n)
    for _ in range(100):
        if finished and failed:
            break
        QTest.qWait(10)
    assert finished == [(20, qapp.thread())]
    assert failed == [0]

    # Close the panel with a running job and a second job still in the queue.
    started, release = Event(), Event()
    def delayed(value):
        started.set()
        release.wait(2)
        return value
    pool.submit(30, delayed)
    pool.submit(40, str)
    assert started.wait(2)
    sip.delete(panel)
    release.set()
    QTest.qWait(20)
    assert finished == [(20, qapp.thread())]


def test_slow_cpu_mode_does_not_blur_a_different_slice(qapp, monkeypatch):
    renderer = pr.PickerRenderer()
    monkeypatch.setattr(pr, "renderer", renderer)
    wheel = make_wheel(400, 400)
    wheel.dragging = "hue"
    _paint(wheel, 1.)
    wheel._slice_cost_ms = 40.
    wheel.set_wheel_mode("rgb-slice")
    assert wheel._slice_subsample() == 1


@pytest.mark.parametrize("mode", ["lab", "oklab"])
def test_native_disc_limits_match_reference(mode):
    theta = (np.arange(2048) + .5) * np.pi / 1024
    a, b = np.cos(theta), np.sin(theta)
    for level in (1., 35., 45., 92., 99.8):
        lightness = level / 100 if mode == "oklab" else level
        actual = pr.native_disc_limits(lightness, mode, a, b)
        if actual is None:
            pytest.skip("Optional native library unavailable")
        assert np.array_equal(actual, max_chroma_array(np.full(2048, lightness), a, b, mode))
