"""Tests for the SAI-style intermediate color mixer widget, config, and settings."""

from __future__ import annotations

import json
from unittest.mock import patch

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QMouseEvent

from core import config as core_config
from ui.color_mixer import (
    MAX_MIXER_ROW_HEIGHT,
    MAX_MIXER_ROW_SPACING,
    MAX_MIXER_ROWS,
    MAX_MIXER_STEPS,
    MIN_MIXER_ROW_HEIGHT,
    ColorMixerWidget,
    _build_bucket_cursor,
    _build_eyedropper_cursor,
    mix_colors_rgb_float,
)
from ui.panels import registry

from .test_picker_decoupling import workspace_host  # noqa: F401
from .test_ringless_preview_support import qapp  # noqa: F401


def _mouse_event(ev_type, pos: QPointF, button=Qt.MouseButton.LeftButton,
                 buttons=Qt.MouseButton.LeftButton) -> QMouseEvent:
    return QMouseEvent(
        ev_type,
        pos,
        pos,
        button,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )


def test_mix_colors_endpoints_and_spaces():
    c1 = (240, 40, 20)
    c2 = (20, 180, 220)
    for space in ("srgb", "oklab", "lab", "oklch", "pigment"):
        r0, g0, b0 = mix_colors_rgb_float(c1, c2, 0.0, space)
        r1, g1, b1 = mix_colors_rgb_float(c1, c2, 1.0, space)
        assert (round(r0), round(g0), round(b0)) == c1
        assert (round(r1), round(g1), round(b1)) == c2
        rm, gm, bm = mix_colors_rgb_float(c1, c2, 0.5, space)
        assert 0.0 <= rm <= 255.0
        assert 0.0 <= gm <= 255.0
        assert 0.0 <= bm <= 255.0

    # sRGB midpoint should be exact arithmetic mean.
    assert mix_colors_rgb_float((0, 100, 200), (100, 200, 0), 0.5, "srgb") == (50.0, 150.0, 100.0)


def test_mixer_rows_and_steps_configuration(qapp):
    w = ColorMixerWidget()
    w.resize(260, 120)
    assert w._rows == 4

    assert w.configure(rows=6, steps=5, color_space="oklab") is True
    assert w._rows == 6
    assert w._steps == 5
    assert w._color_space == "oklab"
    assert len(w.export_pairs()) >= 6

    # Clamping bounds.
    w.configure(rows=99, steps=99, row_spacing=99, row_height=99)
    assert w._rows == MAX_MIXER_ROWS
    assert w._steps == MAX_MIXER_STEPS
    assert w._row_spacing == MAX_MIXER_ROW_SPACING
    assert w._row_height == MAX_MIXER_ROW_HEIGHT
    w.configure(rows=0, steps=1, row_spacing=-5, row_height=1)
    assert w._rows == 1
    assert w._steps == 0
    assert w._row_spacing == 0
    assert w._row_height == MIN_MIXER_ROW_HEIGHT


def test_mixer_cursors_scale_with_ui_scale_and_dpr(qapp):
    c_1x = _build_eyedropper_cursor(ui_scale=1.0, dpr=1.0)
    c_15x = _build_eyedropper_cursor(ui_scale=1.5, dpr=1.0)
    c_hi = _build_eyedropper_cursor(ui_scale=1.0, dpr=2.0)

    assert c_1x.pixmap().width() == 20
    assert c_15x.pixmap().width() == 30
    assert c_hi.pixmap().width() == 40
    assert c_hi.pixmap().devicePixelRatio() == 2.0

    b_1x = _build_bucket_cursor(ui_scale=1.0, dpr=1.5)
    assert b_1x.pixmap().devicePixelRatio() == 1.5
    assert b_1x.pixmap().width() == 30


def test_mixer_left_click_endpoints_and_bar_drag_cursors(qapp):
    w = ColorMixerWidget()
    w.configure(rows=2, color_space="srgb", steps=0,
                pairs=[[[0, 0, 0], [200, 100, 50]], [[255, 255, 255], [0, 0, 0]]])
    w.resize(260, w.sizeHint().height())

    _, left_rect, bar_rect, right_rect = w._row_rects(0)
    assert left_rect.width() == left_rect.height()
    assert right_rect.width() == right_rect.height()

    # Hovering left/right endpoints sets paint-bucket cursor; hovering bar sets eyedropper.
    w.mouseMoveEvent(_mouse_event(
        QMouseEvent.Type.MouseMove, QPointF(left_rect.center()),
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
    ))
    assert w.cursor().pixmap().cacheKey() == _build_bucket_cursor().pixmap().cacheKey()

    w.mouseMoveEvent(_mouse_event(
        QMouseEvent.Type.MouseMove, QPointF(bar_rect.center()),
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
    ))
    assert w.cursor().pixmap().cacheKey() == _build_eyedropper_cursor().pixmap().cacheKey()

    w.mouseMoveEvent(_mouse_event(
        QMouseEvent.Type.MouseMove, QPointF(right_rect.center()),
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
    ))
    assert w.cursor().pixmap().cacheKey() == _build_bucket_cursor().pixmap().cacheKey()

    # Endpoint clicks emit left-click fill requests.
    fills = []
    w.endpoint_fill_requested.connect(lambda row, side: fills.append((row, side)))
    w.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, QPointF(left_rect.center())))
    w.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, QPointF(right_rect.center())))
    assert fills == [(0, "left"), (0, "right")]

    # Dragging the central bar emits continuous picks + sets the active ring marker.
    picked = []
    lifecycle = []
    w.color_picked.connect(lambda r, g, b: picked.append((round(r), round(g), round(b))))
    w.interactionStarted.connect(lambda: lifecycle.append("start"))
    w.interactionFinished.connect(lambda: lifecycle.append("end"))

    w.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, QPointF(bar_rect.center())))
    assert w._active_row == 0
    assert w._active_t is not None
    w.mouseMoveEvent(_mouse_event(QMouseEvent.Type.MouseMove, QPointF(bar_rect.right(), bar_rect.center().y())))
    w.mouseReleaseEvent(_mouse_event(
        QMouseEvent.Type.MouseButtonRelease, QPointF(bar_rect.right(), bar_rect.center().y()),
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
    ))
    assert lifecycle == ["start", "end"]
    assert picked[-1] == (200, 100, 50)
    assert w._active_row == 0


def test_mixer_stepped_sampling_and_external_marker_clear(qapp):
    w = ColorMixerWidget()
    w.configure(rows=2, color_space="srgb", steps=3,
                pairs=[[[0, 0, 0], [200, 100, 50]], [[10, 20, 30], [40, 50, 60]]])
    w.resize(260, w.sizeHint().height())

    _, _, bar_rect, _ = w._row_rects(0)
    # 3 steps -> hover pre-selects cell, click selects cell without ring marker.
    picked = []
    w.color_picked.connect(lambda r, g, b: picked.append((round(r), round(g), round(b))))

    w.mouseMoveEvent(_mouse_event(
        QMouseEvent.Type.MouseMove, QPointF(bar_rect.center()),
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
    ))
    assert w._hover_step == (0, 1)

    with patch.object(w, "_draw_active_ring") as ring_spy:
        w.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, QPointF(bar_rect.center())))
        w.mouseReleaseEvent(_mouse_event(
            QMouseEvent.Type.MouseButtonRelease, QPointF(bar_rect.center()),
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        ))
        w.repaint()
        ring_spy.assert_not_called()

    assert picked[-1] == (100, 50, 25)
    assert w._active_row == 0
    assert w._active_step == 1

    # Leaving clears hover frame while preserving the selected red frame.
    from PyQt6.QtCore import QEvent
    w.leaveEvent(QEvent(QEvent.Type.Leave))
    assert w._hover_step is None
    assert w._active_row == 0 and w._active_step == 1

    # Same RGB sync (e.g., round-trip echo) keeps the marker.
    w.sync_external_color(100, 50, 25)
    assert w._active_row == 0

    # Changing another row's endpoint keeps row 0's marker intact.
    w.set_endpoint_color(1, "left", QColor(100, 50, 25))
    assert w._active_row == 0

    # Changing color externally to a non-matching color hides the selection frame.
    w.sync_external_color(12, 34, 56)
    assert w._active_row == -1
    assert w._active_step == -1
    assert w._active_t is None


def test_mixer_config_and_workspace_roundtrip(workspace_host):  # noqa: F811
    from PyQt6.QtWidgets import QAbstractButton

    main = workspace_host
    cfg = core_config.load_hotkey_config()
    assert cfg["showSlidersMixer"] is True
    assert cfg["mixerRows"] == 4
    assert cfg["mixerRowHeight"] == 16
    assert cfg["mixerRowSpacing"] == 2
    assert cfg["mixerStepped"] is False
    assert cfg["mixerSteps"] == 5
    assert cfg["mixerColorSpace"] == "srgb"
    assert len(cfg["mixerColors"]) == 4

    page = main.settings_sidebar.workspace_properties(registry.MIXER, main)
    card = main.library.findChild(QAbstractButton, "module_" + registry.MIXER)
    assert card.isChecked()
    card.click()
    assert not card.isChecked() and not main.workspace_visible(registry.MIXER)
    assert core_config.load_hotkey_config() == dict(cfg, showSlidersMixer=False)
    # A live change not yet on disk must survive a property edit as well.
    main.cfg["historyColors"] = [[78, 90, 123]]
    page.slider_mixer_rows.setValue(12)
    assert core_config.load_hotkey_config()["historyColors"] == [[78, 90, 123]]
    assert page.spin_mixer_rows.value() == 12
    page.spin_mixer_rows.setValue(9)
    assert page.slider_mixer_rows.value() == 9
    page.slider_mixer_height.setValue(22)
    assert page.spin_mixer_height.value() == 22
    page.slider_mixer_spacing.setValue(6)
    assert page.spin_mixer_spacing.value() == 6

    assert not page.slider_mixer_steps.isEnabled()
    page.cb_mixer_stepped.click()
    assert page.slider_mixer_steps.isEnabled()
    page.slider_mixer_steps.setValue(24)
    assert page.spin_mixer_steps.value() == 24
    idx_ok = page.combo_mixer_space.findData("oklab")
    assert idx_ok >= 0
    page.combo_mixer_space.setCurrentIndex(idx_ok)

    expected = dict(
        cfg, historyColors=[[78, 90, 123]], showSlidersMixer=False,
        mixerRows=9, mixerRowHeight=22, mixerRowSpacing=6,
        mixerStepped=True, mixerSteps=24, mixerColorSpace="oklab",
    )
    assert core_config.load_hotkey_config() == expected
    # Continuous mode must retain the previous step count on disk and in the UI.
    page.cb_mixer_stepped.click()
    assert not page.slider_mixer_steps.isEnabled()
    assert not page.spin_mixer_steps.isEnabled() and page.spin_mixer_steps.value() == 24
    assert main.settings_sidebar.cfg["mixerStepped"] is False
    assert main.settings_sidebar.cfg["mixerSteps"] == 24
    assert core_config.load_hotkey_config() == dict(expected, mixerStepped=False)

    assert registry.panel(registry.MIXER) is not None
    assert registry.group_of(registry.MIXER) == "Mixer"


def test_mixer_pairs_reload_and_dev_geometry_alignment(qapp):
    w = ColorMixerWidget()
    w.resize(280, 100)
    for dpr in (1.0, 1.5, 2.0):
        outer, geom = w._row_dev_geometry(0, dpr)
        _, _, _, _, lx0, lx1, _, bx0, bx1, _, rx0, rx1, by0, by1 = geom
        assert (lx1 - lx0) == (by1 - by0)
        assert (rx1 - rx0) == (by1 - by0)
        assert bx0 > lx1 and bx1 < rx0
        assert outer.height() >= 16

    # Simulating config reset / import reloading pairs.
    w.configure(pairs=[[[11, 22, 33], [44, 55, 66]]])
    assert w.export_pairs()[0] == [[11, 22, 33], [44, 55, 66]]


def test_mixer_swap_reset_sample_and_row_context_menu(qapp):  # noqa: F811
    from ui.color_mixer import default_pair_for_row

    w = ColorMixerWidget()
    w.configure(rows=2, color_space="srgb", steps=0, pairs=[[[255, 0, 0], [0, 0, 255]]])
    assert w.export_pairs()[0] == [[255, 0, 0], [0, 0, 255]]

    swapped = w.swap_row_endpoints(0)
    assert swapped[0] == [[0, 0, 255], [255, 0, 0]]

    ramp = w.sample_row_colors(0)
    assert len(ramp) == 7
    assert ramp[0] == (0, 0, 255)
    assert ramp[-1] == (255, 0, 0)

    w.configure(steps=4)
    stepped_ramp = w.sample_row_colors(0)
    assert len(stepped_ramp) == 4

    reset_pairs = w.reset_row(0)
    left, right = default_pair_for_row(0)
    assert reset_pairs[0] == [list(left), list(right)]
