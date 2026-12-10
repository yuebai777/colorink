"""Single source of truth for Colorink's effective appearance.

Both the main window chrome (``ui.window.theme``) and the settings panel need
to answer the same question: *which* background / text / border / slider /
border style is active right now, given the global config, the live
foreground drawing app and an optionally previewed app in the settings UI.

Keeping that logic here means the two call sites can never drift apart, and
per-app overrides (schema v8) are resolved in exactly one place. Host themes
(CSP / PhotoCraft) are cached by file mtime so repeated 100 ms foreground
polls and theme switches never hit SQLite on the GUI thread.
"""

from __future__ import annotations

import glob
import os
import time
from dataclasses import dataclass

from PyQt6.QtGui import QColor

from core import config
from ui.border_themes import resolve_border_theme_key
from ui.theme_contrast import readable_ink

# Concrete palettes, byte-for-byte identical to the legacy ``apply_style``
# tables so the default/global path is a pure refactor.
_FIXED_THEMES: dict[str, dict[str, str]] = {
    "black": {"bg": "#1e1e1e", "text": "#ffffff", "border": "#2d2d2d"},
    "white": {"bg": "#ffffff", "text": "#222222", "border": "#b2b2b2"},
    "gray": {"bg": "#b2b2b2", "text": "#222222", "border": "#787878"},
}
_AUTO_FALLBACK = {
    "bg": "#b2b2b2",
    "text": "#222222",
    "border": "#787878",
    "bar_bg": "#787878",
}

# How long a discovered CSP SQLite path is trusted before re-globbing. The
# file's own mtime is checked on every read, so edits are picked up at once;
# this TTL only avoids re-running the fairly expensive glob patterns.
_CSP_DISCOVERY_TTL = 5.0

# Cache key is (kind, id(reader), reader, path, mtime). Including the function
# object id is what makes ``monkeypatch.setattr(core.csp_brush_link,
# "get_csp_theme", ...)`` invalidate the cache automatically; keeping the
# object itself in the key also guards against id reuse after a short-lived
# test lambda is collected.
_HOST_THEME_CACHE: dict[tuple, dict | None] = {}
_CSP_DISCOVERY_AT = 0.0
_CSP_DISCOVERED_PATH: str | None = None


@dataclass(frozen=True)
class EffectiveAppearance:
    """Fully resolved appearance for one window/panel state."""

    active_app: str | None
    preview_app: str | None
    target_app: str | None
    theme_mode: str
    bg: str
    bar_bg: str
    border: str
    text: str
    slider_style: str
    border_style: str
    resolved_border_style: str
    theme_source: str
    slider_source: str
    border_source: str
    style_fingerprint: tuple
    layout_fingerprint: tuple


def clear_host_theme_cache() -> None:
    """Drop every cached host-theme read (used by tests and host switches)."""
    global _CSP_DISCOVERY_AT, _CSP_DISCOVERED_PATH
    _HOST_THEME_CACHE.clear()
    _CSP_DISCOVERY_AT = 0.0
    _CSP_DISCOVERED_PATH = None


def _mtime(path: str | None) -> float | None:
    if not path:
        return None
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _csp_candidate_patterns() -> list[str]:
    """The same CSP config locations ``get_csp_theme`` probes."""
    appdata = os.environ.get("APPDATA")
    userprofile = os.environ.get("USERPROFILE")
    patterns: list[str] = []
    if appdata:
        patterns.extend([
            os.path.join(appdata, "CELSYSUserData", "CELSYS", "CLIPStudioPaintVer*",
                         "Preference", "Config.sqlite"),
            os.path.join(appdata, "CELSYSUserData", "CELSYS_EN", "CLIPStudioPaintVer*",
                         "Preference", "Config.sqlite"),
            os.path.join(appdata, "CELSYS", "CLIPStudioPaintVer*",
                         "Preference", "Config.sqlite"),
            os.path.join(appdata, "CELSYS_EN", "CLIPStudioPaintVer*",
                         "Preference", "Config.sqlite"),
            os.path.join(appdata, "CELSYS", "CLIPStudioPaint", "*", "Boot", "Config.sqlite"),
            os.path.join(appdata, "CELSYS_EN", "CLIPStudioPaint", "*", "Boot",
                         "Config.sqlite"),
            os.path.join(appdata, "CELSYS", "CLIPStudioPaint", "*", "Preference",
                         "Config.sqlite"),
            os.path.join(appdata, "CELSYS_EN", "CLIPStudioPaint", "*", "Preference",
                         "Config.sqlite"),
        ])
    if userprofile:
        patterns.extend([
            os.path.join(userprofile, "Documents", "CELSYS", "CLIPStudioPaintVer*",
                         "Preference", "Config.sqlite"),
            os.path.join(userprofile, "Documents", "CELSYSUserData", "CELSYS",
                         "CLIPStudioPaintVer*", "Preference", "Config.sqlite"),
            os.path.join(userprofile, "Documents", "CELSYS", "CLIPStudioPaint", "*",
                         "Boot", "Config.sqlite"),
            os.path.join(userprofile, "Documents", "CELSYS", "CLIPStudioPaint", "*",
                         "Preference", "Config.sqlite"),
        ])
    return patterns


def _discover_csp_sqlite() -> str | None:
    """Most recently modified CSP ``Config.sqlite``, cached for 5 seconds."""
    global _CSP_DISCOVERY_AT, _CSP_DISCOVERED_PATH
    now = time.monotonic()
    if _CSP_DISCOVERY_AT and (now - _CSP_DISCOVERY_AT) < _CSP_DISCOVERY_TTL:
        return _CSP_DISCOVERED_PATH
    found: list[str] = []
    try:
        for pattern in _csp_candidate_patterns():
            found.extend(glob.glob(pattern))
    except Exception:
        found = []
    latest: str | None = None
    if found:
        try:
            latest = max(found, key=os.path.getmtime)
        except Exception:
            latest = found[0] if found else None
    _CSP_DISCOVERY_AT = now
    _CSP_DISCOVERED_PATH = latest
    return latest


def _cache_host_theme(kind: str, reader, path: str | None,
                      mtime: float | None, value) -> dict | None:
    result = dict(value) if isinstance(value, dict) else None
    key = (kind, id(reader), reader, path, mtime)
    # Bound the cache: one reader/path/mtime per kind is all a running app
    # needs; stale entries (an old CSP install, a previous test monkeypatch)
    # would otherwise accumulate for the whole session.
    for old_key in [k for k in _HOST_THEME_CACHE if k[0] == kind and k != key]:
        _HOST_THEME_CACHE.pop(old_key, None)
    _HOST_THEME_CACHE[key] = result
    return dict(result) if result is not None else None


def _read_photocraft_theme() -> dict | None:
    try:
        from core import photocraft_color_sync as pcs

        path = os.path.join(pcs.resolve_config_dir(), pcs.CONFIG_FILE)
        reader = pcs.get_photocraft_theme
    except Exception:
        return None
    mtime = _mtime(path)
    key = ("photocraft", id(reader), reader, path, mtime)
    if key in _HOST_THEME_CACHE:
        cached = _HOST_THEME_CACHE[key]
        return dict(cached) if isinstance(cached, dict) else None
    try:
        value = reader()
    except Exception:
        value = None
    return _cache_host_theme("photocraft", reader, path, mtime, value)


def _read_csp_theme() -> dict | None:
    try:
        from core import csp_brush_link

        reader = csp_brush_link.get_csp_theme
    except Exception:
        return None
    path = _discover_csp_sqlite()
    mtime = _mtime(path)
    key = ("csp", id(reader), reader, path, mtime)
    if key in _HOST_THEME_CACHE:
        cached = _HOST_THEME_CACHE[key]
        return dict(cached) if isinstance(cached, dict) else None
    try:
        value = reader()
    except Exception:
        value = None
    return _cache_host_theme("csp", reader, path, mtime, value)


def _call_host_reader(reader, app_id: str | None):
    """Call a caller-supplied host reader, tolerating zero/one-arg styles."""
    try:
        return reader(app_id)
    except TypeError:
        return reader()


def _host_theme(host_app: str | None, host_theme_reader=None) -> dict | None:
    """Read the host palette for *host_app* (PhotoCraft first, then CSP)."""
    if callable(host_theme_reader):
        theme = None
        try:
            theme = _call_host_reader(host_theme_reader, host_app)
        except Exception:
            theme = None
        if theme is not None:
            return theme if isinstance(theme, dict) else None
        if host_app != "photocraft":
            return None
        try:
            theme = _call_host_reader(host_theme_reader, "csp")
        except Exception:
            theme = None
        return theme if isinstance(theme, dict) else None

    if host_app == "photocraft":
        theme = _read_photocraft_theme()
        if theme is not None:
            return theme
    return _read_csp_theme()


def _auto_colors(cfg: dict, norm_active: str | None, target_app: str | None,
                 host_theme_reader=None) -> tuple[str, str, str, str]:
    host_app = target_app or norm_active
    if host_app is None and cfg.get("syncSoftware") == "photocraft":
        host_app = "photocraft"
    theme = _host_theme(host_app, host_theme_reader)
    if not isinstance(theme, dict):
        return (
            _AUTO_FALLBACK["bg"], _AUTO_FALLBACK["bar_bg"],
            _AUTO_FALLBACK["border"], _AUTO_FALLBACK["text"],
        )
    try:
        bg = str(theme["bg"])
        text = str(theme["text"])
        raw_border = str(theme["border"])
        border = raw_border.split(" ")[-1] if "solid" in raw_border else raw_border
        # Legacy behaviour: the title/tab band uses the frame colour for host
        # themes (both reader dicts already carry matching values).
        bar_bg = border
        return bg, bar_bg, border, text
    except Exception:
        return (
            _AUTO_FALLBACK["bg"], _AUTO_FALLBACK["bar_bg"],
            _AUTO_FALLBACK["border"], _AUTO_FALLBACK["text"],
        )


def _eyedropper_colors(cfg: dict, override: dict,
                       theme_source: str) -> tuple[str, str, str, str]:
    if theme_source.startswith("app:"):
        bar_raw = override.get("dropperColorBar") or cfg.get(
            "uiThemeDropperColorBar") or "#787878"
        bg_raw = override.get("dropperColorBg") or cfg.get(
            "uiThemeDropperColorBg") or "#b2b2b2"
    else:
        bar_raw = cfg.get("uiThemeDropperColorBar") or "#787878"
        bg_raw = cfg.get("uiThemeDropperColorBg") or "#b2b2b2"
    try:
        bar_color = QColor(str(bar_raw))
        bg_color = QColor(str(bg_raw))
        if not bar_color.isValid():
            bar_color = QColor("#787878")
        if not bg_color.isValid():
            bg_color = QColor("#b2b2b2")
        bg = bg_color.name()
        bar_bg = bar_color.name()
        return bg, bar_bg, bar_bg, readable_ink(bg)
    except Exception:
        return "#787878", "#787878", "#787878", "#222222"


def resolve_effective_appearance(
    cfg: dict | None,
    active_app: str | None = None,
    *,
    preview_app: str | None = None,
    host_theme_reader=None,
) -> EffectiveAppearance:
    """Resolve the complete appearance for *active_app* / *preview_app*."""
    cfg = cfg if isinstance(cfg, dict) else {}
    norm_active = config.normalize_app_appearance_id(active_app)
    norm_preview = config.normalize_app_appearance_id(preview_app)
    per_app_on = bool(cfg.get("perAppAppearanceEnabled", False))
    target_app = (norm_preview or norm_active) if per_app_on else None
    override = (config.get_app_appearance_override(cfg, target_app)
                if target_app else {})

    # ── Theme mode ──
    theme_mode = override.get("ui-theme")
    if isinstance(theme_mode, str) and theme_mode in config._VALID_UI_THEMES:
        theme_source = f"app:{target_app}"
    else:
        theme_mode = cfg.get("ui-theme", "auto")
        theme_source = "global"
    if not isinstance(theme_mode, str) or theme_mode not in config._VALID_UI_THEMES:
        theme_mode = "gray"

    # ── Slider style ──
    slider_style = override.get("sliderStyle")
    if isinstance(slider_style, str) and slider_style in config._VALID_SLIDER_STYLES:
        slider_source = f"app:{target_app}"
    else:
        slider_style = cfg.get("sliderStyle", "default")
        slider_source = "global"
    if not isinstance(slider_style, str) or not slider_style:
        slider_style = "default"

    # ── Border style ──
    border_style = override.get("borderStyle")
    if isinstance(border_style, str) and border_style in config._VALID_BORDER_STYLES:
        border_source = f"app:{target_app}"
    else:
        border_style = cfg.get("borderStyle", "auto")
        border_source = "global"
    if not isinstance(border_style, str) or not border_style:
        border_style = "auto"

    # ── Concrete colours ──
    if theme_mode == "auto":
        bg, bar_bg, border, text = _auto_colors(
            cfg, norm_active, target_app, host_theme_reader)
    elif theme_mode == "eyedropper":
        bg, bar_bg, border, text = _eyedropper_colors(
            cfg, override, theme_source)
    else:
        palette = _FIXED_THEMES.get(theme_mode, _FIXED_THEMES["gray"])
        bg = palette["bg"]
        text = palette["text"]
        border = palette["border"]
        bar_bg = border

    resolved_border_style = resolve_border_theme_key(border_style, slider_style)
    style_fingerprint = (
        bg, bar_bg, border, text, slider_style, resolved_border_style,
    )
    layout_fingerprint = (slider_style, resolved_border_style)
    return EffectiveAppearance(
        active_app=norm_active,
        preview_app=norm_preview,
        target_app=target_app,
        theme_mode=theme_mode,
        bg=bg,
        bar_bg=bar_bg,
        border=border,
        text=text,
        slider_style=slider_style,
        border_style=border_style,
        resolved_border_style=resolved_border_style,
        theme_source=theme_source,
        slider_source=slider_source,
        border_source=border_source,
        style_fingerprint=style_fingerprint,
        layout_fingerprint=layout_fingerprint,
    )
