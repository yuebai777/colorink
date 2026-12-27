#!/usr/bin/env python3

"""Unit tests for :mod:`core.sai2_ui_sync` (no SAI instance required).

Covers the pure logic that was measured against a live SAI Ver.2:
mode formulas, grey/hue-undefined handling, mode detection, field packing,
and the "never raise" contract of ``SAI2UiSync.sync``.
"""

from __future__ import annotations

import colorsys
import struct

import pytest

from core import sai2_ui_sync as ui


# ── normalize_mode ────────────────────────────────────────────────────────
@pytest.mark.parametrize("value,expected", [
    (None, "auto"),
    ("", "auto"),
    ("auto", "auto"),
    ("AUTO", "auto"),
    ("vhsv", "vhsv"),
    ("VHSV", "vhsv"),
    ("hsv", "hsv"),
    ("hsl", "hsl"),
    ("hls", "hsl"),          # colorink spells it HLS
    ("HLS", "hsl"),
    (True, "auto"),
    (False, "auto"),
    ("nonsense", "auto"),
    (3, "auto"),
])
def test_normalize_mode(value, expected):
    assert ui.normalize_mode(value) == expected


# ── grey detection ────────────────────────────────────────────────────────
@pytest.mark.parametrize("rgb,expected", [
    ((0, 0, 0), True),
    ((255, 255, 255), True),
    ((128, 128, 128), True),
    ((1, 1, 1), True),
    ((255, 0, 0), False),
    ((0, 0, 1), False),
    ((10, 10, 11), False),
])
def test_is_grey(rgb, expected):
    assert ui.is_grey(rgb) is expected


# ── fields_for: HSV ───────────────────────────────────────────────────────
@pytest.mark.parametrize("mode,source,rgb,expected", [
    ("vhsv", ("vhsv", dict(h=103, s=100, v=50)), (0, 128, 0), (.50, 1, 103/60)),
    ("vhsv", ("vhsv", dict(h=127, s=46, v=1)), (0, 3, 0), (.01, .46, 127/60)),
    ("hsv", ("hsv", dict(h=127, s=46, v=1)), (1, 3, 2), (.01, .46, 127/60)),
    ("hsl", ("hls", dict(h=248, l=100, s=55)), (255, 255, 255), (1, .55, 248/60)),
    ("hsv", ("vhsv", dict(h=103, s=100, v=50)), (0, 128, 0), (.50, 1, 2)),
    ("vhsv", ("hsv", dict(h=127, s=46, v=0)), (0, 0, 0), (0, .46, 127/60)),
    ("hsl", ("vhsv", dict(h=127, s=46, v=0)), (0, 0, 0), (0, .46, 127/60)),
    ("hsv", ("hls", dict(h=248, l=100, s=55)), (255, 255, 255), (1, 0, 248/60)),
    ("vhsv", ("vhsv", dict(h=250, s=0, v=50)), (128, 128, 128), (.50, 0, 250/60)),
    ("hsv", ("hsv", dict(h=359, s=.1, v=50)), (128, 127, 127), (.50, .001, 359/60)),
])
def test_panel_uses_original_coordinates_in_its_own_mode(monkeypatch, mode, source, rgb, expected):
    panel = ui.SAI2UiSync(mode)
    writes = []
    monkeypatch.setattr(panel, "_get_controls", lambda _: {"wheel": True})
    monkeypatch.setattr(panel, "_trigger_repaint", lambda _: None)
    monkeypatch.setattr(panel, "_write_fields", lambda _, fields, grey: writes.append((fields, grey)) or True)
    assert panel.sync(None, rgb, picker_source=source)
    fields, keep_old_hue = writes[0]
    assert not keep_old_hue
    assert fields == pytest.approx(expected)
    assert ui.rgb_from_fields(mode, fields) == pytest.approx(rgb, abs=.500001)


@pytest.mark.parametrize("source", [
    None, ("rgb", dict(r=0, g=0, b=0)), ("vhsv", dict(h=103, s=100, v=50)),
    ("hsv", dict(h=90)), ("hsv", dict(h=float("nan"), s=50, v=0)),
])
def test_black_without_valid_picker_source_keeps_sai_hue(monkeypatch, source):
    panel = ui.SAI2UiSync("vhsv")
    writes = []
    monkeypatch.setattr(panel, "_get_controls", lambda _: {"wheel": True})
    monkeypatch.setattr(panel, "_trigger_repaint", lambda _: None)
    monkeypatch.setattr(panel, "_write_fields", lambda _, fields, grey: writes.append((fields, grey)) or True)
    assert panel.sync(None, (0, 0, 0), picker_source=source)
    assert writes == [((0, 0, 0), True)]


@pytest.mark.parametrize("mode,source,rgb,expected", [
    ("hsv", ("hsv", dict(h=0, s=10, v=30)), (76, 69, 69), (.3, .1, 0)),
    ("vhsv", ("vhsv", dict(h=0, s=10, v=30)), (76, 52, 52), (.3, .1, 0)),
    ("hsl", ("hls", dict(h=2, s=100, l=50)), (255, 8, 0), (.5, 1, 2/60)),
])
def test_panel_passes_native_values_unchanged_even_at_rgb_rounding_ties(mode, source, rgb, expected):
    fields, _ = ui.picker_fields(mode, rgb, source)
    assert fields == expected


def test_fields_hsv_primaries():
    assert ui.fields_for("hsv", (255, 0, 0)) == pytest.approx((1.0, 1.0, 0.0))
    assert ui.fields_for("hsv", (0, 255, 0)) == pytest.approx((1.0, 1.0, 2.0))
    assert ui.fields_for("hsv", (0, 0, 255)) == pytest.approx((1.0, 1.0, 4.0))
    assert ui.fields_for("hsv", (0, 0, 0)) == pytest.approx((0.0, 0.0, 0.0))
    assert ui.fields_for("hsv", (255, 255, 255)) == pytest.approx((1.0, 0.0, 0.0))


def test_fields_hsv_matches_colorsys():
    for rgb in ((128, 64, 32), (37, 189, 222), (204, 98, 46), (10, 240, 130)):
        r, g, b = [c / 255.0 for c in rgb]
        h, s, v = colorsys.rgb_to_hsv(r, g, b)
        assert ui.fields_for("hsv", rgb) == pytest.approx((v, s, h * 6.0))


# ── fields_for: HSL (measured: field1 = L, field2 = HSL saturation) ───────
def test_fields_hsl_measured_samples():
    # (128,61,27): L=(128+27)/510=0.303922, S=101/155=0.651613  (live-measured)
    assert ui.fields_for("hsl", (128, 61, 27)) == pytest.approx(
        (0.303922, 0.651613, 0.336634), abs=1e-6)
    # (255,128,128): L=0.750980, S=1.0
    assert ui.fields_for("hsl", (255, 128, 128)) == pytest.approx(
        (0.750980, 1.0, 0.0), abs=1e-6)
    # red: L=0.5
    assert ui.fields_for("hsl", (255, 0, 0)) == pytest.approx((0.5, 1.0, 0.0))


def test_fields_hsl_matches_colorsys():
    for rgb in ((37, 189, 222), (204, 98, 46), (128, 0, 128), (0, 128, 255)):
        r, g, b = [c / 255.0 for c in rgb]
        h, l, s = colorsys.rgb_to_hls(r, g, b)
        assert ui.fields_for("hsl", rgb) == pytest.approx((l, s, h * 6.0))


# ── fields_for: VHSV uses colorink's SAI2-exact implementation ────────────
def test_fields_vhsv_measured_samples():
    # live-measured SAI fields for VHSV mode: s=58.80818/100, v=50.19608/100
    assert ui.fields_for("vhsv", (128, 0, 0)) == pytest.approx(
        (0.5019608, 0.5880818, 0.0), abs=1e-6)
    assert ui.fields_for("vhsv", (255, 0, 0)) == pytest.approx((1.0, 1.0, 0.0))
    assert ui.fields_for("vhsv", (255, 255, 255)) == pytest.approx((1.0, 0.0, 0.0))


def test_fields_vhsv_agrees_with_color_conversions():
    from ui import color_conversions as cc
    for rgb in ((128, 0, 0), (61, 0, 0), (255, 61, 61), (195, 95, 95), (12, 200, 90)):
        h, s, v = cc.rgb_to_vhsv(*rgb)
        assert ui.fields_for("vhsv", rgb) == pytest.approx((v / 100.0, s / 100.0, h / 60.0))


def test_fields_unknown_mode_returns_none():
    assert ui.fields_for("lab", (10, 20, 30)) is None
    assert ui.fields_for("", (10, 20, 30)) is None


def test_fields_clamps_out_of_range():
    assert ui.fields_for("hsv", (300, -5, 0)) == pytest.approx(
        ui.fields_for("hsv", (255, 0, 0)))


# ── detect_mode_from ──────────────────────────────────────────────────────
def test_detect_mode_hsl_sample():
    slot = (128, 61, 27)
    assert ui.detect_mode_from(slot, ui.fields_for("hsl", slot)) == "hsl"


def test_detect_mode_hsv_sample():
    slot = (37, 189, 222)
    assert ui.detect_mode_from(slot, ui.fields_for("hsv", slot)) == "hsv"


def test_detect_mode_vhsv_sample():
    slot = (128, 0, 0)
    assert ui.detect_mode_from(slot, ui.fields_for("vhsv", slot)) == "vhsv"


def test_detect_mode_grey_returns_none():
    assert ui.detect_mode_from((128, 128, 128), (0.5, 0.0, 1.0)) is None
    assert ui.detect_mode_from((0, 0, 0), (0.0, 0.0, 0.0)) is None


def test_detect_mode_no_match_returns_none():
    assert ui.detect_mode_from((255, 0, 0), (9.9, 9.9, 9.9)) is None


def test_detect_mode_missing_input_returns_none():
    assert ui.detect_mode_from(None, (0.1, 0.2, 0.3)) is None
    assert ui.detect_mode_from((255, 0, 0), None) is None
    assert ui.detect_mode_from((255, 0, 0), (0.1, 0.2)) is None


# ── rgb_from_fields: exact inverse of fields_for ──────────────────────────
@pytest.mark.parametrize("mode", ui.MODES)
@pytest.mark.parametrize("rgb", [(186, 49, 222), (37, 189, 222), (128, 0, 0),
                                 (255, 255, 255), (10, 240, 130), (0, 0, 0)])
def test_rgb_from_fields_inverts_fields_for(mode, rgb):
    back = ui.rgb_from_fields(mode, ui.fields_for(mode, rgb))
    assert back == pytest.approx(rgb, abs=1e-6)


def test_rgb_from_fields_rejects_unknown_mode_and_short_fields():
    assert ui.rgb_from_fields("lab", (0.1, 0.2, 0.3)) is None
    assert ui.rgb_from_fields("hsv", None) is None
    assert ui.rgb_from_fields("hsv", (0.1, 0.2)) is None


# ── detect_mode_from: the live regression (SAI in HSV read as VHSV) ────────
def test_detect_mode_from_live_hsv_panel():
    """Measured on a live SAI Ver.2 whose panel was in **HSV** mode.

    The old detector compared raw field deltas against a 1e-4 tolerance, but
    SAI's slot is an 8-bit rounding of its own float colour, which alone is
    worth 0.0034 in the hue field here — so detection failed, the caller fell
    back to "vhsv", and the wheel marker was drawn on the VHSV saturation
    (0.711 instead of 0.780) while SAI was plainly in HSV.
    """
    slot = (186, 49, 222)
    fields = (0.868726, 0.779923, 4.795276)
    assert ui.detect_mode_from(slot, fields) == "hsv"
    # ...and the VHSV reading of the same fields is 16 levels off, not 1.
    back_hsv = ui.rgb_from_fields("hsv", fields)
    back_vhsv = ui.rgb_from_fields("vhsv", fields)
    assert max(abs(a - b) for a, b in zip(back_hsv, slot)) < 1.0
    assert max(abs(a - b) for a, b in zip(back_vhsv, slot)) > 10.0


def test_detect_mode_from_tolerates_the_8bit_slot_rounding():
    """SAI holds a float colour and stores its rounded 8-bit slot."""
    offsets = [(0.49, -0.49, 0.49), (-0.49, 0.49, -0.49), (0.2, 0.2, -0.2)]
    for mode in ui.MODES:
        for rgb in [(186, 49, 222), (37, 189, 222), (128, 0, 0), (10, 240, 130)]:
            for off in offsets:
                true_rgb = [c + d for c, d in zip(rgb, off)]
                fields = ui.fields_for(mode, true_rgb)
                if mode == "hsv" and rgb == (128, 0, 0):
                    # Both HSV and clipped VHSV can produce this exact red.
                    assert ui.detect_mode_from(rgb, fields) is None
                    assert ui.detect_mode_from(rgb, fields, prefer=mode) == mode
                else:
                    assert ui.detect_mode_from(rgb, fields) == mode


@pytest.mark.parametrize("mode", ui.MODES)
@pytest.mark.parametrize("rgb", [(1, 2, 3), (10, 10, 11), (200, 205, 210)])
def test_detect_mode_from_near_neutral_colours(mode, rgb):
    """Near-neutral colours are where raw field deltas blow up.

    The saturation field is extremely sensitive there (measured residual up to
    0.149 for a slot of (1, 2, 3)), so the old field-delta comparison could
    never have worked; colour-space scoring does not care.
    """
    fields = ui.fields_for(mode, rgb)
    if mode == "hsl" and rgb == (10, 10, 11):
        # HSV is within half a level here. SAI's L label settles this case.
        assert ui.detect_mode_from(rgb, fields) is None
        assert ui.detect_mode_from(rgb, fields, prefer="hsl") == "hsl"
    else:
        assert ui.detect_mode_from(rgb, fields) == mode


def test_detect_mode_fields_are_identical_once_a_channel_hits_255():
    """With V = 1 SAI's VHSV saturation collapses onto HSV's (k = 0 -> s = δ).

    Both modes then store exactly the same fields, so the marker cannot land
    anywhere else. The next colour can distinguish the two, so don't guess.
    """
    slot = (255, 254, 255)
    assert ui.fields_for("hsv", slot) == pytest.approx(ui.fields_for("vhsv", slot))
    assert ui.detect_mode_from(slot, ui.fields_for("vhsv", slot)) is None


def test_detect_mode_from_keeps_the_previous_mode_on_a_tie():
    """Two modes that describe the colour equally well must not flip-flop."""
    slot = (240, 245, 250)                    # near-neutral: HSV and VHSV agree
    fields = ui.fields_for("vhsv", slot)
    assert ui.detect_mode_from(slot, fields) is None
    assert ui.detect_mode_from(slot, fields, prefer="hsv") == "hsv"
    # A mode that is genuinely wrong is still never preferred back in.
    wrong = ui.fields_for("vhsv", (128, 0, 0))       # VHSV decisively, not a tie
    assert ui.detect_mode_from((128, 0, 0), wrong, prefer="hsv") == "vhsv"


# ── detect_mode_from_labels: SAI's own numeric read-outs ──────────────────
def test_detect_mode_from_labels_live_sample():
    # the panel showed H=288 S=078 V=087 beside R=186 G=049 B=222
    assert ui.detect_mode_from_labels(("186", "049", "222", "288", "078", "087")) == "hsv"


def test_detect_mode_from_labels_vhsv_sample():
    fields = ui.fields_for("vhsv", (128, 0, 0))
    labels = ("128", "000", "000", "000",
              "%03d" % round(fields[1] * 100), "%03d" % round(fields[0] * 100))
    assert ui.detect_mode_from_labels(labels) == "vhsv"


def test_detect_mode_from_labels_needs_a_clear_margin():
    """Coarse integers: an ambiguous reading must say nothing, not guess."""
    # H=288 S=078 V=087 reads as HSV; the same numbers read as VHSV are 16
    # levels out, so a slightly padded tolerance still separates them.
    assert ui.detect_mode_from_labels(("186", "049", "222", "288", "078", "087")) == "hsv"
    # A near-neutral colour cannot separate the modes at all.
    assert ui.detect_mode_from_labels(("100", "100", "100", "000", "000", "039")) is None


def test_detect_mode_from_labels_rejects_bad_input():
    assert ui.detect_mode_from_labels(None) is None
    assert ui.detect_mode_from_labels(("186", "049")) is None
    assert ui.detect_mode_from_labels(("x", "y", "z", "1", "2", "3")) is None
    assert ui.detect_mode_from_labels(("186", "049", "222", "", "", "")) is None


# ── read_panel_labels: pairing read-outs with their tracks ────────────────
def _fake_window(rect, text=""):
    return (0x1000 + rect[0], rect, text)


def test_read_panel_labels_pairs_each_track_with_its_readout(monkeypatch):
    windows = []
    expected = []
    for i in range(6):
        top = 900 + i * 36
        windows.append(_fake_window((67, top, 306, top + 36)))
        windows.append(_fake_window((309, top, 342, top + 23), "%03d" % (i * 11)))
        expected.append("%03d" % (i * 11))
    monkeypatch.setattr(ui, "_visible_sfl_windows", lambda pid: windows)
    assert ui.read_panel_labels(4242) == tuple(expected)


def test_read_panel_labels_returns_none_when_a_readout_is_missing(monkeypatch):
    windows = [_fake_window((67, 900 + i * 36, 306, 936 + i * 36)) for i in range(6)]
    monkeypatch.setattr(ui, "_visible_sfl_windows", lambda pid: windows)
    assert ui.read_panel_labels(4242) is None


def test_observe_uses_readouts_when_the_slot_has_gone_grey(monkeypatch):
    """A grey slot has no hue, so the fields cannot name the mode.

    SAI's read-outs are not refreshed by our writes, so they still hold the
    last colour SAI set itself — that is what recovers the mode here.
    """
    s = ui.SAI2UiSync("auto")
    fake = _FakeSync()
    fake._pid = 11
    monkeypatch.setattr(ui, "detect_mode_by_labels", lambda pid: "hsv_or_vhsv")
    monkeypatch.setattr(ui.SAI2UiSync, "_read_slot",
                        staticmethod(lambda sync: (128, 128, 128)))
    monkeypatch.setattr(ui.SAI2UiSync, "_read_fields",
                        staticmethod(lambda sync: (0.50196, 0.0, 0.0)))
    monkeypatch.setattr(ui, "read_panel_labels",
                        lambda pid: ("186", "049", "222", "288", "078", "087"))
    assert s.observe(fake) == "hsv"
    assert s._resolve_mode(fake) == "hsv"


# ── pack_field ────────────────────────────────────────────────────────────
def test_pack_field_roundtrip():
    for value in (0.0, 1.0, 0.5, 2.5, 5.999, -0.0):
        assert struct.unpack("<f", ui.pack_field(value))[0] == pytest.approx(value)


# ── SAI2UiSync: never raises, fails quietly ───────────────────────────────
class _FakeSync:
    """Stand-in for a disconnected/failed SAI2Sync."""

    _handle = None
    _pid = None
    _base = None
    _color_addr = None


def test_sync_returns_false_without_connection():
    s = ui.SAI2UiSync("hsv")
    assert s.sync(_FakeSync(), (255, 0, 0)) is False


def test_sync_returns_false_for_bad_rgb():
    s = ui.SAI2UiSync("hsv")
    assert s.sync(_FakeSync(), (1, 2)) is False
    assert s.sync(_FakeSync(), ("x", "y", "z")) is False


def test_fail_streak_disables_after_limit():
    s = ui.SAI2UiSync("hsv")
    s.max_fail_streak = 2
    for _ in range(2):
        assert s.sync(_FakeSync(), (255, 0, 0)) is False
    assert s.fail_streak >= 2
    # once the limit is reached it short-circuits without touching SAI
    assert s.sync(_FakeSync(), (255, 0, 0)) is False


def test_reset_clears_failure_state():
    s = ui.SAI2UiSync("hsv")
    s.sync(_FakeSync(), (255, 0, 0))
    assert s.fail_streak > 0
    s.reset()
    assert s.fail_streak == 0


def test_set_mode_changes_and_reports():
    s = ui.SAI2UiSync("auto")
    assert s.set_mode("hsl") is True
    assert s.mode == "hsl"
    assert s.set_mode("hsl") is False
    assert s.set_mode("HLS") is False          # alias resolves to hsl
    assert s.set_mode("vhsv") is True
    assert s.mode == "vhsv"


# ── grey equivalence: why an unknown mode is harmless ─────────────────────
@pytest.mark.parametrize("grey", [(0, 0, 0), (64, 64, 64), (128, 128, 128), (255, 255, 255)])
def test_grey_fields_identical_across_modes(grey):
    """Grey has no hue, and all three modes store the same first two fields.

    This lets us move the marker on grey without guessing a mode.
    """
    values = [ui.fields_for(mode, grey) for mode in ("vhsv", "hsv", "hsl")]
    assert all(v is not None for v in values)
    first = values[0]
    for other in values[1:]:
        assert other[0] == pytest.approx(first[0])
        assert other[1] == pytest.approx(first[1])


# ── observe(): throttling and source priority ─────────────────────────────
def test_observe_throttles_repeated_detection(monkeypatch):
    s = ui.SAI2UiSync("auto")
    calls = []
    monkeypatch.setattr(ui, "detect_mode_by_labels",
                        lambda pid: calls.append(pid) or "hsl")
    fake = _FakeSync()
    fake._pid = 4242
    assert s.observe(fake) == "hsl"
    s.observe(fake)
    s.observe(fake)
    assert len(calls) == 1                     # cached, no window walk
    s._last_observe = 0.0                      # pretend the interval elapsed
    assert s.observe(fake) == "hsl"
    assert len(calls) == 2


def test_observe_prefers_labels_over_fields(monkeypatch):
    """Labels (drawn by SAI) beat the fields, which we may have written ourselves."""
    s = ui.SAI2UiSync("auto")
    monkeypatch.setattr(ui, "detect_mode_by_labels", lambda pid: "hsl")
    fake = _FakeSync()
    fake._pid = 7
    monkeypatch.setattr(ui.SAI2UiSync, "_read_slot",
                        staticmethod(lambda sync: (128, 0, 0)))
    monkeypatch.setattr(ui.SAI2UiSync, "_read_fields",
                        staticmethod(lambda sync: ui.fields_for("vhsv", (128, 0, 0))))
    assert s.observe(fake) == "hsl"


def test_observe_uses_fields_when_labels_are_ambiguous(monkeypatch):
    s = ui.SAI2UiSync("auto")
    monkeypatch.setattr(ui, "detect_mode_by_labels", lambda pid: "hsv_or_vhsv")
    fake = _FakeSync()
    fake._pid = 8
    monkeypatch.setattr(ui.SAI2UiSync, "_read_slot",
                        staticmethod(lambda sync: (128, 0, 0)))
    monkeypatch.setattr(ui.SAI2UiSync, "_read_fields",
                        staticmethod(lambda sync: ui.fields_for("vhsv", (128, 0, 0))))
    assert s.observe(fake) == "vhsv"


def test_unknown_mode_does_not_assume_vhsv(monkeypatch):
    s = ui.SAI2UiSync("auto")
    fake = _FakeSync()
    assert s._resolve_mode(fake) is None
    writes = []
    monkeypatch.setattr(s, "_get_controls", lambda _: {"wheel": True})
    monkeypatch.setattr(s, "_trigger_repaint", lambda _: None)
    monkeypatch.setattr(s, "_write_fields", lambda _, fields, grey: writes.append(fields) or True)
    for _ in range(6):
        assert not s.sync(fake, (59, 106, 153))
    assert not writes
    assert s.fail_streak == 0
    assert s.sync(fake, (0, 0, 0), picker_source=("vhsv", dict(h=127, s=46, v=0)))
    assert writes[-1] == pytest.approx((0, .46, 127/60))
    s.set_mode("hsv")
    assert s.sync(fake, (59, 106, 153))
    assert writes[-1] == ui.fields_for("hsv", (59, 106, 153))


@pytest.mark.parametrize("actual,previous", [("hsv", "vhsv"), ("vhsv", "hsv")])
def test_auto_ignores_own_coordinates_and_uses_sai_readouts(monkeypatch, actual, previous):
    s = ui.SAI2UiSync("auto")
    fake = _FakeSync()
    fake._pid = 42
    rgb = (59, 106, 153)
    old = ui.fields_for(previous, rgb)
    s._last_fields = old
    monkeypatch.setattr(s, "_read_fields", lambda _: tuple(round(v, 7) for v in old))
    monkeypatch.setattr(s, "_read_slot", lambda _: rgb)
    monkeypatch.setattr(ui, "detect_mode_by_labels", lambda _: "hsv_or_vhsv")
    monkeypatch.setattr(ui, "read_panel_labels", lambda _: ("0",) * 6)
    assert s.observe(fake) is None
    sat = "61" if actual == "hsv" else "40"
    monkeypatch.setattr(ui, "read_panel_labels", lambda _: ("59", "106", "153", "210", sat, "60"))
    assert s.observe(fake) == actual
    fields, _ = ui.picker_fields(s._resolve_mode(fake), rgb, ("vhsv", dict(h=210, s=40, v=60)))
    assert fields[1] == pytest.approx(.613333333 if actual == "hsv" else .4)


def test_auto_does_not_learn_from_indistinguishable_modes(monkeypatch):
    s = ui.SAI2UiSync("auto")
    fake = _FakeSync()
    fake._pid = 42
    monkeypatch.setattr(ui, "detect_mode_by_labels", lambda _: "hsv_or_vhsv")
    monkeypatch.setattr(ui, "read_panel_labels", lambda _: None)
    monkeypatch.setattr(s, "_read_slot", lambda _: (255, 0, 0))
    monkeypatch.setattr(s, "_read_fields", lambda _: (1., 1., 0.))
    assert s.observe(fake) is None
    assert s._target_fields(fake, (255, 0, 0), None)[0] == (1., 1., 0.)
    assert s._target_fields(fake, (59, 106, 153), None)[0] is None
    monkeypatch.setattr(ui, "read_panel_labels", lambda _: ("59", "106", "153", "210", "40", "60"))
    assert s.observe(fake) == "vhsv"


def test_auto_switch_from_hsl_and_back_to_hsv_without_waiting(monkeypatch):
    s = ui.SAI2UiSync("auto")
    fake = _FakeSync()
    fake._pid = 42
    monkeypatch.setattr(ui, "detect_mode_by_labels", lambda _: "hsl")
    assert s.observe(fake) == "hsl"
    s._last_fields = (.5, .5, 1.)
    monkeypatch.setattr(ui, "detect_mode_by_labels", lambda _: "hsv_or_vhsv")
    monkeypatch.setattr(ui, "read_panel_labels", lambda _: None)
    monkeypatch.setattr(s, "_read_slot", lambda _: (0, 0, 0))
    monkeypatch.setattr(s, "_read_fields", lambda _: (0., 0., 1.))
    assert s.observe(fake) is None
    rgb = (59, 106, 153)
    monkeypatch.setattr(s, "_read_slot", lambda _: rgb)
    monkeypatch.setattr(s, "_read_fields", lambda _: ui.fields_for("hsv", rgb))
    assert s.observe(fake) == "hsv"
    s._last_fields = ui.fields_for("hsv", rgb)
    monkeypatch.setattr(s, "_read_fields", lambda _: ui.fields_for("vhsv", rgb))
    assert s.observe(fake) == "vhsv"
    s.reset()
    assert s._last_fields is None
    assert s._resolve_mode(fake) is None
    assert s.observe(fake) == "vhsv"


def test_auto_remembers_sai_colour_seen_before_first_black_edit(monkeypatch):
    from core.sai2_brush_link import SAI2Sync

    app = SAI2Sync()
    app.ui_refresher = None
    panel = app.ui_picker()
    rgb = (59, 106, 153)
    monkeypatch.setattr(panel, "_read_fields", lambda _: ui.fields_for("hsv", rgb))
    app.on_external_colour(rgb)
    monkeypatch.setattr(panel, "_read_fields", lambda _: (0., 0., 0.))
    monkeypatch.setattr(panel, "_read_slot", lambda _: (0, 0, 0))
    assert panel.observe(app) == "hsv"
    source = ("vhsv", dict(h=210, s=40, v=60))
    fields, _ = panel._target_fields(app, rgb, source)
    assert fields[1] == pytest.approx(.613333333)


def test_auto_does_not_pair_stale_panel_with_new_brush_after_skipped_dot(monkeypatch):
    s = ui.SAI2UiSync("auto")
    fake = _FakeSync()
    rgb = (59, 106, 153)
    monkeypatch.setattr(s, "_read_fields", lambda _: ui.fields_for("hsv", rgb))
    monkeypatch.setattr(s, "_read_slot", lambda _: (0, 0, 0))
    assert s.observe(fake) is None
    assert not s.sync(fake, rgb)
    monkeypatch.setattr(s, "_read_slot", lambda _: rgb)
    assert s.observe(fake) is None


# ── live panel-mode switching (SAI rewrites the fields) ───────────────────
def test_external_field_change_bypasses_throttle(monkeypatch):
    """A live mode switch must be noticed on the very next colour write."""
    s = ui.SAI2UiSync("auto")
    calls = []
    monkeypatch.setattr(ui, "detect_mode_by_labels",
                        lambda pid: calls.append(pid) or "hsl")
    fake = _FakeSync()
    fake._pid = 99
    assert s.observe(fake) == "hsl"          # first detection
    s._last_fields = (0.5, 1.0, 0.0)        # what we last wrote
    monkeypatch.setattr(ui.SAI2UiSync, "_read_fields",
                        staticmethod(lambda sync: (0.3, 0.6, 0.0)))
    assert s.observe(fake) == "hsl"          # re-detected despite the throttle
    assert len(calls) == 2


def test_unchanged_fields_keep_throttle(monkeypatch):
    s = ui.SAI2UiSync("auto")
    calls = []
    monkeypatch.setattr(ui, "detect_mode_by_labels",
                        lambda pid: calls.append(pid) or "hsl")
    fake = _FakeSync()
    fake._pid = 100
    assert s.observe(fake) == "hsl"
    s._last_fields = (0.5, 1.0, 0.0)
    monkeypatch.setattr(ui.SAI2UiSync, "_read_fields",
                        staticmethod(lambda sync: (0.5, 1.0, 0.0)))
    s.observe(fake)
    s.observe(fake)
    assert len(calls) == 1                   # nothing changed -> cached


def test_fields_changed_externally_without_history():
    """No baseline yet -> not treated as an external change."""
    s = ui.SAI2UiSync("auto")
    assert s._fields_changed_externally((.8, .6, 0.)) is False


# ── wiring: SAI2Sync exposes the picker synchroniser ──────────────────────
def test_sai2_sync_panel_mode_wiring():
    from core import sai2_brush_link

    s = sai2_brush_link.SAI2Sync()
    assert s.panel_mode == "auto"
    assert s.set_panel_mode("HSL") is True
    assert s.panel_mode == "hsl"
    assert s.set_panel_mode("hsl") is False
    picker = s.ui_picker()
    assert picker is not None
    assert picker.mode == "hsl"
    assert s.set_panel_mode("vhsv") is True
    assert picker.mode == "vhsv"


def test_sai2_sync_ui_picker_is_cached():
    from core import sai2_brush_link

    s = sai2_brush_link.SAI2Sync()
    assert s.ui_picker() is s.ui_picker()


# ── 2026 build compatibility tests ────────────────────────────────────────
def test_field_addresses_relative_to_color_addr():
    fake = _FakeSync()
    fake._color_addr = 0x1404786D0
    fake._base = 0x140000000
    fv, fs, fh = ui.SAI2UiSync._field_addresses(fake)
    assert fv == 0x1404786B0
    assert fs == 0x1404786B4
    assert fh == 0x1404786B8


def test_field_addresses_fallback_when_no_color_addr():
    fake = _FakeSync()
    fake._color_addr = None
    fake._base = 0x140000000
    fv, fs, fh = ui.SAI2UiSync._field_addresses(fake)
    assert fv == 0x140000000 + ui.ZONE_BASE + ui.F_V
    assert fs == 0x140000000 + ui.ZONE_BASE + ui.F_S
    assert fh == 0x140000000 + ui.ZONE_BASE + ui.F_H


def test_size_matchers_accept_both_2024_and_2026_dimensions():
    # 2024 legacy baseline
    assert ui._is_track_size(239, 36) is True
    assert ui._is_label_size(33, 23) is True
    assert ui._is_wheel_size(250, 250) is True

    # 2026 build dimensions
    assert ui._is_track_size(244, 34) is True
    assert ui._is_label_size(30, 22) is True
    assert ui._is_wheel_size(296, 249) is True

    # Rejection of completely unrelated widgets
    assert ui._is_track_size(100, 100) is False
    assert ui._is_label_size(100, 100) is False
    assert ui._is_wheel_size(244, 34) is False


def test_discover_controls_and_labels_2026(monkeypatch):
    """Simulate a 2026 build window hierarchy with 244x34 tracks and 30x22 labels."""
    mock_windows = [
        # Wheel: (left=46, top=683, right=342, bottom=932) -> 296x249
        (0x1000, (46, 683, 342, 932), ""),
        # Tracks & labels: R, G, B, H, S, V at left=64..308 (w=244, h=34), labels at left=312..342 (w=30, h=22)
        (0x1001, (64, 949, 308, 983), ""),
        (0x1002, (312, 949, 342, 971), "204"),
        (0x1003, (64, 983, 308, 1017), ""),
        (0x1004, (312, 983, 342, 1005), "162"),
        (0x1005, (64, 1017, 308, 1051), ""),
        (0x1006, (312, 1017, 342, 1039), "134"),
        (0x1007, (64, 1060, 308, 1094), ""),
        (0x1008, (312, 1060, 342, 1082), "024"),
        (0x1009, (64, 1094, 308, 1128), ""),
        (0x100A, (312, 1094, 342, 1116), "034"),
        (0x100B, (64, 1128, 308, 1162), ""),
        (0x100C, (312, 1128, 342, 1150), "080"),
    ]
    monkeypatch.setattr(ui, "_visible_sfl_windows", lambda pid: mock_windows)

    controls = ui.discover_controls(999)
    assert controls["wheel"] == 0x1000
    assert controls["tracks"]["r"] == 0x1001
    assert controls["tracks"]["g"] == 0x1003
    assert controls["tracks"]["b"] == 0x1005
    assert controls["tracks"]["h"] == 0x1007
    assert controls["tracks"]["s"] == 0x1009
    assert controls["tracks"]["v"] == 0x100B

    labels = ui.read_panel_labels(999)
    assert labels == ("204", "162", "134", "024", "034", "080")


def test_size_matchers_accept_100_and_125_percent_dpi():
    # 100% DPI (96 DPI): 2/3 of 150% reference sizes
    assert ui._is_track_size(159, 24) is True
    assert ui._is_label_size(22, 15) is True
    assert ui._is_wheel_size(167, 167) is True

    # 125% DPI (120 DPI): 5/6 of 150% reference sizes
    assert ui._is_track_size(199, 30) is True
    assert ui._is_label_size(28, 19) is True
    assert ui._is_wheel_size(208, 208) is True


def test_sync_succeeds_when_only_wheel_is_visible(monkeypatch):
    """When user hides RGB/HSV sliders in SAI2 and keeps only the color wheel open, UI sync still updates the wheel."""
    s = ui.SAI2UiSync("hsv")
    fake = _FakeSync()
    fake._handle = 0x1234
    fake._pid = 888
    fake._color_addr = 0x140308000
    fake._base = 0x140000000

    monkeypatch.setattr(ui, "_visible_sfl_windows", lambda pid: [
        (0x2000, (50, 500, 300, 750), ""),  # Only wheel visible, no slider tracks
    ])
    written = {}
    monkeypatch.setattr(ui.sai2_brush_link, "_write_memory",
                        lambda h, addr, data: written.setdefault(addr, bytes(data)) is not None)
    posted = []
    monkeypatch.setattr(ui._user32, "PostMessageW",
                        lambda hwnd, msg, wp, lp: posted.append((hwnd, msg, lp)) or 1)
    invalidated = []
    monkeypatch.setattr(ui._user32, "InvalidateRect",
                        lambda hwnd, rect, erase: invalidated.append((hwnd, erase)) or 1)

    assert s.sync(fake, (255, 0, 0)) is True
    assert list(written.keys()) == [fake._color_addr - 0x20]
    assert len(written[fake._color_addr - 0x20]) == 12
    assert len(posted) == 1
    assert posted[0][0] == 0x2000
    assert invalidated == [(0x2000, False)]


# ── verified dual-slot picker helpers ─────────────────────────────────────
class _LayoutSync:
    _handle = 0x1234
    _pid = 4321
    _color_addr = 0x140321700
    _base = 0x140000000
    _layout = None


def _picker_layout():
    from core import sai2_brush_link
    main = _LayoutSync._color_addr
    return sai2_brush_link.SAI2MemoryLayout(
        main_addr=main,
        sub_addr=main + 4,
        main_alpha_addr=main + 3,
        sub_alpha_addr=main + 7,
        main_picker_addr=main - 0x20,
        sub_picker_addr=main - 0x10,
        main_picker_alpha_addr=main - 0x14,
        sub_picker_alpha_addr=main - 0x04,
        verified_by="signature:x64-swap",
    )


def test_field_addresses_prefer_the_verified_layout():
    fake = _LayoutSync()
    fake._layout = _picker_layout()
    fv, fs, fh = ui.SAI2UiSync._field_addresses(fake)
    assert (fv, fs, fh) == (
        fake._layout.main_picker_addr,
        fake._layout.main_picker_addr + 4,
        fake._layout.main_picker_addr + 8,
    )


def test_write_picker_alpha_uses_the_verified_float_address(monkeypatch):
    from core import sai2_brush_link
    fake = _LayoutSync()
    fake._layout = _picker_layout()
    written = []

    def write(_handle, address, data):
        written.append((address, bytes(data)))
        return True

    monkeypatch.setattr(sai2_brush_link, "_write_memory", write)
    s = ui.SAI2UiSync("hsv")
    assert s.write_picker_alpha(fake, True) is True
    assert s.write_picker_alpha(fake, False) is True
    assert written == [
        (fake._layout.main_picker_alpha_addr, struct.pack("<f", 0.0)),
        (fake._layout.main_picker_alpha_addr, struct.pack("<f", 1.0)),
    ]


def test_write_picker_alpha_without_layout_is_a_noop():
    s = ui.SAI2UiSync("hsv")
    assert s.write_picker_alpha(_FakeSync(), True) is False


def test_read_main_picker_raw_reads_sixteen_bytes(monkeypatch):
    from core import sai2_brush_link
    fake = _LayoutSync()
    fake._layout = _picker_layout()
    raw = bytes(range(16))
    monkeypatch.setattr(
        sai2_brush_link, "_read_memory",
        lambda _h, address, size: raw[:size]
        if address == fake._layout.main_picker_addr else None,
    )
    s = ui.SAI2UiSync("hsv")
    assert s.read_main_picker_raw(fake) == raw


def test_read_main_picker_raw_rejects_partial_reads(monkeypatch):
    from core import sai2_brush_link
    fake = _LayoutSync()
    fake._layout = _picker_layout()
    monkeypatch.setattr(sai2_brush_link, "_read_memory",
                        lambda _h, _a, _s: b"\x00" * 8)
    s = ui.SAI2UiSync("hsv")
    assert s.read_main_picker_raw(fake) is None


def test_write_sub_picker_raw_forces_opaque_alpha(monkeypatch):
    from core import sai2_brush_link
    fake = _LayoutSync()
    fake._layout = _picker_layout()
    written = []
    monkeypatch.setattr(
        sai2_brush_link, "_write_memory",
        lambda _h, address, data: written.append((address, bytes(data))) or True,
    )
    s = ui.SAI2UiSync("hsv")
    raw = b"\x11" * 12 + b"\x22" * 4
    assert s.write_sub_picker_raw(fake, raw) is True
    assert written[0][0] == fake._layout.sub_picker_addr
    assert written[0][1][:12] == b"\x11" * 12
    assert struct.unpack("<f", written[0][1][12:16])[0] == pytest.approx(1.0)


def test_sync_sub_picker_writes_fields_and_opaque_alpha(monkeypatch):
    from core import sai2_brush_link
    fake = _LayoutSync()
    fake._layout = _picker_layout()
    written = []
    monkeypatch.setattr(
        sai2_brush_link, "_write_memory",
        lambda _h, address, data: written.append((address, bytes(data))) or True,
    )
    s = ui.SAI2UiSync("hsv")
    rgb = (128, 61, 27)
    assert s.sync_sub_picker(fake, rgb) is True
    expected = b"".join(ui.pack_field(v) for v in ui.fields_for("hsv", rgb))
    expected += ui.pack_field(1.0)
    assert written == [(fake._layout.sub_picker_addr, expected)]


# ── structural Color-panel discovery & atomic fast sync ──────────────────
def _sai2_color_panel_children(*, rgb_visible=False, hsl_mode=False):
    """Build a realistic SAI2 Color-panel direct-children list (hidden RGB/L)."""
    v_vis = not hsl_mode
    l_vis = hsl_mode
    return [
        (0x101, (1995, 344, 2235, 374), "", True),    # mode toolbar
        (0x102, (2017, 379, 2267, 629), "", True),    # real Color Wheel (250x250)
        (0x103, (1990, 634, 2294, 635), "", True),    # separator
        (0x201, (1990, 344, 1990, 344), "R", rgb_visible),
        (0x202, (2014, 600, 2253, 636), "", rgb_visible),
        (0x203, (2256, 600, 2289, 623), "012", rgb_visible),
        (0x204, (1990, 344, 1990, 344), "G", rgb_visible),
        (0x205, (2014, 636, 2253, 672), "", rgb_visible),
        (0x206, (2256, 636, 2289, 659), "201", rgb_visible),
        (0x207, (1990, 344, 1990, 344), "B", rgb_visible),
        (0x208, (2014, 672, 2253, 708), "", rgb_visible),
        (0x209, (2256, 672, 2289, 695), "066", rgb_visible),
        (0x301, (1995, 640, 2011, 663), "H", True),
        (0x302, (2014, 640, 2253, 676), "", True),
        (0x303, (2256, 640, 2289, 663), "137", True),
        (0x304, (1995, 676, 2008, 699), "S", True),
        (0x305, (2014, 676, 2253, 712), "", True),
        (0x306, (2256, 676, 2289, 699), "081", True),
        (0x307, (1995, 712, 2010, 735), "V", v_vis),
        (0x308, (2014, 712, 2253, 748), "", v_vis),
        (0x309, (2256, 712, 2289, 735), "079", v_vis),
        (0x310, (1995, 712, 2010, 735), "L", l_vis),
        (0x311, (2014, 712, 2253, 748), "", l_vis),
        (0x312, (2256, 712, 2289, 735), "042", l_vis),
    ]


def test_parse_color_panel_children_finds_wheel_and_hidden_rgb_readouts():
    panel = ui._parse_color_panel_children(_sai2_color_panel_children(rgb_visible=False), panel_hwnd=0x900)
    assert panel is not None
    assert panel["structural"] is True
    assert panel["panel"] == 0x900
    assert panel["wheel"] == 0x102
    assert panel["tracks"]["r"] == 0x202
    assert panel["tracks"]["h"] == 0x302
    assert panel["readouts"]["r"] == 0x203
    assert panel["readouts"]["g"] == 0x206
    assert panel["readouts"]["b"] == 0x209
    assert panel["readouts"]["v"] == 0x309


def test_structural_discovery_ignores_navigator_and_layer_buttons(monkeypatch):
    kids = _sai2_color_panel_children(rgb_visible=False, hsl_mode=False)
    decoy_nav = [
        (0x501, (3855, 27, 4192, 368), "", True),          # Navigator 337x341
        (0x502, (3855, 373, 4093, 409), "", True),         # Zoom track 238x36
        (0x503, (3855, 409, 4093, 445), "", True),         # Rotate track 238x36
    ]
    decoy_layer = [
        (0x601, (3594, 102, 3830, 131), "【无质感】", True),
        (0x602, (3594, 228, 3830, 257), "【无效果】", True),
    ]
    fake_pid = 777771
    ui._PANEL_CACHE.pop(fake_pid, None)
    parents = {}
    rects = {}
    texts = {}
    vis_map = {}
    for hwnd, rect, text, vis in decoy_nav:
        parents[hwnd], rects[hwnd], texts[hwnd], vis_map[hwnd] = 0x500, rect, text, vis
    for hwnd, rect, text, vis in decoy_layer:
        parents[hwnd], rects[hwnd], texts[hwnd], vis_map[hwnd] = 0x600, rect, text, vis
    for hwnd, rect, text, vis in kids:
        parents[hwnd], rects[hwnd], texts[hwnd], vis_map[hwnd] = 0x900, rect, text, vis

    monkeypatch.setattr(ui, "_all_child_windows", lambda _pid: list(parents.keys()))
    monkeypatch.setattr(ui, "_class_of", lambda _h: "sflChildWindow")
    monkeypatch.setattr(ui, "_rect_of", lambda h: rects[h])
    monkeypatch.setattr(ui, "_text_of", lambda h: texts[h])
    monkeypatch.setattr(ui._user32, "GetParent", lambda h: parents.get(h, 0))
    monkeypatch.setattr(ui._user32, "IsWindowVisible", lambda h: vis_map.get(h, False))
    monkeypatch.setattr(ui._user32, "IsWindow", lambda h: h == 0x900)

    try:
        controls = ui.discover_controls(fake_pid)
        assert controls["wheel"] == 0x102
        assert controls["tracks"]["h"] == 0x302
        assert ui.detect_mode_by_labels(fake_pid) == "hsv_or_vhsv"
        assert ui.read_panel_labels(fake_pid) == ("012", "201", "066", "137", "081", "079")

        # Flip visibility from V -> L (user switches SAI2 to HSL).
        vis_map[0x307] = False
        vis_map[0x310] = True
        assert ui.detect_mode_by_labels(fake_pid) == "hsl"
        assert ui.read_panel_labels(fake_pid) == ("012", "201", "066", "137", "081", "042")
    finally:
        ui._PANEL_CACHE.pop(fake_pid, None)


def test_fallback_discover_controls_rejects_labeled_buttons_and_keeps_three_tracks(monkeypatch):
    fake_pid = 777772
    ui._PANEL_CACHE.pop(fake_pid, None)
    monkeypatch.setattr(ui, "_discover_color_panel", lambda _pid: None)
    monkeypatch.setattr(ui, "_visible_sfl_windows", lambda _pid: [
        (0x701, (3594, 102, 3830, 131), "【无质感】"),
        (0x702, (3594, 228, 3830, 257), "【无效果】"),
        (0x703, (2014, 640, 2253, 676), ""),
        (0x704, (2014, 676, 2253, 712), ""),
        (0x705, (2014, 712, 2253, 748), ""),
        (0x706, (3855, 373, 4093, 409), ""),  # stray navigator zoom
        (0x707, (2017, 379, 2267, 629), ""),  # wheel
    ])
    controls = ui.discover_controls(fake_pid)
    assert controls["wheel"] == 0x707
    assert list(controls["tracks"].values()) == [0x703, 0x704, 0x705]


def test_write_fields_is_atomic_for_contiguous_addresses(monkeypatch):
    from core import sai2_brush_link
    fake = _LayoutSync()
    fake._layout = _picker_layout()
    writes = []
    monkeypatch.setattr(
        sai2_brush_link, "_write_memory",
        lambda _h, addr, data: writes.append((addr, bytes(data))) or True,
    )
    assert ui.SAI2UiSync._write_fields(fake, (0.75, 0.5, 2.0), grey=False) is True
    assert writes == [(fake._layout.main_picker_addr, struct.pack("<fff", 0.75, 0.5, 2.0))]

    writes.clear()
    assert ui.SAI2UiSync._write_fields(fake, (0.4, 0.0, 2.0), grey=True) is True
    assert writes == [(fake._layout.main_picker_addr, struct.pack("<ff", 0.4, 0.0))]


def test_trigger_repaint_alternates_coordinates_without_sleeping(monkeypatch):
    posted = []
    invalidated = []
    sleeps = []
    monkeypatch.setattr(ui._user32, "PostMessageW",
                        lambda hwnd, msg, wp, lp: posted.append((hwnd, msg, lp)) or 1)
    monkeypatch.setattr(ui._user32, "InvalidateRect",
                        lambda hwnd, rect, erase: invalidated.append((hwnd, erase)) or 1)
    monkeypatch.setattr(ui._user32, "IsWindowVisible", lambda h: h in (0x10, 0x20, 0x21))
    monkeypatch.setattr(ui.time, "sleep", lambda s: sleeps.append(s))

    controls = {
        "wheel": 0x10,
        "tracks": {"r": 0x30, "h": 0x20, "s": 0x21},  # r is hidden
        "structural": True,
    }
    ui.SAI2UiSync._trigger_repaint(controls)
    ui.SAI2UiSync._trigger_repaint(controls)

    assert sleeps == []
    assert len(posted) == 2
    assert posted[0][0] == 0x10 and posted[1][0] == 0x10
    assert posted[0][2] != posted[1][2]
    assert (0x30, False) not in invalidated
    assert (0x10, False) in invalidated
    assert (0x20, False) in invalidated
    assert (0x21, False) in invalidated


# ── native picker coordinate read-back (clipped V-HSV dead zone) ─────────
def test_fields_to_native_maps_vhsv_hsv_and_hsl():
    sp, coords = ui.fields_to_native("vhsv", (0.16, 0.90, 339.0 / 60.0))
    assert sp == "vhsv" and coords == pytest.approx((339.0, 90.0, 16.0))
    sp, coords = ui.fields_to_native("hsv", (0.78, 0.60, 129.0 / 60.0))
    assert sp == "hsv" and coords == pytest.approx((129.0, 60.0, 78.0))
    assert ui.fields_to_native("hls", (0.5, 0.8, 240.0 / 60.0)) is None
    sp, coords = ui.fields_to_native("hsl", (0.45, 0.80, 240.0 / 60.0))
    assert sp == "hls" and coords == pytest.approx((240.0, 45.0, 80.0))
    # Clamping and hue wrap-around
    sp, coords = ui.fields_to_native("vhsv", (1.2, -0.1, 6.5))
    assert sp == "vhsv"
    assert coords == pytest.approx((30.0, 0.0, 100.0))
    assert ui.fields_to_native("vhsv", (float("nan"), 0.5, 1.0)) is None
    assert ui.fields_to_native("vhsv", (0.5, 0.5)) is None


def test_poll_native_color_preserves_clipped_vhsv_dead_zone(monkeypatch):
    s = ui.SAI2UiSync("vhsv")
    fake = _FakeSync()
    state = {"fields": (0.16, 0.90, 339.0 / 60.0)}
    monkeypatch.setattr(ui.SAI2UiSync, "_read_fields",
                        staticmethod(lambda _sync: state["fields"]))

    # Video cases: clipped dark V-HSV corners all round-trip exactly.
    cases = [
        ((339.0, 90.0, 16.0), (41, 0, 0)),
        ((236.0, 90.0, 14.0), (0, 0, 36)),
        ((126.0, 90.0, 12.0), (0, 31, 0)),
    ]
    for (h, sat, val), rgb in cases:
        s._last_fields = None
        state["fields"] = (val / 100.0, sat / 100.0, h / 60.0)
        native, changed = s.poll_native_color(fake, rgb)
        assert native is not None
        assert native[0] == "vhsv"
        assert native[1] == pytest.approx((h, sat, val))
        assert changed is False

        # Identical re-poll stays unchanged.
        native2, changed2 = s.poll_native_color(fake, rgb)
        assert native2 == native
        assert changed2 is False

    # Move inside the exact same clipped RGB (41, 0, 0) dead zone -> changed=True.
    s._last_fields = (0.16, 0.90, 339.0 / 60.0)
    state["fields"] = (0.16, 0.60, 355.0 / 60.0)
    native3, changed3 = s.poll_native_color(fake, (41, 0, 0))
    assert native3[0] == "vhsv"
    assert native3[1] == pytest.approx((355.0, 60.0, 16.0))
    assert changed3 is True

    # Stale/mismatched picker fields must never be trusted.
    state["fields"] = (0.90, 0.90, 2.0)
    assert s.poll_native_color(fake, (41, 0, 0)) == (None, False)


def test_memory_sync_emits_picker_changed_for_same_clipped_rgb():
    from core.memory_sync import MemorySyncThread
    from core.sync_backends.base import BackendCapabilities, BaseSyncBackend

    class _StubBackend(BaseSyncBackend):
        capabilities = BackendCapabilities(mode="sai", dual_slot_write=True, transparent_write=True)

    thread = MemorySyncThread()
    thread.software_mode = "sai"
    backend = _StubBackend(thread)
    emitted = []
    thread.signals.color_changed.connect(lambda r, g, b, idx: emitted.append((r, g, b, idx)))

    # Initial poll seeds both RGB and native picker source.
    thread._process_polled_colors(backend, [{
        "r": 41, "g": 0, "b": 0, "index": 0,
        "picker_source": ("vhsv", (339.0, 90.0, 16.0)),
        "picker_changed": False,
    }])
    assert emitted == [(41, 0, 0, 0)]
    assert thread.get_external_picker_source(0, (41, 0, 0)) == ("vhsv", (339.0, 90.0, 16.0))

    # Identical re-poll is deduplicated.
    thread._process_polled_colors(backend, [{
        "r": 41, "g": 0, "b": 0, "index": 0,
        "picker_source": ("vhsv", (339.0, 90.0, 16.0)),
        "picker_changed": False,
    }])
    assert len(emitted) == 1

    # Moving inside the dead zone with identical RGB still emits and updates source.
    thread._process_polled_colors(backend, [{
        "r": 41, "g": 0, "b": 0, "index": 0,
        "picker_source": ("vhsv", (355.0, 60.0, 16.0)),
        "picker_changed": True,
    }])
    assert emitted == [(41, 0, 0, 0), (41, 0, 0, 0)]
    assert thread.get_external_picker_source(0, (41, 0, 0)) == ("vhsv", (355.0, 60.0, 16.0))

    # Duplicate picker_changed=True poll with same coordinates is deduplicated.
    thread._process_polled_colors(backend, [{
        "r": 41, "g": 0, "b": 0, "index": 0,
        "picker_source": ("vhsv", (355.0, 60.0, 16.0)),
        "picker_changed": True,
    }])
    assert len(emitted) == 2


# ── slider thumbs (-iu-rabc) and numeric readouts (-iu-lbal) ─────────────
def test_slider_values_for_modes_and_keep_hue():
    assert ui.slider_values_for("vhsv", (220, 40, 40), (0.86, 0.82, 0.0)) == {
        "r": 220, "g": 40, "b": 40, "h": 0, "s": 82, "v": 86,
    }
    assert ui.slider_values_for("hsv", (300, -5, 128), (0.504, 0.496, 359.7 / 60.0)) == {
        "r": 255, "g": 0, "b": 128, "h": 0, "s": 50, "v": 50,
    }
    assert ui.slider_values_for("hsl", (10, 20, 30), (0.42, 0.77, 4.0)) == {
        "r": 10, "g": 20, "b": 30, "h": 240, "s": 77, "l": 42,
    }
    grey = ui.slider_values_for("vhsv", (128, 128, 128), (0.50, 0.0, 2.0), keep_hue=True)
    assert "h" not in grey
    assert grey == {"r": 128, "g": 128, "b": 128, "s": 0, "v": 50}


def _make_slider_mem(hwnd, wi_addr, obj_addr, *, magic=b"-iu-rabc",
                     back_hwnd=None, back_wi=None, vmin=0, vmax=100, cur_val=50):
    wi_buf = bytearray(0x78)
    struct.pack_into("<Q", wi_buf, 0x70, obj_addr)
    obj_buf = bytearray(0x90)
    obj_buf[0:8] = magic
    struct.pack_into("<QQ", obj_buf, 0x08,
                     hwnd if back_hwnd is None else back_hwnd,
                     wi_addr if back_wi is None else back_wi)
    struct.pack_into("<ii", obj_buf, 0x7C, vmin, vmax)
    struct.pack_into("<i", obj_buf, 0x8C, cur_val)
    return {wi_addr: bytes(wi_buf), obj_addr: bytes(obj_buf)}


def test_resolve_slider_value_addr_verifies_all_four_invariants(monkeypatch):
    from core import sai2_brush_link
    hwnd, wi_addr, obj_addr = 0x2001, 0x2F30000, 0x2EA0000
    state = {"mem": _make_slider_mem(hwnd, wi_addr, obj_addr, vmax=359, cur_val=223)}
    monkeypatch.setattr(ui._user32, "GetPropW", lambda h, _name: wi_addr if h == hwnd else None)
    monkeypatch.setattr(sai2_brush_link, "_read_memory",
                        lambda _h, addr, size: state["mem"].get(addr, b"")[:size] or None)

    assert ui._resolve_slider_value_addr(1, hwnd, 359) == obj_addr + 0x8C

    for bad_kwargs in (
        {"magic": b"-iu-xxxx"},
        {"back_hwnd": 0x9999},
        {"back_wi": 0x999999},
        {"vmax": 100},
        {"cur_val": 400},
        {"cur_val": -1},
    ):
        state["mem"] = _make_slider_mem(hwnd, wi_addr, obj_addr,
                                        vmax=bad_kwargs.get("vmax", 359),
                                        cur_val=bad_kwargs.get("cur_val", 223),
                                        magic=bad_kwargs.get("magic", b"-iu-rabc"),
                                        back_hwnd=bad_kwargs.get("back_hwnd"),
                                        back_wi=bad_kwargs.get("back_wi"))
        assert ui._resolve_slider_value_addr(1, hwnd, 359) is None


def test_sync_updates_slider_thumbs_and_numeric_readouts_when_mode_resolved(monkeypatch):
    from core import sai2_brush_link

    panel = ui._parse_color_panel_children(_sai2_color_panel_children(rgb_visible=False), panel_hwnd=0x900)
    assert panel is not None
    vis = {0x900, 0x102, 0x302, 0x303, 0x305, 0x306, 0x308, 0x309}
    alive = {0x900, 0x102, *panel["tracks"].values(), *panel["readouts"].values()}

    wi_map = {}
    mem = {}
    expected_max = {"r": 255, "g": 255, "b": 255, "h": 359, "s": 100, "v": 100, "l": 100}
    for i, (ch, th) in enumerate(panel["tracks"].items()):
        wi_addr = 0x3000000 + i * 0x1000
        obj_addr = 0x4000000 + i * 0x1000
        wi_map[th] = wi_addr
        mem.update(_make_slider_mem(th, wi_addr, obj_addr, vmax=expected_max[ch], cur_val=10))

    writes = []
    texts = []
    invalidated = []
    monkeypatch.setattr(ui._user32, "GetPropW", lambda h, _name: wi_map.get(h))
    monkeypatch.setattr(ui._user32, "IsWindow", lambda h: h in alive)
    monkeypatch.setattr(ui._user32, "IsWindowVisible", lambda h: h in vis)
    monkeypatch.setattr(ui._user32, "PostMessageW", lambda *a: 1)
    monkeypatch.setattr(ui._user32, "InvalidateRect",
                        lambda h, _r, erase: invalidated.append((h, erase)) or 1)
    monkeypatch.setattr(ui._user32, "SendMessageTimeoutW",
                        lambda h, msg, _wp, text, _f, _t, _r: texts.append((h, msg, text)) or 1)
    monkeypatch.setattr(sai2_brush_link, "_read_memory",
                        lambda _h, addr, size: mem.get(addr, b"")[:size] or None)
    monkeypatch.setattr(sai2_brush_link, "_write_memory",
                        lambda _h, addr, data: writes.append((addr, bytes(data))) or True)

    fake = _FakeSync()
    fake._handle = 0x1234
    fake._pid = 42
    fake._color_addr = 0x140321700
    s = ui.SAI2UiSync("vhsv")
    s._controls = panel
    s._controls_pid = 42

    # 1) Resolved chromatic colour -> updates all 6 thumbs and 6 zero-padded readouts.
    assert s.sync(fake, (220, 40, 40)) is True
    slider_writes = {addr: struct.unpack("<i", data)[0] for addr, data in writes if len(data) == 4}
    assert len(slider_writes) == 6
    text_by_channel = {
        ch: txt for ch, rh in panel["readouts"].items()
        for h, msg, txt in texts if h == rh and msg == ui.WM_SETTEXT
    }
    assert text_by_channel["r"] == "220"
    assert text_by_channel["g"] == "040"
    assert text_by_channel["b"] == "040"
    assert set(text_by_channel) == {"r", "g", "b", "h", "s", "v"}
    # Visible readouts and visible tracks are invalidated; hidden RGB readouts are not.
    assert (panel["readouts"]["h"], True) in invalidated
    assert (panel["readouts"]["r"], True) not in invalidated
    assert (panel["tracks"]["h"], False) in invalidated

    # 2) Grey without explicit hue -> skips H thumb and H readout.
    writes.clear()
    texts.clear()
    assert s.sync(fake, (128, 128, 128)) is True
    assert panel["readouts"]["h"] not in {h for h, _, _ in texts}
    slider_writes = {addr: struct.unpack("<i", data)[0] for addr, data in writes if len(data) == 4}
    assert len(slider_writes) == 5

    # 3) Unresolved auto mode -> leaves slider thumbs and numeric readouts untouched.
    writes.clear()
    texts.clear()
    s_auto = ui.SAI2UiSync("auto")
    s_auto._controls = panel
    s_auto._controls_pid = 42
    assert s_auto.sync(fake, (128, 128, 128)) is True
    assert texts == []
    assert [data for _addr, data in writes if len(data) == 4] == []


def test_auto_mode_reads_direct_panel_mode_byte_even_on_grey_and_live_switches(monkeypatch):
    from core import sai2_brush_link

    panel = ui._parse_color_panel_children(_sai2_color_panel_children(rgb_visible=False), panel_hwnd=0x900)
    assert panel is not None
    vis = {0x900, 0x102, 0x302, 0x303, 0x305, 0x306, 0x308, 0x309}
    alive = {0x900, 0x102, *panel["tracks"].values(), *panel["readouts"].values()}

    mode_addr = 0x1403207AE
    live_mode = bytearray(b"\x00")  # starts in Mode 0 (vhsv)
    wi_map = {}
    mem = {}
    expected_max = {"r": 255, "g": 255, "b": 255, "h": 359, "s": 100, "v": 100, "l": 100}
    for i, (ch, th) in enumerate(panel["tracks"].items()):
        wi_addr = 0x3000000 + i * 0x1000
        obj_addr = 0x4000000 + i * 0x1000
        wi_map[th] = wi_addr
        mem.update(_make_slider_mem(th, wi_addr, obj_addr, vmax=expected_max[ch], cur_val=0))

    writes = []
    texts = []
    monkeypatch.setattr(ui._user32, "GetPropW", lambda h, _name: wi_map.get(h))
    monkeypatch.setattr(ui._user32, "IsWindow", lambda h: h in alive)
    monkeypatch.setattr(ui._user32, "IsWindowVisible", lambda h: h in vis)
    monkeypatch.setattr(ui._user32, "PostMessageW", lambda *a: 1)
    monkeypatch.setattr(ui._user32, "InvalidateRect", lambda *a: 1)
    monkeypatch.setattr(ui._user32, "SendMessageTimeoutW",
                        lambda h, msg, _wp, text, _f, _t, _r: texts.append((h, msg, text)) or 1)

    def fake_read(_h, addr, size):
        if addr == mode_addr:
            return bytes(live_mode[:size])
        return mem.get(addr, b"")[:size] or None

    monkeypatch.setattr(sai2_brush_link, "_read_memory", fake_read)
    monkeypatch.setattr(sai2_brush_link, "_write_memory",
                        lambda _h, addr, data: writes.append((addr, bytes(data))) or True)

    fake = _FakeSync()
    fake._handle = 0x1234
    fake._pid = 42
    fake._color_addr = 0x140321700
    fake._layout = sai2_brush_link.SAI2MemoryLayout(
        main_addr=0x140321700,
        main_picker_addr=0x1403216E0,
        panel_mode_addr=mode_addr,
    )

    s = ui.SAI2UiSync("auto")
    s._controls = panel
    s._controls_pid = 42

    # Even starting from grey (where RGB heuristics cannot distinguish HSV vs VHSV),
    # auto mode immediately resolves via panel_mode_addr and syncs brown (133, 82, 0).
    assert s.observe(fake, external_rgb=(113, 113, 113)) == "vhsv"
    assert s.sync(fake, (133, 82, 0)) is True
    ro_by_ch = {
        ch: txt for ch, rh in panel["readouts"].items()
        for h, msg, txt in texts if h == rh and msg == ui.WM_SETTEXT
    }
    assert ro_by_ch["h"] == "037"
    assert ro_by_ch["s"] == "061"  # V-HSV saturation for (133, 82, 0)
    assert ro_by_ch["v"] == "052"

    # Live switch inside SAI2: Mode 0 (vhsv) -> Mode 2 (hsv) takes effect immediately.
    texts.clear()
    live_mode[0] = 2
    assert s.sync(fake, (133, 82, 0)) is True
    ro_by_ch = {
        ch: txt for ch, rh in panel["readouts"].items()
        for h, msg, txt in texts if h == rh and msg == ui.WM_SETTEXT
    }
    assert ro_by_ch["s"] == "100"  # Standard HSV saturation for (133, 82, 0)
    assert ro_by_ch["v"] == "052"

    # Live switch inside SAI2: Mode 2 (hsv) -> Mode 1 (hsl).
    texts.clear()
    live_mode[0] = 1
    assert s.sync(fake, (133, 82, 0)) is True
    ro_by_ch = {
        ch: txt for ch, rh in panel["readouts"].items()
        for h, msg, txt in texts if h == rh and msg == ui.WM_SETTEXT
    }
    assert ro_by_ch["l"] == "026"

    # Explicit user mode still overrides the memory byte.
    s_fixed = ui.SAI2UiSync("hsv")
    assert s_fixed.observe(fake) == "hsv"
    assert s_fixed._resolve_mode(fake) == "hsv"


def test_slider_value_addr_retries_after_transient_none(monkeypatch):
    from core import sai2_brush_link

    panel = ui._parse_color_panel_children(_sai2_color_panel_children(rgb_visible=False), panel_hwnd=0x900)
    assert panel is not None
    alive = {0x900, 0x102, *panel["tracks"].values(), *panel["readouts"].values()}
    attempts = {"h": 0}
    writes = []

    def flaky_resolve(_handle, track_hwnd, _expected_max):
        if track_hwnd == panel["tracks"]["h"]:
            attempts["h"] += 1
            return None if attempts["h"] == 1 else 0x500008C
        return 0x600008C

    monkeypatch.setattr(ui, "_resolve_slider_value_addr", flaky_resolve)
    monkeypatch.setattr(ui._user32, "IsWindow", lambda h: h in alive)
    monkeypatch.setattr(ui._user32, "IsWindowVisible", lambda _h: True)
    monkeypatch.setattr(ui._user32, "InvalidateRect", lambda *a: 1)
    monkeypatch.setattr(ui._user32, "SendMessageTimeoutW", lambda *a: 1)
    monkeypatch.setattr(sai2_brush_link, "_write_memory",
                        lambda _h, addr, data: writes.append((addr, struct.unpack("<i", data)[0])) or True)

    fake = _FakeSync()
    fake._handle = 0x1234
    fields = ui.fields_for("hsv", (133, 82, 0))
    ui.SAI2UiSync._sync_sliders_and_readouts(fake, panel, "hsv", (133, 82, 0), fields, keep_hue=False)
    assert (0x500008C, 37) not in writes
    # Next sync must retry H rather than permanently caching None
    ui.SAI2UiSync._sync_sliders_and_readouts(fake, panel, "hsv", (133, 82, 0), fields, keep_hue=False)
    assert attempts["h"] == 2
    assert (0x500008C, 37) in writes


