"""Panel provider: which live widget each registered panel id refers to.

The seam between the panel model (ui/panels) and the window that currently
owns the widgets. It deliberately does NOT arrange anything — the classic
layout still assembles the window — but it lets the host, the layout store
and the settings UI talk about panels by id against the real widgets.
"""

from __future__ import annotations

from ui.panels import registry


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
            return panels.get(key)
        if panel_id == registry.LIGHTNESS:
            return getattr(self, "lab_slider_column", None)
        if panel_id == registry.SWATCHES:
            return getattr(self, "preview_box", None)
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
        from core import config as _config
        from ui.window.module_defs import _MODULE_DEFS

        cfg = getattr(self, "cfg", None) or {}
        module_key = getattr(self, "_current_module", "hsv")
        allowed = set(_MODULE_DEFS.get(module_key, _MODULE_DEFS["hsv"])["sliders"])
        result: dict[str, bool] = {}
        for group in _config.SLIDER_GROUPS:
            if group in ("SwatchBar", "History", "Mixer"):
                result[group] = bool(cfg.get(
                    f"showSliders{group}", group != "SwatchBar"))
            elif group not in allowed:
                result[group] = False
            else:
                result[group] = bool(cfg.get(f"showSliders{group}", True))
        return result

    def _disabled_slider_panel_ids(self) -> set[str]:
        """Panel ids currently turned off or outside the active colour-space module.

        When the main wheel is switched off *and* ``hideWheelAffectsFloating``
        is on, wheel pages that were dragged into the shared host or an edge
        dock are soft-hidden with the same set, so they stay in place and come
        back when the wheel is re-enabled.
        """
        disabled = {
            registry.panel_id_for_group(group)
            for group, visible in self._slider_group_visibility().items()
            if not visible
        }
        cfg = getattr(self, "cfg", None) or {}
        if (not bool(cfg.get("showColorWheel", True))
                and bool(cfg.get("hideWheelAffectsFloating", False))):
            disabled.update(
                registry.wheel_panel_id(key) for key in registry.WHEEL_MODULES
            )
        return disabled

    def _is_valid_saved_panel_layout(self, saved, *,
                                     require_non_empty: bool = False) -> bool:
        """Whether *saved* only places panels this window can actually supply.

        Wheel pages are the extra panels the shared host is allowed to own;
        every other id has to be a slider/history/mixer group whose widget
        exists. Disabled groups stay acceptable — their slot is what lets a
        re-enabled panel come back where the user left it. Foreign panels
        (the picker, satellites, another build's ids) are rejected so the
        derivation stays authoritative.
        """
        if saved is None:
            return False
        saved_panels = set(saved.panels())
        if not saved_panels:
            return not require_non_empty
        for pid in saved_panels:
            if registry.is_wheel_panel(pid):
                continue
            if (registry.group_of(pid) is not None
                    and self.panel_widget(pid) is not None):
                continue
            return False
        return True

    def _saved_panel_layout_allowed(self, saved, derived) -> bool:
        """A saved tree may add wheel pages or omit panels placed in pickerDocks.

        Kept for compatibility: the real decision now lives in
        :meth:`_is_valid_saved_panel_layout`, which only asks that every panel
        named by the record still exists in this window.
        """
        from ui.window.picker_drop import picker_dock_panel_ids

        dock_panels = picker_dock_panel_ids(getattr(self, "cfg", None))
        expected_in_main = set(derived.panels()) - dock_panels
        return self._is_valid_saved_panel_layout(
            saved, require_non_empty=bool(expected_in_main))

    def panel_layout_tree(self):
        """The arrangement to assemble, tree first, config second.

        A saved arrangement wins when every panel it names still exists in
        this window: it keeps disabled groups' slots, drops the panels that
        live in ``pickerDocks`` and gains any newly enabled group. Without a
        usable record the derived column is authoritative, minus whatever the
        edge/center docks already own.
        """
        from ui.panels import rearrange, store
        from ui.window.picker_drop import _subtree_without, picker_dock_panel_ids

        cfg = getattr(self, "cfg", None) or {}
        derived = self.slider_column_tree()
        dock_panels = picker_dock_panel_ids(cfg)
        tabs = bool(cfg.get("slidersTabs", False))
        if tabs:
            vis = self._slider_group_visibility()
            required_ids = [pid for pid in derived.panels()
                            if vis.get(registry.group_of(pid), True)]
        else:
            required_ids = list(derived.panels())
        expected_in_main = set(required_ids) - dock_panels
        saved = store.load_optional_from(cfg, self.arrangement_seed())
        if self._is_valid_saved_panel_layout(
                saved, require_non_empty=bool(expected_in_main)):
            return rearrange.reconcile_panel_tree(
                saved, required_ids, dock_panels=dock_panels, as_new_tab=tabs)
        if dock_panels:
            from ui.panels import tree as dock
            trimmed = _subtree_without(derived, dock_panels)
            return trimmed if trimmed is not None else dock.Split(dock.VERTICAL, ())
        return derived

    def save_panel_layout(self, tree=None) -> None:
        """Record the current arrangement in the config (caller persists).

        Pass the tree that was actually mounted — the derived column is only
        the fallback for callers that never assembled one.
        """
        from ui.panels import store

        store.save_into(getattr(self, "cfg", None),
                        tree if tree is not None else self.slider_column_tree(),
                        self.arrangement_seed())

    def reset_panel_layout(self) -> None:
        """Throw away a dragged arrangement (caller persists + re-assembles).

        Drag-to-rearrange has no undo, so there has to be a way back. Only
        the arrangement goes — the layout switches are the user's settings,
        not the mess they just dragged.
        """
        from ui.panels import store

        store.clear(getattr(self, "cfg", None))

    def missing_panel_widgets(self) -> tuple[str, ...]:
        """Registered panels this window cannot supply — should be empty."""
        return tuple(panel_id for panel_id in registry.panel_ids()
                     if self.panel_widget(panel_id) is None)