"""Tests for SyncMixin external color / active-slot handling.

These cover the regressions where an off-slot external color change did not
update that slot's source tracking, and an external active-slot change only
updated the wheel instead of the whole UI state.
"""

import os

import pytest
from PyQt6.QtGui import QColor

from ui.color_model import Color
from ui.window.sync_mixin import SyncMixin


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _FakePreview:
    def __init__(self):
        self.fg_color = QColor(255, 0, 0)
        self.bg_color = QColor(0, 0, 255)
        self.active_slot = "fg"

    def set_transparent(self, slot, transparent):
        setattr(self, f"{slot}_transparent", transparent)

    def update_slot_borders(self, slot):
        self.active_slot = slot


class _FakeSync:
    def __init__(self):
        self.active_slot = "fg"
        self._fg_transparent = False
        self._bg_transparent = False
        self._source_space = "rgb"
        self._source_values = {"r": 255.0, "g": 0.0, "b": 0.0}
        self._fg_source_space = "rgb"
        self._fg_source_values = {"r": 255.0, "g": 0.0, "b": 0.0}
        self._bg_source_space = "hsv"
        self._bg_source_values = {"h": 240.0, "s": 100.0, "v": 100.0}
        self.preview_box = _FakePreview()
        self.projected = None

    def _color_from_source(self, space, values, fallback_rgb):
        channels = {
            "rgb": ("r", "g", "b"),
            "hsv": ("h", "s", "v"),
        }.get(space)
        if channels and values:
            return Color.from_space(
                space, tuple(float(values[ch]) for ch in channels)
            )
        return Color.from_rgb(*fallback_rgb)

    def _project_color(self, color, source=""):
        self.projected = (color, source)


def test_external_off_slot_color_change_updates_source_tracking(qapp):
    sync = _FakeSync()

    # The fixture starts at (0, 0, 255). Even a one-step change must win.
    SyncMixin.on_external_color_changed(sync, 0, 0, 254, 1)

    assert sync.preview_box.bg_color.getRgb()[:3] == (0, 0, 254)
    assert sync._bg_source_space == "rgb"
    assert sync._bg_source_values == {"r": 0.0, "g": 0.0, "b": 254.0}
    # The active slot / wheel state must be left untouched.
    assert sync.active_slot == "fg"
    assert sync.projected is None


def test_external_active_slot_change_projects_full_state(qapp):
    sync = _FakeSync()

    SyncMixin.on_external_active_slot_changed(sync, 1)

    assert sync.active_slot == "bg"
    assert sync.preview_box.active_slot == "bg"
    assert sync.projected is not None
    color, source = sync.projected
    assert source == "slot_change"
    assert color.rgb == (0, 0, 255)


class _FakeSyncThread:
    def __init__(self):
        self.software_mode = "sai"
        self.writes = []

    def isRunning(self):
        return True

    def write_color(self, *args, **kwargs):
        self.writes.append((args, kwargs))


class _ProjectingFakeSync(_FakeSync):
    """Fake whose _project_color exercises the real push path."""

    def __init__(self):
        super().__init__()
        self.sync_thread = _FakeSyncThread()
        self.compare_calls = []
        self._suppress_external_slot_push = False

    def _project_color(self, color, source=""):
        self.projected = (color, source)
        SyncMixin._push_color_to_sync(
            self, *color.rgb, source=source, hsv=None)

    def _sync_preview_compare(self, *, animate=True):
        self.compare_calls.append(animate)


def test_external_slot_change_does_not_echo_a_write(qapp):
    sync = _ProjectingFakeSync()

    SyncMixin.on_external_active_slot_changed(sync, 1)

    assert sync.projected is not None
    assert sync.projected[1] == "slot_change"
    assert sync.sync_thread.writes == []
    assert sync.compare_calls == [False]
    # The suppression flag must always be restored.
    assert sync._suppress_external_slot_push is False


def test_suppressed_external_push_returns_early(qapp):
    sync = _ProjectingFakeSync()
    sync._suppress_external_slot_push = True
    try:
        SyncMixin._push_color_to_sync(
            sync, 1, 2, 3, source="slot_change", hsv=None)
    finally:
        sync._suppress_external_slot_push = False
    assert sync.sync_thread.writes == []


@pytest.mark.parametrize("mode", ["auto", "ps"])
def test_ps_bridge_warning_tracks_active_target_and_clears_on_recovery(qapp, mode):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QLabel, QPushButton, QWidget
    from ui.settings.settings_helpers import SettingsHelpersMixin
    from ui.settings.sync_panel import SyncPanelMixin

    class Panel(SyncPanelMixin, SettingsHelpersMixin):
        pass

    state = dict(backend="script-bridge", pid=42, connected=False, bridgeAlive=False)
    worker = SimpleNamespace(software_mode="ps", ps_sync=SimpleNamespace(status_lite=state.copy))
    panel = Panel()
    panel.cfg = {"syncSoftware": mode}
    # The sidebar can reopen just before the next worker status signal.
    panel._parent = SimpleNamespace(sync_thread=worker, _sync_status=("ps", True),
                                    _sync_error=("ps", "waiting", False))
    panel.combo_software = SimpleNamespace(currentData=lambda: mode)
    panel.lbl_sync_status = QLabel()
    panel.row_ps_bridge_widget = QWidget()
    panel.lbl_ps_bridge_status = QLabel()
    panel.btn_ps_bridge_restart = QPushButton()
    panel._refresh_sync_status()
    assert panel.lbl_sync_status.objectName() != "StatusSuccess"
    assert not panel.row_ps_bridge_widget.isHidden()
    assert panel.lbl_ps_bridge_status.objectName() == "StatusWarning"

    state.update(connected=True, bridgeAlive=True)
    panel._parent._sync_status = ("ps", True)
    panel._parent._sync_error = None
    panel._refresh_sync_status()
    assert panel.lbl_sync_status.objectName() == "StatusSuccess"
    assert not panel.lbl_sync_status.toolTip()
    assert panel.row_ps_bridge_widget.isHidden() or panel.lbl_ps_bridge_status.objectName() == "StatusSuccess"

    if mode == "auto":
        state.update(connected=False, bridgeAlive=False)
        worker.software_mode = "sai"
        panel._parent._sync_status = ("sai", True)
        panel._refresh_sync_status()
        assert panel.row_ps_bridge_widget.isHidden()


def test_switch_sync_software_mode_pushes_initial_palette(qapp):
    class FakeSyncThread:
        def __init__(self):
            self.software_mode = "csp"
            self.last_switch = None
        def set_software_mode(self, mode, initial_palette=None):
            self.software_mode = mode
            self.last_switch = (mode, initial_palette)

    sync = _FakeSync()
    sync.sync_thread = FakeSyncThread()
    sync.current_rgb = (255, 128, 64)
    sync._resolve_sync_source = lambda mode: ("rgb", {"r": 255.0, "g": 128.0, "b": 64.0})

    SyncMixin.switch_sync_software_mode(sync, "ps")

    assert sync.sync_thread.software_mode == "ps"
    mode, pal = sync.sync_thread.last_switch
    assert mode == "ps"
    assert pal is not None
    assert pal["active_slot"] == 0
    assert pal[0]["rgb"] == (255, 0, 0)
    assert pal[1]["rgb"] == (0, 0, 255)


def test_maybe_prompt_companion_connection_prompts_when_unconnected(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    class FakeCompanion:
        _connected = False
        def has_session(self): return False

    class FakeSyncThread:
        companion_sync = FakeCompanion()

    scheduled = []
    class FakeWindow(SyncMixin):
        def __init__(self):
            self.sync_thread = FakeSyncThread()
            self._csp_companion_prompted = False
        def _setup_companion_connection(self):
            scheduled.append(True)

    win = FakeWindow()
    # Mock QTimer.singleShot to call immediately for verification
    from PyQt6.QtCore import QTimer
    monkeypatch.setattr(QTimer, "singleShot", lambda ms, fn: fn())

    win.maybe_prompt_companion_connection()
    assert win._csp_companion_prompted is True
    assert scheduled == [True]

    # Calling a second time should not re-prompt
    win.maybe_prompt_companion_connection()
    assert scheduled == [True]


def test_maybe_prompt_companion_connection_skips_when_session_exists(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    class FakeCompanion:
        _connected = False
        def has_session(self): return True

    class FakeSyncThread:
        companion_sync = FakeCompanion()

    scheduled = []
    class FakeWindow(SyncMixin):
        def __init__(self):
            self.sync_thread = FakeSyncThread()
            self._csp_companion_prompted = False
        def _setup_companion_connection(self):
            scheduled.append(True)

    win = FakeWindow()
    win.maybe_prompt_companion_connection()
    assert win._csp_companion_prompted is False
    assert scheduled == []


def test_external_transparent_clear_on_off_slot_does_not_hijack_active_slot(qapp):
    """Clearing a lingering transparent badge on an inactive slot must NOT
    switch active_slot away from the newly active slot."""
    sync = _FakeSync()
    sync.active_slot = "bg"
    sync._fg_transparent = True
    sync.sync_thread = type("_T", (), {"software_mode": "sai"})()
    selected = []
    sync.select_fg_slot = lambda: selected.append("fg")
    sync.select_bg_slot = lambda: selected.append("bg")

    SyncMixin.on_external_transparent_changed(sync, 0, False)

    assert sync._fg_transparent is False
    assert sync.preview_box.fg_transparent is False
    assert sync.active_slot == "bg"
    assert selected == []


def test_external_sai2_native_vhsv_preserves_dead_zone_coordinates(qapp):
    """SAI2 native V-HSV coords survive clipped dead-zone RGB (41, 0, 0)."""
    from ui.color_model import ColorState

    class _NativeSyncThread(_FakeSyncThread):
        def __init__(self):
            super().__init__()
            self.native = None

        def get_external_picker_source(self, color_index, rgb):
            if self.native and self.native[0] == color_index and self.native[1] == rgb:
                return self.native[2]
            return None

    sync = _FakeSync()
    sync.color_state = ColorState()
    sync.sync_thread = _NativeSyncThread()
    sync._color_source_dict = lambda c: dict(zip(("h", "s", "v"), c.vhsv)) if c.source_space == "vhsv" else None
    sync._record_color_history = lambda: None
    projected = []

    def _capture(color, source="", hsv=None):
        sync.color_state.apply(color)
        projected.append((color, source))

    sync._project_color = _capture

    # First clipped dead-zone read: RGB (41, 0, 0) but native V-HSV (339, 90, 16).
    sync.sync_thread.native = (0, (41, 0, 0), ("vhsv", (339.0, 90.0, 16.0)))
    SyncMixin.on_external_color_changed(sync, 41, 0, 0, 0)
    assert len(projected) == 1
    c1, src1 = projected[0]
    assert src1 == "sync"
    assert c1.source_space == "vhsv"
    assert c1.vhsv == pytest.approx((339.0, 90.0, 16.0))
    assert sync._source_space == "vhsv"

    # Exact duplicate re-poll is skipped.
    SyncMixin.on_external_color_changed(sync, 41, 0, 0, 0)
    assert len(projected) == 1

    # Dead-zone move at the exact same RGB (41, 0, 0) still updates the wheel.
    sync.sync_thread.native = (0, (41, 0, 0), ("vhsv", (355.0, 60.0, 16.0)))
    SyncMixin.on_external_color_changed(sync, 41, 0, 0, 0)
    assert len(projected) == 2
    c2, _ = projected[1]
    assert c2.source_space == "vhsv"
    assert c2.vhsv == pytest.approx((355.0, 60.0, 16.0))


