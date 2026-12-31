"""Tests for the Coolorus-style SV-lock sun button, math, settings, and layout."""

import math
import os
import tempfile

import pytest
from PyQt6.QtCore import QEvent, QThreadPool, QTimer
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from core import config, i18n
from ui import color_conversions as cc
from ui import preview_clearance as pc
from ui.color_model import Color
from ui.color_preview_box import ColorPreviewBox
from ui.picker_panes import WheelPane
from ui.ringless_mode import RinglessConfig, resolve_ringless_layout
from ui.sv_lock import (
    SV_LOCK_SPACES,
    SvLockState,
    convert_hue,
    extract_sv_components,
    normalize_sv_lock_space,
)
from ui.widgets.picker_icon_button import PickerIconButton


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _dispose_main_window(app, win):
    """Finish pending renders and delete UI while Qt and service patches are live."""
    app.removeEventFilter(win)
    for timer in win.findChildren(QTimer):
        timer.stop()
    win.hide()
    app.processEvents()
    for top in app.topLevelWidgets():
        for pool in top.findChildren(QThreadPool):
            assert pool.waitForDone(10000)
    win.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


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


@pytest.mark.parametrize("space", ["oklch", "lch"])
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
    lock = SvLockState(enabled=True, space="oklch")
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
    assert SV_LOCK_SPACES == ("oklch", "lch")
    assert convert_hue(12, "HSL", "hsv") == 12
    for old in ("HSL", "hls", "hsv", "vhsv"):
        assert normalize_sv_lock_space(old) == "oklch"
        assert SvLockState(space=old).space == "oklch"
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
    assert sanitized["svLockSpace"] == "oklch"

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
    assert btn.width() == btn.height() == 24  # independent of capsule thickness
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

            # 3) HSV stays available as a hue source under a CIELAB lock.
            props = win.settings_sidebar.workspace_properties("layout", win.settings_sidebar)
            combo = props.combo_sv_lock_space
            assert [combo.itemText(i) for i in range(combo.count())] == ["OKLCh", "CIELAB"]
            combo.setCurrentIndex(combo.findData("lch"))
            assert win.sv_lock.space == "lch"
            assert "CIELAB" in win.btn_sv_lock.toolTip()
            assert win.swatch_bar.btn_sv_lock.toolTip() == win.btn_sv_lock.toolTip()
            before = win.sv_lock.anchor
            win.slider_widgets["H_hsv"][0].setValue(40)
            assert win.color_state.current.lab[0] == pytest.approx(before[1], abs=0.1)
            assert win.sv_lock.anchor == before

            # 4) Toggle visibility in the workspace -> btn_sv_lock hides and re-shows
            win.workspace_set_option("showSvLockButton", False)
            assert win.cfg["showSvLockButton"] is False
            assert win.btn_sv_lock.isHidden() is True

            win.workspace_set_option("showSvLockButton", True)
            assert win.cfg["showSvLockButton"] is True
            assert win.btn_sv_lock.isHidden() is False

            # 5) Bottom-left legacy layout: sun button sits beside transparent tile and clears readout
            props = win.settings_sidebar.workspace_properties("wheel.hsv", win.settings_sidebar)
            idx_bl = props.combo_pos.findData("bottom-left")
            props.combo_pos.setCurrentIndex(idx_bl)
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
            assert fpage.sv_lock_btn.toolTip() == win.btn_sv_lock.toolTip()
            before_enabled = win.sv_lock.enabled
            fpage.sv_lock_btn.click()
            assert win.sv_lock.enabled is (not before_enabled)
            assert win.btn_sv_lock.isChecked() is win.sv_lock.enabled
            win.workspace_set_option("showSvLockButton", False)
            assert fpage.sv_lock_btn.isHidden() is True

            # 8) OKLCh slider workspace properties expose the chroma-clip toggle
            #    only for sliders.oklch and immediately update C_oklch track mode.
            hsv_props = win.settings_sidebar.workspace_properties("sliders.hsv", win.settings_sidebar)
            assert not hasattr(hsv_props, "cb_oklch_chroma_clip")
            oklch_props = win.settings_sidebar.workspace_properties("sliders.oklch", win.settings_sidebar)
            assert oklch_props.cb_oklch_chroma_clip.isChecked() is True
            c_slider = win.slider_widgets["C_oklch"][0]
            assert c_slider._gamut_max is None
            oklch_props.cb_oklch_chroma_clip.click()
            assert win.cfg["oklchChromaClipGamut"] is False
            assert c_slider._gamut_max is not None
            oklch_props.cb_oklch_chroma_clip.click()
            assert win.cfg["oklchChromaClipGamut"] is True
            assert c_slider._gamut_max is None

            # 9) Float workspace editor Undo/Redo/Cancel & dual-editor isolation
            win.workspace_toggle("sliders.oklch")
            fwin = win.create_floating_workspace()
            f_editor = win.editor_for(fwin)
            f_editor.library._cards["sliders.oklch"].edit.click()
            qapp.processEvents()
            f_cb = f_editor._float_slider._oklch_clip
            assert f_cb.isHidden() is False and f_cb.isChecked() is True
            f_cb.click()
            qapp.processEvents()
            assert win.cfg["oklchChromaClipGamut"] is False
            f_editor.undo.click()
            qapp.processEvents()
            assert win.cfg["oklchChromaClipGamut"] is True and f_cb.isChecked() is True
            f_editor.redo.click()
            qapp.processEvents()
            assert win.cfg["oklchChromaClipGamut"] is False and f_cb.isChecked() is False
            f_editor.cancel.click()
            qapp.processEvents()
            assert win.cfg["oklchChromaClipGamut"] is True

            # 10) OKLCh fixed-chroma X-axis option appears in Layout properties
            #     and in wheel.lch ElementsEditor (both synced + overlap-free).
            layout_props = win.settings_sidebar.workspace_properties("layout", win.settings_sidebar)
            assert layout_props.cb_oklch_fixed_chroma.isChecked() is False
            lch_wheel = win.wheel_panels["lch"].wheel
            assert lch_wheel._oklch_fixed_chroma() is False
            layout_props.cb_oklch_fixed_chroma.click()
            assert win.cfg["oklchFixedChromaScale"] is True
            assert lch_wheel._oklch_fixed_chroma() is True

            from PyQt6.QtWidgets import QAbstractButton
            from ui.workspace_elements import ElementsEditor
            el = ElementsEditor(win, parent=win, pid="wheel.hsv")
            try:
                el.resize(310, el.sizeHint().height())
                assert el._choices["oklchFixedChromaScale"][True].isHidden() is True
                el.set_panel("wheel.lch")
                el.resize(310, el.sizeHint().height())
                btn_auto = el._choices["oklchFixedChromaScale"][False]
                btn_true = el._choices["oklchFixedChromaScale"][True]
                assert btn_auto.isHidden() is False and btn_true.isChecked() is True
                assert el._wheel._oklch_fixed_chroma() is True
                # No visible button/choice overlap in wheel.lch ElementsEditor
                visible_btns = [b for b in el.findChildren(QAbstractButton) if not b.isHidden()]
                for i, a in enumerate(visible_btns):
                    for b in visible_btns[i + 1:]:
                        assert not a.geometry().intersects(b.geometry()), (a.objectName(), b.objectName())
                btn_auto.click()
                assert win.cfg["oklchFixedChromaScale"] is False
                assert lch_wheel._oklch_fixed_chroma() is False
            finally:
                el.hide()
                el.deleteLater()
        finally:
            _dispose_main_window(qapp, win)


def test_new_i18n_strings_have_english_translations():
    i18n.set_language(i18n.LANG_EN)
    try:
        for text in (
            "太阳锁模式",
            "裁剪色度条超色域区",
            "开启时铺满当前可用色域；关闭时显示完整绝对范围与不可选灰区",
            "OKLCh 色图按实际色度显示 X 轴",
            "开启后所有色相共用统一色度比例（有环与无环均生效）；关闭时按当前色相自动撑满",
            "点亮太阳按钮后，换色相时尽量保持明暗和鲜艳程度不变。",
            "换色相时尽量保持明度和色度不变。",
            "换色相时保持亮度和饱和度不变。",
            "换色相时保持明度和饱和度不变。",
            "已开启",
            "已关闭",
        ):
            assert i18n.tr(text) != text
        assert i18n.tr("太阳锁{state}（{space}）", space="OKLCh", state="On") == "Sun lock On (OKLCh)"
    finally:
        i18n.set_language(i18n.LANG_ZH)


# ── Comprehensive unified lock matrix tests ───────────────────────────────


def test_channel_edit_kind_covers_all_slider_channels():
    from ui.sv_lock import SLIDER_CHANNEL_EDIT_KINDS, channel_edit_kind

    expected_channels = {
        "R", "G", "B",
        "H_hsv", "S_hsv", "V_hsv",
        "H_vhsv", "S_vhsv", "V_vhsv",
        "H_hsl", "L_hsl", "S_hsl",
        "L_lab", "a_lab", "b_lab",
        "L_oklab", "a_oklab", "b_oklab",
        "L_oklch", "C_oklch", "h_oklch",
    }
    assert set(SLIDER_CHANNEL_EDIT_KINDS.keys()) == expected_channels
    for h_ch in ("H_hsv", "H_vhsv", "H_hsl", "h_oklch"):
        assert channel_edit_kind(h_ch) == "hue"
    for s_ch in ("S_hsv", "S_vhsv", "S_hsl", "C_oklch"):
        assert channel_edit_kind(s_ch) == "saturation"
    for ab_ch in ("a_lab", "b_lab", "a_oklab", "b_oklab"):
        assert channel_edit_kind(ab_ch) == "chromaticity"
    for l_ch in ("V_hsv", "V_vhsv", "L_hsl", "L_lab", "L_oklab", "L_oklch"):
        assert channel_edit_kind(l_ch) == "lightness"
    for rgb_ch in ("R", "G", "B"):
        assert channel_edit_kind(rgb_ch) == "free"


@pytest.mark.parametrize("lock_space", SV_LOCK_SPACES)
@pytest.mark.parametrize("sat_space", ("hsv", "vhsv", "hls", "oklch"))
def test_sv_lock_apply_saturation_preserves_lightness_across_all_spaces(lock_space, sat_space):
    from ui.sv_lock import lightness_of

    seed = Color.from_space("oklch", (0.62, 0.14, 30.0))
    lock = SvLockState(enabled=True, space=lock_space)
    lock.capture(seed)
    L_anchor = lightness_of(seed, lock_space)

    targets = (0.0, 0.04, 0.10, 0.25) if sat_space == "oklch" else (0.0, 25.0, 60.0, 100.0)
    cur = seed
    for val in targets:
        cur = lock.apply_saturation(
            val,
            sat_space,
            fallback_color=cur,
            hue_hsv=cur.hsv[0],
            hue_oklch=cur.oklch[2],
        )
        tol = 1e-3 if lock_space == "oklch" else 0.35
        assert lightness_of(cur, lock_space) == pytest.approx(L_anchor, abs=tol)

    # Dropping saturation to 0 must yield an achromatic gray at the SAME lightness
    gray = lock.apply_saturation(0.0, sat_space, fallback_color=cur, hue_hsv=30.0, hue_oklch=30.0)
    assert gray.hsv[1] < 1.0
    tol = 1e-3 if lock_space == "oklch" else 0.35
    assert lightness_of(gray, lock_space) == pytest.approx(L_anchor, abs=tol)


@pytest.mark.parametrize("lock_space", SV_LOCK_SPACES)
def test_sv_lock_apply_chromaticity_preserves_lightness(lock_space):
    from ui.sv_lock import lightness_of

    seed = Color.from_space("oklch", (0.58, 0.12, 140.0))
    lock = SvLockState(enabled=True, space=lock_space)
    lock.capture(seed)
    L_anchor = lightness_of(seed, lock_space)

    candidates = (
        Color.from_space("lab", (50.0, 40.0, -30.0)),
        Color.from_space("oklab", (0.55, -0.10, 0.08)),
        Color.from_space("lab", (80.0, 0.0, 0.0)),
    )
    cur = seed
    for cand in candidates:
        cur = lock.apply_chromaticity(
            cand,
            fallback_color=cur,
            hue_hsv=cur.hsv[0],
            hue_oklch=cur.oklch[2],
        )
        tol = 1e-3 if lock_space == "oklch" else 0.35
        assert lightness_of(cur, lock_space) == pytest.approx(L_anchor, abs=tol)


@pytest.mark.parametrize("lock_space", SV_LOCK_SPACES)
def test_gray_hue_sweep_updates_remembered_hues(lock_space):
    gray = Color.from_rgb(128, 128, 128)
    lock = SvLockState(enabled=True, space=lock_space)
    lock.capture(gray)

    c_hsv = lock.apply_hue(210.0, "hsv", fallback_color=gray, hue_hsv=10.0, hue_oklch=20.0)
    assert c_hsv.hsv[1] < 0.5
    assert c_hsv.hsv[0] == pytest.approx(210.0, abs=0.5)

    c_ok = lock.apply_hue(150.0, "oklch", fallback_color=gray, hue_hsv=10.0, hue_oklch=20.0)
    assert c_ok.oklch[1] < 0.002
    assert c_ok.oklch[2] == pytest.approx(150.0, abs=0.5)


def test_mainwindow_full_slider_matrix_and_sync_anchor_protection(qapp, monkeypatch):
    from unittest.mock import patch

    from ui.sv_lock import lightness_of

    tmp = tempfile.mkdtemp(prefix="colorink-svlock-matrix-")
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
            seed = Color.from_space("oklch", (0.60, 0.14, 35.0))
            win.color_state.apply(seed)
            win._project_color(seed, source="init")

            for lock_space in SV_LOCK_SPACES:
                win.sv_lock.set_enabled(True, seed)
                win.sv_lock.set_space(lock_space, seed)
                win._project_color(seed, source="init")
                L_anchor = lightness_of(seed, lock_space)
                anchor_before = win.sv_lock.anchor
                tol = 2e-3 if lock_space == "oklch" else 0.6

                # 1) All 4 hue sliders preserve lightness AND full anchor
                for h_chan, val in (("H_hsv", 190), ("H_vhsv", 280), ("H_hsl", 95), ("h_oklch", 250)):
                    win.slider_widgets[h_chan][0].setValue(val)
                    cur = win.color_state.current
                    assert lightness_of(cur, lock_space) == pytest.approx(L_anchor, abs=tol), (
                        f"Hue slider {h_chan} broke lightness in {lock_space}"
                    )
                    assert win.sv_lock.anchor == anchor_before

                # 2) All 4 saturation/chroma sliders preserve lightness
                for s_chan, val in (("S_hsv", 30), ("S_vhsv", 65), ("S_hsl", 20), ("C_oklch", 90)):
                    win.slider_widgets[s_chan][0].setValue(val)
                    cur = win.color_state.current
                    assert lightness_of(cur, lock_space) == pytest.approx(L_anchor, abs=tol), (
                        f"Sat slider {s_chan} broke lightness in {lock_space}"
                    )

                # 3) All 4 LAB/OKLab chromaticity sliders preserve lightness
                for ab_chan, val in (("a_lab", 25), ("b_lab", -20), ("a_oklab", -8), ("b_oklab", 10)):
                    win.slider_widgets[ab_chan][0].setValue(val)
                    cur = win.color_state.current
                    assert lightness_of(cur, lock_space) == pytest.approx(L_anchor, abs=tol), (
                        f"Chromaticity slider {ab_chan} broke lightness in {lock_space}"
                    )

            # 4) Explicit lightness slider & RGB slider are allowed to change lightness and refresh anchor
            win.sv_lock.set_space("oklch", seed)
            win._project_color(seed, source="init")
            win.slider_widgets["L_oklch"][0].setValue(80)
            assert win.color_state.current.oklch[0] == pytest.approx(0.80, abs=0.01)
            assert win.sv_lock.anchor[1] == pytest.approx(0.80, abs=0.01)

            # 5) External sync echo within +/-1 RGB quantization must not clobber un-clamped anchor
            vivid = Color.from_space("oklch", (0.72, 0.22, 145.0))
            win._project_color(vivid, source="init")
            win.sv_lock.capture(vivid)
            anchor_C = win.sv_lock.anchor[2]
            # Sweep to narrow-gamut blue (clamps C), then simulate +/-1 RGB sync echo
            win.slider_widgets["h_oklch"][0].setValue(265)
            blue_rgb = win.color_state.current.rgb
            echo_rgb = (max(0, blue_rgb[0] - 1), min(255, blue_rgb[1] + 1), blue_rgb[2])
            win._project_color(Color.from_rgb(*echo_rgb), source="sync")
            assert win.sv_lock.anchor[2] == pytest.approx(anchor_C, abs=1e-4)

            # 6) Gray hue slider drag updates wheel & other hue sliders
            gray = Color.from_rgb(130, 130, 130)
            win._project_color(gray, source="init")
            win.slider_widgets["H_hsv"][0].setValue(215)
            assert win.slider_widgets["H_vhsv"][0].value() == pytest.approx(215, abs=1)
            assert win.slider_widgets["H_hsl"][0].value() == pytest.approx(215, abs=1)

            # 7) HSV/VHSV/HSL hue slider release does not snap back under sun lock
            win.sv_lock.set_space("oklch", seed)
            win._project_color(seed, source="init")
            for h_chan in ("H_hsv", "H_vhsv", "H_hsl"):
                slider = win.slider_widgets[h_chan][0]
                for target_h in (240, 255):
                    slider.setSliderDown(True)
                    slider.setValue(target_h)
                    slider.setSliderDown(False)
                    win._settle_color_slider(slider)
                    assert slider.value() == target_h, (
                        f"{h_chan} snapped from {target_h} to {slider.value()} on release"
                    )
        finally:
            _dispose_main_window(qapp, win)


@pytest.mark.parametrize("lock_space", SV_LOCK_SPACES)
@pytest.mark.parametrize("hue_space", ("hsv", "vhsv", "hls"))
def test_hsv_family_hue_sweep_keeps_exact_hue_and_locked_lc(lock_space, hue_space):
    from ui.sv_lock import chroma_of, lightness_of

    start = Color.from_rgb(200, 90, 90)
    lock = SvLockState(enabled=True, space=lock_space)
    lock.capture(start)
    target_L = lightness_of(start, lock_space)
    target_C = chroma_of(start, lock_space)
    l_tol = 1e-4 if lock_space == "oklch" else 0.05
    c_tol = 1e-4 if lock_space == "oklch" else 0.05

    # Clicking the current colour's own HSV hue must reproduce the exact colour
    same = lock.apply_hue(start.hsv[0], hue_space, fallback_color=start)
    assert same.rgb == start.rgb
    assert same.hsv[0] == pytest.approx(start.hsv[0], abs=1e-4)

    for target_h in (0.0, 60.0, 120.0, 180.0, 210.0, 240.0, 255.0, 270.0, 315.0):
        out = lock.apply_hue(target_h, hue_space, fallback_color=start)
        assert out.hsv[0] == pytest.approx(target_h, abs=1e-4)
        assert out.vhsv[0] == pytest.approx(target_h, abs=1e-4)
        assert out.hls[0] == pytest.approx(target_h, abs=1e-4)
        assert lightness_of(out, lock_space) == pytest.approx(target_L, abs=l_tol)
        assert chroma_of(out, lock_space) <= target_C + c_tol
        assert lock.anchor[1:] == pytest.approx((target_L, target_C))

    # Sweeping back after clamping at cyan restores full target chroma
    back = lock.apply_hue(0.0, hue_space, fallback_color=start)
    assert chroma_of(back, lock_space) == pytest.approx(target_C, abs=c_tol)


@pytest.mark.parametrize("lock_space", SV_LOCK_SPACES)
@pytest.mark.parametrize("wheel_mode", ("triangle", "hsv-square", "vhsv-square", "hls-triangle", "rgb-slice"))
def test_wheel_outer_ring_release_and_wheel_nudge_do_not_jump_under_sv_lock(qapp, lock_space, wheel_mode):
    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtGui import QWheelEvent
    from ui.color_wheel import ColorWheel
    from ui.sv_lock import lightness_of

    wheel = ColorWheel()
    wheel.cfg["flipColorWheelHorizontally"] = False
    wheel.resize(320, 320)
    wheel.set_wheel_mode(wheel_mode)
    seed = Color.from_rgb(200, 90, 90)
    wheel.set_hsv(*seed.hsv)
    lock = SvLockState(enabled=True, space=lock_space)
    lock.capture(seed)
    wheel.sv_lock = lock
    target_L = lightness_of(seed, lock_space)
    l_tol = 1e-3 if lock_space == "oklch" else 0.1

    cx, cy, _, outer, inner, _ = wheel.get_wheel_geometry()
    ring_r = (outer + inner) / 2.0

    for target_h in (240.0, 255.0):
        angle = math.radians(30.0 + target_h)
        px = cx + ring_r * math.cos(angle)
        py = cy - ring_r * math.sin(angle)
        wheel.dragging = "hue"
        wheel.handle_hue_drag(px, py, cx, cy)
        dragged_hue = wheel._drag_ring_hue
        wheel.end_drag()
        assert wheel._drag_ring_hue is None
        assert wheel.h == pytest.approx(dragged_hue, abs=1e-3)
        assert lightness_of(Color.from_space("hsv", (wheel.h, wheel.s, wheel.v)), lock_space) == pytest.approx(
            target_L, abs=l_tol
        )

    # Scrolling forward +5 deg from 240 deg must advance monotonically, never jump backward
    angle_240 = math.radians(30.0 + 240.0)
    pt_240 = QPointF(cx + ring_r * math.cos(angle_240), cy - ring_r * math.sin(angle_240))
    wheel.dragging = "hue"
    wheel.handle_hue_drag(pt_240.x(), pt_240.y(), cx, cy)
    wheel.end_drag()
    for expected_h in (245.0, 250.0, 255.0):
        ev = QWheelEvent(
            pt_240, pt_240, pt_240.toPoint(), pt_240.toPoint().__class__(0, 120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
        wheel.wheelEvent(ev)
        assert wheel.h == pytest.approx(expected_h, abs=0.2)
