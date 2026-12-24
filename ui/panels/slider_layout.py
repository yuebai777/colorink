"""Slider layout rules shared by live hosts and saved workspaces. No Qt widgets."""

from core import config
from core.color_modules import WHEEL_DEFS
from ui.panels import flip, rearrange, registry, tree


def visibility(cfg, module):
    """The current module, visibility switches and face mask all apply."""
    allowed = WHEEL_DEFS.get(module, WHEEL_DEFS["hsv"])["sliders"]
    hidden = flip.hidden(cfg)
    return {
        group: (group in config.TOOL_GROUPS or group in allowed)
        and bool(cfg.get(f"showSliders{group}", config.default_group_visible(group)))
        and registry.panel_id_for_group(group) not in hidden
        for group in config.SLIDER_GROUPS
    }


def column(cfg, groups, visible, available):
    """Stacks keep hidden slots; tabs must not create empty pages for them."""
    tabs = cfg.get("slidersTabs", False)
    ids = [registry.panel_id_for_group(group) for group in groups
           if not tabs or visible.get(group, True)]
    leaves = tuple(tree.Leaf(pid) for pid in dict.fromkeys(ids) if available(pid))
    spacing = int(cfg.get("sliderDiffSpace", 8) * (cfg.get("uiScale", 100) / 100.0))
    stack = tree.Split(tree.VERTICAL, leaves, (), False, spacing)
    if not tabs:
        return stack
    ordered = flip.arrange(stack, flip.groups(cfg))
    return tree.tabbed_tree(ordered.panels(), tab_size=2)


def with_slider_mode(cfg, old, docked):
    """Replace just the slider column when changing layout mode.

    With no independent pickers, leave the saved tree alone so switching back
    can recover the original slider arrangement using its old seed.
    """
    docked = set(docked)
    old = rearrange.remove_panels(old, docked)
    placed = set(old.panels()) if old is not None else set()
    pickers = registry.WHEEL_PANELS.keys() | registry.LAB_PANELS.keys()
    if placed.isdisjoint(pickers):
        return None
    visible = visibility(cfg, cfg.get("colorSpaceModule", "hsv"))
    sliders = column(cfg, config.sorted_slider_groups(cfg), visible, lambda pid: pid not in docked)
    return rearrange.replace_panels(old, placed - pickers, sliders)
