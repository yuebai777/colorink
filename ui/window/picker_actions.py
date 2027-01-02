"""Picker/module/foreground/settings actions for the main window.

Extracted from ``ui.main_window``: module switching, picker pane toggling,
settings window management, foreground visibility tracking and dynamic
window-flag updates.
"""

from ui.panels.edit_history import queue_history
from ui.lazy_views import mounted
from ui.window.exit_state import editable
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMenu, QPushButton

from core import config
from core.color_modules import (
    PICKER_OPTIONS,
    bar_elements,
    enable_lab_tab,
    normalize_lab_visualizer_tabs,
    picker_changes,
    picker_config,
    reorder_lab_tabs,
    reorder_wheel_tabs,
)
from core.foreground import (  # noqa: F401 (compat re-exports for ForegroundMixin & test hooks)
    _is_popup_menu_class,
    _resolve_process_exe,
    identify_drawing_app,
    is_csp_running,
    is_drawing_app_menu_open,
    resolve_auto_sync_mode,
)
from ui.lab_harmony import HARMONY_MODE_NAMES
from ui.panels import flip, registry, slider_layout
from ui.widgets.picker_icon_button import PickerIconButton
from ui.window.lab_pages import (
    floating_lab_pages,
    offers_picker_tabs,
    standalone_lab_pages,
    sync_docked_lab_settings,
    sync_lab_color,
)
from ui.window.foreground_mixin import ForegroundMixin
from ui.window.grayscale_mixin import GrayscaleMixin
from ui.window.module_defs import (
    _LAB_VIZ_NAMES,
    _MODULE_DEFS,
    _MODULE_NAMES,
    _MODULE_ORDER,
)
from ui.window.panels_mixin import column_plan
from ui.window.picker_elements import (
    compare_in_use, decorated_wheels, docked_planes, lab_config, offers_lab_switch,
    primary_config, primary_elements,
)
from ui.window.placements import configure_tab_drops, docked_width, workspace_layout

# Kept as module-level names so tests can monkeypatch either these or the
# sys.modules entries. foreground_mixin reads them through this module first.
win32gui = None
win32process = None


def _cfg_flag(owner, key: str, default: bool) -> bool:
    """Read a boolean picker flag, tolerating lightweight test harnesses."""
    cfg = getattr(owner, "cfg", None)
    if isinstance(cfg, dict):
        if key == 'showLabVisualizer' and registry.lab_panel_id(cfg.get('visualizerMode')) in docked_planes(owner):
            return False
        if cfg.get(flip.KEY) and flip.picker_masked(cfg, key):
            return False
        return bool(cfg.get(key, default))
    return bool(default)


class PickerActionsMixin(ForegroundMixin, GrayscaleMixin):

    # ── orthogonal picker visibility ─────────────────────────────────────

    def _is_wheel_enabled(self) -> bool:
        """The main wheel view is enabled by the user."""
        return _cfg_flag(self, "showColorWheel", True)

    def _is_lab_enabled(self) -> bool:
        """The main LAB/OKLab view is enabled by the user."""
        return _cfg_flag(self, "showLabVisualizer", True)

    def _is_picker_swatches_enabled(self) -> bool:
        """The fg/bg swatch cluster over the picker is enabled."""
        return primary_elements(self)["showPickerSwatches"]

    def _hide_wheel_affects_floating(self) -> bool:
        """Whether hiding the main wheel also soft-hides floating wheel/LAB pages."""
        return bool((getattr(self, "cfg", None) or {}).get("hideWheelAffectsFloating", False))

    def _is_picker_explicitly_hidden(self) -> bool:
        """Both main picker views are switched off."""
        return not self._is_wheel_enabled() and not self._is_lab_enabled()

    def _init_picker_tab_bar(self):
        """Wire the top picker tab bar for wheel-module and LAB/OKLab switching."""
        tab_bar = getattr(self, "picker_tab_bar", None)
        if tab_bar is None:
            return
        tab_bar.currentChanged.connect(self._on_picker_tab_changed)
        tab_bar.tabMoved.connect(self._on_picker_tab_moved)
        tab_bar.wheelGripDropped.connect(self._on_wheel_grip_dropped)
        grip = getattr(self, "wheel_grip_bar", None)
        if grip is not None:
            grip.menu_requested.connect(self._show_wheel_grip_menu)
        _sync_tabs = getattr(self, "_sync_picker_tab_bar", None)
        if callable(_sync_tabs):
            _sync_tabs()

    def _wheel_visible_keys(self) -> list[str]:
        """Use the same ownership rules as both module libraries, then mask the face."""
        if not _cfg_flag(self, "showColorWheel", True):
            return []
        mask = flip.hidden(getattr(self, 'cfg', {}))
        return [k for k in workspace_layout(self).tabs if registry.wheel_panel_id(k) not in mask]

    def _lab_visible_keys(self) -> list[str]:
        """Enabled LAB/OKLab tabs, masked by faces and detached docks."""
        cfg = getattr(self, 'cfg', {}) or {}
        if not cfg.get('showLabVisualizer', True):
            return []
        mask = flip.hidden(cfg) | docked_planes(self)
        modes = normalize_lab_visualizer_tabs(
            cfg.get('labVisualizerTabs'), cfg.get('labVisualizerOrder'),
            cfg.get('visualizerMode'))
        return [k for k in modes if registry.lab_panel_id(k) not in mask]

    def _sync_wheel_stack(self) -> list[str]:
        """Keep the wheel page stack in tab order; floating pages are absent."""
        stack = getattr(self, "wheel_stack", None)
        panels = getattr(self, "wheel_panels", None)
        if stack is None or not panels:
            return []
        keys = self._wheel_visible_keys()
        for key, panel in panels.items():
            if key not in keys and stack.indexOf(panel) >= 0:
                stack.removeWidget(panel)
        index = 0
        for key in keys:
            panel = panels.get(key)
            if panel is None:
                continue
            current = stack.indexOf(panel)
            if current < 0:
                stack.insertWidget(index, panel)
            elif current != index:
                stack.removeWidget(panel)
                stack.insertWidget(index, panel)
            index += 1
        active = str(getattr(self, "_current_module", "hsv")).lower()
        target = active if active in keys else (keys[0] if keys else None)
        if target is not None:
            if stack.indexOf(panels[target]) < 0:
                stack.addWidget(panels[target])
            panels[target].show()
            stack.setCurrentWidget(panels[target])
        return keys

    def _sync_picker_view_constraints(self) -> None:
        """Never leave the picker stack on a view the user switched off.

        The wheel and LAB pages are orthogonal settings now: with only one
        enabled the stack has to follow it without any mode toggle being
        available.  This is also what keeps a stale saved index from showing
        a disabled page on startup/settings reload.
        """
        stack = getattr(self, "stack", None)
        if stack is None:
            return
        # A plane dragged out of the shared slot must not also occupy that
        # slot. Keep an explicitly placed sibling on its own active face.
        cfg = getattr(self, 'cfg', {})
        docked = docked_planes(self)
        hidden = flip.hidden(cfg)
        source = flip.groups(cfg)
        assigned = flip.members(source)
        current = registry.lab_panel_id(cfg.get('visualizerMode'))
        if cfg.get('showLabVisualizer', True) and (current in docked or current in hidden):
            for mode in workspace_layout(self).lab_tabs:
                pid = registry.lab_panel_id(mode)
                if pid in docked or pid in hidden:
                    continue
                if pid in assigned or current not in assigned:
                    set_mode = getattr(self, "set_lab_visualizer_mode", None)
                    if callable(set_mode):
                        set_mode(mode)
                    else:
                        cfg['visualizerMode'] = mode
                    break
        if cfg.get('showColorWheel', True):
            cur_key = str(
                getattr(self, '_current_module', cfg.get('colorSpaceModule', 'hsv'))
            ).lower()
            cur_pid = registry.wheel_panel_id(cur_key)
            if cur_pid in hidden and flip.member_for(source, cur_pid) != flip.WHEEL:
                for key in workspace_layout(self).tabs:
                    pid = registry.wheel_panel_id(key)
                    if pid in hidden:
                        continue
                    if pid in assigned or cur_pid not in assigned:
                        apply_module = getattr(self, "_apply_module", None)
                        if callable(apply_module):
                            apply_module(key)
                        else:
                            self._current_module = key
                            cfg['colorSpaceModule'] = key
                        break
        wheel_enabled = _cfg_flag(self, "showColorWheel", True)
        lab_enabled = _cfg_flag(self, "showLabVisualizer", True)
        if not flip.picker_can_replace_masked(getattr(self, 'cfg', {}), on_lab=stack.currentIndex() == 1):
            return
        if not wheel_enabled and lab_enabled:
            if stack.currentIndex() != 1:
                stack.setCurrentIndex(1)
                sync_lab_color(self)
        elif wheel_enabled and not lab_enabled:
            if stack.currentIndex() != 0:
                stack.setCurrentIndex(0)
            wheel = getattr(self, "color_wheel", None)
            if wheel is not None:
                r, g, b = getattr(self, "current_rgb", (255, 255, 255))
                try:
                    wheel_rgb = wheel.get_color()
                except (AttributeError, RuntimeError):
                    wheel_rgb = None
                if wheel_rgb != (r, g, b):
                    set_color = getattr(wheel, "set_color", None)
                    if callable(set_color):
                        set_color(r, g, b, block_signals=True)

    def _docked_top_picker_tab(self) -> tuple[str, str] | None:
        """Return the lone top-anchored picker's tab, or None.

        A picker docked at the very top of ``panel_host`` while the primary
        stack is collapsed has no tab strip of its own. Show a read-only header
        tab for it in both normal and edit modes so switching faces keeps the
        top tab strip, height, and vertical rhythm identical to a primary wheel.
        """
        pdrop = getattr(self, "picker_drop", None)
        if (pdrop is not None
                and callable(getattr(pdrop, "has_any_docks", None))
                and pdrop.has_any_docks()):
            return None
        host = getattr(self, "panel_host", None)
        if host is None:
            return None
        visible_panels = getattr(host, "visible_panels", None)
        if not callable(visible_panels):
            return None
        visible = tuple(visible_panels())
        if not visible:
            return None
        pickers = [
            pid for pid in visible
            if registry.is_wheel_panel(pid) or registry.is_lab_panel(pid)
        ]
        if len(pickers) != 1 or visible[0] != pickers[0]:
            return None
        pid = pickers[0]
        for entry in getattr(host, "_tabs", ()) or ():
            tabs = entry[0] if isinstance(entry, (tuple, list)) and entry else entry
            count_fn = getattr(tabs, "count", None)
            if not callable(count_fn) or count_fn() <= 1:
                continue
            pages = getattr(tabs, "_panel_pages", ()) or ()
            if any(
                pid == page or (
                    isinstance(page, (tuple, list, set, frozenset)) and pid in page
                )
                for page in pages
            ):
                return None
        if registry.is_lab_panel(pid):
            mode = registry.lab_panel_mode(pid)
            if mode in _LAB_VIZ_NAMES:
                return (mode, _LAB_VIZ_NAMES[mode])
            return None
        if registry.is_wheel_panel(pid):
            key = registry.wheel_panel_key(pid)
            if key in _MODULE_NAMES:
                return (key, _MODULE_NAMES[key])
        return None

    def _sync_wheel_grip(self) -> None:
        """Show the grip strip for the docked wheel page or docked LAB page."""
        grip = getattr(self, "wheel_grip_bar", None)
        if grip is None:
            return
        cfg = getattr(self, "cfg", {})
        stack = getattr(self, "stack", None)
        on_wheel = stack is not None and stack.currentIndex() == 0
        on_lab = stack is not None and stack.currentIndex() == 1
        active = str(getattr(self, "_current_module", "hsv")).lower()
        lab_visible = (on_lab and _cfg_flag(self, "showLabVisualizer", True)
                       and getattr(self, "pane_lab", None) is not None
                       and self.pane_lab.isVisible())
        show = (bool(cfg.get("panelDrag", False))
                and ((on_wheel and _cfg_flag(self, "showColorWheel", True)
                      and active in self._wheel_visible_keys())
                     or lab_visible))
        if show:
            if on_lab:
                mode = str(cfg.get("visualizerMode", "lab")).lower()
                grip.panel_id = registry.lab_panel_id(mode)
                grip.set_title("OKLab" if mode == "oklab" else "LAB")
            else:
                grip.panel_id = registry.wheel_panel_id(active)
                grip.set_title(_MODULE_NAMES.get(active, active.upper()))
        grip.setVisible(show)
        gap = getattr(self, "picker_top_gap", None)
        if gap is not None:
            tab_bar = getattr(self, "picker_tab_bar", None)
            show_tabs = tab_bar is not None and not tab_bar.isHidden()
            docked_edit = (
                bool(cfg.get("panelDrag", False))
                and getattr(self, "_picker_tab_source", None) == "docked"
            )
            gap.setVisible((show or docked_edit) and show_tabs)

    def _sync_picker_tab_bar(self) -> bool:
        """Populate and show/hide the top tabs for the current picker page."""
        # Enforce the orthogonal page constraints before reading the index:
        # a disabled page must never keep the stack (or the bar) on it.
        constraints = getattr(self, "_sync_picker_view_constraints", None)
        if callable(constraints):
            constraints()
        tab_bar = getattr(self, "picker_tab_bar", None)
        if tab_bar is None:
            return False
        cfg = getattr(self, "cfg", {})
        stack = getattr(self, "stack", None)
        on_lab = stack is not None and stack.currentIndex() == 1
        items = []
        active_key = ""
        if on_lab:
            if _cfg_flag(self, "showLabVisualizer", True):
                # LAB/OKLab tabs follow the same ownership rules as wheels.
                visible_modes = self._lab_visible_keys()
                active_key = str(cfg.get("visualizerMode", "lab")).lower()
                if active_key not in visible_modes and visible_modes:
                    if (hasattr(self, "set_lab_visualizer_mode")
                            and not getattr(self, "_syncing_lab_mode", False)):
                        self._syncing_lab_mode = True
                        try:
                            self.set_lab_visualizer_mode(visible_modes[0])
                        finally:
                            self._syncing_lab_mode = False
                        visible_modes = self._lab_visible_keys()
                        active_key = str(cfg.get("visualizerMode", "lab")).lower()
                    if active_key not in visible_modes and visible_modes:
                        active_key = visible_modes[0]
                elif active_key not in _LAB_VIZ_NAMES:
                    active_key = visible_modes[0] if visible_modes else "lab"
                items = [(k, _LAB_VIZ_NAMES[k]) for k in visible_modes]
            else:
                items = []
        else:
            visible = self._sync_wheel_stack()
            active_key = str(
                getattr(self, "_current_module", cfg.get("colorSpaceModule", "hsv"))
            ).lower()
            if active_key not in visible and visible:
                # The active module was floated or switched off: follow the
                # first page that is still docked. _apply_module is re-entrant
                # here only once — the second pass sees active in visible.
                if hasattr(self, "_apply_module"):
                    self._apply_module(visible[0])
                    visible = self._wheel_visible_keys()
                    active_key = str(getattr(self, "_current_module", "hsv")).lower()
            if active_key not in visible and visible:
                active_key = visible[0]
            items = [(k, _MODULE_NAMES[k]) for k in visible]
        show_tabs = bool(primary_config(self).get("showModuleSwitchButton", True))
        return_strip = (
            show_tabs
            and not items
            and bool(cfg.get("panelDrag"))
            and (
                (not on_lab and _cfg_flag(self, "showColorWheel", True)
                 and self._host_owned_wheel())
                or (on_lab and bool(cfg.get("showLabVisualizer", True))
                    and self._host_owned_lab())
            )
        )
        if items:
            self._picker_tab_source = "lab" if on_lab else "wheel"
        elif return_strip:
            self._picker_tab_source = "return"
        elif show_tabs:
            docked_tab = self._docked_top_picker_tab()
            if docked_tab is not None:
                items = [docked_tab]
                active_key = docked_tab[0]
                self._picker_tab_source = "docked"
            else:
                self._picker_tab_source = "none"
        else:
            self._picker_tab_source = "none"
        tab_bar.set_tabs(items, active_key)
        show_bar = show_tabs and (bool(items) or return_strip)
        tab_bar.set_return_hint(return_strip)
        was_visible = not tab_bar.isHidden()
        tab_bar.setVisible(show_bar)
        self._sync_wheel_grip()
        self._sync_main_picker_visibility()
        return was_visible != (not tab_bar.isHidden())

    def _host_owned_wheel(self) -> bool:
        # Edge drops can remove a wheel from the tab candidates. Look at
        # mounted widgets, not saved slots that might belong to floats.
        docks = getattr(self, "picker_drop", None)
        hosts = docks.all_docked_hosts() if docks else (getattr(self, "panel_host", None),)
        return any(registry.is_wheel_panel(pid) for host in hosts if host is not None
                   for pid in host.mounted_panels())

    def _host_owned_lab(self) -> bool:
        docks = getattr(self, "picker_drop", None)
        all_hosts = getattr(docks, "all_docked_hosts", None)
        if callable(all_hosts):
            hosts = all_hosts()
        else:
            host = getattr(self, "panel_host", None)
            hosts = (host,) if host is not None else ()
        return any(registry.is_lab_panel(pid) for host in hosts if host is not None
                   for pid in host.mounted_panels())

    def _sync_main_picker_visibility(self) -> None:
        """When every wheel page is docked elsewhere, collapse the blank top.

        Dragging all colour pages into the slider host or into floating
        windows used to leave an empty square at the top of the main window.
        The picker is a view of the wheel pages, so when none are here it
        disappears; bringing one back restores it.
        """
        stack = getattr(self, "stack", None)
        if stack is None:
            return
        on_lab = stack.currentIndex() == 1
        wheel_enabled = _cfg_flag(self, "showColorWheel", True)
        lab_enabled = _cfg_flag(self, "showLabVisualizer", True)
        cfg = getattr(self, "cfg", {}) or {}
        show = (
            (on_lab and lab_enabled and bool(self._lab_visible_keys()))
            or (not on_lab and wheel_enabled and bool(self._wheel_visible_keys()))
        )
        container = getattr(self, "picker_tab_container", None)
        preview = getattr(self, "preview_box", None)
        tab_bar = getattr(self, "picker_tab_bar", None)
        grip = getattr(self, "wheel_grip_bar", None)
        if not show:
            if not stack.isHidden():
                stack.hide()
            stack.setMinimumHeight(0)
            stack.setMaximumHeight(0)
            if container is not None:
                # If the pages live in another dock, keep the (empty) tab
                # strip as the drop target that brings them back. With all
                # pages floating there is nothing to drop on, so hide it.
                keep_container = (
                    tab_bar is not None
                    and not tab_bar.isHidden()
                    and (
                        getattr(self, "_picker_tab_source", None) == "docked"
                        or (not on_lab and wheel_enabled and self._host_owned_wheel())
                        or (on_lab and bool(cfg.get("showLabVisualizer", True))
                            and self._host_owned_lab())
                    )
                )
                container.setVisible(keep_container)
            if preview is not None:
                preview.hide()
        else:
            if stack.isHidden():
                stack.show()
                stack.setMaximumHeight(16777215)
            if preview is not None:
                pdrop = getattr(self, "picker_drop", None)
                center_ok = pdrop is None or pdrop.center_shows_picker()
                preview.setVisible(center_ok and primary_elements(self)["showPickerSwatches"])
            if container is not None:
                has_chrome = ((tab_bar is not None and not tab_bar.isHidden())
                              or (grip is not None and not grip.isHidden())
                              or (getattr(self, "picker_top_gap", None) is not None
                                  and not self.picker_top_gap.isHidden()))
                container.setVisible(has_chrome)
        pdrop = getattr(self, "picker_drop", None)
        sync_col = getattr(pdrop, "_sync_column_layout", None) if pdrop is not None else None
        if callable(sync_col):
            sync_col()
        sync_margins = getattr(self, "_sync_sliders_margins", None)
        if callable(sync_margins):
            sync_margins()
        sync_spacers = getattr(self, "_sync_band_spacers", None)
        if callable(sync_spacers):
            sync_spacers()
        guard = getattr(self, "_sync_empty_main_window_guard", None)
        if callable(guard):
            guard()
        self._adjust_content_height()

    def _on_picker_tab_changed(self, index: int) -> None:
        if getattr(self, "_picker_tab_source", None) == "docked":
            return
        tab_bar = getattr(self, "picker_tab_bar", None)
        if tab_bar is None or index < 0:
            return
        raw_key = tab_bar.tabData(index)
        if not raw_key:
            return
        key = str(raw_key).lower()
        stack = getattr(self, "stack", None)
        on_lab = stack is not None and stack.currentIndex() == 1
        if on_lab:
            if key == self.cfg.get("visualizerMode", "lab"):
                return
            self.set_lab_visualizer_mode(key)
        else:
            if key == getattr(self, "_current_module", None):
                return
            self._apply_module(key)
        # A click, wheel step or shortcut is a complete interaction. Update
        # the cards and the undo point before the next click, not at idle.
        if getattr(self, "_main_workspace_open", False):
            self.workspace_editor.changed()

    def _on_picker_tab_moved(self, _from_idx: int, _to_idx: int) -> None:
        if getattr(self, "_picker_tab_source", None) == "docked":
            return
        tab_bar = getattr(self, "picker_tab_bar", None)
        if tab_bar is None:
            return
        visible_keys = tab_bar.tab_keys()
        stack = getattr(self, "stack", None)
        on_lab = stack is not None and stack.currentIndex() == 1
        if on_lab:
            reorder_lab_tabs(
                self.cfg, visible_keys,
                active=str(self.cfg.get("visualizerMode", "lab")).lower())
        else:
            # A dragged background tab is now an explicitly requested page.
            if 0 <= _to_idx < len(visible_keys):
                self.ensure_wheel(visible_keys[_to_idx])
            reorder_wheel_tabs(self.cfg, visible_keys, active=getattr(self, "_current_module", "hsv"))
            self._sync_wheel_stack()
            self._sync_wheel_grip()
            if mounted(self, 'settings_sidebar') is not None and self.settings_sidebar.isVisible():
                self.settings_sidebar.notify_module_changed()
        self._schedule_module_config_save()
        # Reordering two background tabs doesn't emit currentChanged.
        if getattr(self, "_main_workspace_open", False):
            self.workspace_editor.changed()

    def _on_wheel_grip_dropped(self, panel_id: str, index: int) -> None:
        """Return a docked wheel to the picker or reorder an existing tab."""
        stack = getattr(self, "stack", None)
        if stack is None:
            return
        if registry.is_lab_panel(panel_id):
            pdrop = getattr(self, "picker_drop", None)
            show_lab = getattr(pdrop, "_show_lab", None)
            if callable(show_lab):
                show_lab(panel_id)
            else:
                enable_lab_tab(self.cfg, registry.lab_panel_mode(panel_id))
                workspace_show = getattr(self, "workspace_show_lab", None)
                if callable(workspace_show):
                    workspace_show(panel_id)
            return
        key = registry.wheel_panel_key(panel_id)
        tab_bar = getattr(self, "picker_tab_bar", None)
        if key is None or tab_bar is None or not workspace_layout(self).accepts_main_drop((panel_id,)):
            return
        from ui.panels import rearrange

        pdrop = getattr(self, "picker_drop", None)
        if stack.currentIndex() != 0:
            # LAB labels are not wheel indices. Use the same return path as
            # a card drop, after the drag loop releases the source grip.
            if (pdrop is not None and self.cfg.get('showColorWheel', True)
                    and any(h.widget_for(panel_id) is not None for h in pdrop.all_docked_hosts())):
                pdrop.defer_panel_drop(panel_id, rearrange.CENTER)
            return
        # Picker edge drops remove the tab; direct host drops only mask it.
        # Restore a missing tab via CENTER, but don't select an already enabled one.
        if (pdrop is not None and key not in (self.cfg.get("wheelModuleTabs") or ())
                and any(h.widget_for(panel_id) is not None for h in pdrop.all_docked_hosts())):
            pdrop.apply_panel_drop((panel_id,), rearrange.CENTER)
            return
        host = getattr(self, "panel_host", None)
        if host is not None:
            try:
                owned = host.widget_for(panel_id) is not None
            except RuntimeError:
                owned = False
            if owned:
                # It was dragged into the shared slider host. Dropping its
                # grip on the strip brings the page back to the picker.
                tree = host.tree()
                new_tree = rearrange.remove_panel(tree, panel_id)
                if new_tree != tree:
                    host.set_tree(new_tree)
                    record = getattr(self, "save_panel_layout", None)
                    if callable(record):
                        record(new_tree)
                    config.save_hotkey_config(self.cfg)
                    self.refresh_slider_visibility_and_order()
                    self._sync_picker_tab_bar()
                    queue_history(self)
                return
        if pdrop is not None and pdrop.owns_panel(panel_id):
            pdrop.remove_panel(panel_id)
            config.save_hotkey_config(self.cfg)
            self.refresh_slider_visibility_and_order()
            self._sync_picker_tab_bar()
            queue_history(self)
            return
        keys = tab_bar.tab_keys()
        if key not in keys:
            return
        keys.remove(key)
        index = max(0, min(int(index), len(keys)))
        keys.insert(index, key)
        reorder_wheel_tabs(self.cfg, keys, active=key)
        self._schedule_module_config_save()
        self._apply_module(key)
        if mounted(self, 'settings_sidebar') is not None and self.settings_sidebar.isVisible():
            self.settings_sidebar.notify_module_changed()

    def _float_active_wheel_page(self) -> bool:
        """Float the active picker page on explicit request from the menu."""
        stack = getattr(self, "stack", None)
        if stack is None:
            return False
        if stack.currentIndex() == 1:
            float_lab = getattr(self, "float_lab_view", None)
            pid = registry.lab_panel_id(self.cfg.get("visualizerMode"))
            return bool(float_lab(pid=pid)) if callable(float_lab) else False
        if stack.currentIndex() != 0:
            return False
        key = str(getattr(self, "_current_module", "")).lower()
        if key not in getattr(self, "wheel_panels", {}):
            return False
        float_wheel = getattr(self, "float_wheel_module", None)
        if not callable(float_wheel):
            return False
        return bool(float_wheel(key))

    def _show_wheel_grip_menu(self, _panel_id=None, global_pos=None) -> None:
        """Right-click on the wheel grip: the same shortcuts as sliders."""
        from PyQt6.QtWidgets import QMenu
        popup = QMenu(self)
        from core import i18n
        float_action = popup.addAction(i18n.tr("新建浮窗"))
        stack = getattr(self, "stack", None)
        on_lab = stack is not None and stack.currentIndex() == 1
        reset_action = None if on_lab else popup.addAction(i18n.tr("复位色图标签顺序"))
        picked = popup.exec(global_pos) if global_pos is not None else popup.exec()
        if picked == float_action:
            self.create_floating_workspace()
        elif reset_action is not None and picked == reset_action:
            self.cfg["wheelModuleOrder"] = list(_MODULE_ORDER)
            self.cfg["wheelModuleTabs"] = list(_MODULE_ORDER)
            self._schedule_module_config_save()
            self._sync_picker_tab_bar()

    def _sync_floating_wheel_chrome(self) -> None:
        """Push preview visibility/theme changes into open colour-map windows."""
        chrome = getattr(self, "_floating_chrome", None)
        for page in decorated_wheels(self):
            try:
                page.apply_visibility_defaults()
                if chrome is not None:
                    page.apply_chrome(chrome)
            except RuntimeError:
                continue
        for lab_page in standalone_lab_pages(self):
            try:
                lab_page.sync_from_owner()
                if chrome is not None:
                    lab_page.apply_chrome(chrome)
            except (RuntimeError, AttributeError):
                continue

    def set_lab_visualizer_mode(self, mode: str) -> None:
        """Switch the LAB visualizer between 'lab' and 'oklab'."""
        mode = "oklab" if str(mode).lower() == "oklab" else "lab"
        self.cfg["visualizerMode"] = mode
        self._schedule_module_config_save()
        if hasattr(self, "lab_square"):
            self.lab_square.set_render_mode(mode)
            sync_lab_color(self)
            lab_slider_column = getattr(self, "lab_slider_column", None)
            if (lab_slider_column is not None and lab_slider_column.isVisible()
                    and hasattr(self, "_schedule_lab_gamut_range")):
                self._schedule_lab_gamut_range(50)
        sync_lab = getattr(self, "_sync_floating_lab_settings", None)
        if callable(sync_lab):
            sync_lab()
        if not registry.LAB_PANELS.keys().isdisjoint(self.cfg.get(PICKER_OPTIONS, {})):
            PickerActionsMixin._apply_lab_appearance(self)
            self.update_mode_buttons_visibility()
            self._sync_lab_lightness_bar()
            self._sync_ringless_mode()
            self._refit_preview_box()
            self._update_lab_avoid()
        else:
            sync_tabs = getattr(self, "_sync_picker_tab_bar", None)
            if callable(sync_tabs):
                sync_tabs()
        self._sync_settings_sidebar_lab_controls()
        self.update()

    def _apply_lab_appearance(self):
        cfg = lab_config(self.cfg)
        if hasattr(self, "lab_square"):
            self.lab_square.set_shape(cfg.get("labViewShape", "square"))
            self.lab_square.set_harmony_mode(cfg.get("labHarmonyMode", "analogous"))
            self._update_lab_shape_button()
            self._update_lab_harmony_button()
        if hasattr(self, "pane_lab"):
            self.pane_lab.set_show_checkerboard(cfg.get("showLabCheckerboard", True))

    def _sync_floating_lab_settings(self) -> None:
        sync_docked_lab_settings(self)
        # A shared window composes its title from all its panels. Refresh it
        # once, after every page has resolved its own (possibly locked) mode.
        windows = {}
        for lab_page in floating_lab_pages(self):
            try:
                lab_page.sync_lab_settings()
                lab_page._sync_lab_from_owner()
                window = lab_page.window()
                mode = getattr(lab_page.lab_square, "render_mode", "lab")
                title = "OKLab" if mode == "oklab" else "LAB"
                windows[id(window)] = (window, title if id(window) not in windows else None)
            except (RuntimeError, AttributeError):
                continue
        for window, title in windows.values():
            try:
                if len(getattr(window, "panel_ids", ()) or ()) > 1:
                    title = None
                if title is not None and getattr(window, "_title_override", None) == title:
                    continue
                window._title_override = title
                window._update_window_title()
            except (RuntimeError, AttributeError):
                continue

    def _init_lab_toggle_buttons(self):
        """Create the LAB pane shape toggle + harmony-mode menu buttons.

        Both are optional floating buttons on ``pane_lab`` (left of the
        existing wheel/LAB toggle) and are only visible on the LAB pane.
        """
        self.btn_lab_shape = PickerIconButton("□", self.pane_lab, icon_kind="lab:square")
        self.btn_lab_shape.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_lab_shape.setToolTip("切换 LAB 视图形状 (方形 / 圆形)")
        self.btn_lab_shape.clicked.connect(self.toggle_lab_view_shape)
        self.btn_lab_shape.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_lab_shape.setObjectName("ModuleButton")
        self.pane_lab.set_module_button(self.btn_lab_shape)

        self.btn_lab_harmony = QPushButton("和", self.pane_lab)
        self.btn_lab_harmony.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_lab_harmony.setToolTip("LAB 调和模式")
        self.btn_lab_harmony.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_lab_harmony.setObjectName("ModuleButton")
        self._lab_harmony_menu = QMenu(self.btn_lab_harmony)
        for mode, label in HARMONY_MODE_NAMES.items():
            action = self._lab_harmony_menu.addAction(label)
            action.triggered.connect(
                lambda _checked=False, m=mode: self.set_lab_harmony_mode(m))
        self.btn_lab_harmony.setMenu(self._lab_harmony_menu)
        self.pane_lab.set_extra_button(self.btn_lab_harmony)

        self._update_lab_shape_button()
        self._update_lab_harmony_button()

    def _sync_settings_sidebar_lab_controls(self):
        """Keep the settings dialog's LAB combos in sync after an on-pane toggle."""
        sidebar = mounted(self, 'settings_sidebar')
        if sidebar is not None and sidebar.isVisible():
            sidebar.notify_lab_settings_changed()

    def toggle_lab_view_shape(self):
        """Switch the existing LAB a*b* plane between square and circulant disc."""
        current = lab_config(self.cfg).get("labViewShape", "square")
        new_shape = "disc" if current != "disc" else "square"
        pid = registry.lab_panel_id(self.cfg.get("visualizerMode"))
        self.cfg.update(picker_changes(self.cfg, pid, labViewShape=new_shape))
        config.save_hotkey_config(self.cfg)
        self.lab_square.set_shape(new_shape)
        self._sync_lab_lightness_bar()
        if primary_config(self).get("hideHueRing", False):
            self._sync_ringless_mode()
        else:
            self._refit_preview_box()
        sync_lab = getattr(self, "_sync_floating_lab_settings", None)
        if callable(sync_lab):
            sync_lab()
        self._update_lab_shape_button()
        self._sync_settings_sidebar_lab_controls()
        self.update()

    def set_lab_harmony_mode(self, mode: str):
        """Apply a colour-harmony preset (complementary/split/analogous/...)."""
        if mode not in HARMONY_MODE_NAMES:
            mode = "analogous"
        pid = registry.lab_panel_id(self.cfg.get("visualizerMode"))
        self.cfg.update(picker_changes(self.cfg, pid, labHarmonyMode=mode))
        config.save_hotkey_config(self.cfg)
        self.lab_square.set_harmony_mode(mode)
        sync_lab = getattr(self, "_sync_floating_lab_settings", None)
        if callable(sync_lab):
            sync_lab()
        self._update_lab_harmony_button()
        self._sync_settings_sidebar_lab_controls()
        self.update()

    def _update_lab_shape_button(self):
        if not hasattr(self, "btn_lab_shape") or not hasattr(self, "lab_square"):
            return
        is_disc = getattr(self.lab_square, "shape", "square") == "disc"
        self.btn_lab_shape.setText("◯" if is_disc else "□")
        if hasattr(self.btn_lab_shape, "set_icon_kind"):
            self.btn_lab_shape.set_icon_kind("lab:disc" if is_disc else "lab:square")
        self.btn_lab_shape.setToolTip(
            "切换 LAB 视图形状 (方形 / 圆形)" if not is_disc else "切换 LAB 视图形状 (圆形 / 方形)")

    def _update_lab_harmony_button(self):
        if not hasattr(self, "btn_lab_harmony") or not hasattr(self, "cfg"):
            return
        mode = lab_config(self.cfg).get("labHarmonyMode", "analogous")
        label = HARMONY_MODE_NAMES.get(mode, "近似")
        if hasattr(self, "btn_lab_harmony"):
            char = label[0] if label else "和"
            self.btn_lab_harmony.setText(char)
            self.btn_lab_harmony.setToolTip(f"LAB 调和模式: {label} (点击切换)")

    def _update_module_button_label(self):
        if hasattr(self, "btn_module"):
            name = {"hsv": "◉", "vhsv": "◩", "hls": "△", "rgb": "■", "lch": "◈"}.get(self._current_module, "◉")
            self.btn_module.setText(name)
            if hasattr(self.btn_module, "set_icon_kind"):
                self.btn_module.set_icon_kind(f"module:{self._current_module}")
            self.btn_module.setToolTip(f"模块: {_MODULE_NAMES.get(self._current_module, 'HSV')} (点击切换)")

    def _update_sv_lock_button(self) -> None:
        sv_lock = getattr(self, "sv_lock", None)
        if sv_lock is None:
            return
        from core import i18n
        from ui.sv_lock import SV_LOCK_SPACE_LABELS, sun_lock_hint

        space_label = SV_LOCK_SPACE_LABELS.get(sv_lock.space, sv_lock.space.upper())
        state_text = i18n.tr("已开启") if sv_lock.enabled else i18n.tr("已关闭")
        title = i18n.tr("太阳锁{state}（{space}）", space=space_label, state=state_text)
        tip = f"{title}\n{sun_lock_hint(sv_lock.space)}"
        btn = getattr(self, "btn_sv_lock", None)
        if btn is not None:
            btn.blockSignals(True)
            btn.setChecked(bool(sv_lock.enabled))
            btn.blockSignals(False)
            btn.setToolTip(tip)
            btn.update()
        swatch_bar = mounted(self, "swatch_bar")
        if swatch_bar is not None:
            swatch_bar.set_sv_lock_state(bool(sv_lock.enabled), tip)
        for page in decorated_wheels(self):
            sync_fn = getattr(page, "sync_sv_lock", None)
            if callable(sync_fn):
                try:
                    sync_fn()
                except RuntimeError:
                    continue

    def toggle_sv_lock(self) -> None:
        sv_lock = getattr(self, "sv_lock", None)
        if sv_lock is None:
            return
        current_color = getattr(getattr(self, "color_state", None), "current", None)
        sv_lock.set_enabled(not sv_lock.enabled, current_color)
        if hasattr(self, "cfg") and isinstance(self.cfg, dict):
            self.cfg["svLockEnabled"] = bool(sv_lock.enabled)
            sched = getattr(self, "_schedule_module_config_save", None)
            if callable(sched):
                sched()
            else:
                config.save_hotkey_config(self.cfg)
        self._update_sv_lock_button()
        self._refresh_oklch_lock_mode()
        for target_btn in [
            getattr(self, "btn_sv_lock", None),
            getattr(mounted(self, "swatch_bar"), "btn_sv_lock", None),
            *(getattr(page, "sv_lock_btn", None) for page in decorated_wheels(self)),
        ]:
            pulse_fn = getattr(target_btn, "trigger_pulse", None)
            if callable(pulse_fn):
                try:
                    pulse_fn("#f0ad4e")
                except RuntimeError:
                    continue

    def _sync_wheel_compare(self):
        compare = getattr(self, 'color_compare', None)
        if compare is not None:
            compare.set_enabled(compare_in_use(self.cfg))
            self.preview_box.set_compare_enabled(primary_elements(self)['showColorCompare'])
            self._sync_preview_compare(animate=False)

    def update_mode_buttons_visibility(self):
        sync_constraints = getattr(self, "_sync_picker_view_constraints", None)
        if callable(sync_constraints):
            sync_constraints()
        idx = self.stack.currentIndex()
        cfg = primary_config(self)
        show_module = cfg.get("showModuleSwitchButton", True)
        effective_lab_toggle = offers_lab_switch(cfg, self)
        elements = primary_elements(self)
        preview = getattr(self, 'preview_box', None)
        if hasattr(preview, 'set_compare_enabled'):
            preview.set_compare_enabled(elements['showColorCompare'])
        if preview is not None:
            preview.position_mode = cfg.get("previewBoxPosition", "top-left")
        show_lab_shape_btn = cfg.get("showLabShapeButton", True)
        show_lab_harmony_btn = cfg.get("showLabHarmonyButton", True)
        if hasattr(self, "pane_wheel"):
            has_mod_btn = hasattr(self, "btn_module") and self.btn_module is not None
            self.pane_wheel.set_module_slot_reserved(show_module if has_mod_btn else False)
        _sync_tabs = getattr(self, "_sync_picker_tab_bar", None)
        if callable(_sync_tabs):
            _sync_tabs()
        if hasattr(self, "pane_lab"):
            # The LAB pane keeps its shape toggle + harmony menu visible even
            # when the wheel module button is hidden, so always reserve the slot.
            self.pane_lab.set_module_slot_reserved(True)
        if idx == 0:
            if hasattr(self, 'btn_mode_wheel'):
                self.btn_mode_wheel.setVisible(effective_lab_toggle)
                if effective_lab_toggle:
                    self.btn_mode_wheel.raise_()
            if hasattr(self, 'btn_mode_lab'):
                self.btn_mode_lab.hide()
            # Module button only visible in wheel pane
            if hasattr(self, 'btn_module'):
                self.btn_module.setVisible(show_module)
                if show_module:
                    self.btn_module.raise_()
            for _btn in ("btn_lab_shape", "btn_lab_harmony"):
                if hasattr(self, _btn):
                    getattr(self, _btn).hide()
        else:
            if hasattr(self, 'btn_mode_lab'):
                self.btn_mode_lab.setVisible(effective_lab_toggle)
                if effective_lab_toggle:
                    self.btn_mode_lab.raise_()
            if hasattr(self, 'btn_mode_wheel'):
                self.btn_mode_wheel.hide()
            if hasattr(self, 'btn_module'):
                self.btn_module.hide()
            # LAB pane's shape toggle + harmony menu follow their own settings.
            if hasattr(self, 'btn_lab_shape'):
                self.btn_lab_shape.setVisible(show_lab_shape_btn)
                if show_lab_shape_btn:
                    self.btn_lab_shape.raise_()
            if hasattr(self, 'btn_lab_harmony'):
                self.btn_lab_harmony.setVisible(show_lab_harmony_btn)
                if show_lab_harmony_btn:
                    self.btn_lab_harmony.raise_()

        show_readout = elements["showColorValueReadout"]
        pdrop = getattr(self, "picker_drop", None)
        picker_showing = (
            (pdrop is None or pdrop.center_shows_picker())
            and hasattr(self, "stack")
            and not self.stack.isHidden()
        )
        btn_sv_lock = getattr(self, "btn_sv_lock", None)
        if btn_sv_lock is not None:
            show_sv_lock = (
                elements["showSvLockButton"]
                and picker_showing
                and idx == 0
            )
            if hasattr(self, "pane_wheel") and hasattr(self.pane_wheel, "set_ringless_extra_visible"):
                self.pane_wheel.set_ringless_extra_visible(show_sv_lock)
            else:
                btn_sv_lock.setVisible(show_sv_lock)
            if show_sv_lock and not btn_sv_lock.isHidden():
                btn_sv_lock.raise_()
        # Re-pack the visible button cluster after every visibility change so
        # a lone toggle always lands on the outermost edge.
        if hasattr(self, "pane_wheel"):
            self.pane_wheel.set_readout_enabled(show_readout and picker_showing and idx == 0)
            self.pane_wheel._reposition_mode_button()
        if hasattr(self, "pane_lab"):
            self.pane_lab.set_readout_enabled(show_readout and picker_showing and idx == 1)
            self.pane_lab._reposition_mode_button()
        place_sv = getattr(self, "_place_sv_lock_button", None)
        if callable(place_sv) and not primary_config(self).get("hideHueRing", False):
            place_sv()
        sync_ro = getattr(self, "_sync_readout_clearance", None)
        if callable(sync_ro):
            sync_ro()
        swatch_bar = mounted(self, "swatch_bar")
        if swatch_bar is not None:
            bar = bar_elements(self.cfg)
            swatch_bar.set_controls_visibility(
                show_sv_lock=bar["showSvLockButton"],
                show_readout=bar["showColorValueReadout"],
            )

    @editable
    def _on_readout_mode_changed(self, mode: str) -> None:
        """Persist the inline numeric readout format and sync all panes."""
        self.cfg["colorValueReadoutMode"] = mode
        config.save_hotkey_config(self.cfg)
        iter_ro = getattr(self, "_iter_readouts", None)
        readouts = iter_ro() if callable(iter_ro) else (
            getattr(self, "readout_wheel", None),
            getattr(self, "readout_lab", None),
        )
        for ro in readouts:
            if ro is not None:
                ro.set_mode(mode, emit=False)
        for pane_attr in ("pane_wheel", "pane_lab"):
            pane = getattr(self, pane_attr, None)
            if pane is not None:
                pane._reposition_mode_button()
        for wpage in decorated_wheels(self):
            place = getattr(wpage, "_place_overlays", None)
            if callable(place):
                place()

    def toggle_lab_global(self):
        """Only the main picker owns a wheel/LAB stack."""
        both_enabled = (_cfg_flag(self, "showColorWheel", True)
                        and _cfg_flag(self, "showLabVisualizer", True))
        both_enabled = both_enabled or flip.picker_pair(getattr(self, 'cfg', {})) is not None
        if both_enabled:
            self.toggle_picker_mode()

    def toggle_wheel_tab_global(self) -> None:
        """Advance wheel/LAB tabs globally across main picker and opted-in floats."""
        bar = getattr(self, "picker_tab_bar", None)
        stack = getattr(self, "stack", None)
        if (bar is not None and stack is not None
                and not stack.isHidden() and bar.isVisible() and bar.count() >= 2):
            bar.advance_tab()
        unique_fn = getattr(self, "_unique_floating_windows", None)
        classify_fn = getattr(self, "_classify_floating_window", None)
        advance_fn = getattr(self, "_advance_floating_window_tabs", None)
        if callable(unique_fn) and callable(classify_fn) and callable(advance_fn):
            for win_obj in unique_fn():
                if getattr(win_obj, "_visibility_suppressed", False) is True:
                    continue
                win_id = getattr(win_obj, "panel_id", "")
                pages, planes, sliders = classify_fn(win_obj)
                if not offers_picker_tabs(pages, planes, sliders):
                    continue
                if config.get_floating_window_hotkeys(self.cfg, win_id)["follow_global_wheel_tab"]:
                    advance_fn(win_obj)

    def toggle_slider_tab_global(self) -> None:
        """Advance slider/panel tab stacks globally across main host and opted-in floats."""
        advance_host_fn = getattr(self, "_advance_host_tabs", None)
        main_host = getattr(self, "panel_host", None)
        if callable(advance_host_fn) and main_host is not None:
            advance_host_fn(main_host)
        docks = getattr(self, "picker_drop", None)
        if docks is not None:
            if callable(advance_host_fn):
                for host in docks.side_tab_hosts():
                    advance_host_fn(host)
            docks.advance_tab(docks.center_tab_bar)
        unique_fn = getattr(self, "_unique_floating_windows", None)
        classify_fn = getattr(self, "_classify_floating_window", None)
        advance_fn = getattr(self, "_advance_floating_window_tabs", None)
        if callable(unique_fn) and callable(classify_fn) and callable(advance_fn):
            for win_obj in unique_fn():
                win_id = getattr(win_obj, "panel_id", "")
                _pages, _labs, slider_pids = classify_fn(win_obj)
                if not slider_pids:
                    continue
                if config.get_floating_window_hotkeys(self.cfg, win_id)["follow_global_slider_tab"]:
                    advance_fn(win_obj)

    def toggle_floating_window_tabs(self, window_id: str) -> bool:
        """Advance tab stack(s) inside the open floating window matching *window_id*."""
        find_fn = getattr(self, "_floating_hotkey_window_for", None)
        advance_fn = getattr(self, "_advance_floating_window_tabs", None)
        if callable(find_fn) and callable(advance_fn):
            win_obj = find_fn(window_id)
            if win_obj is not None and getattr(
                    win_obj, "_visibility_suppressed", False) is not True:
                return advance_fn(win_obj)
        return False

    def toggle_picker_mode(self):
        """Switch picker panes without re-running the full theme/layout pass."""
        cfg = getattr(self, 'cfg', {})
        active = (registry.lab_panel_id(cfg.get('visualizerMode')) if self.stack.currentIndex() == 1
                  else registry.wheel_panel_id(cfg.get('colorSpaceModule', 'hsv')))
        paired = flip.picker_pair(cfg, active=active)
        if paired is not None:
            self.workspace_flip(paired)
            return
        # A fixed pane is not a toggle: with only one view enabled the
        # wheel/LAB switch (button, local key, global key) is a no-op.
        if not (_cfg_flag(self, "showColorWheel", True)
                and _cfg_flag(self, "showLabVisualizer", True)):
            return
        new_index = (self.stack.currentIndex() + 1) % 2
        self.stack.setCurrentIndex(new_index)
        self.update_mode_buttons_visibility()
        # Only the page-local ringless geometry needs to move here. Re-running
        # apply_theme() would rebuild every slider stylesheet and gradient while
        # the user is only asking for a pane switch.
        self._sync_ringless_mode()
        lock_fn = getattr(self, "_lock_picker_stack_square", None)
        if callable(lock_fn):
            lock_fn()
        self._update_lab_avoid()
        if hasattr(self, '_sync_preview_compare'):
            self._sync_preview_compare(animate=False)
        if not primary_config(self).get("hideHueRing", False):
            refit = getattr(self, "_refit_preview_box", None)
            if callable(refit):
                refit()
        self.color_wheel.schedule_slice_prewarm(350)

        r, g, b = self.current_rgb
        if new_index == 1:  # LAB pane
            sync_lab_color(self)
            lab_slider_column = getattr(self, "lab_slider_column", None)
            if lab_slider_column is not None and lab_slider_column.isVisible():
                self._schedule_lab_gamut_range(50)
        else:  # Color wheel pane
            # The wheel already owns the exact state when the last source was
            # a wheel interaction. Avoid RGB?HSV re-quantization here: it can
            # shift hue slightly and evict the resident full-resolution slice.
            last_source = getattr(self, "_last_update_source", "")
            wheel_rgb = None
            get_color = getattr(self.color_wheel, "get_color", None)
            if callable(get_color):
                wheel_rgb = get_color()
            if last_source != "wheel" and wheel_rgb != (r, g, b):
                self.color_wheel.set_color(r, g, b, block_signals=True)
            else:
                self.color_wheel.update()
            sync_page = getattr(self, "_sync_wheel_page", None)
            if callable(sync_page):
                sync_page(self.color_wheel)
            if hasattr(self, "_schedule_lab_prerender"):
                self._schedule_lab_prerender(50)
        adjust = getattr(self, "_adjust_content_height", None)
        if callable(adjust):
            adjust()
        self.update()

    @editable
    def _show_settings_window(self, page_index: int | None = None):
        """Ensure the settings window exists and is shown (no-op if already up)."""
        if getattr(self, "_workspace_active", False):
            self.finish_all_workspaces()
        if not hasattr(self, 'settings_window') or self.settings_window is None:
            from ui.settings_window import SettingsWindow
            self.settings_window = SettingsWindow(self, self.settings_sidebar)
        if page_index is not None and hasattr(self.settings_sidebar, "nav"):
            self.settings_sidebar.nav.setCurrentRow(page_index)
        self.settings_sidebar.sync_from_main()
        if not self.settings_window.isVisible():
            self.settings_window.show_near_main_window()
        else:
            self.settings_window.raise_()

    @editable
    def toggle_settings_sidebar(self):
        window = getattr(self, 'settings_window', None)
        if window is not None and window.isVisible():
            window.hide()
        else:
            self._show_settings_window()
        # Sidebar show/hide events own the NOACTIVATE refresh for all entry points.

    def _schedule_module_layout_refresh(self):
        """Coalesce slider reordering and geometry work during rapid module clicks."""
        self._module_layout_refresh_pending = True
        if not self._module_layout_timer.isActive():
            self._module_layout_timer.start(0)

    def _flush_module_layout_refresh(self):
        if not self._module_layout_refresh_pending:
            return
        self._module_layout_refresh_pending = False
        self.refresh_slider_visibility_and_order()

    def _schedule_module_config_save(self):
        """Batch config writes so a click burst performs one disk write."""
        self._module_save_pending = True
        self._module_save_timer.start(120)
        queue_history(self)

    def _flush_module_config_save(self):
        if not self._module_save_pending:
            return
        self._module_save_pending = False
        config.save_hotkey_config(self.cfg)

    def _apply_module(self, module_name: str, *, initializing=False):
        """Apply a color-space module without blocking the click handler."""
        if module_name not in _MODULE_DEFS:
            module_name = "hsv"
        previous = getattr(self, "_current_module", None)
        self._current_module = module_name
        self.cfg["colorSpaceModule"] = module_name
        # Persist and reflow on coalesced timers: rapid clicks update the wheel
        # and button immediately, while one final layout pass handles the burst.
        if not initializing:
            self._schedule_module_config_save()
        # Switch the page's own wheel. Each module keeps a separate wheel so a
        # floating page does not have to share one with the docked view.
        wheel_mode = _MODULE_DEFS[module_name]["wheel"]
        ensure = getattr(self, 'ensure_wheel', None)
        panel = ensure(module_name) if callable(ensure) else getattr(self, "wheel_panels", {}).get(module_name)
        if panel is not None:
            self.color_wheel = panel.wheel
            self.color_wheel.set_wheel_mode(wheel_mode)
            sync_page = getattr(self, "_sync_wheel_page", None)
            if callable(sync_page):
                sync_page(self.color_wheel)
        else:
            self.color_wheel.set_wheel_mode(wheel_mode)
        self.color_wheel.schedule_slice_prewarm(350)
        if not initializing:
            self._schedule_module_layout_refresh()
        # Update module button label & the page stack
        self._update_module_button_label()
        sync_stack = getattr(self, "_sync_wheel_stack", None)
        if callable(sync_stack):
            sync_stack()
        _sync_tabs = getattr(self, "_sync_picker_tab_bar", None)
        if callable(_sync_tabs):
            _sync_tabs()
        if previous != module_name and hasattr(self, 'update_mode_buttons_visibility'):
            self.update_mode_buttons_visibility()
            self._sync_ringless_mode()
            self._refit_preview_box()
            self._sync_preview_compare(animate=False)
        # A tab switch changes which wheel is available to other windows.
        if getattr(self, '_float_editors', None) and not self._workspace_restoring:
            self._refresh_editor_libraries()
        # Notify sidebar if it's open
        if mounted(self, 'settings_sidebar') is not None and self.settings_sidebar.isVisible():
            self.settings_sidebar.notify_module_changed()

    def refresh_slider_visibility_and_order(self, defer: bool = False):
        """Re-assemble the slider column: order, visibility, height.

        This is the heaviest routine in the panel system — it re-mounts every
        panel through the host, re-saves the arrangement and runs the height
        policy. A gesture that moves several panels (a whole floating window
        dropped on the column, "float them all") used to call it once per
        panel, so one drop re-mounted the column eight times and wrote the
        config six times.

        With *defer* the work is coalesced into one pass on the next event
        loop turn: callers that are in the middle of a multi-panel gesture say
        so, and the pass that actually runs sees the final state. The result
        is identical, only the intermediate ones are skipped.
        """
        if defer:
            self._panel_refresh_pending = True
            timer = getattr(self, "_panel_refresh_timer", None)
            if timer is None:
                from PyQt6.QtCore import QTimer
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(self._run_panel_refresh)
                self._panel_refresh_timer = timer
            timer.start(0)
            return
        self._run_panel_refresh()

    def _flush_panel_refresh(self) -> None:
        """Run a coalesced pass now, if one is waiting."""
        if getattr(self, "_panel_refresh_pending", False):
            self._run_panel_refresh()

    def _run_panel_refresh(self, *, grips_only=False):
        # Tab, grip and panel visibility all affect the same height and swatch
        # placement. Only measure the settled layout, never intermediate states.
        nested = getattr(self, '_laying_out_panels', False)
        self._laying_out_panels = True
        try:
            self._refresh_panel_tree(grips_only=grips_only)
        finally:
            self._laying_out_panels = nested
        if not nested:
            # Resizing to the measured height can re-enter apply_layout. The
            # control state was already reconciled against this exact tree.
            self._panel_controls_current = True
            try:
                if grips_only:
                    # A synchronous height change already runs update_geometries
                    # in resizeEvent. Measure before laying out the old height.
                    old_size = self.size()
                    self._adjust_content_height()
                    if self.size() == old_size or getattr(self, '_dpi_transition', False):
                        self.update_geometries()
                else:
                    self.update_geometries()
                    self._adjust_content_height()
            finally:
                self._panel_controls_current = False
            sync_hist = getattr(self, "_sync_history_commit_mode", None)
            if callable(sync_hist):
                sync_hist()

    def _refresh_panel_tree(self, *, grips_only=False):
        self._panel_refresh_pending = False
        apply_vis = getattr(self, "apply_slider_channel_visibility", None)
        if callable(apply_vis):
            apply_vis()
        # Take the blocks out of whatever holds them; the panel host mounts
        # them again below (they were added by hand before the host existed).
        for group in config.SLIDER_GROUPS:
            self.sliders_layout.removeWidget(self.slider_containers[group])

        # Resolve the tree once. The renderer takes its order from the tree;
        # the list below only enumerates the containers to show or hide.
        groups = config.sorted_slider_groups(self.cfg)
        desired_visibility = slider_layout.visibility(self.cfg, getattr(self, "_current_module", "hsv"))
        title_bar = getattr(self, "title_bar", None)
        if hasattr(title_bar, 'face_buttons'):
            disabled = (self._main_face_disabled()
                        if callable(getattr(self, "_main_face_disabled", None)) else ())
            title_bar.face_buttons.set_groups(flip.groups(self.cfg), disabled=disabled)
        sync_grips = getattr(title_bar, "sync_panel_grips", None)
        if callable(sync_grips):
            sync_grips(bool(self.cfg.get("panelDrag", False)))
        host = getattr(self, "panel_host", None)
        placement = workspace_layout(self)
        mounted = None
        existing_saved = None
        if host is not None:
            flush = getattr(host, "flush_pending_split_resize", None)
            if callable(flush):
                flush()
            # A return from a float may target the primary slot now and a
            # column slot in the next preset. Never inherit the old host mask.
            host.set_floating_panels(placement.off_main, remount=False)
            # Grips first: switching drag mode re-mounts, so doing it after
            # set_tree would throw the fresh arrangement away and rebuild it.
            host.set_drag_enabled(bool(self.cfg.get("panelDrag", False)), remount=False)
            configure_tab_drops(self, host)
            existing_saved, mounted = column_plan(self, groups, desired_visibility)
            host.set_hidden_panels(self._disabled_slider_panel_ids(desired_visibility), remount=False)
            faces = flip.groups(self.cfg)
            if faces:
                # Picker groups are pinned on the board, not on the canvas.
                # Never let that priority override an explicit wheel/plane drop.
                pickers = registry.WHEEL_PANELS.keys() | registry.LAB_PANELS.keys()
                mounted = flip.arrange(mounted, faces, placement.floating.keys() | pickers)
            host.set_tree(mounted)
        # A locally edited float owns visibility even when the main color space changes.
        container = getattr(self, "sliders_container", None)
        local_ids = placement.local.union(placement.reserved)
        for g in groups:
            if registry.panel_id_for_group(g) in local_ids:
                continue
            visible = desired_visibility.get(g, True)
            cont = self.slider_containers[g]
            # Never show a parentless container or one stranded directly under
            # sliders_container when a panel_host manages layout: showing it
            # either spawns a top-level HWND at (0, 0) or paints it behind the
            # host at (0, 0).
            parent = cont.parentWidget()
            if host is not None and container is not None and parent is container:
                cont.hide()
            elif not visible or host is None or parent is not None:
                cont.setVisible(visible)
            if host is None:
                self.sliders_layout.addWidget(cont)

        # An empty column must take no room at all: with every panel torn
        # off — or with only switched-off groups left in it — its margins and
        # grips alone kept a band of nothing under the picker. "Empty" means
        # nothing the user can see, not just nothing mounted: the leftover
        # grey strip (with a dead 历史颜色 grip) after dragging the visible
        # groups out into their own window was exactly this.
        if container is not None and host is not None:
            visible = host.visible_panels()
            container.setVisible(bool(visible))

        pdrop = getattr(self, "picker_drop", None)
        if pdrop is not None:
            pdrop.sync_docks(remount=True)
            if host is not None:
                for g, visible in desired_visibility.items():
                    if registry.panel_id_for_group(g) in local_ids:
                        continue
                    cont = self.slider_containers[g]
                    parent = cont.parentWidget()
                    if container is not None and parent is container:
                        cont.hide()
                    elif parent is not None or not visible:
                        cont.setVisible(visible)

        if host is not None and container is not None:
            for cg_panel in (getattr(self, "color_group_panels", None) or {}).values():
                if cg_panel.parentWidget() is container:
                    cg_panel.hide()

        # Only persist when the user already had a saved arrangement for this
        # seed and reconciliation actually changed it (a panel appended, a
        # docked panel moved out). Writing unconditionally used to fabricate
        # "saved" layouts out of the derivation and overwrite the user's own.
        record = getattr(self, "save_panel_layout", None)
        if (callable(record) and existing_saved is not None
                and mounted is not None and mounted != existing_saved):
            record(mounted)

        refresh_floating = getattr(self, "refresh_floating_panels_settings", None)
        if callable(refresh_floating):
            refresh_floating()

        # Opening the editor changes only panelDrag. With a live picker tab
        # there is no return strip to create and no reason to reconstruct the
        # wheel stack or re-style all its buttons. Still reconcile the docks.
        if grips_only and getattr(self, '_picker_tab_source', None) in ('wheel', 'lab'):
            self._sync_wheel_grip()
            self._sync_main_picker_visibility()
        else:
            self.update_mode_buttons_visibility()

    def _slider_column_tree_for(self, groups):
        """Read the same resolved layout the host will mount."""
        return column_plan(self, groups, self._slider_group_visibility())[1]

    def _slider_groups_in_layout_order(self):
        """Slider group names in the order the panel arrangement places them.

        Falls back to the config helper when the panel model is unavailable
        (narrow test harnesses bind only a few MainWindow methods).
        """
        from ui.panels import registry

        tree = getattr(self, "panel_layout_tree", None)
        if not callable(tree):
            return config.sorted_slider_groups(self.cfg)
        placed = list(tree().panels())
        by_panel = {}
        for group in config.SLIDER_GROUPS:
            panel_id = registry.panel_id_for_group(group)
            by_panel[panel_id] = group
        ordered = [by_panel[pid] for pid in placed if pid in by_panel]
        # Anything the tree did not mention keeps its config position.
        for group in config.sorted_slider_groups(self.cfg):
            if group not in ordered:
                ordered.append(group)
        return ordered

    def zoom_ui(self, factor):
        w = docked_width(self, int(320 * factor))
        h = int(710 * factor)
        self._user_logical_width = w
        self._user_manual_height = h
        self.resize(w, h)
        self._adjust_content_height()

    def show_window_at_cursor(self):
        active = getattr(self, "_active_popup", None)
        if active is not None and active.window is self:
            self.dismiss_active_popup(restore_pos=False)
            # Promoting an already visible popup won't trigger showEvent.
            if getattr(self, "_user_hidden", False) and self.isVisible():
                self.set_floating_foreground_visible(True)
        self._user_hidden = False
        if callable(getattr(self, "isMinimized", None)) and self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        if self.cfg.get("lockWindowPosition", False):
            self.show()
            if callable(getattr(self, "raise_", None)):
                self.raise_()
            return
        from PyQt6.QtGui import QCursor
        from PyQt6.QtWidgets import QApplication
        cursor_pos = QCursor.pos()
        screen = QApplication.screenAt(cursor_pos)
        if not screen:
            screen = QApplication.primaryScreen()
        if screen is None:
            return
        geom = screen.availableGeometry()
        
        # Center the window around the cursor
        w, h = self.width(), self.height()
        x = cursor_pos.x() - w // 2
        y = cursor_pos.y() - h // 2
        
        # Keep window inside the available screen geometry
        x = max(geom.x(), min(x, geom.x() + geom.width() - w))
        y = max(geom.y(), min(y, geom.y() + geom.height() - h))
        
        self.move(x, y)
        self.show()
        if callable(getattr(self, "raise_", None)):
            self.raise_()

    def on_settings_saved(self):
        prev_wheel_enabled = PickerActionsMixin._is_wheel_enabled(self)
        prev_lab_enabled = PickerActionsMixin._is_lab_enabled(self)
        # A direct call is the explicit external-file reload entry point.
        # Sidebar notifications already refer to the live model.
        if not config.queued_writes_enabled() and (not callable(getattr(self, 'sender', None)) or self.sender() is None):
            loaded = config.load_hotkey_config()
            if loaded is not self.cfg:
                self.cfg.clear()
                self.cfg.update(loaded)
        from ui.picker_renderer import renderer
        renderer.configure(self.cfg.get("pickerRenderer", "auto"))
        from ui.panels import transitions as _transitions
        _transitions.set_animation_mode(self.cfg.get("uiAnimationMode", "standard"))
        if mounted(self, 'picker_overlay') is not None:
            self.picker_overlay.set_zoom(self.cfg.get("pickerZoom", 6))
            self.picker_overlay.set_sample_size(self.cfg.get("pickerSampleSize", 1))
            self.picker_overlay.set_shortcuts_hint_visible(
                self.cfg.get("pickerShowShortcutsHint", True)
            )
        self.update_hotkey_bindings()
        if hasattr(self, "title_bar"):
            self.title_bar.setVisible(self.cfg.get("showTitleBar", True))
        if hasattr(self, "tray_title_action"):
            self.tray_title_action.setChecked(self.cfg.get("showTitleBar", True))
        if hasattr(self, "tray_border_action"):
            self.tray_border_action.setChecked(self.cfg.get("showWindowBorder", True))

        # Update grayscale controller
        PickerActionsMixin._apply_grayscale_settings_from_cfg(self)

        # Update window flags dynamically
        self.update_window_flags()
        self.update_no_focus_policies()

        if getattr(self, "foreground_timer", None) is not None:
            self.refresh_foreground_tracker()

        # Restore visibility if onlyShowInCsp and hideOnPopupMenu are turned off while auto_hidden
        if not self.cfg.get("onlyShowInCsp", False) and not self.cfg.get("hideOnPopupMenu", False):
            if getattr(self, "auto_hidden", False) and not getattr(self, "_user_hidden", False):
                show_fn = getattr(self, "show", None)
                if callable(show_fn):
                    show_fn()
                self.auto_hidden = False
                sync_floating = getattr(self, "set_floating_foreground_visible", None)
                if callable(sync_floating):
                    sync_floating(True)
        
        # Update active software mode in thread
        mode = self.cfg.get("syncSoftware", "auto")
        if mode not in ("auto", "csp", "sai", "udm", "ps", "photocraft", "companion"):
            mode = "auto"
        if mode != "auto":
            switch_fn = getattr(self, "switch_sync_software_mode", None)
            if callable(switch_fn):
                switch_fn(mode)
            else:
                self.sync_thread.set_software_mode(mode)
        else:
            check_fg = getattr(self, "check_foreground_window", None)
            if callable(check_fg):
                check_fg()

        # Companion mode: show setup dialog if no saved session.
        # Do NOT prompt in legacy CSP memory mode ("csp") or in "auto" when
        # CSP is not running.
        active_m = getattr(self.sync_thread, "software_mode", None)
        should_prompt_companion = (
            mode == "companion"
            or (mode == "auto" and active_m == "companion" and is_csp_running())
        )
        if should_prompt_companion:
            c = getattr(self.sync_thread, "companion_sync", None)
            has_session = (getattr(c, "has_session", None) or getattr(c, "_has_session", None)) if c else None
            has_session_val = bool(has_session()) if callable(has_session) else False
            if c is not None and not getattr(c, "_connected", False) and not has_session_val:
                maybe_prompt = getattr(self, "maybe_prompt_companion_connection", None)
                if callable(maybe_prompt):
                    try:
                        maybe_prompt(require_csp_running=(mode == "auto"))
                    except TypeError:
                        maybe_prompt()
                else:
                    from PyQt6.QtCore import QTimer as _Qt
                    _Qt.singleShot(300, lambda: self._setup_companion_connection())

        # Update settings dialog variables in thread
        self.sync_thread.csp_version = self.cfg.get("cspVersion", "auto")
        self.sync_thread.sai2_version = self.cfg.get("sai2Version", "auto")
        self.sync_thread.sai2_panel_mode = self.cfg.get("sai2PanelMode", "auto")
        # SAI UI refresh is a single always-on full mode (core.sai2_ui_refresh
        # defaults to it); there is no config knob and nothing here overrides it.
        self.sync_thread.udm_version = self.cfg.get("udmVersion", "auto")
        setattr(self.sync_thread, "ps_version", self.cfg.get("psVersion", "auto"))
        self.sync_thread.update_versions()
        
        # Update follow mouse state
        self.follow_mouse_active = self.cfg.get("followMouseEnabled", False)
        
        PickerActionsMixin._apply_workspace_settings(self, prev_wheel_enabled, prev_lab_enabled)

    def _apply_workspace_settings(self, prev_wheel_enabled, prev_lab_enabled):
        # Workspace edits must not rebind global shortcuts, restart sync or open
        # software connection dialogs just to flip a module or preview a preset.
        # Apply color-space module (overrides legacy colorWheelMode/wheelMode)
        module = self.cfg.get("colorSpaceModule", self._current_module)
        module_changed = module != self._current_module
        if module_changed:
            self._apply_module(module)
        else:
            # Even if module didn't change, re-apply slider visibility in case
            # individual toggles were changed
            self.refresh_slider_visibility_and_order()

        for key, panel in getattr(self, "wheel_panels", {}).items():
            # In-place edits reach the canvas before the workspace is saved.
            panel.wheel.reload_config(picker_config(self.cfg, registry.wheel_panel_id(key)))

        # Update lab visualizer mode. The plane's own axis limit is owned by
        # LabSquare.set_render_mode (110.0 / 0.3); this used to also write a
        # "labVisualizerMaxVal" config key that nothing ever read and whose
        # oklab value (0.4) disagreed with the real limit.
        viz_mode = self.cfg.get("visualizerMode", "lab")
        if hasattr(self, 'lab_square'):
            old_viz_mode = getattr(self.lab_square, "render_mode", "lab")
            self.lab_square.set_render_mode(viz_mode)
            if old_viz_mode != viz_mode and hasattr(self, "current_rgb"):
                sync_lab_color(self)
                lab_slider_column = getattr(self, "lab_slider_column", None)
                if (lab_slider_column is not None and lab_slider_column.isVisible()
                        and hasattr(self, "_schedule_lab_gamut_range")):
                    self._schedule_lab_gamut_range(50)
        PickerActionsMixin._apply_lab_appearance(self)
        sync_lab = getattr(self, "_sync_floating_lab_settings", None)
        if callable(sync_lab):
            sync_lab()

        # Update module button / tab bar visibility
        if hasattr(self, 'btn_module'):
            show_btn = primary_config(self).get("showModuleSwitchButton", True)
            self.btn_module.setVisible(show_btn)
            self._update_module_button_label()
        PickerActionsMixin._sync_picker_view_constraints(self)
        _sync_tabs = getattr(self, "_sync_picker_tab_bar", None)
        if callable(_sync_tabs):
            _sync_tabs()
        sync_scope = getattr(self, "sync_floating_picker_visibility", None)
        if callable(sync_scope):
            sync_scope()

        readout_mode = self.cfg.get("colorValueReadoutMode", "rgb")
        iter_ro = getattr(self, "_iter_readouts", None)
        readouts = iter_ro() if callable(iter_ro) else (
            getattr(self, "readout_wheel", None),
            getattr(self, "readout_lab", None),
        )
        for ro in readouts:
            if ro is not None:
                ro.retranslate()
                ro.set_mode(readout_mode, emit=False)
        sv_lock = getattr(self, "sv_lock", None)
        if sv_lock is not None:
            previous_space = sv_lock.space
            sv_lock.set_space(
                self.cfg.get("svLockSpace", "oklch"),
                getattr(getattr(self, "color_state", None), "current", None),
            )
            self._update_sv_lock_button()
            if sv_lock.enabled and previous_space != sv_lock.space:
                self._update_oklch_hue_gradient()
        refresh_oklch = getattr(self, "_refresh_oklch_lock_mode", None)
        if callable(refresh_oklch):
            refresh_oklch()
        if module_changed:
            apply_vis = getattr(self, "apply_slider_channel_visibility", None)
            if callable(apply_vis):
                apply_vis()

        sync_hist = getattr(self, "_sync_history_commit_mode", None)
        if callable(sync_hist):
            sync_hist()

        update_vis = getattr(self, "update_mode_buttons_visibility", None)
        if callable(update_vis):
            update_vis()

        # Restore the wheel's visibility before broadcasting the previous colour.
        compare = getattr(self, "color_compare", None)
        if compare is not None:
            compare.set_enabled(compare_in_use(self.cfg))
            sync_cmp = getattr(self, "_sync_preview_compare", None)
            if callable(sync_cmp):
                sync_cmp(animate=True)

        self.preview_box.position_mode = primary_config(self).get("previewBoxPosition", "top-left")
        self.apply_theme()
        _sync_float = getattr(self, "_sync_floating_wheel_chrome", None)
        if callable(_sync_float):
            _sync_float()
        
        # Apply scaling zoom factor only if the target scale configuration has changed
        target_scale = self.cfg.get("uiScale", 100)
        if getattr(self, "current_ui_scale", 100) != target_scale:
            self.zoom_ui(target_scale / 100.0)
            self.current_ui_scale = target_scale
        else:
            self.update()
        # Reapply ringless layout after config/settings reload.
        # Mode OFF restores full ring/circles/bottom-right immediately.
        self._sync_ringless_mode()
        # A view that was just switched back on needs its rendered art and
        # its current colour immediately, not on the next unrelated repaint.
        if PickerActionsMixin._is_wheel_enabled(self) and not prev_wheel_enabled:
            wheel = getattr(self, "color_wheel", None)
            if wheel is not None:
                wheel.schedule_slice_prewarm(100)
                r, g, b = getattr(self, "current_rgb", (255, 255, 255))
                wheel.set_color(r, g, b, block_signals=True)
        if PickerActionsMixin._is_lab_enabled(self) and not prev_lab_enabled:
            schedule_lab = getattr(self, "_schedule_lab_prerender", None)
            if callable(schedule_lab):
                schedule_lab(50)
            sync_lab_color(self)
        update_lab_avoid = getattr(self, "_update_lab_avoid", None)
        if callable(update_lab_avoid):
            update_lab_avoid()
        # Windows already torn off must follow the no-focus setting too.
        refresh_focus = getattr(self, "refresh_floating_focus", None)
        if callable(refresh_focus):
            refresh_focus()
        refresh_floating = getattr(self, "refresh_floating_panels_settings", None)
        if callable(refresh_floating):
            refresh_floating()
        # Reset manual override on settings save so spacing/gap adjustments
        # immediately resize the window to match the new configuration.
        self._manual_height_override = False
        self._adjust_content_height()

    def _apply_ws_ex_noactivate(self, enabled: bool) -> None:
        """Add or remove WS_EX_NOACTIVATE on the native window.

        Qt's WindowDoesNotAcceptFocus is not always enough on Windows, so the
        extended style is forced directly and refreshed with SetWindowPos so
        the change takes effect immediately.
        """
        # Same treatment the floating panel windows need, so it lives in one
        # place now (ui/panels/floating.apply_no_activate): it skips windows
        # with no native handle yet, because at startup update_window_flags()
        # runs before WA_TranslucentBackground is set and creating winId()
        # too early would break transparency. showEvent() / WinIdChange re-applies it.
        from ui.panels.floating import apply_no_activate

        apply_no_activate(self, enabled)

    def _apply_ws_ex_appwindow(self, enabled: bool) -> None:
        """Add or remove WS_EX_APPWINDOW on the native window.

        Windows hides WS_EX_NOACTIVATE windows from the taskbar by default
        unless WS_EX_APPWINDOW is explicitly set.
        """
        from ui.panels.floating import apply_taskbar_appwindow

        apply_taskbar_appwindow(self, enabled)

    def _apply_win32_window_styles(self) -> None:
        """Sync native Win32 extended styles (no-activate & taskbar visibility)."""
        cfg = getattr(self, "cfg", {})
        self._apply_ws_ex_noactivate(bool(cfg.get("noFocusMode", False)))
        self._apply_ws_ex_appwindow(bool(cfg.get("showTaskbarIcon", False)))

    def update_window_flags(self):
        show_taskbar = bool(self.cfg.get("showTaskbarIcon", False))
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        if show_taskbar:
            flags |= Qt.WindowType.Window
        else:
            flags |= Qt.WindowType.Tool

        # No-focus mode is a global preference — keep it on even while the
        # settings UI is open.  Settings now live in their own top-level
        # SettingsWindow, so the main window never needs to accept focus on
        # its behalf.  Dropping NOACTIVATE here used to let the main window
        # grab Photoshop's foreground when it was clicked with settings open;
        # PS then closes and reopens its Wintab context, and the next stylus
        # stroke starts without pressure.
        no_focus = bool(self.cfg.get("noFocusMode", False))
        if no_focus:
            flags |= Qt.WindowType.WindowDoesNotAcceptFocus
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, no_focus)

        if self.windowFlags() != flags:
            was_visible = self.isVisible()
            self.setWindowFlags(flags)
            # Re-apply native extended styles before re-showing so Windows
            # sees WS_EX_APPWINDOW / WS_EX_NOACTIVATE on ShowWindow().
            self._apply_win32_window_styles()
            if was_visible:
                # Re-show without activating: this is a programmatic flag
                # refresh (e.g. opening settings while no-focus is enabled),
                # not a user-initiated show, so it must not steal focus.
                self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
                self.show()
                self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, no_focus)

        # Double safety: force WS_EX_NOACTIVATE / WS_EX_APPWINDOW via Win32 API.
        self._apply_win32_window_styles()

    def update_no_focus_policies(self):
        # Mirror update_window_flags(): the no-focus preference no longer
        # depends on settings visibility (settings own a separate window), so
        # the main window keeps refusing focus for Photoshop's sake.
        enabled = bool(self.cfg.get("noFocusMode", False))

        policy = Qt.FocusPolicy.NoFocus if enabled else Qt.FocusPolicy.StrongFocus

        # Prevent Qt from activating the top-level window when it is shown.
        # Combined with WS_EX_NOACTIVATE this keeps the drawing app focused
        # while the picker is used (无焦点取色模式).
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, enabled)

        self.setFocusPolicy(policy)
        for _wheel_panel in getattr(self, "wheel_panels", {}).values():
            _wheel_panel.wheel.setFocusPolicy(policy)
        if hasattr(self, 'color_wheel'):
            self.color_wheel.setFocusPolicy(policy)
        if hasattr(self, 'lab_square'):
            self.lab_square.setFocusPolicy(policy)
        if hasattr(self, 'lab_slider'):
            self.lab_slider.setFocusPolicy(policy)
        if hasattr(self, 'preview_box'):
            self.preview_box.setFocusPolicy(policy)
        
        if hasattr(self, 'slider_widgets'):
            for chan, (slider, val_label) in self.slider_widgets.items():
                slider.setFocusPolicy(policy)
            
        if hasattr(self, 'title_bar'):
            for btn in [self.title_bar.btn_settings, self.title_bar.btn_close, self.title_bar.btn_min]:
                btn.setFocusPolicy(policy)
