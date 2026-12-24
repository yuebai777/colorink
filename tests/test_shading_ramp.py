"""Tests for core.shading_ramp math and ui.shading_ramp widget."""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication, QMenu

from core.shading_ramp import (
    VALID_SHADING_STEPS,
    generate_shading_ramp,
    rgb_to_oklch,
)
from ui.shading_ramp import ShadingRampWidget

_APP: QApplication | None = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _APP = QApplication.instance() or QApplication([])
    return _APP


def _shortest_arc(src: float, dst: float) -> float:
    return ((dst - src + 180.0) % 360.0) - 180.0


def _mouse_event(ev_type, pos: QPointF, button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton):
    return QMouseEvent(ev_type, pos, pos, button, buttons, Qt.KeyboardModifier.NoModifier)


def test_core_shading_ramp_has_no_ui_or_qt_imports():
    tree = ast.parse(Path("core/shading_ramp.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("ui", "PyQt6"))
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("ui", "PyQt6"))


@pytest.mark.parametrize("steps", VALID_SHADING_STEPS)
def test_ramp_step_counts_anchor_and_monotonic_lightness(steps):
    anchor = (200, 90, 70)
    ramp = generate_shading_ramp(anchor, steps=steps, preset="warm_light")
    assert len(ramp) == steps
    mid = steps // 2
    assert ramp[mid].is_anchor is True
    assert ramp[mid].rgb == anchor
    assert ramp[mid].offset == 0.0
    assert sum(1 for s in ramp if s.is_anchor) == 1

    lightnesses = [s.oklch[0] for s in ramp]
    for a, b in zip(lightnesses, lightnesses[1:]):
        assert b >= a - 1e-3

    for s in ramp:
        assert all(0 <= ch <= 255 for ch in s.rgb)


def test_warm_and_cool_light_hue_shift_directions():
    # Pure green (~142 deg): warm_light shifts highlight toward 85 deg, shadow toward 265 deg
    green = (80, 175, 95)
    _, _, h0_g = rgb_to_oklch(*green)
    warm_g = generate_shading_ramp(green, steps=7, preset="warm_light", hue_shift_deg=30.0)
    assert abs(_shortest_arc(warm_g[-1].oklch[2], 85.0)) < abs(_shortest_arc(h0_g, 85.0))
    assert abs(_shortest_arc(warm_g[0].oklch[2], 265.0)) < abs(_shortest_arc(h0_g, 265.0))

    cool_g = generate_shading_ramp(green, steps=7, preset="cool_light", hue_shift_deg=30.0)
    assert abs(_shortest_arc(cool_g[-1].oklch[2], 240.0)) < abs(_shortest_arc(h0_g, 240.0))
    assert abs(_shortest_arc(cool_g[0].oklch[2], 30.0)) < abs(_shortest_arc(h0_g, 30.0))

    # Red (~29 deg): warm_light shifts highlight closer to 85 deg, shadow closer to 265 deg
    red = (200, 65, 55)
    _, _, h0_r = rgb_to_oklch(*red)
    warm_r = generate_shading_ramp(red, steps=7, preset="warm_light", hue_shift_deg=30.0)
    assert abs(_shortest_arc(warm_r[-1].oklch[2], 85.0)) < abs(_shortest_arc(h0_r, 85.0))
    assert abs(_shortest_arc(warm_r[0].oklch[2], 265.0)) < abs(_shortest_arc(h0_r, 265.0))


def test_neutral_preset_and_achromatic_gray():
    base = (195, 110, 75)
    neutral = generate_shading_ramp(base, steps=7, preset="neutral")
    h0 = neutral[3].oklch[2]
    for s in neutral:
        assert abs(_shortest_arc(h0, s.oklch[2])) < 3.0

    gray = generate_shading_ramp((128, 128, 128), steps=7, preset="warm_light")
    for s in gray:
        assert s.oklch[1] < 0.01
        assert max(s.rgb) - min(s.rgb) <= 1


def test_shading_ramp_widget_interactions_and_menu(qapp, monkeypatch):
    w = ShadingRampWidget()
    w.resize(280, 32)
    w.set_base_color(180, 90, 70, force=True)
    assert w.focusPolicy() == Qt.FocusPolicy.NoFocus
    original_steps = w.steps_rgb()
    assert len(original_steps) == 7

    picked = []
    started = []
    finished = []
    w.color_picked.connect(lambda r, g, b: picked.append((round(r), round(g), round(b))))
    w.interactionStarted.connect(lambda: started.append(True))
    w.interactionFinished.connect(lambda: finished.append(True))

    # Left-click first swatch picks shadow without shifting anchor
    p0 = QPointF(10.0, 16.0)
    w.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, p0))
    w.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, p0, buttons=Qt.MouseButton.NoButton))
    assert started == [True] and finished == [True]
    assert picked == [original_steps[0]]
    assert w.steps_rgb() == original_steps

    # Lock blocks external sync updates, double-click still force-reanchors
    w.set_locked(True)
    assert w.is_locked() is True
    w.sync_external_color(10, 200, 150)
    assert w.steps_rgb() == original_steps

    w.mouseDoubleClickEvent(_mouse_event(QMouseEvent.Type.MouseButtonDblClick, p0))
    assert w.steps_rgb()[3] == original_steps[0]

    # Configure and theme update cleanly
    assert w.configure(steps=5, preset="cool_light") is True
    assert len(w.steps_rgb()) == 5
    w.apply_theme("#202020", "#555555", "#eeeeee", scale=1.25)
    assert w.sizeHint().height() >= 30

    # Right-click menu emits save and send-to-mixer signals
    saved = []
    sent = []
    cfg_changes = []
    w.save_ramp_requested.connect(saved.append)
    w.send_endpoints_to_mixer_requested.connect(lambda a, b: sent.append((a, b)))
    w.config_changed.connect(cfg_changes.append)

    def _fake_exec(menu: QMenu, _pos):
        assert menu.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        for act in menu.actions():
            if act.text() == "存为颜色组":
                act.trigger()
            elif act.text() == "发送两端到中间色":
                act.trigger()
            elif act.menu() is not None and act.text() == "色阶数量":
                for sub in act.menu().actions():
                    if sub.text() == "9":
                        sub.trigger()
        return None

    monkeypatch.setattr(QMenu, "exec", _fake_exec)
    w._open_context_menu(w.mapToGlobal(p0.toPoint()))
    assert saved and len(saved[0]) == 9
    assert sent and sent[0] == (w.steps_rgb()[0], w.steps_rgb()[-1])
    assert {"shadingRampSteps": 9} in cfg_changes
    assert len(w.steps_rgb()) == 9
    w.deleteLater()
    qapp.processEvents()
