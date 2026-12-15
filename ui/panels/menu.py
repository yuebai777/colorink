"""What a right-click on a panel's grip offers.

Pure data: the window builds a QMenu out of it and runs whatever came back.
Keeping the list here means the same set of actions can be offered from a
menu, a shortcut or a test without three copies drifting apart.

The point of this menu is reach for per-panel actions right where the user is
looking (floating/docking or hiding that panel). Resetting edits belongs inside
the workspace editor, not the panel context menu.
"""

from __future__ import annotations

from ui.panels import registry

FLOAT = "float"
DOCK = "dock"
HIDE = "hide"

_LABELS = {
    FLOAT: "浮出为独立窗口",
    DOCK: "收回窗口",
    HIDE: "隐藏这一组",
}


def visibility_key(panel_id: str) -> str | None:
    """The config switch that shows/hides this panel, if it has one."""
    group = registry.group_of(panel_id)
    return f"showSliders{group}" if group else None


def panel_menu_actions(panel_id: str, floating: bool) -> tuple:
    """The (action, label) pairs to offer for *panel_id*."""
    actions = [DOCK if floating else FLOAT]
    if visibility_key(panel_id):
        actions.append(HIDE)
    return tuple((action, _LABELS[action]) for action in actions)
