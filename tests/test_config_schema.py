"""Config schema versioning and settings import/export.

Covers the schemaVersion stamp/migration mechanism plus the
export/import envelope used by the backup & restore UI.
"""

import json
from unittest.mock import patch

import pytest

from core import config
from core.config import (
    APP_APPEARANCE_IDS,
    CONFIG_SCHEMA_KEY,
    CONFIG_SCHEMA_VERSION,
    SETTINGS_EXPORT_FORMAT,
    _sanitize_app_appearance_overrides,
    clear_app_appearance_override,
    export_settings,
    export_settings_to_file,
    get_app_appearance_override,
    has_active_app_appearance_overrides,
    import_settings,
    import_settings_from_file,
    migrate_config,
    normalize_app_appearance_id,
    set_app_appearance_field,
)


# ── Schema versioning ─────────────────────────────────────────────────────


def test_fresh_config_is_stamped_with_current_schema_version(tmp_path):
    with patch("core.config.get_user_data_dir", return_value=str(tmp_path)):
        cfg = config.load_hotkey_config()

    assert cfg[CONFIG_SCHEMA_KEY] == CONFIG_SCHEMA_VERSION


def test_migrate_config_stamps_version_when_absent():
    cfg = migrate_config({"pickKey": "F2"})

    assert cfg[CONFIG_SCHEMA_KEY] == CONFIG_SCHEMA_VERSION
    assert cfg["pickKey"] == "F2"


def test_upgrade_only_previous_defaults_once(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    old = {
        "schemaVersion": 9, "workspaceView": "wheel", "pickKey": "Ctrl+Alt+Q",
        "hideWindowKey": "", "toggleLabLocalKey": "RightButton", "followMouseKey": "F9",
        "grayscaleFilterKey": "Ctrl+Alt+D", "regionGrayscaleKey": "Ctrl+Alt+G",
    }
    (tmp_path / config.HOTKEY_CFG_NAME).write_text(json.dumps(old), encoding="utf-8")
    updated = config.load_startup_config()
    assert updated == config.load_hotkey_config() == import_settings(export_settings(old))
    assert updated["pickKey"] == "Ctrl+Shift+1"
    assert updated["grayscaleFilterKey"] == "Ctrl+Shift+5"
    assert updated["regionGrayscaleKey"] == "Ctrl+Shift+6"
    assert updated["hideWindowKey"] == ""
    assert updated["followMouseKey"] == "F9"
    assert updated["toggleLabLocalKey"] == "RightButton"
    updated["grayscaleFilterKey"] = "Ctrl+Alt+D"
    config.save_hotkey_config(updated)
    assert config.load_hotkey_config()["grayscaleFilterKey"] == "Ctrl+Alt+D"


def test_new_defaults_do_not_override_existing_shortcuts():
    updated = config.merge_imported_config({
        "pickKey": "Ctrl+Alt+Q", "popupMainWindowKey": "Ctrl+Shift+1",
        "followMouseKey": "Ctrl+Alt+J",
        "workspacePresets": {"ink": {"workspaceFlips": [{"hotkey": "Shift+Ctrl+2"}]}},
        "floatingWindowHotkeys": {"wheel": {"tab_key": "ctrl+shift+5"}},
        "workspaceFlips": [{"hotkey": "Ctrl+Shift+6"}],
        "floatingWorkspaces": {"wheel": {"groups": [{"hotkey": "Ctrl+Shift+7"}]}},
    })
    assert updated["pickKey"] == "Ctrl+Alt+Q"
    assert updated["popupMainWindowKey"] == "Ctrl+Shift+1"
    assert updated["followMouseKey"] == "Ctrl+Alt+J"
    assert updated["grayscaleFilterKey"] == updated["regionGrayscaleKey"] == ""
    assert updated["toggleLabGlobalKey"] == ""


def test_migrate_config_runs_legacy_cleanup_from_version_zero():
    cfg = migrate_config({
        "pickKey": "F2",
        "injectionKey": "F12",
        "colorPickingEnabled": True,
        "cspAutoClick": True,
        "cspClickDelayMs": 30,
        "showRinglessControlBar": True,
    })

    assert "injectionKey" not in cfg
    assert "colorPickingEnabled" not in cfg
    assert "cspAutoClick" not in cfg
    assert "cspClickDelayMs" not in cfg
    assert "showRinglessControlBar" not in cfg
    assert cfg["pickKey"] == "F2"
    assert cfg[CONFIG_SCHEMA_KEY] == CONFIG_SCHEMA_VERSION


def test_migrate_config_drops_sliders_split_in_v4():
    cfg = migrate_config({
        "pickKey": "F2",
        "slidersSplit": True,
        CONFIG_SCHEMA_KEY: 3,
    })

    assert "slidersSplit" not in cfg
    assert cfg["pickKey"] == "F2"
    assert cfg[CONFIG_SCHEMA_KEY] == CONFIG_SCHEMA_VERSION


def test_migrate_config_v7_retires_native_backend_and_dead_keys():
    cfg = migrate_config({
        "grayscaleFilterBackend": "native",
        "colorWheelMode": "hsv",
        "historySwatchSize": 18,
        CONFIG_SCHEMA_KEY: 6,
    })

    assert cfg["grayscaleFilterBackend"] == "dcomp"
    assert "colorWheelMode" not in cfg
    assert "historySwatchSize" not in cfg
    assert cfg[CONFIG_SCHEMA_KEY] == CONFIG_SCHEMA_VERSION


def test_sanitize_types_validates_font_size_and_hide_on_popup_menu(tmp_path):
    with patch("core.config.get_user_data_dir", return_value=str(tmp_path)):
        (tmp_path / config.HOTKEY_CFG_NAME).write_text(
            json.dumps({
                "fontSize": "not-an-int",
                "hideOnPopupMenu": "bad-bool",
                "grayscaleFilterBackend": "native",
                CONFIG_SCHEMA_KEY: CONFIG_SCHEMA_VERSION,
            }),
            encoding="utf-8",
        )
        cfg = config.load_hotkey_config()

    assert cfg["fontSize"] == 100
    assert cfg["hideOnPopupMenu"] is False
    assert cfg["grayscaleFilterBackend"] == "dcomp"


def test_migrate_config_is_idempotent_for_current_version():
    already = {
        "pickKey": "F2",
        CONFIG_SCHEMA_KEY: CONFIG_SCHEMA_VERSION,
    }
    cfg = migrate_config(dict(already))

    assert cfg == already


def test_save_stamps_schema_version(tmp_path):
    with patch("core.config.get_user_data_dir", return_value=str(tmp_path)):
        config.save_hotkey_config({"pickKey": "F2"})

    raw = json.loads((tmp_path / config.HOTKEY_CFG_NAME).read_text(encoding="utf-8"))
    assert raw[CONFIG_SCHEMA_KEY] == CONFIG_SCHEMA_VERSION


# ── Export / import ───────────────────────────────────────────────────────


def test_export_settings_builds_envelope():
    payload = export_settings({"pickKey": "F2", "syncSoftware": "csp"})

    assert payload["format"] == SETTINGS_EXPORT_FORMAT
    assert payload["schemaVersion"] == CONFIG_SCHEMA_VERSION
    assert "exportedAt" in payload
    assert payload["config"]["pickKey"] == "F2"
    assert payload["config"]["syncSoftware"] == "csp"


def test_round_trip_preserves_user_settings():
    source = config.load_hotkey_config()
    source.update({
        "pickKey": "F9",
        "syncSoftware": "ps",
        "historyColumns": 12,
        "uiScale": 120,
    })

    restored = import_settings(export_settings(source))

    assert restored["pickKey"] == "F9"
    assert restored["syncSoftware"] == "ps"
    assert restored["historyColumns"] == 12
    assert restored["uiScale"] == 120


def test_import_accepts_json_string_and_dict():
    payload = export_settings({"pickKey": "F3"})
    as_string = json.dumps(payload, ensure_ascii=False)

    assert import_settings(payload)["pickKey"] == "F3"
    assert import_settings(as_string)["pickKey"] == "F3"


def test_import_merges_missing_defaults():
    restored = import_settings(export_settings({"pickKey": "F3"}))

    # Keys absent from the export are back-filled from defaults.
    assert restored["showTitleBar"] is True
    assert restored["historyColumns"] == 8


def test_import_rejects_wrong_format():
    with pytest.raises(ValueError):
        import_settings({"format": "something-else", "config": {}})


def test_import_rejects_missing_config():
    with pytest.raises(ValueError):
        import_settings({"format": SETTINGS_EXPORT_FORMAT})


def test_file_round_trip(tmp_path):
    path = tmp_path / "colorink-settings.json"
    source = config.load_hotkey_config()
    source["pickKey"] = "F7"

    export_settings_to_file(source, str(path))
    restored = import_settings_from_file(str(path))

    assert restored["pickKey"] == "F7"
    assert restored[CONFIG_SCHEMA_KEY] == CONFIG_SCHEMA_VERSION


# ── Per-app appearance (schema v8) and picker visibility (v9) ──────────────


def test_schema_version_is_10_and_migrations_are_registered():
    from core.config import _CONFIG_MIGRATIONS

    assert CONFIG_SCHEMA_VERSION == 10
    assert 8 in _CONFIG_MIGRATIONS
    assert 9 in _CONFIG_MIGRATIONS
    assert 10 in _CONFIG_MIGRATIONS


@pytest.mark.parametrize("enabled", [True, False])
def test_legacy_configs_never_opt_in_to_watcher(enabled):
    old = {"schemaVersion": 9, "openAtLogin": enabled,
           "drawingStartupPaths": [r"D:\sai2.exe"]}
    upgraded = config.merge_imported_config(old)
    assert upgraded["openAtLogin"] is enabled
    assert upgraded["drawingStartupPaths"] == []
    assert config.default_hotkey_config()["drawingStartupPaths"] == []


def test_startup_conflict_is_reported_without_persisting_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    path = tmp_path / config.HOTKEY_CFG_NAME
    raw = {"schemaVersion": 10, "workspaceView": "wheel", "openAtLogin": True,
           "drawingStartupPaths": [r"D:\offline\sai2.exe"]}
    path.write_text(json.dumps(raw), encoding="utf-8")
    cfg = config.load_startup_config()
    assert cfg["openAtLogin"] and cfg["drawingStartupPaths"] == []
    assert config.startup_conflict_detected()
    assert json.loads(path.read_bytes()) == raw
    config.save_hotkey_config(cfg)
    assert config.load_startup_config() == cfg
    assert not config.startup_conflict_detected()


def test_local_targets_are_normalized_even_when_offline_and_never_exported():
    raw = {"schemaVersion": 10, "openAtLogin": False,
           "drawingStartupPaths": [r"D:\OFFLINE\Sai2.exe", "d:/offline/sai2.exe",
                                   "invalid.exe", None]}
    cfg = config.merge_imported_config(raw)
    assert cfg["drawingStartupPaths"] == [r"D:\OFFLINE\Sai2.exe"]
    payload = export_settings(cfg)
    assert "drawingStartupPaths" not in payload["config"]
    assert "offline" not in json.dumps(payload)
    assert cfg["drawingStartupPaths"] == [r"D:\OFFLINE\Sai2.exe"]
    payload["config"]["drawingStartupPaths"] = [r"C:\foreign.exe"]
    assert import_settings(payload)["drawingStartupPaths"] == []


def test_checked_save_propagates_io_failure_and_preserves_original(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    path = tmp_path / config.HOTKEY_CFG_NAME
    path.write_bytes(b"{}")
    with patch("core.config.os.replace", side_effect=PermissionError):
        with pytest.raises(PermissionError):
            config.save_hotkey_config_checked({"openAtLogin": True})
    assert path.read_bytes() == b"{}"
    assert list(tmp_path.iterdir()) == [path]


def test_migrate_v7_to_v8_preserves_overrides():
    cfg = migrate_config({
        "ui-theme": "gray",
        "appAppearanceOverrides": {"csp": {"ui-theme": "black"}},
        CONFIG_SCHEMA_KEY: 7,
    })

    assert cfg[CONFIG_SCHEMA_KEY] == CONFIG_SCHEMA_VERSION
    assert cfg["appAppearanceOverrides"] == {"csp": {"ui-theme": "black"}}
    assert cfg["ui-theme"] == "gray"


def test_default_config_has_per_app_appearance_disabled():
    defaults = config.default_hotkey_config()

    assert defaults["perAppAppearanceEnabled"] is False
    assert defaults["appAppearanceOverrides"] == {}
    assert APP_APPEARANCE_IDS == ("csp", "ps", "sai", "udm", "photocraft")


def test_normalize_app_appearance_id():
    assert normalize_app_appearance_id(" CSP ") == "csp"
    assert normalize_app_appearance_id("companion") == "csp"
    assert normalize_app_appearance_id(" PS ") == "ps"
    assert normalize_app_appearance_id("PhotoCraft") == "photocraft"
    assert normalize_app_appearance_id("notepad") is None
    assert normalize_app_appearance_id(None) is None


def test_sanitize_app_appearance_overrides_drops_unknown_and_invalid():
    raw = {
        "csp": {
            "ui-theme": "black",
            "sliderStyle": "sai",
            "borderStyle": "auto",
            "dropperColorBar": "#AABBCC",
            "dropperColorBg": "#123456",
            "dropperPointBar": {"x": "12", "y": 34},
            "dropperPointBg": {"x": True, "y": 5},
            "bogus": "ignored",
        },
        "ps": {"ui-theme": "neon", "sliderStyle": "nope"},
        "notepad": {"ui-theme": "black"},
        "sai": "not-a-dict",
        "udm": {},
    }

    clean = _sanitize_app_appearance_overrides(raw)

    assert clean["csp"] == {
        "ui-theme": "black",
        "sliderStyle": "sai",
        "borderStyle": "auto",
        "dropperColorBar": "#aabbcc",
        "dropperColorBg": "#123456",
        "dropperPointBar": {"x": 12, "y": 34},
    }
    assert "ps" not in clean
    assert "notepad" not in clean
    assert "sai" not in clean
    assert "udm" not in clean


def test_sanitize_non_dict_returns_empty():
    assert _sanitize_app_appearance_overrides(None) == {}
    assert _sanitize_app_appearance_overrides([]) == {}
    assert _sanitize_app_appearance_overrides("x") == {}


def test_sparse_override_pruning_and_helpers():
    cfg = {"appAppearanceOverrides": {}}

    set_app_appearance_field(cfg, "csp", "ui-theme", "black")
    set_app_appearance_field(cfg, "csp", "sliderStyle", "ps")
    assert get_app_appearance_override(cfg, " Companion ") == {
        "ui-theme": "black", "sliderStyle": "ps"}

    # "inherit" / "" / None remove one field only.
    set_app_appearance_field(cfg, "csp", "ui-theme", "inherit")
    set_app_appearance_field(cfg, "csp", "sliderStyle", None)
    assert cfg["appAppearanceOverrides"] == {}

    set_app_appearance_field(cfg, "ps", "borderStyle", "csp")
    clear_app_appearance_override(cfg, "ps")
    assert cfg["appAppearanceOverrides"] == {}

    assert get_app_appearance_override(cfg, "notepad") == {}
    assert get_app_appearance_override(None, "csp") == {}


def test_has_active_app_appearance_overrides_requires_toggle_and_style_field():
    assert has_active_app_appearance_overrides({}) is False
    assert has_active_app_appearance_overrides({
        "perAppAppearanceEnabled": True,
        "appAppearanceOverrides": {"csp": {"dropperColorBar": "#112233"}},
    }) is False
    assert has_active_app_appearance_overrides({
        "perAppAppearanceEnabled": False,
        "appAppearanceOverrides": {"csp": {"ui-theme": "black"}},
    }) is False
    assert has_active_app_appearance_overrides({
        "perAppAppearanceEnabled": True,
        "appAppearanceOverrides": {"csp": {"borderStyle": "csp"}},
    }) is True


def test_export_import_round_trip_preserves_app_appearance():
    source = config.load_hotkey_config()
    source["perAppAppearanceEnabled"] = True
    source["appAppearanceOverrides"] = {
        "csp": {
            "ui-theme": "eyedropper",
            "dropperColorBar": "#AABBCC",
            "dropperPointBar": {"x": "4", "y": 8},
        },
        "ps": {"sliderStyle": "sai"},
    }

    restored = import_settings(export_settings(source))

    assert restored["perAppAppearanceEnabled"] is True
    assert restored["appAppearanceOverrides"]["csp"]["ui-theme"] == "eyedropper"
    assert restored["appAppearanceOverrides"]["csp"]["dropperColorBar"] == "#aabbcc"
    assert restored["appAppearanceOverrides"]["csp"]["dropperPointBar"] == {
        "x": 4, "y": 8}
    assert restored["appAppearanceOverrides"]["ps"] == {"sliderStyle": "sai"}
