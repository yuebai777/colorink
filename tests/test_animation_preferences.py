"""Tests for Phase 2 motion engine, animation preferences, and micro-feedback."""

from __future__ import annotations

import ctypes
import os
import sys

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from core import config, i18n
from ui.color_preview_box import ColorPreviewBox
from ui.panels import transitions
from ui.picker_panes import PickerTabBar
from ui.settings_sidebar import SettingsSidebar
from ui.swatch_bar import SwatchBarPanel
from ui.widgets.face_buttons import FaceButtons
from ui.widgets.picker_icon_button import PickerIconButton

from .test_ringless_preview_support import canonical_layout


_APP: QApplication | None = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    i18n.set_language(i18n.LANG_ZH)
    app = QApplication.instance() or _APP or QApplication([])
    _APP = app
    return app


@pytest.fixture(autouse=True)
def _reset_transitions_state():
    prev_mode = transitions.get_animation_mode()
    prev_cache = transitions._SYSTEM_ANIMATIONS_CACHE
    try:
        transitions.set_animations_enabled_for_test(None)
        transitions.set_animation_mode("standard")
        transitions._SYSTEM_ANIMATIONS_CACHE = None
        yield
    finally:
        for ghost in list(transitions._ACTIVE_GHOSTS):
            try:
                ghost.stop()
            except Exception:
                pass
        transitions.set_animations_enabled_for_test(None)
        transitions.set_animation_mode(prev_mode)
        transitions._SYSTEM_ANIMATIONS_CACHE = prev_cache


def test_config_animation_mode_default_and_sanitization(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    defaults = config.default_hotkey_config()
    assert defaults["uiAnimationMode"] == "standard"

    for valid in ("standard", "fast", "off"):
        cfg = {"uiAnimationMode": valid}
        config._sanitize_types(cfg)
        assert cfg["uiAnimationMode"] == valid

    for invalid in ("turbo", "", None, 123):
        cfg = {"uiAnimationMode": invalid}
        config._sanitize_types(cfg)
        assert cfg["uiAnimationMode"] == "standard"


def test_settings_sidebar_animation_mode_roundtrip(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))

    class _StubCompanion:
        _connected = False

        def _has_session(self):
            return False

        def _disconnect(self):
            pass

    class _StubSync:
        def __init__(self):
            self.companion_sync = _StubCompanion()

    class _StubHost(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.load_hotkey_config()
            self.sync_thread = _StubSync()

        def on_settings_saved(self):
            pass

        def zoom_ui(self, *args, **kwargs):
            pass

        def update_window_flags(self):
            pass

        def update_no_focus_policies(self):
            pass

    host = _StubHost()
    sidebar = SettingsSidebar(host)
    try:
        items = [
            sidebar.combo_animation_mode.itemData(i)
            for i in range(sidebar.combo_animation_mode.count())
        ]
        assert items == ["standard", "fast", "off"]

        idx_fast = sidebar.combo_animation_mode.findData("fast")
        sidebar.combo_animation_mode.setCurrentIndex(idx_fast)
        sidebar.save_settings()
        assert sidebar.cfg["uiAnimationMode"] == "fast"
        assert config.load_hotkey_config()["uiAnimationMode"] == "fast"

        saved = config.load_hotkey_config()
        saved["uiAnimationMode"] = "off"
        config.save_hotkey_config(saved)
        sidebar.reload_external_settings()
        assert sidebar.combo_animation_mode.currentData() == "off"
    finally:
        sidebar.deleteLater()
        host.deleteLater()


def test_system_animations_enabled_mock_and_refresh(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows SPI_GETCLIENTAREAANIMATION check")

    calls: list[int] = []
    values = [0, 1]

    def _fake_spi(action, _ui_param, pv_param, _win_ini):
        calls.append(action)
        ctypes.cast(pv_param, ctypes.POINTER(ctypes.c_int))[0] = values[len(calls) - 1]
        return 1

    monkeypatch.setattr(ctypes.windll.user32, "SystemParametersInfoW", _fake_spi)
    monkeypatch.setenv("QT_QPA_PLATFORM", "windows")

    assert transitions.system_animations_enabled(refresh=True) is False
    assert calls == [transitions._SPI_GETCLIENTAREAANIMATION]
    assert transitions.animations_enabled() is False

    # Cached value avoids redundant Win32 query.
    assert transitions.system_animations_enabled() is False
    assert len(calls) == 1

    # Refresh picks up the updated OS setting.
    assert transitions.system_animations_enabled(refresh=True) is True
    assert len(calls) == 2
    assert transitions.animations_enabled() is True


def test_scaled_duration_ms_math(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    assert transitions.scaled_duration_ms(100) == 0  # offscreen default

    transitions.set_animations_enabled_for_test(True)
    transitions.set_animation_mode("standard")
    assert transitions.scaled_duration_ms(100) == 100
    assert transitions.scaled_duration_ms(0) == 0

    transitions.set_animation_mode("fast")
    assert transitions.scaled_duration_ms(100) == 55
    assert transitions.scaled_duration_ms(60) == 40
    assert transitions.scaled_duration_ms(220) == 121

    transitions.set_animation_mode("off")
    assert transitions.scaled_duration_ms(100) == 0

    transitions.set_animations_enabled_for_test(False)
    transitions.set_animation_mode("standard")
    assert transitions.scaled_duration_ms(100) == 0


def test_pulse_animator_lifecycle_and_off_mode(qapp):
    w = QWidget()
    pulse = transitions.PulseAnimator(w)
    try:
        assert pulse.trigger("#5a94e2", duration_ms=140) is False
        assert pulse.active is False
        assert pulse.strength == 0.0

        transitions.set_animations_enabled_for_test(True)
        assert pulse.trigger("#5a94e2", duration_ms=140, slot="fg") is True
        assert pulse.active is True
        assert pulse.strength == 1.0
        assert pulse.slot == "fg"

        pulse.stop()
        assert pulse.active is False
        assert pulse.strength == 0.0
    finally:
        pulse.stop()
        w.deleteLater()


def test_spawn_fade_out_ghost_flags_and_cleanup(qapp):
    win = QWidget()
    win.resize(120, 80)
    win.move(100, 100)
    try:
        assert transitions.spawn_fade_out_ghost(win, duration_ms=65) is None

        transitions.set_animations_enabled_for_test(True)
        # Hidden window produces no ghost.
        assert transitions.spawn_fade_out_ghost(win, duration_ms=65) is None

        win.show()
        qapp.processEvents()
        ghost = transitions.spawn_fade_out_ghost(win, duration_ms=65)
        assert ghost is not None
        assert ghost in transitions._ACTIVE_GHOSTS
        flags = ghost.windowFlags()
        assert flags & Qt.WindowType.WindowTransparentForInput
        assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
        assert ghost.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        assert ghost.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        assert ghost.focusPolicy() == Qt.FocusPolicy.NoFocus

        ghost.stop()
        assert ghost not in transitions._ACTIVE_GHOSTS

        # Natural animation completion also removes the ghost from _ACTIVE_GHOSTS.
        ghost2 = transitions.spawn_fade_out_ghost(win, duration_ms=65)
        assert ghost2 is not None
        assert ghost2 in transitions._ACTIVE_GHOSTS
        assert ghost2._anim is not None
        ghost2._anim.setCurrentTime(ghost2._anim.duration())
        assert ghost2 not in transitions._ACTIVE_GHOSTS
    finally:
        win.close()
        win.deleteLater()


def test_picker_tab_bar_indicator_slide_and_rebuild_suppress(qapp):
    bar = PickerTabBar()
    bar.resize(260, 28)
    bar.show()
    try:
        transitions.set_animations_enabled_for_test(True)
        bar.set_tabs([("hsv", "HSV"), ("lab", "LAB"), ("lch", "LCH")], "hsv")
        qapp.processEvents()
        assert bar._indicator_anim is None
        assert bar._indicator_rect is not None and bar._indicator_rect.isValid()

        bar.setCurrentIndex(1)
        assert bar._indicator_anim is not None
        bar.grab()

        # Rebuilding tabs suppresses animation and snaps cleanly.
        bar.set_tabs([("hsv", "HSV"), ("lab", "LAB")], "hsv")
        assert bar._indicator_anim is None
        assert bar._indicator_rect == bar._target_indicator_rect(0)
    finally:
        bar._stop_indicator_anim()
        bar.deleteLater()


def test_face_buttons_pulse_on_flip_state_change(qapp):
    class _Host(QWidget):
        def __init__(self):
            super().__init__()
            self.btn_panels = QPushButton(self)
            self.btn_panels.resize(20, 20)

        def position_face_buttons(self):
            pass

    host = _Host()
    fb = FaceButtons(host)
    try:
        transitions.set_animations_enabled_for_test(True)
        groups_front = [{"id": "g1", "name": "Color", "front": ["a"], "back": ["b"], "flipped": False}]
        groups_back = [{"id": "g1", "name": "Color", "front": ["a"], "back": ["b"], "flipped": True}]
        fb.set_groups(groups_front)
        assert len(fb.buttons) == 1
        assert fb.buttons[0]._pulse.active is False

        fb.set_groups(groups_back)
        assert fb.buttons[0]._pulse.active is True
        fb.buttons[0].grab()
    finally:
        for b in fb.buttons:
            b._pulse.stop()
        host.deleteLater()


def test_preview_swatch_bar_and_icon_button_pulse_smoke(qapp):
    transitions.set_animations_enabled_for_test(True)
    box = ColorPreviewBox()
    bar = SwatchBarPanel()
    btn_circle = PickerIconButton("", icon_kind="lock:sv", circular=True)
    btn_std = PickerIconButton("", icon_kind="lock:sv", circular=False)
    try:
        box.resize_and_position(304, 30, 400, 100, "fg")
        assert box.trigger_pulse("fg", QColor("#5a94e2")) is True
        box.grab()

        box.set_theme_colors("#5a94e2", "#888888", swatch_shape="square")
        assert box.trigger_pulse("bg", QColor("#5a94e2")) is True
        box.grab()

        layout = canonical_layout()
        box.set_ringless_layout(layout, 240, 24, 180)
        assert box.trigger_pulse("fg", QColor("#5a94e2")) is True
        box.grab()

        bar.resize(220, 36)
        assert bar.trigger_pulse("fg", QColor("#5a94e2")) is True
        bar.grab()

        btn_circle.resize(28, 28)
        assert btn_circle.trigger_pulse("#f0ad4e") is True
        btn_circle.grab()

        btn_std.resize(28, 28)
        assert btn_std.trigger_pulse("#f0ad4e") is True
        btn_std.grab()
    finally:
        box._pulse.stop()
        bar._strip._pulse.stop()
        btn_circle._pulse.stop()
        btn_std._pulse.stop()
        box.deleteLater()
        bar.deleteLater()
        btn_circle.deleteLater()
        btn_std.deleteLater()
