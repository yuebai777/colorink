"""Exercise the real startup path up to (but not including) window creation."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QMessageBox

from core import autostart, config, i18n


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    root = tmp_path / "Colorink"
    root.mkdir()
    return root


@pytest.fixture
def entry(data_dir, monkeypatch):
    import main

    monkeypatch.setattr(main, "sys", SimpleNamespace(argv=[], platform="test", exit=sys.exit))
    monkeypatch.setattr(main, "_install_faulthandler_log", Mock())
    monkeypatch.setattr(main, "_acquire_instance_lock", Mock())
    monkeypatch.setattr(main, "QApplication", Mock())
    monkeypatch.setattr("ui.onboarding.OnboardingDialog", Mock())
    monkeypatch.setattr(main, "QIcon", Mock())
    monkeypatch.setattr(main, "MainWindow", Mock(side_effect=SystemExit(0)))
    monkeypatch.setattr(autostart, "apply_autostart", Mock())
    monkeypatch.setattr(QMessageBox, "critical", Mock())
    monkeypatch.setattr(i18n, "_detect_language", lambda: "zh")
    return main


def _run(entry):
    with pytest.raises(SystemExit) as stopped:
        entry.main()
    return stopped.value.code


@pytest.mark.parametrize(("version", "encoding"), [("1.8.28", "utf-8"), ("1.8.29", "utf-8-sig")])
def test_snapshot_precedes_panel_drag_reset(entry, data_dir, version, encoding):
    fixture = Path(__file__).with_name("fixtures") / f"workspace_upgrade_{version}.json"
    sample = json.loads(fixture.read_text(encoding="utf-8"))
    old = sample["default"] | sample["tabs"]
    raw = json.dumps(old, indent=3).encode(encoding) + b"\r\n"
    window = json.dumps(sample["window"]).encode(encoding)
    hotkey = data_dir / config.HOTKEY_CFG_NAME
    hotkey.write_bytes(raw)
    (data_dir / config.CFG_NAME).write_bytes(window)
    (data_dir / "stderr.log").write_bytes(b"not a setting")
    backup = data_dir / "before-workspace"

    assert config.load_hotkey_config()["panelDrag"] is True
    assert config.load_window_config() == sample["window"]
    assert not backup.exists()  # ordinary reads must not perform the upgrade
    assert _run(entry) == 0
    assert {p.name: p.read_bytes() for p in backup.iterdir()} == {
        config.HOTKEY_CFG_NAME: raw, config.CFG_NAME: window,
    }
    assert json.loads(hotkey.read_bytes()) == config.merge_imported_config(old) | {"panelDrag": False}

    hotkey.write_bytes(b'{"pickKey":"F6"}')  # e.g. another run of the old build
    (data_dir / config.CFG_NAME).write_bytes(b"{}")
    assert _run(entry) == 0
    assert (backup / config.HOTKEY_CFG_NAME).read_bytes() == raw
    assert (backup / config.CFG_NAME).read_bytes() == window


@pytest.mark.parametrize("raw", [None, b'{"workspaceView":"wheel"}'])
def test_fresh_or_workspace_install_needs_no_backup(entry, data_dir, raw):
    from ui.onboarding import OnboardingDialog
    if raw is not None:
        (data_dir / config.HOTKEY_CFG_NAME).write_bytes(raw)
    assert _run(entry) == 0
    entry.MainWindow.assert_called_once()
    if raw is None:
        OnboardingDialog.return_value.exec.assert_called_once()
        autostart.apply_autostart.assert_not_called()
    else:
        OnboardingDialog.assert_not_called()
    assert not (data_dir / "before-workspace").exists()


def test_duplicate_instance_does_not_touch_config(entry, monkeypatch):
    entry._acquire_instance_lock.return_value = None
    monkeypatch.setattr(config, "get_user_data_dir", lambda: pytest.fail("no lock"))
    assert _run(entry) == 0
    entry._install_faulthandler_log.assert_not_called()
    entry.MainWindow.assert_not_called()


def test_failed_lock_is_not_an_acquired_lock(data_dir, monkeypatch):
    import main

    shared = Mock()
    shared.create.return_value = shared.attach.return_value = False
    monkeypatch.setattr(main, "QSharedMemory", lambda key: shared)
    assert main._acquire_instance_lock() is None


@pytest.mark.parametrize(("raw", "hint"), [
    (b'{', "恢复"), (b'\xff', "恢复"), (b'[]', "恢复"), (None, "恢复"),
    (b'{"schemaVersion":"bad"}', "恢复"), (b'{"schemaVersion":"99"}', "新版"),
    (b'{"schemaVersion":99,"language":"en","workspaceView":"wheel","panelDrag":true}', "newer"),
])
def test_unsafe_config_stops_startup_but_normal_load_stays_tolerant(entry, data_dir, raw, hint):
    path = data_dir / config.HOTKEY_CFG_NAME
    if raw is None:
        path.mkdir()  # exists but cannot be read as a file
    else:
        path.write_bytes(raw)
    assert isinstance(config.load_hotkey_config(), dict)
    assert _run(entry) == 1
    entry._install_faulthandler_log.assert_not_called()
    entry.MainWindow.assert_not_called()
    autostart.apply_autostart.assert_not_called()
    message = QMessageBox.critical.call_args.args[2]
    assert str(path) in message and hint in message
    assert path.is_dir() if raw is None else path.read_bytes() == raw
    assert not (data_dir / "before-workspace").exists()


def test_incomplete_existing_backup_is_not_overwritten(entry, data_dir):
    hotkey = data_dir / config.HOTKEY_CFG_NAME
    raw = b'{"panelDrag":true}'
    hotkey.write_bytes(raw)
    (data_dir / config.CFG_NAME).write_bytes(b'{}')
    backup = data_dir / "before-workspace"
    backup.mkdir()
    (backup / config.CFG_NAME).write_bytes(b'original')
    assert _run(entry) == 1
    assert hotkey.read_bytes() == raw
    assert (backup / config.CFG_NAME).read_bytes() == b'original'


def test_interrupted_backup_blocks_writes_then_retries(entry, data_dir, monkeypatch):
    hotkey = data_dir / config.HOTKEY_CFG_NAME
    raw = b'{"schemaVersion":9,"panelDrag":true}'
    hotkey.write_bytes(raw)
    window = data_dir / config.CFG_NAME
    window.write_bytes(b'{"x":10}')
    backup = data_dir / "before-workspace"
    write = Path.write_bytes

    def interrupt(path, data):
        if path.name == config.CFG_NAME:
            write(path, data[:1])
            raise OSError("disk full")
        return write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_bytes", interrupt)
        assert _run(entry) == 1
    entry.MainWindow.assert_not_called()
    autostart.apply_autostart.assert_not_called()
    assert str(backup) in QMessageBox.critical.call_args.args[2]
    assert hotkey.read_bytes() == raw and not backup.exists()
    window.unlink()
    assert _run(entry) == 0
    assert list(backup.iterdir()) == [backup / config.HOTKEY_CFG_NAME]
    assert (backup / config.HOTKEY_CFG_NAME).read_bytes() == raw
