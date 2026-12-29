"""Colour spaces and wheel tab policy shared by the config, layout and UI."""

# ── Color-space module definitions ────────────────────────────────────────
# Each module bundles a default wheel mode + slider subset (user can
# still toggle individual slider groups in settings via the "module
# default + adjustable" policy).
SLIDER_SPACES = ("RGB", "HSV", "VHSV", "HSL", "LAB", "OKLab", "OKLCh")

# Canonical channel identifiers per slider space, in display order.
SLIDER_CHANNELS = {
    "RGB": ("R", "G", "B"),
    "HSV": ("H_hsv", "S_hsv", "V_hsv"),
    "VHSV": ("H_vhsv", "S_vhsv", "V_vhsv"),
    "HSL": ("H_hsl", "L_hsl", "S_hsl"),
    "LAB": ("L_lab", "a_lab", "b_lab"),
    "OKLab": ("L_oklab", "a_oklab", "b_oklab"),
    "OKLCh": ("L_oklch", "C_oklch", "h_oklch"),
}
SLIDER_CHANNEL_PANELS = {f"sliders.{group.lower()}": group for group in SLIDER_SPACES}
SLIDER_CHANNELS_KEY = "sliderChannels"


def slider_panel_group(group_or_pid: object) -> str | None:
    """Resolve a slider group name ('HSV') or panel id ('sliders.hsv') to canonical group."""
    if not isinstance(group_or_pid, str):
        return None
    if group_or_pid in SLIDER_CHANNELS:
        return group_or_pid
    if group_or_pid in SLIDER_CHANNEL_PANELS:
        return SLIDER_CHANNEL_PANELS[group_or_pid]
    lower = group_or_pid.lower()
    if lower in SLIDER_CHANNEL_PANELS:
        return SLIDER_CHANNEL_PANELS[lower]
    return SLIDER_CHANNEL_PANELS.get(f"sliders.{lower}")


def _clean_group_channels(group: str, raw) -> dict[str, bool]:
    if not isinstance(raw, dict):
        return {}
    channels = SLIDER_CHANNELS[group]
    hidden = {
        chan: False
        for chan in channels
        if chan in raw and type(raw[chan]) is bool and not raw[chan]
    }
    # Never allow hiding all channels of a slider group.
    if len(hidden) >= len(channels):
        return {}
    return hidden


def clean_slider_channels(raw) -> dict[str, dict[str, bool]]:
    """Sanitize sparse per-slider-group channel visibility overrides.

    Only explicit ``False`` flags are retained, and every group is guaranteed
    at least one visible channel.
    """
    result = {}
    if isinstance(raw, dict):
        for pid, group in SLIDER_CHANNEL_PANELS.items():
            page = raw.get(pid)
            if not isinstance(page, dict):
                continue
            cleaned = _clean_group_channels(group, page)
            if cleaned:
                result[pid] = cleaned
    return result


def slider_channel_visibility(cfg, group_or_pid: str) -> dict[str, bool]:
    """Return effective ``{channel: visible}`` for a slider group (>= 1 True)."""
    group = slider_panel_group(group_or_pid)
    if group is None:
        return {}
    channels = SLIDER_CHANNELS[group]
    pid = f"sliders.{group.lower()}"
    stored = cfg.get(SLIDER_CHANNELS_KEY) if isinstance(cfg, dict) else None
    page = stored.get(pid) if isinstance(stored, dict) else None
    hidden = _clean_group_channels(group, page)
    return {chan: chan not in hidden for chan in channels}


def set_slider_channel_visible(cfg: dict, group_or_pid: str, channel: str, visible: bool) -> bool:
    """Toggle one channel's visibility in *cfg*; refuses to hide the last visible channel."""
    if not isinstance(cfg, dict) or type(visible) is not bool:
        return False
    group = slider_panel_group(group_or_pid)
    if group is None:
        return False
    channels = SLIDER_CHANNELS[group]
    if channel not in channels:
        return False
    current = slider_channel_visibility(cfg, group)
    if current[channel] is visible:
        return False
    if not visible and sum(1 for shown in current.values() if shown) <= 1:
        return False

    pid = f"sliders.{group.lower()}"
    updated = dict(current)
    updated[channel] = visible
    page = {chan: False for chan in channels if not updated[chan]}

    existing = cfg.get(SLIDER_CHANNELS_KEY)
    result = clean_slider_channels(existing)
    if page:
        result[pid] = page
    else:
        result.pop(pid, None)
    if result:
        cfg[SLIDER_CHANNELS_KEY] = result
    else:
        cfg.pop(SLIDER_CHANNELS_KEY, None)
    return True


def snapshot_slider_channels(cfg, pids) -> dict[str, dict[str, bool]]:
    """Capture sparse channel overrides for the given slider panel ids.

    Empty dicts represent 'all channels visible' so restore() can clear edits;
    panel ids absent from *pids* are left untouched.
    """
    current = clean_slider_channels(cfg.get(SLIDER_CHANNELS_KEY) if isinstance(cfg, dict) else None)
    result = {}
    for pid in pids:
        if pid in SLIDER_CHANNEL_PANELS:
            result[pid] = dict(current.get(pid, {}))
    return result


def restore_slider_channels(cfg: dict, pages: dict) -> set[str]:
    """Apply channel visibility overrides only for slider panels present in *pages*."""
    if not isinstance(cfg, dict) or not isinstance(pages, dict):
        return set()
    current = clean_slider_channels(cfg.get(SLIDER_CHANNELS_KEY))
    changed = set()
    result = dict(current)
    for pid, raw in pages.items():
        group = SLIDER_CHANNEL_PANELS.get(pid)
        if group is None:
            continue
        cleaned = _clean_group_channels(group, raw)
        if current.get(pid, {}) != cleaned:
            changed.add(pid)
            if cleaned:
                result[pid] = cleaned
            else:
                result.pop(pid, None)
    if changed:
        if result:
            cfg[SLIDER_CHANNELS_KEY] = result
        else:
            cfg.pop(SLIDER_CHANNELS_KEY, None)
    return changed

# Keep the historical "lch" setting for CIELAB expressed as L*, C*, h°.
SV_LOCK_SPACES = ("oklch", "lch")
DEFAULT_SV_LOCK_SPACE = "oklch"


def normalize_sv_lock_space(raw: object) -> str:
    """Older HSV-family locks fall back to the default perceptual space."""
    key = raw.strip().lower() if isinstance(raw, str) else ""
    return key if key in SV_LOCK_SPACES else DEFAULT_SV_LOCK_SPACE


WHEEL_DEFS = {
    "hsv":   {"wheel": "hsv-square",    "sliders": SLIDER_SPACES},
    "vhsv":  {"wheel": "vhsv-square",   "sliders": SLIDER_SPACES},
    "hls":   {"wheel": "hls-triangle",  "sliders": SLIDER_SPACES},
    "rgb":   {"wheel": "rgb-slice",     "sliders": SLIDER_SPACES},
    "lch":   {"wheel": "oklch-slice",   "sliders": SLIDER_SPACES},
}

WHEEL_ORDER = tuple(WHEEL_DEFS)
WHEEL_ELEMENTS = 'wheelElements'
WHEEL_ELEMENT_KEYS = ('showPickerSwatches', 'showColorCompare', 'showSvLockButton', 'showColorValueReadout')
BAR_ELEMENTS = 'swatchBarElements'
BAR_ELEMENT_KEYS = ('showBackground', 'showTransparent', 'showColorCompare', 'showSvLockButton', 'showColorValueReadout')


def clean_bar_elements(raw):
    if not isinstance(raw, dict):
        return {}
    return {key: raw[key] for key in BAR_ELEMENT_KEYS if type(raw.get(key)) is bool}


def bar_elements(cfg):
    """Legacy workspaces inherit the original readout, comparison and lock flags."""
    stored = cfg.get(BAR_ELEMENTS, {})
    return {key: stored.get(key, cfg.get(key, True) if key in WHEEL_ELEMENT_KEYS else True)
            for key in BAR_ELEMENT_KEYS}

# ── LAB / OKLab visualizer tabs ───────────────────────────────────────────
# Both modes are pages of the primary LAB canvas when enabled in
# ``labVisualizerTabs``; a mode docked independently is masked by ownership.
LAB_MODES = ('lab', 'oklab')


# Sparse overrides keep pre-existing workspaces and their defaults intact.
PICKER_OPTIONS = "pickerOptions"
_COMMON = {
    "showLabToggleButton": bool, "showModuleSwitchButton": bool,
    "previewBoxPosition": ("top-left", "bottom-left"),
    "ringlessControlsSide": ("left", "right"), "ringlessControlBarPosition": ("top", "bottom"),
}
_WHEEL_OPTIONS = _COMMON | {
    "flipColorWheelHorizontally": bool, "hideHueRing": bool,
}
_LAB_OPTIONS = _COMMON | {
    "labViewShape": ("square", "disc"),
    "labHarmonyMode": ("complementary", "split", "analogous", "triadic", "rectangle"),
    "showPickerSwatches": bool, "showColorCompare": bool, "showColorValueReadout": bool,
    "showLabShapeButton": bool, "showLabHarmonyButton": bool,
    "showLabLightnessSlider": bool, "showLabCheckerboard": bool,
}
_PICKER_FIELDS = ({f"wheel.{key}": _WHEEL_OPTIONS for key in WHEEL_ORDER}
                  | {f"{key}.visualizer": _LAB_OPTIONS for key in LAB_MODES})


def clean_picker_options(raw):
    result = {}
    if isinstance(raw, dict):
        for pid, fields in _PICKER_FIELDS.items():
            page = raw.get(pid)
            if not isinstance(page, dict):
                continue
            valid = {k: page[k] for k, choices in fields.items() if k in page
                     and (type(page[k]) is bool if choices is bool else page[k] in choices)}
            if valid:
                result[pid] = valid
    return result


def picker_config(cfg, pid):
    """Read a panel's effective settings without writing into shared defaults."""
    overrides = cfg.get(PICKER_OPTIONS, {}).get(pid)
    return cfg | overrides if overrides else cfg


def picker_changes(cfg, pid, **changes):
    pages = cfg.get(PICKER_OPTIONS, {})
    return {PICKER_OPTIONS: pages | {pid: pages.get(pid, {}) | changes}}


def clean_wheel_elements(raw):
    """Tolerant settings load only; portable presets must still validate strictly."""
    result = {}
    if isinstance(raw, dict):
        for key in WHEEL_ORDER:
            pid = f'wheel.{key}'
            page = raw.get(pid)
            if isinstance(page, dict):
                flags = {k: v for k, v in page.items() if k in WHEEL_ELEMENT_KEYS and type(v) is bool}
                if flags:
                    result[pid] = flags
    return result


def normalize_wheel_module_order(order) -> list[str]:
    """Return all canonical wheel module keys in the user's preferred order."""
    result: list[str] = []
    if isinstance(order, (list, tuple)):
        for item in order:
            key = str(item).lower()
            if key in WHEEL_DEFS and key not in result:
                result.append(key)
    for key in WHEEL_ORDER:
        if key not in result:
            result.append(key)
    return result


def normalize_wheel_module_tabs(
    enabled, order=None, active_module: str | None = None,
) -> list[str]:
    """Return enabled wheel module keys ordered by ``wheelModuleOrder``.

    Guarantees at least one module stays enabled (falling back to
    ``active_module`` or ``"hsv"``) so the wheel tab bar never empties out.
    """
    ordered = normalize_wheel_module_order(order)
    if isinstance(enabled, (list, tuple)):
        enabled_set = {str(k).lower() for k in enabled if str(k).lower() in WHEEL_DEFS}
    else:
        enabled_set = set(WHEEL_ORDER)
    tabs = [k for k in ordered if k in enabled_set]
    if not tabs:
        fallback = str(active_module or "hsv").lower()
        if fallback not in WHEEL_DEFS:
            fallback = "hsv"
        tabs = [fallback]
    return tabs


def enable_wheel_tab(cfg: dict, key: str, *, replace: str | None = None) -> None:
    """Return a wheel without discarding other (possibly masked) candidates."""
    order = cfg.get("wheelModuleOrder")
    enabled = normalize_wheel_module_tabs(cfg.get("wheelModuleTabs"), order, key)
    if replace in enabled:
        enabled.remove(replace)
    cfg["wheelModuleTabs"] = normalize_wheel_module_tabs([*enabled, key], order, key)


def reorder_wheel_tabs(cfg: dict, keys, *, active: str) -> None:
    """Only reorder visible slots. Floated, docked and disabled tabs keep their rank."""
    full = normalize_wheel_module_order(cfg.get("wheelModuleOrder"))
    visible = dict.fromkeys(k for k in keys if k in WHEEL_DEFS)
    ordered = iter(visible)
    cfg["wheelModuleOrder"] = [next(ordered) if k in visible else k for k in full]
    cfg["wheelModuleTabs"] = normalize_wheel_module_tabs(
        cfg.get("wheelModuleTabs"), cfg["wheelModuleOrder"], active)


def normalize_lab_visualizer_order(order) -> list[str]:
    """Return both LAB/OKLab mode keys in the user's preferred order."""
    result: list[str] = []
    if isinstance(order, (list, tuple)):
        for item in order:
            key = str(item).lower()
            if key in LAB_MODES and key not in result:
                result.append(key)
    for key in LAB_MODES:
        if key not in result:
            result.append(key)
    return result


def normalize_lab_visualizer_tabs(
    enabled, order=None, active_mode: str | None = None,
) -> list[str]:
    """Return enabled LAB/OKLab modes ordered by ``labVisualizerOrder``.

    Guarantees at least one mode stays enabled (falling back to
    ``active_mode`` or ``"lab"``) so the LAB tab bar never empties out.
    """
    ordered = normalize_lab_visualizer_order(order)
    if isinstance(enabled, (list, tuple)):
        enabled_set = {str(k).lower() for k in enabled if str(k).lower() in LAB_MODES}
    else:
        enabled_set = set(LAB_MODES)
    tabs = [k for k in ordered if k in enabled_set]
    if not tabs:
        fallback = str(active_mode or "lab").lower()
        if fallback not in LAB_MODES:
            fallback = "lab"
        tabs = [fallback]
    return tabs


def enable_lab_tab(cfg: dict, mode: str, *, replace: str | None = None) -> None:
    """Return a LAB mode without discarding other (possibly masked) candidates."""
    mode = str(mode).lower()
    if mode not in LAB_MODES:
        mode = "lab"
    order = cfg.get("labVisualizerOrder")
    enabled = normalize_lab_visualizer_tabs(cfg.get("labVisualizerTabs"), order, mode)
    if replace in enabled:
        enabled.remove(replace)
    cfg["labVisualizerTabs"] = normalize_lab_visualizer_tabs([*enabled, mode], order, mode)


def reorder_lab_tabs(cfg: dict, keys, *, active: str) -> None:
    """Only reorder visible slots. Disabled and docked modes keep their rank."""
    full = normalize_lab_visualizer_order(cfg.get("labVisualizerOrder"))
    visible = dict.fromkeys(k for k in keys if k in LAB_MODES)
    ordered = iter(visible)
    cfg["labVisualizerOrder"] = [next(ordered) if k in visible else k for k in full]
    cfg["labVisualizerTabs"] = normalize_lab_visualizer_tabs(
        cfg.get("labVisualizerTabs"), cfg["labVisualizerOrder"], active)
