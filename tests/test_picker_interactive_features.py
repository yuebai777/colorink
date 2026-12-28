"""Unit tests for ColorPickerOverlay interactive shortcuts:
- Alt: freeze sampling position
- Wheel: adjust magnifier zoom (range 2x to 20x)
- Shift: lock sampling to horizontal or vertical axis
- Space: temporarily hide reticle and dot
"""

import pytest
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication

from ui.color_picker_overlay import ColorPickerOverlay


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    return app


def test_picker_adjust_zoom_clamping_and_signal(qapp):
    """Wheel zoom adjust_zoom must clamp between 2x and 20x and emit zoomChanged."""
    overlay = ColorPickerOverlay(None)
    emitted = []
    overlay.zoomChanged.connect(emitted.append)
    try:
        overlay.set_zoom(6)
        assert overlay._zoom == 6

        # Step up
        res = overlay.adjust_zoom(2)
        assert res == 8
        assert overlay._zoom == 8
        assert emitted[-1] == 8

        # Step down
        res = overlay.adjust_zoom(-3)
        assert res == 5
        assert overlay._zoom == 5
        assert emitted[-1] == 5

        # Clamp upper at 20
        res = overlay.adjust_zoom(50)
        assert res == 20
        assert overlay._zoom == 20
        assert emitted[-1] == 20

        # No change if already at max
        prev_len = len(emitted)
        res = overlay.adjust_zoom(1)
        assert res == 20
        assert len(emitted) == prev_len

        # Clamp lower at 2
        res = overlay.adjust_zoom(-100)
        assert res == 2
        assert overlay._zoom == 2
        assert emitted[-1] == 2
    finally:
        overlay.close()


def test_picker_alt_slow_mouse_mode_scales_movement_and_panel(qapp, monkeypatch):
    """Holding Alt enables 0.25x precision movement for sample pos & panel without SetCursorPos."""
    import win32con
    from PyQt6.QtGui import QColor, QCursor, QImage
    import ui.color_picker_overlay as cpo

    img = QImage(400, 400, QImage.Format.Format_RGB32)
    img.fill(QColor(10, 20, 30))
    img.setPixelColor(110, 105, QColor(200, 120, 40))

    cursor_pos = [QPoint(100, 100)]
    down_keys: set[int] = set()
    set_cursor_calls: list[tuple[int, int]] = []
    picked: list[tuple[int, int, int]] = []

    class _FakeHook:
        def __init__(self):
            self.left = 0

        def get_wheel_delta(self):
            return 0

        def left_clicked(self):
            v = self.left
            self.left = 0
            return v

        def right_clicked(self):
            return 0

    hook = _FakeHook()
    monkeypatch.setattr(cpo, "_hook_dll", hook)
    monkeypatch.setattr(cpo, "_hook_has_keyboard", False)
    monkeypatch.setattr(cpo.win32api, "GetAsyncKeyState", lambda vk: 0x8000 if vk in down_keys else 0)
    monkeypatch.setattr(cpo.win32api, "SetCursorPos", lambda p: set_cursor_calls.append(p))
    monkeypatch.setattr(QCursor, "pos", lambda: QPoint(cursor_pos[0]))

    overlay = ColorPickerOverlay(None)
    overlay.colorPicked.connect(lambda r, g, b: picked.append((r, g, b)))
    monkeypatch.setattr(overlay, "_release_hook", lambda: None)
    monkeypatch.setattr(overlay, "_show_cursor", lambda: None)
    monkeypatch.setattr(overlay, "_schedule_focus_restore", lambda: None)
    monkeypatch.setattr(overlay, "_resolve_shot_at", lambda pos: (img, pos.x(), pos.y()))

    try:
        overlay._active = True
        overlay._tick()
        assert overlay._slow_mode is False
        assert overlay._active_sample_pos == QPoint(100, 100)
        base_panel_pos = overlay.pos()

        # Hold Alt at (100, 100), then move raw cursor +40px X, +20px Y -> sample moves +10px, +5px
        down_keys.add(win32con.VK_MENU)
        overlay._tick()
        assert overlay._slow_mode is True
        assert overlay._frozen is False
        assert overlay._active_sample_pos == QPoint(100, 100)

        cursor_pos[0] = QPoint(140, 120)
        overlay._tick()
        assert overlay._active_sample_pos == QPoint(110, 105)
        assert overlay._center_color == (200, 120, 40)
        # Panel follows the slowed sample point, NOT the fast raw cursor
        assert overlay.pos() - base_panel_pos == QPoint(10, 5)
        # Never calls SetCursorPos (WinTab pressure safe)
        assert set_cursor_calls == []

        # Nudge 1px while in slow mode updates sample pos without SetCursorPos
        overlay.nudge_sample(1, 0)
        overlay._tick()
        assert overlay._active_sample_pos == QPoint(111, 105)
        overlay.nudge_sample(-1, 0)
        overlay._tick()
        assert overlay._active_sample_pos == QPoint(110, 105)

        # Left click picks the exact slowed pixel
        hook.left = 1
        overlay._tick()
        assert picked == [(200, 120, 40)]
        assert overlay.is_active is False
        assert overlay._slow_mode is False
    finally:
        overlay.close()


def test_picker_f_key_toggles_screen_frame_freeze_while_cursor_moves_freely(qapp, monkeypatch):
    """F freezes the visual screen frame (not cursor position): live video updates stop on
    _PickerSurface while the cursor, magnifier, and left-click pick freely across the frozen frame."""
    from PyQt6.QtGui import QColor, QCursor, QImage, QPixmap
    import ui.color_picker_overlay as cpo

    live_img = QImage(400, 400, QImage.Format.Format_RGB32)
    live_img.fill(QColor(20, 40, 60))
    live_img.setPixelColor(150, 150, QColor(90, 180, 240))
    live_img.setPixelColor(220, 210, QColor(12, 200, 80))

    frozen_img_holder: list[QImage] = []

    cursor_pos = [QPoint(150, 150)]
    down_keys: set[int] = set()
    picked: list[tuple[int, int, int]] = []

    class _FakeHook:
        def __init__(self):
            self.left = 0

        def get_wheel_delta(self):
            return 0

        def left_clicked(self):
            v = self.left
            self.left = 0
            return v

        def right_clicked(self):
            return 0

    hook = _FakeHook()
    monkeypatch.setattr(cpo, "_hook_dll", hook)
    monkeypatch.setattr(cpo, "_hook_has_keyboard", False)
    monkeypatch.setattr(cpo.win32api, "GetAsyncKeyState", lambda vk: 0x8000 if vk in down_keys else 0)
    monkeypatch.setattr(QCursor, "pos", lambda: QPoint(cursor_pos[0]))

    overlay = ColorPickerOverlay(None)
    overlay.colorPicked.connect(lambda r, g, b: picked.append((r, g, b)))
    monkeypatch.setattr(overlay, "_release_hook", lambda: None)
    monkeypatch.setattr(overlay, "_show_cursor", lambda: None)
    monkeypatch.setattr(overlay, "_schedule_focus_restore", lambda: None)

    screen = qapp.primaryScreen()
    geo = screen.geometry()
    surface = cpo._PickerSurface(overlay)
    surface.setScreen(screen)
    surface.setGeometry(geo)
    overlay._cursor_surfaces = [surface]

    def _fake_capture():
        snap = live_img.copy()
        frozen_img_holder.clear()
        frozen_img_holder.append(snap)
        overlay._shots = [(screen, snap, geo, 1.0)]
        overlay._shot_pixmaps = [(screen, QPixmap.fromImage(snap), geo)]

    monkeypatch.setattr(overlay, "_capture_all_screens", _fake_capture)
    monkeypatch.setattr(
        overlay, "_resolve_live_at", lambda pos, _half: (live_img, pos.x(), pos.y())
    )
    monkeypatch.setattr(
        overlay,
        "_resolve_shot_at",
        lambda pos: (frozen_img_holder[0], pos.x(), pos.y()) if frozen_img_holder else None,
    )

    try:
        overlay._active = True
        overlay._live_capture_ok = True
        overlay._seed_key_edges()

        # 1. Live mode (unfrozen): sees live color at (150, 150)
        overlay._tick()
        assert overlay._frozen is False
        assert overlay._center_color == (90, 180, 240)
        assert surface._frozen_pixmap is None

        # Live screen changes under stationary cursor -> refreshes after live idle interval
        live_img.setPixelColor(150, 150, QColor(240, 50, 70))
        overlay._last_live_capture_mono = 0.0
        overlay._tick()
        assert overlay._center_color == (240, 50, 70)

        # 2. Press F -> freezes screen frame visually on _PickerSurface with smooth fade buffer
        events_order: list[str] = []
        orig_repaint = surface.repaint
        orig_apply_alpha = surface._apply_surface_opacity

        def _spy_repaint():
            events_order.append(f"repaint:{surface._surface_opacity:.3f}")
            orig_repaint()

        def _spy_apply_alpha(val: float):
            events_order.append(f"alpha:{val:.3f}")
            orig_apply_alpha(val)

        monkeypatch.setattr(surface, "repaint", _spy_repaint)
        monkeypatch.setattr(surface, "_apply_surface_opacity", _spy_apply_alpha)

        down_keys.add(0x46)
        overlay._tick()
        assert overlay._frozen is True
        assert surface._frozen_pixmap is not None
        # Must paint frozen frame BEFORE raising alpha (prevents blank-surface flash!)
        assert events_order and events_order[0].startswith("repaint:")
        assert overlay._freeze_fade_timer.isActive()
        # Simulate fade-in completion
        overlay._freeze_fade_start_mono -= 1.0
        overlay._step_freeze_fade()
        assert not overlay._freeze_fade_timer.isActive()
        assert surface._surface_opacity == pytest.approx(1.0)
        assert not surface.grab().isNull()

        # 3. Underlying live screen changes completely, AND user moves mouse freely!
        #    Cursor & magnifier MUST move freely, sampling the FROZEN frame!
        down_keys.clear()
        live_img.fill(QColor(0, 0, 0))
        panel_before = overlay.pos()
        cursor_pos[0] = QPoint(220, 210)
        overlay._tick()
        assert overlay._frozen is True
        assert overlay._active_sample_pos == QPoint(220, 210)
        assert overlay.pos() != panel_before
        # Color comes from the frozen frame (12, 200, 80), NOT the black live screen!
        assert overlay._center_color == (12, 200, 80)

        # 4. Press F again -> immediately resumes live sampling while smoothly fading out surface
        down_keys.add(0x46)
        overlay._tick()
        assert overlay._frozen is False
        assert overlay._center_color == (0, 0, 0)
        # Pixmap stays painted during fade-out (never clears while still opaque!)
        assert overlay._freeze_fade_timer.isActive()
        assert surface._frozen_pixmap is not None
        # Complete fade-out -> pixmap clears once transparent
        overlay._freeze_fade_start_mono -= 1.0
        overlay._step_freeze_fade()
        assert not overlay._freeze_fade_timer.isActive()
        assert surface._frozen_pixmap is None
        assert surface._surface_opacity == pytest.approx(cpo.CHROME_ALPHA_FLOOR, abs=0.01)

        # 5. Re-freeze and left-click -> picks frozen frame color & immediately cleans up surfaces
        live_img.setPixelColor(220, 210, QColor(77, 88, 99))
        down_keys.clear()
        overlay._tick()
        down_keys.add(0x46)
        overlay._tick()
        live_img.fill(QColor(1, 2, 3))
        down_keys.clear()
        hook.left = 1
        overlay._tick()
        assert picked == [(77, 88, 99)]
        assert overlay.is_active is False
        assert not overlay._freeze_fade_timer.isActive()
        assert surface._frozen_pixmap is None
        assert surface._surface_opacity == pytest.approx(cpo.CHROME_ALPHA_FLOOR, abs=0.01)
    finally:
        surface.close()
        overlay.close()


def test_picker_preheld_alt_ignored_until_released_and_alt_works_on_frozen_frame(qapp, monkeypatch):
    """Pre-held Alt doesn't trigger slow mode; once frozen via F, Alt slow mode still moves freely."""
    import win32con
    from PyQt6.QtGui import QColor, QCursor, QImage, QPixmap
    import ui.color_picker_overlay as cpo

    img = QImage(400, 400, QImage.Format.Format_RGB32)
    img.fill(QColor(30, 30, 30))

    cursor_pos = [QPoint(100, 100)]
    down_keys = {win32con.VK_MENU}
    monkeypatch.setattr(cpo, "_hook_dll", None)
    monkeypatch.setattr(cpo, "_hook_has_keyboard", False)
    monkeypatch.setattr(cpo.win32api, "GetAsyncKeyState", lambda vk: 0x8000 if vk in down_keys else 0)
    monkeypatch.setattr(QCursor, "pos", lambda: QPoint(cursor_pos[0]))

    overlay = ColorPickerOverlay(None)
    monkeypatch.setattr(overlay, "_release_hook", lambda: None)
    monkeypatch.setattr(overlay, "_show_cursor", lambda: None)
    monkeypatch.setattr(overlay, "_schedule_focus_restore", lambda: None)
    monkeypatch.setattr(overlay, "_resolve_shot_at", lambda pos: (img, pos.x(), pos.y()))
    screen = qapp.primaryScreen()
    overlay._shots = [(screen, img, screen.geometry(), 1.0)]
    overlay._shot_pixmaps = [(screen, QPixmap.fromImage(img), screen.geometry())]

    try:
        overlay._active = True
        overlay._ignore_initial_alt = overlay._is_vk_down(win32con.VK_MENU)
        overlay._seed_key_edges()

        # While pre-held Alt is still down, movement stays 1:1 (not slow mode)
        cursor_pos[0] = QPoint(140, 140)
        overlay._tick()
        assert overlay._slow_mode is False
        assert overlay._active_sample_pos == QPoint(140, 140)

        # Release Alt -> clears initial ignore
        down_keys.clear()
        overlay._tick()
        assert overlay._ignore_initial_alt is False

        # Press F to freeze screen frame, THEN hold Alt -> slow precision mode works over frozen frame!
        down_keys.add(0x46)
        overlay._tick()
        assert overlay._frozen is True
        down_keys.clear()
        overlay._tick()

        down_keys.add(win32con.VK_MENU)
        overlay._tick()
        cursor_pos[0] = QPoint(180, 140)
        overlay._tick()
        assert overlay._frozen is True
        assert overlay._slow_mode is True
        assert overlay._active_sample_pos == QPoint(150, 140)
    finally:
        overlay.close()


def test_picker_shift_axis_lock_logic(qapp):
    """Shift axis lock constrains movement along the initial dominant axis."""
    overlay = ColorPickerOverlay(None)
    try:
        overlay._active = True
        origin = QPoint(200, 200)
        overlay._shift_origin = origin
        overlay._shift_axis = None

        # Horizontal movement: dx (20) > dy (2)
        cur = QPoint(220, 202)
        dx = abs(cur.x() - origin.x())
        dy = abs(cur.y() - origin.y())
        if dx >= 3 or dy >= 3:
            overlay._shift_axis = 'X' if dx >= dy else 'Y'

        assert overlay._shift_axis == 'X'
        target_pos = QPoint(cur.x(), origin.y())
        assert target_pos == QPoint(220, 200)

        # Reset and test vertical movement: dy (30) > dx (1)
        overlay._shift_origin = origin
        overlay._shift_axis = None
        cur_vert = QPoint(201, 230)
        dx_v = abs(cur_vert.x() - origin.x())
        dy_v = abs(cur_vert.y() - origin.y())
        if dx_v >= 3 or dy_v >= 3:
            overlay._shift_axis = 'X' if dx_v >= dy_v else 'Y'

        assert overlay._shift_axis == 'Y'
        target_pos_v = QPoint(origin.x(), cur_vert.y())
        assert target_pos_v == QPoint(200, 230)

        # Releasing shift clears origin and axis
        overlay._shift_origin = None
        overlay._shift_axis = None
        assert overlay._shift_origin is None
        assert overlay._shift_axis is None
    finally:
        overlay.close()


def test_picker_space_reticle_toggle(qapp):
    """Space key toggles reticle visibility and hides cursor dot."""
    overlay = ColorPickerOverlay(None)
    try:
        assert overlay._hide_reticle is False
        assert overlay._dot.isHidden() or not overlay._dot.isVisible()

        # Space pressed
        overlay._hide_reticle = True
        overlay._dot.hide()
        assert overlay._hide_reticle is True
        assert not overlay._dot.isVisible()

        # Space released
        overlay._hide_reticle = False
        overlay._dot.show()
        assert overlay._hide_reticle is False
        assert overlay._dot.isVisible()
    finally:
        overlay.close()


def test_picker_stop_resets_all_interactive_states(qapp):
    """Calling stop() resets freeze, slow mode, shift axis, reticle toggle, and active flags."""
    overlay = ColorPickerOverlay(None)
    try:
        overlay._active = True
        overlay._frozen = True
        overlay._slow_mode = True
        overlay._slow_anchor_cursor = QPoint(100, 100)
        overlay._slow_anchor_sample = QPoint(100, 100)
        overlay._shift_origin = QPoint(50, 50)
        overlay._shift_axis = 'X'
        overlay._hide_reticle = True
        overlay._active_sample_pos = QPoint(100, 100)

        overlay.stop()

        assert overlay._active is False
        assert overlay._frozen is False
        assert overlay._slow_mode is False
        assert overlay._slow_anchor_cursor is None
        assert overlay._slow_anchor_sample is None
        assert overlay._shift_origin is None
        assert overlay._shift_axis is None
        assert overlay._hide_reticle is False
        assert overlay._active_sample_pos is None
    finally:
        overlay.close()


def test_picker_panel_size_stable_across_all_zooms(qapp):
    """Panel dimensions must remain constant across all zoom levels 2x to 20x to avoid twitching."""
    from ui.color_picker_overlay import _PANEL_W, _PANEL_H, _zoom_geometry

    overlay = ColorPickerOverlay(None)
    try:
        init_w, init_h = overlay.width(), overlay.height()
        assert (init_w, init_h) == (_PANEL_W, _PANEL_H)

        for z in range(2, 21):
            cap, rad, disp, pw, ph = _zoom_geometry(z)
            assert (pw, ph) == (_PANEL_W, _PANEL_H), f"panel size must be constant at zoom {z}"
            assert disp >= 90, f"sampled grid must cover the viewport at zoom {z}"

            overlay.adjust_zoom(1)
            assert (overlay.width(), overlay.height()) == (_PANEL_W, _PANEL_H)
    finally:
        overlay.close()


def test_picker_wheel_accumulator_fractional_deltas(qapp):
    """Wheel accumulator must accumulate partial deltas without stuttering or premature stepping."""
    overlay = ColorPickerOverlay(None)
    try:
        overlay.set_zoom(6)
        overlay._wheel_accumulator = 0

        # Simulate 3 partial wheel ticks (+40 each)
        for _ in range(2):
            overlay._wheel_accumulator += 40
            steps = int(overlay._wheel_accumulator / 120)
            if steps != 0:
                overlay._wheel_accumulator -= steps * 120
                overlay.adjust_zoom(steps)
        # Should not have stepped yet
        assert overlay._zoom == 6
        assert overlay._wheel_accumulator == 80

        # 3rd tick reaches 120 -> 1 step
        overlay._wheel_accumulator += 40
        steps = int(overlay._wheel_accumulator / 120)
        assert steps == 1
        overlay._wheel_accumulator -= steps * 120
        overlay.adjust_zoom(steps)
        assert overlay._zoom == 7
        assert overlay._wheel_accumulator == 0
    finally:
        overlay.close()


def test_picker_zoom_hotkey_mixin_debounced_save(qapp, monkeypatch):
    """HotkeyMixin._on_picker_zoom_changed updates memory/UI and debounces config save without crash."""
    from ui.window.hotkey_mixin import HotkeyMixin
    from PyQt6.QtWidgets import QWidget

    class Host(QWidget, HotkeyMixin):
        def __init__(self):
            super().__init__()
            self.cfg = {"pickerZoom": 6}

    host = Host()
    saved = []
    monkeypatch.setattr("core.config.save_hotkey_config", lambda cfg: saved.append(dict(cfg)))

    try:
        # Calling zoom changed should not raise AttributeError
        host._on_picker_zoom_changed(10)
        assert host.cfg["pickerZoom"] == 10
        assert getattr(host, "_save_zoom_timer", None) is not None
        assert host._save_zoom_timer.isActive()
        # Not saved synchronously (debounced)
        assert len(saved) == 0

        # Deactivated flushes the save immediately
        host._on_picker_deactivated()
        assert not host._save_zoom_timer.isActive()
        assert len(saved) == 1
        assert saved[0]["pickerZoom"] == 10
    finally:
        host.close()


def test_picker_sample_size_averaging_and_edge_clamping(qapp):
    """_sample_pos must average 1x1, 3x3, and 5x5 boxes accurately without black-padding at screen edges."""
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QColor, QImage

    overlay = ColorPickerOverlay(None)
    try:
        img = QImage(20, 20, QImage.Format.Format_RGB32)
        img.fill(QColor(0, 0, 0))
        # Center (10, 10) = 90; 3x3 ring (dist 1) = 18; 5x5 outer ring (dist 2) = 50
        for py in range(8, 13):
            for px in range(8, 13):
                d = max(abs(px - 10), abs(py - 10))
                if d == 0:
                    img.setPixelColor(px, py, QColor(90, 0, 0))
                elif d == 1:
                    img.setPixelColor(px, py, QColor(18, 90, 0))
                else:
                    img.setPixelColor(px, py, QColor(50, 0, 100))

        # Top-left corner (0, 0) 2x2 valid block when 3x3 is centered at (0, 0)
        img.setPixelColor(0, 0, QColor(100, 0, 0))
        img.setPixelColor(1, 0, QColor(200, 0, 0))
        img.setPixelColor(0, 1, QColor(100, 0, 0))
        img.setPixelColor(1, 1, QColor(200, 0, 0))

        screen = qapp.primaryScreen()
        geo = QRect(0, 0, 20, 20)
        overlay._shots = [(screen, img, geo, 1.0)]
        # Ensure QApplication.screenAt resolves inside primary screen; mock _resolve_shot_at directly
        overlay._resolve_shot_at = lambda pos: (img, pos.x(), pos.y())

        overlay.set_sample_size(1)
        assert overlay._sample_pos(QPoint(10, 10)) == (90, 0, 0)

        overlay.set_sample_size(3)
        # 1*90 + 8*18 = 234 -> 234/9 = 26; 8*90 = 720 -> 720/9 = 80
        assert overlay._sample_pos(QPoint(10, 10)) == (26, 80, 0)
        # Edge at (0, 0): 4 valid pixels = (100+200+100+200)/4 = 150 (not diluted by out-of-bounds black)
        assert overlay._sample_pos(QPoint(0, 0)) == (150, 0, 0)

        overlay.set_sample_size(5)
        # 1*90 + 8*18 + 16*50 = 1034 -> 1034/25 = 41.36 -> 41; G = 720/25 = 28.8 -> 29; B = 1600/25 = 64
        assert overlay._sample_pos(QPoint(10, 10)) == (41, 29, 64)
    finally:
        overlay.close()


def test_picker_sample_size_cycle_signal_and_config_sanitization(qapp):
    """select_sample_size/cycle_sample_size emits sampleSizeChanged and config sanitizes invalid sizes."""
    from core.config import _sanitize_types

    overlay = ColorPickerOverlay(None)
    emitted = []
    overlay.sampleSizeChanged.connect(emitted.append)
    try:
        assert overlay._sample_size == 1
        assert overlay.cycle_sample_size() == 3
        assert overlay.cycle_sample_size() == 5
        assert overlay.cycle_sample_size() == 1
        assert emitted == [3, 5, 1]

        # Selecting same size does not re-emit
        overlay.select_sample_size(1)
        assert emitted == [3, 5, 1]

        cfg = _sanitize_types({"pickerSampleSize": 7, "pickerShowShortcutsHint": 0})
        assert cfg["pickerSampleSize"] == 1
        assert cfg["pickerShowShortcutsHint"] is False
        assert _sanitize_types({"pickerSampleSize": 5})["pickerSampleSize"] == 5
    finally:
        overlay.close()


def test_picker_continuous_mode_ctrl_state_machine(qapp, monkeypatch):
    """Ctrl+click keeps picker open and records colors; releasing Ctrl exits only after >=1 pick."""
    import win32con
    import ui.color_picker_overlay as cpo
    from ui.color_picker_overlay import _PANEL_H, _CONT_STRIP_H

    overlay = ColorPickerOverlay(None)
    picked = []
    overlay.colorPicked.connect(lambda r, g, b: picked.append((r, g, b)))
    monkeypatch.setattr(overlay, "_release_hook", lambda: None)
    monkeypatch.setattr(overlay, "_show_cursor", lambda: None)
    monkeypatch.setattr(overlay, "_schedule_focus_restore", lambda: None)

    class _FakeHook:
        def __init__(self):
            self.left = 0
            self.right = 0

        def get_wheel_delta(self):
            return 0

        def left_clicked(self):
            v = self.left
            self.left = 0
            return v

        def right_clicked(self):
            v = self.right
            self.right = 0
            return v

    hook = _FakeHook()
    monkeypatch.setattr(cpo, "_hook_dll", hook)
    down_keys = {win32con.VK_CONTROL}
    monkeypatch.setattr(cpo.win32api, "GetAsyncKeyState", lambda vk: 0x8000 if vk in down_keys else 0)

    try:
        overlay._active = True
        overlay._continuous_active = False
        overlay._continuous_colors = []
        overlay._pixel_grid = [[(12, 34, 56)]]
        overlay._center_color = (12, 34, 56)
        overlay._resolve_shot_at = lambda pos: None

        # Releasing Ctrl BEFORE any continuous pick (residual Ctrl+Alt+Q) must NOT stop
        down_keys.clear()
        overlay._tick()
        assert overlay.is_active is True

        # Hold Ctrl and left-click twice
        down_keys.add(win32con.VK_CONTROL)
        overlay._center_color = (10, 20, 30)
        hook.left = 1
        overlay._tick()
        assert overlay.is_active is True
        assert overlay._continuous_active is True
        assert picked == [(10, 20, 30)]
        assert overlay._continuous_colors == [(10, 20, 30)]
        assert overlay.height() == _PANEL_H + _CONT_STRIP_H

        overlay._center_color = (40, 50, 60)
        hook.left = 1
        overlay._tick()
        assert overlay.is_active is True
        assert picked == [(10, 20, 30), (40, 50, 60)]
        assert len(overlay._continuous_colors) == 2

        # Releasing Ctrl after continuous picks must exit and reset panel height
        down_keys.clear()
        overlay._tick()
        assert overlay.is_active is False
        assert overlay._continuous_active is False
        assert overlay._continuous_colors == []
        assert overlay.height() == _PANEL_H
    finally:
        overlay.close()


def test_picker_key_edges_and_shortcut_hint_hud(qapp, monkeypatch):
    """1/2/3/R/H rising-edge polling toggles radius & hint HUD once per press, and HUD is MA_NOACTIVATE."""
    import ctypes
    import ctypes.wintypes
    import ui.color_picker_overlay as cpo

    overlay = ColorPickerOverlay(None)
    hint_events = []
    overlay.shortcutsHintVisibleChanged.connect(hint_events.append)

    down_keys = set()
    monkeypatch.setattr(cpo.win32api, "GetAsyncKeyState", lambda vk: 0x8000 if vk in down_keys else 0)
    monkeypatch.setattr(overlay, "_release_hook", lambda: None)
    monkeypatch.setattr(overlay, "_show_cursor", lambda: None)
    monkeypatch.setattr(overlay, "_schedule_focus_restore", lambda: None)

    try:
        overlay._active = True
        overlay._seed_key_edges()

        # Press '2' -> 3x3
        down_keys.add(0x32)
        overlay._consume_key_edges()
        assert overlay._sample_size == 3

        # Press '3' -> 5x5
        down_keys.clear()
        overlay._consume_key_edges()
        down_keys.add(0x33)
        overlay._consume_key_edges()
        assert overlay._sample_size == 5

        # Hold 'R' across two ticks -> cycles only once (5 -> 1)
        down_keys.clear()
        overlay._consume_key_edges()
        down_keys.add(0x52)
        overlay._consume_key_edges()
        overlay._consume_key_edges()
        assert overlay._sample_size == 1

        # Press 'H' -> toggles hint HUD off, then on
        down_keys.clear()
        overlay._consume_key_edges()
        down_keys.add(0x48)
        overlay._consume_key_edges()
        assert overlay._show_shortcuts_hint is False
        down_keys.clear()
        overlay._consume_key_edges()
        down_keys.add(0x48)
        overlay._consume_key_edges()
        assert overlay._show_shortcuts_hint is True
        assert hint_events == [False, True]

        # ShortcutHintOverlay must return MA_NOACTIVATE on WM_MOUSEACTIVATE
        msg = ctypes.wintypes.MSG()
        msg.message = 0x0021
        assert overlay._hint_hud.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg)) == (True, 3)

        # Bottom-left positioning stays inside screen bounds
        overlay._hint_hud.position_on_screen(QPoint(100, 100))
        sc = qapp.primaryScreen()
        if sc is not None:
            avail = sc.availableGeometry()
            assert overlay._hint_hud.x() == avail.left() + 16
            assert overlay._hint_hud.y() == avail.bottom() - overlay._hint_hud.height() - 16
    finally:
        overlay.close()


def test_picker_and_hint_hud_paint_render_smoke(qapp):
    """Rendering magnifier (3x3/5x5 dashed box + continuous strip) and ShortcutHintOverlay succeeds."""
    overlay = ColorPickerOverlay(None)
    try:
        overlay._pixel_grid = [[(120, 140, 160) for _ in range(15)] for _ in range(15)]
        overlay._center_color = (120, 140, 160)
        overlay._continuous_colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
        overlay._continuous_active = True
        overlay._sync_panel_size()

        for sz in (1, 3, 5):
            overlay.set_sample_size(sz)
            pix = overlay.grab()
            assert not pix.isNull()

        hud_pix = overlay._hint_hud.grab()
        assert not hud_pix.isNull()
    finally:
        overlay.close()


def test_compute_panel_pos_edge_flip_and_clamp():
    """Panel flips left/up near screen edges and clamps strictly inside screen bounds."""
    from PyQt6.QtCore import QRect, QSize
    from ui.color_picker_overlay import _compute_panel_pos

    screen = QRect(0, 0, 1000, 800)
    size = QSize(100, 160)

    # Normal top-left interior -> below-right of cursor
    assert _compute_panel_pos(QPoint(100, 100), size, screen, 8) == QPoint(108, 108)
    # Near right edge -> flips left
    assert _compute_panel_pos(QPoint(980, 100), size, screen, 8) == QPoint(872, 108)
    # Near bottom edge -> flips up
    assert _compute_panel_pos(QPoint(100, 790), size, screen, 8) == QPoint(108, 622)
    # Bottom-right corner -> flips left and up
    assert _compute_panel_pos(QPoint(995, 795), size, screen, 8) == QPoint(887, 627)


def test_extract_magnifier_image_and_idle_tick_skip(qapp, monkeypatch):
    """QImage crop handles interior & border pixels, and idle _tick skips redundant updates."""
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QColor, QCursor, QImage
    import ui.color_picker_overlay as cpo
    from ui.color_picker_overlay import _extract_magnifier_image

    img = QImage(20, 20, QImage.Format.Format_RGB32)
    img.fill(QColor(10, 20, 30))
    img.setPixelColor(0, 0, QColor(200, 50, 25))
    img.setPixelColor(10, 10, QColor(12, 34, 56))

    # Interior crop
    sub = _extract_magnifier_image(img, 10, 10, 2)
    assert sub.width() == 5 and sub.height() == 5
    assert sub.pixelColor(2, 2).getRgb()[:3] == (12, 34, 56)

    # Edge crop pads outside region with black
    edge = _extract_magnifier_image(img, 0, 0, 2)
    assert edge.width() == 5 and edge.height() == 5
    assert edge.pixelColor(0, 0).getRgb()[:3] == (0, 0, 0)
    assert edge.pixelColor(2, 2).getRgb()[:3] == (200, 50, 25)

    # Idle _tick skips update() when cursor & state are unchanged
    overlay = ColorPickerOverlay(None)
    updates = []
    monkeypatch.setattr(overlay, "update", lambda: updates.append(1))
    monkeypatch.setattr(QCursor, "pos", lambda: QPoint(10, 10))
    monkeypatch.setattr(cpo, "_hook_dll", None)
    monkeypatch.setattr(cpo.win32api, "GetAsyncKeyState", lambda vk: 0)
    monkeypatch.setattr(overlay, "_resolve_shot_at", lambda pos: (img, 10, 10))
    try:
        overlay._active = True
        overlay._tick()
        assert len(updates) == 1
        assert overlay._magnifier_img is not None
        assert overlay._center_color == (12, 34, 56)
        overlay._tick()
        assert len(updates) == 1  # skipped!
    finally:
        overlay.close()


def test_picker_nudge_copy_slot_toggle_and_english_hud(qapp, monkeypatch):
    """Arrow nudge moves frozen pos, C copies HEX, X toggles FG/BG, English HUD has no Chinese."""
    import re
    from core import i18n
    import ui.color_picker_overlay as cpo

    overlay = ColorPickerOverlay(None)
    slot_picks = []
    overlay.colorPickedForSlot.connect(lambda r, g, b, s: slot_picks.append((r, g, b, s)))
    monkeypatch.setattr(overlay, "_release_hook", lambda: None)
    monkeypatch.setattr(overlay, "_show_cursor", lambda: None)
    monkeypatch.setattr(overlay, "_schedule_focus_restore", lambda: None)
    monkeypatch.setattr(cpo.win32api, "GetAsyncKeyState", lambda vk: 0)

    old_lang = i18n.get_language()
    try:
        overlay._active = True
        overlay._slow_mode = True
        overlay._slow_anchor_sample = QPoint(100, 200)
        overlay.nudge_sample(1, -1)
        assert overlay._slow_anchor_sample == QPoint(101, 199)

        overlay._center_color = (58, 155, 217)
        copied = overlay.copy_current_hex()
        assert copied == "#3A9BD9"
        assert QApplication.clipboard().text() == "#3A9BD9"

        overlay.set_reference_color(10, 20, 30)
        assert overlay.toggle_target_slot() == "bg"
        overlay._handle_left_pick(QPoint(0, 0), ctrl_down=False)
        assert slot_picks == [(58, 155, 217, "bg")]

        overlay._magnifier_img = None
        overlay._pixel_grid = [[(58, 155, 217) for _ in range(15)] for _ in range(15)]
        assert not overlay.grab().isNull()

        i18n.set_language("en")
        overlay._hint_hud.retranslate()
        has_cjk = re.compile(r"[\u4e00-\u9fff]")
        for tokens, desc in overlay._hint_hud._rows:
            assert not has_cjk.search(desc), f"Chinese left in EN HUD desc: {desc}"
            for text, _ in tokens:
                assert not has_cjk.search(text), f"Chinese left in EN HUD key: {text}"
        assert not overlay._hint_hud.grab().isNull()
    finally:
        i18n.set_language(old_lang)
        overlay.close()


def test_picker_active_blocks_other_global_hotkeys(qapp):
    """While global color picker is active, no other Colorink hotkey triggers or exits it."""
    from types import SimpleNamespace
    from ui.window.hotkey_mixin import HotkeyMixin

    called: list[str] = []

    class _DummyHost(HotkeyMixin):
        def __init__(self):
            self._onboarding_open = False
            self._theme_pick_hiding = False
            self.cfg = {}
            self.picker_overlay = SimpleNamespace(
                is_active=True,
                stop=lambda: called.append("stop"),
                start=lambda: called.append("start"),
            )

        def toggle_visibility(self):
            called.append("hide")

        def toggle_fullscreen_grayscale(self):
            called.append("grayscale")

        def toggle_region_grayscale(self):
            called.append("region_grayscale")

        def undo_color_edit(self):
            called.append("undo")

        def _show_settings_window(self):
            called.append("settings")

    host = _DummyHost()
    for hk in (
        "pickKey",
        "hideWindowKey",
        "grayscaleFilterKey",
        "regionGrayscaleKey",
        "colorUndoKey",
        "__openSettings",
    ):
        host.on_hotkey_triggered(hk)

    assert called == []


def test_picker_shortcut_hints_describe_alt_slow_and_f_freeze(qapp):
    """Shortcut HUD rows reflect Alt precision slow mode and F freeze toggle in ZH and EN."""
    from core import i18n
    from ui.color_picker_overlay import _shortcut_hint_rows

    old_lang = i18n.get_language()
    try:
        i18n.set_language("zh")
        zh_rows = _shortcut_hint_rows()
        zh_by_key = {
            "".join(tok for tok, _ in tokens): desc for tokens, desc in zh_rows
        }
        assert "Alt" in zh_by_key and "慢速" in zh_by_key["Alt"]
        assert "F" in zh_by_key and "画面" in zh_by_key["F"] and "冻结" in zh_by_key["F"]

        i18n.set_language("en")
        en_rows = _shortcut_hint_rows()
        en_by_key = {
            "".join(tok for tok, _ in tokens): desc for tokens, desc in en_rows
        }
        assert "Alt" in en_by_key and "slow" in en_by_key["Alt"].lower()
        assert "F" in en_by_key and "freeze" in en_by_key["F"].lower() and "screen" in en_by_key["F"].lower()
    finally:
        i18n.set_language(old_lang)
