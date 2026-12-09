"""Saving and restoring the panel arrangement.

Kept apart from the tree itself so the data model has no idea where it is
stored, and the config schema can move without touching the model.
"""

from __future__ import annotations

from dataclasses import dataclass

from ui.panels import registry
from ui.panels import tree as dock

CONFIG_KEY = "panelLayout"
FLOATING_KEY = "floatingPanels"
LAYOUT_VERSION = 1


def dump(node, seed: str = "") -> dict:
    """Serialise a tree for the config file.

    *seed* records which derivation the arrangement grew out of — see
    :func:`parse`.
    """
    data = {"version": LAYOUT_VERSION, "root": node.to_json()}
    if seed:
        data["seed"] = seed
    return data


def parse_optional(data, seed: str | None = None) -> dock.Node | None:
    """Read a saved arrangement, or None when there is no usable one.

    Unlike :func:`parse` this does not invent a default: it tells the caller
    "nothing valid was saved" apart from "a saved layout parsed down to
    nothing", so a caller can decide whether to derive a layout instead of
    having the default forced on it.
    """
    if not isinstance(data, dict):
        return None
    version = data.get("version")
    if version != LAYOUT_VERSION:
        return None
    if seed is not None and data.get("seed", "") != seed:
        return None
    return dock.from_json(data.get("root"))


def parse(data, seed: str | None = None) -> dock.Node:
    """Read a saved arrangement, falling back to the default layout.

    Anything unexpected — a missing key, a future version, a panel this
    build no longer ships — degrades to the default rather than leaving the
    user with an empty window.

    A saved arrangement may only speak for the derivation it came from. Ask
    with *seed* and a record from a different one is refused: otherwise
    ticking "two columns" would silently do nothing, because yesterday's
    single-column record keeps winning over the switch the user just flipped.
    """
    return parse_optional(data, seed) or dock.default_tree()


def load_optional_from(config, seed: str | None = None) -> dock.Node | None:
    """Read the arrangement out of a config mapping, or None if absent."""
    return parse_optional((config or {}).get(CONFIG_KEY), seed)


def load_from(config, seed: str | None = None) -> dock.Node:
    """Read the arrangement out of a config mapping."""
    return parse((config or {}).get(CONFIG_KEY), seed)


def save_into(config, node, seed: str = "") -> None:
    """Write the arrangement into a config mapping (caller persists it)."""
    if config is None:
        return
    config[CONFIG_KEY] = dump(node, seed)


@dataclass(frozen=True, slots=True)
class FloatingState:
    """Where a torn-off panel sits, and whether it stays above everything.

    On top by default: a panel is torn off to keep it in view over the
    drawing app, which is the whole reason this program exists.
    """

    rect: tuple
    on_top: bool = True
    tree: dock.Node | None = None
    group_id: str | None = None
    #: True when the user sized this window by hand. Remembered across
    #: restarts because a hand-sized window must not be closed back down to
    #: its content height on the next launch.
    user_resized: bool = False


def _parse_rect(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(isinstance(item, bool) or not isinstance(item, int)
           for item in value):
        return None
    if value[2] <= 0 or value[3] <= 0:
        return None
    if not (-10000 <= value[0] <= 50000 and -10000 <= value[1] <= 50000):
        return None
    return tuple(int(item) for item in value)


def load_floating_from(config) -> dict:
    """Which panels are torn off, and where their windows sit.

    Kept out of the dock tree on purpose: the tree records where a panel
    *lives*, so a floated panel can dock back where it came from instead of
    landing at the bottom of the column. Anything unreadable is forgotten —
    a bad record must not strand a panel in a window that never opens.
    """
    data = (config or {}).get(FLOATING_KEY)
    if not isinstance(data, dict):
        return {}
    floating = {}
    for panel_id, record in data.items():
        if not isinstance(panel_id, str) or registry.panel(panel_id) is None:
            continue
        on_top = True
        tree = None
        group = None
        user_resized = False
        if isinstance(record, dict):
            on_top = record.get("onTop", True)
            user_resized = bool(record.get("userResized", False))
            tree_data = record.get("tree")
            if tree_data is not None:
                tree = dock.from_json(tree_data)
            group = record.get("group")
            record = record.get("rect")
        rect = _parse_rect(record)
        if rect is None:
            continue
        floating[panel_id] = FloatingState(rect, bool(on_top), tree, group,
                                           user_resized)

    # Reconcile tree for grouped panels if group leader carried the tree
    for panel_id, state in list(floating.items()):
        if state.tree is None and state.group_id and state.group_id in floating:
            leader = floating[state.group_id]
            if leader.tree is not None:
                floating[panel_id] = FloatingState(
                    state.rect, state.on_top, leader.tree, state.group_id,
                    state.user_resized)

    return floating


def save_floating_into(config, floating) -> None:
    """Write the torn-off panels into a config mapping (caller persists)."""
    if config is None:
        return
    if not floating:
        config.pop(FLOATING_KEY, None)
        return
    saved = {}
    for panel_id, state in floating.items():
        entry = {"rect": list(state.rect), "onTop": bool(state.on_top)}
        if getattr(state, "user_resized", False):
            entry["userResized"] = True
        if state.tree is not None:
            entry["tree"] = state.tree.to_json()
        if state.group_id is not None and state.group_id != panel_id:
            entry["group"] = state.group_id
        saved[panel_id] = entry
    config[FLOATING_KEY] = saved


def clear(config) -> None:
    """Forget the saved arrangement (caller persists it).

    Removed, not overwritten with a fresh default: the derivation is the
    fallback, and leaving a record behind would just be one more thing that
    can disagree with the switches.
    """
    if config is not None:
        config.pop(CONFIG_KEY, None)
