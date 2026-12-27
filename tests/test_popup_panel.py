"""Tests for CSP-style pen-tip pop-up panels and snap-back behavior."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QCursor, QMouseEvent, QPointingDevice, QTabletEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

from core import config, global_hotkeys, i18n
from ui.panels.floating import FloatingPanelWindow
from ui.panels.tree import Leaf
from ui.settings_sidebar import SettingsSidebar
from ui.window.floating_mixin import FloatingPanelsMixin
from ui.window.hotkey_mixin import FLOAT_POPUP_HOTKEY_PREFIX, HotkeyMixin
from ui.window.picker_actions import PickerActionsMixin
from ui.window.popup_mixin import MAIN_POPUP_TARGET, PopupPanelMixin
from ui.window.tray_mixin import TrayMixin


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    i18n.set_language(i18n.LANG_ZH)
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _DummyLabPage(QWidget):
    is_floating_wheel_page = False
    is_floating_lab_page = True
    show_swatches = True


class _PopupHarness(
    PopupPanelMixin,
    FloatingPanelsMixin,
    PickerActionsMixin,
    TrayMixin,
    HotkeyMixin,
    QWidget,
):
    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self._hotkeys_ready = True
        self._floating_windows_map = {}
        self._float_widgets: dict[str, QWidget] = {}
        self.settings_sidebar = None
        self.picker_overlay = SimpleNamespace(is_active=False)
        self.resize(220, 320)

    def panel_provider(self):
        return lambda pid: self._float_widgets.get(pid)

    def zoom_ui(self, *args, **kwargs):
        pass

    def update_window_flags(self):
        pass

    def update_no_focus_policies(self):
        pass

    def on_settings_saved(self):
        self.cfg = config.load_hotkey_config()
        self.update_hotkey_bindings()


def _make_floating(harness: _PopupHarness, panel_id: str, widget: QWidget,
                   pos: QPoint, size=(200, 180)) -> FloatingPanelWindow:
    harness._float_widgets[panel_id] = widget
    win = FloatingPanelWindow(panel_id, panel_id, harness, no_focus=True)
    win._panels[panel_id] = widget
    win.set_tree(Leaf(panel_id))
    win.resize(*size)
    win.move(pos)
    harness.floating_windows()[panel_id] = win
    return win


def test_popup_main_window_centers_clamps_and_snaps_back(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    watch_calls: list[bool] = []
    monkeypatch.setattr(
        global_hotkeys, "set_outside_click_watch_enabled", watch_calls.append
    )

    cfg = config.load_hotkey_config()
    cfg["popupMainWindowKey"] = "F5"
    win = _PopupHarness(cfg)
    home = QPoint(60, 80)
    win.move(home)
    win.show()
    qapp.processEvents()

    screen = QApplication.primaryScreen()
    geom = screen.availableGeometry()
    center_pt = QPoint(geom.x() + geom.width() // 2, geom.y() + geom.height() // 2)
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: center_pt))

    # 1st press: centers on cursor
    HotkeyMixin.on_hotkey_triggered(win, "popupMainWindowKey")
    assert watch_calls[-1] is True
    expected_x = center_pt.x() - win.width() // 2
    expected_y = center_pt.y() - win.height() // 2
    assert win.pos() == QPoint(expected_x, expected_y)

    # 2nd press: snaps back to exact home position
    HotkeyMixin.on_hotkey_triggered(win, "popupMainWindowKey")
    assert watch_calls[-1] is False
    assert win.pos() == home
    assert win.isVisible()

    # Screen edge clamping near top-left and bottom-right
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: QPoint(geom.x() + 2, geom.y() + 2)))
    HotkeyMixin.on_hotkey_triggered(win, "popupMainWindowKey")
    assert win.pos() == QPoint(geom.x(), geom.y())
    win.dismiss_active_popup()

    monkeypatch.setattr(
        QCursor,
        "pos",
        staticmethod(lambda: QPoint(geom.x() + geom.width() - 2, geom.y() + geom.height() - 2)),
    )
    HotkeyMixin.on_hotkey_triggered(win, "popupMainWindowKey")
    assert win.x() == geom.x() + geom.width() - win.width()
    assert win.y() == geom.y() + geom.height() - win.height()


@pytest.mark.parametrize("action", ["outside", "repeat", "hide", "tray", "close", "switch", "shield"])
def test_manually_hidden_main_stays_hidden_after_popup(qapp, monkeypatch, action):
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", lambda _: None)
    host = _PopupHarness({"popupBlockOutsideClick": action == "shield"})
    host.follow_mouse_active = False
    host.move(40, 50)
    host.show()
    home = host.pos()
    host.toggle_visibility()
    center = qapp.primaryScreen().availableGeometry().center()
    assert host.toggle_popup_target(MAIN_POPUP_TARGET, center)
    assert host.isVisible() and host.pos() != home

    if action == "outside":
        host._on_global_mouse_clicked("LeftButton", QPoint(5, 5))
    elif action == "repeat":
        host.toggle_popup_target(MAIN_POPUP_TARGET)
    elif action == "hide":
        host.on_hotkey_triggered("hideWindowKey")
    elif action == "tray":
        host.toggle_visibility()
    elif action == "close":
        host.close()
    elif action == "switch":
        other = _make_floating(host, "wheel.hsv", QLabel("Wheel"), home)
        other.show()
        assert host.toggle_popup_target("wheel.hsv", center)
        assert other.isVisible() and host.isHidden()
        host.dismiss_active_popup()
        other.hide()
    else:
        shield = host._active_popup.shield.windows[0]
        QTest.mouseClick(shield, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))

    assert host.isHidden() and host._user_hidden
    assert host._active_popup is None
    assert host.pos() == home
    host.toggle_visibility()
    assert host.isVisible() and not host._user_hidden and host.pos() == home
    host.hide()


@pytest.mark.parametrize("restore", ["toggle", "follow"])
def test_temporary_main_popup_does_not_wake_parked_floaters(qapp, monkeypatch, restore):
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", lambda _: None)
    host = _PopupHarness({})
    host.follow_mouse_active = False
    host.show()
    other = _make_floating(host, "wheel.hsv", QLabel("Wheel"), QPoint(30, 40))
    other.show()
    host.toggle_visibility()
    assert other.isHidden()
    host.toggle_popup_target(MAIN_POPUP_TARGET)
    assert host.isVisible() and other.isHidden()
    if restore == "toggle":
        host.dismiss_active_popup()
        host.toggle_visibility()
    else:
        host.follow_mouse_active = True
        host.on_hotkey_triggered("followMouseKey")
    assert host._active_popup is None and not host._user_hidden
    assert other.isVisible()
    host.hide()


def test_multiple_floating_panels_popup_inside_stay_outside_snap_and_switch(
    qapp, tmp_path, monkeypatch
):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    watch_calls: list[bool] = []
    monkeypatch.setattr(
        global_hotkeys, "set_outside_click_watch_enabled", watch_calls.append
    )

    cfg = config.load_hotkey_config()
    config.set_floating_window_hotkey_field(cfg, "wheel.hsv", "popup_key", "F6")
    config.set_floating_window_hotkey_field(cfg, "sliders.rgb", "popup_key", "F7")
    config.set_floating_window_hotkey_field(cfg, "lab.visualizer", "popup_key", "F8")

    host = _PopupHarness(cfg)
    host.show()

    home_wheel = QPoint(40, 50)
    home_slider = QPoint(40, 300)
    home_lab = QPoint(420, 60)

    w_wheel = _make_floating(host, "wheel.hsv", QLabel("Wheel"), home_wheel)
    w_slider = _make_floating(host, "sliders.rgb", QLabel("Sliders"), home_slider)
    w_lab = _make_floating(host, "lab.visualizer", _DummyLabPage(), home_lab)
    w_wheel.show()
    w_slider.show()
    w_lab.show()
    qapp.processEvents()

    screen = QApplication.primaryScreen()
    geom = screen.availableGeometry()
    cursor = QPoint(geom.x() + geom.width() // 2, geom.y() + geom.height() // 2)
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: cursor))

    # Pop up wheel.hsv
    HotkeyMixin.on_hotkey_triggered(host, f"{FLOAT_POPUP_HOTKEY_PREFIX}wheel.hsv")
    assert w_wheel.pos() == QPoint(
        cursor.x() - w_wheel.width() // 2, cursor.y() - w_wheel.height() // 2
    )
    assert watch_calls[-1] is True

    # Clicking INSIDE wheel.hsv keeps it open at cursor
    inside = QPoint(w_wheel.x() + 20, w_wheel.y() + 20)
    host._on_global_mouse_clicked("LeftButton", cursor_pos=inside)
    assert host._active_popup is not None
    assert w_wheel.pos() != home_wheel

    # Clicking OUTSIDE wheel.hsv snaps it back immediately
    outside = QPoint(w_wheel.x() + w_wheel.width() + 30, w_wheel.y() + 10)
    host._on_global_mouse_clicked("LeftButton", cursor_pos=outside)
    assert host._active_popup is None
    assert w_wheel.pos() == home_wheel
    assert watch_calls[-1] is False

    # Switching directly from sliders.rgb popup to lab.visualizer snaps sliders back first
    HotkeyMixin.on_hotkey_triggered(host, f"{FLOAT_POPUP_HOTKEY_PREFIX}sliders.rgb")
    assert w_slider.pos() != home_slider
    HotkeyMixin.on_hotkey_triggered(host, f"{FLOAT_POPUP_HOTKEY_PREFIX}lab.visualizer")
    assert w_slider.pos() == home_slider
    assert w_lab.pos() == QPoint(
        cursor.x() - w_lab.width() // 2, cursor.y() - w_lab.height() // 2
    )

    # Active eyedropper suppresses outside-click dismissal
    host.picker_overlay.is_active = True
    host._on_global_mouse_clicked("LeftButton", cursor_pos=QPoint(0, 0))
    assert host._active_popup is not None
    host.picker_overlay.is_active = False

    # Active QMenu under cursor suppresses outside-click dismissal
    menu = QWidget()
    menu.setWindowFlags(menu.windowFlags())
    menu.setGeometry(QRect(outside.x() - 10, outside.y() - 10, 80, 80))
    monkeypatch.setattr(QApplication, "activePopupWidget", staticmethod(lambda: menu))
    menu.show()
    host._on_global_mouse_clicked("LeftButton", cursor_pos=outside)
    assert host._active_popup is not None
    menu.hide()
    monkeypatch.setattr(QApplication, "activePopupWidget", staticmethod(lambda: None))

    # Outside click now dismisses lab.visualizer back to home_lab
    host._on_global_mouse_clicked("LeftButton", cursor_pos=outside)
    assert w_lab.pos() == home_lab
    assert host._active_popup is None


def test_popup_saves_home_geometry_and_skips_during_capture(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", lambda _v: None)

    cfg = config.load_hotkey_config()
    cfg["popupMainWindowKey"] = "F5"
    config.set_floating_window_hotkey_field(cfg, "wheel.hsv", "popup_key", "F6")

    host = _PopupHarness(cfg)
    main_home = QPoint(70, 90)
    host.move(main_home)
    host.show()

    float_home = QPoint(110, 130)
    w_wheel = _make_floating(host, "wheel.hsv", QLabel("Wheel"), float_home)
    w_wheel.show()
    qapp.processEvents()

    cursor = QPoint(500, 400)
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: cursor))

    # While capture_active() is True, popup hotkey does not fire
    monkeypatch.setattr("ui.window.hotkey_mixin.capture_active", lambda: True)
    HotkeyMixin.on_hotkey_triggered(host, "popupMainWindowKey")
    assert getattr(host, "_active_popup", None) is None
    assert host.pos() == main_home

    monkeypatch.setattr("ui.window.hotkey_mixin.capture_active", lambda: False)

    # MainWindow popped -> save_window_geometry records home pos, not cursor pos
    saved_win_cfgs: list[dict] = []
    monkeypatch.setattr(config, "save_window_config", saved_win_cfgs.append)
    HotkeyMixin.on_hotkey_triggered(host, "popupMainWindowKey")
    assert host.pos() != main_home
    host.save_window_geometry()
    assert saved_win_cfgs[-1]["x"] == main_home.x()
    assert saved_win_cfgs[-1]["y"] == main_home.y()
    host.dismiss_active_popup()

    # Floating window popped -> _save_floating_state records float_home, not cursor pos
    HotkeyMixin.on_hotkey_triggered(host, f"{FLOAT_POPUP_HOTKEY_PREFIX}wheel.hsv")
    assert w_wheel.pos() != float_home
    host._save_floating_state()
    from ui.panels import store
    loaded = store.load_floating_from(host.cfg)
    assert loaded["wheel.hsv"].rect[0] == float_home.x()
    assert loaded["wheel.hsv"].rect[1] == float_home.y()

    # Retiring popped floating window clears active popup state cleanly
    host.floating_windows().pop("wheel.hsv", None)
    host._retire_floating_window(w_wheel)
    assert host._active_popup is None


@pytest.mark.parametrize("target", [MAIN_POPUP_TARGET, "wheel.hsv"])
@pytest.mark.parametrize("pen", [False, True])
def test_popup_blocks_only_the_dismissing_gesture(qapp, monkeypatch, target, pen):
    watch = []
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", watch.append)
    host = _PopupHarness({"popupBlockOutsideClick": True})
    home = QPoint(40, 50)
    host.move(home)
    host.show()
    win = host if target == MAIN_POPUP_TARGET else _make_floating(
        host, target, QLabel("Wheel"), home)
    win.show()
    qapp.processEvents()
    screen = qapp.primaryScreen()
    center = screen.availableGeometry().center()
    assert host.toggle_popup_target(target, center)
    # The asynchronous watcher must not dismiss before Qt receives the press.
    assert True not in watch
    shield = next(s for s in host._active_popup.shield.windows if s.screen() == screen)
    assert shield.isVisible()
    assert not shield.mask().contains(shield.mapFromGlobal(center))
    outside = QPoint(10, 10)
    assert shield.mask().contains(outside)
    left = Qt.MouseButton.LeftButton

    def tablet(kind, pos):
        down = kind != QEvent.Type.TabletRelease
        event = QTabletEvent(kind, QPointingDevice.primaryPointingDevice(),
                             QPointF(pos), QPointF(shield.mapToGlobal(pos)),
                             0.5 if down else 0, 0, 0, 0, 0, 0,
                             Qt.KeyboardModifier.NoModifier, left,
                             left if down else Qt.MouseButton.NoButton)
        event.ignore()
        qapp.sendEvent(shield, event)
        assert event.isAccepted()

    if pen:
        tablet(QEvent.Type.TabletPress, outside)
    else:
        QTest.mousePress(shield, left, pos=outside)
    qapp.processEvents()
    assert host._active_popup is None
    assert win.pos() == home
    assert shield.isVisible()
    # Drag back through the former panel area before lifting.
    end = shield.mapFromGlobal(center)
    if pen:
        tablet(QEvent.Type.TabletMove, end)
        # A compatibility mouse release must not end a live pen stroke.
        QTest.mouseRelease(shield, left, pos=end)
        assert shield.isVisible()
        tablet(QEvent.Type.TabletRelease, end)
    else:
        QTest.mouseMove(shield, end)
        QTest.mouseRelease(shield, left, pos=end)
    assert not shield.isVisible()
    host.hide()


def test_popup_shield_follows_panel_and_leaves_shortcuts_alone(qapp, monkeypatch):
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", lambda _: None)
    monkeypatch.setattr(global_hotkeys, "_bound_mouse_names", {"popupMainWindowKey": "RightButton"})
    host = _PopupHarness({"popupBlockOutsideClick": True})
    center = qapp.primaryScreen().availableGeometry().center()
    host.toggle_popup_target(MAIN_POPUP_TARGET, center)
    shield = next(s for s in host._active_popup.shield.windows if s.screen() == qapp.primaryScreen())
    host.move(center + QPoint(20, 0))
    assert shield.mask().contains(shield.mapFromGlobal(center))
    assert not shield.mask().contains(shield.mapFromGlobal(host.frameGeometry().center()))
    QTest.mouseClick(shield, Qt.MouseButton.RightButton, pos=QPoint(10, 10))
    assert host._active_popup is not None
    host.picker_overlay.is_active = True
    QTest.mouseClick(shield, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
    host.picker_overlay.is_active = False
    assert host._active_popup is not None
    host.toggle_popup_target(MAIN_POPUP_TARGET)
    assert host._active_popup is None
    assert not shield.isVisible()
    host.toggle_popup_target(MAIN_POPUP_TARGET, center)
    shields = host._active_popup.shield.windows
    host.hide()
    assert not any(s.isVisible() for s in shields)


def test_popup_drag_across_screens_waits_for_matching_release(qapp, monkeypatch):
    # Model two hit targets even on a single-screen / offscreen platform.
    screen = qapp.primaryScreen()
    monkeypatch.setattr(QApplication, "screens", staticmethod(lambda: [screen, screen]))
    host = _PopupHarness({"popupBlockOutsideClick": True})
    host.toggle_popup_target(MAIN_POPUP_TARGET, screen.availableGeometry().center())
    first, second = host._active_popup.shield.windows
    outside = QPoint(10, 10)
    QTest.mousePress(first, Qt.MouseButton.LeftButton, pos=outside)
    assert host._active_popup is None
    assert first.isVisible() and second.isVisible()
    QTest.mouseRelease(second, Qt.MouseButton.MiddleButton, pos=outside)
    assert first.isVisible() and second.isVisible()
    QTest.mouseRelease(second, Qt.MouseButton.LeftButton, pos=outside)
    assert not first.isVisible() and not second.isVisible()
    host.hide()


def test_popup_suspends_shield_before_picker_snapshot(qapp):
    host = _PopupHarness({"popupBlockOutsideClick": True, "mouseHotkeyZoneFilter": False})
    host.toggle_popup_target(MAIN_POPUP_TARGET)
    shields = host._active_popup.shield.windows

    def start():
        assert not any(s.isVisible() for s in shields)
        host.picker_overlay.is_active = True

    host.picker_overlay.start = start
    host.on_hotkey_triggered("pickKey")
    host.picker_overlay.is_active = False
    host._on_picker_deactivated()
    assert any(s.isVisible() for s in shields)
    host.dismiss_active_popup()
    host.hide()
def test_outside_click_hook_ignores_bound_mouse_hotkeys(monkeypatch):
    import mouse as _mouse

    hooks = []
    monkeypatch.setattr(_mouse, "hook", lambda fn: hooks.append(fn) or fn)
    monkeypatch.setattr(_mouse, "unhook", lambda fn: hooks.remove(fn) if fn in hooks else None)
    monkeypatch.setattr(global_hotkeys, "_outside_click_handler", None)
    monkeypatch.setattr(global_hotkeys, "_bound_mouse_names", {"__float_popup__:wheel.hsv": "RightButton"})

    emitted: list[str] = []
    monkeypatch.setattr(
        global_hotkeys,
        "get_hotkey_signals",
        lambda: SimpleNamespace(mouseClicked=SimpleNamespace(emit=emitted.append)),
    )

    global_hotkeys.set_outside_click_watch_enabled(True)
    assert len(hooks) == 1
    cb = hooks[0]

    # RightButton is bound to a mouse hotkey -> must NOT emit mouseClicked
    cb(SimpleNamespace(event_type=_mouse.DOWN, button=_mouse.RIGHT))
    assert emitted == []

    # LeftButton DOWN and DOUBLE (pen tip tap) -> emit LeftButton
    cb(SimpleNamespace(event_type=_mouse.DOWN, button=_mouse.LEFT))
    cb(SimpleNamespace(event_type=_mouse.DOUBLE, button=_mouse.LEFT))
    assert emitted == ["LeftButton", "LeftButton"]

    # Side button X1 -> ignored by outside-click watcher
    cb(SimpleNamespace(event_type=_mouse.DOWN, button=_mouse.X))
    assert emitted == ["LeftButton", "LeftButton"]

    global_hotkeys.set_outside_click_watch_enabled(False)
    assert hooks == []


def test_settings_sidebar_popup_hotkeys_binding_and_persistence(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    kb_binds: list[tuple[str, str]] = []
    monkeypatch.setattr("core.global_hotkeys.unbind_all", lambda: None)
    monkeypatch.setattr(
        "core.global_hotkeys.bind_hotkey",
        lambda htype, val, **kw: (kb_binds.append((htype, val)) or True) if val else False,
    )
    monkeypatch.setattr("core.global_hotkeys.bind_mouse_hotkey", lambda *a: True)

    cfg = config.load_hotkey_config()
    host = _PopupHarness(cfg)
    sidebar = SettingsSidebar(host)
    sidebar.setVisible(False)
    sidebar.settingChanged.connect(host.on_settings_saved)
    host.settings_sidebar = sidebar

    # Initially 0 floating windows: main popup button is present, empty hint visible
    sidebar.refresh_floating_hotkeys_ui()
    assert not sidebar._lbl_popup_empty_hint.isHidden()
    assert sidebar._popup_hotkey_entries == {}

    assert cfg["popupBlockOutsideClick"] is False
    sidebar.cb_popup_block_click.click()
    assert host.cfg["popupBlockOutsideClick"] is True
    i18n.set_language(i18n.LANG_EN)
    try:
        sidebar.retranslate()
        assert sidebar.cb_popup_block_click.text().isascii()
        assert "stroke" in sidebar.cb_popup_block_click.toolTip()
        assert sidebar.cb_popup_block_click.isChecked()
    finally:
        i18n.set_language(i18n.LANG_ZH)
    sidebar.cb_popup_block_click.click()
    assert config.load_hotkey_config()["popupBlockOutsideClick"] is False

    # Bind main window popup hotkey
    sidebar.btn_popup_main._finish_capture("F5")
    assert host.cfg["popupMainWindowKey"] == "F5"
    assert ("popupMainWindowKey", "F5") in kb_binds

    # Open wheel + standalone LAB floats -> both appear in _popup_hotkey_entries
    w_wheel = _make_floating(host, "wheel.hsv", QLabel("Wheel"), QPoint(20, 20))
    w_lab = _make_floating(host, "lab.visualizer", _DummyLabPage(), QPoint(240, 20))
    w_wheel.show()
    w_lab.show()
    sidebar.refresh_floating_hotkeys_ui()
    assert sidebar._lbl_popup_empty_hint.isHidden()
    assert set(sidebar._popup_hotkey_entries) == {"wheel.hsv", "lab.visualizer"}

    # Bind & unbind popup_key for lab.visualizer
    kb_binds.clear()
    sidebar._popup_hotkey_entries["lab.visualizer"]["btn_popup"]._finish_capture("F8")
    assert config.get_floating_window_hotkeys(host.cfg, "lab.visualizer")["popup_key"] == "F8"
    assert (f"{FLOAT_POPUP_HOTKEY_PREFIX}lab.visualizer", "F8") in kb_binds

    sidebar._popup_hotkey_entries["lab.visualizer"]["btn_popup_none"].click()
    assert config.get_floating_window_hotkeys(host.cfg, "lab.visualizer")["popup_key"] == ""
    assert config.load_hotkey_config().get("floatingWindowHotkeys", {}).get("lab.visualizer") is None


def test_hidden_content_floating_window_is_excluded_from_hotkeys_and_popup(
    qapp, tmp_path, monkeypatch
):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    kb_binds: list[tuple[str, str]] = []
    monkeypatch.setattr("core.global_hotkeys.unbind_all", lambda: None)
    monkeypatch.setattr(
        "core.global_hotkeys.bind_hotkey",
        lambda htype, val, **kw: (kb_binds.append((htype, val)) or True) if val else False,
    )
    monkeypatch.setattr("core.global_hotkeys.bind_mouse_hotkey", lambda *a: True)

    cfg = config.load_hotkey_config()
    config.set_floating_window_hotkey_field(cfg, "sliders.rgb", "popup_key", "F9")
    host = _PopupHarness(cfg)
    sidebar = SettingsSidebar(host)
    sidebar.setVisible(False)
    host.settings_sidebar = sidebar

    rgb_widget = QLabel("RGB")
    w_rgb = _make_floating(host, "sliders.rgb", rgb_widget, QPoint(20, 20))
    # Simulate showSlidersRGB=False hiding the panel content inside the float
    rgb_widget.setVisible(False)
    w_rgb._resync_visibility()

    sidebar.refresh_floating_hotkeys_ui()
    assert sidebar.card_floating_hotkeys.isHidden()
    assert sidebar._popup_hotkey_entries == {}
    assert not sidebar._lbl_popup_empty_hint.isHidden()

    kb_binds.clear()
    host.update_hotkey_bindings()
    assert f"{FLOAT_POPUP_HOTKEY_PREFIX}sliders.rgb" not in dict(kb_binds)
    assert host.toggle_popup_target("sliders.rgb", cursor_pos=QPoint(300, 300)) is False

    # Re-enabling RGB makes it visible and eligible again
    rgb_widget.setVisible(True)
    w_rgb._resync_visibility()
    host.refresh_floating_panels_settings()
    assert not sidebar.card_floating_hotkeys.isHidden()
    assert "sliders.rgb" in sidebar._popup_hotkey_entries
    assert f"{FLOAT_POPUP_HOTKEY_PREFIX}sliders.rgb" in dict(kb_binds)


def test_settings_sidebar_flags_duplicate_hotkey_conflict(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr("core.global_hotkeys.unbind_all", lambda: None)
    monkeypatch.setattr("core.global_hotkeys.bind_hotkey", lambda *a, **kw: True)
    monkeypatch.setattr("core.global_hotkeys.bind_mouse_hotkey", lambda *a: True)

    cfg = config.load_hotkey_config()
    host = _PopupHarness(cfg)
    sidebar = SettingsSidebar(host)
    sidebar.setVisible(False)
    sidebar.settingChanged.connect(host.on_settings_saved)
    host.settings_sidebar = sidebar

    assert sidebar._lbl_hotkey_conflict.isHidden()
    assert sidebar._conflict_banner.isHidden()

    # Binding popupMainWindowKey to followMouseKey's default surfaces top banner + button highlight
    sidebar.btn_popup_main._finish_capture(cfg["followMouseKey"])
    assert not sidebar._lbl_hotkey_conflict.isHidden()
    assert not sidebar._conflict_banner.isHidden()
    assert cfg["followMouseKey"] in sidebar._lbl_hotkey_conflict.text()
    assert sidebar.btn_popup_main.property("hotkeyConflict") is True
    assert sidebar.btn_follow.property("hotkeyConflict") is True

    # Unbinding followMouseKey resolves the conflict and clears highlights
    sidebar.btn_follow_none.click()
    assert sidebar._lbl_hotkey_conflict.isHidden()
    assert sidebar._conflict_banner.isHidden()
    assert sidebar.btn_popup_main.property("hotkeyConflict") is False
    assert sidebar.btn_follow.property("hotkeyConflict") is False


def test_settings_sidebar_prompts_and_replaces_conflict_when_visible(qapp, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr("core.global_hotkeys.unbind_all", lambda: None)
    monkeypatch.setattr("core.global_hotkeys.bind_hotkey", lambda *a, **kw: True)
    monkeypatch.setattr("core.global_hotkeys.bind_mouse_hotkey", lambda *a: True)

    cfg = config.load_hotkey_config()
    host = _PopupHarness(cfg)
    host.show()
    sidebar = SettingsSidebar(host)
    sidebar.settingChanged.connect(host.on_settings_saved)
    host.settings_sidebar = sidebar
    sidebar.show()
    qapp.processEvents()

    replaced_calls: list[str] = []

    class _FakeBox:
        Icon = QMessageBox.Icon
        ButtonRole = QMessageBox.ButtonRole

        def __init__(self, *_args, **_kwargs):
            self._buttons = []
            self._clicked = None

        def setIcon(self, *_args):
            pass

        def setWindowTitle(self, title):
            replaced_calls.append(title)

        def setTextFormat(self, *_args):
            pass

        def setText(self, text):
            replaced_calls.append(text)

        def addButton(self, label, _role):
            btn = SimpleNamespace(label=label)
            self._buttons.append(btn)
            return btn

        def exec(self):
            # Click "替换绑定" (first button)
            self._clicked = self._buttons[0]
            return 0

        def clickedButton(self):
            return self._clicked

    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox", _FakeBox)
    follow_key = sidebar.btn_follow.val
    sidebar.btn_popup_main._finish_capture(follow_key)

    assert replaced_calls and "快捷键冲突" in replaced_calls[0]
    assert host.cfg["popupMainWindowKey"] == follow_key
    assert host.cfg["followMouseKey"] == ""
    assert sidebar.btn_follow.val == ""
    assert sidebar._conflict_banner.isHidden()
    sidebar.hide()
    host.hide()


def test_picker_activation_hides_popup_shield_and_deactivation_restores_it(qapp):
    host = _PopupHarness({"popupBlockOutsideClick": True})
    host.toggle_popup_target(MAIN_POPUP_TARGET)
    shields = host._active_popup.shield.windows
    assert any(shield.isVisible() for shield in shields)

    host._on_picker_activated()
    assert not any(shield.isVisible() for shield in shields)

    host.picker_overlay.is_active = False
    host._on_picker_deactivated()
    assert any(shield.isVisible() for shield in shields)
    host.dismiss_active_popup()
    host.hide()
def test_popup_shield_disarm_handles_a_destroyed_target(qapp):
    from PyQt6 import sip
    from ui.window.popup_shield import PopupClickShield

    host = _PopupHarness({"popupBlockOutsideClick": True})
    target = QWidget()
    target.resize(80, 80)
    shield = PopupClickShield(host, target)
    sip.delete(target)

    shield.disarm()

    assert shield._target is None
    qapp.processEvents()
    host.hide()


def test_popup_shield_does_not_swallow_clicks_on_an_active_menu(qapp, monkeypatch):
    from PyQt6.QtWidgets import QMenu

    host = _PopupHarness({"popupBlockOutsideClick": True})
    host.toggle_popup_target(MAIN_POPUP_TARGET)
    shield = next(
        window for window in host._active_popup.shield.windows
        if window.screen() == qapp.primaryScreen()
    )
    outside = QPoint(10, 10)
    global_pos = shield.mapToGlobal(outside)
    menu = QMenu()
    menu.addAction("Item")
    menu.setGeometry(QRect(global_pos.x() - 100, global_pos.y() - 100, 200, 200))
    menu.show()
    monkeypatch.setattr(QApplication, "activePopupWidget", staticmethod(lambda: menu))

    host._active_popup.shield.refresh()
    assert not shield.mask().contains(outside)
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress, QPointF(outside), QPointF(global_pos),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(shield, event)

    assert not event.isAccepted()
    assert host._active_popup is not None
    menu.hide()
    menu.deleteLater()
    host.dismiss_active_popup()
    host.hide()


def test_popup_rapid_toggle_with_animations_leaves_no_stale_state(qapp, monkeypatch):
    from ui.panels import transitions

    transitions.set_animations_enabled_for_test(True)
    prev_mode = transitions.get_animation_mode()
    transitions.set_animation_mode("standard")
    host = _PopupHarness({"popupBlockOutsideClick": False})
    home = QPoint(40, 60)
    host.move(home)
    host.show()
    qapp.processEvents()
    try:
        screen = QApplication.primaryScreen()
        geom = screen.availableGeometry()
        pt1 = QPoint(geom.x() + geom.width() // 2, geom.y() + geom.height() // 2)
        pt2 = QPoint(geom.x() + geom.width() // 3, geom.y() + geom.height() // 3)
        monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: pt1))
        assert host.toggle_popup_target(MAIN_POPUP_TARGET) is True
        assert host.isVisible()
        assert host.pos() == QPoint(pt1.x() - host.width() // 2, pt1.y() - host.height() // 2)

        assert host.dismiss_active_popup(restore_pos=True) is True
        assert host.pos() == home
        assert host.isVisible()

        monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: pt2))
        assert host.toggle_popup_target(MAIN_POPUP_TARGET) is True
        assert host.pos() == QPoint(pt2.x() - host.width() // 2, pt2.y() - host.height() // 2)

        assert host.dismiss_active_popup(restore_pos=True) is True
        assert host.pos() == home

        # Drive active animations deterministically instead of relying on QUnifiedTimer wall time.
        anim = getattr(host, "_reveal_opacity_anim", None)
        assert anim is not None
        anim.setCurrentTime(anim.duration())
        for ghost in list(transitions._ACTIVE_GHOSTS):
            ghost_anim = getattr(ghost, "_anim", None)
            if ghost_anim is not None:
                ghost_anim.setCurrentTime(ghost_anim.duration())
        qapp.processEvents()
        assert abs(host.windowOpacity() - 1.0) < 0.02
        assert getattr(host, "_reveal_opacity_anim", None) is None
        assert list(transitions._ACTIVE_GHOSTS) == []
    finally:
        for ghost in list(transitions._ACTIVE_GHOSTS):
            try:
                ghost.stop()
            except Exception:
                pass
        transitions.cancel_window_animations(host, restore_opacity=1.0)
        transitions.set_animations_enabled_for_test(None)
        transitions.set_animation_mode(prev_mode)
        host.hide()
        host.deleteLater()


def test_popup_shield_excludes_taskbar_and_disposes_on_tray_menu(qapp, monkeypatch):
    """PopupClickShield must not cover the taskbar strip and must tear down on tray menu show."""
    from PyQt6.QtWidgets import QMenu

    screen = qapp.primaryScreen()
    full_rect = QRect(0, 0, 1920, 1080)
    avail_rect = QRect(0, 0, 1920, 1032)  # 48px docked taskbar at bottom
    monkeypatch.setattr(screen, "geometry", lambda: full_rect)
    monkeypatch.setattr(screen, "availableGeometry", lambda: avail_rect)

    host = _PopupHarness({"popupBlockOutsideClick": True})
    host.tray_icon = SimpleNamespace(setContextMenu=lambda _m: None)
    host._build_tray_menu()
    host.show()
    qapp.processEvents()

    assert host.toggle_popup_target(MAIN_POPUP_TARGET, avail_rect.center()) is True
    shield = next(w for w in host._active_popup.shield.windows if w.screen() == screen)
    assert shield.isVisible()

    # The bottom taskbar / system-tray zone must stay uncovered by the shield.
    tray_pt = QPoint(1880, 1060)
    covered = shield.geometry().contains(tray_pt) and (
        shield.mask().isEmpty() or shield.mask().contains(shield.mapFromGlobal(tray_pt))
    )
    assert not covered, "PopupClickShield must not cover the taskbar / system tray strip"

    # Right-clicking the tray icon opens tray_menu (aboutToShow): active popup
    # and its shield must dismiss/dispose immediately so the menu stays clickable.
    assert isinstance(host.tray_menu, QMenu)
    host.tray_menu.aboutToShow.emit()
    qapp.processEvents()
    assert host._active_popup is None
    assert not shield.isVisible()
    host.hide()


def test_popup_shield_disarm_handles_nobutton_tablet_release_leave_proximity_and_tray(
    qapp, monkeypatch
):
    """A disarming shield must never strand the user with a 30s unmasked screen overlay."""
    host = _PopupHarness({"popupBlockOutsideClick": True})
    host.tray_icon = SimpleNamespace(setContextMenu=lambda _m: None)
    host._build_tray_menu()
    host.show()
    qapp.processEvents()

    screen = qapp.primaryScreen()
    center = screen.availableGeometry().center()
    outside = QPoint(10, 10)

    def _tablet(window, kind, pos, button, buttons):
        event = QTabletEvent(
            kind,
            QPointingDevice.primaryPointingDevice(),
            QPointF(pos),
            QPointF(window.mapToGlobal(pos)),
            0.5 if kind != QEvent.Type.TabletRelease else 0.0,
            0, 0, 0, 0, 0,
            Qt.KeyboardModifier.NoModifier,
            button,
            buttons,
        )
        event.ignore()
        qapp.sendEvent(window, event)
        return event

    from PyQt6 import sip

    # 1) Pen barrel-button press (RightButton) followed by Qt6 Windows TabletRelease(NoButton).
    assert host.toggle_popup_target(MAIN_POPUP_TARGET, center) is True
    shield = next(w for w in host._active_popup.shield.windows if w.screen() == screen)
    _tablet(shield, QEvent.Type.TabletPress, outside,
            Qt.MouseButton.RightButton, Qt.MouseButton.RightButton)
    qapp.processEvents()
    assert host._active_popup is None
    assert not sip.isdeleted(shield) and shield.isVisible()
    _tablet(shield, QEvent.Type.TabletRelease, outside,
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton)
    qapp.processEvents()
    assert sip.isdeleted(shield) or not shield.isVisible(), (
        "TabletRelease(NoButton) must close a pending pen release"
    )

    # 2) Pen leaves digitizer proximity without delivering TabletRelease -> fail open.
    assert host.toggle_popup_target(MAIN_POPUP_TARGET, center) is True
    shield2 = next(w for w in host._active_popup.shield.windows if w.screen() == screen)
    _tablet(shield2, QEvent.Type.TabletPress, outside,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert not sip.isdeleted(shield2) and shield2.isVisible()
    _tablet(shield2, QEvent.Type.TabletLeaveProximity, outside,
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton)
    qapp.processEvents()
    assert sip.isdeleted(shield2) or not shield2.isVisible(), (
        "TabletLeaveProximity must dispose a disarming pen shield"
    )

    # 3) A lingering disarming shield must be torn down when tray_menu opens.
    assert host.toggle_popup_target(MAIN_POPUP_TARGET, center) is True
    shield3 = next(w for w in host._active_popup.shield.windows if w.screen() == screen)
    QTest.mousePress(shield3, Qt.MouseButton.LeftButton, pos=outside)
    qapp.processEvents()
    assert host._active_popup is None
    assert not sip.isdeleted(shield3) and shield3.isVisible()
    host.tray_menu.aboutToShow.emit()
    qapp.processEvents()
    assert sip.isdeleted(shield3) or not shield3.isVisible(), (
        "Opening tray_menu must dispose lingering disarming shields"
    )
    host.hide()


def test_popup_shield_auto_refreshes_mask_when_in_panel_menu_opens(qapp):
    """Showing an in-panel QMenu while PopupClickShield is active must punch a hole automatically."""
    from PyQt6.QtWidgets import QMenu

    host = _PopupHarness({"popupBlockOutsideClick": True})
    center = qapp.primaryScreen().availableGeometry().center()
    host.toggle_popup_target(MAIN_POPUP_TARGET, center)
    shield = next(
        w for w in host._active_popup.shield.windows
        if w.screen() == qapp.primaryScreen()
    )
    menu = QMenu(host)
    menu.addAction("Copy")
    menu_pos = shield.mapToGlobal(QPoint(40, 40))
    menu.popup(menu_pos)
    qapp.processEvents()
    menu_center = shield.mapFromGlobal(menu.frameGeometry().center())
    assert not shield.mask().contains(menu_center), (
        "PopupClickShield must automatically carve out a newly opened QMenu"
    )
    menu.close()
    menu.deleteLater()
    qapp.processEvents()
    host.dismiss_active_popup()
    host.hide()


def test_focus_guard_skips_popup_menus_and_popup_shield(qapp, monkeypatch):
    """Stylus events on QMenu / PopupClickShield must not restore focus and close menus."""
    from PyQt6.QtWidgets import QMenu
    from ui.window import layout as layout_mod
    from ui.window.popup_shield import _ShieldWindow

    calls = []

    class _RecGuard:
        def capture(self):
            calls.append("capture")
            return True

        def capture_drawing_app_fallback(self):
            calls.append("fallback")

        def restore(self):
            calls.append("restore")

    monkeypatch.setattr(layout_mod, "focus_guard", _RecGuard())

    class _FilterHost(layout_mod.LayoutMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {}
            self.resizing = False
            self._slider_pen_up = None
            self._slider_pen_down = None

        def _slider_pen_release(self, _w, _ev):
            return False

        def _is_slider_pen_mouse_echo(self, _w, _ev):
            return False

        def _maybe_handle_local_view_tablet(self, _ev):
            return False

    host = _FilterHost()
    menu = QMenu(host)
    menu.addAction("Quit")
    shield_win = _ShieldWindow(host)

    for widget in (menu, shield_win):
        for kind in (QEvent.Type.TabletPress, QEvent.Type.TabletRelease):
            ev = QTabletEvent(
                kind,
                QPointingDevice.primaryPointingDevice(),
                QPointF(5, 5),
                QPointF(5, 5),
                0.5 if kind == QEvent.Type.TabletPress else 0.0,
                0, 0, 0, 0, 0,
                Qt.KeyboardModifier.NoModifier,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton if kind == QEvent.Type.TabletPress else Qt.MouseButton.NoButton,
            )
            host.eventFilter(widget, ev)

    assert calls == [], f"focus_guard must not run for QMenu or _ShieldWindow, got {calls}"
    menu.deleteLater()
    shield_win.deleteLater()
    host.deleteLater()

