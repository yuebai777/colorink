"""Regression tests for the 开机自启动 toggle in the settings sidebar.

The sidebar used to apply the HKCU Run entry but never wrote the new
``openAtLogin`` value back into ``self.cfg`` when the registry write
succeeded. As a result the checkbox reverted to the old state on the next
``refresh_ui()``, and unchecking could not clear a previously registered Run
key. These tests pin the persist-on-success behavior.
"""

import hashlib
import json
import os
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

from core import autostart, config
from core.config import load_hotkey_config


@pytest.fixture(scope="module")
def qapp():
    """Provide a QApplication for the test module (offscreen)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    # Pin the UI language so text assertions are deterministic regardless of
    # the machine's locale.
    from core import i18n

    i18n.set_language(i18n.LANG_ZH)

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture
def stub_main_window(qapp, tmp_path, monkeypatch):
    """Minimal stub of Colorink main window with an isolated config dir."""
    from core import config as _config
    monkeypatch.setattr(_config, "get_user_data_dir", lambda: str(tmp_path))

    from PyQt6.QtWidgets import QWidget

    class StubMainWindow(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = load_hotkey_config()
            self.cfg.setdefault("ui-theme", "auto")
            self.cfg.setdefault("fontSize", 100)

        def on_settings_saved(self):
            pass

        def zoom_ui(self, *a, **k):
            pass

        def update_window_flags(self):
            pass

        def update_no_focus_policies(self):
            pass

    return StubMainWindow()


@pytest.fixture
def sidebar(stub_main_window, qapp):
    """Create a real SettingsSidebar with a stub parent."""
    from ui.settings_sidebar import SettingsSidebar

    s = SettingsSidebar(stub_main_window)
    s.setVisible(False)
    stub_main_window.settings_sidebar = s
    return s


class TestAutostartToggle:
    def test_enable_persists_open_at_login(self, sidebar):
        with patch("ui.settings_sidebar.autostart.apply_autostart",
                   return_value=True) as apply:
            sidebar.cb_autostart.setChecked(True)

        apply.assert_called_once_with(True)
        assert sidebar.cfg["openAtLogin"] is True

        # refresh_ui() is what happens when the settings window is reopened;
        # the checkbox must stay checked for the freshly loaded config.
        sidebar.refresh_ui()
        assert sidebar.cb_autostart.isChecked() is True

    def test_disable_clears_registry_and_persists(self, sidebar):
        sidebar.cfg["openAtLogin"] = True
        sidebar._persist_config()
        sidebar.refresh_ui()
        assert sidebar.cb_autostart.isChecked() is True

        with patch("ui.settings_sidebar.autostart.apply_autostart",
                   return_value=True) as apply:
            sidebar.cb_autostart.setChecked(False)

        apply.assert_called_once_with(False)
        assert sidebar.cfg["openAtLogin"] is False

    def test_failed_apply_rolls_back(self, sidebar):
        with patch("ui.settings_sidebar.autostart.apply_autostart",
                   return_value=False):
            sidebar.cb_autostart.setChecked(True)

        assert sidebar.cfg["openAtLogin"] is False
        assert sidebar.cb_autostart.isChecked() is False

    def test_tooltip_does_not_claim_admin_rights(self, sidebar):
        tip = sidebar.cb_autostart.toolTip()
        assert "以管理员权限" not in tip
        assert "UAC" not in tip
        assert "不需要管理员权限" in tip

    def test_failed_apply_rollback_does_not_recurse_save_settings(self, sidebar):
        with patch(
            "ui.settings_sidebar.autostart.apply_autostart", return_value=False
        ) as apply:
            sidebar.cb_autostart.setChecked(True)

        apply.assert_called_once_with(True)
        assert sidebar.cfg["openAtLogin"] is False
        assert sidebar.cb_autostart.isChecked() is False

    def test_windows_blocked_banner_and_repair_button(self, sidebar, monkeypatch):
        state = {"blocked": True}
        monkeypatch.setattr(autostart, "is_autostart_supported", lambda: True)
        monkeypatch.setattr(
            autostart, "is_autostart_blocked_by_windows", lambda: state["blocked"]
        )

        def fake_apply(enabled):
            if enabled:
                state["blocked"] = False
            return True

        sidebar.cfg["openAtLogin"] = True
        sidebar._persist_config()
        sidebar.refresh_ui()

        assert not sidebar._autostart_status_row.isHidden()
        assert sidebar.lbl_autostart_status.objectName() == "StatusWarning"
        assert "Windows" in sidebar.lbl_autostart_status.text()
        assert not sidebar.btn_autostart_repair.isHidden()

        with patch("ui.settings_sidebar.autostart.apply_autostart", side_effect=fake_apply) as apply:
            sidebar.btn_autostart_repair.click()

        apply.assert_called_once_with(True)
        assert state["blocked"] is False
        assert sidebar.cfg["openAtLogin"] is True
        assert sidebar.btn_autostart_repair.isHidden()
        assert sidebar._autostart_status_row.isHidden()

    def test_import_config_syncs_open_at_login_with_apply_result(
        self, sidebar, tmp_path, monkeypatch
    ):
        from PyQt6.QtWidgets import QFileDialog, QMessageBox

        cfg_file = tmp_path / "imported.json"
        cfg_data = load_hotkey_config()
        cfg_data["openAtLogin"] = True
        cfg_file.write_text(json.dumps(cfg_data), encoding="utf-8")

        monkeypatch.setattr(
            QFileDialog, "getOpenFileName", lambda *a, **k: (str(cfg_file), "JSON")
        )
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)

        with patch(
            "ui.settings.update_panel.autostart.apply_autostart", return_value=False
        ) as apply:
            sidebar.import_config()

        apply.assert_called_once_with(True)
        assert sidebar.cfg["openAtLogin"] is False
        assert load_hotkey_config()["openAtLogin"] is False
        assert sidebar.cb_autostart.isChecked() is False

        with patch(
            "ui.settings.update_panel.autostart.apply_autostart", return_value=True
        ) as apply:
            sidebar.import_config()

        apply.assert_called_once_with(True)
        assert sidebar.cfg["openAtLogin"] is True
        assert load_hotkey_config()["openAtLogin"] is True
        assert sidebar.cb_autostart.isChecked() is True

    def test_reset_config_keeps_open_at_login_when_unregister_fails(
        self, sidebar, monkeypatch
    ):
        from PyQt6.QtWidgets import QMessageBox

        sidebar.cfg["openAtLogin"] = True
        sidebar._persist_config()
        sidebar.refresh_ui()

        monkeypatch.setattr(
            QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes
        )
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)

        with patch(
            "ui.settings.update_panel.autostart.apply_autostart", return_value=False
        ) as apply:
            sidebar.reset_config()

        apply.assert_called_once_with(False)
        assert sidebar.cfg["openAtLogin"] is True
        assert load_hotkey_config()["openAtLogin"] is True
        assert sidebar.cb_autostart.isChecked() is True


class _FakeKey:
    def __init__(self, store, path):
        self.store = store
        self.path = path


def _make_fake_winreg(initial_keys=None):
    store = {k: dict(v) for k, v in (initial_keys or {}).items()}
    mod = types.SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        KEY_SET_VALUE=0x0002,
        KEY_QUERY_VALUE=0x0001,
        REG_SZ=1,
        REG_BINARY=3,
    )

    def create_key_ex(root, sub_key, reserved=0, access=0):
        store.setdefault(sub_key, {})
        return _FakeKey(store, sub_key)

    def open_key_ex(root, sub_key, reserved=0, access=0):
        if sub_key not in store:
            raise FileNotFoundError(sub_key)
        return _FakeKey(store, sub_key)

    def query_value_ex(key, value_name):
        bucket = key.store.get(key.path, {})
        if value_name not in bucket:
            raise FileNotFoundError(value_name)
        return bucket[value_name]

    def set_value_ex(key, value_name, reserved, reg_type, value):
        key.store[key.path][value_name] = (value, reg_type)

    def delete_value(key, value_name):
        bucket = key.store.get(key.path, {})
        if value_name not in bucket:
            raise FileNotFoundError(value_name)
        del bucket[value_name]

    def close_key(key):
        pass

    mod.CreateKeyEx = create_key_ex
    mod.OpenKeyEx = open_key_ex
    mod.QueryValueEx = query_value_ex
    mod.SetValueEx = set_value_ex
    mod.DeleteValue = delete_value
    mod.CloseKey = close_key
    return mod, store


class TestAutostartRegistryAndStartupApproved:
    def test_enable_clears_windows_disabled_startup_approval(self, monkeypatch):
        fake_winreg, store = _make_fake_winreg(
            {
                autostart._STARTUP_APPROVED_KEY_PATH: {
                    autostart._VALUE_NAME: (
                        bytes.fromhex("010000004d267d44c62add01"),
                        3,
                    )
                }
            }
        )
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", r"D:\app\Colorink.exe")

        assert autostart.is_autostart_blocked_by_windows() is True
        assert autostart.apply_autostart(True) is True
        assert store[autostart._RUN_KEY_PATH][autostart._VALUE_NAME] == (
            '"D:\\app\\Colorink.exe" --autostart',
            fake_winreg.REG_SZ,
        )
        assert store[autostart._STARTUP_APPROVED_KEY_PATH][autostart._VALUE_NAME] == (
            autostart._STARTUP_APPROVED_ENABLED,
            fake_winreg.REG_BINARY,
        )
        assert autostart.is_autostart_blocked_by_windows() is False

    def test_startup_sync_preserves_disabled_approval_when_requested(self, monkeypatch):
        disabled_blob = bytes.fromhex("030000004d267d44c62add01")
        fake_winreg, store = _make_fake_winreg(
            {
                autostart._STARTUP_APPROVED_KEY_PATH: {
                    autostart._VALUE_NAME: (disabled_blob, 3)
                }
            }
        )
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", r"D:\moved\Colorink.exe")

        assert autostart.apply_autostart(True, clear_disabled_approval=False) is True
        assert store[autostart._RUN_KEY_PATH][autostart._VALUE_NAME][0] == (
            '"D:\\moved\\Colorink.exe" --autostart'
        )
        assert (
            store[autostart._STARTUP_APPROVED_KEY_PATH][autostart._VALUE_NAME][0]
            == disabled_blob
        )
        assert autostart.is_autostart_blocked_by_windows() is True

    def test_disable_removes_both_run_and_startup_approval(self, monkeypatch):
        fake_winreg, store = _make_fake_winreg(
            {
                autostart._RUN_KEY_PATH: {
                    autostart._VALUE_NAME: ('"D:\\app\\Colorink.exe"', 1)
                },
                autostart._STARTUP_APPROVED_KEY_PATH: {
                    autostart._VALUE_NAME: (b"\x01" + b"\x00" * 11, 3)
                },
            }
        )
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(sys, "frozen", True, raising=False)

        assert autostart.apply_autostart(False) is True
        assert autostart._VALUE_NAME not in store[autostart._RUN_KEY_PATH]
        assert (
            autostart._VALUE_NAME
            not in store[autostart._STARTUP_APPROVED_KEY_PATH]
        )
        assert autostart.is_autostart_blocked_by_windows() is False

    @pytest.mark.parametrize(
        ("blob", "expected"),
        [
            (None, False),
            (b"", False),
            (b"\x02" + b"\x00" * 11, False),
            (b"\x06" + b"\x00" * 11, False),
            (b"\x01" + b"\x00" * 11, True),
            (b"\x03" + b"\x00" * 11, True),
            (b"\x07" + b"\x00" * 11, True),
        ],
    )
    def test_is_autostart_blocked_by_windows_bitmask(self, monkeypatch, blob, expected):
        initial = {}
        if blob is not None:
            initial[autostart._STARTUP_APPROVED_KEY_PATH] = {
                autostart._VALUE_NAME: (blob, 3)
            }
        fake_winreg, _ = _make_fake_winreg(initial)
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
        monkeypatch.setattr(sys, "platform", "win32")

        assert autostart.is_autostart_blocked_by_windows() is expected

    def test_source_mode_is_unsupported_and_returns_false(self, monkeypatch):
        fake_winreg, store = _make_fake_winreg()
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(sys, "frozen", False, raising=False)

        assert autostart.is_autostart_supported() is False
        assert autostart.apply_autostart(True) is False
        assert store == {}


RUN = autostart._RUN_KEY_PATH
APPROVAL = autostart._STARTUP_APPROVED_KEY_PATH
DISABLED = (bytes.fromhex("030000004d267d44c62add01"), 3)


def test_failed_approval_write_restores_run(monkeypatch):
    original = ('"D:\\old\\Colorink.exe"', 1)
    reg, store = _make_fake_winreg({RUN: {"Colorink": original}, APPROVAL: {"Colorink": DISABLED}})
    monkeypatch.setitem(sys.modules, "winreg", reg)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    write = reg.SetValueEx

    def deny_approval(key, *args):
        if key.path == APPROVAL:
            raise PermissionError()
        write(key, *args)

    reg.SetValueEx = deny_approval
    assert not autostart.apply_autostart(True)
    assert store[RUN]["Colorink"] == original
    assert store[APPROVAL]["Colorink"] == DISABLED


@pytest.fixture
def packaged(tmp_path, monkeypatch):
    from core import drawing_startup as startup
    reg, store = _make_fake_winreg()
    monkeypatch.setitem(sys.modules, "winreg", reg)
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(startup, "stop_watcher", lambda: None)
    exe = tmp_path / "画 图" / "Colorink.exe"
    exe.parent.mkdir()
    exe.touch()
    monkeypatch.setattr(sys, "executable", str(exe))
    root = tmp_path / "_MEI123"
    monkeypatch.setattr(sys, "_MEIPASS", str(root), raising=False)
    source = root / "watcher" / "ColorinkWatcher.exe"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"watcher1")
    source.with_suffix(".sha256").write_text(hashlib.sha256(b"watcher1").hexdigest())
    target = tmp_path / "SAI2.exe"
    target.touch()
    return types.SimpleNamespace(
        api=startup, reg=reg, store=store, exe=exe, target=str(target),
        cfg=tmp_path / config.HOTKEY_CFG_NAME, source=source,
        app=exe.parent / "Colorink.watcher" / "ColorinkWatcher.exe",
    )


def test_onefile_switches_modes_preserves_workspace_and_cleans_owned_files(packaged):
    p = packaged
    p.cfg.write_bytes(b'{"schemaVersion":9,"openAtLogin":true,"newLayout":[7]}')
    cfg = p.api.set_startup(open_at_login=False, paths=[p.target, p.target.lower()])
    assert cfg["newLayout"] == [7] and cfg["openAtLogin"] is False
    assert cfg["drawingStartupPaths"] == [p.target] and p.api.startup_mode(cfg) == "drawing"
    assert cfg == load_hotkey_config()
    assert p.api.watcher_path() == p.app
    assert p.app.read_bytes() == b"watcher1"
    assert p.store[RUN]["Colorink"] == (f'"{p.app}"', 1)
    keep = p.app.parent / "notes.txt"
    keep.write_text("mine")
    cfg = p.api.set_startup(open_at_login=True, paths=[])
    assert p.api.startup_mode(cfg) == "login" and cfg["drawingStartupPaths"] == []
    assert p.store[RUN]["Colorink"] == (f'"{p.exe}" --autostart', 1)
    assert not p.app.exists() and keep.read_text() == "mine"
    cfg = p.api.reset_config()
    assert p.api.startup_mode(cfg) == "manual" and "Colorink" not in p.store[RUN]


def test_onedir_sync_offline_edit_and_repair_respect_windows_disable(packaged, monkeypatch):
    p = packaged
    internal = p.exe.parent / "_internal"
    p.source.parent.parent.rename(internal)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal))
    cfg = p.api.set_startup(open_at_login=False, paths=[p.target])
    p.store[APPROVAL] = {"Colorink": DISABLED}
    p.store[RUN]["Colorink"] = ('"D:\\moved\\ColorinkWatcher.exe"', 1)
    os.unlink(p.target)
    p.api.sync_startup(cfg)
    stable = internal / "watcher" / "ColorinkWatcher.exe"
    assert p.store[RUN]["Colorink"] == (f'"{stable}"', 1)
    assert p.store[APPROVAL]["Colorink"] == DISABLED
    other = p.exe.parent / "绘画.exe"
    other.touch()
    cfg = p.api.set_startup(open_at_login=False, paths=[p.target, str(other)])
    assert cfg["drawingStartupPaths"] == [p.target, str(other)]
    assert p.store[APPROVAL]["Colorink"] == DISABLED
    p.api.repair_startup(cfg)
    assert not autostart.is_autostart_blocked_by_windows()
    p.api.reset_config()
    assert stable.exists() and not p.app.exists()
    assert "Colorink" not in p.store[RUN] and "Colorink" not in p.store[APPROVAL]


def test_import_preserves_local_drawing_mode_and_rejects_external_paths(packaged):
    p = packaged
    cfg = p.api.import_config({"drawingStartupPaths": [p.target], "uiScale": 120})
    assert cfg["drawingStartupPaths"] == [] and cfg["uiScale"] == 120
    assert not p.app.exists()
    p.api.set_startup(open_at_login=False, paths=[p.target])
    cfg = p.api.import_config({"drawingStartupPaths": [r"D:\foreign.exe"],
                               "openAtLogin": True, "uiScale": 130})
    assert cfg["openAtLogin"] is False and cfg["uiScale"] == 130
    assert cfg["drawingStartupPaths"] == [p.target]
    assert cfg == load_hotkey_config()


@pytest.mark.parametrize("failure", ["save", "registry", "invalid", "missing", "renamed", "deploy"])
def test_failed_enable_leaves_no_registration_or_sidecar(packaged, monkeypatch, failure):
    p = packaged
    original = b'\xef\xbb\xbf{"schemaVersion":9,"extension":[6]}'
    p.cfg.write_bytes(original)
    if failure == "save":
        monkeypatch.setattr(config, "save_hotkey_config_checked", raise_denied)
    elif failure == "registry":
        p.reg.SetValueEx = raise_denied
    elif failure == "invalid":
        os.unlink(p.target)
    elif failure == "missing":
        p.source.write_bytes(b"wrong version")
    elif failure == "renamed":
        renamed = p.exe.rename(p.exe.with_name("renamed.exe"))
        monkeypatch.setattr(sys, "executable", str(renamed))
    else:
        p.app.parent.mkdir()
        p.app.write_bytes(b"mine")
    with pytest.raises(p.api.StartupError) as err:
        p.api.set_startup(open_at_login=False, paths=[p.target])
    assert err.value.code == failure
    assert p.cfg.read_bytes() == original
    assert "Colorink" not in p.store.get(RUN, {})
    if failure == "deploy":
        assert p.app.read_bytes() == b"mine"
    else:
        assert not p.app.parent.exists()


def raise_denied(*args):
    raise PermissionError()


def test_partial_unregister_rollback_restores_all_state(packaged):
    p = packaged
    p.api.set_startup(open_at_login=False, paths=[p.target])
    original = p.cfg.read_bytes()
    p.store[APPROVAL] = {"Colorink": DISABLED}
    delete = p.reg.DeleteValue

    def deny_approval(key, name):
        if key.path == APPROVAL:
            raise PermissionError()
        delete(key, name)

    p.reg.DeleteValue = deny_approval
    with pytest.raises(p.api.StartupError, match="registry"):
        p.api.reset_config()
    assert p.cfg.read_bytes() == original
    assert p.store[RUN]["Colorink"] == (f'"{p.app}"', 1)
    assert p.store[APPROVAL]["Colorink"] == DISABLED
    assert p.app.read_bytes() == b"watcher1"
    p.reg.SetValueEx = raise_denied
    with pytest.raises(p.api.StartupError, match="rollback"):
        p.api.reset_config()


def test_onefile_updates_only_owned_sidecar_and_checks_before_handoff(packaged):
    p = packaged
    cfg = p.api.set_startup(open_at_login=False, paths=[p.target])
    p.source.write_bytes(b"watcher2")
    p.source.with_suffix(".sha256").write_text(hashlib.sha256(b"watcher2").hexdigest())
    p.api.sync_startup(cfg)
    assert p.app.read_bytes() == b"watcher2"
    p.app.write_bytes(b"foreign")
    with pytest.raises(p.api.StartupError):
        p.api.watcher_path()
    p.api.reset_config()
    assert p.app.read_bytes() == b"foreign"


def test_invalid_config_never_overwritten_by_edit(packaged):
    p = packaged
    p.cfg.write_bytes(b'{"schemaVersion":99}')
    with pytest.raises(p.api.StartupError, match="save"):
        p.api.set_startup(open_at_login=False, paths=[p.target])
    assert p.cfg.read_bytes() == b'{"schemaVersion":99}'
    assert not p.app.exists() and not p.store


def test_source_mode_never_deploys_or_registers(packaged, monkeypatch):
    p = packaged
    monkeypatch.setattr(sys, "frozen", False)
    assert p.api.support_error() == "unsupported"
    with pytest.raises(p.api.StartupError, match="unsupported"):
        p.api.set_startup(open_at_login=False, paths=[p.target])
    p.api.sync_startup({"openAtLogin": False, "drawingStartupPaths": [p.target]})
    assert not p.cfg.exists() and not p.app.exists() and not p.store


def test_manual_launch_and_stop_leave_preexisting_directory_untouched(packaged):
    p = packaged
    p.app.parent.mkdir()
    p.api.sync_startup(config.default_hotkey_config())
    assert p.app.parent.is_dir()
    p.api.set_startup(open_at_login=False, paths=[p.target])
    p.api.reset_config()
    assert p.app.parent.is_dir() and not list(p.app.parent.iterdir())


def test_manual_launch_does_not_open_unrelated_sidecar(packaged):
    p = packaged
    p.app.mkdir(parents=True)
    p.api.sync_startup(config.default_hotkey_config())
    assert p.app.is_dir()


def test_stop_removes_owned_directory_and_retries_temporary_file_lock(packaged, monkeypatch):
    p = packaged
    p.api.set_startup(open_at_login=False, paths=[p.target])
    unlink = Path.unlink
    held = [True]

    def locked_once(path, *args, **kwargs):
        if path == p.app and held:
            held.pop()
            raise PermissionError("still exiting")
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked_once)
    p.api.set_startup(open_at_login=False, paths=[])
    assert not p.app.parent.exists()
    assert "Colorink" not in p.store[RUN]


def test_update_retries_temporary_file_lock_and_restores_on_abort(packaged, monkeypatch):
    p = packaged
    cfg = p.api.set_startup(open_at_login=False, paths=[p.target])
    p.source.write_bytes(b"watcher2")
    p.source.with_suffix(".sha256").write_text(hashlib.sha256(b"watcher2").hexdigest())
    replace = os.replace
    held = [True]

    def locked_once(src, dest):
        if dest == p.app and held:
            held.pop()
            raise PermissionError("still exiting")
        return replace(src, dest)

    monkeypatch.setattr(os, "replace", locked_once)
    p.api.sync_startup(cfg)
    assert p.app.read_bytes() == b"watcher2"
    p.source.write_bytes(b"watcher3")
    p.source.with_suffix(".sha256").write_text(hashlib.sha256(b"watcher3").hexdigest())
    p.store[RUN]["Colorink"] = ('"D:\\prior.exe"', 1)
    p.reg.SetValueEx = raise_denied
    with pytest.raises(p.api.StartupError, match="registry"):
        p.api.sync_startup(cfg)
    assert p.app.read_bytes() == b"watcher2"
    assert p.store[RUN]["Colorink"] == ('"D:\\prior.exe"', 1)


def test_onefile_short_temp_alias_is_not_an_untrusted_link(packaged, monkeypatch):
    p = packaged
    resolve = Path.resolve

    def expand_short_name(path, *args, **kwargs):
        if path == p.source:
            return path.parent.parent / "expanded" / "watcher" / p.source.name
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", expand_short_name)
    assert p.api.support_error() is None
    p.api.set_startup(open_at_login=False, paths=[p.target])
    assert p.api.watcher_path() == p.app


def test_overlong_run_command_is_rejected_in_utf16_units(packaged, monkeypatch):
    p = packaged
    monkeypatch.setattr(sys, "executable", "D:\\" + "🖌" * 125 + "\\Colorink.exe")
    assert p.api.support_error() == "long"
    with pytest.raises(p.api.StartupError, match="long"):
        p.api.set_startup(open_at_login=True, paths=[])
    assert not p.store
    assert not p.cfg.exists()


def test_shared_watcher_invalid_configs_cannot_arm_a_watcher(packaged):
    cases = Path(__file__).parents[1] / "native_watcher" / "path_cases.json"
    for bad in json.loads(cases.read_text(encoding="utf-8"))["invalid_config"]:
        assert packaged.api.startup_mode(bad) != "drawing"


def test_import_login_never_overrides_windows_disable(packaged):
    p = packaged
    p.store[APPROVAL] = {"Colorink": DISABLED}
    p.api.import_config({"openAtLogin": True})
    assert p.store[RUN]["Colorink"] == (f'"{p.exe}" --autostart', 1)
    assert p.store[APPROVAL]["Colorink"] == DISABLED


def test_drawing_startup_in_unsupported_runtime_has_no_platform_calls(packaged, monkeypatch):
    p = packaged
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "win32file", None)
    with pytest.raises(p.api.StartupError, match="unsupported"):
        p.api.set_startup(open_at_login=False, paths=[p.target])
    assert not p.cfg.exists() and not p.store and not p.app.exists()


def test_repair_never_registers_a_stale_settings_snapshot(packaged):
    p = packaged
    stale = p.api.set_startup(open_at_login=False, paths=[p.target])
    p.api.set_startup(open_at_login=True, paths=[])
    p.store[APPROVAL] = {"Colorink": DISABLED}
    p.api.repair_startup(stale)
    assert p.store[RUN]["Colorink"] == (f'"{p.exe}" --autostart', 1)
    assert not p.app.exists() and not autostart.is_autostart_blocked_by_windows()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows event API")
def test_stop_event_is_transient_and_does_not_open_when_unpacked(monkeypatch):
    import pywintypes

    from core import drawing_startup
    actions = []
    event = types.SimpleNamespace(Close=lambda: actions.append("close"))
    api = types.SimpleNamespace(
        EVENT_MODIFY_STATE=2,
        OpenEvent=lambda access, inherit, name: actions.append(name) or event,
        SetEvent=lambda handle: actions.append("signal"),
    )
    monkeypatch.setitem(sys.modules, "win32event", api)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    drawing_startup.stop_watcher()
    assert not actions
    monkeypatch.setattr(sys, "frozen", True)
    drawing_startup.stop_watcher()
    assert actions == [r"Local\ColorinkWatcherStop_v1", "signal", "close"]
    with patch.object(api, "OpenEvent", side_effect=pywintypes.error(2, "OpenEvent", "absent")):
        drawing_startup.stop_watcher()
    with (patch.object(api, "SetEvent", side_effect=pywintypes.error(5, "SetEvent", "denied")),
          pytest.raises(drawing_startup.StartupError, match="stop")):
        drawing_startup.stop_watcher()
    assert actions[-1] == "close"


def test_startup_edit_with_pending_changes_preserves_damaged_config(sidebar, packaged):
    p = packaged
    p.cfg.write_bytes(b'{"damaged":')
    sidebar.cfg["skippedUpdateVersion"] = "2.0.0"
    assert not sidebar._commit_startup(p.api.set_startup, open_at_login=False, paths=[p.target])
    assert p.cfg.read_bytes() == b'{"damaged":'
    assert not p.app.exists() and not p.store


def test_picker_to_onefile_registration_and_tray(sidebar, packaged, monkeypatch):
    from PyQt6.QtCore import QThreadPool
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QApplication

    from core import diagnostics, drawing_targets
    from ui.settings.drawing_picker import DrawingPicker
    from ui.window.picker_actions import PickerActionsMixin
    from ui.window.tray_mixin import TrayMixin

    p = packaged
    owner = sidebar._parent
    owner.tray_full_quit_action = QAction(owner)
    owner.sync_thread = types.SimpleNamespace(update_versions=lambda: None, companion_sync=None)
    owner.update_hotkey_bindings = lambda: None
    monkeypatch.setattr(PickerActionsMixin, "_apply_grayscale_settings_from_cfg", lambda self: None)
    monkeypatch.setattr(PickerActionsMixin, "_apply_workspace_settings", lambda *args: None)
    sidebar.settingChanged.connect(lambda: PickerActionsMixin.on_settings_saved(owner))
    monkeypatch.setattr(drawing_targets, "running_targets", lambda: [p.target])
    sidebar.refresh_ui()
    sidebar.cb_drawing_startup.click()
    dialog = sidebar.findChild(DrawingPicker)
    assert QThreadPool.globalInstance().waitForDone(3000)
    QApplication.processEvents()
    dialog.checks[p.target].click()
    dialog.confirm.click()
    TrayMixin._refresh_tray_quit_actions(owner)
    assert owner.tray_full_quit_action.isVisible()
    assert p.store[RUN]["Colorink"] == (f'"{p.app}"', 1)
    assert p.app.read_bytes() == p.source.read_bytes()
    assert owner.cfg["drawingStartupPaths"] == [p.target]
    assert "drawingStartupPaths" not in config.export_settings(owner.cfg)["config"]
    assert p.target not in diagnostics.collect_diagnostics(cfg=owner.cfg, include_log=False)
    p.store[APPROVAL] = {"Colorink": DISABLED}
    TrayMixin._refresh_tray_quit_actions(owner)
    assert not owner.tray_full_quit_action.isVisible()
    sidebar.refresh_ui()
    assert not sidebar.btn_wait_drawing.isEnabled()
    sidebar.cb_drawing_startup.click()
    TrayMixin._refresh_tray_quit_actions(owner)
    assert not owner.tray_full_quit_action.isVisible()
    assert not p.app.exists() and "Colorink" not in p.store[RUN]


def test_login_sync_upgrades_legacy_run_entry_without_clearing_windows_disable(packaged):
    p = packaged
    cfg = p.api.set_startup(open_at_login=True, paths=[])
    p.store[RUN]["Colorink"] = (f'"{p.exe}"', 1)
    p.store[APPROVAL] = {"Colorink": DISABLED}
    p.api.sync_startup(cfg)
    assert p.store[RUN]["Colorink"] == (f'"{p.exe}" --autostart', 1)
    assert p.store[APPROVAL]["Colorink"] == DISABLED


def test_login_run_length_accounts_for_autostart_flag(packaged, monkeypatch):
    p = packaged
    # Fits bare quoted exe (<= 260 UTF-16 units) but exceeds 260 once " --autostart" is added.
    exe_path = "D:\\" + "a" * 240 + "\\Colorink.exe"
    assert len(f'"{exe_path}"'.encode("utf-16-le")) <= 520
    assert len(f'"{exe_path}" --autostart'.encode("utf-16-le")) > 520
    monkeypatch.setattr(sys, "executable", exe_path)
    with pytest.raises(p.api.StartupError, match="long"):
        p.api.set_startup(open_at_login=True, paths=[])
    assert not p.store


def test_login_autostart_starts_hidden_in_background_even_with_only_show_in_csp_off(tmp_path):
    """Gap 1 & Gap 2: --autostart keeps main + floating windows in tray even when onlyShowInCsp=False."""
    import subprocess
    from pathlib import Path

    script = r'''
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QTimer
from core import config
from ui.panels import store
from ui.main_window import MainWindow

app = QApplication([])
app.started_at_login = True
app.started_automatically = True
cfg = config.default_hotkey_config()
cfg.update(
    onlyShowInCsp=False,
    hideOnPopupMenu=True,
    noFocusMode=False,
    panelDrag=False,
    showSlidersHSV=True,
    floatingPanels={'sliders.hsv': {'rect': [120, 120, 260, 120], 'onTop': True}},
)
config.save_hotkey_config(cfg)

with patch('core.memory_sync.MemorySyncThread.start'), \
     patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), \
     patch('core.global_hotkeys.unbind_all'):
    w = MainWindow()
    app.processEvents()
    floats = w.floating_windows()
    assert 'sliders.hsv' in floats
    fwin = floats['sliders.hsv']
    assert w._user_hidden is True
    assert not w.isVisible()
    assert not fwin.isVisible()
    assert fwin._foreground_hidden is True

    # Foreground tracker ticks must NOT pop up main or float while started hidden in tray.
    w.check_foreground_window()
    app.processEvents()
    assert not w.isVisible()
    assert not fwin.isVisible()

    # Clicking tray toggle reveals both main window and floating panel cleanly.
    w.toggle_visibility()
    app.processEvents()
    assert w._user_hidden is False
    assert w.isVisible()
    assert fwin.isVisible()

    for timer in w.findChildren(QTimer):
        timer.stop()
    w.hide()
    fwin.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", APPDATA=str(tmp_path), PYTHONIOENCODING="utf-8"),
        cwd=Path(__file__).resolve().parents[1],
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3200:]


def test_startup_defers_floating_reveal_until_foreground_check_and_reveals_for_drawing_app(tmp_path):
    """Gap 2: restored floating panels never reveal/steal focus before init_foreground_tracker()."""
    import subprocess
    from pathlib import Path

    script = r'''
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QTimer
from core import config
from ui.panels.floating import FloatingPanelWindow
from ui.main_window import MainWindow

app = QApplication([])
app.started_at_login = True
app.started_automatically = True
cfg = config.default_hotkey_config()
cfg.update(
    onlyShowInCsp=True,
    noFocusMode=False,
    panelDrag=False,
    showSlidersHSV=True,
    floatingPanels={'sliders.hsv': {'rect': [120, 120, 260, 120], 'onTop': True}},
)
config.save_hotkey_config(cfg)

shown_during_init = []
orig_show = FloatingPanelWindow.show
def spy_show(self):
    shown_during_init.append(True)
    return orig_show(self)

active_app = [None]
class _FakeWin32Gui:
    @staticmethod
    def GetForegroundWindow():
        return 12345
    @staticmethod
    def GetWindowText(hwnd):
        return "CLIP STUDIO PAINT" if active_app[0] else "Desktop"
    @staticmethod
    def GetClassName(hwnd):
        return "742DEA58-ED6B-4402-BC11-20DFC6D08040" if active_app[0] else "Progman"

class _FakeWin32Process:
    @staticmethod
    def GetWindowThreadProcessId(hwnd):
        return (1, 99999)

with patch('core.memory_sync.MemorySyncThread.start'), \
     patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), \
     patch('core.global_hotkeys.unbind_all'), \
     patch.object(FloatingPanelWindow, 'show', spy_show), \
     patch('ui.window.foreground_mixin._win32_modules', return_value=(_FakeWin32Gui, _FakeWin32Process)), \
     patch('ui.window.foreground_mixin._resolve_process_exe', side_effect=lambda pid: 'CLIPStudioPaint.exe' if active_app[0] else 'explorer.exe'), \
     patch('ui.window.foreground_mixin.identify_drawing_app', side_effect=lambda **kw: active_app[0]):
    w = MainWindow()
    app.processEvents()
    fwin = w.floating_windows()['sliders.hsv']
    # Floating window was NEVER shown during MainWindow.__init__!
    assert shown_during_init == []
    assert w.auto_hidden is True
    assert w._user_hidden is False
    assert not w.isVisible()
    assert not fwin.isVisible()

    # Once a drawing app enters foreground, both main window and floating panel appear automatically.
    active_app[0] = 'csp'
    w.check_foreground_window()
    app.processEvents()
    assert w.auto_hidden is False
    assert w.isVisible()
    assert fwin.isVisible()

    for timer in w.findChildren(QTimer):
        timer.stop()
    w.hide()
    fwin.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", APPDATA=str(tmp_path), PYTHONIOENCODING="utf-8"),
        cwd=Path(__file__).resolve().parents[1],
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3200:]
