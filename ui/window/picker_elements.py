"""Resolve the primary slot without projecting a wheel's options onto LAB or tools."""
from core.color_modules import PICKER_OPTIONS, bar_elements, picker_config
from ui.panels import flip, registry, wheel_elements


def lab_config(cfg):
    return picker_config(cfg, registry.lab_panel_id(cfg.get('visualizerMode', 'lab')))


def primary_config(owner):
    cfg = getattr(owner, 'cfg', None)
    if not isinstance(cfg, dict):
        return {}
    if not cfg.get(PICKER_OPTIONS):
        return cfg
    stack = getattr(owner, 'stack', None)
    if stack is not None and stack.currentIndex() == 1:
        return lab_config(cfg)
    key = getattr(owner, '_current_module', cfg.get('colorSpaceModule', 'hsv'))
    return picker_config(cfg, registry.wheel_panel_id(key))


def primary_elements(owner):
    cfg = getattr(owner, 'cfg', None) or {}
    stack = getattr(owner, 'stack', None)
    if stack is not None and stack.currentIndex() == 1:
        cfg = lab_config(cfg)
        return {key: bool(cfg.get(key, True)) for key in wheel_elements.KEYS}
    key = getattr(owner, '_current_module', cfg.get('colorSpaceModule', 'hsv'))
    return wheel_elements.resolve(cfg, registry.wheel_panel_id(key))


def docked_planes(owner):
    """Consult actual slots, including those hidden by a face or a tab."""
    hosts = getattr(getattr(owner, 'picker_drop', None), 'all_docked_hosts', None)
    if not hosts:
        return frozenset()
    # This runs on geometry and visibility changes. Don't resolve wheel tabs,
    # slider flags and every library entry just to inspect two dock IDs.
    planes = frozenset(pid for host in hosts() for pid in host.layout_ids() if registry.is_lab_panel(pid))
    if not planes:
        return planes
    from ui.window.placements import off_main_panels
    windows = owner.floating_windows() if hasattr(owner, 'floating_windows') else {}
    return planes.difference(off_main_panels(owner, windows))


def offers_lab_switch(cfg, owner=None):
    """The original main picker has two real panes. Never duplicate a group action."""
    if not all(cfg.get(key, True) for key in ('showColorWheel', 'showLabVisualizer', 'showLabToggleButton')):
        return False
    return (lab_switch_ungrouped(cfg)
            and registry.lab_panel_id(cfg.get('visualizerMode')) not in docked_planes(owner))


def switch_state(owner, cfg, pid):
    """Visibility and availability in the editor follow the card, even on an inactive tab."""
    context = dict(cfg, showLabToggleButton=True)
    if registry.is_lab_panel(pid):
        context['visualizerMode'] = registry.lab_panel_mode(pid)
    elif registry.is_wheel_panel(pid):
        context['colorSpaceModule'] = registry.wheel_panel_key(pid)
    return lab_switch_ungrouped(context), offers_lab_switch(context, owner)


def lab_switch_ungrouped(cfg):
    source = flip.groups(cfg)
    if not source:
        return True
    members = flip.members(source)
    wheel = registry.wheel_panel_id(cfg.get('colorSpaceModule', 'hsv'))
    plane = registry.lab_panel_id(cfg.get('visualizerMode'))
    return all(flip.member_for(source, pid) not in members for pid in (wheel, plane))


def compare_in_use(cfg):
    if bar_elements(cfg)['showColorCompare']:
        return True
    if any(page.get('showColorCompare') for page in cfg.get(PICKER_OPTIONS, {}).values()):
        return True
    return bool(cfg.get('showColorCompare', True)) or any(
        wheel_elements.resolve(cfg, pid)['showColorCompare'] for pid in registry.WHEEL_PANELS)


def docked_wheels(owner):
    pages = getattr(owner, '_iter_docked_wheel_elements', None)
    return pages() if callable(pages) else ()


def decorated_wheels(owner):
    """All wheel overlays outside the primary stack, including hidden tabs."""
    yield from (getattr(owner, '_floating_wheel_pages', None) or {}).values()
    yield from docked_wheels(owner)
