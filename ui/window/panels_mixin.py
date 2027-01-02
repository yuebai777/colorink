"""Main-window adapter for registered widgets and the shared column plan."""

from __future__ import annotations

from core import config
from ui.panels import flip, rearrange, registry, slider_layout, store, tree


def column_plan(owner, groups, visible):
    """Return (saved, resolved) for both read-only queries and live assembly.

    A derived layout isn't a user edit. Preserve a custom tree's disabled slots,
    but don't turn a default column into a saved layout by merely showing it.
    """
    cfg = owner.cfg
    # The column plan includes hidden slots. Asking the widget provider here
    # would construct every optional tool even for a read-only layout query.
    containers = getattr(owner, 'slider_containers', {}) or {}

    def available(pid):
        return registry.group_of(pid) in containers or owner.panel_widget(pid) is not None

    derived = slider_layout.column(cfg, groups, visible, available)
    # Append visible dynamic color-group modules so each group is a first-class panel.
    cg_ids = [
        pid for pid in registry.dynamic_color_group_ids()
        if owner.panel_widget(pid) is not None
    ]
    if cg_ids:
        hidden_cg = flip.hidden(cfg)
        tabs = bool(cfg.get('slidersTabs', False))
        active_cg = [
            pid for pid in cg_ids
            if not tabs or (registry.is_color_group_visible(pid) and pid not in hidden_cg)
        ]
        if active_cg:
            if isinstance(derived, tree.Split) and not tabs:
                derived = tree.Split(
                    derived.orientation,
                    (*derived.children, *(tree.Leaf(pid) for pid in active_cg)),
                    derived.sizes,
                    derived.resizable,
                    derived.spacing,
                    derived.margins,
                )
            else:
                merged = (*derived.panels(), *active_cg)
                derived = tree.tabbed_tree(merged, tab_size=2)
    docked = store.dock_claims(cfg)
    required = derived.panels()
    # Compare against the stored column *before* removing docked ids. Otherwise
    # the view looks fixed while the next export still contains duplicates.
    saved = store.parse_optional(cfg.get(store.CONFIG_KEY), owner.arrangement_seed())
    if saved is not None:
        placed = saved.panels()
        valid = all(
            registry.is_wheel_panel(pid)
            or registry.is_lab_panel(pid)
            or (registry.is_color_group_registered(pid) and owner.panel_widget(pid) is not None)
            or (registry.group_of(pid) is not None and available(pid))
            for pid in placed
        )
        if valid and (placed or not set(required).difference(docked)):
            return saved, rearrange.reconcile_panel_tree(
                saved, required, dock_panels=docked, as_new_tab=cfg.get('slidersTabs', False))
    if docked:
        derived = rearrange.remove_panels(derived, docked) or tree.Split(tree.VERTICAL, ())
    return saved, derived


def set_slider_tabs(cfg, enabled):
    """Change presentation without dropping wheels that share the slider host."""
    if cfg.get('slidersTabs', False) == enabled:
        return
    old = store.parse_optional(cfg.get(store.CONFIG_KEY), 'stack' if enabled else 'tabs')
    cfg['slidersTabs'] = enabled
    if old is not None:
        layout = slider_layout.with_slider_mode(cfg, old, store.dock_claims(cfg))
        if layout is not None:
            store.save_into(cfg, layout, 'tabs' if enabled else 'stack')


class PanelProviderMixin:

    def panel_widget(self, panel_id: str):
        """The live widget behind a panel id, or None if it does not exist.

        Satellites resolve to the widget that actually carries them today:
        the lightness bar is its own column, the swatch cluster is the
        floating preview box.
        """
        if panel_id == registry.PICKER:
            return getattr(self, "stack", None)
        if registry.is_wheel_panel(panel_id):
            key = registry.wheel_panel_key(panel_id)
            panels = getattr(self, "wheel_panels", None) or {}
            return self.ensure_wheel(key) if hasattr(self, "ensure_wheel") else panels.get(key)
        if registry.is_lab_panel(panel_id):
            # The primary slot has one reusable canvas. A dock always owns a
            # separate fixed-mode page, never the primary or a floating widget.
            from ui.window.lab_pages import docked_lab_page
            return docked_lab_page(self, panel_id)
        if panel_id == registry.LIGHTNESS:
            return getattr(self, "lab_slider_column", None)
        if panel_id == registry.SWATCHES:
            return getattr(self, "preview_box", None)
        if hasattr(self, 'ensure_panel') and panel_id in (registry.SWATCH_BAR, registry.SHADING_RAMP, registry.MIXING_PAD):
            return self.ensure_panel(registry.group_of(panel_id))
        if panel_id == registry.SWATCH_BAR:
            # The layout unit is the group container, not the bar itself:
            # the classic column adds slider_containers["SwatchBar"].
            containers = getattr(self, "slider_containers", None)
            if containers and "SwatchBar" in containers:
                return containers["SwatchBar"]
            return getattr(self, "swatch_bar", None)
        if panel_id == registry.HISTORY:
            # The layout unit is the group container, not the grid inside it:
            # the classic column adds slider_containers["History"].
            containers = getattr(self, "slider_containers", None)
            if containers and "History" in containers:
                return containers["History"]
            return getattr(self, "color_history", None)
        if panel_id == registry.MIXER:
            containers = getattr(self, "slider_containers", None)
            if containers and "Mixer" in containers:
                return containers["Mixer"]
            return getattr(self, "color_mixer", None)
        if panel_id == registry.SHADING_RAMP:
            containers = getattr(self, "slider_containers", None)
            if containers and "ShadingRamp" in containers:
                return containers["ShadingRamp"]
            return getattr(self, "shading_ramp", None)
        if panel_id == registry.MIXING_PAD:
            containers = getattr(self, "slider_containers", None)
            if containers and "MixingPad" in containers:
                return containers["MixingPad"]
            return getattr(self, "mixing_pad", None)
        if registry.is_color_group_panel(panel_id):
            gid = registry.color_group_id(panel_id)
            ensure = getattr(self, "ensure_color_group_panel", None)
            return ensure(gid) if (gid and callable(ensure)) else None
        if panel_id.startswith(registry.SLIDER_PREFIX):
            containers = getattr(self, "slider_containers", None)
            if not containers:
                return None
            wanted = panel_id[len(registry.SLIDER_PREFIX):]
            for group, container in containers.items():
                if group.lower() == wanted:
                    return container
        return None

    def panel_provider(self):
        """Callable a PanelHost can mount panels through."""
        return self.panel_widget

    def _iter_docked_wheel_elements(self):
        """Independent wheel pages only; picker tabs and floats own their chrome."""
        docks = getattr(self, "picker_drop", None)
        if docks is not None:
            for host in docks.all_docked_hosts():
                yield from host.dock_views()

    def _sync_docked_wheel_elements(self) -> None:
        """Apply per-wheel flags and shared picker state without rebuilding docks."""
        for page in self._iter_docked_wheel_elements():
            page.apply_visibility_defaults()

    def slider_column_tree(self, spacing: float = 0.0,
                           margins=(0.0, 0.0, 0.0, 0.0)):
        """The slider area as a dock tree, in config order.

        A non-resizable column: every block is as tall as its content, with a
        fixed gap — exactly what the hand-built QVBoxLayout produced. Hidden
        groups stay in the tree (the host mounts them and the caller keeps
        driving setVisible), so ordering and visibility remain one concern.
        """
        from core import config as _config
        from ui.panels import tree as dock

        ids = []
        for group in _config.sorted_slider_groups(self.cfg):
            panel_id = registry.panel_id_for_group(group)
            if self.panel_widget(panel_id) is not None:
                ids.append(panel_id)
        return dock.Split(dock.VERTICAL, tuple(dock.Leaf(pid) for pid in ids),
                          (), False, spacing, margins)

    def arrangement_seed(self) -> str:
        """Which switch the derived arrangement comes from.

        A saved tree is only allowed to override the derivation it grew out
        of. Without this, flipping a layout switch would appear to do
        nothing: the arrangement saved under the previous switch would keep
        winning, because it still places exactly the same panels.
        """
        cfg = getattr(self, "cfg", None) or {}
        if cfg.get("slidersTabs", False):
            return "tabs"
        return "stack"

    def _slider_group_visibility(self) -> dict[str, bool]:
        """Desired visibility of every slider/history/mixer group for the current module."""
        cfg = getattr(self, "cfg", None) or {}
        return slider_layout.visibility(cfg, getattr(self, "_current_module", "hsv"))

    def _disabled_slider_panel_ids(self, visible=None) -> set[str]:
        """Panel ids currently turned off or outside the active colour-space module.

        When the main wheel is switched off *and* ``hideWheelAffectsFloating``
        is on, wheel pages that were dragged into the shared host or an edge
        dock are soft-hidden with the same set, so they stay in place and come
        back when the wheel is re-enabled.
        """
        if visible is None:
            visible = self._slider_group_visibility()
        disabled = {registry.panel_id_for_group(g) for g, shown in visible.items() if not shown}
        cfg = getattr(self, "cfg", None) or {}
        disabled.update(flip.suppressed(cfg, registry.WHEEL_PANELS))
        # The visibility of the primary LAB slot is not a dock visibility flag.
        source, mask = flip.groups(cfg), flip.hidden(cfg)
        if mask:
            disabled.update(pid for pid in registry.LAB_PANELS if flip.member_for(source, pid) in mask)
        for pid in registry.dynamic_color_group_ids():
            if not registry.is_color_group_visible(pid) or pid in mask:
                disabled.add(pid)
        return disabled

    def panel_layout_tree(self):
        """Same tree as the mounted column, including implicit tab pages."""
        return column_plan(self, config.sorted_slider_groups(self.cfg), self._slider_group_visibility())[1]

    def save_panel_layout(self, tree=None) -> None:
        """Record the current arrangement in the config (caller persists).

        Pass the tree that was actually mounted — the derived column is only
        the fallback for callers that never assembled one.
        """
        store.save_into(getattr(self, "cfg", None),
                        tree if tree is not None else self.slider_column_tree(),
                        self.arrangement_seed())

    def reset_panel_layout(self) -> None:
        """Throw away a dragged arrangement (caller persists + re-assembles).

        Only the arrangement goes. Layout switches remain user preferences.
        """
        store.clear(getattr(self, "cfg", None))

    def missing_panel_widgets(self) -> tuple[str, ...]:
        """Registered panels this window cannot supply — should be empty."""
        return tuple(panel_id for panel_id in registry.panel_ids()
                     if self.panel_widget(panel_id) is None)