"""TDD tests for Workstream A: CSP Companion startup popup fixes, persistent
auto-prompt preference, and forget-pairing controls."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QCheckBox, QWidget

from core import config as core_config
from core import i18n
from core.csp_companion_sync import CSPCompanionSync
from ui.companion_dialog import create_companion_dialog
from ui.window.picker_actions import PickerActionsMixin
from ui.window.sync_mixin import SyncMixin


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture(autouse=True)
def _restore_zh_language():
    prev = i18n.get_language()
    i18n.set_language(i18n.LANG_ZH)
    yield
    i18n.set_language(prev)


# ---------------------------------------------------------------------------
# 1. Config: companionAutoPrompt default + sanitization
# ---------------------------------------------------------------------------

class TestCompanionAutoPromptConfig:
    def test_default_config_enables_companion_auto_prompt(self):
        defaults = core_config.default_hotkey_config()
        assert "companionAutoPrompt" in defaults
        assert defaults["companionAutoPrompt"] is True
        assert "companionAutoPrompt" in core_config._BOOL_KEYS

    def test_sanitize_and_roundtrip_companion_auto_prompt(self, tmp_path, monkeypatch):
        monkeypatch.setattr(core_config, "get_user_data_dir", lambda: str(tmp_path))

        cfg = core_config.load_hotkey_config()
        assert cfg["companionAutoPrompt"] is True

        cfg["companionAutoPrompt"] = False
        core_config.save_hotkey_config(cfg)
        reloaded = core_config.load_hotkey_config()
        assert reloaded["companionAutoPrompt"] is False

        # Non-boolean garbage falls back to default True via _sanitize_types + merge
        sanitized = core_config._merge_with_defaults(
            core_config._sanitize_types({"companionAutoPrompt": "not-a-bool"})
        )
        assert sanitized["companionAutoPrompt"] is True

        # Integer 0 / 1 coerce to bool cleanly
        assert core_config._sanitize_types({"companionAutoPrompt": 0})["companionAutoPrompt"] is False
        assert core_config._sanitize_types({"companionAutoPrompt": 1})["companionAutoPrompt"] is True


# ---------------------------------------------------------------------------
# 2. CSPCompanionSync.clear_session()
# ---------------------------------------------------------------------------

class TestCompanionClearSession:
    def test_clear_session_disconnects_wipes_memory_and_deletes_file(self, tmp_path, monkeypatch):
        sess_file = tmp_path / "csp_companion_session.json"
        monkeypatch.setattr(CSPCompanionSync, "_session_path", staticmethod(lambda: str(sess_file)))

        closed = []

        class _FakeSock:
            def shutdown(self, _how):
                closed.append("shutdown")

            def close(self):
                closed.append("close")

        sync = CSPCompanionSync()
        sync._host = "127.0.0.1"
        sync._port = 32035
        sync._password = "secret"
        sync._candidate_hosts = ["127.0.0.1", "192.168.1.10"]
        sync._connected = True
        sync._sock = _FakeSock()
        sync.consecutive_failures = 3
        sync.ever_connected = True
        sync.last_error = "auth_failed"
        sync._save_session()

        assert sess_file.exists()
        assert sync.has_session() is True

        res = sync.clear_session()

        assert res is True
        assert closed == ["shutdown", "close"]
        assert sync._connected is False
        assert sync._sock is None
        assert sync._host == ""
        assert sync._port == 0
        assert sync._password == ""
        assert sync._candidate_hosts == []
        assert sync.consecutive_failures == 0
        assert sync.ever_connected is False
        assert sync.last_error == ""
        assert sync.has_session() is False
        assert sync.needs_reconnect() is False
        assert not sess_file.exists()

        # Reloading a fresh instance sees no saved session
        fresh = CSPCompanionSync()
        assert fresh.has_session() is False

    def test_clear_session_handles_missing_file_and_oserror_cleanly(self, tmp_path, monkeypatch):
        sess_file = tmp_path / "csp_companion_session.json"
        monkeypatch.setattr(CSPCompanionSync, "_session_path", staticmethod(lambda: str(sess_file)))

        sync = CSPCompanionSync()
        sync._host = "127.0.0.1"
        sync._port = 32035
        sync._password = "pw"
        # File does not exist on disk yet
        assert sync.clear_session() is True
        assert sync.has_session() is False

        # Now create file and make os.remove fail with OSError
        sync._host = "127.0.0.1"
        sync._port = 32035
        sync._password = "pw"
        sync._save_session()
        assert sess_file.exists()
        monkeypatch.setattr(
            "core.csp_companion_sync.os.remove",
            lambda _p: (_ for _ in ()).throw(PermissionError("locked")),
        )
        assert sync.clear_session() is True
        assert sync.has_session() is False


# ---------------------------------------------------------------------------
# 3. SyncMixin.init_memory_sync() startup prompt gating
# ---------------------------------------------------------------------------

class _DummySignal:
    def connect(self, _fn):
        pass


class _FakeSyncThread:
    def __init__(self, has_session: bool = False):
        self.signals = SimpleNamespace(session_event=_DummySignal())
        self.companion_sync = SimpleNamespace(
            has_session=lambda: has_session,
            _has_session=lambda: has_session,
            _connected=False,
        )
        self.software_mode = None
        self.modes_set: list[str] = []
        self.started = False

    def set_software_mode(self, mode: str):
        self.software_mode = mode
        self.modes_set.append(mode)

    def update_versions(self):
        pass

    def start(self):
        self.started = True


class _InitHost(SyncMixin):
    def __init__(self, cfg: dict):
        self.cfg = dict(cfg)
        self.prompt_calls: list[dict] = []

    def maybe_prompt_companion_connection(self, **kwargs):
        self.prompt_calls.append(kwargs)


class TestInitMemorySyncCompanionGating:
    def _run_init(self, monkeypatch, cfg, *, running=None, csp_running=False, has_session=False):
        thread = _FakeSyncThread(has_session=has_session)
        scheduled: list[tuple[int, object]] = []
        monkeypatch.setattr("ui.window.sync_mixin.memory_sync.MemorySyncThread", lambda _w: thread)
        monkeypatch.setattr("ui.window.sync_mixin.is_csp_running", lambda: csp_running)
        monkeypatch.setattr("core.foreground.find_running_drawing_software", lambda: running)
        monkeypatch.setattr(QTimer, "singleShot", lambda ms, fn: scheduled.append((ms, fn)))

        host = _InitHost(cfg)
        host.init_memory_sync()
        return host, thread, scheduled

    def test_auto_mode_no_running_app_does_not_schedule_companion_prompt(self, monkeypatch):
        host, thread, scheduled = self._run_init(
            monkeypatch,
            {"syncSoftware": "auto", "companionAutoPrompt": True},
            running=None,
            csp_running=False,
            has_session=False,
        )
        # Existing sync thread initialization fallback stays intact
        assert thread.software_mode == "csp"
        assert thread.started is True
        # But NO companion popup should be scheduled when CSP is not running!
        assert scheduled == []

    def test_auto_mode_with_csp_running_schedules_with_require_csp_running(self, monkeypatch):
        host, thread, scheduled = self._run_init(
            monkeypatch,
            {"syncSoftware": "auto", "companionAutoPrompt": True},
            running="csp",
            csp_running=True,
            has_session=False,
        )
        assert thread.software_mode == "csp"
        assert len(scheduled) == 1
        scheduled[0][1]()
        assert host.prompt_calls == [{"require_csp_running": True}]

    def test_explicit_csp_memory_mode_never_schedules_companion_prompt(self, monkeypatch):
        host, thread, scheduled = self._run_init(
            monkeypatch,
            {"syncSoftware": "csp", "companionAutoPrompt": True},
            running="csp",
            csp_running=True,
            has_session=False,
        )
        assert thread.software_mode == "csp"
        assert scheduled == []

    def test_companion_mode_requires_csp_running_at_startup(self, monkeypatch):
        # CSP not running -> no popup scheduled
        host_off, thread_off, scheduled_off = self._run_init(
            monkeypatch,
            {"syncSoftware": "companion", "companionAutoPrompt": True},
            running=None,
            csp_running=False,
            has_session=False,
        )
        assert thread_off.software_mode == "companion"
        assert scheduled_off == []

        # CSP running -> scheduled with require_csp_running=True
        host_on, thread_on, scheduled_on = self._run_init(
            monkeypatch,
            {"syncSoftware": "companion", "companionAutoPrompt": True},
            running="csp",
            csp_running=True,
            has_session=False,
        )
        assert thread_on.software_mode == "companion"
        assert len(scheduled_on) == 1
        scheduled_on[0][1]()
        assert host_on.prompt_calls == [{"require_csp_running": True}]

    def test_auto_prompt_disabled_skips_startup_schedule(self, monkeypatch):
        host, _thread, scheduled = self._run_init(
            monkeypatch,
            {"syncSoftware": "auto", "companionAutoPrompt": False},
            running="csp",
            csp_running=True,
            has_session=False,
        )
        assert scheduled == []


# ---------------------------------------------------------------------------
# 4. SyncMixin prompt guards & set_companion_auto_prompt
# ---------------------------------------------------------------------------

class TestCompanionAutoPromptGuards:
    def _make_win(self, cfg=None, *, has_session=False, user_hidden=False):
        class _FakeWin(SyncMixin):
            def __init__(self):
                self.cfg = dict(cfg) if cfg is not None else {"companionAutoPrompt": True}
                self._csp_companion_prompted = False
                self._companion_reconnect_prompted = False
                self._companion_reconnect_pending = False
                self._companion_prompt_scheduled = False
                self._companion_dialog = None
                self._user_hidden = user_hidden
                self.opened: list[tuple[bool, bool]] = []
                self.sync_thread = SimpleNamespace(
                    software_mode="companion",
                    companion_sync=SimpleNamespace(
                        has_session=lambda: has_session,
                        _has_session=lambda: has_session,
                        _connected=False,
                    ),
                )

            def _setup_companion_connection(self, reconnect_mode=False, auto_prompt=False):
                self.opened.append((reconnect_mode, auto_prompt))

        return _FakeWin()

    def test_maybe_prompt_companion_connection_respects_auto_prompt_false(self, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr("ui.window.sync_mixin._defer_setup_prompt", lambda _s: False)
        monkeypatch.setattr(QTimer, "singleShot", lambda _ms, fn: fn())

        win = self._make_win({"companionAutoPrompt": False})
        win.maybe_prompt_companion_connection()
        assert win.opened == []
        assert win._csp_companion_prompted is False

    def test_maybe_prompt_companion_connection_respects_user_hidden(self, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr("ui.window.sync_mixin._defer_setup_prompt", lambda _s: False)
        monkeypatch.setattr(QTimer, "singleShot", lambda _ms, fn: fn())

        win = self._make_win({"companionAutoPrompt": True}, user_hidden=True)
        win.maybe_prompt_companion_connection()
        assert win.opened == []
        assert win._csp_companion_prompted is False

    def test_maybe_prompt_companion_connection_require_csp_running_checks_process_and_foreground(
        self, monkeypatch
    ):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr("ui.window.sync_mixin._defer_setup_prompt", lambda _s: False)
        monkeypatch.setattr(QTimer, "singleShot", lambda _ms, fn: fn())

        win = self._make_win({"companionAutoPrompt": True, "onlyShowInCsp": True})

        # 1. CSP not running -> skipped without marking prompted
        monkeypatch.setattr("ui.window.sync_mixin.is_csp_running", lambda: False)
        win.maybe_prompt_companion_connection(require_csp_running=True)
        assert win.opened == []
        assert win._csp_companion_prompted is False

        # 2. CSP running, but another app is foreground while onlyShowInCsp=True -> skipped
        monkeypatch.setattr("ui.window.sync_mixin.is_csp_running", lambda: True)
        monkeypatch.setattr(win, "_is_csp_or_self_foreground", lambda: False)
        win.maybe_prompt_companion_connection(require_csp_running=True)
        assert win.opened == []
        assert win._csp_companion_prompted is False

        # 3. CSP running & foreground -> prompts once
        monkeypatch.setattr(win, "_is_csp_or_self_foreground", lambda: True)
        win.maybe_prompt_companion_connection(require_csp_running=True)
        assert win.opened == [(False, True)]
        assert win._csp_companion_prompted is True

    def test_maybe_prompt_companion_reconnection_respects_auto_prompt_false(self, qapp, monkeypatch):
        from PyQt6.QtWidgets import QSystemTrayIcon

        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr("ui.window.sync_mixin._defer_setup_prompt", lambda _s: False)
        monkeypatch.setattr("ui.window.sync_mixin.is_csp_running", lambda: True)
        monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
        monkeypatch.setattr(QTimer, "singleShot", lambda _ms, fn: fn())

        tray_messages = []
        win = self._make_win(
            {"companionAutoPrompt": False, "onlyShowInCsp": False},
            has_session=True,
            user_hidden=True,
        )
        win._companion_reconnect_pending = True
        win.tray_icon = SimpleNamespace(
            showMessage=lambda *args: tray_messages.append(args)
        )

        win.maybe_prompt_companion_reconnection()
        assert win.opened == []
        assert tray_messages == []
        assert win._companion_reconnect_pending is False
        assert win._companion_reconnect_prompted is False

    def test_maybe_prompt_companion_reconnection_defers_while_picker_active(self, qapp, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr("ui.window.sync_mixin._defer_setup_prompt", lambda _s: False)
        monkeypatch.setattr("ui.window.sync_mixin.is_csp_running", lambda: True)
        monkeypatch.setattr(QTimer, "singleShot", lambda _ms, fn: fn())

        win = self._make_win({"companionAutoPrompt": True, "onlyShowInCsp": False}, has_session=True)
        win.picker_overlay = SimpleNamespace(is_active=True)

        win.maybe_prompt_companion_reconnection()
        assert win.opened == []
        assert win._companion_reconnect_pending is True
        assert win._companion_reconnect_prompted is False

    def test_maybe_prompt_companion_connection_skips_while_picker_active(self, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr("ui.window.sync_mixin._defer_setup_prompt", lambda _s: False)
        monkeypatch.setattr(QTimer, "singleShot", lambda _ms, fn: fn())

        win = self._make_win({"companionAutoPrompt": True}, has_session=False)
        win.picker_overlay = SimpleNamespace(is_active=True)

        win.maybe_prompt_companion_connection()
        assert win.opened == []
        assert win._csp_companion_prompted is False

    def test_set_companion_auto_prompt_persists_and_syncs_sidebar(self, qapp, monkeypatch):
        saved_cfgs = []
        monkeypatch.setattr(core_config, "save_hotkey_config", lambda c: saved_cfgs.append(dict(c)))

        cb = QCheckBox()
        cb.setChecked(True)
        cb_signals = []
        cb.stateChanged.connect(lambda state: cb_signals.append(state))

        win = self._make_win({"companionAutoPrompt": True})
        win.settings_sidebar = SimpleNamespace(
            cfg={"companionAutoPrompt": True},
            cb_companion_auto_prompt=cb,
        )

        win.set_companion_auto_prompt(False)
        assert win.cfg["companionAutoPrompt"] is False
        assert len(saved_cfgs) == 1
        assert saved_cfgs[0]["companionAutoPrompt"] is False
        assert cb.isChecked() is False
        assert win.settings_sidebar.cfg["companionAutoPrompt"] is False
        assert cb_signals == []  # signals blocked while syncing UI

        win.set_companion_auto_prompt(True)
        assert win.cfg["companionAutoPrompt"] is True
        assert cb.isChecked() is True
        assert cb_signals == []

    def test_setup_companion_connection_passes_auto_prompt_args(self, qapp, monkeypatch):
        captured = {}

        class _FakeDlg:
            def show(self): pass
            def raise_(self): pass
            def activateWindow(self): pass
            def isVisible(self): return False

        def fake_create(parent=None, **kwargs):
            captured.update(kwargs)
            return _FakeDlg()

        monkeypatch.setattr("ui.companion_dialog.create_companion_dialog", fake_create)

        host = SyncMixin()
        host.cfg = {"companionAutoPrompt": False}
        host.sync_thread = SimpleNamespace()
        host._companion_dialog = None

        host._setup_companion_connection(reconnect_mode=False, auto_prompt=True)
        assert captured["auto_show_without_activating"] is True
        assert captured["auto_prompt_enabled"] is False
        assert captured["on_auto_prompt_changed_cb"] == host.set_companion_auto_prompt


# ---------------------------------------------------------------------------
# 5. Companion Dialog: suppress auto-prompt checkbox
# ---------------------------------------------------------------------------

class TestCompanionDialogSuppressCheckbox:
    def test_auto_prompt_dialog_shows_suppress_checkbox_and_persists_immediately(self, qapp):
        changes: list[bool] = []
        dlg = create_companion_dialog(
            None,
            reconnect_mode=False,
            auto_show_without_activating=True,
            auto_prompt_enabled=True,
            on_auto_prompt_changed_cb=lambda enabled: changes.append(enabled),
            find_qr_window_cb=lambda: None,
        )
        try:
            cb = getattr(dlg, "_suppress_auto_prompt_cb", None)
            assert isinstance(cb, QCheckBox)
            assert cb.isChecked() is False
            dlg.show()
            qapp.processEvents()
            assert cb.isVisible() is True

            # Ticking "don't auto-prompt again" persists False immediately
            cb.setChecked(True)
            assert changes == [False]

            # Closing via reject keeps False persisted (no revert)
            dlg.reject()
            assert changes == [False]
        finally:
            dlg.close()

    def test_auto_prompt_dialog_toggle_back_re_enables(self, qapp):
        changes: list[bool] = []
        dlg = create_companion_dialog(
            None,
            reconnect_mode=True,
            auto_show_without_activating=True,
            auto_prompt_enabled=False,
            on_auto_prompt_changed_cb=lambda enabled: changes.append(enabled),
            find_qr_window_cb=lambda: None,
        )
        try:
            cb = dlg._suppress_auto_prompt_cb
            assert isinstance(cb, QCheckBox)
            assert cb.isChecked() is True
            assert changes == []  # initial state does not fire callback

            cb.setChecked(False)
            assert changes == [True]
        finally:
            dlg.close()

    def test_manual_dialog_omits_suppress_checkbox(self, qapp):
        dlg = create_companion_dialog(
            None,
            reconnect_mode=False,
            auto_show_without_activating=False,
            find_qr_window_cb=lambda: None,
        )
        try:
            assert getattr(dlg, "_suppress_auto_prompt_cb", None) is None
        finally:
            dlg.close()

    def test_dialog_suppress_checkbox_translated_in_english(self, qapp):
        i18n.set_language(i18n.LANG_EN)
        dlg = create_companion_dialog(
            None,
            auto_show_without_activating=True,
            find_qr_window_cb=lambda: None,
        )
        try:
            cb = dlg._suppress_auto_prompt_cb
            assert isinstance(cb, QCheckBox)
            assert "不再自动弹出" not in cb.text()
            assert "Settings" in cb.text() or "automatically" in cb.text().lower()
        finally:
            dlg.close()


# ---------------------------------------------------------------------------
# 6. Settings Sync Panel & Sidebar: checkbox + forget pairing button
# ---------------------------------------------------------------------------

@pytest.fixture
def sidebar_with_companion(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(core_config, "get_user_data_dir", lambda: str(tmp_path))

    class _StubCompanion:
        def __init__(self):
            self._connected = False
            self._session = False
            self.clear_calls = 0

        def has_session(self):
            return self._session

        def _has_session(self):
            return self._session

        def needs_reconnect(self):
            return False

        def _disconnect(self):
            self._connected = False

        def clear_session(self):
            self.clear_calls += 1
            self._connected = False
            self._session = False
            return True

    class _StubSyncThread:
        def __init__(self):
            self.software_mode = "csp"
            self.companion_sync = _StubCompanion()
            self.reset_calls = 0

        def set_software_mode(self, mode):
            self.software_mode = mode

        def reset_companion_reconnect_state(self):
            self.reset_calls += 1

    class _StubMain(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = core_config.load_hotkey_config()
            self.sync_thread = _StubSyncThread()
            self._companion_reconnect_pending = False
            self._companion_reconnect_prompted = False
            self.switched_modes: list[str] = []

        def switch_sync_software_mode(self, mode):
            self.switched_modes.append(mode)
            self.sync_thread.set_software_mode(mode)

        def on_settings_saved(self):
            pass

        def zoom_ui(self, _factor):
            pass

        def update_window_flags(self):
            pass

        def update_no_focus_policies(self):
            pass

    from ui.settings_sidebar import SettingsSidebar

    main = _StubMain()
    sb = SettingsSidebar(main)
    main.settings_sidebar = sb
    yield sb, main
    sb.close()
    main.close()


class TestSyncPanelAutoPromptAndForget:
    def test_cb_companion_auto_prompt_round_trips_and_visibility(self, sidebar_with_companion):
        sb, _main = sidebar_with_companion

        assert hasattr(sb, "cb_companion_auto_prompt")
        assert isinstance(sb.cb_companion_auto_prompt, QCheckBox)
        assert sb.cb_companion_auto_prompt.toolTip().strip() != ""
        assert sb.cb_companion_auto_prompt.isChecked() is True

        # Uncheck -> saves False -> persists across refresh_ui
        sb.cb_companion_auto_prompt.setChecked(False)
        assert sb.cfg["companionAutoPrompt"] is False
        assert core_config.load_hotkey_config()["companionAutoPrompt"] is False

        sb.refresh_ui()
        assert sb.cb_companion_auto_prompt.isChecked() is False

        # Visibility: shown for auto / companion / csp, hidden for sai / udm / ps / photocraft
        for mode, expected_vis in [
            ("auto", True),
            ("companion", True),
            ("csp", True),
            ("sai", False),
            ("udm", False),
            ("ps", False),
            ("photocraft", False),
        ]:
            idx = sb.combo_software.findData(mode)
            assert idx >= 0
            sb.combo_software.blockSignals(True)
            sb.combo_software.setCurrentIndex(idx)
            sb.combo_software.blockSignals(False)
            sb.update_version_visibility()
            assert sb.cb_companion_auto_prompt.isHidden() is (not expected_vis), mode

    def test_on_software_changed_does_not_prompt_for_csp_memory_mode(
        self, sidebar_with_companion, monkeypatch
    ):
        sb, main = sidebar_with_companion
        scheduled = []
        monkeypatch.setattr(QTimer, "singleShot", lambda _ms, fn: scheduled.append(fn))

        prompted = []
        main.maybe_prompt_companion_connection = lambda: prompted.append(True)

        # Switching to legacy CSP memory mode must NOT schedule companion prompt
        idx_csp = sb.combo_software.findData("csp")
        sb.combo_software.blockSignals(True)
        sb.combo_software.setCurrentIndex(idx_csp)
        sb.combo_software.blockSignals(False)
        sb._on_software_changed("CLIP Studio Paint")
        assert scheduled == []
        assert prompted == []

        # Switching to Companion mode DOES schedule prompt
        idx_comp = sb.combo_software.findData("companion")
        sb.combo_software.blockSignals(True)
        sb.combo_software.setCurrentIndex(idx_comp)
        sb.combo_software.blockSignals(False)
        sb._on_software_changed("CSP Companion")
        assert len(scheduled) == 1
        scheduled[0]()
        assert prompted == [True]

    def test_forget_pairing_button_visibility_and_action(self, sidebar_with_companion):
        sb, main = sidebar_with_companion
        c = main.sync_thread.companion_sync

        assert hasattr(sb, "btn_companion_forget")

        # 1. No saved session -> hidden
        c._session = False
        c._connected = False
        sb._refresh_companion_status()
        assert sb.btn_companion_forget.isHidden() is True

        # 2. Saved session + connected -> visible
        c._session = True
        c._connected = True
        sb._refresh_companion_status()
        assert sb.btn_companion_forget.isHidden() is False
        assert sb.btn_companion_disconnect.isHidden() is False

        # 3. Saved session + disconnected -> still visible
        c._connected = False
        sb._refresh_companion_status()
        assert sb.btn_companion_forget.isHidden() is False
        assert sb.btn_companion_reconnect.isHidden() is False

        # 4. Clicking Forget Pairing clears session, updates UI, and resets auto mode from companion -> csp
        idx_auto = sb.combo_software.findData("auto")
        sb.combo_software.blockSignals(True)
        sb.combo_software.setCurrentIndex(idx_auto)
        sb.combo_software.blockSignals(False)
        main.sync_thread.software_mode = "companion"
        main._companion_reconnect_pending = True

        sb.btn_companion_forget.click()

        assert c.clear_calls == 1
        assert c.has_session() is False
        assert sb.btn_companion_forget.isHidden() is True
        assert "未设置" in sb.lbl_companion_status.text()
        assert main._companion_reconnect_pending is False
        assert main.sync_thread.reset_calls == 1
        assert main.sync_thread.software_mode == "csp"

    def test_new_sync_panel_strings_translated_in_english(self, sidebar_with_companion):
        sb, _main = sidebar_with_companion
        i18n.set_language(i18n.LANG_EN)
        sb.retranslate()

        assert "自动弹出" not in sb.cb_companion_auto_prompt.text()
        assert "关闭后" not in sb.cb_companion_auto_prompt.toolTip()
        assert "忘记配对" not in sb.btn_companion_forget.text()
        assert "清除已保存" not in sb.btn_companion_forget.toolTip()


# ---------------------------------------------------------------------------
# 7. PickerActionsMixin.on_settings_saved() companion prompt gating
# ---------------------------------------------------------------------------

class TestOnSettingsSavedCompanionGating:
    def _run_on_settings_saved(self, monkeypatch, cfg, *, active_mode="csp", csp_running=False):
        prompt_calls: list[dict] = []

        class _FakeHost(PickerActionsMixin):
            def __init__(self):
                self.cfg = dict(cfg)
                self._current_module = "hsv"
                self.follow_mouse_active = False
                self.sync_thread = SimpleNamespace(
                    software_mode=active_mode,
                    companion_sync=SimpleNamespace(
                        has_session=lambda: False,
                        _has_session=lambda: False,
                        _connected=False,
                    ),
                    set_software_mode=lambda m: setattr(self.sync_thread, "software_mode", m),
                    update_versions=lambda: None,
                )

            def update_hotkey_bindings(self): pass
            def update_window_flags(self): pass
            def update_no_focus_policies(self): pass
            def check_foreground_window(self): pass

            def switch_sync_software_mode(self, mode):
                self.sync_thread.software_mode = mode

            def maybe_prompt_companion_connection(self, **kwargs):
                prompt_calls.append(kwargs)

        monkeypatch.setattr(core_config, "load_hotkey_config", lambda: dict(cfg))
        monkeypatch.setattr(PickerActionsMixin, "_is_wheel_enabled", lambda _s: True)
        monkeypatch.setattr(PickerActionsMixin, "_is_lab_enabled", lambda _s: False)
        monkeypatch.setattr(PickerActionsMixin, "_apply_grayscale_settings_from_cfg", lambda _s: None)
        monkeypatch.setattr(PickerActionsMixin, "_apply_workspace_settings", lambda _s, _w, _l: None)
        monkeypatch.setattr("ui.window.picker_actions.is_csp_running", lambda: csp_running, raising=False)

        host = _FakeHost()
        host.on_settings_saved()
        return prompt_calls

    def test_on_settings_saved_does_not_prompt_in_csp_memory_mode(self, monkeypatch):
        calls = self._run_on_settings_saved(
            monkeypatch,
            {"syncSoftware": "csp", "companionAutoPrompt": True},
            active_mode="csp",
            csp_running=True,
        )
        assert calls == []

    def test_on_settings_saved_does_not_prompt_in_auto_mode_when_csp_not_running(self, monkeypatch):
        calls = self._run_on_settings_saved(
            monkeypatch,
            {"syncSoftware": "auto", "companionAutoPrompt": True},
            active_mode="companion",
            csp_running=False,
        )
        assert calls == []

    def test_on_settings_saved_does_not_prompt_in_auto_mode_when_active_mode_is_csp(self, monkeypatch):
        calls = self._run_on_settings_saved(
            monkeypatch,
            {"syncSoftware": "auto", "companionAutoPrompt": True},
            active_mode="csp",
            csp_running=True,
        )
        assert calls == []

    def test_on_settings_saved_prompts_in_auto_mode_when_active_companion_and_csp_running(
        self, monkeypatch
    ):
        calls = self._run_on_settings_saved(
            monkeypatch,
            {"syncSoftware": "auto", "companionAutoPrompt": True},
            active_mode="companion",
            csp_running=True,
        )
        assert calls == [{"require_csp_running": True}]

    def test_on_settings_saved_prompts_in_explicit_companion_mode(self, monkeypatch):
        calls = self._run_on_settings_saved(
            monkeypatch,
            {"syncSoftware": "companion", "companionAutoPrompt": True},
            active_mode="companion",
            csp_running=False,
        )
        assert calls == [{"require_csp_running": False}]
