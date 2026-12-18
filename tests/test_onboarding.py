"""First-launch choices must not leak into an existing user's settings."""
from pathlib import Path

import pytest

from core import autostart, config, drawing_startup, onboarding


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(drawing_startup, "stop_watcher", lambda: None)
    monkeypatch.setattr(autostart, "apply_autostart", lambda *a, **kw: pytest.fail("real startup"))
    return tmp_path


def test_manual_only_and_skip_without_writing_preferences(profile):
    assert not onboarding.should_offer(automatic=True)
    assert onboarding.should_offer(automatic=False)
    onboarding.skip()
    assert not onboarding.should_offer(automatic=False)
    assert not (profile / config.HOTKEY_CFG_NAME).exists()


@pytest.mark.parametrize("name", [config.CFG_NAME, config.HOTKEY_CFG_NAME, "before-workspace"])
def test_upgrades_are_not_first_runs(profile, name):
    (profile / name).touch()
    assert not onboarding.should_offer(automatic=False)


def test_draft_only_updates_changed_fields_and_preserves_newer_layout(profile):
    initial = config.load_startup_config()
    draft = dict(initial, followMouseEnabled=True, hideWindowKey="F8")
    config.save_hotkey_config_checked(dict(initial, noFocusMode=False, extraLayout=[1]))
    cfg = onboarding.save(initial, draft)
    assert cfg == config.load_startup_config()
    assert cfg["followMouseEnabled"] and cfg["hideWindowKey"] == "F8"
    assert not cfg["noFocusMode"] and cfg["extraLayout"] == [1]
    assert not onboarding.should_offer(automatic=False)


def test_failed_registry_reverts_entire_first_run(profile, monkeypatch):
    initial = config.load_startup_config()
    target = profile / "sai2.exe"
    target.touch()
    draft = dict(initial, pickKey="F4", drawingStartupPaths=[str(target)])
    monkeypatch.setattr(autostart, "is_autostart_supported", lambda: True)
    monkeypatch.setattr(autostart, "apply_autostart", lambda *a, **kw: False)
    monkeypatch.setattr(drawing_startup, "_prepare", lambda mode, undo: Path("watcher.exe"))
    with pytest.raises(drawing_startup.StartupError, match="registry"):
        onboarding.save(initial, draft)
    assert onboarding.should_offer(automatic=False)
    assert not (profile / config.HOTKEY_CFG_NAME).exists()


def test_successful_registration_saves_together(profile, monkeypatch):
    initial = config.load_startup_config()
    target = profile / "sai2.exe"
    target.touch()
    draft = dict(initial, pickKey="F4", drawingStartupPaths=[str(target)])
    calls = []
    monkeypatch.setattr(autostart, "is_autostart_supported", lambda: True)
    monkeypatch.setattr(autostart, "apply_autostart", lambda *a, **kw: calls.append((a, kw)) or True)
    monkeypatch.setattr(drawing_startup, "_prepare", lambda mode, undo: Path("watcher.exe"))
    onboarding.save(initial, draft)
    cfg = config.load_startup_config()
    assert cfg["pickKey"] == "F4" and cfg["drawingStartupPaths"] == [str(target)]
    assert calls == [((True,), {"watcher_path": "watcher.exe", "clear_disabled_approval": True})]
    assert not onboarding.should_offer(automatic=False)
