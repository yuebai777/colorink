"""Tests for the redesigned interactive theme-color point picker workflow.

Covers:
1. Mixed-DPI multi-monitor snapshot sampling math.
2. ThemePointPickerSession interaction (left-click confirm, right-click/Esc
   cancel, Cancel button hit-test, arrow-key micro-nudge, wheel zoom,
   top-edge HUD auto-dodge, ApplicationDeactivate auto-cancel).
3. AppearancePanelMixin lifecycle & 2nd-order guards (swatch/disabled sync UI,
   per-app vs global writes, MainWindow visibility preservation, grayscale
   overlay pause/resume, global brush picker mutual exclusion, foreground
   tracker & hotkey guards, obscured-point sync protection).
"""
from __future__ import annotations

import types
import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPixmap, QWheelEvent
from PyQt6.QtWidgets import QApplication, QWidget

from core.config import get_app_appearance_override


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app
from ui.settings_sidebar import SettingsSidebar
from ui.settings_window import SettingsWindow
from ui.theme_point_picker import (
    ScreenSnapshot,
    ThemePickContext,
    ThemePointPickerSession,
    rgb_to_hex,
    sample_snapshot_grid,
    sample_snapshot_pixel,
)


def _make_snapshot(
    geo: QRect,
    dpr: float,
    fill: tuple[int, int, int],
    pixels: dict[tuple[int, int], tuple[int, int, int]] | None = None,
    screen_index: int = 0,
) -> ScreenSnapshot:
    pw = max(1, int(round(geo.width() * dpr)))
    ph = max(1, int(round(geo.height() * dpr)))
    img = QImage(pw, ph, QImage.Format.Format_RGB32)
    img.fill(QColor(*fill))
    for (px, py), rgb in (pixels or {}).items():
        if 0 <= px < pw and 0 <= py < ph:
            img.setPixelColor(px, py, QColor(*rgb))
    pix = QPixmap.fromImage(img)
    pix.setDevicePixelRatio(dpr)
    return ScreenSnapshot(
        geometry=QRect(geo),
        dpr=dpr,
        image=img,
        pixmap=pix,
        screen_index=screen_index,
    )


def _make_context(target: str = "bar", **overrides) -> ThemePickContext:
    kwargs = dict(
        target=target,
        target_label="边框颜色" if target == "bar" else "背景颜色",
        scope_label="SAI2",
        guidance_text="点击绘画软件的标题栏或边框区域",
        current_bar_hex="#2c2c2c",
        current_bg_hex="#3c3c3c",
        existing_point=(120, 80),
        other_point=(220, 180),
        other_label="背景点",
    )
    kwargs.update(overrides)
    return ThemePickContext(**kwargs)


# ── 1. Multi-DPI sampling math ──────────────────────────────────────────────


def test_mixed_dpi_dual_monitor_sampling_exact_pixels(qapp):
    # Primary monitor: logical 1000x600 @ 150% -> physical 1500x900
    # Secondary Cintiq: logical (1000, 0, 800, 600) @ 100% -> physical 800x600
    snap1 = _make_snapshot(
        QRect(0, 0, 1000, 600),
        dpr=1.5,
        fill=(30, 30, 30),
        pixels={(150, 300): (12, 34, 56)},  # logical (100, 200)
        screen_index=0,
    )
    snap2 = _make_snapshot(
        QRect(1000, 0, 800, 600),
        dpr=1.0,
        fill=(40, 40, 40),
        pixels={(45, 75): (210, 120, 60)},  # logical (1045, 75)
        screen_index=1,
    )
    snaps = [snap1, snap2]

    assert sample_snapshot_pixel(snaps, QPoint(100, 200)) == (12, 34, 56)
    assert sample_snapshot_pixel(snaps, QPoint(1045, 75)) == (210, 120, 60)

    grid = sample_snapshot_grid(snaps, QPoint(1045, 75), radius=1)
    assert grid is not None
    assert len(grid) == 3 and len(grid[0]) == 3
    assert grid[1][1] == (210, 120, 60)


# ── 2. ThemePointPickerSession interactive behavior ─────────────────────────


def test_session_left_click_confirms_exact_point_and_color(qapp):
    snap = _make_snapshot(
        QRect(0, 0, 800, 600),
        dpr=1.0,
        fill=(45, 48, 52),
        pixels={(250, 300): (0x2A, 0x5B, 0x8C)},
    )
    session = ThemePointPickerSession()
    picked: list[tuple[int, int, str]] = []
    canceled: list[bool] = []
    session.pointPicked.connect(lambda x, y, h: picked.append((x, y, h)))
    session.canceled.connect(lambda: canceled.append(True))

    assert session.start(_make_context(), snapshots=[snap], initial_pos=QPoint(200, 300))
    assert session.is_active
    assert len(session.canvases) == 1
    canvas = session.canvases[0]
    canvas.repaint()
    qapp.processEvents()

    # Move to (250, 300) and left-click
    move_ev = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(250, 300),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    canvas.mouseMoveEvent(move_ev)
    assert session.current_rgb == (0x2A, 0x5B, 0x8C)

    press_ev = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(250, 300),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    canvas.mousePressEvent(press_ev)

    assert not session.is_active
    assert picked == [(250, 300, "#2a5b8c")]
    assert canceled == []


def test_session_hud_banner_auto_dodges_top_title_bar_zone(qapp):
    snap = _make_snapshot(QRect(0, 0, 1000, 700), dpr=1.0, fill=(32, 32, 32))
    session = ThemePointPickerSession()
    assert session.start(_make_context(), snapshots=[snap], initial_pos=QPoint(500, 400))
    try:
        canvas = session.canvases[0]
        banner_normal, _ = canvas._banner_rect_and_cancel(QPoint(500, 400))
        banner_dodged, _ = canvas._banner_rect_and_cancel(QPoint(500, 20))
        # Normally near top; when cursor enters top title-bar zone, jumps near bottom
        assert banner_normal.top() < 100
        assert banner_dodged.top() > 500
    finally:
        session.cancel()


def test_session_cancel_button_click_esc_right_click_and_app_deactivate(qapp):
    snap = _make_snapshot(QRect(0, 0, 900, 600), dpr=1.0, fill=(40, 40, 40))

    # 1) Clicking the banner's Cancel pill cancels instead of picking
    session = ThemePointPickerSession()
    picked, canceled = [], []
    session.pointPicked.connect(lambda x, y, h: picked.append((x, y, h)))
    session.canceled.connect(lambda: canceled.append(True))
    assert session.start(_make_context(), snapshots=[snap], initial_pos=QPoint(450, 350))
    canvas = session.canvases[0]
    canvas.repaint()
    qapp.processEvents()
    cancel_center = canvas._cancel_rect.center()
    assert not canvas._cancel_rect.isEmpty()
    canvas.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            cancel_center,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert not session.is_active
    assert picked == [] and canceled == [True]

    # 2) Esc key cancels
    canceled.clear()
    assert session.start(_make_context(), snapshots=[snap], initial_pos=QPoint(450, 350))
    session.canvases[0].keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    )
    assert not session.is_active
    assert canceled == [True]

    # 3) Right-click cancels
    canceled.clear()
    assert session.start(_make_context(), snapshots=[snap], initial_pos=QPoint(450, 350))
    session.canvases[0].mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(450, 350),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert not session.is_active
    assert canceled == [True]

    # 4) ApplicationDeactivate ignores immediate launch bounce, cancels after grace
    canceled.clear()
    assert session.start(_make_context(), snapshots=[snap], initial_pos=QPoint(450, 350))
    session.eventFilter(session.canvases[0], QEvent(QEvent.Type.WindowActivate))
    session.eventFilter(qapp, QEvent(QEvent.Type.ApplicationDeactivate))
    assert session.is_active  # launch-time focus bounce ignored within grace window

    session._deactivate_grace_sec = 0.0
    session.eventFilter(qapp, QEvent(QEvent.Type.ApplicationDeactivate))
    assert not session.is_active
    assert canceled == [True]


def test_session_arrow_nudge_zoom_and_enter_confirm(qapp):
    snap = _make_snapshot(
        QRect(0, 0, 800, 600),
        dpr=1.0,
        fill=(20, 20, 20),
        pixels={(311, 290): (0xAA, 0xBB, 0xCC)},
    )
    session = ThemePointPickerSession()
    picked = []
    session.pointPicked.connect(lambda x, y, h: picked.append((x, y, h)))
    assert session.start(_make_context(), snapshots=[snap], initial_pos=QPoint(300, 300))
    canvas = session.canvases[0]

    # Wheel zoom up & clamp
    z0 = session.zoom
    canvas.wheelEvent(
        QWheelEvent(
            QPointF(300, 300),
            QPointF(300, 300),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
    )
    assert session.zoom == z0 + 2

    # Shift+Right (+10), Right (+1), Shift+Up (-10) -> (311, 290)
    canvas.keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    )
    canvas.keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
    )
    canvas.keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.ShiftModifier)
    )
    assert session.current_pos == QPoint(311, 290)
    assert session.current_rgb == (0xAA, 0xBB, 0xCC)

    canvas.keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
    )
    assert not session.is_active
    assert picked == [(311, 290, "#aabbcc")]


def test_session_empty_snapshots_cancels_cleanly(qapp):
    session = ThemePointPickerSession()
    canceled = []
    session.canceled.connect(lambda: canceled.append(True))
    assert session.start(_make_context(), snapshots=[]) is False
    assert not session.is_active
    assert canceled == [True]


# ── 3. AppearancePanelMixin & 2nd-order system integration ──────────────────


class _FakeOverlayCtrl:
    def __init__(self, active: bool = False) -> None:
        self.is_active = active
        self.calls: list[bool] = []

    def set_active(self, active: bool) -> bool:
        self.is_active = bool(active)
        self.calls.append(self.is_active)
        return True


class _FakeBrushPicker:
    def __init__(self, active: bool = False) -> None:
        self.is_active = active
        self.stopped = 0

    def stop(self) -> None:
        self.is_active = False
        self.stopped += 1


class _StubMainWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.cfg: dict = {}
        self._active_theme_app: str | None = None
        self._appearance_preview_app: str | None = None
        self._theme_pick_hiding: bool = False
        self.picker_overlay = _FakeBrushPicker(active=True)
        self.grayscale_overlay = _FakeOverlayCtrl(active=True)
        self.region_grayscale_overlay = _FakeOverlayCtrl(active=False)

    def set_appearance_preview_app(self, app_id: str | None) -> None:
        self._appearance_preview_app = app_id

    def update_window_flags(self) -> None:
        pass

    def update_no_focus_policies(self) -> None:
        pass


@pytest.fixture
def appearance_env(qapp, monkeypatch):
    import core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "save_hotkey_config", lambda cfg: None)
    main_win = _StubMainWindow()
    main_win.show()
    qapp.processEvents()
    sidebar = SettingsSidebar(main_win)
    sidebar._theme_pick_capture_delay_ms = 0
    settings_win = SettingsWindow(main_win, sidebar)
    main_win.settings_window = settings_win
    settings_win.show_near_main_window()
    qapp.processEvents()
    yield main_win, sidebar, settings_win
    sidebar.cancel_eyedropper_pick()
    settings_win.hide()
    settings_win.deleteLater()
    main_win.hide()
    main_win.deleteLater()


@pytest.mark.parametrize(("language", "unset"), [("zh", "未设定"), ("en", "Not set")])
def test_eyedropper_row_shows_swatch_and_disables_sync_until_set(appearance_env, qapp, monkeypatch, language, unset):
    from core import i18n

    monkeypatch.setattr(i18n, "_current_language", language)
    main_win, sidebar, _ = appearance_env
    sidebar.combo_theme.setCurrentIndex(sidebar.combo_theme.findData("eyedropper"))
    sidebar.save_settings()
    qapp.processEvents()

    assert not sidebar._eye_row_bar.isHidden()
    assert not sidebar._eye_hint_lbl.isHidden()
    assert not sidebar._eye_btn_sync_bar.isEnabled()
    assert sidebar._eye_lbl_bar.text() == unset

    sidebar._eye_target = "bar"
    sidebar._on_eyedropper_point_picked(146, 408, hex_color="#2a2d34")
    assert sidebar._eye_btn_sync_bar.isEnabled()
    assert "#2A2D34" in sidebar._eye_lbl_bar.text()
    assert "(146, 408)" in sidebar._eye_lbl_bar.text()
    assert "#2a2d34" in sidebar._eye_swatch_bar.styleSheet().lower()


def test_interactive_pick_suspends_and_restores_all_surfaces_per_app(appearance_env, qapp):
    main_win, sidebar, settings_win = appearance_env
    sidebar.cb_per_app_appearance.setChecked(True)
    idx = sidebar.combo_appearance_target.findData("sai")
    sidebar.combo_appearance_target.setCurrentIndex(idx)
    sidebar.combo_theme.setCurrentIndex(sidebar.combo_theme.findData("eyedropper"))
    sidebar.save_settings()
    qapp.processEvents()

    snap = _make_snapshot(
        QRect(0, 0, 800, 600),
        dpr=1.0,
        fill=(60, 64, 70),
        pixels={(180, 220): (0x33, 0x44, 0x55)},
    )
    sidebar._theme_pick_capture_fn = lambda: [snap]

    sidebar.start_eyedropper_pick("bar")
    qapp.processEvents()

    # While picking: MainWindow + SettingsWindow hidden, grayscale paused,
    # global brush picker stopped, foreground guard armed, preview preserved!
    assert main_win._theme_pick_hiding is True
    assert not main_win.isVisible()
    assert not settings_win.isVisible()
    assert main_win._appearance_preview_app == "sai"
    assert main_win.picker_overlay.stopped == 1
    assert main_win.grayscale_overlay.is_active is False
    assert sidebar._theme_picker_session.is_active

    # Re-entrancy guard: second call while active is ignored
    prev_session = sidebar._theme_picker_session
    sidebar.start_eyedropper_pick("bg")
    assert sidebar._theme_picker_session is prev_session

    # Confirm at (180, 220)
    sidebar._theme_picker_session._on_cursor_moved(QPoint(180, 220))
    sidebar._theme_picker_session.confirm_current()
    qapp.processEvents()

    # After pick: SAI override updated (not global), everything restored cleanly!
    override = get_app_appearance_override(sidebar.cfg, "sai")
    assert override["dropperPointBar"] == {"x": 180, "y": 220}
    assert override["dropperColorBar"] == "#334455"
    assert "uiThemeDropperPointBar" not in sidebar.cfg
    assert "uiThemeDropperColorBar" not in sidebar.cfg

    assert main_win._theme_pick_hiding is False
    assert main_win.isVisible()
    assert settings_win.isVisible()
    assert main_win._appearance_preview_app == "sai"
    assert main_win.grayscale_overlay.is_active is True
    assert sidebar._eye_btn_set_bar.isEnabled()


def test_interactive_pick_cancel_leaves_config_untouched_and_restores(appearance_env, qapp):
    main_win, sidebar, settings_win = appearance_env
    sidebar.combo_theme.setCurrentIndex(sidebar.combo_theme.findData("eyedropper"))
    sidebar.cfg["uiThemeDropperPointBg"] = {"x": 50, "y": 60}
    sidebar.cfg["uiThemeDropperColorBg"] = "#445566"
    sidebar.save_settings()
    qapp.processEvents()

    snap = _make_snapshot(QRect(0, 0, 800, 600), dpr=1.0, fill=(250, 10, 10))
    sidebar._theme_pick_capture_fn = lambda: [snap]

    sidebar.start_eyedropper_pick("bg")
    qapp.processEvents()
    assert sidebar._theme_picker_session.is_active

    sidebar._theme_picker_session.cancel()
    qapp.processEvents()

    assert sidebar.cfg["uiThemeDropperPointBg"] == {"x": 50, "y": 60}
    assert sidebar.cfg["uiThemeDropperColorBg"] == "#445566"
    assert main_win._theme_pick_hiding is False
    assert main_win.isVisible()
    assert settings_win.isVisible()
    assert main_win.grayscale_overlay.is_active is True


def test_foreground_tracker_and_hotkeys_respect_theme_pick_guard():
    from ui.window.hotkey_mixin import HotkeyMixin
    from ui.window.picker_actions import PickerActionsMixin

    # 1) check_foreground_window returns immediately when _theme_pick_hiding is True
    dummy_fg = types.SimpleNamespace(
        _qr_scan_hiding=False,
        _theme_pick_hiding=True,
        cfg={"onlyShowInCsp": True},
    )
    # If guard didn't return early, accessing win32gui / missing attrs would fail or run
    PickerActionsMixin.check_foreground_window(dummy_fg)

    # 2) Hotkeys for pickKey / grayscale are ignored while theme picking is active
    started = []
    dummy_hk = types.SimpleNamespace(
        _theme_pick_hiding=True,
        cfg={},
        picker_overlay=types.SimpleNamespace(
            is_active=False,
            start=lambda: started.append("pick"),
            stop=lambda: started.append("stop"),
        ),
        toggle_fullscreen_grayscale=lambda: started.append("fs_gs"),
        toggle_region_grayscale=lambda: started.append("reg_gs"),
    )
    HotkeyMixin.on_hotkey_triggered(dummy_hk, "pickKey")
    HotkeyMixin.on_hotkey_triggered(dummy_hk, "grayscaleFilterKey")
    HotkeyMixin.on_hotkey_triggered(dummy_hk, "regionGrayscaleKey")
    assert started == []
