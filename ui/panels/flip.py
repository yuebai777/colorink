"""Face groups are visibility masks, not destructive edits to dock arrangements."""
from copy import deepcopy
from dataclasses import replace
from itertools import zip_longest

from core.config import normalize_hotkey
from ui.panels import registry

# Compatibility names for windows, settings and saved presets.
WHEEL = registry.PICKER
LAB = registry.LAB_FLOAT_ID
PICKERS = {key: pid for pid, key in registry.PICKER_KEYS.items()}
MODULES = registry.face_ids()
FLOAT_MODULES = registry.face_ids(floating=True)
SIDES = ('front', 'back')
KEY = 'workspaceFlips'
FLOATS = 'floatingWorkspaces'


def valid_hotkey(value):
    return isinstance(value, str) and len(value) <= 128 and value.isprintable()


def group_hotkey(group):
    return normalize_hotkey(group.get('hotkey')).strip()


def set_hotkey(group, value):
    if key := normalize_hotkey(value).strip():
        group['hotkey'] = key
    else:
        group.pop('hotkey', None)


def clean_group_options(groups):
    """Omit defaults on a detached copy without changing group or member order."""
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            if valid_hotkey(group.get('hotkey')):
                set_hotkey(group, group['hotkey'])
            if group.get('showButton') is True:
                del group['showButton']


def face_identity(group):
    # Unlike group names, members are unique within their window.
    return frozenset(group['front']), frozenset(group['back'])


def button_available(group, disabled=()):
    """A persistent switch needs something to show on both faces."""
    return group.get('showButton', True) and all(
        any(pid not in disabled for pid in group[side]) for side in SIDES)


def hotkey_target(group):
    """A native grip drag can reorder both groups and members without a rebind."""
    key = group_hotkey(group)
    if key and (group['front'] or group['back']):
        return key, *face_identity(group)
    return None


def valid_groups(value, floating=False):
    modules = registry.all_face_ids(floating=floating)
    if not isinstance(value, list) or len(value) > len(modules):
        return False
    seen = set()
    for group in value:
        if (not isinstance(group, dict)
                or group.keys() - {'hotkey', 'showButton'} != {'name', 'front', 'back', 'flipped'}
                or type(group.get('showButton', True)) is not bool
                or not valid_hotkey(group.get('hotkey', ''))):
            return False
        name = group['name']
        if (not isinstance(name, str) or not name.strip() or not name.isprintable()
                or len(name) > 24 or type(group['flipped']) is not bool):
            return False
        for side in SIDES:
            if not isinstance(group[side], list):
                return False
            for pid in group[side]:
                if not isinstance(pid, str) or pid not in modules or pid in seen:
                    return False
                seen.add(pid)
    # A legacy shared slot cannot coexist with individual assignments.
    return WHEEL not in seen or (seen.isdisjoint(registry.WHEEL_PANELS) and registry.OKLAB_FLOAT_ID not in seen)


def members(source):
    return {pid for g in source for side in SIDES for pid in g[side]}


def member_for(source, pid, *, floating=False):
    """A shared picker in old workspaces follows the active wheel or lab tab."""
    if not floating and any(WHEEL in g[s] for g in source for s in SIDES):
        if registry.is_lab_panel(pid):
            return LAB
        return registry.face_id(pid)
    return pid


def prune_unknown_color_groups(value, *, floating=False):
    """Drop unregistered dynamic ``color_group.*`` ids if the remainder is valid."""
    if not isinstance(value, list):
        return []
    cleaned = deepcopy(value)
    stale = set()
    for group in cleaned:
        if not isinstance(group, dict):
            return []
        for side in SIDES:
            items = group.get(side)
            if not isinstance(items, list) or not all(isinstance(p, str) for p in items):
                return []
            for pid in items:
                if registry.is_color_group_panel(pid) and not registry.is_color_group_registered(pid):
                    stale.add(pid)
    if not stale:
        return []
    for pid in stale:
        cleaned = remove_module(cleaned, pid, floating=floating)
    return cleaned if valid_groups(cleaned, floating=floating) else []


def groups(cfg, floating=False):
    raw = cfg.get(KEY) if isinstance(cfg, dict) else None
    if not raw:
        return []
    if valid_groups(raw, floating):
        return raw
    return prune_unknown_color_groups(raw, floating=floating)


def hidden(cfg, floating=False):
    return {pid for g in groups(cfg, floating) for pid in g['front' if g['flipped'] else 'back']}


def revealed(source, pid):
    """Return a changed copy only if an assigned page needs a face switch."""
    for i, group in enumerate(source):
        if pid in group['front' if group['flipped'] else 'back']:
            result = deepcopy(source)
            result[i]['flipped'] = not group['flipped']
            return result
    return source


def suppressed(cfg, ids, *, local_groups=None):
    """Resolve the visibility mask for docked panels and floating pages.

    No local groups (None) means a normal tear-off following the main faces.
    An independently configured window, even one with zero groups, has its
    own faces. Only the explicit global hide option overrides that choice.
    """
    local = local_groups is not None
    source = local_groups if local else groups(cfg)
    mask = hidden({KEY: source}, floating=local)
    shared = cfg.get('hideWheelAffectsFloating', False)
    disabled = set()
    if shared and not cfg.get('showColorWheel', True):
        disabled.update(registry.WHEEL_PANELS)
    if shared and not cfg.get('showLabVisualizer', True):
        disabled.update(registry.LAB_PANELS)
    return {p for p in ids if p in disabled or (mask and member_for(source, p, floating=local) in mask)}


def picker_masked(cfg, key):
    """A hidden page must not silently activate an unrelated candidate tab."""
    if key == 'showColorWheel':
        pid = registry.wheel_panel_id(cfg.get('colorSpaceModule', 'hsv'))
    elif key == 'showLabVisualizer':
        pid = registry.lab_panel_id(cfg.get('visualizerMode'))
    else:
        return False
    return member_for(groups(cfg), pid) in hidden(cfg)


def expand_picker(source, wheels, plane, *, docked_planes=(), lab_tabs=None):
    """Project a legacy shared slot onto the board, without migrating on read."""
    if WHEEL not in members(source):
        return source
    result = deepcopy(source)
    if lab_tabs is None:
        planes = [plane] + [
            pid for pid in registry.LAB_PANELS if pid in docked_planes and pid != plane]
    else:
        planes = []
        for item in lab_tabs:
            pid = item if registry.is_lab_panel(item) else registry.lab_panel_id(item)
            if pid not in planes:
                planes.append(pid)
        for pid in registry.LAB_PANELS:
            if pid in docked_planes and pid not in planes:
                planes.append(pid)
    replacements = {WHEEL: wheels, LAB: planes}
    for g in result:
        for side in SIDES:
            g[side] = [p for pid in g[side] for p in replacements.get(pid, (pid,))]
    return result


def switch_tabs(previous, source, selected, saved):
    """Keep only hidden selections, keyed by face members within one window.

    A face can span several independent tab strips. Capture their actual pages
    before masking them, including the first preview of an implicit group.
    """
    old = {face_identity(g): g['flipped'] for g in previous}
    hidden_tabs = {}
    restore = set()
    for group in source:
        identity = face_identity(group)
        shown, masked = identity[::-1] if group['flipped'] else identity
        if old.get(identity) == group['flipped']:
            hidden_tabs[masked] = saved.get(masked, frozenset())
        else:
            hidden_tabs[masked] = masked.intersection(selected)
            if identity in old:
                restore.update(saved.get(shown, ()))
    return hidden_tabs, restore


def picker_target(previous, source, candidates, current, preferred=None, *, restore=()):
    """Choose only a page of the affected face, never an arbitrary tab.

    Docks are independently masked; only main-stack candidates compete here.
    Renaming, reordering or flipping an unrelated group must not steal focus.
    """
    # Moving the last row can also reveal its former peer. The requested
    # visible page wins even when its group sorts after the source.
    if preferred in candidates and any(
            preferred in g['back' if g['flipped'] else 'front'] for g in source):
        return preferred
    was_hidden = hidden({KEY: previous})
    for group in source:
        active, inactive = ('back', 'front') if group['flipped'] else SIDES
        pages = [p for p in group[active] if p in candidates]
        revealed = [p for p in pages if p in was_hidden]
        if revealed:
            return next((p for p in revealed if p in restore), revealed[0])
        if current not in was_hidden and current in group[inactive] and pages:
            return pages[0]
    return None


def picker_pair(cfg, *, active=None):
    """Route the mode button to the current wheel ↔ plane pair, if any."""
    if not all(cfg.get(key, True) for key in PICKERS):
        return None
    source = groups(cfg)
    if active is not None:
        active = member_for(source, active)
    for index, group in enumerate(source):
        if active is not None and active not in group['back' if group['flipped'] else 'front']:
            continue
        for wheels, planes in (SIDES, SIDES[::-1]):
            if (any(p == WHEEL or registry.is_wheel_panel(p) for p in group[wheels])
                    and any(map(registry.is_lab_panel, group[planes]))):
                return index
    return None


def picker_can_replace_masked(cfg, *, on_lab):
    """Only an explicitly paired pane may fill a slot hidden by a flip.

    Otherwise a wheel → sliders group would also open an unrelated LAB
    canvas just because the user's normal main picker offers both views.
    When a grouped LAB pane flips away, however, an ungrouped main wheel
    still owns its enabled tabs and must remain reachable on the stack.
    """
    source = groups(cfg)
    if not source or not all(cfg.get(key, True) for key in PICKERS):
        return True
    wheel = member_for(source, registry.wheel_panel_id(cfg.get('colorSpaceModule', 'hsv')))
    plane = member_for(source, registry.lab_panel_id(cfg.get('visualizerMode')))
    current, other = (plane, wheel) if on_lab else (wheel, plane)
    for group in source:
        shown, masked = ('back', 'front') if group['flipped'] else SIDES
        if current in group[masked]:
            if other in group[shown]:
                return True
            return bool(on_lab and other not in members(source))
    return True


def pinned_member(pid, *, floating=False):
    return not floating and (pid == WHEEL or registry.is_lab_panel(pid) or registry.is_wheel_panel(pid))


def pinned(group, floating=False):
    return any(pinned_member(pid, floating=floating) for side in SIDES for pid in group[side])


def normalize(source, floating=False):
    result = deepcopy(source)
    clean_group_options(result)
    if not floating:
        result.sort(key=lambda g: not pinned(g))
        for g in result:
            for side in SIDES:
                g[side].sort(key=lambda pid: not pinned_member(pid))
    return result


def move_group(source, index, position, floating=False):
    result = deepcopy(source)
    if not 0 <= index < len(result) or pinned(result[index], floating=floating):
        return result
    group = result.pop(index)
    result.insert(max(0, position - int(index < position)), group)
    return normalize(result, floating)


def assign(source, index, side, pid, position=None, floating=False):
    """Insertion slots are measured before removing the source row."""
    result = deepcopy(source)
    if index is not None and (not 0 <= index < len(result) or side not in SIDES):
        return result
    # Both groups can change pinned rank. Finish the move on the original
    # groups before normalizing, without using their (possibly equal) names.
    target = result[index] if index is not None else None
    for group in result:
        for face, other in (SIDES, SIDES[::-1]):
            members = group[face]
            if pid not in members:
                continue
            if group is target and face == side:
                if position is None:
                    return result
                position -= int(members.index(pid) < position)
            members.remove(pid)
            # A one-sided source loses its switch button. Show its remaining
            # face, without changing an empty group or a same-group edit.
            if group is not target and not members and group[other]:
                group['flipped'] = other == 'back'
    if target is not None:
        members = target[side]
        members.insert(len(members) if position is None else max(0, position), pid)
    return normalize(result, floating)


def remove_module(source, pid, *, floating=False):
    """Do not strand a group on an empty face after removing its active peer."""
    result = deepcopy(source)
    for group in result:
        active, inactive = ('back', 'front') if group['flipped'] else SIDES
        removed_active = pid in group[active]
        for side in SIDES:
            if pid in group[side]:
                group[side].remove(pid)
        if removed_active and not group[active] and group[inactive]:
            group['flipped'] = not group['flipped']
    return normalize(result, floating=floating)


def arrange(node, source, exclude=()):
    """Keep face groups contiguous within each column or tab page.

    Interleave the two faces by row so flipping only changes visibility,
    without moving panels between hosts or rebuilding splitters.
    """
    from ui.panels import tree
    if node is None or not source:
        return node
    candidates = set(node.panels()).difference(exclude)
    groups = [tuple(p for row in zip_longest(g['front'], g['back'])
                    for p in row if p in candidates) for g in source]
    members = {p for group in groups for p in group}
    if len(members) < 2:
        return node

    def order(items):
        # Only the first local member reserves a slot for the entire group.
        # Fill those slots in board order, preserving drops between groups.
        anchors = set()
        blocks = []
        for group in groups:
            block = tuple(p for p in group if p in items)
            if block:
                anchors.add(min(block, key=items.index))
                blocks.append(block)
        ordered = iter(blocks)
        result = []
        for p in items:
            if p in anchors:
                result.extend(next(ordered))
            elif p not in members:
                result.append(p)
        return tuple(result)

    def visit(part):
        if isinstance(part, tree.Tabs):
            pages = tuple(order(page) for page in part.pages)
            return tree.Tabs((), part.current, pages) if pages != part.pages else part
        if not isinstance(part, tree.Split):
            return part
        children = tuple(visit(child) for child in part.children)
        if part.orientation == tree.VERTICAL:
            leaves = (child.panel for child in children if isinstance(child, tree.Leaf))
            ordered = iter(order(tuple(leaves)))
            children = tuple(tree.Leaf(next(ordered)) if isinstance(child, tree.Leaf) else child
                             for child in children)
        return replace(part, children=children) if part.children != children else part
    return visit(node)


def follow_order(source, ids, floating=False):
    """Reflect native grip moves in the board, retaining off-screen rows."""
    positions = {pid: i for i, pid in enumerate(ids)}
    result = deepcopy(source)
    def reorder(items, key):
        slots = [i for i, item in enumerate(items) if key(item) is not None]
        ranked = sorted((items[i] for i in slots), key=key)
        for i, item in zip(slots, ranked):
            items[i] = item
    def rank(group):
        side = 'back' if group['flipped'] else 'front'
        return min((positions[p] for p in group[side] if p in positions), default=None)
    for group in result:
        reorder(group['back' if group['flipped'] else 'front'], positions.get)
    reorder(result, rank)
    return normalize(result, floating)
