"""Unit tests for the single-source appearance resolver (ui/theme_resolver.py)."""

import os
import time

import pytest

from core import config


@pytest.fixture(autouse=True)
def _clear_host_cache():
    from ui import theme_resolver

    theme_resolver.clear_host_theme_cache()
    yield
    theme_resolver.clear_host_theme_cache()


def _cfg(**overrides):
    cfg = dict(config.default_hotkey_config())
    cfg.update(overrides)
    return cfg


def _override_cfg(overrides, **extra):
    return _cfg(perAppAppearanceEnabled=True,
                appAppearanceOverrides=overrides, **extra)


# ── Global defaults ────────────────────────────────────────────────────────


def test_global_default_ignores_active_app_when_disabled():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _cfg(**{"ui-theme": "gray", "sliderStyle": "default", "borderStyle": "auto"})
    eff = resolve_effective_appearance(cfg, active_app="ps")

    assert eff.target_app is None
    assert eff.theme_mode == "gray"
    assert (eff.bg, eff.bar_bg, eff.border, eff.text) == (
        "#b2b2b2", "#787878", "#787878", "#222222")
    assert eff.theme_source == "global"
    assert eff.slider_source == "global"
    assert eff.border_source == "global"
    assert eff.resolved_border_style == "default"
    assert eff.style_fingerprint == (
        eff.bg, eff.bar_bg, eff.border, eff.text,
        eff.slider_style, eff.resolved_border_style)
    assert eff.layout_fingerprint == ("default", "default")


# ── Per-app overrides ─────────────────────────────────────────────────────


def test_partial_override_color_only_keeps_other_fields_global():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _override_cfg({"csp": {"ui-theme": "black"}})
    eff = resolve_effective_appearance(cfg, active_app="csp")

    assert eff.target_app == "csp"
    assert eff.theme_mode == "black"
    assert eff.theme_source == "app:csp"
    assert eff.slider_source == "global"
    assert eff.border_source == "global"
    assert eff.bg == "#1e1e1e"
    assert eff.slider_style == "default"
    assert eff.resolved_border_style == "default"


def test_partial_override_slider_only_resolves_auto_border_pairing():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _override_cfg({"csp": {"sliderStyle": "ps"}})
    eff = resolve_effective_appearance(cfg, active_app="csp")

    assert eff.slider_style == "ps"
    assert eff.slider_source == "app:csp"
    assert eff.border_style == "auto"
    assert eff.border_source == "global"
    assert eff.resolved_border_style == "ps"


def test_full_override_sets_every_source_and_value():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _override_cfg({
        "ps": {"ui-theme": "white", "sliderStyle": "sai", "borderStyle": "csp"},
    })
    eff = resolve_effective_appearance(cfg, active_app="ps")

    assert eff.theme_mode == "white"
    assert eff.slider_style == "sai"
    assert eff.border_style == "csp"
    assert eff.resolved_border_style == "csp"
    assert eff.theme_source == "app:ps"
    assert eff.slider_source == "app:ps"
    assert eff.border_source == "app:ps"
    assert (eff.bg, eff.bar_bg, eff.border, eff.text) == (
        "#ffffff", "#b2b2b2", "#b2b2b2", "#222222")


# ── Eyedropper ─────────────────────────────────────────────────────────────


def test_per_app_eyedropper_uses_override_colors_and_readable_ink():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _override_cfg({
        "ps": {
            "ui-theme": "eyedropper",
            "dropperColorBar": "#112233",
            "dropperColorBg": "#EEEEEE",
        },
    })
    eff = resolve_effective_appearance(cfg, active_app="ps")

    assert eff.theme_source == "app:ps"
    assert eff.bg == "#eeeeee"
    assert eff.bar_bg == "#112233"
    assert eff.border == "#112233"
    assert eff.text == "#222222"


def test_per_app_eyedropper_falls_back_to_global_colors():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _override_cfg(
        {"csp": {"ui-theme": "eyedropper"}},
        uiThemeDropperColorBar="#334455",
        uiThemeDropperColorBg="#F0F0F0",
    )
    eff = resolve_effective_appearance(cfg, active_app="csp")

    assert eff.bg == "#f0f0f0"
    assert eff.bar_bg == "#334455"
    assert eff.text == "#222222"


def test_per_app_eyedropper_invalid_colors_fall_back_to_defaults():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _override_cfg({
        "sai": {
            "ui-theme": "eyedropper",
            "dropperColorBar": "not-a-color",
            "dropperColorBg": "also-not-a-color",
        },
    })
    eff = resolve_effective_appearance(cfg, active_app="sai")

    assert eff.bg == "#b2b2b2"
    assert eff.bar_bg == "#787878"
    assert eff.text == "#222222"


# ── Normalization / toggle / preview ──────────────────────────────────────


def test_companion_normalizes_to_csp():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _override_cfg({"csp": {"ui-theme": "white"}})
    eff = resolve_effective_appearance(cfg, active_app=" Companion ")

    assert eff.active_app == "csp"
    assert eff.target_app == "csp"
    assert eff.theme_mode == "white"


def test_unknown_app_is_ignored():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _override_cfg({"csp": {"ui-theme": "white"}})
    eff = resolve_effective_appearance(cfg, active_app="notepad")

    assert eff.active_app is None
    assert eff.target_app is None
    assert eff.theme_source == "global"


def test_disabled_master_toggle_ignores_existing_overrides():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _cfg(**{"ui-theme": "gray",
                  "perAppAppearanceEnabled": False,
                  "appAppearanceOverrides": {"csp": {"ui-theme": "black"}}})
    eff = resolve_effective_appearance(cfg, active_app="csp")

    assert eff.target_app is None
    assert eff.theme_mode == "gray"
    assert eff.bg == "#b2b2b2"


def test_preview_app_takes_precedence_over_active_app():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _override_cfg({
        "csp": {"ui-theme": "black"},
        "ps": {"ui-theme": "white"},
    })
    eff = resolve_effective_appearance(
        cfg, active_app="csp", preview_app="ps")

    assert eff.active_app == "csp"
    assert eff.preview_app == "ps"
    assert eff.target_app == "ps"
    assert eff.theme_mode == "white"


def test_preview_is_ignored_when_master_toggle_is_off():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _cfg(perAppAppearanceEnabled=False,
               appAppearanceOverrides={"ps": {"ui-theme": "white"}})
    eff = resolve_effective_appearance(
        cfg, active_app="csp", preview_app="ps")

    assert eff.target_app is None
    assert eff.theme_mode == "auto" or eff.theme_mode == "gray"


# ── Fingerprints ──────────────────────────────────────────────────────────


def test_color_only_change_moves_style_fingerprint_not_layout_fingerprint():
    from ui.theme_resolver import resolve_effective_appearance

    base = _cfg(**{"ui-theme": "gray", "sliderStyle": "default", "borderStyle": "auto"})
    tinted = _override_cfg({"csp": {"ui-theme": "black"}},
                           **{"ui-theme": "gray"})
    base_eff = resolve_effective_appearance(base)
    tinted_eff = resolve_effective_appearance(tinted, active_app="csp")

    assert base_eff.style_fingerprint != tinted_eff.style_fingerprint
    assert base_eff.layout_fingerprint == tinted_eff.layout_fingerprint


def test_slider_change_moves_both_fingerprints():
    from ui.theme_resolver import resolve_effective_appearance

    base = _cfg(**{"ui-theme": "gray", "sliderStyle": "default", "borderStyle": "auto"})
    themed = _override_cfg({"csp": {"sliderStyle": "sai"}},
                           **{"ui-theme": "gray"})
    base_eff = resolve_effective_appearance(base)
    themed_eff = resolve_effective_appearance(themed, active_app="csp")

    assert base_eff.style_fingerprint != themed_eff.style_fingerprint
    assert base_eff.layout_fingerprint != themed_eff.layout_fingerprint


# ── Host theme caching ────────────────────────────────────────────────────


def test_csp_host_theme_is_cached_and_mtime_invalidates(monkeypatch, tmp_path):
    from core import csp_brush_link
    from ui import theme_resolver

    sqlite_path = tmp_path / "Config.sqlite"
    sqlite_path.write_text("x", encoding="utf-8")
    calls = []

    def fake_get_csp_theme():
        calls.append(True)
        gray = 30 + len(calls) * 10
        hex_color = f"#{gray:02x}{gray:02x}{gray:02x}"
        return {"bg": hex_color, "text": "#ffffff",
                "border": f"1px solid {hex_color}", "barBg": hex_color}

    monkeypatch.setattr(csp_brush_link, "get_csp_theme", fake_get_csp_theme)
    monkeypatch.setattr(
        theme_resolver, "_discover_csp_sqlite", lambda: str(sqlite_path))

    cfg = _cfg(**{"ui-theme": "auto"})
    first = theme_resolver.resolve_effective_appearance(cfg, active_app="ps")
    second = theme_resolver.resolve_effective_appearance(cfg, active_app="ps")

    assert len(calls) == 1
    assert first.bg == second.bg == "#282828"

    # Same file, new mtime → the cached read must be dropped.
    future = time.time() + 10
    os.utime(sqlite_path, (future, future))
    third = theme_resolver.resolve_effective_appearance(cfg, active_app="ps")

    assert len(calls) == 2
    assert third.bg == "#323232"

    theme_resolver.clear_host_theme_cache()
    theme_resolver.resolve_effective_appearance(cfg, active_app="ps")
    assert len(calls) == 3


def test_monkeypatched_reader_invalidates_cache_without_clear(
        monkeypatch, tmp_path):
    from core import csp_brush_link
    from ui import theme_resolver

    sqlite_path = tmp_path / "Config.sqlite"
    sqlite_path.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        theme_resolver, "_discover_csp_sqlite", lambda: str(sqlite_path))

    monkeypatch.setattr(
        csp_brush_link, "get_csp_theme",
        lambda: {"bg": "#101010", "text": "#ffffff",
                 "border": "1px solid #101010", "barBg": "#101010"})
    first = theme_resolver.resolve_effective_appearance(
        _cfg(**{"ui-theme": "auto"}), active_app="ps")
    assert first.bg == "#101010"

    # A new function object (the usual monkeypatch) must invalidate the cache,
    # even though the file path and mtime are unchanged.
    monkeypatch.setattr(
        csp_brush_link, "get_csp_theme",
        lambda: {"bg": "#202020", "text": "#ffffff",
                 "border": "1px solid #202020", "barBg": "#202020"})
    second = theme_resolver.resolve_effective_appearance(
        _cfg(**{"ui-theme": "auto"}), active_app="ps")

    assert second.bg == "#202020"


def test_photocraft_host_theme_mtime_cache(monkeypatch, tmp_path):
    from core import photocraft_color_sync
    from ui import theme_resolver

    toml_path = tmp_path / "config.toml"
    toml_path.write_text("[interface]\n", encoding="utf-8")
    monkeypatch.setattr(
        photocraft_color_sync, "resolve_config_dir", lambda *a, **k: str(tmp_path))
    calls = []

    def fake_photocraft_theme(config_dir=None):
        calls.append(True)
        level = 16 * len(calls)
        hex_color = f"#{level:02x}{level:02x}{level:02x}"
        return {"bg": hex_color, "text": "#eeeeee",
                "border": f"1px solid {hex_color}", "barBg": hex_color}

    monkeypatch.setattr(
        photocraft_color_sync, "get_photocraft_theme", fake_photocraft_theme)

    cfg = _cfg(**{"ui-theme": "auto"})
    first = theme_resolver.resolve_effective_appearance(
        cfg, active_app="photocraft")
    theme_resolver.resolve_effective_appearance(cfg, active_app="photocraft")
    assert len(calls) == 1
    assert first.bg == "#101010"

    future = time.time() + 10
    os.utime(toml_path, (future, future))
    theme_resolver.resolve_effective_appearance(cfg, active_app="photocraft")
    assert len(calls) == 2


def test_photocraft_falls_back_to_csp_when_unavailable(monkeypatch, tmp_path):
    from core import csp_brush_link, photocraft_color_sync
    from ui import theme_resolver

    monkeypatch.setattr(
        photocraft_color_sync, "get_photocraft_theme", lambda *a, **k: None)
    monkeypatch.setattr(
        csp_brush_link, "get_csp_theme",
        lambda: {"bg": "#404040", "text": "#ffffff",
                 "border": "1px solid #202020", "barBg": "#202020"})
    monkeypatch.setattr(theme_resolver, "_discover_csp_sqlite", lambda: None)

    eff = theme_resolver.resolve_effective_appearance(
        _cfg(**{"ui-theme": "auto"}), active_app="photocraft")

    assert eff.bg == "#404040"
    assert eff.bar_bg == "#202020"


def test_host_theme_reader_accepts_one_and_zero_arg_callables():
    from ui.theme_resolver import resolve_effective_appearance

    cfg = _cfg(**{"ui-theme": "auto"})
    one_arg = resolve_effective_appearance(
        cfg, active_app="csp",
        host_theme_reader=lambda app: {"bg": "#111111", "text": "#ffffff",
                                       "border": "1px solid #222222"})
    zero_arg = resolve_effective_appearance(
        cfg, active_app="csp",
        host_theme_reader=lambda: {"bg": "#333333", "text": "#ffffff",
                                   "border": "1px solid #444444"})

    assert one_arg.bg == "#111111"
    assert zero_arg.bg == "#333333"
