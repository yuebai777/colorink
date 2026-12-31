"""Saving and restoring the panel arrangement.

Kept apart from the tree itself so the data model has no idea where it is
stored, and the config schema can move without touching the model.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from ui.panels import flip, rearrange, registry
from ui.panels import tree as dock

CONFIG_KEY = "panelLayout"
FLOATING_KEY = "floatingPanels"
LAYOUT_VERSION = 1
DOCK_SLOTS = ("window_top", "top", "bottom", "left", "right", "center")
_DOCK_MODULES = frozenset(flip.FLOAT_MODULES)
_PICKER_DOCK_MODULES = _DOCK_MODULES.union(registry.satellites_of(registry.PICKER))
_EMPTY_COLUMN_JSON = dock.Split(dock.VERTICAL, ()).to_json()
# Permit long multi-monitor windows without increasing the old worst-case area.
_MAX_FLOAT_EDGE = 16384
_MAX_FLOAT_AREA = 8192 * 8192
_SPLIT_FIELDS = {"kind", "children", "sizes", "orientation", "spacing", "margins", "resizable"}
_FLOAT_FIELDS = {"rect", "onTop", "userResized", "group", "tree"}


def dump(node, seed: str = "") -> dict:
    """Serialise a tree for the config file.

    *seed* records which derivation the arrangement grew out of — see
    :func:`parse`.
    """
    data = {"version": LAYOUT_VERSION, "root": node.to_json()}
    if seed:
        data["seed"] = seed
    return data


def _dimensions(values, *lengths):
    return (isinstance(values, list) and len(values) in lengths
            and all(type(n) in (int, float) and 0 <= n <= 16384 for n in values))


def _legacy_column_weights(node):
    """Old two_column_tree wrote two equal shares even for one fixed column.

    Children have already been validated. The model collapses the wrapper,
    so the extra share is harmless only for this specific saved shape.
    """
    if (len(node["children"]) != 1 or node["orientation"] != dock.HORIZONTAL
            or node.get("resizable") is not False or node.get("sizes") != [0.5, 0.5]):
        return False
    column = node["children"][0]
    return (column["kind"] == "split" and column["orientation"] == dock.VERTICAL
            and column.get("resizable") is False and column.get("sizes") == []
            and column.get("spacing") == node.get("spacing")
            and column.get("margins") == node.get("margins")
            and all(child["kind"] == "leaf" for child in column["children"]))


def parse_tree(raw, *, floating=False, strict=False, allow_picker=False) -> dock.Node | None:
    """Read an ordinary main or floating tree, without picker-dock satellites."""
    allowed = _DOCK_MODULES
    if allow_picker and not floating:
        allowed = allowed | {registry.PICKER}
    return _parse_tree(raw, allowed, strict)


def _parse_tree(raw, allowed, strict):
    """Check the wire shape *before* the model prunes ids or collapses nodes.

    At startup the model prunes obsolete ids and we keep the first placement
    across all pages and nested splits. Imports must account for every id.
    """
    def valid_id(pid):
        if not isinstance(pid, str):
            return False
        if pid in allowed or registry.is_color_group_registered(pid):
            return True
        if registry.is_color_group_panel(pid):
            return not strict
        return not strict and registry.panel(pid) is None

    def valid(node, depth):
        if not isinstance(node, dict) or depth > 16:
            return False
        kind = node.get("kind")
        if kind == "leaf":
            return node.keys() == {"kind", "panel"} and valid_id(node["panel"])
        if kind == "tabs":
            key = "pages" if "pages" in node else "items"
            pages = node.get(key)
            current = node.get("current", 0)
            if (node.keys() - {"kind", key, "current"} or not isinstance(pages, list)
                    or type(current) is not int or not 0 <= current < len(pages)):
                return False
            if key == "items":
                return all(valid_id(pid) for pid in pages)
            return all(isinstance(page, list) and page and all(valid_id(pid) for pid in page)
                       for page in pages)
        if kind != "split" or node.keys() - _SPLIT_FIELDS:
            return False
        children = node.get("children")
        return (isinstance(children, list) and 1 <= len(children) <= 20
                and node.get("orientation") in (dock.VERTICAL, dock.HORIZONTAL)
                and type(node.get("resizable", True)) is bool
                and _dimensions(node.get("margins", [0] * 4), 4)
                and _dimensions([node.get("spacing", 0)], 1)
                and all(valid(child, depth + 1) for child in children)
                and (_dimensions(node.get("sizes", []), 0, len(children))
                     or _legacy_column_weights(node)))

    if not valid(raw, 0):
        return None
    node = dock.from_json(raw)
    if node is not None:
        ids = node.panels()
        if len(ids) != len(set(ids)):
            return None if strict else rearrange.remove_panels(node, ())
    return node


def _layout_root(data, seed=None):
    """Validate the shared versioned envelope before applying host-specific rules."""
    if not isinstance(data, dict) or data.keys() - {"version", "seed", "root"}:
        return None
    version = data.get("version")
    saved_seed = data.get("seed", "")
    if type(version) is not int or version != LAYOUT_VERSION:
        return None
    if saved_seed not in ("", "tabs", "stack") or (seed is not None and saved_seed != seed):
        return None
    return data.get("root")


def parse_optional(data, seed: str | None = None, *, strict=False) -> dock.Node | None:
    """Read a versioned layout without inventing a default for a missing tree."""
    root = _layout_root(data, seed)
    # Moving the last panel out saved this exact root, never an empty subtree.
    if root == _EMPTY_COLUMN_JSON:
        return dock.Split(dock.VERTICAL, ())
    # Generic store callers also round-trip default_tree(), which contains
    # the picker itself. It is never a placeable module in a workspace.
    return parse_tree(root, strict=strict, allow_picker=not strict)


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


def _without_claimed(node, claimed, strict):
    if not claimed or claimed.isdisjoint(node.panels()):
        return node
    if strict:
        raise ValueError("Duplicate dock placement")
    return rearrange.remove_panels(node, claimed)


def load_picker_docks_from(config, *, strict=False) -> dict[str, dock.Node]:
    """Load bare and versioned slots. Earlier slots win at startup only."""
    docks, _ = _read_docks(config, strict)
    return docks


def dock_claims(config) -> set[str]:
    """Slots unavailable to the main column, including restored LAB windows."""
    return _read_docks(config, False)[1]


def _read_docks(config, strict):
    """Return picker docks and all physical claims that precede the column."""
    if not isinstance(config, dict):
        return {}, set()
    slots = config.get("pickerDocks", {})
    if not isinstance(slots, dict) or (strict and slots.keys() - set(DOCK_SLOTS)):
        if strict:
            raise ValueError("Invalid picker docks")
        slots = {}
    # Wheels and sliders may leave return slots. Only the shared LAB view,
    # never a second physical LAB panel, can coexist with a same-id float.
    # A valid rect is enough to restore a float even if its group is damaged.
    records = config.get(FLOATING_KEY)
    claimed = {pid for pid in registry.LAB_PANELS
               if isinstance(records, dict) and _parse_rect(records.get(pid)) is not None}
    docks = {}
    for slot in DOCK_SLOTS:
        if slot not in slots:
            continue
        entry = slots[slot]
        if not isinstance(entry, dict) or "kind" not in entry:
            entry = _layout_root(entry)
        node = _parse_tree(entry, _PICKER_DOCK_MODULES, strict)
        if node is None:
            if strict:
                raise ValueError("Invalid dock tree")
            continue
        node = _without_claimed(node, claimed, strict)
        if node is not None:
            docks[slot] = node
            claimed.update(node.panels())
    return docks, claimed


def _load_column(config, seed, *, strict=False, fallback=False):
    data = config.get(CONFIG_KEY) if isinstance(config, dict) else None
    node = parse_optional(data, seed, strict=strict)
    if node is None:
        if strict and isinstance(config, dict) and CONFIG_KEY in config:
            raise ValueError("Invalid panel layout")
        if not strict and not fallback:
            return None
    _, claimed = _read_docks(config, strict)
    if node is not None:
        node = _without_claimed(node, claimed, strict)
    if node is None and fallback:
        node = _without_claimed(dock.default_tree(), claimed, strict)
    return node


def load_optional_from(config, seed: str | None = None, *, strict=False) -> dock.Node | None:
    """Read the main column; strict mode rejects invalid or conflicting docks."""
    return _load_column(config, seed, strict=strict)


def load_from(config, seed: str | None = None) -> dock.Node:
    """Read the column or derive a default, respecting explicit picker docks."""
    return _load_column(config, seed, fallback=True)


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
    # Before per-window options, the whole record was just [x, y, w, h].
    if isinstance(value, dict):
        value = value.get("rect")
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(isinstance(item, bool) or not isinstance(item, int)
           for item in value):
        return None
    width, height = value[2:]
    if not (0 < width <= _MAX_FLOAT_EDGE and 0 < height <= _MAX_FLOAT_EDGE):
        return None
    if width * height > _MAX_FLOAT_AREA:
        return None
    if not (-10000 <= value[0] <= 50000 and -10000 <= value[1] <= 50000):
        return None
    return tuple(int(item) for item in value)


def _floating_state(record, strict):
    rect = _parse_rect(record)
    if rect is None:
        return None
    if not isinstance(record, dict):
        return FloatingState(rect)
    on_top = record.get("onTop", True)
    resized = record.get("userResized", False)
    group = record.get("group")
    if strict and (record.keys() - _FLOAT_FIELDS or type(on_top) is not bool
                   or type(resized) is not bool or ("group" in record and not isinstance(group, str))):
        return None
    tree = None
    if "tree" in record:
        tree = parse_tree(record["tree"], floating=True, strict=strict)
        if strict and tree is None:
            return None
    return FloatingState(rect, bool(on_top), tree, group, bool(resized))


def load_floating_from(config, *, strict=False) -> dict[str, FloatingState]:
    """Restore only disjoint windows. Fail the whole import in strict mode.

    Group links determine membership, not arbitrary ids in a window's tree.
    Damaged links fall back to single windows; a damaged tree can still use
    the original group-only format. Neither loses unrelated valid windows.
    """
    data = config.get(FLOATING_KEY, {}) if isinstance(config, dict) else {}
    if not isinstance(data, dict):
        if strict:
            raise ValueError("Invalid floating panels")
        return {}
    floating = {}
    for pid, record in data.items():
        allowed_float = pid in flip.FLOAT_MODULES or registry.is_color_group_registered(pid)
        state = _floating_state(record, strict) if allowed_float else None
        if state is None:
            if strict:
                raise ValueError("Invalid floating panel")
            continue
        floating[pid] = state

    # Resolve all links against the original leaders, independent of file
    # order. A follower cannot be a leader itself (chains and cycles).
    leaders = {pid for pid, state in floating.items() if state.group_id is None}
    windows = {}
    for pid, state in floating.items():
        leader = state.group_id
        if leader is not None and (not isinstance(leader, str) or leader not in leaders):
            if strict:
                raise ValueError("Invalid floating group")
            leader = None
            floating[pid] = replace(state, group_id=None)
        windows.setdefault(leader or pid, set()).add(pid)

    for leader, members in windows.items():
        tree = floating[leader].tree
        if tree is not None and set(tree.panels()) != members:
            if strict:
                raise ValueError("Floating tree does not match its group")
            tree = None
        for pid in members:
            state = floating[pid]
            # Older load/save cycles copied the leader tree onto followers.
            if strict and state.tree is not None and state.tree != tree:
                raise ValueError("Conflicting floating trees")
            if state.tree is not tree:
                floating[pid] = replace(state, tree=tree)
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
        if state.group_id is not None and state.group_id != panel_id:
            entry["group"] = state.group_id
        elif state.tree is not None:
            entry["tree"] = state.tree.to_json()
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
