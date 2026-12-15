"""Colour spaces and wheel tab policy shared by the config, layout and UI."""

# ── Color-space module definitions ────────────────────────────────────────
# Each module bundles a default wheel mode + slider subset (user can
# still toggle individual slider groups in settings via the "module
# default + adjustable" policy).
SLIDER_SPACES = ("RGB", "HSV", "VHSV", "HSL", "LAB", "OKLab", "OKLCh")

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

# ── LAB / OKLab visualizer tabs ───────────────────────────────────────────
# Both modes are pages of the primary LAB canvas when enabled in
# ``labVisualizerTabs``; a mode docked independently is masked by ownership.
LAB_MODES = ('lab', 'oklab')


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
