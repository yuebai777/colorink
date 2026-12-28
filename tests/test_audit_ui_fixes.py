"""TDD regression tests for Workstream 1: UI, panels, floating windows & WIP fixes."""

from __future__ import annotations

import gc
import threading
import time
import weakref
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QMouseEvent, QPointingDevice, QTabletEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core import config, global_hotkeys, i18n
from ui.window.display_guard import DisplayPlacementGuard, MAIN_WINDOW_KEY, floating_window_key


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture(autouse=True)
def _restore_language(qapp):
    prev = i18n.get_language()
    yield
    if i18n.get_language() != prev:
        i18n.set_language(prev)
    qapp.processEvents()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


class _FakeScreen:
    def __init__(self, name: str, geom: QRect, avail: QRect | None = None):
        self._name = name
        self._geom = QRect(geom)
        self._avail = QRect(avail if avail is not None else geom)

    def name(self) -> str:
        return self._name

    def geometry(self) -> QRect:
        return QRect(self._geom)

    def availableGeometry(self) -> QRect:
        return QRect(self._avail)


# ─────────────────────────────────────────────────────────────────────────────
# 1. TrayMixin: single companion action, QAction parent leak, unified helper,
#    and save_window_geometry None guards
# ─────────────────────────────────────────────────────────────────────────────


def test_tray_menu_has_single_companion_action_and_all_actions_parented_to_menu(qapp):
    from PyQt6.QtGui import QAction
    from ui.window.tray_mixin import TrayMixin

    class _TrayHost(TrayMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {
                "showTitleBar": True,
                "showWindowBorder": True,
                "syncSoftware": "auto",
            }
            self.tray_icon = SimpleNamespace(setContextMenu=lambda _m: None)

        def toggle_visibility(self):
            pass

        def set_title_bar_visible(self, _v):
            pass

        def set_window_border_visible(self, _v):
            pass

        def toggle_inspection_quick_picker(self):
            pass

        def toggle_region_grayscale(self):
            pass

        def start_select_grayscale_region(self):
            pass

        def reset_grayscale_region_to_maximized(self):
            pass

        def open_palette_extractor(self):
            pass

        def open_workspace(self):
            pass

        def toggle_settings_sidebar(self):
            pass

        def _finish_quit(self):
            pass

        def close_application(self):
            pass

    host = _TrayHost()
    try:
        host._build_tray_menu()
        menu = host.tray_menu
        actions = menu.actions()

        # Exactly one CSP Companion action in the menu (no duplicate entry).
        companion_actions = [a for a in actions if "CSP" in a.text()]
        assert len(companion_actions) == 1, [a.text() for a in companion_actions]
        assert companion_actions[0] is host.tray_companion_action

        # Every action in tray_menu must be parented to tray_menu (not host).
        non_menu_parented = [
            (a.text(), a.parent())
            for a in actions
            if a.parent() is not menu
        ]
        assert non_menu_parented == [], f"Leaked QAction parents: {non_menu_parented}"

        # Rebuilding the tray menu on retranslate() must destroy old QActions.
        old_actions = list(actions)
        host.retranslate()
        qapp.processEvents()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()

        leaked_host_actions = host.findChildren(QAction, options=Qt.FindChildOption.FindDirectChildrenOnly)
        assert leaked_host_actions == []
        assert all(sip.isdeleted(a) for a in old_actions)
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_tray_companion_reconnect_uses_unified_has_session_helper(qapp):
    from ui.window.tray_mixin import TrayMixin

    opened = []

    class _Host(TrayMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"syncSoftware": "auto"}
            # Companion object exposing public has_session() only (not _has_session)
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
        host._on_tray_companion_reconnect()
        assert opened == [(True, False)]
    finally:
        host.close()
        host.deleteLater()


def test_save_window_geometry_handles_none_logical_width_and_manual_height(qapp, monkeypatch):
    from ui.window.tray_mixin import TrayMixin

    saved = {}
    monkeypatch.setattr(config, "save_window_config", lambda cfg: saved.update(cfg))

    class _Host(TrayMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._user_logical_width = None
            self._user_manual_height = None
            self._manual_height_override = True
            self.resize(340, 520)

    host = _Host()
    try:
        host.save_window_geometry()
        assert saved["width"] == 340
        assert saved["height"] == 520
    finally:
        host.close()
        host.deleteLater()


# ─────────────────────────────────────────────────────────────────────────────
# 2. DisplayPlacementGuard orphan anchors & restore_floating_panels key match
# ─────────────────────────────────────────────────────────────────────────────


def test_display_guard_forget_unfreezes_persistence_when_last_displaced_removed():
    s1 = _FakeScreen("DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen("DISPLAY2", QRect(1920, 0, 1920, 1080))
    online = [s1, s2]
    guard = DisplayPlacementGuard(screens_fn=lambda: list(online))

    guard.commit_rect(MAIN_WINDOW_KEY, (100, 100, 320, 600), reason="startup")
    guard.commit_rect(floating_window_key("HSV"), (2200, 150, 300, 400), reason="startup")

    online[:] = [s1]
    guard.on_topology_changed()
    assert guard.is_displaced(floating_window_key("HSV")) is True
    assert guard.persistence_frozen is True

    guard.forget(floating_window_key("HSV"))
    assert guard.has_displaced() is False
    assert guard.persistence_frozen is False


def test_close_lab_float_and_dock_wheel_module_forget_displaced_anchors(qapp, monkeypatch):
    from ui.panels import registry
    from ui.panels.floating import FloatingPanelWindow
    from ui.window.floating_mixin import FloatingPanelsMixin

    monkeypatch.setattr(config, "save_hotkey_config", lambda _c: None)

    s1 = _FakeScreen("DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen("DISPLAY2", QRect(1920, 0, 1920, 1080))
    online = [s1, s2]

    class _Host(FloatingPanelsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.default_hotkey_config()
            self._display_guard = DisplayPlacementGuard(screens_fn=lambda: list(online))
            self._floating_wheel_pages = {}
            self._wheel_float_origin = {}

        def _sync_wheel_stack(self):
            pass

    host = _Host()
    lab_w = FloatingPanelWindow(registry.LAB_FLOAT_ID, "LAB", host)
    lab_w.set_panel(QLabel("LAB"))
    wheel_pid = registry.wheel_panel_id("hsv")
    wheel_w = FloatingPanelWindow(wheel_pid, "HSV", host)
    wheel_w.set_panel(QLabel("Wheel"))
    try:
        host.floating_windows()[registry.LAB_FLOAT_ID] = lab_w
        host.floating_windows()[wheel_pid] = wheel_w

        host._display_guard.commit_rect(
            floating_window_key(registry.LAB_FLOAT_ID), (2200, 100, 320, 320), reason="startup"
        )
        host._display_guard.commit_rect(
            floating_window_key(wheel_pid), (2550, 100, 320, 320), reason="startup"
        )
        online[:] = [s1]
        host._display_guard.on_topology_changed()
        assert host._display_guard.persistence_frozen is True

        assert host._close_lab_float(registry.LAB_FLOAT_ID) is True
        assert host._display_guard.anchor(floating_window_key(registry.LAB_FLOAT_ID)) is None
        assert host._display_guard.persistence_frozen is True  # wheel still displaced

        assert host._dock_wheel_module("hsv", refresh=False) is True
        assert host._display_guard.anchor(floating_window_key(wheel_pid)) is None
        assert host._display_guard.has_displaced() is False
        assert host._display_guard.persistence_frozen is False
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_floating_merge_split_and_drop_into_floating_migrate_or_forget_anchors(qapp, monkeypatch):
    from ui.panels.floating import FloatingPanelWindow
    from ui.panels.tree import VERTICAL, Leaf, Split
    from ui.window.floating_handoff import _FloatingDrop
    from ui.window.floating_mixin import FloatingPanelsMixin

    monkeypatch.setattr(config, "save_hotkey_config", lambda _c: None)

    s1 = _FakeScreen("DISPLAY1", QRect(0, 0, 1920, 1080))
    s2 = _FakeScreen("DISPLAY2", QRect(1920, 0, 1920, 1080))
    online = [s1, s2]

    class _Host(FloatingPanelsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.default_hotkey_config()
            self._display_guard = DisplayPlacementGuard(screens_fn=lambda: list(online))
            self._widgets = {"RGB": QLabel("RGB"), "HSV": QLabel("HSV"), "HSL": QLabel("HSL")}

        def panel_widget(self, pid):
            return self._widgets.get(pid)

    host = _Host()
    try:
        # Subcase A: Merge source ("RGB") onto TOP of target ("HSV") -> target leader becomes "RGB"
        src = FloatingPanelWindow("RGB", "RGB", host)
        src.set_panel(host._widgets["RGB"], "RGB")
        src.show()
        tgt = FloatingPanelWindow("HSV", "HSV", host)
        tgt.set_panel(host._widgets["HSV"], "HSV")
        tgt.resize(260, 220)
        tgt.move(100, 100)
        tgt.show()
        qapp.processEvents()

        host.floating_windows()["RGB"] = src
        host.floating_windows()["HSV"] = tgt

        host._display_guard.commit_rect(floating_window_key("RGB"), (2000, 100, 260, 120), reason="startup")
        host._display_guard.commit_rect(floating_window_key("HSV"), (2400, 200, 260, 220), reason="startup")
        online[:] = [s1]
        host._display_guard.on_topology_changed()

        # Drop near top edge of target so "RGB" becomes the new leader ("RGB", "HSV")
        drop_pt = tgt.mapToGlobal(QPoint(tgt.width() // 2, tgt.body.y() + 6))
        monkeypatch.setattr(tgt, "drop_target_at", lambda _pt: ("HSV", "top"))
        host._floating_dropped("RGB", drop_pt)

        assert tgt.panel_ids == ("RGB", "HSV")
        assert host._display_guard.anchor(floating_window_key("HSV")) is None
        migrated = host._display_guard.anchor(floating_window_key("RGB"))
        assert migrated is not None and migrated.displaced is True
        assert (migrated.abs_x, migrated.abs_y) == (2400, 200)

        # Subcase B: Split leader ("RGB") out of tgt ("RGB", "HSV") -> tgt anchor migrates to "HSV"
        monkeypatch.setattr(host, "float_panel", lambda *a, **k: True)
        host._on_floating_panel_float_requested("RGB", tgt)
        assert tgt.panel_ids == ("HSV",)
        assert host._display_guard.anchor(floating_window_key("RGB")) is None
        split_anchor = host._display_guard.anchor(floating_window_key("HSV"))
        assert split_anchor is not None and split_anchor.displaced is True
        assert (split_anchor.abs_x, split_anchor.abs_y) == (2400, 200)

        # Subcase C: _finish_panel_drop_into_floating moves sole panel of old_win ("HSL") into tgt ("HSV")
        old_win = FloatingPanelWindow("HSL", "HSL", host)
        old_win.set_panel(host._widgets["HSL"], "HSL")
        host.floating_windows()["HSL"] = old_win
        host._display_guard.record_offscreen_anchor(floating_window_key("HSL"), (2700, 300, 260, 120))
        drop = _FloatingDrop(
            target=("HSV", "bottom"),
            window=tgt,
            tree=tgt.tree(),
            source=old_win,
            source_tree=old_win.tree(),
            widget=host._widgets["HSL"],
            main_edit=None,
        )
        host._pending_floating_drops["HSL"] = drop
        host._finish_panel_drop_into_floating("HSL", drop)
        assert host._display_guard.anchor(floating_window_key("HSL")) is None
        assert host._display_guard.anchor(floating_window_key("HSV")) is not None
        assert tgt.tree() == Split(VERTICAL, (Leaf("HSV"), Leaf("HSL")), resizable=False)
    finally:
        for w in list(set(host.floating_windows().values())) + list(getattr(host, "_retired_floating_windows", [])):
            if not sip.isdeleted(w):
                w.close()
        host.close()
        host.deleteLater()
        qapp.processEvents()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()


def test_floating_on_dropped_docking_into_main_leaves_no_stale_anchor(qapp):
    from ui.panels.floating import FloatingPanelWindow

    s1 = _FakeScreen("DISPLAY1", QRect(0, 0, 1920, 1080))
    guard = DisplayPlacementGuard(screens_fn=lambda: [s1])

    class _Parent(QWidget):
        def __init__(self):
            super().__init__()
            self._display_guard = guard
            self._floats = {}

        def floating_windows(self):
            return self._floats

    parent = _Parent()
    win = FloatingPanelWindow("HSV", "HSV", parent)
    win.set_panel(QLabel("HSV"), "HSV")
    parent._floats["HSV"] = win

    def _dock_on_drop(pid, _pos):
        # Simulate docking into main window without manually calling guard.forget
        parent._floats.pop(pid, None)
        win.hide()

    win.dropped_at.connect(_dock_on_drop)
    try:
        win.move(200, 200)
        win._on_dropped(QPoint(210, 210))
        assert guard.anchor(floating_window_key("HSV")) is None
    finally:
        win.close()
        parent.close()
        parent.deleteLater()
        qapp.processEvents()


def test_restore_floating_panels_uses_canonical_tree_key_for_offscreen_anchor(qapp, monkeypatch):
    from ui.panels import store
    from ui.panels.tree import VERTICAL, Leaf, Split
    from ui.window.floating_mixin import FloatingPanelsMixin

    s1 = _FakeScreen("DISPLAY1", QRect(0, 0, 1920, 1080))
    saved_cfg = {}
    monkeypatch.setattr(QApplication, "screens", staticmethod(lambda: [s1]))
    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: s1))
    monkeypatch.setattr(config, "save_hotkey_config", lambda c: saved_cfg.update(dict(c)))

    # Saved state where group leader_id is "HSV", while tree.panels() starts with "RGB".
    tree = Split(VERTICAL, (Leaf("RGB"), Leaf("HSV")))
    offscreen_rect = (2400, 180, 300, 420)
    saved_map = {
        "HSV": store.FloatingState(offscreen_rect, True, tree=tree),
        "RGB": store.FloatingState(offscreen_rect, True, group_id="HSV"),
    }
    monkeypatch.setattr(store, "load_floating_from", lambda _cfg: dict(saved_map))

    class _Host(FloatingPanelsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.default_hotkey_config()
            self._display_guard = DisplayPlacementGuard(screens_fn=lambda: [s1])
            self._widgets = {"RGB": QLabel("RGB"), "HSV": QLabel("HSV")}

        def panel_widget(self, pid):
            return self._widgets.get(pid)

    host = _Host()
    try:
        host.restore_floating_panels()
        guard = host._display_guard
        assert guard.is_displaced(floating_window_key("RGB")) is True
        anchor = guard.anchor(floating_window_key("RGB"))
        assert anchor is not None and (anchor.abs_x, anchor.abs_y) == (2400, 180)
        assert guard.anchor(floating_window_key("HSV")) is None

        # Saving while displaced must preserve the secondary monitor position, not (50, 50).
        host._save_floating_state()
        reloaded = store.load_floating_from(host.cfg)
        assert reloaded["RGB"].rect[:2] == (2400, 180)
    finally:
        for w in set(host.floating_windows().values()):
            w.close()
        host.close()
        host.deleteLater()
        qapp.processEvents()


# ─────────────────────────────────────────────────────────────────────────────
# 3. HotkeyButton._AltSpaceCaptureFilter strong reference cycle
# ─────────────────────────────────────────────────────────────────────────────


def test_hotkey_button_alt_space_filter_has_no_strong_reference_cycle(qapp, monkeypatch):
    from ui import hotkey_button as hb

    monkeypatch.setattr(hb.HotkeyButton, "grabKeyboard", lambda self: None)
    monkeypatch.setattr(hb.HotkeyButton, "grabMouse", lambda self: None)
    monkeypatch.setattr(hb.HotkeyButton, "releaseKeyboard", lambda self: None)
    monkeypatch.setattr(hb.HotkeyButton, "releaseMouse", lambda self: None)

    btn = hb.HotkeyButton("toggleMain", "F1")
    btn._start_capture()
    flt = btn._native_filter_slot[0]
    assert flt is not None
    assert hb.capture_active() is True

    ref = weakref.ref(btn)
    # Remove the local reference WITHOUT triggering cyclic gc.collect():
    # if there is no strong reference cycle, refcount drops to 0 immediately.
    del btn
    assert ref() is None, "_AltSpaceCaptureFilter holds a strong reference cycle to HotkeyButton"
    assert hb.capture_active() is False
    assert flt.nativeEventFilter(b"windows_generic_MSG", 0) == (False, 0)


# ─────────────────────────────────────────────────────────────────────────────
# 4. Unbounded _retired_floating_windows HWND / signal leak
# ─────────────────────────────────────────────────────────────────────────────


def test_retire_floating_window_disconnects_signals_and_deletes_after_drag(qapp):
    from ui.panels.drag import _begin_panel_drag, _end_panel_drag
    from ui.panels.floating import FloatingPanelWindow
    from ui.window.floating_mixin import FloatingPanelsMixin

    dock_calls = []
    drop_calls = []
    save_calls = []

    class _Host(FloatingPanelsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.default_hotkey_config()

        def dock_panel(self, pid, *args, **kwargs):
            dock_calls.append(pid)

        def _floating_dropped(self, pid, pos):
            drop_calls.append(pid)

        def _save_floating_state(self):
            save_calls.append(True)

    host = _Host()
    win = FloatingPanelWindow("HSV", "HSV", host)
    win.set_panel(QLabel("HSV"), "HSV")
    host._wire_floating_window(win)
    win.geometry_changed.connect(lambda _pid: host._save_floating_state())
    host.floating_windows()["HSV"] = win

    try:
        # Retire while a drag is active -> must disconnect signals and defer deleteLater
        _begin_panel_drag()
        try:
            host.floating_windows().pop("HSV", None)
            host._retire_floating_window(win)
            qapp.processEvents()
            assert not sip.isdeleted(win), "must not delete window while drag is active"

            # Emitting signals on retired window must NOT call any wired handlers
            win.dock_requested.emit("HSV")
            win.dropped_at.emit("HSV", QPoint(0, 0))
            win.geometry_changed.emit("HSV")
            assert dock_calls == []
            assert drop_calls == []
            assert save_calls == []
        finally:
            _end_panel_drag()

        # Once drag finishes, deferred cleanup must drain _retired_floating_windows and deleteLater
        deadline = time.monotonic() + 1.0
        while not sip.isdeleted(win) and time.monotonic() < deadline:
            qapp.processEvents()
            qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            time.sleep(0.01)

        assert sip.isdeleted(win), "retired floating window was never deleted"
        assert getattr(host, "_retired_floating_windows", []) == []
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


# ─────────────────────────────────────────────────────────────────────────────
# 5. Drag cancel / merge hotkeys / Settings off-screen clamp / PopupClickShield
# ─────────────────────────────────────────────────────────────────────────────


def test_floating_cancel_transient_interaction_clears_dimmed_and_drop_hint(qapp):
    from ui.panels.floating import FloatingPanelWindow

    win = FloatingPanelWindow("HSV", "HSV")
    win.set_panel(QLabel("HSV"), "HSV")
    win.resize(240, 200)
    win.show()
    qapp.processEvents()
    try:
        win.set_drag_dimmed(True)
        win.show_drop_hint(QPoint(win.width() // 2, win.height() // 2))
        assert win._drag_dimmed is True
        assert win.drop_hint_rect() is not None

        win.cancel_transient_interaction()
        assert win._drag_dimmed is False
        assert win.drop_hint_rect() is None
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()


def test_floating_dropped_merge_refreshes_floating_hotkeys_state(qapp, monkeypatch):
    from ui.panels.floating import FloatingPanelWindow
    from ui.window.floating_mixin import FloatingPanelsMixin

    monkeypatch.setattr(config, "save_hotkey_config", lambda _c: None)
    events = []

    class _Host(FloatingPanelsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.default_hotkey_config()

        def _save_floating_state(self):
            events.append("save")
            super()._save_floating_state()

        def _refresh_floating_hotkeys_state(self, *, settled=False):
            events.append("refresh_hotkeys")

    host = _Host()
    src = FloatingPanelWindow("RGB", "RGB", host)
    src.set_panel(QLabel("RGB"), "RGB")
    tgt = FloatingPanelWindow("HSV", "HSV", host)
    tgt.set_panel(QLabel("HSV"), "HSV")
    tgt.resize(260, 220)
    tgt.move(100, 100)
    tgt.show()
    qapp.processEvents()
    try:
        host.floating_windows()["RGB"] = src
        host.floating_windows()["HSV"] = tgt
        monkeypatch.setattr(tgt, "drop_target_at", lambda _pt: ("HSV", "bottom"))

        drop_pt = tgt.mapToGlobal(QPoint(tgt.width() // 2, tgt.height() - 10))
        host._floating_dropped("RGB", drop_pt)

        assert "save" in events
        last_save = len(events) - 1 - events[::-1].index("save")
        assert "refresh_hotkeys" in events[last_save + 1 :], (
            f"Expected _refresh_floating_hotkeys_state after _save_floating_state, got {events}"
        )
    finally:
        tgt.close()
        src.close()
        host.close()
        host.deleteLater()
        qapp.processEvents()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()


def test_settings_window_show_near_main_window_clamps_offscreen_when_main_hidden(
    qapp, tmp_path, monkeypatch
):
    from ui.settings_sidebar import SettingsSidebar
    from ui.settings_window import SettingsWindow

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))

    class _StubMain(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.default_hotkey_config()
            self.sync_thread = SimpleNamespace(
                software_mode="auto",
                companion_sync=SimpleNamespace(_has_session=lambda: False),
            )

        def on_settings_saved(self):
            pass

    mw = _StubMain()
    mw.hide()  # main window hidden to tray
    sidebar = SettingsSidebar(mw)
    sw = SettingsWindow(mw, sidebar)
    try:
        sw.move(99999, 99999)
        sw.show_near_main_window()
        qapp.processEvents()

        avail = qapp.primaryScreen().availableGeometry()
        assert avail.left() <= sw.x() <= avail.right() - sw.width() + 1
        assert avail.top() <= sw.y() <= avail.bottom() - sw.height() + 1
    finally:
        sw.close()
        sw.deleteLater()
        mw.deleteLater()
        qapp.processEvents()


def test_popup_shield_lingering_disposes_on_fresh_press_after_dropped_release(qapp, monkeypatch):
    from ui.window.popup_mixin import MAIN_POPUP_TARGET, PopupPanelMixin

    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", lambda _: None)

    class _Host(PopupPanelMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"popupBlockOutsideClick": True}
            self._user_hidden = False
            self.picker_overlay = SimpleNamespace(is_active=False)
            self.resize(180, 140)
            self.move(100, 100)

    host = _Host()
    host.show()
    qapp.processEvents()
    try:
        screen = qapp.primaryScreen()
        center = screen.availableGeometry().center()

        # Case 1: Mouse release dropped -> fresh MouseButtonPress disposes shield & passes through
        assert host.toggle_popup_target(MAIN_POPUP_TARGET, center) is True
        shield = host._active_popup.shield
        win = next(w for w in shield.windows if w.screen() == screen)
        press_ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(8, 8),
            QPointF(win.mapToGlobal(QPoint(8, 8))),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        qapp.sendEvent(win, press_ev)
        qapp.processEvents()
        assert shield._target is None and not shield._disposed

        # While LeftButton IS still held, a chorded RightButton press must still be swallowed
        chord_ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(12, 12),
            QPointF(win.mapToGlobal(QPoint(12, 12))),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
        assert shield.eventFilter(win, chord_ev) is True
        assert shield._disposed is False

        # Now simulate a fresh LeftButton click after dropped release -> dispose & pass through
        fresh_ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(14, 14),
            QPointF(win.mapToGlobal(QPoint(14, 14))),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        assert shield.eventFilter(win, fresh_ev) is False
        assert shield._disposed is True

        # Case 2: Tablet release dropped -> fresh TabletPress disposes shield & passes through
        assert host.toggle_popup_target(MAIN_POPUP_TARGET, center) is True
        shield2 = host._active_popup.shield
        win2 = next(w for w in shield2.windows if w.screen() == screen)
        t_press1 = QTabletEvent(
            QEvent.Type.TabletPress,
            QPointingDevice.primaryPointingDevice(),
            QPointF(8, 8),
            QPointF(win2.mapToGlobal(QPoint(8, 8))),
            0.5, 0, 0, 0, 0, 0,
            Qt.KeyboardModifier.NoModifier,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        qapp.sendEvent(win2, t_press1)
        qapp.processEvents()
        assert shield2._target is None and not shield2._disposed

        t_press2 = QTabletEvent(
            QEvent.Type.TabletPress,
            QPointingDevice.primaryPointingDevice(),
            QPointF(16, 16),
            QPointF(win2.mapToGlobal(QPoint(16, 16))),
            0.5, 0, 0, 0, 0, 0,
            Qt.KeyboardModifier.NoModifier,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )
        assert shield2.eventFilter(win2, t_press2) is False
        assert shield2._disposed is True
    finally:
        host.hide()
        host.deleteLater()
        qapp.processEvents()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()


# ─────────────────────────────────────────────────────────────────────────────
# 6. UI Blocking, Stylesheet Churn & SponsorHallDialog Leak
# ─────────────────────────────────────────────────────────────────────────────


def test_on_ps_restart_runs_off_ui_thread_and_guards_double_click(qapp, monkeypatch):
    import subprocess
    import psutil
    from PyQt6.QtWidgets import QMessageBox, QPushButton
    from ui.settings.sync_panel import SyncPanelMixin

    gate = threading.Event()
    started = threading.Event()
    calls = []

    class _FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def terminate(self):
            calls.append(("terminate", threading.current_thread() is threading.main_thread()))
            started.set()

        def wait(self, timeout=None):
            calls.append(("wait", threading.current_thread() is threading.main_thread()))
            gate.wait(timeout=2.0)

    def _fake_popen(cmd, *args, **kwargs):
        calls.append(("popen", threading.current_thread() is threading.main_thread(), cmd))
        return SimpleNamespace()

    monkeypatch.setattr(psutil, "Process", _FakeProc)
    monkeypatch.setattr(subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(
        "core.photoshop_instances.detect_instances",
        lambda: [SimpleNamespace(pid=4242, exe_path="C:\\Photoshop.exe")],
    )
    monkeypatch.setattr(
        "core.photoshop_instances.pick_target",
        lambda instances, _ver: instances[0],
    )

    class _Panel(SyncPanelMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._parent = SimpleNamespace(
                sync_thread=SimpleNamespace(
                    ps_sync=SimpleNamespace(current_version="2025")
                )
            )
            self.btn_ps_bridge_restart = QPushButton("Restart", self)
            self.lbl_ps_bridge_status = QLabel("", self)

        def _set_label_state(self, _lbl, _state):
            pass

        def _refresh_sync_status(self):
            pass

    panel = _Panel()
    try:
        t0 = time.monotonic()
        panel._on_ps_restart()
        elapsed = time.monotonic() - t0
        # Must return immediately instead of blocking on gate.wait(2.0)
        assert elapsed < 0.5, f"_on_ps_restart blocked UI thread for {elapsed:.2f}s"
        assert started.wait(timeout=1.0), "background restart worker did not start"
        assert panel.btn_ps_bridge_restart.isEnabled() is False

        # Double-click while restart is in flight must be ignored
        panel._on_ps_restart()
        assert sum(1 for c in calls if c[0] == "terminate") == 1

        # Release worker and let completion signal reach the UI thread
        gate.set()
        deadline = time.monotonic() + 2.0
        while not panel.btn_ps_bridge_restart.isEnabled() and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)

        assert panel.btn_ps_bridge_restart.isEnabled() is True
        assert ("terminate", False) in calls
        assert ("wait", False) in calls
        assert ("popen", False, ["C:\\Photoshop.exe"]) in calls
    finally:
        gate.set()
        panel.close()
        panel.deleteLater()
        qapp.processEvents()


def test_settings_window_and_sidebar_cache_qss_on_non_theme_changes(qapp, tmp_path, monkeypatch):
    from ui.settings_sidebar import SettingsSidebar
    from ui.settings_window import SettingsWindow

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))

    class _StubMain(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.default_hotkey_config()
            self.sync_thread = SimpleNamespace(
                software_mode="auto",
                companion_sync=SimpleNamespace(_has_session=lambda: False),
            )

        def on_settings_saved(self):
            pass

    mw = _StubMain()
    sidebar = SettingsSidebar(mw)
    sw = SettingsWindow(mw, sidebar)
    try:
        sw_css = []
        tb_css = []
        sb_css = []
        nav_refreshes = []

        orig_sw_css = sw.setStyleSheet
        orig_tb_css = sw._title_bar.setStyleSheet
        orig_sb_css = sidebar.setStyleSheet
        orig_nav = sidebar._refresh_nav_icons

        monkeypatch.setattr(sw, "setStyleSheet", lambda s: (sw_css.append(s), orig_sw_css(s)))
        monkeypatch.setattr(sw._title_bar, "setStyleSheet", lambda s: (tb_css.append(s), orig_tb_css(s)))
        monkeypatch.setattr(sidebar, "setStyleSheet", lambda s: (sb_css.append(s), orig_sb_css(s)))
        monkeypatch.setattr(sidebar, "_refresh_nav_icons", lambda: (nav_refreshes.append(1), orig_nav()))

        # Non-theme setting change must NOT rebuild stylesheets or nav icons
        sidebar.cfg["hideOnPopupMenu"] = not sidebar.cfg.get("hideOnPopupMenu", False)
        sidebar.settingChanged.emit()
        sidebar.apply_theme()

        assert sw_css == [], "SettingsWindow redundantly re-applied unchanged QSS"
        assert tb_css == [], "_TitleBar redundantly re-applied unchanged QSS"
        assert sb_css == [], "SettingsSidebar redundantly re-applied unchanged QSS"
        assert nav_refreshes == [], "SettingsSidebar redundantly refreshed nav icons"

        # Real fontSize change MUST re-apply stylesheets
        sidebar.cfg["fontSize"] = 120
        sidebar.settingChanged.emit()
        assert len(sw_css) == 1
        assert len(sb_css) == 1
        assert len(nav_refreshes) == 1
    finally:
        sw.close()
        sw.deleteLater()
        mw.deleteLater()
        qapp.processEvents()


def test_opacity_slider_calls_apply_style_instead_of_full_apply_theme(qapp, tmp_path, monkeypatch):
    from ui.settings_sidebar import SettingsSidebar

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))

    class _StubMain(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.default_hotkey_config()
            self.sync_thread = SimpleNamespace(
                software_mode="auto",
                companion_sync=SimpleNamespace(_has_session=lambda: False),
            )
            self.style_calls = 0
            self.theme_calls = 0

        def apply_style(self, scale=None):
            self.style_calls += 1

        def apply_theme(self, scale=None, is_resize_event=False):
            self.theme_calls += 1

        def on_settings_saved(self):
            pass

    mw = _StubMain()
    sidebar = SettingsSidebar(mw)
    try:
        sidebar.opacity_slider.setSliderDown(True)
        sidebar.opacity_slider.setValue(60)
        assert mw.style_calls == 1
        assert mw.theme_calls == 0
    finally:
        sidebar.close()
        sidebar.deleteLater()
        mw.deleteLater()
        qapp.processEvents()


def test_floating_host_and_picker_drop_cache_qss(qapp, monkeypatch):
    from ui.panels.floating import FloatingPanelWindow, PanelChrome
    from ui.panels.host import PanelHost
    from ui.window.picker_drop import PickerDropController

    chrome = PanelChrome(
        background="#303030",
        text="#eeeeee",
        border_color="#555555",
        bar_bg="#282828",
        border_width=1,
        radius=4,
    )

    # 1. FloatingPanelWindow.apply_chrome
    fw = FloatingPanelWindow("HSV", "HSV")
    fw.set_panel(QLabel("HSV"), "HSV")
    fw_css = []
    orig_fw_css = fw.setStyleSheet
    monkeypatch.setattr(fw, "setStyleSheet", lambda s: (fw_css.append(s), orig_fw_css(s)))
    fw.apply_chrome(chrome)
    fw.apply_chrome(chrome)
    assert len(fw_css) == 1

    # 2. PanelHost._style_splitter
    host = PanelHost(lambda _pid: None)
    host._chrome = chrome
    splitter = QSplitter()
    sp_css = []
    orig_sp_css = splitter.setStyleSheet
    monkeypatch.setattr(splitter, "setStyleSheet", lambda s: (sp_css.append(s), orig_sp_css(s)))
    host._style_splitter(splitter)
    host._style_splitter(splitter)
    assert len(sp_css) == 1

    # 3. PickerDropController.apply_chrome
    from PyQt6.QtWidgets import QMainWindow
    owner = QMainWindow()
    central = QWidget(owner)
    owner.setCentralWidget(central)
    owner.cfg = config.default_hotkey_config()
    owner.stack = QWidget(central)
    owner.main_layout = QVBoxLayout(central)
    owner.main_layout.addWidget(owner.stack)
    owner.panel_widget = lambda _pid: None
    owner.panel_provider = lambda: (lambda _pid: None)
    owner.show_panel_menu = lambda *_a, **_k: None
    owner.picker_tab_container = None
    pdrop = PickerDropController(owner)
    tab_css = []
    orig_tab_css = pdrop.center_tab_bar.setStyleSheet
    monkeypatch.setattr(
        pdrop.center_tab_bar, "setStyleSheet", lambda s: (tab_css.append(s), orig_tab_css(s))
    )
    pdrop.apply_chrome(chrome)
    pdrop.apply_chrome(chrome)
    assert len(tab_css) == 1

    fw.deleteLater()
    host.deleteLater()
    splitter.deleteLater()
    owner.deleteLater()
    qapp.processEvents()


def test_foreground_transition_calls_set_floating_foreground_visible_once(qapp, monkeypatch):
    from ui.window import foreground_mixin as fm
    from ui.window.floating_mixin import FloatingPanelsMixin
    from ui.window.foreground_mixin import ForegroundMixin

    fg_title = {"value": "Google Chrome"}

    fake_win32gui = SimpleNamespace(
        GetForegroundWindow=lambda: 12345,
        GetWindowText=lambda _h: fg_title["value"],
        GetClassName=lambda _h: "Chrome_WidgetWin_1",
    )
    fake_win32process = SimpleNamespace(
        GetWindowThreadProcessId=lambda _h: (1, 99999),
    )
    from ui.window import picker_actions as pa
    monkeypatch.setattr(fm, "_win32_modules", lambda: (fake_win32gui, fake_win32process))
    monkeypatch.setattr(fm, "_resolve_process_exe", lambda _pid: "")
    monkeypatch.setattr(pa, "_resolve_process_exe", lambda _pid: "")
    _fake_id = lambda **kw: "csp" if "Clip Studio" in (kw.get("title") or "") else None
    monkeypatch.setattr(fm, "identify_drawing_app", _fake_id)
    monkeypatch.setattr(pa, "identify_drawing_app", _fake_id)

    calls = []

    class _Main(ForegroundMixin, FloatingPanelsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {
                "onlyShowInCsp": True,
                "hideOnPopupMenu": False,
                "noFocusMode": False,
                "syncSoftware": "csp",
            }
            self._user_hidden = False
            self.auto_hidden = False
            self.follow_mouse_active = False
            self.picker_overlay = SimpleNamespace(is_active=False)

        def set_floating_foreground_visible(self, visible: bool) -> None:
            calls.append(bool(visible))

    win = _Main()
    win.show()
    qapp.processEvents()
    calls.clear()
    try:
        # Transition visible -> hidden via check_foreground_window: must call ONCE
        fg_title["value"] = "Google Chrome"
        win.check_foreground_window()
        qapp.processEvents()
        assert calls == [False], f"Expected single hide sync, got {calls}"

        # Transition hidden -> visible via check_foreground_window: must call ONCE
        calls.clear()
        fg_title["value"] = "Clip Studio Paint"
        win.check_foreground_window()
        qapp.processEvents()
        assert calls == [True], f"Expected single show sync, got {calls}"

        # Manual hide/show outside foreground tracker must still sync floating windows
        calls.clear()
        win.hide()
        qapp.processEvents()
        assert calls == [False]
        calls.clear()
        win.show()
        qapp.processEvents()
        assert calls == [True]
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()


def test_place_floating_chrome_installs_event_filter_only_once(qapp, monkeypatch):
    from ui.window.theme import ThemeMixin

    class _Host(ThemeMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"showPickerSwatches": False}
            self.preview_box = QWidget(self)
            self.sliders_container = QWidget(self)
            self.title_bar = QWidget(self)

    host = _Host()
    installs = []
    orig_install = host.sliders_container.installEventFilter
    monkeypatch.setattr(
        host.sliders_container,
        "installEventFilter",
        lambda obj: (installs.append(obj), orig_install(obj)),
    )
    try:
        host._place_floating_chrome(1.0)
        host._place_floating_chrome(1.0)
        host._place_floating_chrome(1.0)
        assert len(installs) == 1
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_sponsor_hall_dialog_gc_after_close_no_i18n_leak(qapp, monkeypatch):
    from core import sponsors
    from ui.sponsor_hall import SponsorHallDialog

    monkeypatch.setattr(sponsors, "load_sponsors", lambda: [])

    listeners_before = len(i18n._listeners)
    dlg = SponsorHallDialog(None, auto_refresh=False)
    ref = weakref.ref(dlg)

    # Live language switch still retranslates an open dialog
    i18n.set_language(i18n.LANG_EN)
    assert "Sponsors" in dlg.windowTitle() or "Thanks" in dlg.windowTitle() or dlg.windowTitle() != "鸣谢 · 赞助者名单"

    dlg.close()
    dlg.deleteLater()
    del dlg
    qapp.processEvents()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    gc.collect()

    assert ref() is None, "SponsorHallDialog leaked via i18n._listeners"

    # Creating another dialog must not grow i18n._listeners
    listeners_after_first = len(i18n._listeners)
    dlg2 = SponsorHallDialog(None, auto_refresh=False)
    dlg2.close()
    dlg2.deleteLater()
    del dlg2
    qapp.processEvents()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    gc.collect()

    assert len(i18n._listeners) == listeners_after_first
    assert len(i18n._listeners) <= listeners_before + 1
