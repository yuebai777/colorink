"""Unit and integration tests for before/after color comparison (ui.color_compare)."""

from __future__ import annotations

import math

import pytest
from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPainter
from PyQt6.QtWidgets import QApplication

from ui.color_compare import (
    CRESCENT_OFFSET_RATIO,
    ColorCompareState,
    hit_test_circle_compare,
    hit_test_rect_compare,
    paint_circle_compare,
)
from ui.color_preview_box import ColorPreviewBox
from ui.color_session import ColorSession, request_compare_revert

from .test_ringless_preview_support import canonical_layout, make_preview_box, mouse_press_event, qapp


# ── State machine ────────────────────────────────────────────────────────


class TestColorCompareState:
    def test_init_and_picker_collapse_comparison(self):
        state = ColorCompareState()
        c0 = QColor(40, 80, 120)
        state.on_color_change("fg", c0, "rgb", {"r": 40.0, "g": 80.0, "b": 120.0}, c0, "init")
        anchor, active = state.get_slot_compare("fg")
        assert active is False
        assert anchor == c0

        # Dragging from c0 to c1 activates comparison with c0 as anchor.
        c1 = QColor(200, 50, 60)
        state.on_color_change("fg", c0, "rgb", {"r": 40.0, "g": 80.0, "b": 120.0}, c1, "wheel")
        anchor, active = state.get_slot_compare("fg")
        assert active is True
        assert anchor == c0

        # Picking a fresh color with eyedropper resets anchor and collapses crescent.
        c2 = QColor(10, 220, 90)
        state.on_color_change("fg", c1, "rgb", {"r": 10.0, "g": 220.0, "b": 90.0}, c2, "picker")
        anchor, active = state.get_slot_compare("fg")
        assert active is False
        assert anchor == c2

    def test_sync_from_external_software_collapses_comparison(self):
        state = ColorCompareState()
        c0 = QColor(100, 100, 100)
        c1 = QColor(180, 40, 40)
        state.on_color_change("fg", c0, "rgb", None, c1, "wheel")
        assert state.get_slot_compare("fg")[1] is True

        c_ext = QColor(20, 40, 200)
        state.on_color_change("fg", c1, "rgb", None, c_ext, "sync")
        anchor, active = state.get_slot_compare("fg")
        assert active is False
        assert anchor == c_ext

    def test_continuous_drag_keeps_initial_anchor_and_survives_release(self):
        state = ColorCompareState()
        c0 = QColor(50, 60, 70)
        c1 = QColor(120, 60, 70)
        c2 = QColor(220, 60, 70)

        state.on_color_change("fg", c0, "oklch", {"L": 0.3, "C": 0.05, "h": 210.0}, c1, "wheel")
        state.on_color_change("fg", c1, "oklch", {"L": 0.5, "C": 0.10, "h": 210.0}, c2, "wheel")
        anchor, active = state.get_slot_compare("fg")
        assert active is True
        assert anchor == c0

        # Releasing the mouse keeps the crescent visible for inspection / revert.
        state.finish_interaction("fg")
        anchor, active = state.get_slot_compare("fg")
        assert active is True
        assert anchor == c0

        # Starting a *next* drag updates anchor to c2 (the settled color).
        c3 = QColor(220, 190, 30)
        state.on_color_change("fg", c2, "rgb", None, c3, "sliders_hsv")
        anchor, active = state.get_slot_compare("fg")
        assert active is True
        assert anchor == c2

    def test_revert_target_preserves_source_space_and_revert_collapses(self):
        state = ColorCompareState()
        c0 = QColor(30, 90, 150)
        c1 = QColor(200, 120, 40)
        src_vals = {"L": 0.42, "C": 0.11, "h": 235.5}
        state.on_color_change("fg", c0, "oklch", src_vals, c1, "sliders_oklch")

        target = state.get_revert_target("fg")
        assert target is not None
        rev_color, rev_space, rev_vals = target
        assert rev_color == c0
        assert rev_space == "oklch"
        assert rev_vals == src_vals

        state.on_color_change("fg", c1, rev_space, rev_vals, rev_color, "compare_revert")
        assert state.get_slot_compare("fg")[1] is False
        assert state.get_revert_target("fg") is None

    def test_fg_and_bg_slots_are_independent(self):
        state = ColorCompareState()
        fg0, fg1 = QColor(10, 20, 30), QColor(200, 20, 30)
        bg0 = QColor(255, 255, 255)
        state.reset_slot("bg", bg0)
        state.on_color_change("fg", fg0, "rgb", None, fg1, "wheel")

        assert state.get_slot_compare("fg") == (fg0, True)
        assert state.get_slot_compare("bg") == (bg0, False)

    def test_disable_collapses_and_reenable_starts_clean(self):
        state = ColorCompareState(enabled=True)
        c0 = QColor(20, 40, 60)
        c1 = QColor(200, 50, 50)
        c2 = QColor(30, 180, 90)
        c3 = QColor(240, 210, 40)

        state.on_color_change("fg", c0, "rgb", None, c1, "wheel")
        assert state.get_slot_compare("fg") == (c0, True)

        # Turning off hides comparison and blocks revert immediately.
        state.set_enabled(False)
        assert state.enabled is False
        assert state.get_slot_compare("fg") == (None, False)
        assert state.get_revert_target("fg") is None

        # Adjusting while disabled must never activate comparison.
        state.on_color_change("fg", c1, "rgb", None, c2, "wheel")
        assert state.get_slot_compare("fg") == (None, False)

        # Turning back on stays collapsed until the next adjustment, and then
        # anchors to the current color (c2), never the stale pre-disable c0.
        state.set_enabled(True)
        assert state.get_slot_compare("fg")[1] is False
        state.on_color_change("fg", c2, "rgb", None, c3, "wheel")
        assert state.get_slot_compare("fg") == (c2, True)


class TestColorCompareSetting:
    def test_default_config_and_bool_schema(self):
        from core import config

        defaults = config.default_hotkey_config()
        assert defaults["showColorCompare"] is True
        assert "showColorCompare" in config._BOOL_KEYS

    def test_settings_sidebar_loads_and_saves_show_color_compare(self, qapp, monkeypatch):
        from core import config
        from ui.settings_sidebar import SettingsSidebar

        cfg = config.default_hotkey_config()
        cfg["showColorCompare"] = False
        saved_cfgs = []
        monkeypatch.setattr(config, "load_hotkey_config", lambda: dict(cfg))
        monkeypatch.setattr(config, "save_hotkey_config", lambda c: saved_cfgs.append(dict(c)))

        sidebar = SettingsSidebar()
        try:
            assert hasattr(sidebar, "cb_show_color_compare")
            sidebar.refresh_ui()
            assert sidebar.cb_show_color_compare.isChecked() is False

            sidebar.cb_show_color_compare.setChecked(True)
            assert sidebar.cfg["showColorCompare"] is True
            assert saved_cfgs and saved_cfgs[-1]["showColorCompare"] is True
        finally:
            sidebar.close()
            sidebar.deleteLater()


# ── Geometry & hit-testing ───────────────────────────────────────────────


class TestCrescentGeometry:
    def test_area_ratio_is_golden_dominant_split(self):
        # Analytical intersection of two equal circles separated by d = CRESCENT_OFFSET_RATIO * R
        ratio = CRESCENT_OFFSET_RATIO / 2.0
        cur_fraction = (2.0 / math.pi) * math.acos(ratio) - (CRESCENT_OFFSET_RATIO / math.pi) * math.sqrt(1.0 - ratio * ratio)
        assert cur_fraction == pytest.approx(0.624, abs=0.015)

    def test_circle_hit_test_matches_bottom_right_crescent_only(self):
        cx, cy, r_outer, r_inner = 50.0, 50.0, 20.0, 17.25
        # Collapsed -> never hits
        assert hit_test_circle_compare(62.0, 62.0, cx, cy, r_outer, r_inner, 0.0) is False
        # Top-left current disc center -> does NOT hit crescent
        assert hit_test_circle_compare(42.0, 42.0, cx, cy, r_outer, r_inner, 1.0) is False
        # Center -> inside shifted current disc, does NOT hit crescent
        assert hit_test_circle_compare(50.0, 50.0, cx, cy, r_outer, r_inner, 1.0) is False
        # Bottom-right crescent interior -> hits!
        assert hit_test_circle_compare(60.0, 60.0, cx, cy, r_outer, r_inner, 1.0) is True
        # Outside circle -> does NOT hit
        assert hit_test_circle_compare(75.0, 75.0, cx, cy, r_outer, r_inner, 1.0) is False

    def test_rect_hit_test_matches_angled_bottom_right_crescent(self):
        rect = QRectF(0.0, 0.0, 44.0, 24.0)
        assert hit_test_rect_compare(36.0, 14.0, rect, 0.0) is False
        # Top-left dominant current region -> never hits
        assert hit_test_rect_compare(10.0, 6.0, rect, 1.0) is False
        assert hit_test_rect_compare(26.0, 6.0, rect, 1.0) is False
        # Angled diagonal sweep: bottom-middle (x=24, y=22) is already in the
        # crescent while top-middle (x=24, y=2) belongs to the current color.
        assert hit_test_rect_compare(24.0, 2.0, rect, 1.0) is False
        assert hit_test_rect_compare(24.0, 22.0, rect, 1.0) is True
        # Full-height right edge stays in the crescent
        assert hit_test_rect_compare(40.0, 4.0, rect, 1.0) is True
        assert hit_test_rect_compare(40.0, 12.0, rect, 1.0) is True
        assert hit_test_rect_compare(40.0, 20.0, rect, 1.0) is True

    def test_rect_render_splits_top_left_current_and_angled_bottom_right_compare(self, qapp):
        from ui.color_compare import paint_rect_compare

        img = QImage(88, 48, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        cur = QColor(91, 66, 53)
        old = QColor(200, 118, 92)
        painter = QPainter(img)
        paint_rect_compare(painter, QRectF(0.0, 0.0, 88.0, 48.0), 8.0, cur, old, 1.0, hovered=False)
        painter.end()

        # Top-left & top-mid -> current color; bottom-mid & right edge -> compare color
        assert img.pixelColor(20, 14).red() == pytest.approx(91, abs=3)
        assert img.pixelColor(50, 6).red() == pytest.approx(91, abs=3)
        assert img.pixelColor(50, 42).red() == pytest.approx(200, abs=3)
        assert img.pixelColor(78, 8).red() == pytest.approx(200, abs=3)
        assert img.pixelColor(78, 24).red() == pytest.approx(200, abs=3)
        assert img.pixelColor(78, 40).red() == pytest.approx(200, abs=3)


# ── Rendering & PreviewBox interaction ───────────────────────────────────


class TestPreviewBoxCompareIntegration:
    def test_circle_render_shows_current_top_left_and_compare_bottom_right_without_seam(self, qapp):
        img = QImage(80, 80, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        cur = QColor(230, 30, 30)   # vivid red
        old = QColor(30, 60, 230)   # vivid blue

        painter = QPainter(img)
        paint_circle_compare(painter, 40.0, 40.0, 30.0, cur, old, 1.0, hovered=False)
        painter.end()

        # Top-left interior pixel -> pure current red
        tl = img.pixelColor(28, 28)
        assert tl.red() > 210 and tl.blue() < 50

        # Bottom-right crescent pixel -> pure previous blue
        br = img.pixelColor(58, 58)
        assert br.blue() > 210 and br.red() < 50

    def test_hover_renders_contrast_revert_icon(self, qapp):
        def _render(hovered: bool) -> QImage:
            img = QImage(80, 80, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(Qt.GlobalColor.transparent)
            painter = QPainter(img)
            paint_circle_compare(
                painter, 40.0, 40.0, 30.0, QColor(200, 40, 40), QColor(20, 20, 20), 1.0, hovered=hovered,
            )
            painter.end()
            return img

        plain = _render(False)
        hovered = _render(True)
        # On a dark crescent (#141414), hover draws a light icon -> pixels in
        # the bottom-right crescent must become noticeably brighter.
        max_diff = 0
        for x in range(48, 66):
            for y in range(48, 66):
                d = hovered.pixelColor(x, y).red() - plain.pixelColor(x, y).red()
                if d > max_diff:
                    max_diff = d
        assert max_diff > 100

    def test_clicking_crescent_emits_session_compare_revert_not_slot_change(self, qapp):
        session = ColorSession()
        reverts = []
        slots = []
        session.compareRevertRequested.connect(lambda: reverts.append(True))
        session.slotRequested.connect(lambda s: slots.append(s))

        box = ColorPreviewBox()
        box._color_session = session
        box.resize_and_position(304, 30, 400, 100, "fg")
        box.set_colors(QColor(220, 40, 40), QColor(255, 255, 255))
        box.set_compare_state(QColor(40, 80, 220), True, animate=False)

        fg_cx, fg_cy, fg_r, *_ = box.legacy_circle_geometry()
        # Point deep inside the bottom-right crescent
        offset = fg_r * 0.72 * (1.0 / math.sqrt(2.0))
        box.mousePressEvent(mouse_press_event(fg_cx + offset, fg_cy + offset))
        assert len(reverts) == 1
        assert slots == []

    def test_clicking_crescent_in_ringless_mode_emits_revert(self, qapp):
        session = ColorSession()
        reverts = []
        session.compareRevertRequested.connect(lambda: reverts.append(True))

        box = make_preview_box(canonical_layout())
        box._color_session = session
        box.set_colors(QColor(220, 40, 40), QColor(255, 255, 255))
        box.set_compare_state(QColor(40, 80, 220), True, animate=False)

        fg_rect, _ = box._ringless_swatch_rects()
        box.mousePressEvent(mouse_press_event(fg_rect.right() - 4.0, fg_rect.bottom() - 4.0))
        assert len(reverts) == 1

    def test_transparent_slot_hides_compare_crescent(self, qapp):
        box = ColorPreviewBox()
        box.resize_and_position(304, 30, 400, 100, "fg")
        box.set_compare_state(QColor(40, 80, 220), True, animate=False)
        assert box._compare.active is True
        box.set_transparent("fg", True)
        assert box._compare.active is False
        assert box._compare.progress == 0.0
