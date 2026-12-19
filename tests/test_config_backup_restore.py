"""Tests for pre-workspace backup detection and safe atomic restoration."""

import json

from core import config


def test_restore_before_workspace_backup_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    assert config.has_before_workspace_backup() is False

    # Current live settings
    (tmp_path / config.HOTKEY_CFG_NAME).write_text(
        json.dumps({"language": "en", "workspaceView": "lab"}), encoding="utf-8"
    )
    (tmp_path / config.CFG_NAME).write_text(json.dumps({"x": 200}), encoding="utf-8")

    # Pre-workspace backup
    backup = tmp_path / "before-workspace"
    backup.mkdir()
    (backup / config.HOTKEY_CFG_NAME).write_text(
        json.dumps({"language": "zh", "legacyKey": True}), encoding="utf-8"
    )
    (backup / config.CFG_NAME).write_text(json.dumps({"x": 100}), encoding="utf-8")

    assert config.has_before_workspace_backup() is True
    ok, detail = config.restore_before_workspace_backup()
    assert ok is True
    assert detail == str(backup)

    # Restored live settings match backup
    restored_hk = json.loads((tmp_path / config.HOTKEY_CFG_NAME).read_text(encoding="utf-8"))
    restored_win = json.loads((tmp_path / config.CFG_NAME).read_text(encoding="utf-8"))
    assert restored_hk == {"language": "zh", "legacyKey": True}
    assert restored_win == {"x": 100}

    # Previous live settings preserved in before-restore safety copy
    safety_hk = json.loads(
        (tmp_path / "before-restore" / config.HOTKEY_CFG_NAME).read_text(encoding="utf-8")
    )
    assert safety_hk == {"language": "en", "workspaceView": "lab"}


def test_restore_before_workspace_backup_rejects_corrupt_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    live = tmp_path / config.HOTKEY_CFG_NAME
    live.write_text(json.dumps({"language": "en"}), encoding="utf-8")

    backup = tmp_path / "before-workspace"
    backup.mkdir()
    (backup / config.HOTKEY_CFG_NAME).write_text("{corrupt", encoding="utf-8")

    ok, detail = config.restore_before_workspace_backup()
    assert ok is False
    assert detail == "backup_invalid"
    # Live file untouched
    assert json.loads(live.read_text(encoding="utf-8")) == {"language": "en"}


def test_restore_before_workspace_backup_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    ok, detail = config.restore_before_workspace_backup()
    assert ok is False
    assert detail == "backup_missing"
