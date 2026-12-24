"""Tests for core.pigment_mix Kubelka-Munk blending and ui.color_mixing_pad."""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication, QMenu

from core.pigment_mix import (
    mix_pigment_four_corners,
    mix_pigment_rgb_float,
    render_mixing_pad_rgb,
)
from core.shading_ramp import rgb_to_oklch
from ui.color_mixing_pad import DEFAULT_MIXING_PAD_CORNERS, ColorMixingPadWidget

_APP: QApplication | None = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _APP = QApplication.instance() or QApplication([])
    return _APP


def _mouse_event(ev_type, pos: QPointF, button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton):
    return QMouseEvent(ev_type, pos, pos, button, buttons, Qt.KeyboardModifier.NoModifier)


def test_core_pigment_mix_has_no_ui_or_qt_imports():
    tree = ast.parse(Path("core/pigment_mix.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("ui", "PyQt6"))
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("ui", "PyQt6"))


def test_yellow_plus_blue_mixes_vivid_green():
    yellow = (255, 230, 20)
    blue = (20, 70, 225)
    r, g, b = mix_pigment_rgb_float(yellow, blue, 0.5)
    assert g > r + 25.0
    assert g > b + 25.0
    _L, C, h = rgb_to_oklch(r, g, b)
    assert 110.0 <= h <= 170.0
    assert C >= 0.06


def test_pigment_endpoints_symmetry_identity_and_tints():
    c1 = (230, 70, 50)
    c2 = (30, 120, 215)
    e0 = mix_pigment_rgb_float(c1, c2, 0.0)
    e1 = mix_pigment_rgb_float(c1, c2, 1.0)
    assert all(abs(a - b) <= 0.5 for a, b in zip(e0, c1))
    assert all(abs(a - b) <= 0.5 for a, b in zip(e1, c2))

    # Symmetry
    m1 = mix_pigment_rgb_float(c1, c2, 0.3)
    m2 = mix_pigment_rgb_float(c2, c1, 0.7)
    assert all(abs(a - b) <= 0.5 for a, b in zip(m1, m2))

    # Identity
    ident = mix_pigment_rgb_float(c1, c1, 0.42)
    assert all(abs(a - b) <= 0.5 for a, b in zip(ident, c1))

    # White tint brightens, black shade darkens
    tint = mix_pigment_rgb_float(c1, (255, 255, 255), 0.5)
    shade = mix_pigment_rgb_float(c1, (0, 0, 0), 0.5)
    assert sum(tint) > sum(c1)
    assert sum(shade) < sum(c1)


def test_four_corner_mixing_and_render_modes():
    corners = DEFAULT_MIXING_PAD_CORNERS
    tl = mix_pigment_four_corners(*corners, 0.0, 0.0)
    br = mix_pigment_four_corners(*corners, 1.0, 1.0)
    assert all(abs(a - b) <= 0.5 for a, b in zip(tl, corners[0]))
    assert all(abs(a - b) <= 0.5 for a, b in zip(br, corners[3]))

    for space in ("pigment", "oklab", "srgb"):
        img = render_mixing_pad_rgb(corners, 60, 48, space=space, grid_size=0)
        assert img.shape == (48, 60, 3)
        assert img.dtype == "uint8"
        assert all(abs(int(a) - b) <= 1 for a, b in zip(img[0, 0], corners[0]))
        assert all(abs(int(a) - b) <= 1 for a, b in zip(img[-1, -1], corners[3]))

    stepped = render_mixing_pad_rgb(corners, 50, 50, space="pigment", grid_size=5)
    assert stepped.shape == (50, 50, 3)
    # Within the top-left cell (0..9, 0..9) all pixels match exactly
    assert (stepped[0, 0] == stepped[5, 5]).all()
    assert tuple(int(x) for x in stepped[0, 0]) == corners[0]


def test_mixing_pad_widget_interactions(qapp, monkeypatch):
    w = ColorMixingPadWidget()
    w.resize(200, 160)
    assert w.focusPolicy() == Qt.FocusPolicy.NoFocus

    corner_reqs = []
    picked = []
    reset_events = []
    saved = []
    cfg_changes = []
    w.corner_fill_requested.connect(corner_reqs.append)
    w.color_picked.connect(lambda r, g, b: picked.append((round(r), round(g), round(b))))
    w.corners_changed.connect(reset_events.append)
    w.save_palette_requested.connect(saved.append)
    w.config_changed.connect(cfg_changes.append)

    # Corner bucket click
    tl_center = w._corner_rects()[0].center()
    w.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, tl_center))
    assert corner_reqs == [0]

    # Set corner and verify update
    updated = w.set_corner_color(0, (250, 200, 10))
    assert updated[0] == [250, 200, 10]

    # Center drag picks color
    mid = QPointF(100.0, 80.0)
    w.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, mid))
    w.mouseMoveEvent(_mouse_event(QMouseEvent.Type.MouseMove, QPointF(110.0, 70.0)))
    w.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, mid, buttons=Qt.MouseButton.NoButton))
    assert len(picked) >= 2
    assert w._active_uv is not None

    # External divergent color clears active reticle
    w.sync_external_color(0, 0, 0)
    assert w._active_uv is None

    # Stepped mode and sampled palette
    assert w.configure(stepped=True, grid_size=5, color_space="oklab") is True
    pal = w.sampled_palette(3)
    assert len(pal) == 9

    # Reset corners
    restored = w.reset_corners()
    assert restored == [[r, g, b] for r, g, b in DEFAULT_MIXING_PAD_CORNERS]
    assert len(reset_events) == 1

    # Context menu
    def _fake_exec(menu: QMenu, _pos):
        assert menu.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        for act in menu.actions():
            if act.text() == "存为颜色组":
                act.trigger()
            elif act.menu() is not None and act.text() == "混色色彩空间":
                for sub in act.menu().actions():
                    if sub.text() == "sRGB":
                        sub.trigger()
        return None

    monkeypatch.setattr(QMenu, "exec", _fake_exec)
    w._open_context_menu(w.mapToGlobal(mid.toPoint()))
    assert saved and len(saved[0]) == 9
    assert {"mixingPadColorSpace": "srgb"} in cfg_changes
    w.deleteLater()
    qapp.processEvents()
