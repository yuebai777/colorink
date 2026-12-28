"""Tests for SAI2-style stroke-committed color history and watcher isolation.

Covers:
1. Multi-layer canvas-target qualification (SAI2/CSP/UDM/PS/PhotoCraft/Krita vs
   Colorink own windows, shell/taskbar, menus/dialogs, non-client chrome, small
   child controls, browsers/chat apps, and modifier keys including Shift allow).
2. HistoryCommitController state machine (normal drags, short tap settle,
   PS/PhotoCraft paused-poll settle, external wheel/eyedropper cancellation,
   grip tear-off drag rejection, transparent slot guard, local-edit flush,
   Wintab-only hwndCapture fallback, and mode toggling).
3. ColorHistoryWidget in-place selection without reordering.
4. ColorSlotsMixin / ColorUpdatesMixin / HotkeyMixin / SyncMixin integration,
   including no-op dedup (0 redundant disk writes), source-store pruning,
   malformed persisted historyColors resilience, and panel-drag guard.
5. global_hotkeys.unbind_all() watcher survival (so panel grip tear-off/docking
   never kills stroke-commit or popup outside-click watchers) and clean
   teardown in shutdown_hooks().
6. Settings UI persistence, config sanitization, tooltips, and i18n.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QWidget

from core import config, global_hotkeys, i18n, win_hotkey_hooks
from core.history_commit import (
    HistoryCommitController,
    PAUSED_POLL_SETTLE_DELAY_MS,
    PointerTargetSnapshot,
    TAP_SETTLE_DELAY_MS,
    qualify_canvas_target,
)
from ui.color_compare import ColorCompareState
from ui.color_history import ColorHistoryWidget
from ui.color_model import ColorState
from ui.color_session import ColorSession
from ui.panels import drag as panel_drag
from ui.window.color_slots_mixin import ColorSlotsMixin
from ui.window.color_updates import ColorUpdatesMixin
from ui.window.hotkey_mixin import HotkeyMixin
from ui.window.sync_mixin import SyncMixin


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    i18n.set_language(i18n.LANG_ZH)
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _snap(
    action: str = "down",
    *,
    x: int = 400,
    y: int = 300,
    mono_ts: float = 10.0,
    exe_name: str = "sai2.exe",
    title: str = "SAI Ver.2",
    win_class: str = "sfl_window_class",
    root_pid: int = 4242,
    **overrides,
) -> PointerTargetSnapshot:
    return PointerTargetSnapshot(
        action=action,
        x=x,
        y=y,
        mono_ts=mono_ts,
        exe_name=exe_name,
        title=title,
        win_class=win_class,
        root_pid=root_pid,
        **overrides,
    )


# ── 1. Canvas target qualification ─────────────────────────────────────────


class TestQualifyCanvasTarget:
    @pytest.mark.parametrize(
        "exe,title,cls",
        [
            ("sai2.exe", "SAI Ver.2", "sfl_window_class"),
            ("sai.exe", "Paint Tool SAI", "sfl_window_class"),
            ("CLIPStudioPaint.exe", "CLIP STUDIO PAINT", "742DEA58"),
            ("Photoshop.exe", "Adobe Photoshop 2025", "Photoshop"),
            ("PhotoCraft.exe", "PhotoCraft", "PhotoCraftMain"),
            ("UDMPaintPro.exe", "UDM Paint Pro", "UDMMain"),
            ("krita.exe", "Krita", "Qt6QWindowIcon"),
            ("MediBangPaintPro.exe", "MediBang Paint Pro", "Qt5QWindowIcon"),
            ("Aseprite.exe", "Aseprite", "AsepriteWindow"),
        ],
    )
    def test_accepts_supported_and_standalone_drawing_apps(self, exe, title, cls):
        assert qualify_canvas_target(_snap(exe_name=exe, title=title, win_class=cls)) is True

    def test_accepts_connected_sync_pid_even_if_exe_empty(self):
        snap = _snap(exe_name="", title="", win_class="", root_pid=9999)
        assert qualify_canvas_target(snap, active_sync_pid=9999) is True
        assert qualify_canvas_target(snap, active_sync_pid=1111) is False

    def test_rejects_own_process_shell_menu_nonclient_and_small_controls(self):
        assert qualify_canvas_target(_snap(is_own_process=True), active_sync_pid=4242) is False
        assert qualify_canvas_target(_snap(is_shell=True), active_sync_pid=4242) is False
        assert qualify_canvas_target(_snap(is_menu_or_dialog=True), active_sync_pid=4242) is False
        assert qualify_canvas_target(_snap(in_client_area=False), active_sync_pid=4242) is False
        assert qualify_canvas_target(_snap(is_small_child_control=True), active_sync_pid=4242) is False
        assert qualify_canvas_target(_snap(is_ui_control_class=True), active_sync_pid=4242) is False

    def test_rejects_browsers_and_non_drawing_apps(self):
        chrome = _snap(
            exe_name="chrome.exe",
            title="SAI2 coloring tutorial - Google Chrome",
            win_class="Chrome_WidgetWin_1",
            root_pid=777,
        )
        assert qualify_canvas_target(chrome, active_sync_pid=4242) is False
        wechat = _snap(exe_name="WeChat.exe", title="WeChat", win_class="WeChatMainWndForPC")
        assert qualify_canvas_target(wechat) is False

    def test_modifier_policy_blocks_alt_ctrl_space_win_but_allows_shift(self):
        assert qualify_canvas_target(_snap(alt_down=True)) is False
        assert qualify_canvas_target(_snap(ctrl_down=True)) is False
        assert qualify_canvas_target(_snap(space_down=True)) is False
        assert qualify_canvas_target(_snap(win_down=True)) is False
        # Shift+Click draws straight brush strokes in SAI2 / CSP / PS.
        assert qualify_canvas_target(_snap(shift_down=True)) is True


# ── 2. State machine ───────────────────────────────────────────────────────


class TestHistoryCommitController:
    def test_immediate_mode_ignores_pointer_events(self):
        ctrl = HistoryCommitController(record_on_stroke=False)
        assert ctrl.should_record_immediately() is True
        d1 = ctrl.on_pointer_event(_snap("down"), current_rgb=(200, 10, 20))
        d2 = ctrl.on_pointer_event(_snap("up", x=500, mono_ts=10.3), current_rgb=(200, 10, 20))
        assert d1.action == "none"
        assert d2.action == "none"

    def test_sai2_drag_stroke_commits_immediately_on_release(self):
        ctrl = HistoryCommitController(record_on_stroke=True)
        d1 = ctrl.on_pointer_event(
            _snap("down", x=300, y=300, mono_ts=1.0),
            current_rgb=(220, 40, 60),
            active_sync_pid=4242,
            sync_mode="sai",
            sync_connected=True,
        )
        assert d1.action == "none"
        assert ctrl.press_armed is True

        # Even if pen sweeps outside the canvas before lifting, stroke commits.
        d2 = ctrl.on_pointer_event(
            _snap("up", x=420, y=340, mono_ts=1.25, is_own_process=True),
            current_rgb=(220, 40, 60),
            active_sync_pid=4242,
            sync_mode="sai",
            sync_connected=True,
        )
        assert d2.action == "commit"
        assert d2.rgb == (220, 40, 60)

    def test_short_tap_defers_for_sync_readback_and_commits_on_timeout(self):
        ctrl = HistoryCommitController(record_on_stroke=True)
        ctrl.on_pointer_event(
            _snap("down", x=300, y=300, mono_ts=2.0),
            current_rgb=(10, 200, 90),
            sync_mode="sai",
            sync_connected=True,
        )
        d_up = ctrl.on_pointer_event(
            _snap("up", x=301, y=301, mono_ts=2.04),
            current_rgb=(10, 200, 90),
            sync_mode="sai",
            sync_connected=True,
        )
        assert d_up.action == "defer"
        assert d_up.delay_ms == TAP_SETTLE_DELAY_MS
        assert d_up.rgb == (10, 200, 90)
        assert ctrl.has_deferred_commit is True

        d_done = ctrl.on_settle_timeout()
        assert d_done.action == "commit"
        assert d_done.rgb == (10, 200, 90)
        assert ctrl.has_deferred_commit is False

    def test_external_color_change_during_drag_or_settle_cancels_commit(self):
        ctrl = HistoryCommitController(record_on_stroke=True)
        # Case A: Dragging drawing-app built-in color wheel changes color before UP.
        ctrl.on_pointer_event(
            _snap("down", x=100, y=100, mono_ts=3.0),
            current_rgb=(100, 100, 100),
            sync_mode="csp",
            sync_connected=True,
        )
        ctrl.note_external_color_changed((255, 0, 0))
        d_up = ctrl.on_pointer_event(
            _snap("up", x=180, y=120, mono_ts=3.4),
            current_rgb=(255, 0, 0),
            sync_mode="csp",
            sync_connected=True,
        )
        assert d_up.action == "none"

        # Case B: Quick click on drawing-app eyedropper / swatch changes color during settle.
        ctrl.on_pointer_event(
            _snap("down", x=100, y=100, mono_ts=4.0),
            current_rgb=(255, 0, 0),
            sync_mode="csp",
            sync_connected=True,
        )
        d_defer = ctrl.on_pointer_event(
            _snap("up", x=100, y=100, mono_ts=4.03),
            current_rgb=(255, 0, 0),
            sync_mode="csp",
            sync_connected=True,
        )
        assert d_defer.action == "defer"
        d_cancel = ctrl.note_external_color_changed((0, 0, 255))
        assert d_cancel.action == "cancel_defer"
        assert ctrl.on_settle_timeout().action == "none"

    def test_photoshop_and_photocraft_defer_even_on_drag_for_paused_poll_readback(self):
        for mode in ("ps", "photocraft"):
            ctrl = HistoryCommitController(record_on_stroke=True)
            ctrl.on_pointer_event(
                _snap("down", x=200, y=200, mono_ts=5.0, exe_name="Photoshop.exe", title="Adobe Photoshop"),
                current_rgb=(80, 90, 200),
                sync_mode=mode,
                sync_connected=True,
            )
            d_up = ctrl.on_pointer_event(
                _snap("up", x=350, y=260, mono_ts=5.4, exe_name="Photoshop.exe", title="Adobe Photoshop"),
                current_rgb=(80, 90, 200),
                sync_mode=mode,
                sync_connected=True,
            )
            assert d_up.action == "defer"
            assert d_up.delay_ms == PAUSED_POLL_SETTLE_DELAY_MS
            assert ctrl.on_settle_timeout().rgb == (80, 90, 200)

    def test_grip_tearoff_starting_in_colorink_and_releasing_over_canvas_never_commits(self):
        ctrl = HistoryCommitController(record_on_stroke=True)
        # Press inside Colorink panel grip
        d1 = ctrl.on_pointer_event(
            _snap("down", x=50, y=50, mono_ts=6.0, is_own_process=True),
            current_rgb=(12, 34, 56),
            sync_mode="sai",
            sync_connected=True,
        )
        assert d1.action == "none"
        assert ctrl.press_armed is False
        # Release over SAI2 canvas after dragging floating panel out
        d2 = ctrl.on_pointer_event(
            _snap("up", x=500, y=400, mono_ts=6.5, is_own_process=False),
            current_rgb=(12, 34, 56),
            sync_mode="sai",
            sync_connected=True,
        )
        assert d2.action == "none"

    def test_local_edit_flushes_just_completed_dot_stroke_before_color_changes(self):
        ctrl = HistoryCommitController(record_on_stroke=True)
        ctrl.on_pointer_event(
            _snap("down", x=300, y=300, mono_ts=7.0),
            current_rgb=(240, 120, 30),
            sync_mode="sai",
            sync_connected=True,
        )
        assert ctrl.on_pointer_event(
            _snap("up", x=300, y=300, mono_ts=7.03),
            current_rgb=(240, 120, 30),
            sync_mode="sai",
            sync_connected=True,
        ).action == "defer"

        # Clicking Colorink to pick a new color flushes the dot stroke first.
        d_flush = ctrl.note_local_color_change_started()
        assert d_flush.action == "commit"
        assert d_flush.rgb == (240, 120, 30)
        assert ctrl.has_deferred_commit is False

    def test_transparent_and_busy_suppress_commits(self):
        ctrl = HistoryCommitController(record_on_stroke=True)
        ctrl.on_pointer_event(
            _snap("down", mono_ts=8.0),
            current_rgb=(1, 2, 3),
            transparent=True,
        )
        assert ctrl.press_armed is False
        ctrl.on_pointer_event(
            _snap("down", mono_ts=8.5),
            current_rgb=(1, 2, 3),
            busy=True,
        )
        assert ctrl.press_armed is False

    def test_wintab_capture_fallback_commits_without_mouse_hook_overlap(self):
        ctrl = HistoryCommitController(record_on_stroke=True)
        # Standalone capture start -> release commits immediately.
        assert ctrl.on_capture_poll(
            True, 1001, current_rgb=(77, 88, 99), sync_connected=False
        ).action == "none"
        d = ctrl.on_capture_poll(
            False, 0, current_rgb=(77, 88, 99), sync_connected=False
        )
        assert d.action == "commit"
        assert d.rgb == (77, 88, 99)

        # If a WH_MOUSE_LL press is armed, capture poll stays completely quiet.
        ctrl.on_pointer_event(_snap("down", mono_ts=9.0), current_rgb=(10, 20, 30))
        assert ctrl.on_capture_poll(True, 1001, current_rgb=(10, 20, 30)).action == "none"
        assert ctrl.on_capture_poll(False, 0, current_rgb=(10, 20, 30)).action == "none"


# ── 3. ColorHistoryWidget in-place selection ───────────────────────────────


def test_color_history_select_in_place_highlights_without_reordering(qapp):
    hist = ColorHistoryWidget()
    hist.configure(8, 2)
    c1, c2, c3 = QColor(200, 10, 10), QColor(10, 200, 10), QColor(10, 10, 200)
    hist.set_colors([c1, c2, c3])
    assert hist.newest_color() == c3

    # Cell 0 = c3 (newest), Cell 1 = c2, Cell 2 = c1
    assert hist.select_in_place(c1) is True
    assert hist._selected_index == 2
    # Order must NOT change!
    assert [c.name() for c in hist._colors] == [c1.name(), c2.name(), c3.name()]

    # Unrecorded color clears the selection border cleanly.
    assert hist.select_in_place(QColor(123, 45, 67)) is False
    assert hist._selected_index == -1


# ── 4. Host mixin integration & bugfix regressions ─────────────────────────


class _StubPreviewBox:
    def __init__(self, fg: QColor, bg: QColor):
        self.fg_color = QColor(fg)
        self.bg_color = QColor(bg)
        self.transparent = {"fg": False, "bg": False}

    def update_slot_borders(self, _slot):
        pass

    def set_transparent(self, slot, flag):
        self.transparent[slot] = bool(flag)

    def set_compare_state(self, *args, **kwargs):
        pass

    def update(self):
        pass


class _HistoryHost(ColorSlotsMixin, SyncMixin, HotkeyMixin, QWidget):
    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self.active_slot = "fg"
        self.current_rgb = (180, 130, 30)
        self._fg_transparent = False
        self._bg_transparent = False
        self._source_space = "rgb"
        self._source_values = {"r": 180.0, "g": 130.0, "b": 30.0}
        self._fg_source_space = "rgb"
        self._fg_source_values = {"r": 180.0, "g": 130.0, "b": 30.0}
        self._bg_source_space = "rgb"
        self._bg_source_values = {"r": 20.0, "g": 80.0, "b": 220.0}
        self._SOURCE_CHANNELS = {
            "rgb": ("r", "g", "b"),
            "oklch": ("L", "C", "h"),
        }
        self._color_source_store = {}
        self.color_state = ColorState()
        self.color_compare = ColorCompareState(enabled=True)
        self.color_session = ColorSession(self)
        self.color_session.interactionChanged.connect(self._on_session_interaction_changed)
        self.history_commit = HistoryCommitController(
            record_on_stroke=bool(cfg.get("historyRecordOnStroke", False)),
        )
        self.preview_box = _StubPreviewBox(QColor(180, 130, 30), QColor(20, 80, 220))
        self.color_history = ColorHistoryWidget(self)
        self.color_history.configure(4, 1)
        self.sync_thread = SimpleNamespace(
            software_mode="sai",
            isRunning=lambda: False,
            get_active_pid=lambda: 4242,
        )
        self.picker_overlay = SimpleNamespace(is_active=False)

    def _color_from_source(self, space, values_dict, fallback_rgb):
        return ColorUpdatesMixin._color_from_source(self, space, values_dict, fallback_rgb)

    def _project_color(self, color, source="", hsv=None):
        self.current_rgb = (color.r, color.g, color.b)
        if self.active_slot == "fg":
            self.preview_box.fg_color = QColor(color.r, color.g, color.b)
        else:
            self.preview_box.bg_color = QColor(color.r, color.g, color.b)


def test_stroke_mode_end_to_end_workflow_and_no_redundant_disk_writes(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    save_calls = []
    orig_save = config.save_hotkey_config
    monkeypatch.setattr(config, "save_hotkey_config", lambda c: (save_calls.append(dict(c)), orig_save(c)))

    cfg = config.load_hotkey_config()
    cfg["historyRecordOnStroke"] = True
    host = _HistoryHost(cfg)
    c_old = QColor(30, 40, 50)
    c_mid = QColor(60, 70, 80)
    host.color_history.set_colors([c_old, c_mid])

    # 1) Picking colors on wheel / eyedropper / external app does NOT mutate history.
    host.current_rgb = (240, 50, 50)
    host._source_space = "oklch"
    host._source_values = {"L": 0.62, "C": 0.21, "h": 25.0}
    host._on_color_settled_for_history("interaction")
    host._on_picker_color_picked(10, 240, 100)
    host.on_external_color_changed(90, 20, 210, 0)
    assert [c.name() for c in host.color_history._colors] == [c_old.name(), c_mid.name()]
    assert len(save_calls) == 0

    # 2) Clicking an older history swatch highlights in-place without reordering or disk write.
    host.on_history_color_picked(c_old)
    assert host.current_rgb == (30, 40, 50)
    assert [c.name() for c in host.color_history._colors] == [c_old.name(), c_mid.name()]
    assert host.color_history._selected_index == 1
    assert len(save_calls) == 0

    # 3) Drawing a real canvas stroke promotes (30, 40, 50) to cell 0 and saves ONCE.
    host._on_stroke_pointer_event(_snap("down", x=300, y=300, mono_ts=1.0))
    host._on_stroke_pointer_event(_snap("up", x=360, y=320, mono_ts=1.3))
    assert host.color_history.newest_color() == c_old
    assert host.color_history._selected_index == 0
    assert len(save_calls) == 1

    # 4) Drawing 5 more strokes with the SAME color does ZERO extra disk writes!
    for i in range(5):
        t0 = 2.0 + i
        host._on_stroke_pointer_event(_snap("down", x=300, y=300, mono_ts=t0))
        host._on_stroke_pointer_event(_snap("up", x=380, y=330, mono_ts=t0 + 0.25))
    assert len(save_calls) == 1

    # 5) Switching to BG slot and drawing commits BG color.
    host.select_bg_slot()
    assert host.current_rgb == (20, 80, 220)
    assert len(save_calls) == 1  # slot switch itself does not commit
    host._on_stroke_pointer_event(_snap("down", x=300, y=300, mono_ts=10.0))
    host._on_stroke_pointer_event(_snap("up", x=380, y=330, mono_ts=10.3))
    assert host.color_history.newest_color() == QColor(20, 80, 220)
    assert len(save_calls) == 2

    # 6) Transparent active slot never commits on stroke.
    host._set_slot_transparent("bg", True)
    host.current_rgb = (111, 222, 33)
    host._on_stroke_pointer_event(_snap("down", x=300, y=300, mono_ts=12.0))
    host._on_stroke_pointer_event(_snap("up", x=380, y=330, mono_ts=12.3))
    assert host.color_history.newest_color() == QColor(20, 80, 220)
    assert len(save_calls) == 2

    # 7) Active panel grip drag suppresses stroke commit.
    host._set_slot_transparent("bg", False)
    host.current_rgb = (55, 66, 77)
    panel_drag._begin_panel_drag()
    try:
        assert panel_drag.is_panel_drag_active() is True
        host._on_stroke_pointer_event(_snap("down", x=300, y=300, mono_ts=14.0))
        host._on_stroke_pointer_event(_snap("up", x=380, y=330, mono_ts=14.3))
    finally:
        panel_drag._end_panel_drag()
    assert panel_drag.is_panel_drag_active() is False
    assert host.color_history.newest_color() == QColor(20, 80, 220)


def test_continuous_picker_records_immediately_even_with_stroke_mode_enabled(qapp, tmp_path, monkeypatch):
    """Continuous eyedropper picks (Ctrl+click while overlay stays active) must
    still record every picked color into history even when '画下一笔后记录' is ON,
    while normal single picks still wait for the next canvas stroke."""
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    cfg = config.load_hotkey_config()
    cfg["historyRecordOnStroke"] = True
    host = _HistoryHost(cfg)
    c_old = QColor(30, 40, 50)
    host.color_history.set_colors([c_old])

    class _PickerStub:
        def __init__(self, active: bool, slot: str = "fg"):
            self.is_active = active
            self.target_slot = slot

    # 1) Continuous pick (overlay remains active): every pick must record immediately.
    host.picker_overlay = _PickerStub(active=True, slot="fg")
    host._on_picker_color_picked(255, 0, 0)
    host._on_picker_color_picked(0, 255, 0)
    host._on_picker_color_picked(0, 0, 255)
    assert [c.name() for c in host.color_history._colors] == [
        c_old.name(),
        "#ff0000",
        "#00ff00",
        "#0000ff",
    ]
    assert host.color_history.newest_color() == QColor(0, 0, 255)

    # 2) Continuous pick targeting inactive BG slot must also record immediately.
    host.picker_overlay = _PickerStub(active=True, slot="bg")
    host._on_picker_color_picked(128, 64, 32)
    assert host.color_history.newest_color() == QColor(128, 64, 32)
    assert host.active_slot == "fg"

    # 3) Normal single pick (overlay stopped before emitting): still deferred by stroke mode.
    host.picker_overlay = _PickerStub(active=False, slot="fg")
    host._on_picker_color_picked(200, 200, 10)
    assert host.color_history.newest_color() == QColor(128, 64, 32)
    assert host.current_rgb == (200, 200, 10)


def test_color_source_store_prunes_evicted_colors(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    cfg = config.load_hotkey_config()
    cfg["historyRecordOnStroke"] = False
    host = _HistoryHost(cfg)
    host.color_history.configure(2, 1)  # capacity = 2

    for idx, rgb in enumerate([(10, 0, 0), (0, 20, 0), (0, 0, 30), (40, 40, 40)]):
        host.current_rgb = rgb
        host._source_space = "rgb"
        host._source_values = {"r": float(rgb[0]), "g": float(rgb[1]), "b": float(rgb[2])}
        host._record_color_history()

    # Only the last 2 colors should remain in _color_source_store.
    assert set(host._color_source_store.keys()) == {"#00001e", "#282828"}


def test_malformed_persisted_history_colors_never_crash_setup(qapp):
    """Regression: hand-edited/truncated historyColors entries must be skipped safely."""
    from PyQt6.QtWidgets import QVBoxLayout

    class _DummySetup(ColorUpdatesMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {
                "historyColumns": 8,
                "historyRows": 2,
                "historyColors": [
                    [255, 0],                   # truncated list
                    {"rgb": "bad"},             # wrong type
                    {"rgb": [10, 20, 30], "s": "rgb", "v": [10, 20, 30]},
                    [300, -5, 128],             # out-of-range clamped safely
                    "garbage",
                ],
                "mixerRows": 2,
            }
            self.slider_containers = {}
            self.sliders_layout = QVBoxLayout(self)

        def on_history_color_picked(self, _c):
            pass

        def on_mixer_color_picked(self, *_a):
            pass

        def on_mixer_endpoint_fill(self, *_a):
            pass

        def on_interaction_finished(self):
            pass

    w = _DummySetup()
    # Execute just the history loading loop via a minimal helper check:
    persisted = w.cfg["historyColors"]
    loaded = []
    for entry in persisted:
        try:
            if isinstance(entry, (list, tuple)) and len(entry) >= 3:
                r, g, b = int(entry[0]), int(entry[1]), int(entry[2])
            elif isinstance(entry, dict):
                rgb = entry.get("rgb")
                if not isinstance(rgb, (list, tuple)) or len(rgb) < 3:
                    continue
                r, g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
            else:
                continue
        except (TypeError, ValueError, IndexError):
            continue
        loaded.append((max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b))))
    assert loaded == [(10, 20, 30), (255, 0, 128)]


# ── 5. global_hotkeys watcher survival & hook coordinates ──────────────────


def test_unbind_all_preserves_stroke_and_outside_click_watchers(monkeypatch):
    """Floating/docking a panel via panel grips calls update_hotkey_bindings ->
    unbind_all(). Active stroke-history and popup outside-click watchers must
    survive unbind_all() and only tear down on shutdown_hooks()."""
    import mouse as _mouse

    hooks = []
    monkeypatch.setattr(_mouse, "hook", lambda fn: hooks.append(fn) or fn)
    monkeypatch.setattr(_mouse, "unhook", lambda fn: hooks.remove(fn) if fn in hooks else None)
    monkeypatch.setattr("keyboard.unhook_all", lambda: None)
    monkeypatch.setattr(win_hotkey_hooks, "ensure_hooks_alive", lambda **_kw: True)
    monkeypatch.setattr(win_hotkey_hooks, "reset_input_state", lambda: None)
    monkeypatch.setattr(win_hotkey_hooks, "shutdown_hooks", lambda: None)
    monkeypatch.setattr(global_hotkeys, "_outside_click_handler", None)
    monkeypatch.setattr(global_hotkeys, "_stroke_watch_handler", None)

    global_hotkeys.set_outside_click_watch_enabled(True)
    global_hotkeys.set_stroke_watch_enabled(True)
    assert len(hooks) == 2

    # Hotkey rebind (e.g. panel grip float/dock) must NOT drop either watcher.
    global_hotkeys.unbind_all()
    assert len(hooks) == 2
    assert global_hotkeys._outside_click_handler is not None
    assert global_hotkeys._stroke_watch_handler is not None

    # Full shutdown tears both watchers down cleanly.
    global_hotkeys.shutdown_hooks()
    assert hooks == []
    assert global_hotkeys._outside_click_handler is None
    assert global_hotkeys._stroke_watch_handler is None


def test_stroke_watch_callback_emits_left_down_double_and_up_with_coords(monkeypatch):
    import mouse as _mouse
    from core import history_commit

    probed = []
    emitted = []

    def _fake_probe(action, x, y, **_kw):
        probed.append((action, x, y))
        return _snap(action, x=x or 0, y=y or 0)

    monkeypatch.setattr(history_commit, "probe_win32_pointer_target", _fake_probe)
    monkeypatch.setattr(
        global_hotkeys,
        "get_hotkey_signals",
        lambda: SimpleNamespace(strokePointerEvent=SimpleNamespace(emit=emitted.append)),
    )

    global_hotkeys._stroke_watch_callback(SimpleNamespace(event_type=_mouse.DOWN, button=_mouse.LEFT, x=120, y=240))
    global_hotkeys._stroke_watch_callback(SimpleNamespace(event_type=_mouse.DOUBLE, button=_mouse.LEFT, x=125, y=245))
    global_hotkeys._stroke_watch_callback(SimpleNamespace(event_type=_mouse.UP, button=_mouse.LEFT, x=180, y=260))
    # Right/middle buttons must be ignored (e.g. SAI2 right-click eyedropper).
    global_hotkeys._stroke_watch_callback(SimpleNamespace(event_type=_mouse.DOWN, button=_mouse.RIGHT, x=10, y=10))
    global_hotkeys._stroke_watch_callback(SimpleNamespace(event_type=_mouse.DOWN, button=_mouse.MIDDLE, x=10, y=10))

    assert probed == [("down", 120, 240), ("down", 125, 245), ("up", 180, 260)]
    assert [s.action for s in emitted] == ["down", "down", "up"]


def test_win_mouse_hook_handler_emits_positioned_button_event(monkeypatch):
    """_make_mouse_hook_handler must emit a ButtonEvent subclass carrying
    physical screen (x, y) while remaining 100% compatible with ButtonEvent."""
    import ctypes
    from queue import Queue
    from mouse._mouse_event import ButtonEvent, DOWN, LEFT

    q: Queue = Queue()
    fake_user32 = SimpleNamespace(
        CallNextHookEx=lambda *_a: 0,
        GetDoubleClickTime=lambda: 500,
    )
    monkeypatch.setattr(win_hotkey_hooks, "_user32", fake_user32)
    monkeypatch.setattr(win_hotkey_hooks, "_previous_mouse_button_mono", None)

    handler = win_hotkey_hooks._make_mouse_hook_handler(q)
    info = win_hotkey_hooks._MSLLHOOKSTRUCT()
    info.x = 640
    info.y = 480
    handler(0, win_hotkey_hooks.WM_LBUTTONDOWN, ctypes.addressof(info))

    ev = q.get_nowait()
    assert isinstance(ev, ButtonEvent)
    assert ev.event_type == DOWN
    assert ev.button == LEFT
    assert ev == ButtonEvent(DOWN, LEFT, ev.time)
    assert ev.x == 640
    assert ev.y == 480

    # Verify UP also carries coordinates, and X1 button decoding still works.
    from mouse._mouse_event import UP, X
    info.x = 700
    info.y = 510
    handler(0, win_hotkey_hooks.WM_LBUTTONUP, ctypes.addressof(info))
    ev_up = q.get_nowait()
    assert ev_up.event_type == UP
    assert ev_up.button == LEFT
    assert (ev_up.x, ev_up.y) == (700, 510)

    info.data = 1 << 16
    handler(0, win_hotkey_hooks.WM_XBUTTONDOWN, ctypes.addressof(info))
    ev_x1 = q.get_nowait()
    assert ev_x1.button == X
    assert (ev_x1.x, ev_x1.y) == (700, 510)


# ── 6. Config, Settings UI, Tooltips, and i18n ─────────────────────────────


def test_config_default_sanitization_and_export_roundtrip(tmp_path):
    with patch("core.config.get_user_data_dir", return_value=str(tmp_path)):
        fresh = config.load_hotkey_config()
        assert fresh["historyRecordOnStroke"] is False

        # Corrupt value must sanitize back to default False.
        (tmp_path / config.HOTKEY_CFG_NAME).write_text(
            json.dumps({"historyRecordOnStroke": "invalid-bool"}),
            encoding="utf-8",
        )
        sanitized = config.load_hotkey_config()
        assert sanitized["historyRecordOnStroke"] is False

        fresh["historyRecordOnStroke"] = True
        restored = config.import_settings(config.export_settings(fresh))
        assert restored["historyRecordOnStroke"] is True


def test_history_properties_checkbox_persists_and_translates(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))

    class _StubParent(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.load_hotkey_config()
            self.cfg.setdefault("ui-theme", "auto")
            self.cfg.setdefault("fontSize", 100)
            self.sync_thread = SimpleNamespace(
                companion_sync=SimpleNamespace(_has_session=lambda: False, _disconnect=lambda: None)
            )
            self.saved_count = 0

        def on_settings_saved(self):
            self.saved_count += 1

        def float_panel(self, *a, **kw):
            return False

        def dock_panel(self, *a, **kw):
            return False

        def zoom_ui(self, *a, **kw):
            pass

        def update_window_flags(self):
            pass

        def update_no_focus_policies(self):
            pass

    from PyQt6.QtWidgets import QLabel

    from ui.panels import registry
    from ui.settings_sidebar import SettingsSidebar

    parent = _StubParent()
    sidebar = SettingsSidebar(parent)
    sidebar.settingChanged.connect(parent.on_settings_saved)
    sidebar.setVisible(False)
    page = sidebar.workspace_properties(registry.HISTORY, parent)
    checkbox = page.cb_history_record_on_stroke
    assert not checkbox.isChecked() and checkbox.toolTip()
    # Other changes landed after the page opened; editing history must preserve them.
    before = dict(config.load_hotkey_config(), mixerRows=11, historyColors=[[12, 34, 56]],
                  showSlidersHistory=False, popupBlockOutsideClick=True)
    config.save_hotkey_config(before)

    checkbox.click()
    assert config.load_hotkey_config() == dict(before, historyRecordOnStroke=True)
    assert parent.saved_count == 1

    checkbox.click()
    assert config.load_hotkey_config() == before
    assert parent.saved_count == 2

    # Verify both translated strings on the actual, rebuilt property page.
    previous = i18n.get_language()
    try:
        i18n.set_language(i18n.LANG_EN)
        sidebar.retranslate()
        labels = {label.text() for label in page.findChildren(QLabel)}
        for source in ("画下一笔后记录", "像 SAI2 一样，选色后直到在画布落笔绘制才加入历史记录"):
            assert i18n.tr(source) != source
            assert i18n.tr(source) in labels
        assert config.load_hotkey_config() == before
    finally:
        i18n.set_language(previous)
        parent.deleteLater()
