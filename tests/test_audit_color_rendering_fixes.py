"""TDD regression tests for Workstream 2: Color Math & Rendering Hot-Path Fixes."""

from __future__ import annotations

import math
import os
import re
import struct
import warnings
from unittest.mock import patch

import numpy as np
import pytest
from PyQt6.QtCore import QPoint, QPointF, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QMouseEvent
from PyQt6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.color_model import Color, ColorState
from core.color_text_parser import parse_color_text
from core.palette_extractor import extract_palette_from_array
from core.pigment_mix import render_mixing_pad_rgb, sample_four_corners
from core import swatch_formats as sf
from ui.color_history import _SwatchCell
from ui.color_mixer import ColorMixerWidget, mix_colors_rgb_float
from ui.color_mixing_pad import DEFAULT_MIXING_PAD_CORNERS, ColorMixingPadWidget
from ui.color_session import ColorSession
from ui.color_wheel import ColorWheel
from ui.lab_visualizer import LabSquare
from ui.panels import registry
from ui.shading_ramp import ShadingRampWidget
from ui.widgets.color_value_readout import ColorValueReadout, format_readout_spec
from ui.window.color_updates import ColorUpdatesMixin

from .test_docked_lab_sync import mount
from .test_docked_wheel_sync import app, w  # noqa: F401


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _mouse_event(
    ev_type,
    pos: QPointF,
    button=Qt.MouseButton.LeftButton,
    buttons=Qt.MouseButton.LeftButton,
) -> QMouseEvent:
    return QMouseEvent(ev_type, pos, pos, button, buttons, Qt.KeyboardModifier.NoModifier)


# ─── 1. OKLab / OKLCh readout copy text <-> parse_color_text compatibility ───


def test_readout_copy_text_roundtrips_all_color_modes_through_parser():
    colors = [
        Color.from_rgb(179, 132, 189),
        Color.from_rgb(255, 40, 20),
        Color.from_rgb(10, 40, 210),
        Color.from_rgb(0, 0, 0),
        Color.from_rgb(255, 255, 255),
        Color.from_space("oklch", (0.01, 0.02, 120.0)),
        Color.from_space("oklab", (0.01, 0.01, -0.01)),
        Color.from_space("oklch", (0.0, 0.0, 0.0)),
        Color.from_space("oklch", (1.0, 0.0, 0.0)),
    ]
    color_modes = ("rgb", "hsv", "hls", "lab", "oklab", "oklch", "hex")

    for color in colors:
        for mode in color_modes:
            spec = format_readout_spec(color, mode)
            assert not re.search(r"-0(?:\.0+)?(?=[,\s)%])", spec.copy_text), (
                f"negative zero in {mode}: {spec.copy_text!r}"
            )
            parsed = parse_color_text(spec.copy_text)
            assert parsed is not None, f"parse_color_text rejected {mode} copy_text={spec.copy_text!r}"
            space, vals = parsed
            expected_space = "rgb" if mode == "hex" else mode
            assert space == expected_space
            if mode == "oklch":
                expected_L = round(color.oklch[0] * 100.0) / 100.0
                assert vals[0] == pytest.approx(expected_L, abs=1e-6), (
                    f"L mismatch for {spec.copy_text!r}: got {vals[0]} expected {expected_L}"
                )
            elif mode == "oklab":
                expected_L = round(color.oklab[0] * 100.0) / 100.0
                assert vals[0] == pytest.approx(expected_L, abs=1e-6)
                assert -0.5 <= vals[1] <= 0.5
                assert -0.5 <= vals[2] <= 0.5

    # Explicit L=1% OKLCh must NOT parse as L=1.0 (pure white).
    dark_oklch = Color.from_space("oklch", (0.01, 0.02, 120.0))
    oklch_spec = format_readout_spec(dark_oklch, "oklch")
    assert "%" in oklch_spec.copy_text
    space, vals = parse_color_text(oklch_spec.copy_text)
    assert space == "oklch"
    assert vals[0] == pytest.approx(0.01, abs=1e-6)


def test_parse_color_text_css_percent_scaling_for_lab_oklab_oklch():
    assert parse_color_text("oklch(0% 0.000 0)") == ("oklch", (0.0, 0.0, 0.0))
    sp, vals = parse_color_text("oklch(1% 0.020 120)")
    assert sp == "oklch" and vals == pytest.approx((0.01, 0.02, 120.0), abs=1e-6)
    assert parse_color_text("oklch(100% 0.000 0)") == ("oklch", (1.0, 0.0, 0.0))

    # CSS Color 4 % scaling: OKLCh C 100% = 0.4; OKLab a/b 100% = 0.4; Lab a/b 100% = 125
    sp, vals = parse_color_text("oklch(50% 50% 120)")
    assert sp == "oklch" and vals == pytest.approx((0.5, 0.2, 120.0), abs=1e-6)

    sp, vals = parse_color_text("oklab(50% 50% -25%)")
    assert sp == "oklab" and vals == pytest.approx((0.5, 0.2, -0.1), abs=1e-6)

    sp, vals = parse_color_text("lab(50% 100% -50%)")
    assert sp == "lab" and vals == pytest.approx((50.0, 125.0, -62.5), abs=1e-6)

    assert parse_color_text("lab(50% 110% 0%)") is None
    assert parse_color_text("oklab(50% 150% 0%)") is None
    assert parse_color_text("oklch(50% 150% 120)") is None
    assert parse_color_text("oklch(50% -10% 120)") is None


# ─── 2. ColorValueReadout font caching & hidden-readout skip ───


def test_readout_caches_fonts_and_avoids_redundant_size_hints(qapp):
    ro = ColorValueReadout()
    ro.show()
    qapp.processEvents()

    m1 = ro._layout_metrics(compact=False)
    m2 = ro._layout_metrics(compact=False)
    # Fonts & QFontMetricsF instances must be reused from cache.
    assert m1[7] is m2[7] and m1[8] is m2[8]
    assert m1[9] is m2[9] and m1[10] is m2[10]
    assert m1[11] is m2[11] and m1[12] is m2[12]

    m_compact = ro._layout_metrics(compact=True)
    assert m_compact[7] is not m1[7]

    c1 = Color.from_rgb(100, 150, 200)
    c2 = Color.from_rgb(10, 20, 30)
    ro.set_color(c1)

    with (
        patch.object(ro, "sizeHint", wraps=ro.sizeHint) as sh_spy,
        patch.object(ro, "update", wraps=ro.update) as upd_spy,
    ):
        # Changing color calls sizeHint at most once (not twice!).
        ro.set_color(c2)
        assert sh_spy.call_count <= 1
        assert upd_spy.call_count == 1

        # Re-setting the exact same color + hsv_override is a no-op.
        sh_spy.reset_mock()
        upd_spy.reset_mock()
        ro.set_color(c2)
        assert sh_spy.call_count == 0
        assert upd_spy.call_count == 0

    ro.close()
    ro.deleteLater()
    qapp.processEvents()


def test_project_color_skips_hidden_readouts_and_flushes_on_show(qapp):
    vis_ro = ColorValueReadout()
    hid_ro = ColorValueReadout()
    vis_ro.show()
    hid_ro.hide()
    qapp.processEvents()

    class _FakeOwner:
        def __init__(self):
            self.color_state = ColorState()
            self._SOURCE_CHANNELS = {"rgb": ("r", "g", "b")}
            self._source_space = None
            self._source_values = None
            self._current_rgb_float = (0.0, 0.0, 0.0)
            self._display_hsv_override = None

        def _color_source_dict(self, color):
            return {"r": float(color.r), "g": float(color.g), "b": float(color.b)}

        def _iter_readouts(self):
            yield vis_ro
            yield hid_ro

        def update_ui_colors(self, *args, **kwargs):
            pass

    owner = _FakeOwner()
    target = Color.from_rgb(42, 128, 210)

    with (
        patch.object(vis_ro, "set_color", wraps=vis_ro.set_color) as vis_set,
        patch.object(hid_ro, "set_color", wraps=hid_ro.set_color) as hid_set,
        patch.object(hid_ro, "update", wraps=hid_ro.update) as hid_upd,
    ):
        ColorUpdatesMixin._project_color(owner, target, source="test")
        assert vis_set.call_count == 1
        assert hid_set.call_count == 0
        assert hid_upd.call_count == 0
        # Hidden readout spec stays accurate for callers inspecting it.
        assert hid_ro.spec == vis_ro.spec

        # Showing the hidden readout flushes its deferred visual update.
        hid_ro.show()
        qapp.processEvents()
        assert hid_upd.call_count >= 1
        assert hid_ro.spec == vis_ro.spec

    vis_ro.close()
    hid_ro.close()
    vis_ro.deleteLater()
    hid_ro.deleteLater()
    qapp.processEvents()


# ─── 3. ColorMixerWidget stepped cache, row invalidation, continuous bar, hideEvent ───


def test_mixer_stepped_bar_caches_row_colors_and_invalidates_on_change(qapp):
    mixer = ColorMixerWidget()
    mixer.configure(rows=3, steps=5, color_space="oklab")
    mixer.resize(260, mixer.sizeHint().height())
    mixer.show()
    qapp.processEvents()
    mixer.grab()  # warm stepped cache

    with patch("ui.color_mixer.mix_colors_rgb_float", wraps=mix_colors_rgb_float) as spy:
        # Hover + repaint must do ZERO mix_colors_rgb_float calls.
        _, _, bar0, _ = mixer._row_rects(0)
        mixer.mouseMoveEvent(_mouse_event(
            QMouseEvent.Type.MouseMove, QPointF(bar0.center()),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
        ))
        mixer.grab()
        assert spy.call_count == 0

        # Changing one row endpoint recomputes ONLY that row (5 steps, not 15).
        mixer.set_endpoint_color(0, "left", QColor(10, 200, 30))
        mixer.grab()
        assert spy.call_count == 5

        spy.reset_mock()
        mixer.grab()
        assert spy.call_count == 0

    mixer.close()
    mixer.deleteLater()
    qapp.processEvents()


def test_mixer_hover_invalidates_only_affected_row_rect(qapp):
    mixer = ColorMixerWidget()
    mixer.configure(rows=4, steps=5, color_space="srgb")
    mixer.resize(260, mixer.sizeHint().height())
    mixer.show()
    qapp.processEvents()

    _, _, bar0, _ = mixer._row_rects(0)
    _, _, bar2, _ = mixer._row_rects(2)

    recorded_args = []
    orig_update = ColorMixerWidget.update

    def _capture_update(self_w, *args):
        recorded_args.append(args)
        return orig_update(self_w, *args)

    with patch.object(ColorMixerWidget, "update", _capture_update):
        mixer.mouseMoveEvent(_mouse_event(
            QMouseEvent.Type.MouseMove, QPointF(bar0.center()),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
        ))
        assert recorded_args, "expected update() on hover enter"
        assert all(
            len(a) == 1 and isinstance(a[0], QRect) and a[0].height() < mixer.height()
            for a in recorded_args
        ), f"expected row-scoped QRect update, got {recorded_args}"

        recorded_args.clear()
        mixer.mouseMoveEvent(_mouse_event(
            QMouseEvent.Type.MouseMove, QPointF(bar2.center()),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
        ))
        assert len(recorded_args) == 2
        assert all(
            len(a) == 1 and isinstance(a[0], QRect) and a[0].height() < mixer.height()
            for a in recorded_args
        )

    mixer.close()
    mixer.deleteLater()
    qapp.processEvents()


def test_mixer_continuous_bar_matches_mix_colors_and_avoids_setpixel(qapp, monkeypatch):
    mixer = ColorMixerWidget()
    pairs = [[[230, 50, 30], [20, 140, 220]]]

    def _forbid_setpixel(*args, **kwargs):
        raise AssertionError("QImage.setPixel loop must not be used in _bar_image()")

    monkeypatch.setattr(QImage, "setPixel", _forbid_setpixel)

    for space in ("srgb", "oklab", "lab", "oklch", "pigment"):
        mixer.configure(rows=1, steps=0, color_space=space, pairs=pairs)
        img = mixer._bar_image(0, 64)
        assert img.width() == 64 and img.height() == 1
        for px in (0, 16, 32, 48, 63):
            expected = mix_colors_rgb_float(pairs[0][0], pairs[0][1], px / 63.0, space)
            got = img.pixelColor(px, 0).getRgb()[:3]
            assert all(abs(g - round(e)) <= 1 for g, e in zip(got, expected)), (
                f"space={space} px={px}: got={got}, expected={expected}"
            )

    mixer.deleteLater()
    qapp.processEvents()


def test_mixer_hide_event_clears_drag_and_emits_interaction_finished(qapp):
    mixer = ColorMixerWidget()
    mixer.configure(rows=2, steps=0, color_space="srgb")
    mixer.resize(260, mixer.sizeHint().height())
    mixer.show()
    qapp.processEvents()

    finished = []
    mixer.interactionFinished.connect(lambda: finished.append(True))

    _, _, bar0, _ = mixer._row_rects(0)
    mixer.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, QPointF(bar0.center())))
    assert mixer._dragging_row == 0

    mixer.hide()
    qapp.processEvents()
    assert mixer._dragging_row == -1
    assert finished == [True]

    mixer.deleteLater()
    qapp.processEvents()


# ─── 4. LabSquare paintEvent loop, prewarm failure guard & drag prewarm flood ───


def test_lab_square_paint_event_no_recursive_80ms_timer_or_prewarm_spam(qapp, monkeypatch):
    sq = LabSquare()
    sq.resize(240, 240)
    sq._render_cost_per_px = 0.05  # forces low-res prerender (gen_size < full_px)
    sq.show()
    qapp.processEvents()

    singleshot_calls = []
    monkeypatch.setattr(QTimer, "singleShot", lambda ms, fn: singleshot_calls.append(ms))
    submit_calls = []
    monkeypatch.setattr(sq._prewarm_pool, "submit", lambda req, fn: submit_calls.append(req))

    sq._invalidate_full_cache()
    sq.grab()
    sq.grab()

    assert 80 not in singleshot_calls, f"paintEvent scheduled recursive 80ms timer: {singleshot_calls}"
    sq.close()
    sq.deleteLater()
    qapp.processEvents()


def test_lab_square_prewarm_failure_backoff_prevents_retry_loop(qapp, monkeypatch):
    sq = LabSquare()
    sq.resize(240, 240)
    sq._render_cost_per_px = 0.05
    sq.show()
    qapp.processEvents()

    submit_calls = []

    def _always_fail(req, _fn):
        submit_calls.append(req)
        sq._on_prewarm_failed((req, "boom"))

    monkeypatch.setattr(sq._prewarm_pool, "submit", _always_fail)

    sq._invalidate_full_cache()
    sq.grab()
    sq.prewarm_full()
    sq.schedule_full_prewarm(0)
    sq.grab()
    sq.prewarm_full()

    assert len(submit_calls) == 1, f"expected failure guard to stop retries for same key, got {len(submit_calls)}"
    sq.close()
    sq.deleteLater()
    qapp.processEvents()


def test_lab_square_defers_full_prewarm_during_active_lightness_drag(qapp, monkeypatch):
    sq = LabSquare()
    session = ColorSession()
    sq._color_session = session
    sq.resize(240, 240)
    sq._render_cost_per_px = 0.05  # forces low-res interactive preview
    sq.show()
    qapp.processEvents()

    submitted = []
    monkeypatch.setattr(sq._prewarm_pool, "submit", lambda req, fn: submitted.append(req.lightness))

    session.begin_interaction()
    for level in (40.0, 45.0, 50.0, 55.0, 60.0):
        sq.set_lightness(level)
        sq.grab()
        qapp.processEvents()

    assert submitted == [], f"full-res prewarm flooded during active drag: {submitted}"

    session.end_interaction()
    sq.grab()
    qapp.processEvents()
    # Flush single-shot timer if delay_ms == 0
    if sq._prewarm_timer.isActive():
        sq._prewarm_timer.stop()
        sq.prewarm_full()

    assert submitted == [60.0], f"expected single settled full-res prewarm after drag, got {submitted}"
    sq.close()
    sq.deleteLater()
    qapp.processEvents()


# ─── 5. update_ui_colors() visibility gating & _SwatchCell no-op guard ───


def test_swatch_cell_set_color_noop_when_unchanged(qapp):
    cell = _SwatchCell()
    cell.set_color(QColor(10, 20, 30))

    with patch.object(cell, "update", wraps=cell.update) as upd_spy:
        cell.set_color(QColor(10, 20, 30))
        assert upd_spy.call_count == 0

        cell.set_color(QColor(10, 20, 31))
        assert upd_spy.call_count == 1

    cell.deleteLater()
    qapp.processEvents()


def test_update_oklch_slider_gradients_skips_when_hidden_and_flushes_on_show(w):  # noqa: F811
    oklch_box = w.slider_containers["OKLCh"]
    l_slider = w.slider_widgets["L_oklch"][0]

    w._project_color(w.color_state.set_from("rgb", (200, 45, 60)), source="picker")
    w._apply_deferred_color_updates()
    old_stops = list(l_slider.gradient_colors)

    oklch_box.hide()
    assert not w._is_slider_group_visible("OKLCh")

    with patch.object(l_slider, "set_gradient", wraps=l_slider.set_gradient) as grad_spy:
        w._project_color(w.color_state.set_from("rgb", (33, 176, 91)), source="picker")
        w._apply_deferred_color_updates()
        w._update_oklch_slider_gradients()
        assert grad_spy.call_count == 0
        assert "OKLCh" in w._dirty_slider_groups()

        oklch_box.show()
        assert grad_spy.call_count >= 1
        assert "OKLCh" not in w._dirty_slider_groups()
        assert list(l_slider.gradient_colors) != old_stops


def test_shading_ramp_skips_hidden_sync_and_flushes_on_show(w):  # noqa: F811
    ramp_box = w.slider_containers["ShadingRamp"]
    ramp_box.show()
    w._project_color(w.color_state.set_from("rgb", (200, 90, 70)), source="picker")
    before = w.shading_ramp.steps_rgb()

    ramp_box.hide()
    with patch.object(w.shading_ramp, "sync_external_color", wraps=w.shading_ramp.sync_external_color) as sync_spy:
        w._project_color(w.color_state.set_from("rgb", (25, 195, 130)), source="picker")
        assert sync_spy.call_count == 0
        assert w.shading_ramp.steps_rgb() == before

    ramp_box.show()
    mid = len(w.shading_ramp.steps_rgb()) // 2
    assert w.shading_ramp.steps_rgb()[mid] == (25, 195, 130)


def test_hidden_standalone_lab_page_skips_update_and_flushes_on_show(w):  # noqa: F811
    host = mount(w, registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID)
    lab = host.widget_for(registry.LAB_FLOAT_ID)
    ok = host.widget_for(registry.OKLAB_FLOAT_ID)
    assert lab.isVisible() and not ok.isVisible()

    target = w.color_state.set_from("oklab", (0.62, 0.08, -0.05))
    with patch.object(ok, "_sync_lab_from_owner", wraps=ok._sync_lab_from_owner) as ok_sync:
        w._project_color(target, source="picker")
        assert ok_sync.call_count == 0

        host.select_drop_page(registry.OKLAB_FLOAT_ID)
        assert ok.isVisible()
        assert ok_sync.call_count >= 1
        assert ok.lab_square.native_color_values()[1] == pytest.approx(target.oklab, abs=2e-4)


# ─── 6. Color math & widget boundary fixes ───


def test_swatch_formats_non_finite_floats_in_clamp_and_ase():
    for bad in (float("nan"), float("inf"), float("-inf")):
        assert sf._clamp01(bad) == 0.0
        assert sf._clamp_byte(bad) == 0

    def _entry(name: str, model: bytes, payload: bytes) -> bytes:
        nb = (name + "\x00").encode("utf-16-be")
        body = struct.pack(">H", len(nb) // 2) + nb + model + payload + struct.pack(">H", 2)
        return struct.pack(">HI", 0x0001, len(body)) + body

    bad_rgb = _entry("NaN RGB", b"RGB ", struct.pack(">fff", float("nan"), 0.5, 0.5))
    bad_lab = _entry("Inf LAB", b"LAB ", struct.pack(">fff", float("inf"), 0.0, 0.0))
    bad_cmyk = _entry("NaN CMYK", b"CMYK", struct.pack(">ffff", 0.0, float("nan"), 0.0, 0.0))
    bad_gray = _entry("Inf Gray", b"Gray", struct.pack(">f", float("-inf")))
    good_rgb = _entry("Valid", b"RGB ", struct.pack(">fff", 12 / 255.0, 34 / 255.0, 56 / 255.0))
    raw = b"ASEF" + struct.pack(">HHI", 1, 0, 5) + bad_rgb + bad_lab + bad_cmyk + bad_gray + good_rgb

    groups = sf.parse_ase(raw)
    assert len(groups) == 1
    assert [c["rgb"] for c in groups[0]["colors"]] == [[12, 34, 56]]


@pytest.mark.parametrize("space", ["pigment", "oklab", "srgb"])
def test_sample_four_corners_matches_render_mixing_pad_stepped_boundaries(space):
    corners = DEFAULT_MIXING_PAD_CORNERS
    grid_size = 5
    img = render_mixing_pad_rgb(corners, 100, 100, space=space, grid_size=grid_size)

    # u=0.15, v=0.15 lies in cell (0, 0) [0.0, 0.2) — old round() wrongly sampled cell (1, 1)!
    for u, v in ((0.15, 0.15), (0.35, 0.15), (0.85, 0.85), (0.05, 0.75)):
        sampled = sample_four_corners(corners, u, v, space=space, grid_size=grid_size)
        px = img[min(99, int(v * 100)), min(99, int(u * 100))]
        assert all(abs(round(s) - int(p)) <= 1 for s, p in zip(sampled, px)), (
            f"space={space} uv=({u},{v}): sampled={sampled}, rendered={tuple(int(x) for x in px)}"
        )


def test_mixing_pad_stepped_marker_centered_hidpi_image_and_hide_drag_cleanup(qapp, monkeypatch):
    pad = ColorMixingPadWidget()
    pad.configure(stepped=True, grid_size=5, color_space="srgb")
    pad.resize(200, 200)
    pad.show()
    qapp.processEvents()

    picked = []
    finished = []
    pad.color_picked.connect(lambda r, g, b: picked.append((round(r), round(g), round(b))))
    pad.interactionFinished.connect(lambda: finished.append(True))

    # Click inside cell (0, 0) but outside the corner swatch rect (which ends around 22px).
    pad._pick_field(QPointF(30.0, 30.0))
    assert pad._active_uv == pytest.approx((0.1, 0.1), abs=1e-6)
    assert picked[-1] == DEFAULT_MIXING_PAD_CORNERS[0]

    # HiDPI DPR rendering
    monkeypatch.setattr(pad, "devicePixelRatioF", lambda: 2.0)
    pad._invalidate_cache()
    img = pad._ensure_image(100, 80)
    assert img.width() == 200
    assert img.height() == 160
    assert img.devicePixelRatio() == pytest.approx(2.0)

    # hideEvent clears active drag and emits interactionFinished
    pad.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, QPointF(100.0, 100.0)))
    assert pad._dragging is True
    pad.hide()
    qapp.processEvents()
    assert pad._dragging is False
    assert finished == [True]

    pad.deleteLater()
    qapp.processEvents()


def test_shading_ramp_index_at_respects_gap_and_hide_clears_drag(qapp):
    ramp = ShadingRampWidget()
    ramp.configure(steps=9)
    ramp.apply_theme("#202020", "#555555", "#eeeeee", scale=2.0)
    ramp.resize(120, 36)
    ramp.show()
    qapp.processEvents()

    for i in range(9):
        rect = ramp._swatch_rect(i)
        assert ramp._index_at(rect.left() + 0.2) == i, f"left edge mismatch for swatch {i}"
        assert ramp._index_at(rect.center().x()) == i, f"center mismatch for swatch {i}"
        assert ramp._index_at(rect.right() - 0.2) == i, f"right edge mismatch for swatch {i}"

    finished = []
    ramp.interactionFinished.connect(lambda: finished.append(True))
    ramp.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, QPointF(20.0, 18.0)))
    assert ramp._dragging is True
    ramp.hide()
    qapp.processEvents()
    assert ramp._dragging is False
    assert finished == [True]

    ramp.deleteLater()
    qapp.processEvents()


def test_color_model_from_space_oklch_preserves_explicit_achromatic_hue():
    c = Color.from_space("oklch", (0.5, 0.0, 210.0), hue_oklch=45.0)
    assert c.oklch[2] == pytest.approx(210.0)

    st = ColorState()
    st.set_from("oklch", (0.5, 0.15, 45.0))
    gray_oklch = st.set_from("oklch", (0.5, 0.0, 210.0))
    assert gray_oklch.oklch[2] == pytest.approx(210.0)

    # Non-oklch gray must still fall back to remembered hue_oklch.
    gray_rgb = Color.from_space("rgb", (128, 128, 128), hue_oklch=45.0)
    assert gray_rgb.oklch[2] == pytest.approx(45.0)


def test_handle_hue_drag_computes_snapped_hue_before_invalidating_caches(qapp):
    wheel = ColorWheel()
    wheel.cfg["flipColorWheelHorizontally"] = False
    wheel.resize(400, 400)
    wheel.set_wheel_mode("hsv-square")
    wheel.set_hsv(30.0, 50.0, 80.0)
    cx, cy, _, outer, inner, _ = wheel.get_wheel_geometry()
    radius = (outer + inner) / 2.0

    def _pt_for_hue(h_deg: float) -> tuple[float, float]:
        ang = math.radians(30.0 + h_deg)
        return cx + radius * math.cos(ang), cy - radius * math.sin(ang)

    wheel.dragging = "hue"
    px1, py1 = _pt_for_hue(32.0)  # snaps to 30.0
    wheel.handle_hue_drag(px1, py1, cx, cy, snap_deg=15.0)
    assert wheel._drag_ring_hue == pytest.approx(30.0)

    with patch.object(wheel, "_invalidate_slice_caches", wraps=wheel._invalidate_slice_caches) as inv_spy:
        px2, py2 = _pt_for_hue(36.0)  # still snaps to 30.0
        wheel.handle_hue_drag(px2, py2, cx, cy, snap_deg=15.0)
        assert inv_spy.call_count == 0

        px3, py3 = _pt_for_hue(44.0)  # snaps to 45.0
        wheel.handle_hue_drag(px3, py3, cx, cy, snap_deg=15.0)
        assert inv_spy.call_count == 1

    wheel.end_drag()
    wheel.deleteLater()
    qapp.processEvents()


def test_palette_extractor_sanitizes_nan_and_inf_without_warnings():
    img = np.full((16, 16, 3), [0.8, 0.2, 0.1], dtype=np.float32)
    img[0, 0] = [np.nan, np.inf, -np.inf]
    img[0, 1] = [np.nan, np.nan, np.nan]

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        swatches = extract_palette_from_array(img, count=5, seed=0)

    runtime_warns = [x for x in caught if issubclass(x.category, RuntimeWarning)]
    assert not runtime_warns, f"unexpected RuntimeWarnings: {[str(x.message) for x in runtime_warns]}"
    assert swatches
    # Finite [0, 1] pixels must still scale by 255 despite +inf present.
    assert any(
        abs(s.rgb[0] - 204) <= 1 and abs(s.rgb[1] - 51) <= 1 and abs(s.rgb[2] - 26) <= 1
        for s in swatches
    ), f"expected scaled (204, 51, 26) in {[s.rgb for s in swatches]}"

    all_nan = np.full((8, 8, 3), np.nan, dtype=np.float32)
    with warnings.catch_warnings(record=True) as caught2:
        warnings.simplefilter("always")
        swatches2 = extract_palette_from_array(all_nan, count=5, seed=0)

    runtime_warns2 = [x for x in caught2 if issubclass(x.category, RuntimeWarning)]
    assert not runtime_warns2
    assert len(swatches2) == 1 and swatches2[0].rgb == (0, 0, 0)
