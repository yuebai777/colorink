"""Tests for the Coolorus-style SV-lock sun button, math, settings, and layout."""

import math
import os
import tempfile

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from core import config, i18n
from ui import color_conversions as cc
from ui import preview_clearance as pc
from ui.color_model import Color
from ui.color_preview_box import ColorPreviewBox
from ui.picker_panes import WheelPane
from ui.ringless_mode import RinglessConfig, resolve_ringless_layout
from ui.sv_lock import SvLockState, convert_hue, extract_sv_components, normalize_sv_lock_space
from ui.widgets.picker_icon_button import PickerIconButton


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# ── CIE LCh conversions & gamut mapping ───────────────────────────────────


def test_lch_roundtrip_in_gamut():
    for r, g, b in [(200, 90, 40), (45, 160, 120), (80, 95, 210)]:
        L, C, h = cc.rgb_to_lch(r, g, b)
        rr, gg, bb = cc.lch_to_rgb(L, C, h)
        assert abs(rr - r) < 1e-4
        assert abs(gg - g) < 1e-4
        assert abs(bb - b) < 1e-4


def test_map_lch_to_gamut_preserves_lightness_and_hue():
    Lm, Cm, hm = cc.map_lch_to_gamut(65.0, 120.0, 250.0)
    assert Lm == pytest.approx(65.0)
    assert hm == pytest.approx(250.0)
    assert Cm < 120.0
    rgb = cc.lch_to_rgb(Lm, Cm, hm)
    assert cc.is_in_gamut(*rgb)


# ── Pure SvLockState math & wide-gamut memory ─────────────────────────────


@pytest.mark.parametrize("space", ["hsv", "vhsv", "hls", "oklch", "lch"])
def test_sv_lock_preserves_components_for_in_gamut_hue_sweep(space):
    start = Color.from_space("hsv", (30.0, 45.0, 65.0))
    lock = SvLockState(enabled=True, space=space)
    lock.capture(start)
    c1_0, c2_0 = extract_sv_components(start, space)

    # Sweep to a nearby hue where mid-saturation stays well inside sRGB gamut
    out = lock.apply_hue(90.0, space, fallback_color=start)
    c1_1, c2_1 = extract_sv_components(out, space)
    assert c1_1 == pytest.approx(c1_0, abs=1e-3 if space == "oklch" else 0.1)
    assert c2_1 == pytest.approx(c2_0, abs=1e-3 if space == "oklch" else 0.1)


def test_oklch_lock_remembers_target_chroma_across_narrow_gamut_hues():
    # Vivid green in OKLCh
    start = Color.from_space("oklch", (0.78, 0.23, 145.0))
    lock = SvLockState(enabled=True, space="oklch")
    lock.capture(start)
    assert lock.anchor == pytest.approx(("oklch", 0.78, start.oklch[1]))

    # Sweep into narrow-gamut blue at high L (chroma must be clamped in output)
    blue = lock.apply_hue(255.0, "oklch", fallback_color=start)
    assert blue.oklch[0] == pytest.approx(0.78, abs=1e-6)
    assert blue.oklch[1] < start.oklch[1] - 0.03
    # Anchor MUST NOT be overwritten by clamped blue chroma
    assert lock.anchor[2] == pytest.approx(start.oklch[1])

    # Sweep back to vivid green: full target chroma returns!
    back = lock.apply_hue(145.0, "oklch", fallback_color=blue)
    assert back.oklch[0] == pytest.approx(0.78, abs=1e-6)
    assert back.oklch[1] == pytest.approx(start.oklch[1], abs=1e-4)


def test_lch_lock_remembers_target_chroma_across_narrow_gamut_hues():
    start_rgb = cc.lch_to_rgb(72.0, 72.0, 140.0)
    assert cc.is_in_gamut(*start_rgb)
    start = Color.from_rgb(*start_rgb)
    lock = SvLockState(enabled=True, space="lch")
    lock.capture(start)
    target_L, target_C = lock.anchor[1], lock.anchor[2]

    # Blue-cyan at L*=72 has much lower max chroma -> output clamps, anchor stays intact
    blue = lock.apply_hue(265.0, "lch", fallback_color=start)
    L_b, C_b, _ = cc.rgb_to_lch(*blue.rgb_float)
    assert L_b == pytest.approx(target_L, abs=0.4)
    assert C_b < target_C - 5.0
    assert lock.anchor[2] == pytest.approx(target_C)

    # Return to green -> original C* restored
    back = lock.apply_hue(140.0, "lch", fallback_color=blue)
    L_r, C_r, _ = cc.rgb_to_lch(*back.rgb_float)
    assert L_r == pytest.approx(target_L, abs=0.3)
    assert C_r == pytest.approx(target_C, abs=0.5)


def test_gray_stays_achromatic_during_hue_sweep():
    gray = Color.from_space("hsv", (20.0, 0.0, 50.0))
    lock = SvLockState(enabled=True, space="hsv")
    lock.capture(gray)

    out = lock.apply_hue(210.0, "hsv", fallback_color=gray)
    assert out.hsv[0] == pytest.approx(210.0)
    assert out.hsv[1] == pytest.approx(0.0)
    assert out.hsv[2] == pytest.approx(50.0)
    assert out.rgb == (128, 128, 128)


def test_cross_space_hue_mapping_preserves_color_family():
    # Red on HSV ring (0 deg) maps near OKLCh red (~29 deg), not magenta (0 deg)
    ok_h = convert_hue(0.0, "hsv", "oklch")
    assert 20.0 < ok_h < 40.0
    assert normalize_sv_lock_space("HSL") == "hls"
    assert normalize_sv_lock_space("invalid") == "oklch"


# ── Config schema & sanitization ──────────────────────────────────────────


def test_config_defaults_and_sanitization(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    cfg = config.load_hotkey_config()
    assert cfg["showSvLockButton"] is True
    assert cfg["svLockEnabled"] is False
    assert cfg["svLockSpace"] == "oklch"

    (tmp_path / config.HOTKEY_CFG_NAME).write_text(
        '{"showSvLockButton": "bad", "svLockSpace": "HSL", "schemaVersion": 7}',
        encoding="utf-8",
    )
    sanitized = config.load_hotkey_config()
    assert sanitized["showSvLockButton"] is True
    assert sanitized["svLockSpace"] == "hls"

    (tmp_path / config.HOTKEY_CFG_NAME).write_text(
        '{"svLockSpace": "bogus", "schemaVersion": 7}',
        encoding="utf-8",
    )
    assert config.load_hotkey_config()["svLockSpace"] == "oklch"


# ── Sun icon painting, legacy placement & ringless packing ────────────────


def test_picker_icon_button_paints_sun_in_both_states(qapp):
    btn = PickerIconButton("", icon_kind="lock:sv", circular=True)
    btn.set_circle_theme(
        bg="#ffffff",
        bar_bg="#eeeeee",
        fg="#333333",
        hover_fg="#111111",
        border="#aaaaaa",
        accent_border="#5a94e2",
    )
    btn.setCheckable(True)
    btn.resize(24, 24)
    for checked in (False, True):
        btn.setChecked(checked)
        img = QImage(24, 24, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        btn.render(p)
        p.end()
        # Corners outside the inscribed circle must remain transparent
        for cx, cy in ((0, 0), (23, 0), (0, 23), (23, 23)):
            assert img.pixelColor(cx, cy).alpha() == 0
        # Center circle + sun icon must have painted pixels
        assert img.pixelColor(12, 12).alpha() > 0


@pytest.mark.parametrize("mode", ["bottom-left", "top-left"])
def test_place_sv_lock_beside_preview_follows_transparent_tile(qapp, mode):
    box = ColorPreviewBox()
    box.position_mode = mode
    box.resize_and_position(304, 30, 700, 250, "fg")
    btn = PickerIconButton("", icon_kind="lock:sv")

    circle = (160.0, 200.0, 125.0)
    pc.place_sv_lock_beside_preview(
        btn, box, scale=1.0, bounds=(0, 30, 320, 420), circles=[circle]
    )
    tile = box._trans_tile.geometry()
    tile_right = box.x() + tile.x() + tile.width()
    assert btn.x() > tile_right
    dist = math.hypot((btn.x() + btn.width() / 2.0) - circle[0],
                      (btn.y() + btn.height() / 2.0) - circle[1])
    assert dist >= circle[2] + btn.width() / 2.0


@pytest.mark.parametrize("side", ["right", "left"])
def test_ringless_wheel_pane_packs_sv_lock_button(qapp, side):
    host = QWidget()
    host.resize(340, 360)
    pane = WheelPane(host)
    pane.setGeometry(0, 0, 340, 360)
    mode_btn = QPushButton(pane)
    mod_btn = QPushButton(pane)
    sv_btn = PickerIconButton("", host, icon_kind="lock:sv")

    pane.set_mode_button(mode_btn)
    pane.set_module_button(mod_btn)
    pane.set_ringless_extra_button(sv_btn)
    layout = resolve_ringless_layout(RinglessConfig(enabled=True, controls_side=side), True, 1.0)
    pane.set_ringless_layout(layout)
    mode_btn.show()
    mod_btn.show()
    sv_btn.show()
    pane._reposition_mode_button()

    # Non-overlapping with sibling buttons and inside control bar
    assert sv_btn.width() == 28
    assert 0 <= sv_btn.x() <= host.width() - sv_btn.width()
    assert not sv_btn.geometry().intersects(mode_btn.geometry())
    assert not sv_btn.geometry().intersects(mod_btn.geometry())


# ── End-to-end MainWindow + SettingsSidebar + FloatingWheelPage ───────────


def test_mainwindow_sv_lock_wheel_sliders_and_settings(qapp, monkeypatch):
    from unittest.mock import patch

    tmp = tempfile.mkdtemp(prefix="colorink-svlock-")
    monkeypatch.setattr(config, "get_user_data_dir", lambda: tmp)

    from ui.main_window import MainWindow

    with patch("core.memory_sync.MemorySyncThread.start"), \
         patch("core.global_hotkeys.bind_hotkey"), \
         patch("core.global_hotkeys.bind_mouse_hotkey"), \
         patch("core.global_hotkeys.unbind_all"), \
         patch.object(MainWindow, "_schedule_lab_prerender"), \
         patch("ui.color_wheel_prewarm.ColorWheelPrewarmMixin.schedule_slice_prewarm"):
        win = MainWindow()
        try:
            win.show()
            qapp.processEvents()
            win.apply_theme()
            win.resize(340, 720)
            qapp.processEvents()

            # Start with a known chromatic color in OKLCh
            init_c = Color.from_space("oklch", (0.72, 0.16, 135.0))
            win.color_state.apply(init_c)
            win._project_color(init_c, source="init")

            # Enable SV lock in OKLCh via the sun button
            win.cfg["svLockSpace"] = "oklch"
            win.sv_lock.set_space("oklch", win.color_state.current)
            win.btn_sv_lock.click()
            assert win.sv_lock.enabled is True
            assert win.btn_sv_lock.isChecked() is True
            anchor_L, anchor_C = win.sv_lock.anchor[1], win.sv_lock.anchor[2]

            # 1) Simulate outer hue ring drag on the wheel -> L and C stay locked
            wheel = win.color_wheel
            wheel.dragging = "hue"
            wheel.h = 220.0
            wheel.colorChanged.emit(0, 100, 255)
            wheel.dragging = None
            after_hue = win.color_state.current
            assert after_hue.oklch[0] == pytest.approx(anchor_L, abs=1e-4)
            assert win.sv_lock.anchor[1:] == pytest.approx((anchor_L, anchor_C))

            # 2) Simulate inner square drag -> allowed to change S/V and refreshes anchor
            wheel.dragging = "square"
            wheel.h, wheel.s, wheel.v = 220.0, 20.0, 40.0
            wheel.colorChanged.emit(*wheel.get_color())
            wheel.dragging = None
            after_square = win.color_state.current
            assert win.sv_lock.anchor[1] == pytest.approx(after_square.oklch[0], abs=1e-4)

            # 3) Switch lock space to HSV, adjust H_hsv slider -> S and V stay locked
            win.settings_sidebar.combo_sv_lock_space.setCurrentIndex(
                win.settings_sidebar.combo_sv_lock_space.findData("hsv")
            )
            assert win.sv_lock.space == "hsv"
            s_before, v_before = win.color_state.current.hsv[1], win.color_state.current.hsv[2]
            h_slider = win.slider_widgets["H_hsv"][0]
            h_slider.setValue(40)
            assert win.color_state.current.hsv[1] == pytest.approx(s_before, abs=0.5)
            assert win.color_state.current.hsv[2] == pytest.approx(v_before, abs=0.5)

            # 4) Toggle visibility in Settings -> btn_sv_lock hides and re-shows
            win.settings_sidebar.cb_show_sv_lock_btn.setChecked(False)
            assert win.cfg["showSvLockButton"] is False
            assert win.btn_sv_lock.isHidden() is True

            win.settings_sidebar.cb_show_sv_lock_btn.setChecked(True)
            assert win.cfg["showSvLockButton"] is True
            assert win.btn_sv_lock.isHidden() is False

            # 5) Bottom-left legacy layout: sun button sits beside transparent tile and clears readout
            idx_bl = win.settings_sidebar.combo_pos.findData("bottom-left")
            win.settings_sidebar.combo_pos.setCurrentIndex(idx_bl)
            qapp.processEvents()
            assert win.preview_box.position_mode == "bottom-left"
            tile = win.preview_box._trans_tile.geometry()
            assert win.btn_sv_lock.x() > win.preview_box.x() + tile.x() + tile.width()
            if win.readout_wheel.isVisible():
                assert not win.btn_sv_lock.geometry().intersects(win.readout_wheel.geometry())

            # 6) LAB page hides the wheel sun button; returning to wheel restores it
            win.toggle_picker_mode()
            qapp.processEvents()
            assert win.btn_sv_lock.isHidden() is True
            win.toggle_picker_mode()
            qapp.processEvents()
            assert win.btn_sv_lock.isHidden() is False

            # 7) Floating wheel page mirrors SV-lock button state and toggles owner
            win.float_wheel_module("hsv")
            qapp.processEvents()
            fpage = win._floating_wheel_pages["wheel.hsv"]
            assert fpage.sv_lock_btn.isHidden() is False
            assert fpage.sv_lock_btn.isChecked() is win.sv_lock.enabled
            before_enabled = win.sv_lock.enabled
            fpage.sv_lock_btn.click()
            assert win.sv_lock.enabled is (not before_enabled)
            assert win.btn_sv_lock.isChecked() is win.sv_lock.enabled
            win.settings_sidebar.cb_show_sv_lock_btn.setChecked(False)
            assert fpage.sv_lock_btn.isHidden() is True
        finally:
            win.hide()
            qapp.processEvents()


def test_new_i18n_strings_have_english_translations():
    i18n.set_language(i18n.LANG_EN)
    try:
        for text in (
            "显示明度/饱和度锁定按钮",
            "在透明色块旁（无环模式下在控制栏）显示太阳锁定按钮",
            "锁定色彩空间",
            "选择开启太阳锁定时保持明度与饱和度不变的色彩空间（OKLCh / CIE LCh / HSV / VHSV / HSL）",
            "已开启",
            "已关闭",
        ):
            assert i18n.tr(text) != text
        assert i18n.tr("锁定明度与饱和度 ({space})：{state}", space="OKLCh", state="On") != (
            "锁定明度与饱和度 (OKLCh)：On"
        )
    finally:
        i18n.set_language(i18n.LANG_ZH)
