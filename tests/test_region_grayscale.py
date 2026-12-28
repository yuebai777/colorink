"""Unit and integration tests for the Window / Region Grayscale Filter (multi-region & UI)."""
from __future__ import annotations

import os
import tempfile
from unittest.mock import MagicMock

import pytest

from core import config, i18n
from core.dcomp_grayscale import DCompGrayscaleController
from core.region_grayscale import (
    RegionGrayscaleController,
    active_region_tuples,
    format_region_status_from_entries,
    normalize_region_entries,
    normalize_region_tuple,
    read_region_entries_from_config,
    region_to_config_dict,
    write_regions_to_config,
)


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    i18n.set_language(i18n.LANG_ZH)
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.mark.parametrize("region", [False, True])
def test_foreground_restore_raises_only_active_filter_once(qapp, monkeypatch, region):
    from PyQt6.QtWidgets import QWidget

    from ui.window import picker_actions
    from ui.window.picker_actions import PickerActionsMixin

    class Palette(PickerActionsMixin, QWidget):
        pass

    win = Palette()
    win.cfg = {"onlyShowInCsp": True, "syncSoftware": "sai"}
    win.grayscale_overlay = MagicMock(is_active=not region)
    win.region_grayscale_overlay = MagicMock(is_active=region)
    active, inactive = win.grayscale_overlay, win.region_grayscale_overlay
    if region:
        active, inactive = inactive, active
    win.set_floating_foreground_visible = MagicMock()
    gui, proc = MagicMock(), MagicMock()
    proc.GetWindowThreadProcessId.return_value = (1, os.getpid() + 1)
    monkeypatch.setattr(picker_actions, "win32gui", gui)
    monkeypatch.setattr(picker_actions, "win32process", proc)
    monkeypatch.setattr(picker_actions, "_resolve_process_exe", lambda pid: "other.exe")
    gui.GetClassName.return_value = "Test"
    gui.GetWindowText.return_value = "other"
    try:
        win.show()
        win.check_foreground_window()
        qapp.processEvents()
        assert not win.isVisible()
        active.raise_overlays.assert_not_called()

        gui.GetWindowText.return_value = "Paint Tool SAI"
        win.check_foreground_window()
        assert win.isVisible()
        win.set_floating_foreground_visible.assert_called_with(True)
        active.raise_overlays.assert_not_called()
        qapp.processEvents()
        win.check_foreground_window()
        qapp.processEvents()
        active.raise_overlays.assert_called_once_with()
        inactive.raise_overlays.assert_not_called()
        active.set_active.assert_not_called()

        win.hide()
        win.show()
        active.is_active = False
        qapp.processEvents()
        active.raise_overlays.assert_called_once_with()
    finally:
        win.close()


def test_normalize_region_tuple_and_dict():
    assert normalize_region_tuple(None) is None
    assert normalize_region_tuple((100, 200, 640, 480)) == (100, 200, 640, 480)
    assert normalize_region_tuple([10, 20, 300, 400]) == (10, 20, 300, 400)
    assert normalize_region_tuple({"x": 50, "y": 60, "width": 800, "height": 600}) == (
        50,
        60,
        800,
        600,
    )
    assert normalize_region_tuple({"x": 0, "y": 0, "width": 0, "height": 500}) is None
    assert normalize_region_tuple({"x": 0, "y": 0, "width": -10, "height": 500}) is None

    assert region_to_config_dict(None) is None
    assert region_to_config_dict((12, 34, 560, 780)) == {
        "x": 12,
        "y": 34,
        "width": 560,
        "height": 780,
    }


def test_multi_region_config_helpers_and_migration():
    entries = normalize_region_entries([
        {"x": 10, "y": 20, "width": 300, "height": 400},
        {"x": 500, "y": 20, "width": 250, "height": 300, "enabled": False, "name": "参考区"},
        {"x": 0, "y": 0, "width": 0, "height": 100},  # invalid -> dropped
    ])
    assert entries == [
        {"x": 10, "y": 20, "width": 300, "height": 400, "enabled": True},
        {"x": 500, "y": 20, "width": 250, "height": 300, "enabled": False, "name": "参考区"},
    ]
    assert active_region_tuples(entries) == [(10, 20, 300, 400)]

    cfg = {}
    write_regions_to_config(cfg, entries)
    assert len(cfg["grayscaleFilterRegions"]) == 2
    assert cfg["grayscaleFilterRegion"] == {"x": 10, "y": 20, "width": 300, "height": 400}
    assert read_region_entries_from_config(cfg) == entries

    assert format_region_status_from_entries([]) == "默认最大化"
    assert format_region_status_from_entries([entries[0]]) == "300×400 (10, 20)"
    assert format_region_status_from_entries(entries) == "共 2 个区域（已启用 1 个）"
    disabled_only = [dict(entries[0], enabled=False)]
    assert "已全部停用" in format_region_status_from_entries(disabled_only)

    # Legacy single-region migration from v5 -> v6
    legacy_cfg = {
        config.CONFIG_SCHEMA_KEY: 5,
        "grayscaleFilterRegion": {"x": 89, "y": 115, "width": 2184, "height": 1400},
    }
    migrated = config.migrate_config(legacy_cfg)
    assert migrated[config.CONFIG_SCHEMA_KEY] == config.CONFIG_SCHEMA_VERSION
    assert migrated["grayscaleFilterRegions"] == [
        {"x": 89, "y": 115, "width": 2184, "height": 1400, "enabled": True}
    ]


def test_dcomp_controller_set_region_and_multi_regions_sync_dll():
    ctrl = DCompGrayscaleController.__new__(DCompGrayscaleController)
    mock_dll = MagicMock()
    mock_dll.dcomp_filter_set_region.return_value = True
    mock_dll.dcomp_filter_set_regions.return_value = True
    ctrl._dll = mock_dll
    ctrl._mode = "oklch"
    ctrl._target = "all"
    ctrl._target_index = -1
    ctrl._region = None
    ctrl._regions = []
    ctrl.last_error = ""

    assert ctrl.set_region((100, 150, 800, 600)) is True
    assert ctrl.region == (100, 150, 800, 600)
    assert ctrl.regions == [(100, 150, 800, 600)]
    mock_dll.dcomp_filter_set_region.assert_called_with(100, 150, 800, 600)

    assert ctrl.set_regions([(10, 20, 300, 200), (400, 50, 500, 350)]) is True
    assert ctrl.regions == [(10, 20, 300, 200), (400, 50, 500, 350)]
    assert ctrl.region == (10, 20, 300, 200)
    assert mock_dll.dcomp_filter_set_regions.called
    arr_arg, count_arg = mock_dll.dcomp_filter_set_regions.call_args.args
    assert count_arg == 2
    assert (arr_arg[0].x, arr_arg[0].y, arr_arg[0].w, arr_arg[0].h) == (10, 20, 300, 200)
    assert (arr_arg[1].x, arr_arg[1].y, arr_arg[1].w, arr_arg[1].h) == (400, 50, 500, 350)

    assert ctrl.clear_region() is True
    assert ctrl.region is None
    assert ctrl.regions == []
    mock_dll.dcomp_filter_set_region.assert_called_with(0, 0, 0, 0)


def test_region_grayscale_controller_lifecycle_and_reset():
    ctrl = RegionGrayscaleController.__new__(RegionGrayscaleController)
    ctrl._mode = "oklch"
    ctrl._preferred_backend = "auto"
    ctrl._target = "all"
    ctrl._region = None
    ctrl._regions = []
    ctrl.last_error = ""

    fake_dcomp = MagicMock()
    fake_dcomp.is_available = True
    fake_dcomp.is_healthy = True
    fake_dcomp.is_active = False

    def _dcomp_set_active(active, mode=None):
        fake_dcomp.is_active = bool(active)
        return True

    fake_dcomp.set_active.side_effect = _dcomp_set_active
    fake_mag = MagicMock()
    fake_mag.is_available = True
    fake_mag.is_healthy = True
    fake_mag.is_active = False

    ctrl._dcomp = fake_dcomp
    ctrl._mag = fake_mag
    ctrl._active_engine = None

    assert ctrl.format_region_status() == "默认最大化"
    ctrl.set_region((200, 100, 900, 700))
    assert ctrl.region == (200, 100, 900, 700)
    assert ctrl.format_region_status() == "900×700 (200, 100)"

    assert ctrl.toggle() is True
    assert ctrl.is_active is True
    fake_dcomp.set_region.assert_called_with((200, 100, 900, 700))

    # Multi-region propagation
    ctrl.set_regions([(10, 20, 300, 400), (500, 100, 250, 350)])
    assert ctrl.regions == [(10, 20, 300, 400), (500, 100, 250, 350)]
    assert ctrl.format_region_status() == "已启用 2 个区域"
    fake_dcomp.set_regions.assert_called_with([(10, 20, 300, 400), (500, 100, 250, 350)])

    # Removing the clip on a live renderer can briefly enlarge it to the entire screen.
    fake_dcomp.reset_mock()
    assert ctrl.toggle() is False or ctrl.is_active is False
    fake_dcomp.set_active.assert_called_once_with(False)
    fake_dcomp.clear_region.assert_called_once()
    calls = [call[0] for call in fake_dcomp.method_calls]
    assert calls.index("set_active") < calls.index("clear_region")


def _mouse_event(ev_type, x: float, y: float, button, buttons, mod=None):
    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    return QMouseEvent(
        ev_type,
        QPointF(x, y),
        QPointF(x, y),
        button,
        buttons,
        mod or Qt.KeyboardModifier.NoModifier,
    )


def test_region_grayscale_selector_multi_region_edit_and_signals(qapp, monkeypatch):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    from ui.region_grayscale_selector import RegionGrayscaleSelector

    selector = RegionGrayscaleSelector(None)
    multi_selected = []
    single_selected = []
    replaced = []
    reset_called = []
    canceled = []
    selector.regionsSelected.connect(lambda regs: multi_selected.append(regs))
    selector.regionSelected.connect(lambda x, y, w, h: single_selected.append((x, y, w, h)))
    selector.regionReplaced.connect(lambda idx, x, y, w, h: replaced.append((idx, x, y, w, h)))
    selector.regionReset.connect(lambda: reset_called.append(True))
    selector.canceled.connect(lambda: canceled.append(True))

    # Stub physical cursor pos to return globalPosition coordinates directly
    monkeypatch.setattr(
        RegionGrayscaleSelector,
        "_physical_cursor_pos",
        staticmethod(lambda pt=None: (pt.x(), pt.y()) if pt is not None else (0, 0)),
    )

    selector.setGeometry(0, 0, 1920, 1080)
    selector._monitors = []
    selector._is_selecting = True

    # Draw box #1: (50, 60) -> (350, 260) => 300x200
    selector.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, 50, 60, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
    selector.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, 350, 260, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
    selector.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, 350, 260, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))
    assert len(selector._regions) == 1
    assert selector._regions[0]["width"] == 300

    # Draw box #2: (500, 100) -> (700, 300) => 200x200
    selector.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, 500, 100, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
    selector.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, 700, 300, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
    selector.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, 700, 300, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))
    assert len(selector._regions) == 2

    # Move box #1 by (+20, +10) dragging its interior at (150, 150)
    selector.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, 150, 150, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
    selector.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, 170, 160, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
    selector.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, 170, 160, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))
    assert (selector._regions[0]["x"], selector._regions[0]["y"]) == (70, 70)

    # Confirm via Enter -> emits both regions in regionsSelected
    selector.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    assert len(multi_selected) == 1
    assert [(r["x"], r["y"], r["width"], r["height"]) for r in multi_selected[0]] == [
        (70, 70, 300, 200),
        (500, 100, 200, 200),
    ]

    # Right-click inside a box deletes that box; right-click outside cancels
    selector._is_selecting = True
    selector._regions = [
        {"x": 50, "y": 60, "width": 300, "height": 200, "enabled": True},
        {"x": 500, "y": 100, "width": 200, "height": 200, "enabled": True},
    ]
    selector.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, 550, 150, Qt.MouseButton.RightButton, Qt.MouseButton.RightButton))
    assert len(selector._regions) == 1
    assert len(canceled) == 0

    selector.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, 900, 900, Qt.MouseButton.RightButton, Qt.MouseButton.RightButton))
    assert len(canceled) == 1

    # Space key resets to maximized when no regions are drawn
    selector._is_selecting = True
    selector._regions = []
    selector.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier))
    assert len(reset_called) == 1

    # Single-region replace mode emits regionReplaced immediately on release
    selector._is_selecting = True
    selector._replace_index = 1
    selector._regions = []
    selector.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, 100, 120, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
    selector.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, 400, 320, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
    selector.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, 400, 320, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))
    assert replaced == [(1, 100, 120, 300, 200)]
    assert single_selected[-1] == (100, 120, 300, 200)


def test_settings_sidebar_multi_region_controls_and_toggles(qapp, monkeypatch):
    tmp = tempfile.mkdtemp(prefix="colorink-region-gray-")
    monkeypatch.setattr(config, "get_user_data_dir", lambda: tmp)

    from PyQt6.QtWidgets import QCheckBox, QPushButton, QWidget
    from ui.settings_sidebar import SettingsSidebar

    class StubCompanionSync:
        def _has_session(self):
            return False

        def _disconnect(self):
            pass

    class StubSyncThread:
        def __init__(self):
            self.companion_sync = StubCompanionSync()

    class StubOverlay:
        def __init__(self):
            self.is_active = False

    class StubMainWindow(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.load_hotkey_config()
            self.sync_thread = StubSyncThread()
            self.grayscale_overlay = StubOverlay()
            self.region_grayscale_overlay = StubOverlay()
            self.select_calls = []
            self.reset_called = 0
            self.applied_batches = []

        def on_settings_saved(self):
            pass

        def toggle_fullscreen_grayscale(self):
            self.grayscale_overlay.is_active = not self.grayscale_overlay.is_active
            return self.grayscale_overlay.is_active

        def toggle_region_grayscale(self):
            self.region_grayscale_overlay.is_active = not self.region_grayscale_overlay.is_active
            return self.region_grayscale_overlay.is_active

        def start_select_grayscale_region(self, replace_index=None):
            self.select_calls.append(replace_index)

        def apply_grayscale_regions(self, entries, activate=False):
            normalized = write_regions_to_config(self.cfg, entries)
            self.applied_batches.append((normalized, activate))
            return normalized

        def reset_grayscale_region_to_maximized(self):
            self.reset_called += 1
            write_regions_to_config(self.cfg, [])

        def float_panel(self, *args, **kwargs):
            return False

        def dock_panel(self, *args, **kwargs):
            return False

        def zoom_ui(self, *args, **kwargs):
            pass

        def update_window_flags(self):
            pass

        def update_no_focus_policies(self):
            pass

    parent = StubMainWindow()
    sidebar = SettingsSidebar(parent)
    sidebar.setVisible(False)
    parent.settings_sidebar = sidebar

    assert sidebar.btn_region_grayscale.val == config.DEFAULT_HOTKEYS["regionGrayscaleKey"]
    assert sidebar.lbl_grayscale_region.text() == "默认最大化"
    assert not sidebar.btn_reset_grayscale_region.isEnabled()

    # Quick toggle buttons in Filter page actually toggle and update UI state
    assert sidebar.btn_toggle_fullscreen_grayscale.text() == "开启全屏灰度"
    sidebar.btn_toggle_fullscreen_grayscale.click()
    assert parent.grayscale_overlay.is_active is True
    assert sidebar.btn_toggle_fullscreen_grayscale.text() == "关闭全屏灰度"
    assert sidebar.lbl_fullscreen_grayscale_status.text() == "● 已开启"

    sidebar.btn_toggle_region_grayscale.click()
    assert parent.region_grayscale_overlay.is_active is True
    assert sidebar.btn_toggle_region_grayscale.text() == "关闭区域灰度"

    # Legacy single-region dict compatibility
    sidebar.cfg["grayscaleFilterRegion"] = {"x": 100, "y": 120, "width": 640, "height": 480}
    sidebar._refresh_grayscale_region_ui()
    assert sidebar.lbl_grayscale_region.text() == "640×480 (100, 120)"
    assert sidebar.btn_reset_grayscale_region.isEnabled()

    # Multi-region list renders per-region rows with toggle, reselect, delete
    sidebar.cfg["grayscaleFilterRegions"] = [
        {"x": 100, "y": 120, "width": 640, "height": 480, "enabled": True},
        {"x": 800, "y": 120, "width": 400, "height": 300, "enabled": True},
    ]
    sidebar._refresh_grayscale_region_ui()
    assert sidebar.lbl_grayscale_region.text() == "共 2 个区域（已启用 2 个）"
    assert sidebar._grayscale_regions_layout.count() == 2

    # Uncheck second region row
    row2 = sidebar._grayscale_regions_layout.itemAt(1).widget()
    cb2 = row2.findChild(QCheckBox)
    assert cb2 is not None and cb2.isChecked()
    cb2.click()
    assert sidebar.cfg["grayscaleFilterRegions"][1]["enabled"] is False
    assert sidebar.lbl_grayscale_region.text() == "共 2 个区域（已启用 1 个）"

    # Click reselect on first region row
    row1 = sidebar._grayscale_regions_layout.itemAt(0).widget()
    reselect_btn = row1.findChild(QPushButton, "GrayscaleActionSmall")
    assert reselect_btn is not None
    reselect_btn.click()
    assert parent.select_calls[-1] == 0

    # Delete first region row
    del_btn = row1.findChild(QPushButton, "GrayscaleRemoveSmall")
    assert del_btn is not None
    del_btn.click()
    assert len(sidebar.cfg["grayscaleFilterRegions"]) == 1
    assert sidebar.cfg["grayscaleFilterRegions"][0]["x"] == 800

    sidebar.btn_select_grayscale_region.click()
    assert parent.select_calls[-1] is None

    sidebar.btn_reset_grayscale_region.click()
    assert parent.reset_called == 1
    assert sidebar.lbl_grayscale_region.text() == "默认最大化"


def test_windowed_mag_multi_region_bounds(monkeypatch):
    import threading
    import core.region_grayscale as rg
    from core.region_grayscale import WindowedMagGrayscale, pseudo_fullscreen_physical_rect

    assert pseudo_fullscreen_physical_rect(0, 0, 1920, 1080) == (0, 0, 1920, 1078)
    assert pseudo_fullscreen_physical_rect(0, 0, 2560, 1600) == (0, 0, 2560, 1597)
    assert pseudo_fullscreen_physical_rect(-1920, 0, 3840, 2160) == (-1920, 0, 3840, 2156)

    mag = WindowedMagGrayscale.__new__(WindowedMagGrayscale)
    mag._user32 = None
    mag._kernel32 = None
    mag._mag_dll = None
    mag._is_active = False
    mag._running = False
    mag._target = "all"
    mag._target_index = -1
    mag._region = None
    mag._regions = []
    mag.last_error = ""
    mag._cond = threading.Condition()

    # In maximized/pseudo-fullscreen mode with multiple monitors, each screen gets its own pseudo-fullscreen rect
    monkeypatch.setattr(
        rg,
        "enumerate_physical_monitor_rects",
        lambda _u32=None: [(0, 0, 2560, 1600), (2560, 0, 1920, 1080)],
    )
    assert mag._compute_bounds_list() == [(0, 0, 2560, 1597), (2560, 0, 1920, 1078)]
    mag.set_target("1")
    assert mag._compute_bounds_list() == [(2560, 0, 1920, 1078)]
    mag.set_target("all")

    assert mag.set_regions([(10, 20, 300, 400), (500, 600, 200, 150)]) is True
    assert mag.regions == [(10, 20, 300, 400), (500, 600, 200, 150)]
    assert mag._compute_bounds_list() == [(10, 20, 300, 400), (500, 600, 200, 150)]
    mag.clear_regions()
    assert mag.regions == []
    assert mag._compute_bounds_list() == [(0, 0, 2560, 1597), (2560, 0, 1920, 1078)]


def test_picker_actions_multi_region_flow(qapp, monkeypatch):
    tmp = tempfile.mkdtemp(prefix="colorink-picker-region-")
    monkeypatch.setattr(config, "get_user_data_dir", lambda: tmp)

    from PyQt6.QtWidgets import QWidget
    from ui.window.picker_actions import PickerActionsMixin

    class FakeOverlay:
        def __init__(self):
            self.is_active = False
            self.last_error = ""
            self.regions = []

        def set_active(self, active, mode=None):
            self.is_active = bool(active)
            return True

        def toggle(self):
            self.is_active = not self.is_active
            return self.is_active

        def set_regions(self, regs):
            self.regions = list(regs)
            return True

        def clear_region(self):
            self.regions = []
            return True

    class FakeSelector:
        def __init__(self):
            self.regionsSelected = MagicMock()
            self.regionReplaced = MagicMock()
            self.regionReset = MagicMock()
            self.canceled = MagicMock()
            self.started_with = None

        def start_selection(self, regions=None, replace_index=None):
            self.started_with = (regions, replace_index)

    class FakeSettingsWindow:
        def __init__(self):
            self.visible = True
            self.raised = 0

        def isVisible(self):
            return self.visible

        def hide(self):
            self.visible = False

        def show(self):
            self.visible = True

        def raise_(self):
            self.raised += 1

    class Host(PickerActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.load_hotkey_config()
            self.grayscale_overlay = FakeOverlay()
            self.region_grayscale_overlay = FakeOverlay()
            self.region_grayscale_selector = FakeSelector()
            self.settings_window = FakeSettingsWindow()
            self.settings_sidebar = None

    host = Host()
    write_regions_to_config(host.cfg, [
        {"x": 10, "y": 20, "width": 300, "height": 400, "enabled": True},
        {"x": 500, "y": 20, "width": 250, "height": 300, "enabled": False, "name": "保留区"},
    ])
    host.region_grayscale_overlay.set_active(True)

    # Start selection: pauses active region overlay & hides settings window
    host.start_select_grayscale_region()
    assert host.region_grayscale_overlay.is_active is False
    assert host.settings_window.visible is False

    # Cancel restores previous active region overlay & settings window
    host._on_grayscale_selection_canceled()
    assert host.region_grayscale_overlay.is_active is True
    assert host.settings_window.visible is True

    # Multi-region confirm preserves disabled entry and activates region overlay
    host.start_select_grayscale_region()
    host._on_grayscale_regions_selected([
        {"x": 10, "y": 20, "width": 300, "height": 400, "enabled": True},
        {"x": 900, "y": 100, "width": 320, "height": 240, "enabled": True},
    ])
    saved = read_region_entries_from_config(host.cfg)
    assert len(saved) == 3
    assert saved[2]["enabled"] is False
    assert saved[2]["name"] == "保留区"
    assert host.region_grayscale_overlay.regions == [(10, 20, 300, 400), (900, 100, 320, 240)]
    assert host.region_grayscale_overlay.is_active is True
    assert host.settings_window.visible is True

    # Single-region replace preserves name & other regions
    host._on_grayscale_region_replaced(2, 600, 50, 280, 260)
    saved2 = read_region_entries_from_config(host.cfg)
    assert saved2[2] == {"x": 600, "y": 50, "width": 280, "height": 260, "enabled": True, "name": "保留区"}
    assert len(host.region_grayscale_overlay.regions) == 3

    # Fullscreen grayscale toggle deactivates region grayscale
    assert host.toggle_fullscreen_grayscale() is True
    assert host.grayscale_overlay.is_active is True
    assert host.region_grayscale_overlay.is_active is False


def test_on_settings_saved_preserves_fullscreen_and_reactivates_on_backend_switch(qapp, monkeypatch):
    """Saving settings with saved regions must not clip an active fullscreen DComp filter,
    and switching backends while fullscreen is active must keep it running on the new backend."""
    tmp = tempfile.mkdtemp(prefix="colorink-picker-saved-")
    monkeypatch.setattr(config, "get_user_data_dir", lambda: tmp)

    from PyQt6.QtWidgets import QWidget
    import core.dcomp_grayscale as dg_mod
    import core.mag_grayscale as mg_mod
    from ui.window.picker_actions import PickerActionsMixin

    class FakeSharedDLL:
        def __init__(self):
            self.active = False
            self.healthy = True
            self.regions = []
            self.mode = 0
            self.target = -1

        def dcomp_filter_init(self): return True
        def dcomp_filter_set_active(self, active): self.active = bool(active); return True
        def dcomp_filter_set_mode(self, mode): self.mode = int(mode)
        def dcomp_filter_set_target(self, target): self.target = int(target); return True
        def dcomp_filter_is_active(self): return self.active
        def dcomp_filter_is_healthy(self): return self.healthy
        def dcomp_filter_get_screen_count(self): return 1
        def dcomp_filter_get_stats(self, buf): buf[4] = 1
        def dcomp_filter_set_region(self, x, y, w, h):
            self.regions = [(x, y, w, h)] if w > 0 and h > 0 else []
            return True
        def dcomp_filter_set_regions(self, arr, count):
            self.regions = [(arr[i].x, arr[i].y, arr[i].w, arr[i].h) for i in range(count)]
            return True
        def dcomp_filter_cleanup(self): self.active = False

    shared_dll = FakeSharedDLL()
    DCompGrayscaleController._dll_clients.clear()
    DCompGrayscaleController._active_owner = None
    monkeypatch.setattr(DCompGrayscaleController, "_find_dll", staticmethod(lambda: "fake.dll"))
    monkeypatch.setattr(DCompGrayscaleController, "_load_dll", lambda self, p: setattr(self, "_dll", shared_dll))

    class FakeMag:
        is_available = True
        is_healthy = True
        def __init__(self, mode="luma"):
            self.mode = mode
            self.target = "all"
            self.is_active = False
            self.last_error = ""
        def set_target(self, t): self.target = t
        def set_mode(self, m): self.mode = m
        def set_active(self, a, m=None): self.is_active = bool(a); return True
        def close(self): self.is_active = False

    monkeypatch.setattr(mg_mod, "MagFilterController", FakeMag)

    class Host(PickerActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.load_hotkey_config()
            self.cfg["grayscaleFilterBackend"] = "dcomp"
            self.cfg["grayscaleFilterMode"] = "oklch"
            write_regions_to_config(self.cfg, [{"x": 50, "y": 50, "width": 300, "height": 200, "enabled": True}])
            self.grayscale_overlay = dg_mod.DCompGrayscaleController(mode="oklch")
            self.region_grayscale_overlay = RegionGrayscaleController(mode="oklch")
            self.sync_thread = None
            self.settings_sidebar = None
            self.sidebar_sync_count = 0

        def _sync_sidebar_grayscale_ui(self):
            self.sidebar_sync_count += 1

    host = Host()
    assert host.grayscale_overlay.set_active(True) is True
    assert host.grayscale_overlay.is_active is True
    assert host.region_grayscale_overlay.is_active is False

    # Saving settings while fullscreen is active must NOT push region rects into shared DLL
    host._apply_grayscale_settings_from_cfg()
    assert host.grayscale_overlay.is_active is True
    assert host.region_grayscale_overlay.is_active is False
    assert shared_dll.regions == []
    assert host.sidebar_sync_count >= 1

    # Switching backend while fullscreen is active preserves active state on new backend
    host.cfg["grayscaleFilterBackend"] = "mag"
    host._apply_grayscale_settings_from_cfg()
    assert isinstance(host.grayscale_overlay, FakeMag)
    assert host.grayscale_overlay.is_active is True
    assert shared_dll.active is False


def test_region_grayscale_refuses_silent_mag_fallback_for_non_grayscale_modes(monkeypatch):
    from core import dcomp_grayscale as dg_mod

    class FailingDComp:
        def __init__(self, mode="oklch"):
            self._mode = mode
            self.last_error = "no GPU"
            self.is_available = True
            self.is_active = False
            self.is_healthy = False

        def set_target(self, target): pass
        def set_mode(self, mode): self._mode = mode
        def set_region(self, r): pass
        def set_regions(self, rs): pass
        def set_active(self, active, mode=None): return False
        def close(self): pass

    class FakeMag:
        def __init__(self):
            self.is_available = True
            self.is_active = False
            self.is_healthy = True
            self.last_error = ""
            self.activated = 0

        def set_target(self, target): pass
        def set_region(self, r): pass
        def set_regions(self, rs): pass
        def set_active(self, active, mode=None):
            self.activated += 1
            self.is_active = bool(active)
            return True
        def close(self): pass

    monkeypatch.setattr(dg_mod, "DCompGrayscaleController", FailingDComp)
    import core.region_grayscale as rg_mod
    monkeypatch.setattr(rg_mod, "DCompGrayscaleController", FailingDComp)
    monkeypatch.setattr(rg_mod, "WindowedMagGrayscale", FakeMag)

    for mode in ("posterize_5", "chroma_heatmap", "cvd_protan", "mirror_h"):
        ctrl = RegionGrayscaleController(mode=mode, backend="auto")
        assert ctrl.set_active(True) is False
        assert ctrl._mag.activated == 0
        assert "DComp" in ctrl.last_error

        ctrl_mag = RegionGrayscaleController(mode=mode, backend="mag")
        assert ctrl_mag.set_active(True) is False
        assert ctrl_mag.last_error != ""
        assert ctrl_mag._mag.activated == 0


def test_windowed_mag_live_overlay_click_through():
    import sys
    import time

    if sys.platform != "win32":
        pytest.skip("Windows-only Win32 overlay test")

    from core.region_grayscale import WindowedMagGrayscale
    from tests._win32_overlay_helper import (
        REQUIRED_OVERLAY_EX_STYLE,
        CrossProcessTargetWindow,
        enum_visible_pid_windows_by_title,
        get_ex_style,
        get_foreground_window,
    )

    mag = WindowedMagGrayscale()
    with CrossProcessTargetWindow(140, 140, 240, 180) as target:
        assert target.hit_test() == target.hwnd
        try:
            mag.set_regions([(140, 140, 240, 180)])
            ok = mag.set_active(True)
            if not ok:
                if os.environ.get("CI"):
                    pytest.skip(f"Headless CI cannot activate WindowedMagGrayscale: {mag.last_error}")
                pytest.fail(f"WindowedMagGrayscale activation failed: {mag.last_error}")

            mag.raise_overlays()
            time.sleep(0.12)
            deadline = time.monotonic() + 0.8
            hosts = []
            while time.monotonic() < deadline:
                hosts = enum_visible_pid_windows_by_title(os.getpid(), "ColorinkRegionGrayscaleHost")
                if hosts:
                    break
                time.sleep(0.02)
            assert len(hosts) >= 1
            for hwnd in hosts:
                ex_style = get_ex_style(hwnd)
                assert (ex_style & REQUIRED_OVERLAY_EX_STYLE) == REQUIRED_OVERLAY_EX_STYLE, (
                    f"mag host 0x{hwnd:x} missing ex-styles: got 0x{ex_style:08x}, "
                    f"need 0x{REQUIRED_OVERLAY_EX_STYLE:08x}"
                )
            hit = target.hit_test()
            assert hit == target.hwnd, f"cross-process hit returned 0x{hit:x}, expected target 0x{target.hwnd:x}"
            assert get_foreground_window() not in hosts
        finally:
            mag.set_active(False)
            mag.close()
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline:
                if not enum_visible_pid_windows_by_title(os.getpid(), "ColorinkRegionGrayscaleHost"):
                    break
                time.sleep(0.02)
            assert not enum_visible_pid_windows_by_title(os.getpid(), "ColorinkRegionGrayscaleHost")


def test_windowed_mag_destroys_host_when_set_layered_fails():
    from core.region_grayscale import WindowedMagGrayscale

    mag = WindowedMagGrayscale()
    destroyed: list[int] = []

    fake_user32 = MagicMock()
    fake_user32.CreateWindowExW.return_value = 0x1234
    fake_user32.SetLayeredWindowAttributes.return_value = 0
    fake_user32.DestroyWindow.side_effect = lambda h: destroyed.append(h)

    fake_mag = MagicMock()
    mag._user32 = fake_user32
    mag._mag_dll = fake_mag

    assert mag._create_mag_slot(0, 0, 0, 200, 200) is None
    assert destroyed == [0x1234]
    assert fake_user32.CreateWindowExW.call_count == 1
    fake_mag.MagSetColorEffect.assert_not_called()


def test_region_grayscale_controller_forwards_present_mode(monkeypatch):
    import core.region_grayscale as rg_mod

    seen: list[str] = []

    class FakeDComp:
        def __init__(self, mode="oklch"):
            self.is_available = True
            self.is_active = False
            self.is_healthy = True
            self.last_error = ""
            self.present_mode = "gdi"

        def set_present_mode(self, mode):
            seen.append(mode)
            self.present_mode = mode

        def set_region(self, r): pass
        def set_regions(self, rs): pass
        def set_target(self, t): pass
        def close(self): pass

    monkeypatch.setattr(rg_mod, "DCompGrayscaleController", FakeDComp)
    ctrl = RegionGrayscaleController(mode="oklch", backend="dcomp")
    ctrl.set_present_mode("swapchain")
    assert seen == ["swapchain"]
    assert ctrl.present_mode == "swapchain"
    ctrl.set_present_mode("invalid")
    assert seen == ["swapchain", "gdi"]
    assert ctrl.present_mode == "gdi"


def test_build_monitor_maps_pairs_screens_by_geometry_not_raw_index(monkeypatch):
    """When Qt screens() and native_dcomp screens disagree in order, each map keeps matching rect+dpr."""
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QGuiApplication
    import core.dcomp_grayscale as dg
    import ui.region_grayscale_selector as sel_mod

    class FakeScreen:
        def __init__(self, geo: QRect, dpr: float, name: str):
            self._geo = geo
            self._dpr = dpr
            self._name = name

        def geometry(self):
            return self._geo

        def devicePixelRatio(self):
            return self._dpr

        def name(self):
            return self._name

    # Qt reports: 0=DISPLAY1 (150%), 1=Wacom (125%, right), 2=DELL (100%, left portrait)
    qt_display1 = FakeScreen(QRect(0, 0, 1707, 1067), 1.5, "DISPLAY1")
    qt_wacom = FakeScreen(QRect(2560, 0, 2048, 1280), 1.25, "Wacom DTK168")
    qt_dell = FakeScreen(QRect(-1440, 0, 1440, 2560), 1.0, "DELL P2423D")

    class FakeApp(QGuiApplication):
        pass

    fake_app = FakeApp.__new__(FakeApp)
    monkeypatch.setattr(sel_mod.QApplication, "instance", staticmethod(lambda: fake_app))
    monkeypatch.setattr(FakeApp, "screens", lambda self: [qt_display1, qt_wacom, qt_dell])

    # Native order has DELL at 1 and Wacom at 2 (swapped vs Qt!)
    monkeypatch.setattr(
        dg,
        "enumerate_native_screens",
        lambda dll=None: [
            {"index": 0, "device": "\\\\.\\DISPLAY1", "name": "DISPLAY1", "rect": (0, 0, 2560, 1600)},
            {"index": 1, "device": "\\\\.\\DISPLAY2", "name": "DELL P2423D", "rect": (-1440, 0, 1440, 2560)},
            {"index": 2, "device": "\\\\.\\DISPLAY3", "name": "Wacom DTK168", "rect": (2560, 0, 2560, 1600)},
        ],
    )

    maps = sel_mod.build_monitor_maps()
    assert len(maps) == 3
    # Index 1 must pair DELL's phys_rect with DELL's QScreen (dpr=1.0), NOT Wacom's (dpr=1.25)!
    assert maps[1].phys_rect == (-1440, 0, 0, 2560)
    assert maps[1].dpr == 1.0
    assert maps[1].logical_geo == QRect(-1440, 0, 1440, 2560)
    # Index 2 must pair Wacom's phys_rect with Wacom's QScreen (dpr=1.25), NOT DELL's!
    assert maps[2].phys_rect == (2560, 0, 5120, 1600)
    assert maps[2].dpr == 1.25
    assert maps[2].logical_geo == QRect(2560, 0, 2048, 1280)


def test_selector_per_monitor_surfaces_cover_all_mixed_dpi_screens_accurately(qapp, monkeypatch):
    """Per-monitor surfaces must accurately draw, project, hit-test, move and delete on mixed-DPI monitors."""
    from PyQt6.QtCore import QEvent, QRect, Qt
    import ui.region_grayscale_selector as sel_mod
    from ui.region_grayscale_selector import RegionGrayscaleSelector, _MonitorMap

    # Exact mixed-DPI 3-monitor layout: Primary 150%, Right 175% portrait (neg Y), Left 125% (neg X)
    m0 = _MonitorMap(0, (0, 0, 3840, 2160), QRect(0, 0, 2560, 1440), 1.5)
    m1 = _MonitorMap(1, (3840, -140, 5440, 2420), QRect(3840, -140, 914, 1463), 1.75)
    m2 = _MonitorMap(2, (-2560, 558, 0, 1998), QRect(-2560, 558, 2048, 1152), 1.25)

    monkeypatch.setattr(sel_mod, "build_monitor_maps", lambda: [m0, m1, m2])

    cur_phys = [0, 0]
    monkeypatch.setattr(
        RegionGrayscaleSelector,
        "_physical_cursor_pos",
        staticmethod(lambda _pt=None: (cur_phys[0], cur_phys[1])),
    )

    selector = RegionGrayscaleSelector(None)
    try:
        selector.start_selection(regions=[{"x": 688, "y": 233, "width": 2774, "height": 1590, "enabled": True}])
        qapp.processEvents()

        # Must create dedicated secondary surfaces (one per extra monitor), NOT one stretched window.
        assert len(selector._extra_surfaces) == 2
        s1, s2 = selector._extra_surfaces
        assert selector.geometry() == m0.logical_geo
        assert s1.geometry() == m1.logical_geo
        assert s2.geometry() == m2.logical_geo

        # 1. Draw a new region on Monitor 1 (175% portrait): physical (4000, 200) -> (5000, 1200)
        cur_phys[:] = [4000, 200]
        p1_start = selector._phys_to_surface_point(s1, 4000, 200)
        s1.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, p1_start.x(), p1_start.y(), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
        cur_phys[:] = [5000, 1200]
        p1_end = selector._phys_to_surface_point(s1, 5000, 1200)
        s1.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, p1_end.x(), p1_end.y(), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        s1.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, p1_end.x(), p1_end.y(), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))

        assert len(selector._regions) == 2
        r1 = selector._regions[1]
        assert (r1["x"], r1["y"], r1["width"], r1["height"]) == (4000, 200, 1000, 1000)

        # Projected local rect on Monitor 1 MUST sit inside s1.rect() at the exact pixel-proportional location!
        lr1 = selector._phys_to_surface_rect(s1, r1["x"], r1["y"], r1["width"], r1["height"])
        assert s1.rect().contains(lr1)
        assert abs(lr1.x() - round((4000 - 3840) * s1.width() / 1600)) <= 1
        assert abs(lr1.y() - round((200 - (-140)) * s1.height() / 2560)) <= 1
        assert abs(lr1.width() - round(1000 * s1.width() / 1600)) <= 2
        assert abs(lr1.height() - round(1000 * s1.height() / 2560)) <= 2
        assert selector._hit_test_region(lr1.center(), surface=s1) == (1, "move")

        # 2. Draw a new region on Monitor 2 (125% negative-X): physical (-2200, 700) -> (-800, 1500)
        cur_phys[:] = [-2200, 700]
        p2_start = selector._phys_to_surface_point(s2, -2200, 700)
        s2.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, p2_start.x(), p2_start.y(), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
        cur_phys[:] = [-800, 1500]
        p2_end = selector._phys_to_surface_point(s2, -800, 1500)
        s2.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, p2_end.x(), p2_end.y(), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        s2.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, p2_end.x(), p2_end.y(), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))

        assert len(selector._regions) == 3
        r2 = selector._regions[2]
        assert (r2["x"], r2["y"], r2["width"], r2["height"]) == (-2200, 700, 1400, 800)
        lr2 = selector._phys_to_surface_rect(s2, r2["x"], r2["y"], r2["width"], r2["height"])
        assert s2.rect().contains(lr2)
        assert abs(lr2.x() - round((-2200 - (-2560)) * s2.width() / 2560)) <= 1
        assert abs(lr2.y() - round((700 - 558) * s2.height() / 1440)) <= 1

        # Move region #2 on Monitor 2 by (+100, -50) physical px
        cur_phys[:] = [-1500, 1100]
        c2 = lr2.center()
        s2.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, c2.x(), c2.y(), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
        cur_phys[:] = [-1400, 1050]
        s2.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, c2.x() + 80, c2.y() - 40, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        s2.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, c2.x() + 80, c2.y() - 40, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))
        assert (selector._regions[2]["x"], selector._regions[2]["y"]) == (-2100, 650)

        # Right-clicking region #1 on Monitor 1 deletes it cleanly
        s1.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, lr1.center().x(), lr1.center().y(), Qt.MouseButton.RightButton, Qt.MouseButton.RightButton))
        assert len(selector._regions) == 2

        selector.stop_selection()
        assert not selector.isVisible()
        assert not s1.isVisible()
        assert not s2.isVisible()
    finally:
        selector.stop_selection()
        selector.deleteLater()
        qapp.processEvents()


def test_live_selector_covers_all_physical_monitors_with_exact_hwnds(qapp):
    """Live Windows verification: every monitor gets its own exact physical HWND matching its DPR."""
    import ctypes
    import ctypes.wintypes as wt
    import sys
    import pytest
    from ui.region_grayscale_selector import RegionGrayscaleSelector, build_monitor_maps

    if sys.platform != "win32":
        pytest.skip("Windows-only")

    maps = build_monitor_maps()
    selector = RegionGrayscaleSelector(None)
    try:
        selector.start_selection()
        qapp.processEvents()

        surfaces = [selector, *selector._extra_surfaces]
        assert len(surfaces) == len(maps)

        u32 = ctypes.WinDLL("user32", use_last_error=True)

        class _RECT(ctypes.Structure):
            _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]

        u32.GetWindowRect.argtypes = (wt.HWND, ctypes.POINTER(_RECT))
        u32.GetWindowRect.restype = wt.BOOL

        for m, surf in zip(maps, surfaces):
            assert surf.geometry() == m.logical_geo
            if qapp.platformName().lower() == "windows":
                r = _RECT()
                assert u32.GetWindowRect(wt.HWND(int(surf.winId())), ctypes.byref(r))
                ml, mt, mr, mb = m.phys_rect
                assert abs(r.left - ml) <= 2, f"Monitor {m.index}: left {r.left} != {ml}"
                assert abs(r.top - mt) <= 2, f"Monitor {m.index}: top {r.top} != {mt}"
                assert abs(r.right - mr) <= 2, f"Monitor {m.index}: right {r.right} != {mr}"
                assert abs(r.bottom - mb) <= 2, f"Monitor {m.index}: bottom {r.bottom} != {mb}"
    finally:
        selector.stop_selection()
        selector.deleteLater()
        qapp.processEvents()




