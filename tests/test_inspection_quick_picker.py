"""Tests for independent scope default modes and the pen-tip InspectionQuickPicker."""

from __future__ import annotations

import os

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication, QWidget

from core import config, global_hotkeys, i18n
from core.dcomp_grayscale import INSPECTION_MODES
from ui.inspection_quick_picker import InspectionQuickPicker
from ui.settings_sidebar import SettingsSidebar
from ui.window.grayscale_mixin import GrayscaleMixin
from ui.window.hotkey_mixin import HotkeyMixin
from ui.window.popup_mixin import PopupPanelMixin

_APP: QApplication | None = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    i18n.set_language(i18n.LANG_ZH)
    app = QApplication.instance() or _APP or QApplication([])
    _APP = app
    return app


class _FakeFilterController:
    def __init__(self, mode: str = "oklch") -> None:
        self.mode = mode
        self.is_active = False
        self.target = "all"
        self.last_error = ""

    def set_mode(self, mode: str) -> None:
        self.mode = mode

    def set_target(self, target) -> None:
        self.target = str(target)

    def set_backend(self, backend: str) -> None:
        self.backend = backend

    def set_regions(self, regions) -> None:
        pass

    def set_active(self, active: bool, mode: str | None = None) -> bool:
        if mode is not None:
            self.mode = mode
        self.is_active = bool(active)
        return True

    def toggle(self) -> bool:
        return self.set_active(not self.is_active, self.mode)

    def close(self) -> None:
        self.is_active = False


class _QuickPickerHost(PopupPanelMixin, GrayscaleMixin, HotkeyMixin, QWidget):
    def __init__(self, cfg: dict) -> None:
        super().__init__()
        self.cfg = cfg
        self.grayscale_overlay = _FakeFilterController(cfg.get("grayscaleFilterMode", "oklch"))
        self.region_grayscale_overlay = _FakeFilterController(
            cfg.get("regionGrayscaleFilterMode", "oklch")
        )
        self.settings_sidebar = None
        self._active_popup = None

    def _sync_sidebar_grayscale_ui(self) -> None:
        pass


def test_config_independent_modes_and_legacy_cycle_migration(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    defaults = config.default_hotkey_config()
    assert defaults["grayscaleFilterMode"] == "oklch"
    assert defaults["regionGrayscaleFilterMode"] == "oklch"
    assert defaults["inspectionQuickPickerKey"] == ""
    assert "cycleInspectionModeKey" not in defaults

    cfg = {
        "grayscaleFilterMode": "bad_mode",
        "regionGrayscaleFilterMode": "mirror_h",
        "cycleInspectionModeKey": "Ctrl+Alt+M",
        "inspectionQuickPickerKey": "",
    }
    config._sanitize_types(cfg)
    assert cfg["grayscaleFilterMode"] == "oklch"
    assert cfg["regionGrayscaleFilterMode"] == "mirror_h"
    assert cfg["inspectionQuickPickerKey"] == "Ctrl+Alt+M"
    assert "cycleInspectionModeKey" not in cfg


def test_quick_picker_flags_groups_and_mag_gating(qapp):
    picker = InspectionQuickPicker()
    try:
        flags = picker.windowFlags()
        assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
        assert picker.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        assert picker.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert len(picker.mode_buttons) == len(INSPECTION_MODES)
        for btn in [picker.btn_scope_fs, picker.btn_scope_rg, picker.btn_turn_off, *picker.mode_buttons.values()]:
            assert btn.focusPolicy() == Qt.FocusPolicy.NoFocus

        picker.sync_state(
            backend="mag",
            fs_mode="luma",
            rg_mode="luma",
            fs_active=False,
            rg_active=False,
            auto_scope=True,
        )
        assert picker.mode_buttons["oklch"].isEnabled() is True
        assert picker.mode_buttons["luma"].isEnabled() is True
        assert picker.mode_buttons["mirror_h"].isEnabled() is False
        assert picker.mode_buttons["posterize_5"].isEnabled() is False
        assert "DComp" in picker.mode_buttons["mirror_h"].toolTip()
        assert picker.btn_turn_off.isEnabled() is False
    finally:
        picker.close()
        picker.deleteLater()


def test_quick_picker_left_click_right_click_turn_off_and_outside_dismiss(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    watch_calls: list[bool] = []
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", watch_calls.append)

    cfg = config.load_hotkey_config()
    cfg["grayscaleFilterBackend"] = "dcomp"
    cfg["grayscaleFilterMode"] = "oklch"
    cfg["regionGrayscaleFilterMode"] = "posterize_5"
    host = _QuickPickerHost(cfg)
    try:
        assert host.toggle_inspection_quick_picker(QPoint(200, 200)) is True
        picker = host._inspection_quick_picker
        assert picker.isVisible()
        assert watch_calls[-1] is True

        # Right-click sets region default mode without closing picker.
        picker.btn_scope_rg.click()
        assert picker.scope == "region"
        rg_mirror = picker.mode_buttons["mirror_h"]
        rc_event = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(5.0, 5.0),
            QPointF(5.0, 5.0),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
        rg_mirror.mousePressEvent(rc_event)
        assert picker.isVisible()
        assert host.cfg["regionGrayscaleFilterMode"] == "mirror_h"
        assert host.cfg["grayscaleFilterMode"] == "oklch"

        # Left-click activates selected mode on selected scope and auto-closes.
        picker.mode_buttons["mirror_h"].click()
        assert not picker.isVisible()
        assert host.region_grayscale_overlay.is_active is True
        assert host.region_grayscale_overlay.mode == "mirror_h"
        assert host.grayscale_overlay.is_active is False
        assert watch_calls[-1] is False

        # Re-open auto-selects active region scope; clicking active mode toggles off.
        assert host.toggle_inspection_quick_picker(QPoint(200, 200)) is True
        assert picker.scope == "region"
        assert picker.btn_turn_off.isEnabled() is True
        picker.mode_buttons["mirror_h"].click()
        assert not picker.isVisible()
        assert host.region_grayscale_overlay.is_active is False

        # Activate fullscreen mode, re-open, and click Turn Off.
        assert host.activate_inspection_mode("chroma_heatmap", scope="fullscreen") is True
        assert host.grayscale_overlay.is_active is True
        assert host.grayscale_overlay.mode == "chroma_heatmap"
        assert host.cfg["regionGrayscaleFilterMode"] == "mirror_h"
        assert host.toggle_inspection_quick_picker(QPoint(200, 200)) is True
        picker.btn_turn_off.click()
        assert not picker.isVisible()
        assert host.grayscale_overlay.is_active is False

        # Clicking outside dismisses quick picker cleanly.
        assert host.toggle_inspection_quick_picker(QPoint(200, 200)) is True
        outside = QPoint(picker.x() - 40, picker.y() - 40)
        host._on_global_mouse_clicked("LeftButton", outside)
        assert not picker.isVisible()
    finally:
        if getattr(host, "_inspection_quick_picker", None) is not None:
            host._inspection_quick_picker.close()
            host._inspection_quick_picker.deleteLater()
        host.deleteLater()


def test_settings_sidebar_independent_default_mode_roundtrip(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))

    class _StubCompanion:
        _connected = False
        def _has_session(self): return False
        def _disconnect(self): pass

    class _StubSync:
        def __init__(self): self.companion_sync = _StubCompanion()

    class _StubHost(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.load_hotkey_config()
            self.sync_thread = _StubSync()
        def on_settings_saved(self): pass
        def zoom_ui(self, *args, **kwargs): pass
        def update_window_flags(self): pass
        def update_no_focus_policies(self): pass

    host = _StubHost()
    sidebar = SettingsSidebar(host)
    try:
        sidebar.combo_grayscale_mode.blockSignals(True)
        sidebar.combo_region_grayscale_mode.blockSignals(True)
        sidebar.combo_grayscale_mode.setCurrentIndex(
            sidebar.combo_grayscale_mode.findData("posterize_5")
        )
        sidebar.combo_region_grayscale_mode.setCurrentIndex(
            sidebar.combo_region_grayscale_mode.findData("mirror_h")
        )
        sidebar.combo_grayscale_mode.blockSignals(False)
        sidebar.combo_region_grayscale_mode.blockSignals(False)
        sidebar.save_settings()

        loaded = config.load_hotkey_config()
        assert loaded["grayscaleFilterMode"] == "posterize_5"
        assert loaded["regionGrayscaleFilterMode"] == "mirror_h"

        sidebar.refresh_ui()
        assert sidebar.combo_grayscale_mode.currentData() == "posterize_5"
        assert sidebar.combo_region_grayscale_mode.currentData() == "mirror_h"
    finally:
        sidebar.deleteLater()
        host.deleteLater()


def test_quick_picker_native_event_never_delegates_to_super(qapp):
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "ui" / "inspection_quick_picker.py").read_text(
        encoding="utf-8"
    )
    assert "super().nativeEvent" not in src
    picker = InspectionQuickPicker()
    try:
        assert picker.nativeEvent(b"windows_generic_MSG", 0) == (False, 0)
        assert picker.nativeEvent(b"other", 0) == (False, 0)
    finally:
        picker.close()
        picker.deleteLater()


def test_toggle_inspection_quick_picker_ignores_tray_bool_arg(qapp, tmp_path, monkeypatch):
    from PyQt6.QtGui import QCursor

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", lambda _v: None)
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: QPoint(240, 260)))

    cfg = config.load_hotkey_config()
    host = _QuickPickerHost(cfg)
    try:
        # Simulate QAction.triggered(False) passing a bool instead of QPoint.
        assert host.toggle_inspection_quick_picker(False) is True
        assert host._inspection_quick_picker.isVisible()
    finally:
        if getattr(host, "_inspection_quick_picker", None) is not None:
            host._inspection_quick_picker.close()
            host._inspection_quick_picker.deleteLater()
        host.deleteLater()
