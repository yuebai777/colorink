"""Drag-to-rearrange: where a drop lands, and the tree it produces.

Pure data, like the rest of `ui/panels`. Two questions are decided here and
nowhere else:

* which *zone* of a panel the cursor is over — the four borders mean "split
  here", the middle means "stack behind tabs";
* what the dock tree looks like after the drop.

Both are answerable without a widget, so the host only has to feed in a
position and re-mount the result. That keeps the surgery exhaustively
testable, and keeps the arrangement a single serialisable value rather than
something that only exists as live QSplitters.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from ui.panels.tree import (
    HORIZONTAL,
    VERTICAL,
    Leaf,
    Node,
    Split,
    Tabs,
    compact_split,
    compact_tabs,
    split_sizes,
)

LEFT = "left"
RIGHT = "right"
TOP = "top"
BOTTOM = "bottom"
CENTER = "center"
ZONES = (LEFT, RIGHT, TOP, BOTTOM, CENTER)

#: Drop zone used only when the cursor is over a page's tab header: the
#: dragged panel merges into that page instead of making a new one.
MERGE_PAGE = "merge_page"

#: Outer top edge of MainWindow when side columns exist and window_top_host is
#: hidden: places into the full-width top band above all columns.
WINDOW_TOP = "window_top"

#: Outer bottom edge of MainWindow when side columns exist and panel_host is
#: hidden: places into the full-width primary bottom band (panel_host).
WINDOW_BOTTOM = "window_bottom"

#: How much of a panel counts as its border band, per side.
EDGE_FRACTION = 0.25

_ORIENTATION_OF = {
    LEFT: HORIZONTAL, RIGHT: HORIZONTAL,
    TOP: VERTICAL, BOTTOM: VERTICAL,
}
_BEFORE = (LEFT, TOP)


# ── where the cursor is ──────────────────────────────────────────────────

def zone_at(width, height, x, y, edge: float = EDGE_FRACTION,
            allow_center: bool = False):
    """Drop zone for a point inside a *width* x *height* panel, or None.

    Four sides, and that is the whole vocabulary: wherever you let go, the
    panel goes above / below / left / right of the one under the cursor.
    Every point belongs to its nearest side, so there is no dead middle to
    aim around and nothing to learn.

    *allow_center* turns the middle into a "stack behind tabs" target — the
    tree can express it and the surgery supports it, but it is off by
    default: a drop that silently swallows one panel into another is not
    what someone dragging a block up two rows meant to do.

    Ties (a perfect corner) resolve left, right, top, bottom.
    """
    if width <= 0 or height <= 0:
        return None
    if not (0 <= x < width and 0 <= y < height):
        return None
    bands = (
        (x / width, LEFT),
        ((width - x) / width, RIGHT),
        (y / height, TOP),
        ((height - y) / height, BOTTOM),
    )
    closest, zone = min(bands, key=lambda band: band[0])
    if allow_center and closest >= edge:
        return CENTER
    return zone


def drop_rect(width, height, zone):
    """The rectangle to highlight for *zone*, as (x, y, w, h).

    Half the panel for a border zone — that is the room the dropped panel
    would take — and the whole panel for the tab zone.
    """
    half_w = width // 2
    half_h = height // 2
    if zone == LEFT:
        return (0, 0, half_w, height)
    if zone == RIGHT:
        return (width - half_w, 0, half_w, height)
    if zone == TOP:
        return (0, 0, width, half_h)
    if zone == BOTTOM:
        return (0, height - half_h, width, half_h)
    return (0, 0, width, height)


# ── taking a panel out ───────────────────────────────────────────────────

def _map_blocks(node: Node | None, edit: Callable[[Leaf | Tabs], Node | None]) -> Node | None:
    """Apply an edit at each leaf/tab strip, retaining the original split slots."""
    if node is None:
        return None
    if not isinstance(node, Split):
        return edit(node)
    children = tuple(_map_blocks(child, edit) for child in node.children)
    if children and children == node.children:
        return node
    return compact_split(node.orientation, children, node.sizes, node.resizable,
                         node.spacing, node.margins)


def remove_panels(node: Node | None, panel_ids: Iterable[str]) -> Node | None:
    """Prune in one pass, keeping the first placement of each remaining id.

    Empty trees become None. Unchanged branches keep their layout (including
    intentionally single-child columns); shortened branches collapse.
    """
    seen = set(panel_ids)

    def keep(pid):
        if pid in seen:
            return False
        seen.add(pid)
        return True

    def prune(block):
        if isinstance(block, Leaf):
            return block if keep(block.panel) else None
        pages = tuple(tuple(pid for pid in page if keep(pid)) for page in block.pages)
        if pages and all(pages) and pages == block.pages and 0 <= block.current < len(pages):
            return block
        return compact_tabs(pages, block.current)

    return _map_blocks(node, prune)


def remove_panel(node, panel_id):
    """*node* without *panel_id*, or None when nothing would be left."""
    return remove_panels(node, (panel_id,))


# ── putting a panel back ─────────────────────────────────────────────────

def node_for_panels(panel_ids: Iterable[str], *, vertical: bool = True,
                    as_page: bool = False) -> Node | None:
    """One leaf or an ordered group, optionally kept together on one tab page."""
    ids = tuple(dict.fromkeys(panel_ids))
    if not ids:
        return None
    if len(ids) == 1:
        return Leaf(ids[0])
    if as_page:
        return Tabs(pages=(ids,))
    return Split(VERTICAL if vertical else HORIZONTAL, tuple(Leaf(pid) for pid in ids))


def insert_subtree(existing: Node | None, subtree: Node | None, *,
                   prepend: bool = True, as_tabs: bool = False) -> Node | None:
    """Join two layouts without displacing panels already in *existing*.

    A picker tab drop keeps old pages (a split counts as one composite page)
    and appends a page per new panel. An edge drop keeps both subtrees intact.
    """
    existing = remove_panels(existing, ())
    subtree = remove_panels(subtree, existing.panels() if existing else ())
    if not existing or not subtree:
        return existing or subtree
    if as_tabs:
        pages = existing.pages if isinstance(existing, Tabs) else (existing.panels(),)
        pages += tuple((pid,) for pid in subtree.panels())
        return Tabs((), len(pages) - 1, pages)
    return Split(VERTICAL, (subtree, existing) if prepend else (existing, subtree))


def replace_panels(node: Node | None, panel_ids: Iterable[str],
                   subtree: Node | None) -> Node | None:
    """Replace a set of slots at the first one's position, or append if absent.

    Pages can only contain ids. Keep the other members of a mixed tab strip
    above the replacement rather than flattening it into their pages.
    """
    slots = set(panel_ids)
    node = remove_panels(node, ())
    placed = node.panels() if node else ()
    anchor = next((pid for pid in placed if pid in slots), None)
    if anchor is None:
        return insert_subtree(node, subtree, prepend=False)
    subtree = remove_panels(subtree, set(placed) - slots)

    def replace(block):
        remaining = remove_panels(block, slots)
        if anchor in block.panels():
            return insert_subtree(remaining, subtree, prepend=False)
        return remaining

    return _map_blocks(node, replace)


def insert_panel(node, panel_id: str, target: str, zone: str):
    """Place *panel_id* next to (or behind) *target*.

    A drop along the parent's own axis just becomes another sibling — that
    is the plain reorder, and it must not turn a content-sized column into a
    draggable splitter. A drop across the axis wraps the target in a new
    split, which the user did ask for by dragging sideways.
    """
    if node is None or panel_id in node.panels():
        return node
    return move_panel(node, panel_id, target, zone)


def _insert(node, panel_id: str, target: str, zone: str, *, stack_column: bool):
    if isinstance(node, Leaf):
        return _wrap(node, panel_id, zone) if node.panel == target else node
    if isinstance(node, Tabs):
        return _insert_into_tabs(node, panel_id, target, zone)
    if not isinstance(node, Split):
        return node
    if (stack_column and zone == CENTER and not node.resizable and node.orientation == VERTICAL
            and all(isinstance(child, Leaf) for child in node.children)):
        return Tabs((), 1, (node.panels(), (panel_id,)))
    if _ORIENTATION_OF.get(zone) == node.orientation:
        for index, child in enumerate(node.children):
            if isinstance(child, Leaf) and child.panel == target:
                return _insert_sibling(node, index, panel_id, zone)
    children = tuple(_insert(child, panel_id, target, zone, stack_column=stack_column)
                     if target in child.panels() else child
                     for child in node.children)
    return Split(node.orientation, children, node.sizes, node.resizable,
                 node.spacing, node.margins)


def _wrap(leaf: Leaf, panel_id: str, zone: str):
    """Replace a leaf with the two-panel node the drop asked for."""
    if zone == CENTER:
        return Tabs((), 1, ((leaf.panel,), (panel_id,)))
    order = ((Leaf(panel_id), leaf) if zone in _BEFORE
             else (leaf, Leaf(panel_id)))
    orientation = _ORIENTATION_OF[zone]
    resizable = (orientation == HORIZONTAL)
    return Split(orientation, order, (0.5, 0.5) if resizable else (), resizable)


def _insert_sibling(node: Split, index: int, panel_id: str, zone: str):
    at = index if zone in _BEFORE else index + 1
    children = list(node.children)
    children.insert(at, Leaf(panel_id))
    shares = list(split_sizes(node.children, node.sizes, normalize=True))
    if shares:
        # Only the target gives up half its share to the newcomer.
        shares[index] /= 2.0
        shares.insert(at, shares[index])
    return Split(node.orientation, tuple(children), tuple(shares), node.resizable,
                 node.spacing, node.margins)


def _insert_into_tabs(node: Tabs, panel_id: str, target: str, zone: str):
    """Drop onto a tabbed panel: a new page, or a neighbour inside one.

    A tab page is a flat column of ids, so it cannot hold a side-by-side
    split — a left/right drop inside a page lands in that column.
    """
    pages = [list(page) for page in node.pages]
    for index, page in enumerate(pages):
        if target not in page:
            continue
        if zone == CENTER:
            pages.insert(index + 1, [panel_id])
            current = index + 1
        else:
            at = page.index(target)
            page.insert(at if zone in _BEFORE else at + 1, panel_id)
            current = index
        return Tabs((), current, tuple(tuple(page) for page in pages))
    return node


# ── whole page / page-merging surgery --------------------------------------

def reorder_tab_page(node: Tabs, from_index: int, to_index: int):
    """*node* with the page at *from_index* moved to *to_index*.

    The current page follows the page it pointed at: a tab the user drags
    keeps being the selected tab. Anything that is not a Tabs (or an
    out-of-range / no-op move) comes back unchanged.
    """
    if not isinstance(node, Tabs):
        return node
    pages = list(node.pages)
    if not pages or not (0 <= from_index < len(pages)
                         and 0 <= to_index < len(pages)
                         and from_index != to_index):
        return node
    page = pages.pop(from_index)
    pages.insert(to_index, page)
    current = node.current
    if current == from_index:
        current = to_index
    elif from_index < current <= to_index:
        current -= 1
    elif to_index <= current < from_index:
        current += 1
    current = max(0, min(current, len(pages) - 1))
    return Tabs((), current, tuple(pages))


def reorder_visible_pages(strip: Tabs, visible, moves, *, selected: int | None = None) -> Tabs:
    """Replay a drag in visual coordinates; skipped pages keep their slots.

    Qt knows the final selected index after a live drag. Without that hint,
    follow the original active page through each crossing instead.
    """
    visible = tuple(visible)
    slots = [i for i, page in enumerate(strip.pages) if page in visible]
    if not slots or tuple(strip.pages[i] for i in slots) != visible:
        return strip
    current = slots.index(strip.current) if strip.current in slots else 0
    ordered = Tabs(pages=visible, current=current)
    for start, end in moves:
        ordered = reorder_tab_page(ordered, start, end)
    if ordered.pages == visible:
        return strip
    if selected is None or not 0 <= selected < len(slots):
        selected = ordered.current
    pages = list(strip.pages)
    for slot, page in zip(slots, ordered.pages):
        pages[slot] = page
    return Tabs((), slots[selected], tuple(pages))


def _merge_into_page(node: Node, ids: tuple[str, ...], target: str, *,
                     select_target: bool) -> Node:
    """Move a group atomically, before a source page can collapse the target."""
    moved = set(ids)

    def merge(block):
        if target not in block.panels():
            return remove_panels(block, moved)
        if isinstance(block, Leaf):
            # A stale tab header may now point at a standalone panel.
            return insert_subtree(block, node_for_panels(ids), as_tabs=True)
        pages = [tuple(pid for pid in page if pid not in moved) for page in block.pages]
        dst = next(i for i, page in enumerate(pages) if target in page)
        at = pages[dst].index(target) + 1
        pages[dst] = pages[dst][:at] + ids + pages[dst][at:]
        current = block.current
        if select_target or moved.intersection(block.pages[current]):
            current = dst
        return compact_tabs(pages, current)

    return _map_blocks(node, merge)


def merge_panel_into_page(node: Node, panel_id: str, target: str):
    """Reorder a placed panel into the target page, following the active panel.

    The legacy Tabs API rejects unknown sources; other roots historically
    accepted them as center drops. Use drop_panels for external page merges.
    """
    if node is None or panel_id == target:
        return node
    placed = node.panels()
    if target not in placed:
        return node
    if panel_id not in placed:
        return node if isinstance(node, Tabs) else insert_panel(node, panel_id, target, CENTER)
    return _merge_into_page(remove_panels(node, ()), (panel_id,), target, select_target=False)


def normalize_tabs_in_split(node: Node) -> Node:
    """Fold loose leaves into a single tab strip only when nothing else is lost."""
    if not isinstance(node, Split) or node.orientation != VERTICAL or node.resizable:
        return node
    strips = [child for child in node.children if isinstance(child, Tabs)]
    leaves = [child.panel for child in node.children if isinstance(child, Leaf)]
    if len(strips) != 1 or not leaves or len(leaves) + 1 != len(node.children):
        return node
    tabs = strips[0]
    if not tabs.pages:
        return node
    pages = list(tabs.pages)
    current = max(0, min(tabs.current, len(pages) - 1))
    known = set(tabs.panels())
    pages[current] += tuple(pid for pid in dict.fromkeys(leaves) if pid not in known)
    return Tabs((), current, tuple(pages))


# ── the whole move ───────────────────────────────────────────────────────

def move_panel(node, source: str, target: str, zone: str, *, stack_column: bool = True):
    """*node* with *source* moved next to *target*, or *node* unchanged.

    The source may be external. A self drop, unknown zone or missing target
    leaves the arrangement exactly as it was.
    """
    if node is None or source == target or zone not in ZONES or target not in node.panels():
        return node
    return _insert(remove_panel(node, source), source, target, zone, stack_column=stack_column)


def drop_panels(existing: Node | None, panel_ids: Iterable[str],
                target: str | None = None, zone: str | None = None, *,
                prepend: bool = True, as_tabs: bool = False, stack_column: bool = True) -> Node | None:
    """Apply a drag payload without consulting any host or ownership state.

    Set stack_column=False for a panel-sized preview so its neighbours stay visible.
    Page headers accept whole groups in order, even from outside the tree.
    Other group drops use the picker rule:
    above/before or below/after the old layout, or appended as new tabs.
    """
    ids = tuple(dict.fromkeys(panel_ids))
    if not ids:
        return existing
    if target is None or not existing or not existing.panels():
        return insert_subtree(existing, node_for_panels(ids), prepend=prepend, as_tabs=as_tabs)
    if target not in existing.panels() or target in ids:
        return existing
    if zone == MERGE_PAGE:
        return _merge_into_page(remove_panels(existing, ()), ids, target, select_target=True)
    if zone not in ZONES:
        return existing
    if len(ids) == 1:
        return move_panel(existing, ids[0], target, zone, stack_column=stack_column)
    return insert_subtree(remove_panels(existing, ids), node_for_panels(ids),
                          prepend=zone in _BEFORE, as_tabs=as_tabs or zone == CENTER)


# ── reconciling a saved tree with what must be shown ─────────────────────

def append_panel(node: Node | None, panel_id: str, *,
                 as_new_tab: bool = False) -> Node:
    """*node* with *panel_id* added at the end, never displacing a panel.

    Adding to a column keeps it a content-sized column (a plain sibling),
    adding to a horizontal or resizable split follows the last child so the
    existing shares stay meaningful, and a tab strip gains either a panel at
    the bottom of its last page or a whole new page.
    """
    if node is None or not node.panels():
        return Leaf(panel_id)
    if panel_id in node.panels():
        return node
    if isinstance(node, Leaf):
        return Split(VERTICAL, (node, Leaf(panel_id)), (), False)
    if isinstance(node, Tabs):
        if as_new_tab:
            return Tabs((), node.current, node.pages + ((panel_id,),))
        pages = node.pages[:-1] + (node.pages[-1] + (panel_id,),)
        return Tabs((), node.current, pages)
    if isinstance(node, Split):
        if node.orientation == VERTICAL and not node.resizable:
            return Split(VERTICAL, node.children + (Leaf(panel_id),), (),
                         False, node.spacing, node.margins)
        updated_last = append_panel(node.children[-1], panel_id,
                                    as_new_tab=as_new_tab)
        return Split(node.orientation, node.children[:-1] + (updated_last,),
                     node.sizes, node.resizable, node.spacing, node.margins)
    return node


def reconcile_panel_tree(saved: Node, required_panels, *, dock_panels=(),
                         as_new_tab: bool = False) -> Node:
    """*saved* reconciled with the panels the current view needs.

    Panels owned by ``pickerDocks`` leave the dock tree; required panels it
    does not hold are appended; everything else in *saved* — including
    panels the user has disabled but whose place is worth remembering — is
    left exactly where it was.
    """
    dock_set = set(dock_panels)
    node = remove_panels(saved, dock_set)
    present = set(node.panels()) if node is not None else set()
    for panel_id in required_panels:
        if panel_id in dock_set or panel_id in present:
            continue
        node = append_panel(node, panel_id, as_new_tab=as_new_tab)
        present.add(panel_id)
    if node is None:
        return Split(VERTICAL, ())
    return node
