"""Portable workspace and floating-window presets. No widgets or file dialogs.

The config store owns the layout grammar; presets use its strict readers so
nothing accepted here can disappear during a subsequent, more tolerant load.
"""

from __future__ import annotations

import json
from copy import deepcopy

from core import config
from core.color_modules import (
    BAR_ELEMENTS,
    PICKER_OPTIONS,
    SLIDER_CHANNELS,
    SLIDER_CHANNELS_KEY,
    clean_bar_elements,
    clean_picker_options,
    clean_slider_channels,
    normalize_lab_visualizer_order,
    normalize_sv_lock_space,
    slider_panel_group,
)
from ui.lab_harmony import HARMONY_MODE_OFFSETS
from ui.panels import flip, registry, store, tree, wheel_elements

MAX_BYTES = 128 * 1024
_FORMAT = "colorink-workspace"
_FLOAT_FORMAT = "colorink-float-workspace"
_FLOAT_OPTIONS = {"tabs", "spacing", "groups"}
WINDOW_RECT_KEY = "windowRect"
_VOLATILE_VIEW_KEYS = frozenset({
    "workspaceView", "colorSpaceModule", "visualizerMode",
    "colorValueReadoutMode", "labViewShape", "labHarmonyMode",
    WINDOW_RECT_KEY,
})
_VOLATILE_PICKER_OPTIONS = frozenset({"labViewShape", "labHarmonyMode"})

# Positive list, not a prefix match: new global preferences, panelDrag, global hotkeys,
# history/mixer contents and even the preset library itself must never travel.
_FLAGS = (
    "showColorWheel", "showLabVisualizer", "hideWheelAffectsFloating",
    "showPickerSwatches", "showLabToggleButton", "showLabShapeButton",
    "showLabHarmonyButton", "showLabCheckerboard", "showLabLightnessSlider",
    "showSvLockButton", "showColorCompare", "showColorValueReadout", "swatchBarWideForeground",
    "oklchChromaClipGamut", "oklchFixedChromaScale",
    "showModuleSwitchButton", "flipColorWheelHorizontally", "hideHueRing",
    "floatingWheelShowSwatches", "floatingWheelShowButtons", "slidersTabs",
    "mixerStepped", "mixingPadStepped", *(f"showSliders{g}" for g in config.SLIDER_GROUPS),
)
_RANGES = {
    "sliderSameSpace": (2, 20), "sliderDiffSpace": (2, 30), "panelTopGap": (0, 30),
    "sliderScrollStep": (1, 10), "historyColumns": (3, 24), "historyRows": (1, 48),
    "mixerRows": (1, 20), "mixerRowHeight": (12, 28), "mixerRowSpacing": (0, 16),
    "mixerSteps": (2, 32), "shadingRampSteps": (5, 9), "shadingRampHueShift": (-90, 90),
    "mixingPadGridSize": (3, 9), **{config.slider_order_key(g): (0, 100) for g in config.SLIDER_GROUPS},
}
_MODES = {
    "workspaceView": ("wheel", "lab"),
    # Accept previous modes on import. capture() migrates them on restore.
    "svLockSpace": ("hsv", "vhsv", "hls", "oklch", "lch"),
    "visualizerMode": ("lab", "oklab"), "labViewShape": ("square", "disc"),
    "labHarmonyMode": HARMONY_MODE_OFFSETS, "colorSpaceModule": registry.WHEEL_MODULES,
    "previewBoxPosition": ("top-left", "bottom-left"), "ringlessControlsSide": ("left", "right"),
    "ringlessControlBarPosition": ("top", "bottom"), "mixerColorSpace": ("srgb", "lab", "oklab", "oklch", "pigment"),
    "colorValueReadoutMode": ("rgb", "hsv", "hls", "lab", "oklab", "oklch", "hex", "contrast"),
    "shadingRampPreset": ("warm_light", "cool_light", "neutral", "custom"),
    "mixingPadColorSpace": ("pigment", "oklab", "srgb"),
}
_ORDERS = {"wheelModuleOrder": registry.WHEEL_MODULES, "wheelModuleTabs": registry.WHEEL_MODULES,
           "labVisualizerOrder": _MODES["visualizerMode"],
           "labVisualizerTabs": _MODES["visualizerMode"]}
_KEYS = (*_FLAGS, *_RANGES, *_MODES, *_ORDERS, store.FLOATING_KEY, "floatingWheelPageOptions", BAR_ELEMENTS)
_OPTIONAL = (store.CONFIG_KEY, "pickerDocks", flip.KEY, flip.FLOATS, wheel_elements.KEY, PICKER_OPTIONS, SLIDER_CHANNELS_KEY, WINDOW_RECT_KEY)
# Keys added after v1 presets shipped stay optional on import so older presets keep loading.
_COMPAT_OPTIONAL = frozenset({
    "labVisualizerTabs",
    "swatchBarWideForeground",
    BAR_ELEMENTS,
    "showSlidersColorGroups",
    "orderSlidersColorGroups",
    "showSlidersShadingRamp",
    "orderSlidersShadingRamp",
    "showSlidersMixingPad",
    "orderSlidersMixingPad",
    "shadingRampSteps",
    "shadingRampPreset",
    "shadingRampHueShift",
    "mixingPadColorSpace",
    "mixingPadStepped",
    "mixingPadGridSize",
    "oklchChromaClipGamut",
    "oklchFixedChromaScale",
})


def capture(cfg: dict) -> dict:
    """Return a detached, JSON-ready snapshot, including defaults for sparse configs."""
    defaults = config.default_hotkey_config()
    result = {key: cfg.get(key, defaults[key]) for key in _KEYS}
    result["svLockSpace"] = normalize_sv_lock_space(result["svLockSpace"])
    if "labVisualizerTabs" not in cfg and "visualizerMode" in cfg:
        mode = result["visualizerMode"]
        if mode in _MODES["visualizerMode"] and mode not in result["labVisualizerTabs"]:
            result["labVisualizerTabs"] = [mode]
    result.update({key: cfg[key] for key in _OPTIONAL if cfg.get(key)})
    if SLIDER_CHANNELS_KEY in result:
        cleaned = clean_slider_channels(result[SLIDER_CHANNELS_KEY])
        if cleaned:
            result[SLIDER_CHANNELS_KEY] = cleaned
        else:
            result.pop(SLIDER_CHANNELS_KEY, None)
    # A dedicated shortcut belongs to its group, not to a preset row number.
    snapshot = deepcopy(result)
    flip.clean_group_options(snapshot.get(flip.KEY))
    floats = snapshot.get(flip.FLOATS)
    if isinstance(floats, dict):
        for options in floats.values():
            if isinstance(options, dict):
                flip.clean_group_options(options.get('groups'))
    return snapshot


def _strip_tree_tabs(node):
    if isinstance(node, list):
        return [_strip_tree_tabs(item) for item in node]
    if isinstance(node, dict):
        is_tabs = node.get("kind") == "tabs"
        return {k: _strip_tree_tabs(v) for k, v in node.items()
                if not (is_tabs and k == "current")}
    return node


def _strip_flip_state(groups):
    if not isinstance(groups, list):
        return groups
    return [{k: v for k, v in g.items() if k != "flipped"} if isinstance(g, dict) else g
            for g in groups]


def layout_signature(snapshot: dict) -> dict:
    """Compare workspace structure without volatile runtime viewing state."""
    sig = deepcopy(normalized_snapshot(snapshot))
    for key in _VOLATILE_VIEW_KEYS:
        sig.pop(key, None)
    if flip.KEY in sig:
        sig[flip.KEY] = _strip_flip_state(sig[flip.KEY])
    floats = sig.get(flip.FLOATS)
    if isinstance(floats, dict):
        for opts in floats.values():
            if isinstance(opts, dict) and "groups" in opts:
                opts["groups"] = _strip_flip_state(opts["groups"])
    if store.CONFIG_KEY in sig:
        sig[store.CONFIG_KEY] = _strip_tree_tabs(sig[store.CONFIG_KEY])
    docks = sig.get("pickerDocks")
    if isinstance(docks, dict):
        sig["pickerDocks"] = {k: _strip_tree_tabs(v) for k, v in docks.items()}
    floating = sig.get(store.FLOATING_KEY)
    if isinstance(floating, dict):
        cleaned = {}
        for pid, record in floating.items():
            if isinstance(record, dict):
                entry = {k: v for k, v in record.items() if k not in ("rect", "userResized")}
                if "tree" in entry:
                    entry["tree"] = _strip_tree_tabs(entry["tree"])
                cleaned[pid] = entry
            else:
                cleaned[pid] = {}
        sig[store.FLOATING_KEY] = cleaned
    picker_opts = sig.get(PICKER_OPTIONS)
    if isinstance(picker_opts, dict):
        cleaned_opts = {}
        for pid, opts in picker_opts.items():
            if isinstance(opts, dict):
                trimmed = {k: v for k, v in opts.items() if k not in _VOLATILE_PICKER_OPTIONS}
                if trimmed:
                    cleaned_opts[pid] = trimmed
        if cleaned_opts:
            sig[PICKER_OPTIONS] = cleaned_opts
        else:
            sig.pop(PICKER_OPTIONS, None)
    return sig


def normalized_snapshot(snapshot: dict) -> dict:
    """Canonical contents for applying and comparing an existing workspace."""
    values = capture(snapshot)
    # A legacy preset (exported before ``labVisualizerTabs`` existed) kept
    # both LAB/OKLab tabs enabled in its saved order.
    if "labVisualizerTabs" not in snapshot:
        values["labVisualizerTabs"] = normalize_lab_visualizer_order(
            snapshot.get("labVisualizerOrder"))
    return values


def restore(cfg: dict, snapshot: dict) -> None:
    """Replace only the workspace, preserving the live config's identity."""
    values = normalized_snapshot(snapshot)
    # An absent tree means derive from switches, not keep the previous tree.
    for key in _OPTIONAL:
        cfg.pop(key, None)
    cfg.update(values)


def _valid_wheel_elements(snapshot, members=None):
    elements = snapshot.get(wheel_elements.KEY, {})
    if not isinstance(elements, dict):
        return False
    for pid, overrides in elements.items():
        if pid not in registry.WHEEL_PANELS or (members is not None and pid not in members):
            return False
        if not isinstance(overrides, dict) or any(
                key not in wheel_elements.KEYS or type(value) is not bool for key, value in overrides.items()):
            return False
    return True


def _valid_slider_channels(snapshot, members=None):
    if SLIDER_CHANNELS_KEY not in snapshot:
        return True
    channels = snapshot[SLIDER_CHANNELS_KEY]
    if not isinstance(channels, dict) or not channels:
        return False
    for pid, overrides in channels.items():
        group = slider_panel_group(pid)
        if group is None or pid != f"sliders.{group.lower()}" or (members is not None and pid not in members):
            return False
        allowed = SLIDER_CHANNELS[group]
        if (not isinstance(overrides, dict) or not overrides
                or any(key not in allowed or value is not False for key, value in overrides.items())):
            return False
        if len(overrides) >= len(allowed):
            return False
    return True


def _valid_float_options(options, members):
    step = options.get("sliderScrollStep", 1)
    groups = options["groups"]
    return (type(options["tabs"]) is bool
            and type(options["spacing"]) is int and 0 <= options["spacing"] <= 30
            and type(step) is int and 1 <= step <= 10
            and flip.valid_groups(groups, floating=True)
            and all(pid in members for group in groups for side in flip.SIDES for pid in group[side]))


def valid_float_snapshot(s, *, allow_empty=False):
    """Only the private editor draft may use the canonical empty column."""
    if (not isinstance(s, dict)
            or s.keys() - {"sliderScrollStep", wheel_elements.KEY, SLIDER_CHANNELS_KEY} != _FLOAT_OPTIONS | {"tree", "onTop"}
            or type(s["onTop"]) is not bool):
        return False
    if allow_empty and s["tree"] == tree.Split(tree.VERTICAL, ()).to_json():
        members = ()
    else:
        node = store.parse_tree(s["tree"], strict=True, floating=True)
        if node is None:
            return False
        members = node.panels()
    return (_valid_float_options(s, members)
            and _valid_wheel_elements(s, members)
            and _valid_slider_channels(s, members))


def _valid_workspaces(workspaces, states):
    if not isinstance(workspaces, dict):
        return False
    # Options can be keyed by any member, but only once per window, even
    # for old groups with no tree.
    seen = set()
    for pid, options in workspaces.items():
        if (pid not in states or not isinstance(options, dict)
                or options.keys() - {"sliderScrollStep"} != _FLOAT_OPTIONS):
            return False
        leader = states[pid].group_id or pid
        members = {p for p, state in states.items() if (state.group_id or p) == leader}
        if leader in seen or not _valid_float_options(options, members):
            return False
        seen.add(leader)
    return True


def _valid_wheel_options(options):
    if not isinstance(options, dict):
        return False
    for pid, opts in options.items():
        if pid not in registry.WHEEL_PANELS or not isinstance(opts, dict):
            return False
        if opts.keys() - {"buttons", "swatches", "lab_enabled", "follow_global_lab", "view"}:
            return False
        if opts.get("view", "wheel") not in ("wheel", "lab") or any(
                type(v) is not bool for k, v in opts.items() if k != "view"):
            return False
    return True


def valid_window_rect(rect) -> bool:
    if not isinstance(rect, list) or len(rect) != 4:
        return False
    if any(type(v) is not int for v in rect):
        return False
    x, y, w, h = rect
    return (-10000 <= x <= 50000 and -10000 <= y <= 50000
            and 0 < w <= 16384 and 0 < h <= 16384
            and w * h <= 8192 * 8192)


def valid_snapshot(s):
    """Check imported files and library entries from settings backups alike."""
    if not isinstance(s, dict):
        return False
    # Older snapshots can omit these settings. Validate them whenever present.
    required = set(_KEYS) - _COMPAT_OPTIONAL
    if required - s.keys() or s.keys() - (set(_KEYS) | set(_OPTIONAL)):
        return False
    if WINDOW_RECT_KEY in s and not valid_window_rect(s[WINDOW_RECT_KEY]):
        return False
    if not flip.valid_groups(s.get(flip.KEY, [])) or not _valid_wheel_options(s["floatingWheelPageOptions"]):
        return False
    options = s.get(PICKER_OPTIONS, {})
    if options != clean_picker_options(options):
        return False
    bar = s.get(BAR_ELEMENTS, {})
    if bar != clean_bar_elements(bar):
        return False
    if not _valid_wheel_elements(s) or not _valid_slider_channels(s):
        return False
    if any(type(s[k]) is not bool for k in _FLAGS if k in s):
        return False
    if any(type(s[k]) is not int or not lo <= s[k] <= hi for k, (lo, hi) in _RANGES.items() if k in s):
        return False
    if any(not isinstance(s[k], str) or s[k] not in choices for k, choices in _MODES.items() if k in s):
        return False
    for key, choices in _ORDERS.items():
        if key not in s:
            continue
        items = s[key]
        if not (isinstance(items, list) and items and all(item in choices for item in items)
                and len(set(items)) == len(items)):
            return False
    try:
        store.load_optional_from(s, strict=True)
        states = store.load_floating_from(s, strict=True)
    except ValueError:
        return False
    return _valid_workspaces(s.get(flip.FLOATS, {}), states)


def valid_name(name, *, reserved=()):
    return (isinstance(name, str) and 0 < len(name) <= 48 and name.isprintable()
            and name == name.strip() and name.casefold() not in reserved)


def _check_preset(name, snapshot, floating, reserved):
    validate = valid_float_snapshot if floating else valid_snapshot
    if not valid_name(name, reserved=reserved) or not validate(snapshot):
        raise ValueError("Invalid workspace")


def encode_preset(name, snapshot, *, floating=False, reserved=()) -> bytes:
    _check_preset(name, snapshot, floating, reserved)
    data = {"format": _FLOAT_FORMAT if floating else _FORMAT, "version": 1,
            "name": name, "snapshot": snapshot}
    return json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")


def decode_preset(raw: bytes, *, floating=False, reserved=()) -> tuple[str, dict]:
    if len(raw) > MAX_BYTES:
        raise ValueError("Workspace too large")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except RecursionError as exc:
        raise ValueError("Workspace too deep") from exc
    if not (isinstance(data, dict) and data.keys() == {"format", "version", "name", "snapshot"}
            and data["format"] == (_FLOAT_FORMAT if floating else _FORMAT)
            and type(data["version"]) is int and data["version"] == 1):
        raise ValueError("Invalid workspace file")
    _check_preset(data["name"], data["snapshot"], floating, reserved)
    return data["name"], data["snapshot"]
