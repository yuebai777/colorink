"""Tests for DCompGrayscaleController."""
import pytest
from core.dcomp_grayscale import DCompGrayscaleController


def test_dcomp_controller_interface():
    c = DCompGrayscaleController(mode="oklch")
    assert c.target == "all"
    assert "all" in c.available_screens()
    assert isinstance(c.is_available, bool)
    assert isinstance(c.is_active, bool)
    assert isinstance(c.is_healthy, bool)

    # 模式切换
    c.set_mode("luma")
    assert c._mode == "luma"
    c.set_mode("oklch")
    assert c._mode == "oklch"
    with pytest.raises(ValueError):
        c.set_mode("invalid_mode")

    # 目标屏幕切换
    c.set_target("all")
    assert c.target == "all"
    c.set_target("0")
    assert c.target == "0"
    c.set_target("1: 显示器 (1920x1080)")
    assert c.target == "1"

    # 统计与生命周期操作
    stats = c.get_stats()
    assert isinstance(stats, dict)
    assert "capture_frames" in stats
    assert "present_frames" in stats

    c.prepare()
    c.stop()
    c.close()


def test_dcomp_controller_offline_fallback(monkeypatch):
    monkeypatch.setattr(DCompGrayscaleController, "_find_dll", lambda *args: None)
    c = DCompGrayscaleController()
    assert not c.is_available
    assert not c.is_active
    assert not c.is_healthy
    assert not c.set_active(True)
    assert "未找到" in c.last_error or "不可用" in c.last_error


def test_dcomp_controller_unhealthy_aborts():
    class DummyDLL:
        def dcomp_filter_set_active(self, active): return True
        def dcomp_filter_set_mode(self, mode): pass
        def dcomp_filter_set_target(self, target): return True
        def dcomp_filter_is_healthy(self): return False
        def dcomp_filter_cleanup(self): pass
        def dcomp_filter_get_stats(self, buf): pass

    c = DCompGrayscaleController()
    c._dll = DummyDLL()
    assert not c.set_active(True)
    assert "失败" in c.last_error or "异常" in c.last_error


def test_hotkey_mixin_grayscale_fallback_to_mag(monkeypatch):
    from ui.window.hotkey_mixin import HotkeyMixin
    from ui.window.picker_actions import PickerActionsMixin
    from core.mag_grayscale import MagFilterController

    class FakeBrokenController:
        last_error = "DComp 屏幕捕获失败"
        def toggle(self):
            return False
        def set_active(self, active):
            return False
        def close(self):
            pass

    class FakeHost(HotkeyMixin, PickerActionsMixin):
        def __init__(self):
            self.cfg = {"grayscaleFilterBackend": "dcomp"}
            self.grayscale_overlay = FakeBrokenController()
            self.region_grayscale_overlay = None

        def _sync_sidebar_grayscale_ui(self):
            pass

    host = FakeHost()
    monkeypatch.setattr(MagFilterController, "is_available", True)
    monkeypatch.setattr(MagFilterController, "toggle", lambda self: True)

    host.on_hotkey_triggered("grayscaleFilterKey")
    assert isinstance(host.grayscale_overlay, MagFilterController)
    assert host.cfg["grayscaleFilterBackend"] == "mag"


def test_dcomp_set_active_checks_delta_stats_not_cumulative():
    """If present_frames was > 0 from an earlier session and the current activation
    becomes unhealthy on the second poll, set_active(True) must not break early on
    stale cumulative present_frames."""
    class StaleStatsThenUnhealthyDLL:
        def __init__(self):
            self.health_checks = 0

        def dcomp_filter_set_active(self, active):
            return True

        def dcomp_filter_set_mode(self, mode):
            pass

        def dcomp_filter_set_target(self, target):
            return True

        def dcomp_filter_is_healthy(self):
            self.health_checks += 1
            # First check is healthy, second check fails (as when DuplicateOutput fails after retry)
            return self.health_checks == 1

        def dcomp_filter_cleanup(self):
            pass

        def dcomp_filter_get_stats(self, buf):
            # Cumulative present_frames is stuck at 10 (no new frame in this activation)
            buf[4] = 10

    c = DCompGrayscaleController()
    c._dll = StaleStatsThenUnhealthyDLL()
    assert not c.set_active(True)
    assert c._dll.health_checks >= 2


def test_dcomp_ownership_isolation_between_fullscreen_and_region(monkeypatch):
    """Fullscreen and region DComp controllers share one DLL process-wide; neither
    may hijack, stop, cleanup, or mirror is_active for the other's session."""
    class FakeSharedDLL:
        def __init__(self):
            self.active = False
            self.healthy = True
            self.mode = 0
            self.target = -1
            self.region = (0, 0, 0, 0)
            self.regions = []
            self.cleanup_calls = 0
            self.raise_calls = 0

        def dcomp_filter_raise_overlays(self):
            self.raise_calls += 1

        def dcomp_filter_init(self):
            return True

        def dcomp_filter_set_active(self, active):
            self.active = bool(active)
            return True

        def dcomp_filter_set_mode(self, mode):
            self.mode = int(mode)

        def dcomp_filter_set_target(self, target):
            self.target = int(target)
            return True

        def dcomp_filter_is_active(self):
            return self.active

        def dcomp_filter_is_healthy(self):
            return self.healthy

        def dcomp_filter_get_screen_count(self):
            return 1

        def dcomp_filter_get_stats(self, buf):
            buf[4] = 1

        def dcomp_filter_set_region(self, x, y, w, h):
            self.region = (x, y, w, h)
            self.regions = [(x, y, w, h)] if w > 0 and h > 0 else []
            return True

        def dcomp_filter_set_regions(self, arr, count):
            self.regions = [(arr[i].x, arr[i].y, arr[i].w, arr[i].h) for i in range(count)]
            self.region = self.regions[0] if self.regions else (0, 0, 0, 0)
            return True

        def dcomp_filter_cleanup(self):
            self.cleanup_calls += 1
            self.active = False

    shared_dll = FakeSharedDLL()
    DCompGrayscaleController._dll_clients.clear()
    DCompGrayscaleController._active_owner = None
    monkeypatch.setattr(DCompGrayscaleController, "_find_dll", staticmethod(lambda: "fake.dll"))

    def fake_load(self, path):
        self._dll = shared_dll

    monkeypatch.setattr(DCompGrayscaleController, "_load_dll", fake_load)

    fs_ctrl = DCompGrayscaleController(mode="oklch")
    reg_ctrl = DCompGrayscaleController(mode="oklch")

    # 1. Fullscreen owns the shared DLL; region remains inactive & cannot hijack DLL state
    assert fs_ctrl.set_active(True) is True
    assert fs_ctrl.is_active is True
    assert reg_ctrl.is_active is False
    reg_ctrl.raise_overlays()
    assert shared_dll.raise_calls == 0
    fs_ctrl.raise_overlays()
    assert shared_dll.raise_calls == 1

    reg_ctrl.set_regions([(10, 20, 300, 200)])
    reg_ctrl.set_mode("luma")
    reg_ctrl.set_target("1")
    assert reg_ctrl.regions == [(10, 20, 300, 200)]
    assert shared_dll.regions == []
    assert shared_dll.mode == 0
    assert shared_dll.target == -1

    # Deactivating inactive region controller must NOT turn off active fullscreen filter
    assert reg_ctrl.set_active(False) is True
    assert shared_dll.active is True
    assert fs_ctrl.is_active is True

    # 2. Switch to region ownership: DLL now receives region controller's cached params
    assert fs_ctrl.set_active(False) is True
    assert reg_ctrl.set_active(True) is True
    assert reg_ctrl.is_active is True
    assert fs_ctrl.is_active is False
    fs_ctrl.raise_overlays()
    assert shared_dll.raise_calls == 1
    reg_ctrl.raise_overlays()
    assert shared_dll.raise_calls == 2
    assert shared_dll.regions == [(10, 20, 300, 200)]
    assert shared_dll.mode == 1
    assert shared_dll.target == 1

    # 3. Closing fullscreen controller while region controller is still alive keeps DLL intact
    fs_ctrl.close()
    assert shared_dll.cleanup_calls == 0
    assert reg_ctrl.is_active is True

    # 4. Closing the last remaining controller cleans up the shared DLL
    reg_ctrl.close()
    assert shared_dll.cleanup_calls == 1


def test_dcomp_all_ten_inspection_modes_map_to_codes(monkeypatch):
    from core.dcomp_grayscale import INSPECTION_MODES

    assert len(INSPECTION_MODES) == 10
    modes_seen: list[int] = []

    class RecordingDLL:
        def dcomp_filter_init(self): return True
        def dcomp_filter_set_active(self, active): return True
        def dcomp_filter_set_mode(self, mode): modes_seen.append(int(mode))
        def dcomp_filter_set_target(self, target): return True
        def dcomp_filter_is_active(self): return True
        def dcomp_filter_is_healthy(self): return True
        def dcomp_filter_get_mode_count(self): return 10
        def dcomp_filter_get_stats(self, buf): buf[4] = 1
        def dcomp_filter_cleanup(self): pass

    c = DCompGrayscaleController(mode="oklch")
    c._dll = RecordingDLL()
    c._session_claimed = True
    DCompGrayscaleController._active_owner = None
    assert c.supported_mode_count() == 10
    for key, code, _ in INSPECTION_MODES:
        modes_seen.clear()
        c.set_mode(key)
        assert c._mode == key
        assert modes_seen == [code]


def test_dcomp_dll_exports_and_no_d3dcompiler_import():
    from pathlib import Path
    from tools.release.build_native import verify_dcomp_dll

    dll_path = Path(__file__).resolve().parents[1] / "native_dcomp" / "dcomp_filter.dll"
    if not dll_path.is_file():
        pytest.skip("dcomp_filter.dll not present")
    assert verify_dcomp_dll(dll_path, check_freshness=False) == []
    c = DCompGrayscaleController(mode="oklch")
    assert c.is_available
    assert c.supported_mode_count() == 10


def test_toggle_fullscreen_does_not_silently_fallback_to_mag_for_inspection_modes(monkeypatch):
    from ui.window.hotkey_mixin import HotkeyMixin
    from ui.window.picker_actions import PickerActionsMixin
    from core.mag_grayscale import MagFilterController

    class FakeBrokenDComp:
        last_error = "DComp 屏幕捕获失败"
        def toggle(self): return False
        def set_active(self, active): return False
        def close(self): pass

    class FakeHost(HotkeyMixin, PickerActionsMixin):
        def __init__(self, mode):
            self.cfg = {"grayscaleFilterBackend": "dcomp", "grayscaleFilterMode": mode}
            self.grayscale_overlay = FakeBrokenDComp()
            self.region_grayscale_overlay = None

        def _sync_sidebar_grayscale_ui(self):
            pass

    monkeypatch.setattr(MagFilterController, "is_available", True)
    monkeypatch.setattr(MagFilterController, "toggle", lambda self: True)

    host = FakeHost("mirror_h")
    assert host.toggle_fullscreen_grayscale() is False
    assert isinstance(host.grayscale_overlay, FakeBrokenDComp)
    assert host.cfg["grayscaleFilterBackend"] == "dcomp"


def test_independent_scope_modes_and_activate_inspection_mode(tmp_path, monkeypatch):
    from core import config
    from core.mag_grayscale import MagFilterController
    from ui.window.hotkey_mixin import HotkeyMixin
    from ui.window.picker_actions import PickerActionsMixin

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))

    class FakeCtrl:
        def __init__(self, mode):
            self.mode = mode
            self.is_active = False
            self.last_error = ""
        def set_mode(self, mode): self.mode = mode
        def set_target(self, target): pass
        def set_backend(self, backend): pass
        def set_regions(self, regions): pass
        def set_active(self, active, mode=None):
            if mode is not None:
                self.mode = mode
            self.is_active = bool(active)
            return True
        def toggle(self): return self.set_active(not self.is_active, self.mode)

    class FakeHost(HotkeyMixin, PickerActionsMixin):
        def __init__(self):
            self.cfg = config.load_hotkey_config()
            self.cfg["grayscaleFilterBackend"] = "dcomp"
            self.cfg["grayscaleFilterMode"] = "oklch"
            self.cfg["regionGrayscaleFilterMode"] = "mirror_h"
            self.grayscale_overlay = FakeCtrl("oklch")
            self.region_grayscale_overlay = FakeCtrl("mirror_h")

        def _sync_sidebar_grayscale_ui(self):
            pass

    host = FakeHost()
    assert host.activate_inspection_mode("posterize_5", scope="fullscreen") is True
    assert host.cfg["grayscaleFilterMode"] == "posterize_5"
    assert host.cfg["regionGrayscaleFilterMode"] == "mirror_h"
    assert host.grayscale_overlay.is_active is True
    assert host.region_grayscale_overlay.is_active is False

    assert host.activate_inspection_mode("mirror_h", scope="region") is True
    assert host.grayscale_overlay.is_active is False
    assert host.region_grayscale_overlay.is_active is True
    assert host.region_grayscale_overlay.mode == "mirror_h"

    host.cfg["grayscaleFilterBackend"] = "mag"
    host.grayscale_overlay = MagFilterController(mode="luma")
    assert host.activate_inspection_mode("mirror_h", scope="fullscreen") is False
    assert host.set_inspection_default_mode("chroma_heatmap", scope="region") is False


@pytest.mark.parametrize("present_mode", ["gdi", "swapchain"])
def test_dcomp_live_overlay_click_through_and_frame_refresh(present_mode):
    import os
    import sys
    import time

    if sys.platform != "win32":
        pytest.skip("Windows-only Win32 overlay test")

    from tests._win32_overlay_helper import (
        HTTRANSPARENT,
        MA_NOACTIVATE,
        REQUIRED_OVERLAY_EX_STYLE,
        WDA_EXCLUDEFROMCAPTURE,
        WM_MOUSEACTIVATE,
        WM_NCHITTEST,
        WS_EX_NOREDIRECTIONBITMAP,
        CrossProcessTargetWindow,
        enum_visible_pid_windows_by_title,
        get_display_affinity,
        get_ex_style,
        get_foreground_window,
        send_message,
    )

    required_style = REQUIRED_OVERLAY_EX_STYLE | (
        WS_EX_NOREDIRECTIONBITMAP if present_mode == "swapchain" else 0
    )

    def _wait_for_overlays(timeout: float = 0.8) -> list[int]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = enum_visible_pid_windows_by_title(os.getpid(), "ColorinkDCompOverlay")
            if found:
                return found
            time.sleep(0.02)
        return enum_visible_pid_windows_by_title(os.getpid(), "ColorinkDCompOverlay")

    def _wait_for_present_increment(ctrl, before: int, timeout: float = 0.8) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            now = ctrl.get_stats().get("present_frames", 0)
            if now > before:
                return now
            time.sleep(0.02)
        return ctrl.get_stats().get("present_frames", 0)

    def _assert_overlay_invariants(overlays: list[int], target: CrossProcessTargetWindow) -> None:
        assert len(overlays) >= 1
        for hwnd in overlays:
            ex_style = get_ex_style(hwnd)
            assert (ex_style & required_style) == required_style, (
                f"overlay 0x{hwnd:x} ({present_mode}) missing ex-styles: got 0x{ex_style:08x}, "
                f"need 0x{required_style:08x}"
            )
            assert send_message(hwnd, WM_NCHITTEST) == HTTRANSPARENT
            assert send_message(hwnd, WM_MOUSEACTIVATE) == MA_NOACTIVATE
            assert get_display_affinity(hwnd) == WDA_EXCLUDEFROMCAPTURE
        hit = target.hit_test()
        assert hit == target.hwnd, f"cross-process hit returned 0x{hit:x}, expected target 0x{target.hwnd:x}"
        assert get_foreground_window() not in overlays

    ctrl = DCompGrayscaleController(mode="oklch")
    if not ctrl.is_available:
        if os.environ.get("CI"):
            pytest.skip("dcomp_filter.dll unavailable on CI")
        pytest.fail("dcomp_filter.dll unavailable locally")
    ctrl.set_present_mode(present_mode)

    with CrossProcessTargetWindow(120, 120, 260, 200) as target:
        assert target.hit_test() == target.hwnd
        try:
            ok = ctrl.set_active(True)
            if not ok:
                if os.environ.get("CI"):
                    pytest.skip(f"Headless CI has no DXGI Desktop Duplication output: {ctrl.last_error}")
                pytest.fail(f"DComp activation ({present_mode}) failed: {ctrl.last_error}")

            ctrl.raise_overlays()
            time.sleep(0.12)
            overlays = _wait_for_overlays()
            _assert_overlay_invariants(overlays, target)

            before = ctrl.get_stats().get("present_frames", 0)
            target.toggle_color()
            assert _wait_for_present_increment(ctrl, before) > before

            # Switch to mirror_h mode and confirm hit-through and live refresh persist.
            ctrl.set_mode("mirror_h")
            ctrl.raise_overlays()
            time.sleep(0.1)
            before = ctrl.get_stats().get("present_frames", 0)
            target.toggle_color()
            assert _wait_for_present_increment(ctrl, before) > before
            overlays = _wait_for_overlays()
            _assert_overlay_invariants(overlays, target)

            # Switch to region mode covering the target window.
            assert ctrl.set_regions([(120, 120, 260, 200)]) is True
            time.sleep(0.15)
            ctrl.raise_overlays()
            time.sleep(0.05)
            overlays = _wait_for_overlays()
            _assert_overlay_invariants(overlays, target)
            before = ctrl.get_stats().get("present_frames", 0)
            target.toggle_color()
            assert _wait_for_present_increment(ctrl, before) > before
        finally:
            ctrl.set_active(False)
            ctrl.set_present_mode("gdi")
            ctrl.close()
            DCompGrayscaleController._active_owner = None
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline:
                if not enum_visible_pid_windows_by_title(os.getpid(), "ColorinkDCompOverlay"):
                    break
                time.sleep(0.02)
            assert not enum_visible_pid_windows_by_title(os.getpid(), "ColorinkDCompOverlay")


def test_dcomp_present_mode_validation_and_sync(monkeypatch):
    class FakeSharedDLL:
        def __init__(self):
            self.active = False
            self.present_modes: list[int] = []

        def dcomp_filter_init(self): return True
        def dcomp_filter_set_active(self, active):
            self.active = bool(active)
            return True
        def dcomp_filter_set_mode(self, mode): pass
        def dcomp_filter_set_present_mode(self, mode):
            self.present_modes.append(int(mode))
            return True
        def dcomp_filter_set_target(self, target): return True
        def dcomp_filter_is_active(self): return self.active
        def dcomp_filter_is_healthy(self): return True
        def dcomp_filter_get_stats(self, buf): buf[4] = 1
        def dcomp_filter_cleanup(self): self.active = False

    shared = FakeSharedDLL()
    DCompGrayscaleController._dll_clients.clear()
    DCompGrayscaleController._active_owner = None
    monkeypatch.setattr(DCompGrayscaleController, "_find_dll", staticmethod(lambda: "fake.dll"))
    monkeypatch.setattr(DCompGrayscaleController, "_load_dll", lambda self, _p: setattr(self, "_dll", shared))

    fs = DCompGrayscaleController()
    reg = DCompGrayscaleController()
    assert fs.present_mode == "gdi"
    with pytest.raises(ValueError):
        fs.set_present_mode("invalid")

    fs.set_present_mode("swapchain")
    assert fs.present_mode == "swapchain"
    assert shared.present_modes == [1]

    assert fs.set_active(True) is True
    # Non-owner must not overwrite active owner's DLL present mode
    reg.set_present_mode("gdi")
    assert reg.present_mode == "gdi"
    assert shared.present_modes[-1] == 1

    # Handing ownership to reg pushes reg's cached present mode on activation
    assert fs.set_active(False) is True
    assert reg.set_active(True) is True
    assert shared.present_modes[-1] == 0

    reg.close()
    fs.close()


def test_dcomp_wda_error_code_produces_actionable_message():
    class WdaFailDLL:
        def dcomp_filter_init(self): return True
        def dcomp_filter_set_active(self, active): return True
        def dcomp_filter_set_mode(self, mode): pass
        def dcomp_filter_set_present_mode(self, mode): return True
        def dcomp_filter_set_target(self, target): return True
        def dcomp_filter_is_healthy(self): return False
        def dcomp_filter_get_last_error(self): return 1
        def dcomp_filter_get_stats(self, buf): pass
        def dcomp_filter_cleanup(self): pass

    c = DCompGrayscaleController()
    c._dll = WdaFailDLL()
    assert c.set_active(True) is False
    assert "WDA_EXCLUDEFROMCAPTURE" in c.last_error
    assert "Mag" in c.last_error


def test_grayscale_present_mode_config_and_diagnostics(tmp_path, monkeypatch):
    from core import config
    from core.diagnostics import collect_diagnostics

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    cfg = config.load_hotkey_config()
    assert cfg["grayscaleDcompPresentMode"] == "gdi"

    cfg["grayscaleDcompPresentMode"] = "bogus"
    config.save_hotkey_config(cfg)
    reloaded = config.load_hotkey_config()
    assert reloaded["grayscaleDcompPresentMode"] == "gdi"

    reloaded["grayscaleDcompPresentMode"] = "swapchain"
    config.save_hotkey_config(reloaded)
    assert config.load_hotkey_config()["grayscaleDcompPresentMode"] == "swapchain"

    class DummyCtrl:
        def status_lite(self):
            return {"available": True, "active": False, "presentMode": "swapchain"}

    class DummyMixin:
        grayscale_overlay = DummyCtrl()
        region_grayscale_overlay = DummyCtrl()

    report = collect_diagnostics(cfg=reloaded, mixin=DummyMixin(), include_log=False)
    assert "[检视滤镜 Filter]" in report
    assert "presentMode=swapchain" in report


def test_dcomp_present_errors_with_capture_timeout_fails_instead_of_silent_success():
    class PresentErrorDLL:
        def __init__(self):
            self.active = False

        def dcomp_filter_init(self): return True
        def dcomp_filter_set_active(self, active):
            self.active = bool(active)
            return True
        def dcomp_filter_set_mode(self, mode): pass
        def dcomp_filter_set_present_mode(self, mode): return True
        def dcomp_filter_set_target(self, target): return True
        def dcomp_filter_is_active(self): return True
        def dcomp_filter_is_healthy(self): return True
        def dcomp_filter_get_last_error(self): return 4
        def dcomp_filter_get_stats(self, buf):
            if self.active:
                buf[1] = 2  # capture_timeouts incremented
                buf[5] = 1  # present_errors incremented
        def dcomp_filter_cleanup(self): pass

    c = DCompGrayscaleController()
    c._dll = PresentErrorDLL()
    c._ACTIVATION_HEALTH_WAIT_S = 0.08
    c._STATIC_TIMEOUT_MIN_WAIT_S = 0.02
    assert c.set_active(True) is False
    assert "呈现" in c.last_error


def test_dcomp_timeout_error_code_skips_retry_and_reports_actionable_message():
    class TimedOutDLL:
        def __init__(self):
            self.cleanup_calls = 0
            self.set_active_calls = []

        def dcomp_filter_init(self): return True
        def dcomp_filter_set_active(self, active):
            self.set_active_calls.append(bool(active))
            return False if active else True
        def dcomp_filter_set_mode(self, mode): pass
        def dcomp_filter_set_present_mode(self, mode): return True
        def dcomp_filter_set_target(self, target): return True
        def dcomp_filter_is_active(self): return False
        def dcomp_filter_is_healthy(self): return False
        def dcomp_filter_get_last_error(self): return 5
        def dcomp_filter_get_stats(self, buf): pass
        def dcomp_filter_cleanup(self):
            self.cleanup_calls += 1

    c = DCompGrayscaleController()
    c._dll = TimedOutDLL()
    assert c.set_active(True) is False
    assert c._dll.cleanup_calls == 0
    assert c._dll.set_active_calls == [True]
    assert "超时" in c.last_error


def test_dcomp_wda_unsupported_skips_redundant_cleanup_retry():
    class WdaFailDLL:
        def __init__(self):
            self.cleanup_calls = 0

        def dcomp_filter_init(self): return True
        def dcomp_filter_set_active(self, active): return True
        def dcomp_filter_set_mode(self, mode): pass
        def dcomp_filter_set_present_mode(self, mode): return True
        def dcomp_filter_set_target(self, target): return True
        def dcomp_filter_is_active(self): return False
        def dcomp_filter_is_healthy(self): return False
        def dcomp_filter_get_last_error(self): return 1
        def dcomp_filter_get_stats(self, buf): pass
        def dcomp_filter_cleanup(self):
            self.cleanup_calls += 1

    c = DCompGrayscaleController()
    c._dll = WdaFailDLL()
    assert c.set_active(True) is False
    assert c._dll.cleanup_calls == 0
    assert "WDA_EXCLUDEFROMCAPTURE" in c.last_error


def test_toggle_fullscreen_grayscale_reentrancy_guard():
    from ui.window.grayscale_mixin import GrayscaleMixin

    nested_results = []

    class ReentrantController:
        is_active = False
        last_error = ""

        def __init__(self, host):
            self.host = host
            self.calls = 0

        def toggle(self):
            self.calls += 1
            if self.calls == 1:
                nested_results.append(self.host.toggle_fullscreen_grayscale())
            return True

    class Host(GrayscaleMixin):
        def __init__(self):
            self.cfg = {"grayscaleFilterMode": "oklch", "grayscaleFilterBackend": "dcomp"}
            self.grayscale_overlay = ReentrantController(self)
            self.region_grayscale_overlay = None

        def _sync_sidebar_grayscale_ui(self):
            pass

    host = Host()
    assert host.toggle_fullscreen_grayscale() is True
    assert nested_results == [False]
    assert host.grayscale_overlay.calls == 1
    assert host.toggle_fullscreen_grayscale() is True
    assert host.grayscale_overlay.calls == 2


def test_available_screens_follows_native_dcomp_order_when_qt_order_differs(monkeypatch):
    """Regression: Wacom & DELL swapped when Qt screens() order differs from DXGI EnumOutputs."""
    import core.dcomp_grayscale as dg
    from ui.settings.appearance_panel import AppearancePanelMixin

    # Native DXGI reports:
    #   0: \\.\DISPLAY1 (0, 0, 2560x1600)    -> built-in primary (no EDID friendly name)
    #   1: \\.\DISPLAY2 (-1440, 0, 1440x2560) -> DELL P2423D (portrait)
    #   2: \\.\DISPLAY3 (2560, 0, 2560x1600)  -> Wacom DTK168
    native_outputs = [
        ("\\\\.\\DISPLAY1", (0, 0, 2560, 1600)),
        ("\\\\.\\DISPLAY2", (-1440, 0, 1440, 2560)),
        ("\\\\.\\DISPLAY3", (2560, 0, 2560, 1600)),
    ]

    class FakeNativeDLL:
        def __init__(self):
            self.target = -1

        def dcomp_filter_get_screen_count(self):
            return len(native_outputs)

        def dcomp_filter_get_screen_info(self, idx, out_rect_ptr, out_name_buf, name_cap):
            if idx < 0 or idx >= len(native_outputs):
                return False
            dev, (x, y, w, h) = native_outputs[idx]
            if out_rect_ptr is not None:
                rect = out_rect_ptr._obj
                rect.x, rect.y, rect.w, rect.h = x, y, w, h
            if out_name_buf is not None and name_cap > 0:
                out_name_buf.value = dev[: name_cap - 1]
            return True

        def dcomp_filter_set_target(self, target):
            self.target = int(target)
            return True

    fake_dll = FakeNativeDLL()
    monkeypatch.setattr(dg, "_get_query_dll", lambda: fake_dll)
    monkeypatch.setattr(
        dg,
        "_query_display_friendly_names",
        lambda: {
            "\\\\.\\DISPLAY2": "DELL P2423D",
            "\\\\.\\DISPLAY3": "Wacom DTK168",
        },
    )

    expected = [
        "all",
        "0: DISPLAY1 (2560x1600)",
        "1: DELL P2423D (1440x2560)",
        "2: Wacom DTK168 (2560x1600)",
    ]
    assert dg.DCompGrayscaleController.available_screens() == expected
    assert AppearancePanelMixin._grayscale_screen_items() == expected

    # Selecting Wacom DTK168 must pass native index 2 (Wacom), NOT 1 (DELL).
    ctrl = dg.DCompGrayscaleController.__new__(dg.DCompGrayscaleController)
    ctrl._dll = fake_dll
    ctrl._target = "all"
    ctrl._target_index = -1
    ctrl._session_claimed = False
    ctrl.last_error = ""
    ctrl.set_target("2: Wacom DTK168 (2560x1600)")
    assert ctrl.target == "2"
    assert fake_dll.target == 2


def test_win32_fallback_and_worker_thread_monitor_rects_use_primary_first_canonical_order(monkeypatch):
    """When DISPLAY2 is primary and DISPLAY1 is secondary, both fallback & worker thread sort DISPLAY2 first."""
    import sys
    import threading
    import types
    import core.dcomp_grayscale as dg
    import core.region_grayscale as rg

    # Simulate Win32 EnumDisplayMonitors returning DISPLAY1 (secondary) before DISPLAY2 (primary)
    win32_rows = [
        (101, {"Monitor": (3840, -140, 5440, 2420), "Flags": 0, "Device": "\\\\.\\DISPLAY1"}),
        (102, {"Monitor": (0, 0, 3840, 2160), "Flags": 1, "Device": "\\\\.\\DISPLAY2"}),
        (103, {"Monitor": (-2560, 558, 0, 1998), "Flags": 0, "Device": "\\\\.\\DISPLAY3"}),
    ]
    info_by_hmon = {h: info for h, info in win32_rows}

    fake_win32api = types.ModuleType("win32api")
    fake_win32api.EnumDisplayMonitors = lambda: [(h, None, info["Monitor"]) for h, info in win32_rows]
    fake_win32api.GetMonitorInfo = lambda h: dict(info_by_hmon[h])
    monkeypatch.setitem(sys.modules, "win32api", fake_win32api)

    monkeypatch.setattr(dg, "_get_query_dll", lambda: None)
    monkeypatch.setattr(
        dg,
        "_query_display_friendly_names",
        lambda: {
            "\\\\.\\DISPLAY1": "TL160ADMP11-0",
            "\\\\.\\DISPLAY2": "Mi 27 NU",
            "\\\\.\\DISPLAY3": "BenQ LCD",
        },
    )

    screens = dg.enumerate_native_screens(dll=None)
    assert [s["device"] for s in screens] == ["\\\\.\\DISPLAY2", "\\\\.\\DISPLAY1", "\\\\.\\DISPLAY3"]
    assert [s["name"] for s in screens] == ["Mi 27 NU", "TL160ADMP11-0", "BenQ LCD"]
    assert [s["rect"] for s in screens] == [
        (0, 0, 3840, 2160),
        (3840, -140, 1600, 2560),
        (-2560, 558, 2560, 1440),
    ]

    # WindowedMagGrayscale calls enumerate_physical_monitor_rects() from a background thread;
    # its monitor order MUST match canonical primary-first order too.
    worker_rects: list = []

    def _run():
        worker_rects.append(rg.enumerate_physical_monitor_rects())

    t = threading.Thread(target=_run)
    t.start()
    t.join(timeout=5)
    assert worker_rects == [[(0, 0, 3840, 2160), (3840, -140, 1600, 2560), (-2560, 558, 2560, 1440)]]


def test_live_dcomp_screen_info_matches_available_screens():
    """Live Windows check: real dcomp_filter.dll screen info aligns 1-to-1 with available_screens()."""
    import sys
    import pytest
    import core.dcomp_grayscale as dg

    if sys.platform != "win32":
        pytest.skip("Windows-only")
    dll = dg._get_query_dll()
    if dll is None:
        pytest.skip("dcomp_filter.dll not built")

    count = int(dll.dcomp_filter_get_screen_count())
    assert count >= 1

    screens = dg.enumerate_native_screens(dll=dll)
    assert len(screens) == count
    # Index 0 must always be the primary display at (0, 0)
    assert screens[0]["rect"][:2] == (0, 0)

    labels = dg.DCompGrayscaleController.available_screens()
    assert labels[0] == "all"
    assert len(labels) == count + 1
    for i, s in enumerate(screens):
        _, _, w, h = s["rect"]
        assert labels[i + 1] == f"{i}: {s['name']} ({w}x{h})"







