"""TDD regression suite for multi-monitor sleep placement, pinning, and drag/reset hardening."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtWidgets import QApplication, QWidget

from core import config as core_config


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _FakeScreen:
    """Minimal QScreen stand-in for deterministic multi-monitor topology tests."""

    def __init__(self, name: str, geom: QRect, avail: QRect | None = None, dpr: float = 1.0):
        self._name = name
        self._geom = QRect(geom)
        self._avail = QRect(avail if avail is not None else geom)
        self._dpr = float(dpr)

    def name(self) -> str:
        return self._name

    def geometry(self) -> QRect:
        return QRect(self._geom)

    def availableGeometry(self) -> QRect:
        return QRect(self._avail)

    def devicePixelRatio(self) -> float:
        return self._dpr


class _FakeWindow:
    """Lightweight top-level window stand-in tracking moves and geometry."""

    def __init__(self, x: int, y: int, w: int = 320, h: int = 600):
        self._x = int(x)
        self._y = int(y)
        self._w = int(w)
        self._h = int(h)
        self.moves: list[tuple[int, int]] = []
        self.settles: list[bool] = []

    def x(self) -> int:
        return self._x

    def y(self) -> int:
        return self._y

    def width(self) -> int:
        return self._w

    def height(self) -> int:
        return self._h

    def pos(self) -> QPoint:
        return QPoint(self._x, self._y)

    def geometry(self) -> QRect:
        return QRect(self._x, self._y, self._w, self._h)

    def move(self, x_or_pt, y=None):
        if isinstance(x_or_pt, QPoint):
            nx, ny = int(x_or_pt.x()), int(x_or_pt.y())
        else:
            nx, ny = int(x_or_pt), int(y)
        self._x, self._y = nx, ny
        self.moves.append((nx, ny))

    def _schedule_settle(self, width_changed: bool = False):
        self.settles.append(bool(width_changed))


# ── 1. DisplayPlacementGuard core state machine ────────────────────────────


def test_secondary_monitor_sleep_and_wake_restores_window_and_preserves_anchor():
    from ui.window.display_guard import DisplayPlacementGuard

    s1 = _FakeScreen(r"\\.\DISPLAY1", QRect(0, 0, 1920, 1080), QRect(0, 0, 1920, 1040), dpr=1.5)
    s2 = _FakeScreen(r"\\.\DISPLAY2", QRect(1920, 0, 1920, 1080), QRect(1920, 0, 1920, 1040), dpr=1.0)
    live_screens = [s1, s2]

    main_win = _FakeWindow(2120, 180, 320, 600)
    guard = DisplayPlacementGuard(screens_fn=lambda: list(live_screens))
    guard.commit_window("__main__", main_win, reason="startup")

    # Monitor 2 sleeps (hot-unplug) and Windows relocates the window to primary.
    guard.on_suspend()
    live_screens[:] = [s1]
    main_win.move(40, 60)
    guard.on_topology_changed({"__main__": main_win})

    # Persisted coordinates MUST still reflect the pre-sleep secondary anchor.
    assert guard.is_displaced("__main__") is True
    assert guard.persisted_pos("__main__", main_win) == (2120, 180)

    # Monitor 2 wakes up with a slightly shifted vertical origin (y=40).
    s2_woke = _FakeScreen(r"\\.\DISPLAY2", QRect(1920, 40, 1920, 1080), QRect(1920, 40, 1920, 1040), dpr=1.0)
    live_screens[:] = [s1, s2_woke]
    restored = guard.restore_displaced_windows({"__main__": main_win})

    assert "__main__" in restored
    assert (main_win.x(), main_win.y()) == (2120, 220)
    assert guard.is_displaced("__main__") is False


def test_dpms_sleep_shift_with_same_screen_count_still_restores_pre_sleep_pos():
    from ui.window.display_guard import DisplayPlacementGuard

    s1 = _FakeScreen(r"\\.\DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen(r"\\.\DISPLAY2", QRect(1920, 0, 1920, 1080))
    live_screens = [s1, s2]

    main_win = _FakeWindow(2100, 200, 320, 600)
    guard = DisplayPlacementGuard(screens_fn=lambda: list(live_screens))
    guard.commit_window("__main__", main_win, reason="user_drag")

    # Display powers off -> Windows shoves window onto primary without dropping s2 permanently.
    guard.on_suspend({"__main__": main_win})
    main_win.move(0, 0)

    # Display powers back on -> guard sees OS drift since suspend snapshot and restores.
    guard.on_resume({"__main__": main_win})
    restored = guard.restore_displaced_windows({"__main__": main_win})

    assert "__main__" in restored
    assert (main_win.x(), main_win.y()) == (2100, 200)


def test_user_drag_after_real_unplug_prevents_teleport_on_replug():
    """2nd-order safety: explicit user drag on primary commits a new anchor."""
    from ui.window.display_guard import DisplayPlacementGuard

    s1 = _FakeScreen(r"\\.\DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen(r"\\.\DISPLAY2", QRect(1920, 0, 1920, 1080))
    live_screens = [s1, s2]

    main_win = _FakeWindow(2100, 200, 320, 600)
    guard = DisplayPlacementGuard(screens_fn=lambda: list(live_screens))
    guard.commit_window("__main__", main_win, reason="startup")

    # User unplugs pen display -> Windows moves window onto primary.
    live_screens[:] = [s1]
    main_win.move(50, 50)
    guard.on_topology_changed({"__main__": main_win})
    assert guard.is_displaced("__main__") is True

    # User intentionally drags the window to a comfortable spot on primary.
    main_win.move(420, 310)
    guard.commit_window("__main__", main_win, reason="user_drag")
    assert guard.is_displaced("__main__") is False

    # Hours later, user plugs pen display back in -> must NOT teleport away!
    live_screens[:] = [s1, s2]
    restored = guard.restore_displaced_windows({"__main__": main_win})
    assert restored == []
    assert (main_win.x(), main_win.y()) == (420, 310)


def test_restore_updates_popup_orig_pos_instead_of_yanking_active_popup():
    from ui.window.display_guard import DisplayPlacementGuard

    s1 = _FakeScreen(r"\\.\DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen(r"\\.\DISPLAY2", QRect(1920, 0, 1920, 1080))
    live_screens = [s1, s2]

    main_win = _FakeWindow(2150, 160, 320, 600)
    guard = DisplayPlacementGuard(screens_fn=lambda: list(live_screens))
    guard.commit_window("__main__", main_win, reason="startup")

    # Secondary disappears -> OS relocates -> user opens popup at cursor (500, 400).
    live_screens[:] = [s1]
    main_win.move(100, 100)
    guard.on_topology_changed({"__main__": main_win})
    active_popup = SimpleNamespace(window=main_win, orig_pos=QPoint(100, 100))
    main_win.move(500, 400)

    # Secondary returns while popup is active: update orig_pos, keep live popup under cursor!
    live_screens[:] = [s1, s2]
    restored = guard.restore_displaced_windows(
        {"__main__": main_win},
        popup_state=active_popup,
    )
    assert "__main__" in restored
    assert (main_win.x(), main_win.y()) == (500, 400)
    assert (active_popup.orig_pos.x(), active_popup.orig_pos.y()) == (2150, 160)


def test_restore_defers_while_user_is_actively_dragging():
    from ui.window.display_guard import DisplayPlacementGuard

    s1 = _FakeScreen(r"\\.\DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen(r"\\.\DISPLAY2", QRect(1920, 0, 1920, 1080))
    live_screens = [s1, s2]

    main_win = _FakeWindow(2150, 160, 320, 600)
    guard = DisplayPlacementGuard(screens_fn=lambda: list(live_screens))
    guard.commit_window("__main__", main_win, reason="startup")

    live_screens[:] = [s1]
    main_win.move(80, 80)
    guard.on_topology_changed({"__main__": main_win})

    live_screens[:] = [s1, s2]
    restored = guard.restore_displaced_windows(
        {"__main__": main_win},
        is_busy_fn=lambda: True,
    )
    assert restored == []
    assert guard.is_displaced("__main__") is True
    assert (main_win.x(), main_win.y()) == (80, 80)


def test_record_offscreen_anchor_preserves_saved_secondary_rect():
    """When restoring/floating while secondary is offline, keep saved rect as anchor."""
    from ui.window.display_guard import DisplayPlacementGuard

    s1 = _FakeScreen(r"\\.\DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen(r"\\.\DISPLAY2", QRect(1920, 0, 1920, 1080))
    live_screens = [s1]

    floater = _FakeWindow(50, 50, 260, 320)
    guard = DisplayPlacementGuard(screens_fn=lambda: list(live_screens))
    guard.record_offscreen_anchor("float:sliders_hsv", (2200, 240, 260, 320))

    assert guard.is_displaced("float:sliders_hsv") is True
    assert guard.persisted_pos("float:sliders_hsv", floater) == (2200, 240)

    # Secondary monitor comes back online -> floater restores to (2200, 240).
    live_screens[:] = [s1, s2]
    restored = guard.restore_displaced_windows({"float:sliders_hsv": floater})
    assert "float:sliders_hsv" in restored
    assert (floater.x(), floater.y()) == (2200, 240)


# ── 2. Workspace / Floating / Save Geometry integration ────────────────────


def test_apply_workspace_window_rect_locked_does_not_overwrite_with_os_relocated_pos(
    qapp, monkeypatch
):
    from ui.window.display_guard import DisplayPlacementGuard
    from ui.window.tray_mixin import TrayMixin
    from ui.window.workspace import WorkspaceMixin

    saved_cfgs = []
    monkeypatch.setattr(core_config, "save_window_config", lambda c: saved_cfgs.append(dict(c)))

    s1 = _FakeScreen(r"\\.\DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen(r"\\.\DISPLAY2", QRect(1920, 0, 1920, 1080))
    live_screens = [s1, s2]

    class _Host(WorkspaceMixin, TrayMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"lockWindowPosition": True, "lockWindowSize": True}
            self._user_logical_width = 320
            self._manual_height_override = False
            self._user_manual_height = None
            self._display_guard = DisplayPlacementGuard(screens_fn=lambda: list(live_screens))
            self.resize(320, 500)
            self.move(2120, 180)
            self._display_guard.commit_window("__main__", self, reason="startup")

        def update_geometries(self):
            pass

        def _sync_ringless_mode(self):
            pass

        def _adjust_content_height(self):
            pass

    host = _Host()
    try:
        # Secondary sleeps -> OS moves host to primary (60, 80).
        live_screens[:] = [s1]
        host.move(60, 80)
        host._display_guard.on_topology_changed({"__main__": host})

        # Workspace apply runs while lockWindowPosition=True.
        host._apply_workspace_window_rect([2120, 180, 320, 500])

        assert saved_cfgs, "save_window_geometry should still persist"
        assert (saved_cfgs[-1]["x"], saved_cfgs[-1]["y"]) == (2120, 180)
    finally:
        host.close()


def test_floating_save_preserves_displaced_anchor_instead_of_50_50(qapp, monkeypatch):
    from ui.panels import store
    from ui.window.display_guard import DisplayPlacementGuard
    from ui.window.floating_mixin import FloatingPanelsMixin

    saved_hotkey_cfgs = []
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda c: saved_hotkey_cfgs.append(dict(c)))

    s1 = _FakeScreen(r"\\.\DISPLAY1", QRect(0, 0, 1920, 1080))
    live_screens = [s1]

    class _FakeFloating:
        panel_id = "sliders.hsv"
        panel_ids = ("sliders.hsv",)
        _user_resized = False

        def always_on_top(self):
            return True

        def geometry_record(self):
            return (50, 50, 260, 300)

        def x(self):
            return 50

        def y(self):
            return 50

    floater = _FakeFloating()

    class _Host(FloatingPanelsMixin):
        def __init__(self):
            self.cfg = {}
            self._display_guard = DisplayPlacementGuard(screens_fn=lambda: list(live_screens))
            self._display_guard.record_offscreen_anchor("float:sliders.hsv", (2240, 280, 260, 300))
            self._floats = {"sliders.hsv": floater}

        def floating_windows(self):
            return dict(self._floats)

    host = _Host()
    host._save_floating_state()
    loaded = store.load_floating_from(host.cfg)
    assert loaded["sliders.hsv"].rect == (2240, 280, 260, 300)


# ── 3. TitleBar 64-bit SendMessageW, lockWindowPosition, and Reset Barrier ─


def test_title_bar_start_native_drag_uses_64bit_hwnd_and_clears_flag_on_error(qapp, monkeypatch):
    from ui.widgets.title_bar import TitleBar

    calls = []

    def _fake_send(hwnd, msg, wparam, lparam):
        calls.append((hwnd, msg, wparam, lparam))
        raise OSError("simulated SC_MOVE failure")

    parent = QWidget()
    parent.cfg = {"lockWindowPosition": False}
    parent._in_native_move = False
    parent.winId = lambda: 0x1_0000_1234  # > 32-bit signed int!
    parent.move(120, 140)
    bar = TitleBar(parent)

    monkeypatch.setattr("ui.widgets.title_bar._native_start_move", _fake_send)
    try:
        ok = bar.start_native_drag()
        assert ok is False
        assert parent._in_native_move is False
        assert calls == [(0x1_0000_1234, 0x0112, 0xF012, 0)]
    finally:
        parent.close()


def test_title_bar_start_native_drag_respects_lock_window_position(qapp, monkeypatch):
    from ui.widgets.title_bar import TitleBar

    called = []
    monkeypatch.setattr(
        "ui.widgets.title_bar._native_start_move",
        lambda *a: called.append(a),
    )
    parent = QWidget()
    parent.cfg = {"lockWindowPosition": True}
    parent._in_native_move = False
    bar = TitleBar(parent)
    try:
        assert bar.start_native_drag() is False
        assert called == []
        assert parent._in_native_move is False
    finally:
        parent.close()


def test_title_bar_start_native_drag_respects_popup_home_pos(qapp, monkeypatch):
    from ui.widgets.title_bar import TitleBar

    saved = []
    monkeypatch.setattr(core_config, "load_window_config", lambda: {"x": 10, "y": 20, "width": 320, "height": 500})
    monkeypatch.setattr(core_config, "save_window_config", lambda cfg: saved.append(dict(cfg)))
    monkeypatch.setattr("ui.widgets.title_bar._native_start_move", lambda *a: 0)

    parent = QWidget()
    parent.cfg = {"lockWindowPosition": False}
    parent._in_native_move = False
    parent.move(700, 500)
    parent._popup_home_pos_for = lambda w: QPoint(2100, 180)
    bar = TitleBar(parent)
    try:
        assert bar.start_native_drag() is True
        assert parent._in_native_move is False
        assert saved and (saved[-1]["x"], saved[-1]["y"]) == (2100, 180)
    finally:
        parent.close()


def test_reset_transient_interactions_clears_all_stuck_drag_resize_and_shield_states(qapp):
    from ui.panels.drag import PanelTitleBar, _begin_panel_drag, is_panel_drag_active
    from ui.panels.floating import FloatingPanelWindow
    from ui.window.hotkey_mixin import HotkeyMixin

    class _Host(HotkeyMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._in_native_move = True
            self.resizing = True
            self.resize_dir = "right"
            self.resize_start_pos = QPoint(10, 10)
            self.resize_start_geometry = QRect(0, 0, 300, 500)
            self.title_bar = SimpleNamespace(drag_position=QPoint(5, 5))
            self.dismissed_args = []
            self.picker_stopped = False
            self.picker_overlay = SimpleNamespace(
                is_active=True,
                stop=lambda: setattr(self, "picker_stopped", True),
            )
            self._floater = FloatingPanelWindow("sliders_hsv", "HSV", self)
            self._floater.begin_resize("bottom", QPoint(100, 100))
            self._floater.title_bar._press = QPoint(12, 12)
            self._floater.title_bar._window_offset = QPoint(12, 12)
            self._floater.title_bar._window_move_tracked = True
            _begin_panel_drag()

        def floating_windows(self):
            return {"sliders_hsv": self._floater}

        def dismiss_active_popup(self, *, restore_pos=True, force_dispose_shield=False):
            self.dismissed_args.append((restore_pos, force_dispose_shield))

    host = _Host()
    try:
        assert is_panel_drag_active() is True
        host._reset_transient_interactions(reason="suspend", dismiss_popups=True, stop_picker=True)
        assert host._in_native_move is False
        assert host.resizing is False
        assert host.resize_dir is None
        assert host.title_bar.drag_position is None
        assert host._floater._resize_edge == ""
        assert host._floater.title_bar._press is None
        assert host._floater.title_bar._window_move_tracked is False
        assert is_panel_drag_active() is False
        assert host.dismissed_args == [(True, True)]
        assert host.picker_stopped is True
    finally:
        host._floater.close()
        host.close()


def test_foreground_mixin_skips_tick_during_native_move_and_force_disposes_shield_on_hide(
    qapp, monkeypatch
):
    from ui.window.foreground_mixin import ForegroundMixin

    class _Host(ForegroundMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"onlyShowInCsp": True}
            self._in_native_move = True
            self.auto_hidden = False
            self.dismissed = []

        def dismiss_active_popup(self, *, restore_pos=True, force_dispose_shield=False):
            self.dismissed.append((restore_pos, force_dispose_shield))

        def set_floating_foreground_visible(self, visible):
            pass

    host = _Host()
    fake_win32gui = SimpleNamespace(
        GetForegroundWindow=lambda: 0,
        GetWindowText=lambda _h: "",
        GetClassName=lambda _h: "",
    )
    fake_win32proc = SimpleNamespace(GetWindowThreadProcessId=lambda _h: (0, 0))
    monkeypatch.setattr("ui.window.foreground_mixin._win32_modules", lambda: (fake_win32gui, fake_win32proc))

    try:
        host.show()
        # While in native move, foreground tracker must not hide the window.
        host.check_foreground_window()
        assert host.isVisible() is True
        assert host.dismissed == []

        # Once native move ends, auto-hide must force-dispose popup shield!
        host._in_native_move = False
        host.check_foreground_window()
        assert host.dismissed == [(True, True)]
    finally:
        host.close()


def test_main_window_native_event_handles_displaychange_capturechanged_and_zero_dpi(qapp):
    from ui.main_window import MainWindow

    events = []

    class _Stub(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"noFocusMode": False}
            self._in_native_move = True
            self._dpi_transition = False

        def _dpi_logical_size(self):
            return (320, 600)

        def _schedule_settle(self, width_changed=False):
            events.append(("settle", width_changed))

        def _on_display_topology_changed(self, reason=""):
            events.append(("display", reason))

        def _reset_transient_interactions(self, **kwargs):
            events.append(("reset", kwargs.get("reason")))
            self._in_native_move = False

    stub = _Stub()
    try:
        if sys.platform == "win32":
            msg = ctypes.wintypes.MSG()
            # WM_DISPLAYCHANGE
            msg.message = 0x007E
            MainWindow.nativeEvent(stub, b"windows_generic_MSG", ctypes.addressof(msg))
            assert ("display", "wm_displaychange") in events

            # WM_CAPTURECHANGED clears stuck native move
            stub._in_native_move = True
            msg.message = 0x0215
            MainWindow.nativeEvent(stub, b"windows_generic_MSG", ctypes.addressof(msg))
            assert stub._in_native_move is False

            # WM_DPICHANGED with corrupted wParam=0 must not collapse rect to 0x0
            rect = ctypes.wintypes.RECT(100, 100, 420, 700)
            msg.message = 0x02E0
            msg.wParam = 0
            msg.lParam = ctypes.addressof(rect)
            MainWindow.nativeEvent(stub, b"windows_generic_MSG", ctypes.addressof(msg))
            assert rect.right - rect.left >= 160
            assert rect.bottom - rect.top >= 300
    finally:
        stub.close()


def test_recover_lost_release_clears_stuck_resizing_when_mouse_button_up(qapp, monkeypatch):
    from ui.window.layout import LayoutMixin

    class _Host(LayoutMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.resizing = True
            self.resize_dir = "bottom"
            self.resize_start_pos = QPoint(10, 10)
            self.resize_start_geometry = QRect(0, 0, 300, 500)

    monkeypatch.setitem(
        sys.modules,
        "win32api",
        SimpleNamespace(GetKeyState=lambda _vk: 0),
    )
    monkeypatch.setitem(
        sys.modules,
        "win32con",
        SimpleNamespace(VK_LBUTTON=1),
    )
    host = _Host()
    try:
        host._recover_lost_release()
        assert host.resizing is False
        assert host.resize_dir is None
    finally:
        host.close()


def test_tray_companion_action_offers_quiet_reconnect_when_disconnected(qapp):
    from PyQt6.QtGui import QAction
    from ui.window.tray_mixin import TrayMixin

    opened = []

    class _Host(TrayMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"syncSoftware": "auto", "companionAutoPrompt": False}
            self.tray_companion_action = QAction("", self)
            self.sync_thread = SimpleNamespace(
                software_mode="companion",
                companion_sync=SimpleNamespace(
                    _connected=False,
                    has_session=lambda: True,
                ),
            )

        def _setup_companion_connection(self, reconnect_mode=False, auto_prompt=False):
            opened.append((reconnect_mode, auto_prompt))

    host = _Host()
    try:
        host._refresh_tray_companion_action()
        assert host.tray_companion_action.isVisible() is True
        host._on_tray_companion_connect()
        assert opened == [(True, False)]

        # When connected, the tray shortcut hides automatically.
        host.sync_thread.companion_sync._connected = True
        host._refresh_tray_companion_action()
        assert host.tray_companion_action.isVisible() is False
    finally:
        host.close()


def test_suspend_barrier_coordinates_display_guard_renderer_hotkey_capture_and_shield(
    qapp, monkeypatch
):
    """End-to-end cross-workstream check for _on_system_suspend_or_lock()."""
    from ui import hotkey_button, picker_renderer
    from ui.window.display_guard import DisplayPlacementGuard
    from ui.window.hotkey_mixin import HotkeyMixin
    from ui.window.popup_mixin import MAIN_POPUP_TARGET, PopupPanelMixin

    s1 = _FakeScreen(r"\\.\DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen(r"\\.\DISPLAY2", QRect(1920, 0, 1920, 1080))
    live_screens = [s1, s2]

    suspended_renderer = []
    monkeypatch.setattr(picker_renderer.renderer, "suspend", lambda: suspended_renderer.append(True))
    monkeypatch.setattr("core.global_hotkeys.reset_input_state", lambda: None)
    monkeypatch.setattr("core.global_hotkeys.set_outside_click_watch_enabled", lambda _v: None)

    class _Host(HotkeyMixin, PopupPanelMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"popupBlockOutsideClick": True}
            self._in_native_move = True
            self.resizing = True
            self.resize_dir = "right"
            self.resize_start_pos = QPoint(0, 0)
            self.resize_start_geometry = QRect(0, 0, 300, 500)
            self._display_guard = DisplayPlacementGuard(screens_fn=lambda: list(live_screens))
            self.resize(300, 500)
            self.move(2120, 180)
            self._display_guard.commit_window("__main__", self, reason="startup")

    host = _Host()
    btn = hotkey_button.HotkeyButton("pickKey", "ctrl+k")
    monkeypatch.setattr(btn, "grabMouse", lambda: None)
    monkeypatch.setattr(btn, "grabKeyboard", lambda: None)
    monkeypatch.setattr(btn, "releaseMouse", lambda: None)
    monkeypatch.setattr(btn, "releaseKeyboard", lambda: None)
    try:
        host.show()
        btn.show()
        btn._start_capture()
        assert hotkey_button.capture_active() is True

        # Open an active popup with click-shield before suspend.
        assert host.toggle_popup_target(MAIN_POPUP_TARGET, QPoint(400, 300)) is True
        shield = host._active_popup.shield
        assert shield is not None

        # Trigger OS suspend/lock barrier.
        host._on_system_suspend_or_lock()

        assert suspended_renderer == [True]
        assert hotkey_button.capture_active() is False
        assert host._in_native_move is False
        assert host.resizing is False
        assert host._active_popup is None
        assert shield._disposed is True
        # Anchor preserved the pre-popup secondary monitor home coordinate, not the popup cursor pos!
        anchor = host._display_guard.anchor("__main__")
        assert anchor is not None
        assert (anchor.abs_x, anchor.abs_y) == (2120, 180)
    finally:
        btn.close()
        host.close()
