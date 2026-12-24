"""Resolve *one* ownership view for the picker, docks and window editors.

Window tokens are opaque identities. This module neither owns widgets nor writes
config. In particular, masking a panel for a flip never releases its slot.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from core import config
from core.color_modules import normalize_lab_visualizer_tabs
from ui.panels import flip, menu, registry

VIEW_KEYS = {**registry.PICKER_KEYS, registry.OKLAB_FLOAT_ID: 'showLabVisualizer'}


def visibility_key(pid: str) -> str | None:
    return VIEW_KEYS.get(pid) or menu.visibility_key(pid)


@dataclass(frozen=True, slots=True)
class WorkspaceLayout:
    # Tabs are possible pages of ONE primary slot, not five placements.
    tabs: tuple[str, ...]
    primary: str | None
    main: frozenset[str]
    floating: Mapping[str, object]
    local: frozenset[str]
    reserved: Mapping[str, object]
    main_claims: frozenset[str]
    # Independent LAB panels, not modes of the shared picker canvas.
    docked_planes: frozenset[str] = frozenset()
    # Enabled LAB/OKLab modes not independently docked. Floating copies never
    # remove a mode from the shared picker's tab list.
    lab_tabs: tuple[str, ...] = ()
    # Everything strictly owned by main; free tab candidates stay borrowable.
    owned: frozenset[str] = frozenset()
    # A saved return slot isn't a selectable tab. A floating LAB copy, unlike
    # a floating wheel, doesn't borrow the main picker's canvas.
    unavailable_tabs: frozenset[str] = frozenset()

    @classmethod
    def resolve(cls, cfg, *, active, tabs, column=(), edges=(), floating=None,
                local=(), reserved=None, main_claims=()) -> WorkspaceLayout:
        floating = dict(floating or {})
        reserved = dict(reserved or {})
        docked = set(column).union(edges)
        # The float owns its widget even when an old dock slot is retained as
        # a return address. While undo is possible, don't reparent it either.
        unavailable = docked.union(floating, reserved)
        choices = tuple(k for k in tabs if registry.wheel_panel_id(k) not in unavailable)
        # A card being available is not a placement. Only the current page,
        # explicit face assignments and physical docks reserve picker modules.
        enabled = {pid for pid in registry.library_ids() if (group := registry.group_of(pid))
                   and cfg.get(visibility_key(pid), config.default_group_visible(group))}
        enabled.update(pid for pid in registry.dynamic_color_group_ids()
                       if registry.is_color_group_visible(pid))
        assigned = flip.members(flip.groups(cfg))
        primary = None
        tab_wheels: set[str] = set()
        pinned_wheels: set[str] = set()
        if cfg.get('showColorWheel', True):
            enabled.add(registry.PICKER)
            if choices:
                primary = registry.wheel_panel_id(active if active in choices else choices[0])
                tab_wheels = set(map(registry.wheel_panel_id, choices))
                pinned_wheels = {primary} | assigned.intersection(tab_wheels)
                # WYSIWYG: every page in the tab bar is added in main.
                enabled.update(tab_wheels)
        physical = docked.difference(floating, reserved)
        docked_planes = frozenset(physical.intersection(registry.LAB_PANELS))
        lab_tabs = tuple(
            mode for mode in normalize_lab_visualizer_tabs(
                cfg.get('labVisualizerTabs'), cfg.get('labVisualizerOrder'),
                cfg.get('visualizerMode'))
            if registry.lab_panel_id(mode) not in docked_planes)
        if cfg.get('showLabVisualizer', True):
            # WYSIWYG: every enabled LAB/OKLab tab is checked in main.
            # No ghost sibling is added when a sole enabled plane is docked.
            enabled.update(registry.lab_panel_id(mode) for mode in lab_tabs)
            if registry.PICKER not in assigned:
                enabled.update(assigned.intersection(registry.LAB_PANELS))
        enabled.update(physical.intersection(registry.WHEEL_PANELS), docked_planes)
        # Legacy slider tear-offs still use the global checkbox. A local
        # workspace, on the other hand, controls its own membership.
        local = frozenset(local)
        enabled.difference_update(local.union(reserved).difference(VIEW_KEYS))
        free_tab_wheels = tab_wheels - pinned_wheels - physical
        owned = frozenset(enabled.difference(free_tab_wheels))
        return cls(choices, primary, frozenset(enabled), MappingProxyType(floating), local,
                   MappingProxyType(reserved), frozenset(main_claims), docked_planes,
                   lab_tabs, owned, docked_planes.union(unavailable.intersection(registry.WHEEL_PANELS)))

    @property
    def off_main(self) -> set[str]:
        return self.floating.keys() | self.reserved.keys()

    def accepts_main_drop(self, ids) -> bool:
        """Native moves are all-or-nothing; a tear-off must use the return path."""
        # Switching a shared LAB view is allowed even when its physical panel
        # belongs to a float. A main dock move cannot use that exception.
        all_ids = registry.all_library_ids()
        return bool(ids) and len(set(ids)) == len(ids) and all(
            p in all_ids and p not in self.floating and p not in self.reserved for p in ids)

    def can_place(self, pid: str, window: object | None) -> bool:
        """Can this window toggle/place the module, including its own undo?"""
        owner = self.floating.get(pid)
        claim = self.reserved.get(pid)
        if window is None and pid in VIEW_KEYS:
            return True  # LAB has a separate floating canvas; picker is a view.
        if claim is not None and claim is not window:
            return False
        if window is None:
            return owner is None or (pid not in self.local and not registry.is_wheel_panel(pid))
        if pid not in flip.FLOAT_MODULES and not registry.is_color_group_registered(pid):
            return False
        if owner is not None:
            return owner is window
        if claim is window:
            return True
        occupied = (
            self.docked_planes
            if registry.is_lab_panel(pid)
            else (self.owned if self.owned else self.main)
        )
        return pid not in self.main_claims and pid not in occupied


@dataclass(frozen=True, slots=True)
class LibraryState:
    """One consistent read for all cards, scoped to a main or floating window."""
    layout: WorkspaceLayout
    window: object | None = None
    missing: frozenset[str] = frozenset()

    def workspace_visible(self, pid):
        if self.window is None:
            return pid in self.layout.main
        return self.layout.floating.get(pid) is self.window

    def workspace_floating(self, pid):
        if self.window is not None:
            return False
        if pid == registry.PICKER:
            return any(map(registry.is_wheel_panel, self.layout.floating))
        return pid in self.layout.floating

    def module_locked(self, pid):
        return pid in self.missing or not self.layout.can_place(pid, self.window)
