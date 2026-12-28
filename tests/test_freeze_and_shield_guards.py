"""Regression guards for multi-monitor sleep/wake freezes, D3D11 suspend safety,
PopupClickShield topology/watchdog bounds, offscreen grayscale warnings, and
HotkeyButton input grab teardown.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import types
from types import SimpleNamespace

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QFocusEvent, QGuiApplication, QMouseEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon, QWidget

from core import config, global_hotkeys, i18n
from ui import picker_renderer as pr
from ui.hotkey_button import HotkeyButton, capture_active
from ui.window.grayscale_mixin import GrayscaleMixin
from ui.window.popup_mixin import MAIN_POPUP_TARGET, PopupPanelMixin
from ui.window.popup_shield import PopupClickShield


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    i18n.set_language(i18n.LANG_ZH)
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# ── 1. core/region_grayscale.py: GUI-thread safety ────────────────────────


def test_enumerate_physical_monitor_rects_skips_qt_screens_off_gui_thread(
    qapp, monkeypatch
):
    from core import region_grayscale as rg

    # Simulate unsorted Win32 monitors (secondary first, primary second).
    monitors = [
        (1, None, (2560, 0, 4480, 1080)),
        (2, None, (0, 0, 2560, 1600)),
    ]
    fake_win32api = types.ModuleType("win32api")
    fake_win32api.EnumDisplayMonitors = lambda: list(monitors)
    fake_win32api.GetMonitorInfo = lambda hmon: {
        "Monitor": (2560, 0, 4480, 1080) if hmon == 1 else (0, 0, 2560, 1600)
    }
    monkeypatch.setitem(sys.modules, "win32api", fake_win32api)

    qt_screens_calls: list[str] = []

    def _forbidden_screens(self=None):
        qt_screens_calls.append(threading.current_thread().name)
        raise AssertionError("QGuiApplication.screens() must not be called off GUI thread")

    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(_forbidden_screens))

    result_box: list = []
    err_box: list[BaseException] = []

    def _worker():
        try:
            result_box.append(rg.enumerate_physical_monitor_rects())
        except BaseException as exc:  # pragma: no cover
            err_box.append(exc)

    t = threading.Thread(target=_worker, name="colorink-region-mag")
    t.start()
    t.join(timeout=5)
    assert not t.is_alive()
    assert not err_box
    assert qt_screens_calls == [], f"Qt screens touched off GUI thread: {qt_screens_calls}"
    assert result_box == [[(0, 0, 2560, 1600), (2560, 0, 1920, 1080)]]


def test_enumerate_physical_monitor_rects_worker_fallback_to_user32_and_default(
    qapp, monkeypatch
):
    from core import region_grayscale as rg

    fake_win32api = types.ModuleType("win32api")

    def _fail_enum():
        raise RuntimeError("display topology changing")

    fake_win32api.EnumDisplayMonitors = _fail_enum
    monkeypatch.setitem(sys.modules, "win32api", fake_win32api)

    qt_screens_calls: list[int] = []
    monkeypatch.setattr(
        QGuiApplication,
        "screens",
        staticmethod(lambda: qt_screens_calls.append(1) or []),
    )

    class FakeUser32:
        def GetSystemMetrics(self, idx: int) -> int:
            return {76: -1920, 77: 0, 78: 3840, 79: 1080}[idx]

    out: list = []

    def _worker():
        out.append(rg.enumerate_physical_monitor_rects(FakeUser32()))
        out.append(rg.enumerate_physical_monitor_rects(None))

    t = threading.Thread(target=_worker, name="colorink-region-mag")
    t.start()
    t.join(timeout=5)
    assert qt_screens_calls == []
    assert out == [[(-1920, 0, 3840, 1080)], [(0, 0, 1920, 1080)]]


def test_enumerate_physical_monitor_rects_uses_qt_screens_on_gui_thread(
    qapp, monkeypatch
):
    from core import region_grayscale as rg

    fake_win32api = types.ModuleType("win32api")
    fake_win32api.EnumDisplayMonitors = lambda: [(1, None, (0, 0, 1920, 1080))]
    fake_win32api.GetMonitorInfo = lambda _h: {"Monitor": (0, 0, 1920, 1080)}
    monkeypatch.setitem(sys.modules, "win32api", fake_win32api)

    real_screens = QGuiApplication.screens
    calls: list[int] = []

    def _spy_screens():
        calls.append(1)
        return real_screens()

    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(_spy_screens))
    rects = rg.enumerate_physical_monitor_rects()
    assert len(calls) == 1
    assert len(rects) >= 1


# ── 2. ui/picker_renderer.py: suspend() and bounded resume() ──────────────


def test_picker_renderer_suspend_drops_device_without_spawning_thread(monkeypatch):
    created_devices = 0

    class FakeDevice:
        def __init__(self):
            nonlocal created_devices
            created_devices += 1

        def render(self, width, height, mode, params):
            raise AssertionError("stale D3D11 device must not be rendered after suspend()")

    monkeypatch.setattr(pr, "NativePicker", FakeDevice)
    engine = pr.PickerRenderer()
    engine.configure("gpu")
    engine.wait_ready()
    assert engine.status == "gpu"
    assert engine._device is not None
    gen_before = engine._generation

    engine.suspend()
    assert engine._generation == gen_before + 1
    assert engine._device is None
    assert engine._profiles == {}
    assert engine._retry_at == float("inf")
    assert engine.status == "fallback"
    assert created_devices == 1

    # Immediate wake repaint must fall back to CPU without touching device or spawning a retry.
    assert engine.render(256, 256, pr.HSV, ()) is None
    assert engine.status == "fallback"
    assert created_devices == 1

    # CPU mode stays "cpu" across suspend().
    engine.configure("cpu")
    engine.suspend()
    assert engine.status == "cpu"
    assert engine._device is None
    assert engine._retry_at == float("inf")


def test_picker_renderer_resume_does_not_pile_up_threads_while_worker_alive(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    attempts = 0

    class BlockingDevice:
        def __init__(self):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                entered.set()
                release.wait(5.0)

        def render(self, *args):
            return b"ok"

    monkeypatch.setattr(pr, "NativePicker", BlockingDevice)
    engine = pr.PickerRenderer()
    engine.configure("gpu")
    assert entered.wait(2.0)
    first_worker = engine._worker
    assert first_worker is not None and first_worker.is_alive()

    # Sleep while probe is still stuck inside driver initialization.
    engine.suspend()
    assert engine.status == "fallback"

    # Repeated wake resumes while old worker is still alive must NOT spawn extra threads.
    engine.resume()
    engine.resume()
    assert attempts == 1
    assert engine._worker is first_worker
    assert engine.status == "fallback"

    # Unblock the stale worker: it must not install its stale device due to generation bump.
    release.set()
    engine.wait_ready()
    assert not first_worker.is_alive()
    assert engine._device is None
    assert engine.status == "fallback"

    # Once the prior worker has exited, resume() can cleanly start a fresh probe.
    engine.resume()
    engine.wait_ready()
    assert attempts == 2
    assert engine.status == "gpu"
    assert engine._device is not None


# ── 3. ui/window/popup_shield.py: topology safety & hard lingering cap ────


class _MinimalPopupHost(PopupPanelMixin, QWidget):
    def __init__(self):
        super().__init__()
        self.cfg = {"popupBlockOutsideClick": True}
        self._user_hidden = False
        self.picker_overlay = SimpleNamespace(is_active=False)
        self.resize(180, 140)
        self.move(100, 100)


@pytest.mark.parametrize(
    "signal_kind",
    ["geometryChanged", "availableGeometryChanged", "screenAdded", "screenRemoved"],
)
def test_popup_shield_topology_signal_dismisses_armed_popup_and_disposes(
    qapp, monkeypatch, signal_kind
):
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", lambda _: None)
    host = _MinimalPopupHost()
    host.show()
    qapp.processEvents()
    try:
        screen = qapp.primaryScreen()
        home_pos = QPoint(100, 100)
        host.move(home_pos)
        assert host.toggle_popup_target(MAIN_POPUP_TARGET, screen.availableGeometry().center()) is True
        shield = host._active_popup.shield
        assert shield is not None and shield._target is host
        windows = list(shield.windows)
        assert any(w.isVisible() for w in windows)

        if signal_kind == "geometryChanged":
            screen.geometryChanged.emit(screen.geometry())
        elif signal_kind == "availableGeometryChanged":
            screen.availableGeometryChanged.emit(screen.availableGeometry())
        elif signal_kind == "screenAdded":
            qapp.screenAdded.emit(screen)
        else:
            qapp.screenRemoved.emit(screen)
        qapp.processEvents()

        assert host._active_popup is None
        assert host.pos() == home_pos
        assert shield._disposed is True
        assert all(sip.isdeleted(w) or not w.isVisible() for w in windows)
    finally:
        host.hide()
        host.deleteLater()
        qapp.processEvents()


def test_popup_shield_topology_signal_disposes_lingering_shield_and_disconnects(
    qapp, monkeypatch
):
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", lambda _: None)
    host = _MinimalPopupHost()
    host.show()
    qapp.processEvents()
    try:
        screen = qapp.primaryScreen()
        assert host.toggle_popup_target(MAIN_POPUP_TARGET, screen.availableGeometry().center()) is True
        shield = host._active_popup.shield
        win = next(w for w in shield.windows if w.screen() == screen)

        # Press outside -> popup dismisses, shield lingers waiting for release.
        QTest.mousePress(win, Qt.MouseButton.LeftButton, pos=QPoint(8, 8))
        qapp.processEvents()
        assert host._active_popup is None
        assert shield._target is None and not shield._disposed
        assert not sip.isdeleted(win) and win.isVisible()

        # Display topology change while lingering must dispose immediately.
        screen.availableGeometryChanged.emit(screen.availableGeometry())
        qapp.processEvents()
        assert shield._disposed is True
        assert sip.isdeleted(win) or not win.isVisible()
        assert shield not in getattr(host, "_lingering_shields", set())

        # Re-emitting every topology signal after disposal must not raise or re-trigger callback.
        post_calls: list[int] = []
        monkeypatch.setattr(
            shield,
            "_on_display_topology_changed",
            lambda *a: post_calls.append(1),
        )
        screen.geometryChanged.emit(screen.geometry())
        screen.availableGeometryChanged.emit(screen.availableGeometry())
        qapp.screenAdded.emit(screen)
        qapp.screenRemoved.emit(screen)
        qapp.processEvents()
        assert post_calls == []
    finally:
        host.hide()
        host.deleteLater()
        qapp.processEvents()


def test_popup_shield_lingering_hard_cap_disposes_despite_stuck_mouse_move(
    qapp, monkeypatch
):
    monkeypatch.setattr(global_hotkeys, "set_outside_click_watch_enabled", lambda _: None)
    assert PopupClickShield._LINGER_IDLE_MS <= 15_000
    assert PopupClickShield._LINGER_MAX_MS <= 30_000
    assert PopupClickShield._LINGER_IDLE_MS < PopupClickShield._LINGER_MAX_MS

    monkeypatch.setattr(PopupClickShield, "_LINGER_IDLE_MS", 80)
    monkeypatch.setattr(PopupClickShield, "_LINGER_MAX_MS", 180)

    host = _MinimalPopupHost()
    host.show()
    qapp.processEvents()
    try:
        screen = qapp.primaryScreen()
        assert host.toggle_popup_target(MAIN_POPUP_TARGET, screen.availableGeometry().center()) is True
        shield = host._active_popup.shield
        win = next(w for w in shield.windows if w.screen() == screen)

        QTest.mousePress(win, Qt.MouseButton.LeftButton, pos=QPoint(8, 8))
        qapp.processEvents()
        assert shield._target is None and not shield._disposed
        assert shield._idle is not None and shield._idle.interval() == 80
        assert shield._hard_cap is not None and shield._hard_cap.interval() == 180

        # Flood MouseMove with stuck LeftButton every 25ms (continuously resets _idle).
        deadline = time.monotonic() + 0.6
        step = 0
        while not shield._disposed and time.monotonic() < deadline:
            if not sip.isdeleted(win):
                local = QPointF(10 + (step % 20), 10)
                ev = QMouseEvent(
                    QEvent.Type.MouseMove,
                    local,
                    QPointF(win.mapToGlobal(local.toPoint())),
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                qapp.sendEvent(win, ev)
            qapp.processEvents()
            time.sleep(0.025)
            step += 1

        assert shield._disposed is True, "hard cap must dispose lingering shield despite MouseMove"
        assert sip.isdeleted(win) or not win.isVisible()
    finally:
        host.hide()
        host.deleteLater()
        qapp.processEvents()


# ── 4. ui/window/grayscale_mixin.py: non-modal offscreen warnings ─────────


class _GrayscaleHost(GrayscaleMixin, QWidget):
    def __init__(self, tray_calls: list[tuple]):
        super().__init__()
        self.cfg = config.default_hotkey_config()
        self.grayscale_overlay = None
        self.region_grayscale_overlay = None
        self.tray_icon = SimpleNamespace(
            showMessage=lambda title, msg, icon, ms: tray_calls.append((title, msg, icon, ms))
        )
        self.resize(200, 160)


def test_grayscale_warning_non_modal_when_hidden_minimized_or_offscreen(
    qapp, monkeypatch
):
    modal_calls: list[tuple] = []
    tray_calls: list[tuple] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda parent, title, msg: modal_calls.append((parent, title, msg))),
    )

    host = _GrayscaleHost(tray_calls)
    try:
        # 1) Hidden window -> non-modal tray message, no QMessageBox.warning
        host.hide()
        host._warn_grayscale("灰度滤镜", "hidden error")
        assert modal_calls == []
        assert len(tray_calls) == 1
        assert tray_calls[-1] == (
            "灰度滤镜",
            "hidden error",
            QSystemTrayIcon.MessageIcon.Warning,
            6000,
        )

        # 2) Minimized window -> non-modal tray message, no QMessageBox.warning
        host.show()
        qapp.processEvents()
        monkeypatch.setattr(host, "isMinimized", lambda: True)
        host._warn_grayscale("灰度滤镜", "minimized error")
        assert modal_calls == []
        assert len(tray_calls) == 2
        monkeypatch.undo()
        monkeypatch.setattr(
            QMessageBox,
            "warning",
            staticmethod(lambda parent, title, msg: modal_calls.append((parent, title, msg))),
        )

        # 3) Off-screen window -> non-modal tray message, no QMessageBox.warning
        host.show()
        host.move(99_999, 99_999)
        qapp.processEvents()
        host._warn_grayscale("灰度滤镜", "offscreen error")
        assert modal_calls == []
        assert len(tray_calls) == 3

        # 4) Visible on active screen -> modal QMessageBox.warning preserved
        screen_geo = qapp.primaryScreen().geometry()
        host.move(screen_geo.topLeft() + QPoint(24, 24))
        qapp.processEvents()
        host._warn_grayscale("灰度滤镜", "visible error")
        assert len(modal_calls) == 1
        assert modal_calls[0][1:] == ("灰度滤镜", "visible error")
        assert len(tray_calls) == 3
    finally:
        host.hide()
        host.deleteLater()
        qapp.processEvents()


def test_all_grayscale_mixin_error_paths_route_through_warn_grayscale(
    qapp, monkeypatch
):
    modal_calls: list[tuple] = []
    tray_calls: list[tuple] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda parent, title, msg: modal_calls.append((parent, title, msg))),
    )

    class FailingController:
        is_available = True
        is_healthy = True

        def __init__(self, err: str = "boom", *, active: bool = False, raise_on_toggle: bool = False):
            self.is_active = active
            self.last_error = err
            self._raise_on_toggle = raise_on_toggle

        def set_target(self, _t): pass
        def set_mode(self, _m): pass
        def set_backend(self, _b): pass
        def set_present_mode(self, _p): pass
        def set_regions(self, _r): pass
        def close(self): pass

        def set_active(self, active: bool, mode=None) -> bool:
            if not active:
                self.is_active = False
                return True
            return False

        def toggle(self) -> bool:
            if self._raise_on_toggle:
                raise RuntimeError("toggle exploded")
            return False

    import core.mag_grayscale as mg_mod

    class FailingMag(FailingController):
        def __init__(self, mode="luma"):
            super().__init__(err="mag reactivate failed", active=False)

    monkeypatch.setattr(mg_mod, "MagFilterController", FailingMag)

    host = _GrayscaleHost(tray_calls)
    host.hide()  # Hidden host must NEVER open a modal QMessageBox!
    try:
        # Path 1: _apply_grayscale_settings_from_cfg (backend switch while active fails)
        host.cfg["grayscaleFilterBackend"] = "mag"
        host.grayscale_overlay = FailingController(err="old dcomp", active=True)
        host.region_grayscale_overlay = None
        host._apply_grayscale_settings_from_cfg()

        # Path 2: toggle_region_grayscale returns False with last_error
        host.region_grayscale_overlay = FailingController(err="region toggle failed")
        assert host.toggle_region_grayscale() is False

        # Path 3: toggle_region_grayscale raises exception
        host.region_grayscale_overlay = FailingController(raise_on_toggle=True)
        assert host.toggle_region_grayscale() is False

        # Path 4: _restore_after_region_selection(activate_region=True) fails
        host.region_grayscale_overlay = FailingController(err="restore activate failed")
        host._restore_after_region_selection(activate_region=True)

        # Path 5: _restore_after_region_selection(activate_region=None) with resume="region" fails
        host._resume_grayscale_after_select = "region"
        host.region_grayscale_overlay = FailingController(err="restore resume failed")
        host._restore_after_region_selection(activate_region=None)

        assert modal_calls == [], f"Hidden host invoked blocking QMessageBox.warning: {modal_calls}"
        messages = [msg for _title, msg, _icon, _ms in tray_calls]
        assert any("mag reactivate failed" in m for m in messages)
        assert any("region toggle failed" in m for m in messages)
        assert any("toggle exploded" in m for m in messages)
        assert any("restore activate failed" in m for m in messages)
        assert any("restore resume failed" in m for m in messages)
    finally:
        host.deleteLater()
        qapp.processEvents()


# ── 5. ui/hotkey_button.py: cancel_active_capture & deactivation guards ───


def test_hotkey_button_cancel_active_capture_releases_grabs(qapp, monkeypatch):
    from ui import hotkey_button as hb

    grabs = {"gm": 0, "gk": 0, "rm": 0, "rk": 0}
    monkeypatch.setattr(HotkeyButton, "grabMouse", lambda self: grabs.__setitem__("gm", grabs["gm"] + 1))
    monkeypatch.setattr(HotkeyButton, "grabKeyboard", lambda self: grabs.__setitem__("gk", grabs["gk"] + 1))
    monkeypatch.setattr(HotkeyButton, "releaseMouse", lambda self: grabs.__setitem__("rm", grabs["rm"] + 1))
    monkeypatch.setattr(HotkeyButton, "releaseKeyboard", lambda self: grabs.__setitem__("rk", grabs["rk"] + 1))

    assert hb.cancel_active_capture() is False
    assert not capture_active()

    btn = HotkeyButton("pickKey", "F6", allow_mouse=True)
    try:
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        assert btn.waiting_for_key is True
        assert capture_active() is True
        assert (grabs["gm"], grabs["gk"]) == (1, 1)

        assert hb.cancel_active_capture() is True
        assert btn.waiting_for_key is False
        assert capture_active() is False
        assert (grabs["rm"], grabs["rk"]) == (1, 1)
        assert btn.text() == "F6"
        assert hb.cancel_active_capture() is False
    finally:
        btn.deleteLater()
        qapp.processEvents()


def test_hotkey_button_focus_out_and_deactivation_cancel_capture(qapp, monkeypatch):
    grabs = {"gm": 0, "gk": 0, "rm": 0, "rk": 0}
    monkeypatch.setattr(HotkeyButton, "grabMouse", lambda self: grabs.__setitem__("gm", grabs["gm"] + 1))
    monkeypatch.setattr(HotkeyButton, "grabKeyboard", lambda self: grabs.__setitem__("gk", grabs["gk"] + 1))
    monkeypatch.setattr(HotkeyButton, "releaseMouse", lambda self: grabs.__setitem__("rm", grabs["rm"] + 1))
    monkeypatch.setattr(HotkeyButton, "releaseKeyboard", lambda self: grabs.__setitem__("rk", grabs["rk"] + 1))

    host = QWidget()
    btn = HotkeyButton("pickKey", "F6", parent=host, allow_mouse=True)
    host.resize(200, 100)
    host.show()
    qapp.processEvents()
    try:
        # 1) FocusOut cancels active capture and releases grabs.
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        assert btn.waiting_for_key and capture_active()
        qapp.sendEvent(btn, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.ActiveWindowFocusReason))
        assert not btn.waiting_for_key and not capture_active()
        assert (grabs["rm"], grabs["rk"]) == (1, 1)

        # 2) WindowDeactivate on parent window cancels capture and releases grabs.
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        assert btn.waiting_for_key and capture_active()
        qapp.sendEvent(host, QEvent(QEvent.Type.WindowDeactivate))
        assert not btn.waiting_for_key and not capture_active()
        assert (grabs["rm"], grabs["rk"]) == (2, 2)

        # 3) ActivationChange while window is inactive cancels capture.
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        assert btn.waiting_for_key and capture_active()
        monkeypatch.setattr(btn, "isActiveWindow", lambda: False)
        qapp.sendEvent(btn, QEvent(QEvent.Type.ActivationChange))
        assert not btn.waiting_for_key and not capture_active()
        assert (grabs["rm"], grabs["rk"]) == (3, 3)

        # 4) ActivationChange while window IS active does NOT cancel capture.
        monkeypatch.setattr(btn, "isActiveWindow", lambda: True)
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        assert btn.waiting_for_key and capture_active()
        qapp.sendEvent(btn, QEvent(QEvent.Type.ActivationChange))
        assert btn.waiting_for_key and capture_active()
        btn._cancel_capture()
        assert not btn.waiting_for_key and not capture_active()
    finally:
        host.hide()
        host.deleteLater()
        qapp.processEvents()
