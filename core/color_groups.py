"""Pure data model and operations for named color groups (palettes).

Kept Qt-free so rules, config sanitization and unit tests share one source of
truth. Each group stores:

    {
        "id": "grp_1",
        "name": "角色肤色",
        "colors": [
            {"rgb": [243, 210, 193], "name": "亮面", "s": "oklch", "v": [0.878, 0.044, 52.1]},
            ...
        ],
    }

``name``, ``s`` (source space) and ``v`` (source coordinates) are optional;
``rgb`` is always present as clamped 0..255 integers so older or hand-edited
configs keep working without round-trip crashes.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import uuid

MAX_GROUPS = 32
MAX_COLORS_PER_GROUP = 1152
MAX_GROUP_NAME_LEN = 40
MAX_COLOR_NAME_LEN = 32
MIN_COLS = 3
MAX_COLS = 24
DEFAULT_COLS = 8
MIN_ROWS = 1
MAX_ROWS = 48
DEFAULT_ROWS = 4
DEFAULT_STYLE = "stack"
VALID_STYLES = frozenset({"stack", "dropdown", "tabs"})
DEFAULT_GROUP_PREFIX = "颜色组"
COLOR_GROUPS_FILENAME = "color_groups.json"
COLOR_GROUPS_SCHEMA = 1

_HEX_COLOR_RE = re.compile(r"(?<![0-9a-fA-F#])#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-fA-F])")


def _clamp_byte(value) -> int:
    try:
        return max(0, min(255, int(round(float(value)))))
    except (TypeError, ValueError):
        return 0


def _rgb_key(entry: dict) -> tuple[int, int, int]:
    rgb = entry.get("rgb", (0, 0, 0))
    return (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def _make_group_id(existing_ids: set[str]) -> str:
    idx = 1
    while True:
        candidate = f"grp_{idx}"
        if candidate not in existing_ids:
            return candidate
        idx += 1
        if idx > 9999:
            candidate = f"grp_{uuid.uuid4().hex[:8]}"
            if candidate not in existing_ids:
                return candidate


def _clean_text(raw, max_len: int) -> str:
    if not isinstance(raw, str):
        return ""
    return raw.strip()[:max_len]


def is_empty_entry(entry) -> bool:
    """True when *entry* is a blank divider/spacer slot."""
    return isinstance(entry, dict) and bool(entry.get("empty"))


def sanitize_color_entry(raw) -> dict | None:
    """Normalize one entry to ``{"rgb": [r, g, b], ...}`` or ``{"empty": True}``."""
    name = ""
    src = None
    vals = None

    if isinstance(raw, dict):
        if raw.get("empty") is True:
            return {"empty": True}
        rgb = raw.get("rgb")
        if isinstance(rgb, (list, tuple)) and len(rgb) >= 3:
            try:
                r, g, b = (_clamp_byte(rgb[0]), _clamp_byte(rgb[1]), _clamp_byte(rgb[2]))
            except (TypeError, ValueError):
                return None
        elif isinstance(raw.get("hex"), str):
            parsed = parse_hex_colors(raw["hex"])
            if not parsed:
                return None
            r, g, b = parsed[0]["rgb"]
        else:
            return None
        name = _clean_text(raw.get("name", ""), MAX_COLOR_NAME_LEN)
        raw_src = raw.get("s") or raw.get("sourceSpace")
        raw_vals = raw.get("v") if "v" in raw else raw.get("sourceValues")
        if isinstance(raw_src, str) and raw_src.strip() and isinstance(raw_vals, (list, tuple)):
            try:
                vals = [float(x) for x in raw_vals]
                src = raw_src.strip().lower()
            except (TypeError, ValueError):
                src = None
                vals = None
    elif isinstance(raw, (list, tuple)) and len(raw) >= 3:
        r, g, b = (_clamp_byte(raw[0]), _clamp_byte(raw[1]), _clamp_byte(raw[2]))
    elif isinstance(raw, str):
        parsed = parse_hex_colors(raw)
        if not parsed:
            return None
        r, g, b = parsed[0]["rgb"]
    else:
        return None

    entry: dict = {"rgb": [r, g, b]}
    if name:
        entry["name"] = name
    if src and vals is not None:
        entry["s"] = src
        entry["v"] = vals
    return entry


def sanitize_color_groups(
    raw_groups,
    active_id: str | None = None,
    *,
    default_prefix: str = DEFAULT_GROUP_PREFIX,
) -> tuple[list[dict], str]:
    """Validate and normalize persisted color groups and active group ID."""
    if not isinstance(raw_groups, list):
        return [], ""

    groups: list[dict] = []
    seen_ids: set[str] = set()
    for raw in raw_groups:
        if len(groups) >= MAX_GROUPS:
            break
        if not isinstance(raw, dict):
            continue
        gid = _clean_text(raw.get("id", ""), 64)
        if not gid or gid in seen_ids:
            gid = _make_group_id(seen_ids)
        seen_ids.add(gid)

        name = _clean_text(raw.get("name", ""), MAX_GROUP_NAME_LEN)
        if not name:
            name = next_default_name(groups, default_prefix)

        raw_colors = raw.get("colors", [])
        colors: list[dict] = []
        if isinstance(raw_colors, list):
            for item in raw_colors:
                if len(colors) >= MAX_COLORS_PER_GROUP:
                    break
                entry = sanitize_color_entry(item)
                if entry is not None:
                    colors.append(entry)

        entry: dict = {"id": gid, "name": name, "colors": colors}
        if raw.get("collapsed") is True:
            entry["collapsed"] = True
        if isinstance(raw.get("visible"), bool) and raw["visible"] is False:
            entry["visible"] = False
        if raw.get("showTitle") is False:
            entry["showTitle"] = False
        if "cols" in raw and raw["cols"] is not None:
            entry["cols"] = sanitize_cols(raw["cols"])
        if "rows" in raw and raw["rows"] is not None:
            entry["rows"] = sanitize_rows(raw["rows"])
        if isinstance(raw.get("allowDuplicates"), bool):
            entry["allowDuplicates"] = raw["allowDuplicates"]
        groups.append(entry)

    resolved_active = ""
    if groups:
        if isinstance(active_id, str) and any(g["id"] == active_id for g in groups):
            resolved_active = active_id
        else:
            resolved_active = groups[0]["id"]
    return groups, resolved_active


def sanitize_style(raw) -> str:
    if isinstance(raw, str) and raw.strip().lower() in VALID_STYLES:
        return raw.strip().lower()
    return DEFAULT_STYLE


def sanitize_cols(raw) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_COLS
    return max(MIN_COLS, min(MAX_COLS, value))


def sanitize_rows(raw) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_ROWS
    return max(MIN_ROWS, min(MAX_ROWS, value))


def next_default_name(groups: list[dict], prefix: str = DEFAULT_GROUP_PREFIX) -> str:
    """Return the lowest unused ``<prefix> N`` name."""
    used = {g.get("name", "") for g in groups}
    idx = 1
    while True:
        candidate = f"{prefix} {idx}"
        if candidate not in used:
            return candidate
        idx += 1


def find_group(groups: list[dict], group_id: str) -> dict | None:
    for group in groups:
        if group.get("id") == group_id:
            return group
    return None


def clone_groups(groups: list[dict]) -> list[dict]:
    return copy.deepcopy(groups)


def create_group(
    groups: list[dict],
    name: str | None = None,
    *,
    default_prefix: str = DEFAULT_GROUP_PREFIX,
) -> tuple[list[dict], dict | None]:
    """Append a new color group. Returns ``(new_groups, created_group)``."""
    updated = clone_groups(groups)
    if len(updated) >= MAX_GROUPS:
        return updated, None
    seen = {g["id"] for g in updated}
    gid = _make_group_id(seen)
    clean_name = _clean_text(name, MAX_GROUP_NAME_LEN) or next_default_name(updated, default_prefix)
    group = {"id": gid, "name": clean_name, "colors": []}
    updated.append(group)
    return updated, group


def rename_group(groups: list[dict], group_id: str, new_name: str) -> list[dict]:
    """Rename *group_id*; blank names leave the existing name unchanged."""
    clean = _clean_text(new_name, MAX_GROUP_NAME_LEN)
    if not clean:
        return clone_groups(groups)
    updated = clone_groups(groups)
    target = find_group(updated, group_id)
    if target is not None:
        target["name"] = clean
    return updated


def duplicate_group(
    groups: list[dict],
    group_id: str,
    *,
    copy_suffix: str = "副本",
) -> tuple[list[dict], dict | None]:
    updated = clone_groups(groups)
    if len(updated) >= MAX_GROUPS:
        return updated, None
    src = find_group(updated, group_id)
    if src is None:
        return updated, None
    seen_ids = {g["id"] for g in updated}
    seen_names = {g["name"] for g in updated}
    base = f"{src['name']} {copy_suffix}".strip()
    name = base[:MAX_GROUP_NAME_LEN]
    idx = 2
    while name in seen_names:
        suffix = f" {idx}"
        name = f"{base[:MAX_GROUP_NAME_LEN - len(suffix)]}{suffix}"
        idx += 1
    dup = {
        "id": _make_group_id(seen_ids),
        "name": name,
        "colors": copy.deepcopy(src["colors"]),
    }
    insert_at = updated.index(src) + 1
    updated.insert(insert_at, dup)
    return updated, dup


def delete_group(
    groups: list[dict],
    group_id: str,
    active_id: str,
) -> tuple[list[dict], str]:
    """Remove *group_id* and pick a sensible surviving active group."""
    updated = clone_groups(groups)
    idx = next((i for i, g in enumerate(updated) if g["id"] == group_id), -1)
    if idx < 0:
        return updated, active_id
    updated.pop(idx)
    if not updated:
        return [], ""
    if active_id != group_id and any(g["id"] == active_id for g in updated):
        return updated, active_id
    next_idx = min(idx, len(updated) - 1)
    return updated, updated[next_idx]["id"]


def clear_group_colors(groups: list[dict], group_id: str) -> list[dict]:
    updated = clone_groups(groups)
    target = find_group(updated, group_id)
    if target is not None:
        target["colors"] = []
    return updated


def add_color(
    groups: list[dict],
    group_id: str,
    entry,
    *,
    allow_duplicates: bool = False,
) -> tuple[list[dict], int, bool]:
    """Append *entry* to *group_id*.

    Returns ``(new_groups, color_index, added)``. When duplicates are disallowed
    and the same RGB already exists in the group, ``added`` is False and
    ``color_index`` points at the existing swatch so the UI can highlight it.
    """
    clean = sanitize_color_entry(entry)
    updated = clone_groups(groups)
    if clean is None:
        return updated, -1, False
    target = find_group(updated, group_id)
    if target is None:
        return updated, -1, False
    colors = target["colors"]
    if not allow_duplicates and not is_empty_entry(clean):
        key = _rgb_key(clean)
        for i, existing in enumerate(colors):
            if not is_empty_entry(existing) and _rgb_key(existing) == key:
                return updated, i, False
    if len(colors) >= MAX_COLORS_PER_GROUP:
        return updated, -1, False
    colors.append(clean)
    return updated, len(colors) - 1, True


def insert_spacer(groups: list[dict], group_id: str, index: int | None = None) -> tuple[list[dict], int]:
    """Insert an empty divider cell at *index* (or append when None)."""
    updated = clone_groups(groups)
    target = find_group(updated, group_id)
    if target is None or len(target["colors"]) >= MAX_COLORS_PER_GROUP:
        return updated, -1
    colors = target["colors"]
    pos = len(colors) if index is None else max(0, min(len(colors), int(index)))
    colors.insert(pos, {"empty": True})
    return updated, pos


def replace_color(groups: list[dict], group_id: str, index: int, entry) -> list[dict]:
    clean = sanitize_color_entry(entry)
    updated = clone_groups(groups)
    if clean is None:
        return updated
    target = find_group(updated, group_id)
    if target is None or not (0 <= index < len(target["colors"])):
        return updated
    old_name = target["colors"][index].get("name", "")
    if old_name and "name" not in clean:
        clean["name"] = old_name
    target["colors"][index] = clean
    return updated


def rename_color(groups: list[dict], group_id: str, index: int, new_name: str) -> list[dict]:
    updated = clone_groups(groups)
    target = find_group(updated, group_id)
    if target is None or not (0 <= index < len(target["colors"])):
        return updated
    clean = _clean_text(new_name, MAX_COLOR_NAME_LEN)
    if clean:
        target["colors"][index]["name"] = clean
    else:
        target["colors"][index].pop("name", None)
    return updated


def remove_color(groups: list[dict], group_id: str, index: int) -> list[dict]:
    updated = clone_groups(groups)
    target = find_group(updated, group_id)
    if target is None or not (0 <= index < len(target["colors"])):
        return updated
    target["colors"].pop(index)
    return updated


def move_group(groups: list[dict], group_id: str, to_idx: int) -> list[dict]:
    updated = clone_groups(groups)
    from_idx = next((i for i, g in enumerate(updated) if g["id"] == group_id), -1)
    if from_idx < 0:
        return updated
    target_idx = max(0, min(len(updated) - 1, int(to_idx)))
    if from_idx == target_idx:
        return updated
    item = updated.pop(from_idx)
    updated.insert(target_idx, item)
    return updated


def set_group_option(groups: list[dict], group_id: str, **changes) -> list[dict]:
    """Update per-group display/layout options without disturbing colors."""
    updated = clone_groups(groups)
    target = find_group(updated, group_id)
    if target is None:
        return updated
    if "visible" in changes:
        if changes["visible"]:
            target.pop("visible", None)
        else:
            target["visible"] = False
    if "showTitle" in changes:
        if changes["showTitle"]:
            target.pop("showTitle", None)
        else:
            target["showTitle"] = False
    if "cols" in changes:
        val = changes["cols"]
        if val is None:
            target.pop("cols", None)
        else:
            target["cols"] = sanitize_cols(val)
    if "rows" in changes:
        val = changes["rows"]
        if val is None:
            target.pop("rows", None)
        else:
            target["rows"] = sanitize_rows(val)
    if "allowDuplicates" in changes:
        val = changes["allowDuplicates"]
        if val is None:
            target.pop("allowDuplicates", None)
        else:
            target["allowDuplicates"] = bool(val)
    return updated


def move_color(groups: list[dict], group_id: str, from_idx: int, to_idx: int) -> list[dict]:
    updated = clone_groups(groups)
    target = find_group(updated, group_id)
    if target is None:
        return updated
    colors = target["colors"]
    if not (0 <= from_idx < len(colors)) or not (0 <= to_idx < len(colors)) or from_idx == to_idx:
        return updated
    item = colors.pop(from_idx)
    colors.insert(to_idx, item)
    return updated


def move_color_to_group(
    groups: list[dict],
    from_group_id: str,
    index: int,
    to_group_id: str,
    *,
    copy_only: bool = False,
    allow_duplicates: bool = False,
) -> tuple[list[dict], int, bool]:
    updated = clone_groups(groups)
    src = find_group(updated, from_group_id)
    dst = find_group(updated, to_group_id)
    if src is None or dst is None or from_group_id == to_group_id:
        return updated, -1, False
    if not (0 <= index < len(src["colors"])):
        return updated, -1, False
    entry = copy.deepcopy(src["colors"][index])
    updated, dst_idx, added = add_color(
        updated, to_group_id, entry, allow_duplicates=allow_duplicates
    )
    if added and not copy_only:
        src_after = find_group(updated, from_group_id)
        if src_after is not None and 0 <= index < len(src_after["colors"]):
            src_after["colors"].pop(index)
    return updated, dst_idx, added


def parse_hex_colors(text: str) -> list[dict]:
    """Extract RGB entries from free-form text containing ``#RRGGBB`` or ``#RGB``."""
    if not isinstance(text, str):
        return []
    entries: list[dict] = []
    for match in _HEX_COLOR_RE.finditer(text):
        token = match.group(1)
        if len(token) == 3:
            token = "".join(ch * 2 for ch in token)
        r = int(token[0:2], 16)
        g = int(token[2:4], 16)
        b = int(token[4:6], 16)
        entries.append({"rgb": [r, g, b]})
        if len(entries) >= MAX_COLORS_PER_GROUP:
            break
    return entries


def format_entry_hex(entry: dict) -> str:
    if is_empty_entry(entry):
        return ""
    r, g, b = _rgb_key(entry)
    return f"#{r:02X}{g:02X}{b:02X}"


def load_color_groups_file(path: str) -> tuple[list[dict], str]:
    """Load palettes from a standalone JSON file. Corrupt/missing → empty."""
    if not path or not os.path.exists(path):
        return [], ""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return [], ""
    if not isinstance(data, dict):
        return [], ""
    return sanitize_color_groups(data.get("groups", []), data.get("activeGroupId", ""))


def save_color_groups_file(path: str, groups: list[dict], active_id: str) -> bool:
    """Atomically write palettes to *path* without touching main hotkey config."""
    if not path:
        return False
    clean_groups, clean_active = sanitize_color_groups(groups, active_id)
    payload = {
        "schema": COLOR_GROUPS_SCHEMA,
        "activeGroupId": clean_active,
        "groups": clean_groups,
    }
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".color_groups_", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        return True
    except OSError:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return False


class ColorGroupsStore:
    """Single source of truth for palette data, decoupled from widget lifetime.

    Views (ColorGroupsWidget, context menus) subscribe to changes so edits
    made while the panel is hidden, flipped away, or hosted in a floating
    window stay consistent.
    """

    def __init__(
        self,
        path: str | None = None,
        groups: list[dict] | None = None,
        active_id: str = "",
    ) -> None:
        self._path = path
        if groups is None and path:
            self._groups, self._active_id = load_color_groups_file(path)
        else:
            self._groups, self._active_id = sanitize_color_groups(groups or [], active_id)
        self._listeners: list = []
        self._undo_snapshot: tuple[list[dict], str, str] | None = None

    @property
    def groups(self) -> list[dict]:
        return clone_groups(self._groups)

    @property
    def active_id(self) -> str:
        return self._active_id

    @property
    def active_group(self) -> dict | None:
        found = find_group(self._groups, self._active_id)
        return copy.deepcopy(found) if found is not None else None

    @property
    def undo_label(self) -> str:
        return self._undo_snapshot[2] if self._undo_snapshot is not None else ""

    def subscribe(self, callback) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def unsubscribe(self, callback) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _emit_and_save(self, *, persist: bool = True) -> None:
        if persist and self._path:
            save_color_groups_file(self._path, self._groups, self._active_id)
        snapshot = self.groups
        for cb in list(self._listeners):
            cb(snapshot, self._active_id)

    def set_state(
        self,
        groups: list[dict],
        active_id: str = "",
        *,
        undo_label: str = "",
        persist: bool = True,
    ) -> None:
        if undo_label:
            self._undo_snapshot = (clone_groups(self._groups), self._active_id, undo_label)
        self._groups, self._active_id = sanitize_color_groups(groups, active_id)
        self._emit_and_save(persist=persist)

    def set_active_group(self, group_id: str, *, persist: bool = True) -> bool:
        if not any(g["id"] == group_id for g in self._groups):
            return False
        if self._active_id == group_id:
            return False
        self._active_id = group_id
        self._emit_and_save(persist=persist)
        return True

    def undo_last(self) -> bool:
        if self._undo_snapshot is None:
            return False
        prev_groups, prev_active, _ = self._undo_snapshot
        self._undo_snapshot = None
        self._groups, self._active_id = sanitize_color_groups(prev_groups, prev_active)
        self._emit_and_save(persist=True)
        return True

    def clear_undo(self) -> None:
        self._undo_snapshot = None

    def create_group(self, name: str | None = None, *, activate: bool = True) -> dict | None:
        updated, created = create_group(self._groups, name)
        if created is None:
            return None
        next_active = created["id"] if activate else (self._active_id or created["id"])
        self.set_state(updated, next_active)
        return copy.deepcopy(created)

    def rename_group(self, group_id: str, new_name: str) -> None:
        updated = rename_group(self._groups, group_id, new_name)
        if updated != self._groups:
            self.set_state(updated, self._active_id)

    def duplicate_group(self, group_id: str) -> dict | None:
        updated, dup = duplicate_group(self._groups, group_id)
        if dup is None:
            return None
        self.set_state(updated, dup["id"])
        return copy.deepcopy(dup)

    def delete_group(self, group_id: str, *, undo_label: str = "") -> bool:
        target = find_group(self._groups, group_id)
        if target is None:
            return False
        label = undo_label if undo_label or not target["colors"] else target["name"]
        updated, next_active = delete_group(self._groups, group_id, self._active_id)
        self.set_state(updated, next_active, undo_label=label if target["colors"] else "")
        return True

    def clear_group(self, group_id: str, *, undo_label: str = "") -> bool:
        target = find_group(self._groups, group_id)
        if target is None or not target["colors"]:
            return False
        updated = clear_group_colors(self._groups, group_id)
        self.set_state(updated, self._active_id, undo_label=undo_label or target["name"])
        return True

    def add_color(
        self,
        group_id: str,
        entry,
        *,
        allow_duplicates: bool = False,
    ) -> tuple[int, bool]:
        updated, idx, added = add_color(
            self._groups, group_id, entry, allow_duplicates=allow_duplicates
        )
        if added:
            self.set_state(updated, self._active_id)
        return idx, added

    def replace_color(self, group_id: str, index: int, entry) -> None:
        updated = replace_color(self._groups, group_id, index, entry)
        if updated != self._groups:
            self.set_state(updated, self._active_id)

    def insert_spacer(self, group_id: str, index: int | None = None) -> int:
        updated, pos = insert_spacer(self._groups, group_id, index)
        if pos >= 0:
            self.set_state(updated, self._active_id)
        return pos

    def rename_color(self, group_id: str, index: int, new_name: str) -> None:
        updated = rename_color(self._groups, group_id, index, new_name)
        if updated != self._groups:
            self.set_state(updated, self._active_id)

    def remove_color(self, group_id: str, index: int) -> bool:
        target = find_group(self._groups, group_id)
        if target is None or not (0 <= index < len(target["colors"])):
            return False
        updated = remove_color(self._groups, group_id, index)
        self.set_state(updated, self._active_id)
        return True

    def move_color(self, group_id: str, from_idx: int, to_idx: int) -> None:
        updated = move_color(self._groups, group_id, from_idx, to_idx)
        if updated != self._groups:
            self.set_state(updated, self._active_id)

    def move_group(self, group_id: str, delta: int) -> bool:
        idx = next((i for i, g in enumerate(self._groups) if g["id"] == group_id), -1)
        if idx < 0:
            return False
        target = idx + int(delta)
        if not (0 <= target < len(self._groups)):
            return False
        updated = move_group(self._groups, group_id, target)
        if updated != self._groups:
            self.set_state(updated, self._active_id)
            return True
        return False

    def move_color_to_group(
        self,
        from_group_id: str,
        index: int,
        to_group_id: str,
        *,
        copy_only: bool = False,
        allow_duplicates: bool = False,
    ) -> tuple[int, bool]:
        updated, dst_idx, added = move_color_to_group(
            self._groups,
            from_group_id,
            index,
            to_group_id,
            copy_only=copy_only,
            allow_duplicates=allow_duplicates,
        )
        if added:
            self.set_state(updated, self._active_id)
        return dst_idx, added

    def toggle_collapsed(self, group_id: str) -> bool:
        """Toggle collapsed UI state on a group."""
        updated = clone_groups(self._groups)
        target = find_group(updated, group_id)
        if target is None:
            return False
        if target.get("collapsed"):
            target.pop("collapsed", None)
            collapsed = False
        else:
            target["collapsed"] = True
            collapsed = True
        self.set_state(updated, self._active_id)
        return collapsed

    def set_group_option(self, group_id: str, **changes) -> None:
        updated = set_group_option(self._groups, group_id, **changes)
        if updated != self._groups:
            self.set_state(updated, self._active_id)

    def get_group(self, group_id: str) -> dict | None:
        found = find_group(self._groups, group_id)
        return copy.deepcopy(found) if found is not None else None

    def create_group_with_colors(self, name: str | None, entries: list) -> dict | None:
        updated, created = create_group(self._groups, name)
        if created is None:
            return None
        gid = created["id"]
        for entry in entries:
            updated, _, _ = add_color(updated, gid, entry, allow_duplicates=True)
        self.set_state(updated, gid)
        return copy.deepcopy(find_group(self._groups, gid))

    def import_groups(self, incoming_groups: list[dict]) -> list[dict]:
        """Append *incoming_groups* as new groups with fresh IDs (never overwrites)."""
        if not incoming_groups:
            return []
        updated = clone_groups(self._groups)
        imported: list[dict] = []
        for raw in incoming_groups:
            if len(updated) >= MAX_GROUPS:
                break
            if not isinstance(raw, dict):
                continue
            updated, created = create_group(updated, raw.get("name"))
            if created is None:
                break
            gid = created["id"]
            for entry in raw.get("colors", []):
                updated, _, _ = add_color(updated, gid, entry, allow_duplicates=True)
            final = find_group(updated, gid)
            if final is not None:
                imported.append(copy.deepcopy(final))
        if imported:
            self.set_state(updated, imported[0]["id"])
        return imported
