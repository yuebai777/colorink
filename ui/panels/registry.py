"""Panel contracts and the workspace catalogue, independent of live hosts."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

from core.color_modules import SLIDER_SPACES, WHEEL_ORDER
from ui.panels.spec import PanelSpec

PICKER = "picker"
LIGHTNESS = "lightness"
SWATCHES = "swatches"
SWATCH_BAR = "swatch_bar"
HISTORY = "history"
MIXER = "mixer"
SHADING_RAMP = "shading_ramp"
MIXING_PAD = "mixing_pad"
COLOR_GROUPS = "color_groups"
COLOR_GROUP_PREFIX = "color_group."
SLIDER_PREFIX = "sliders."

import re as _re

_COLOR_GROUP_ID_RE = _re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
# Live registry of user-created color groups, synced by ColorGroupsStore.
# Kept pure data (no Qt imports) so panel/tree/flip/placement rules share it.
_DYNAMIC_COLOR_GROUPS: dict[str, dict] = {}


def color_group_panel_id(group_id: str) -> str:
    return f"{COLOR_GROUP_PREFIX}{group_id}"


def color_group_id(panel_id: str) -> str | None:
    text = str(panel_id)
    if not text.startswith(COLOR_GROUP_PREFIX):
        return None
    gid = text[len(COLOR_GROUP_PREFIX):]
    return gid if _COLOR_GROUP_ID_RE.match(gid) else None


def is_color_group_panel(panel_id: str) -> bool:
    return color_group_id(panel_id) is not None


def register_color_groups(groups: list[dict]) -> None:
    """Replace the dynamic color-group metadata cache from ColorGroupsStore."""
    _DYNAMIC_COLOR_GROUPS.clear()
    for g in groups:
        if not isinstance(g, dict):
            continue
        gid = g.get("id")
        if isinstance(gid, str) and _COLOR_GROUP_ID_RE.match(gid):
            _DYNAMIC_COLOR_GROUPS[gid] = {
                "name": str(g.get("name") or gid),
                "visible": bool(g.get("visible", True)),
            }


def dynamic_color_group_ids() -> tuple[str, ...]:
    return tuple(color_group_panel_id(gid) for gid in _DYNAMIC_COLOR_GROUPS)


def is_color_group_visible(panel_id: str) -> bool:
    gid = color_group_id(panel_id)
    if gid is None or gid not in _DYNAMIC_COLOR_GROUPS:
        return False
    return bool(_DYNAMIC_COLOR_GROUPS[gid].get("visible", True))


def is_color_group_registered(panel_id: str) -> bool:
    gid = color_group_id(panel_id)
    return gid is not None and gid in _DYNAMIC_COLOR_GROUPS

# Slider groups keep the config casing used by core.config.SLIDER_GROUPS.
SLIDER_GROUPS = SLIDER_SPACES


def slider_panel_id(group: str) -> str:
    """Panel id for a colour-space slider block."""
    return f"{SLIDER_PREFIX}{group.lower()}"


def _slider_panels() -> dict[str, PanelSpec]:
    return {
        slider_panel_id(group): PanelSpec(
            id=slider_panel_id(group),
            title=group,
            min_size=(180, 40),
        )
        for group in SLIDER_GROUPS
    }


LAB_FLOAT_ID = "lab.visualizer"
OKLAB_FLOAT_ID = "oklab.visualizer"
LAB_PANELS = {LAB_FLOAT_ID: "lab", OKLAB_FLOAT_ID: "oklab"}
_LAB_IDS = {mode: pid for pid, mode in LAB_PANELS.items()}
_LAB_SPECS = {
    pid: PanelSpec(id=pid, title="OKLab" if mode == "oklab" else "LAB", min_size=(200, 200), aspect=1.0)
    for pid, mode in LAB_PANELS.items()
}
LAB_FLOAT_PANEL = _LAB_SPECS[LAB_FLOAT_ID]


def lab_panel_id(mode: str) -> str:
    return _LAB_IDS.get(str(mode).lower(), LAB_FLOAT_ID)


def lab_panel_mode(panel_id: str) -> str | None:
    return LAB_PANELS.get(panel_id)


def is_lab_panel(panel_id: str) -> bool:
    return panel_id in LAB_PANELS


WHEEL_PREFIX = "wheel."


def wheel_panel_id(key: str) -> str:
    return f"{WHEEL_PREFIX}{str(key).lower()}"


#: One picker page per wheel module. These are real panel pages (the picker
#: tab strip floats, reorders and tears them off), but they are not part of
#: the slider column, so they stay out of panel_ids() and the settings page.
WHEEL_MODULES = WHEEL_ORDER
WHEEL_PANELS: dict[str, PanelSpec] = {
    wheel_panel_id(key): PanelSpec(
        id=wheel_panel_id(key),
        title=key.upper(),
        min_size=(120, 120),
        aspect=1.0,
    )
    for key in WHEEL_MODULES
}


def wheel_panel_key(panel_id: str) -> str | None:
    if not str(panel_id).startswith(WHEEL_PREFIX):
        return None
    key = str(panel_id)[len(WHEEL_PREFIX):].lower()
    return key if key in WHEEL_MODULES else None


def is_wheel_panel(panel_id: str) -> bool:
    return wheel_panel_key(panel_id) is not None


PANELS: dict[str, PanelSpec] = {
    PICKER: PanelSpec(
        id=PICKER,
        title="取色区",
        min_size=(160, 160),
        # The wheel and the LAB disc are inscribed in a square; a host that
        # ignores this ends up with the tall-and-narrow pane that leaves a
        # blank band under the ring.
        aspect=1.0,
        satellites=(LIGHTNESS, SWATCHES),
        detachable=True,
    ),
    LIGHTNESS: PanelSpec(
        id=LIGHTNESS,
        title="明度条",
        min_size=(18, 60),
    ),
    SWATCHES: PanelSpec(
        id=SWATCHES,
        title="前景/背景色",
        min_size=(48, 60),
    ),
    SWATCH_BAR: PanelSpec(
        id=SWATCH_BAR,
        title="前景/背景色条",
        min_size=(180, 32),
    ),
    HISTORY: PanelSpec(
        id=HISTORY,
        title="历史颜色",
        min_size=(180, 40),
    ),
    MIXER: PanelSpec(
        id=MIXER,
        title="中间色",
        min_size=(180, 28),
    ),
    SHADING_RAMP: PanelSpec(
        id=SHADING_RAMP,
        title="明暗色阶",
        min_size=(180, 32),
    ),
    MIXING_PAD: PanelSpec(
        id=MIXING_PAD,
        title="调色盘",
        min_size=(180, 120),
    ),
    **_slider_panels(),
}


def panel(panel_id: str) -> PanelSpec | None:
    """Look up a panel; unknown ids return None instead of raising.

    A saved layout may name a panel that a later build dropped — the host
    prunes it rather than refusing to open.
    """
    spec = _LAB_SPECS.get(panel_id) or PANELS.get(panel_id) or WHEEL_PANELS.get(panel_id)
    if spec is not None:
        return spec
    if (gid := color_group_id(panel_id)) and gid in _DYNAMIC_COLOR_GROUPS:
        return PanelSpec(
            id=panel_id,
            title=_DYNAMIC_COLOR_GROUPS[gid]["name"],
            min_size=(140, 44),
            detachable=True,
        )
    return None


def panel_ids() -> tuple[str, ...]:
    return tuple(PANELS)


def satellites_of(panel_id: str) -> tuple[str, ...]:
    spec = panel(panel_id)
    return spec.satellites if spec else ()


def is_satellite(panel_id: str) -> bool:
    """True when this panel rides inside another one by default."""
    return any(panel_id in spec.satellites for spec in PANELS.values())


# Workspace order is independent of dock-tree order. The picker is a shared
# main face, not a card; its individual wheels are cards in both libraries.
PICKER_CATEGORY = "pickers"
SLIDER_CATEGORY = "sliders"
TOOL_CATEGORY = "tools"
COLOR_GROUP_CATEGORY = "color_groups"
MODULE_CATEGORIES = {
    PICKER_CATEGORY: ("取色", "Pickers"),
    SLIDER_CATEGORY: ("滑块", "Sliders"),
    TOOL_CATEGORY: ("工具", "Tools"),
    COLOR_GROUP_CATEGORY: ("颜色组", "Groups"),
}


@dataclass(frozen=True, slots=True)
class WorkspaceModule:
    category: str
    zh: str
    en: str
    group: str | None = None  # Config group name, preserving its casing.
    picker_key: str | None = None  # Visibility switch for a main picker page.


def _tool(pid: str, group: str, *, zh: str = "", en: str = "") -> WorkspaceModule:
    return WorkspaceModule(TOOL_CATEGORY, zh or PANELS[pid].title, en or group, group=group)


WORKSPACE_MODULES = {
    PICKER: WorkspaceModule(PICKER_CATEGORY, "色轮", "Color wheel", picker_key="showColorWheel"),
    **{
        pid: WorkspaceModule(PICKER_CATEGORY, f"{spec.title} 色轮", f"{spec.title} wheel")
        for pid, spec in WHEEL_PANELS.items()
    },
    LAB_FLOAT_ID: WorkspaceModule(PICKER_CATEGORY, "LAB 视图", "LAB view", picker_key="showLabVisualizer"),
    OKLAB_FLOAT_ID: WorkspaceModule(PICKER_CATEGORY, "OKLab 视图", "OKLab view"),
    **{
        slider_panel_id(group): WorkspaceModule(SLIDER_CATEGORY, group, group, group=group)
        for group in SLIDER_GROUPS
    },
    HISTORY: _tool(HISTORY, "History"),
    MIXER: _tool(MIXER, "Mixer"),
    SWATCH_BAR: _tool(SWATCH_BAR, "SwatchBar", zh="双色条", en="Swatch bar"),
    SHADING_RAMP: _tool(SHADING_RAMP, "ShadingRamp", zh="明暗色阶", en="Shading ramp"),
    MIXING_PAD: _tool(MIXING_PAD, "MixingPad", zh="调色盘", en="Mixing pad"),
}
PICKER_KEYS = {pid: m.picker_key for pid, m in WORKSPACE_MODULES.items() if m.picker_key}
_GROUP_TO_PANEL = {m.group: pid for pid, m in WORKSPACE_MODULES.items() if m.group}


def module_title(pid: str, *, english: bool = False, qualified: bool = False) -> str:
    """Include the slider type in menus that mix multiple kinds of modules."""
    if (gid := color_group_id(pid)) is not None:
        info = _DYNAMIC_COLOR_GROUPS.get(gid)
        return info["name"] if info else gid
    if pid not in WORKSPACE_MODULES and (key := wheel_panel_key(pid)):
        pid = wheel_panel_id(key)
    module = WORKSPACE_MODULES[pid]
    title = module.en if english else module.zh
    if qualified and module.category == SLIDER_CATEGORY:
        title += " sliders" if english else " 滑块"
    return title


def module_category(pid: str) -> str:
    """Return the workspace library category key for static or dynamic modules."""
    if is_color_group_panel(pid):
        return COLOR_GROUP_CATEGORY
    if pid not in WORKSPACE_MODULES and (key := wheel_panel_key(pid)):
        pid = wheel_panel_id(key)
    return WORKSPACE_MODULES[pid].category


def face_id(pid: str, *, floating: bool = False) -> str:
    """Legacy shared face ID. New faces use the specific library ID."""
    return PICKER if not floating and is_wheel_panel(pid) else pid


_LIBRARY_IDS = tuple(pid for pid in WORKSPACE_MODULES if pid != PICKER)


def library_ids() -> tuple[str, ...]:
    """Static physical modules in card order, before any host-specific filtering."""
    return _LIBRARY_IDS


def all_library_ids() -> tuple[str, ...]:
    """Static modules plus all registered dynamic color-group modules."""
    return (*_LIBRARY_IDS, *dynamic_color_group_ids())


@cache
def face_ids(*, floating: bool = False) -> tuple[str, ...]:
    """Ordered, unique static IDs allowed in this scope's saved face groups."""
    # Only old main-window layouts can refer to the shared picker.
    return _LIBRARY_IDS if floating else (PICKER, *_LIBRARY_IDS)


def all_face_ids(*, floating: bool = False) -> tuple[str, ...]:
    """Static face IDs plus all registered dynamic color-group IDs."""
    return (*face_ids(floating=floating), *dynamic_color_group_ids())


def panel_id_for_group(group: str) -> str:
    """Return the canonical panel id for a config group name."""
    return _GROUP_TO_PANEL.get(group) or slider_panel_id(group)


def group_of(panel_id: str) -> str | None:
    """The config group name behind a panel id ("RGB", "History"), or None.

    The config keys predate the panel model, so this is the one place that
    knows how the two name the same thing.
    """
    module = WORKSPACE_MODULES.get(panel_id)
    return module.group if module else None
