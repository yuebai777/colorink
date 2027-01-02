"""Live workspace editing. Only the real panel hosts ever own live widgets."""
from __future__ import annotations

from ui.lazy_views import notify_settings
from copy import deepcopy
from dataclasses import dataclass
from functools import cached_property

from PyQt6 import sip
from ui.window.exit_state import editable
from PyQt6.QtCore import QMimeData, QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QDrag
from PyQt6.QtWidgets import QApplication, QFrame

from core import config
from core.color_modules import (
    SLIDER_CHANNELS_KEY,
    enable_lab_tab,
    enable_wheel_tab,
    normalize_lab_visualizer_tabs,
    normalize_wheel_module_tabs,
    set_slider_channel_visible,
)
from ui.panels import drag as grip
from ui.panels import flip, layout_codec, rearrange, registry, store, tree, wheel_elements
from ui.panels.drag import PANEL_MIME, is_panel_drag_active
from ui.panels.placement import VIEW_KEYS as _VIEW_KEYS
from ui.panels.placement import visibility_key as _key
from ui.window.float_workspace import (
    FloatSession,
    FloatWorkspaceMixin,
    float_settings,
    sync_face_buttons,
)
from ui.window.lab_pages import sync_lab_color
from ui.window.panels_mixin import set_slider_tabs
from ui.window.placements import (
    docked_width,
    float_reservations,
    library_state,
    off_main_panels,
    undocked_width,
    workspace_layout,
)
from ui.workspace_float_pages import PRESETS_KEY
from ui.workspace_presets import PRESET_SETTINGS_KEYS, current_snapshot, preset_by_id, sync_preset_settings
from ui.workspace_theme import workspace_theme


def _clamp_main_window_rect(x: int, y: int, width: int, height: int) -> tuple[int, int, int, int]:
    """Keep the main window's title strip reachable across display topologies."""
    screens = QApplication.screens()
    if not screens:
        return int(x), int(y), int(width), int(height)
    x, y, width, height = int(x), int(y), int(width), int(height)
    strip_h = min(40, height)
    min_w = min(80, width)
    min_h = min(20, strip_h)
    top_strip = QRect(x, y, width, strip_h)

    for screen in screens:
        ag = screen.availableGeometry()
        hit = ag.intersected(top_strip)
        if hit.width() >= min_w and hit.height() >= min_h:
            return x, y, width, height

    best = None
    best_area = 0
    for screen in screens:
        hit = screen.availableGeometry().intersected(top_strip)
        area = max(0, hit.width()) * max(0, hit.height())
        if area > best_area:
            best_area = area
            best = screen
    if best is None:
        center = QPoint(x + width // 2, y + height // 2)
        best = QApplication.screenAt(center) or QApplication.primaryScreen() or screens[0]
    ag = best.availableGeometry()
    clamped_x = max(ag.left(), min(x, max(ag.left(), ag.right() - width + 1)))
    clamped_y = max(ag.top(), min(y, max(ag.top(), ag.bottom() - height + 1)))
    return clamped_x, clamped_y, width, height


@dataclass
class MainEdit:
    """One transaction per opening, independent of the reusable editor widget."""
    initial: tuple
    claimed: set[str]


class WorkspaceMixin(FloatWorkspaceMixin):
    _main_edit: MainEdit | None = None

    @property
    def _main_workspace_open(self):
        return self._main_edit is not None

    @cached_property
    def _float_editors(self):
        return {}

    @property
    def _workspace_active(self):
        return self._main_workspace_open or bool(self._float_editors)

    _workspace_restoring = False
    _workspace_dragging = False
    workspace_editor = None

    def library_state(self):
        return library_state(self)

    def workspace_visible(self, pid):
        return self.library_state().workspace_visible(pid)

    def workspace_floating(self, pid):
        return self.library_state().workspace_floating(pid)

    def module_locked(self, pid):
        return self.library_state().module_locked(pid)

    @property
    def face_modules(self):
        return registry.all_library_ids()

    @property
    def face_locked(self):
        state = self.library_state()
        return frozenset(p for p in self.face_modules if state.module_locked(p) or (
            not registry.is_lab_panel(p) and state.workspace_floating(p)))

    def _main_face_disabled(self):
        """Modules explicitly off in the main window or owned by independent floats."""
        cfg = getattr(self, 'cfg', None) or {}
        disabled = set()
        if not cfg.get('showColorWheel', True):
            disabled.add(registry.PICKER)
            disabled.update(registry.WHEEL_PANELS)
        layout = workspace_layout(self)
        # A LAB/OKLab card is available exactly when it is a main slot page
        # (enabled tab or physical dock). Floating copies are independent.
        disabled.update(pid for pid in registry.LAB_PANELS if pid not in layout.main)
        for group in config.SLIDER_GROUPS:
            if not cfg.get(f'showSliders{group}', config.default_group_visible(group)):
                disabled.add(registry.panel_id_for_group(group))
        for pid in registry.dynamic_color_group_ids():
            if not registry.is_color_group_visible(pid):
                disabled.add(pid)
        # Floating LAB canvases are independent copies; never disable main's shared LAB view.
        disabled.update(p for p in (layout.local | layout.reserved.keys()) if not registry.is_lab_panel(p))
        return disabled

    def workspace_display_faces(self, groups):
        if registry.PICKER not in flip.members(groups):
            return groups
        layout = workspace_layout(self)
        wheels = [p for p in registry.WHEEL_PANELS if p in layout.owned]
        if layout.primary in wheels:
            wheels.insert(0, wheels.pop(wheels.index(layout.primary)))
        plane = registry.lab_panel_id(self.cfg.get('visualizerMode'))
        return flip.expand_picker(
            groups, wheels, plane, docked_planes=layout.docked_planes,
            lab_tabs=layout.lab_tabs)

    def _reserved_elsewhere(self, pid, window=None):
        reservation = float_reservations(self).get(pid)
        return reservation is not None and reservation is not window

    def editor_for(self, window=None):
        if window is None:
            return self.workspace_editor if self._main_workspace_open else None
        return self._float_editors.get(window)

    def toggle_workspace(self):
        if self._main_workspace_open:
            self.finish_workspace()
        else:
            self.open_workspace()

    @editable
    def open_workspace(self, window=None):
        from ui.workspace_editor import WorkspaceEditor
        if window is None:
            self._user_hidden = self.auto_hidden = False
            if self.isMinimized():
                self.showNormal()
            elif not self.isVisible():
                self.show()
        elif not self._float_alive(window):
            return
        settings = getattr(self, 'settings_window', None)
        if settings is not None:
            settings.hide()
        editor = self.editor_for(window)
        if editor is None:
            self._flush_module_layout_refresh()
            self._flush_panel_refresh()
            if window is None:
                if self.workspace_editor is None:
                    self.workspace_editor = WorkspaceEditor(self)
                editor = self.workspace_editor
                self._main_edit = MainEdit(self._workspace_state(), set())
                self._claim_main_layout()
                self.cfg['panelDrag'] = True
                self._run_panel_refresh(grips_only=True)
            else:
                editor = getattr(window, '_workspace_editor', None)
                if editor is None:
                    editor = window._workspace_editor = WorkspaceEditor(self, FloatSession(self, window))
                    window.destroyed.connect(editor.deleteLater)
                else:
                    editor.session.reset()
                self._float_editors[window] = editor
                window.set_drag_enabled(True)
                window.set_allow_tab_drops(True, editing=True)
                window.adjust_size_for_content(shrink=True)
                # Opening edit grips changes the live rectangle, not the draft.
                editor.session.initial[1]['rect'] = window.geometry_record()
            if window is None:
                config.save_hotkey_config(self.cfg)
            notify_settings(self, 'notify_module_changed')
            editor.begin()
            self._refresh_editor_libraries(exclude=editor)
        editor.show()
        editor.raise_()
        return editor

    def _refresh_editor_libraries(self, *, exclude=None):
        for editor in [self.editor_for(), *self._float_editors.values()]:
            if editor is not None and editor is not exclude:
                editor.refresh_placements()

    def _sync_independent_edits(self, finished=()):
        """Keep global snapshots usable for presets without undoing a neighbour.

        Only the entries owned by independently open floats are carried forward;
        legacy docking actions in the main editor still have normal undo.
        """
        if not self._main_workspace_open or not (self._float_editors or finished):
            return
        ids = set(finished).union(*(e.session.claimed for e in self._float_editors.values()))
        if not ids:
            return
        states = [self._main_edit.initial, *self.workspace_editor.history_states()]
        for key in ('floatingPanels', 'floatingWheelPageOptions', wheel_elements.KEY, SLIDER_CHANNELS_KEY, flip.FLOATS):
            live = self.cfg.get(key, {})
            for snapshot, _, _ in states:
                values = snapshot.get(key, {})
                for pid in ids:
                    if pid not in live:
                        values.pop(pid, None)
                    elif values.get(pid) != live[pid]:
                        values[pid] = deepcopy(live[pid])
                if values or key not in (flip.FLOATS, wheel_elements.KEY, SLIDER_CHANNELS_KEY):
                    snapshot[key] = values
                else:
                    snapshot.pop(key, None)
        for key in float_settings(ids):
            for snapshot, extras, _ in states:
                if key in snapshot:
                    snapshot[key] = self.cfg.get(key, snapshot[key])
                elif key in extras:
                    extras[key] = self.cfg.get(key)

    def _claim_main_layout(self):
        # Match FloatSession.claim: all states this edit can bring back are
        # protected, not just the first one. Candidate tabs are never claimed.
        if self._main_edit is not None:
            layout = workspace_layout(self)
            self._main_edit.claimed.update(layout.owned.difference(
                _VIEW_KEYS, layout.floating, layout.reserved))
            self._main_edit.claimed.update(layout.docked_planes)

    def _edit_grip_height_overhead(self) -> int:
        if not self.cfg.get('panelDrag', False):
            return 0
        picker_overhead = 0
        wheel_grip = getattr(self, 'wheel_grip_bar', None)
        pdrop = getattr(self, 'picker_drop', None)
        for attr in ('wheel_grip_bar', 'picker_top_gap'):
            widget = getattr(self, attr, None)
            if widget is not None and not widget.isHidden():
                picker_overhead += max(int(widget.height()), int(widget.sizeHint().height()))
        tab_bar = getattr(self, 'picker_tab_bar', None)
        if (wheel_grip is not None and not wheel_grip.isHidden()
                and tab_bar is not None and not tab_bar.isHidden()
                and not (pdrop is not None and pdrop.has_any_docks())
                and callable(getattr(self, '_band_spacing', None))):
            picker_overhead += max(0, int(self._band_spacing()))
        host = getattr(self, 'panel_host', None)
        panel_overhead = 0
        if host is not None and hasattr(host, 'column_hint'):
            panel_overhead = max(0, host.column_hint() - host.column_hint(include_grips=False))
        window_top_overhead = 0
        if pdrop is not None:
            wtop_cont = getattr(pdrop, 'window_top_container', None)
            wtop_host = getattr(pdrop, 'window_top_host', None)
            if wtop_cont is not None and wtop_cont.isVisible() and wtop_host is not None:
                window_top_overhead = max(0, wtop_host.column_hint() - wtop_host.column_hint(include_grips=False))
            for cont_attr, host_attr in (('top_container', 'top_host'),
                                         ('bottom_container', 'bottom_host')):
                cont = getattr(pdrop, cont_attr, None)
                dhost = getattr(pdrop, host_attr, None)
                if cont is not None and cont.isVisible() and dhost is not None:
                    picker_overhead += max(0, dhost.column_hint() - dhost.column_hint(include_grips=False))
            center_host = getattr(pdrop, 'center_host', None)
            if center_host is not None and not pdrop.center_shows_picker():
                picker_overhead += max(0, center_host.column_hint() - center_host.column_hint(include_grips=False))
            side_with_max = 0
            side_without_max = 0
            stack = getattr(self, 'stack', None)
            stack_visible = stack is not None and stack.isVisible()
            for cont_attr, host_attr in (('left_container', 'left_host'),
                                         ('right_container', 'right_host')):
                cont = getattr(pdrop, cont_attr, None)
                shost = getattr(pdrop, host_attr, None)
                if cont is None or not cont.isVisible() or shost is None:
                    continue
                vis = shost.visible_panels()
                if not vis:
                    continue
                if stack_visible and len(vis) == 1 and registry.is_wheel_panel(vis[0]):
                    continue
                side_with_max = max(side_with_max, shost.column_hint())
                side_without_max = max(side_without_max, shost.column_hint(include_grips=False))
            if side_with_max > 0:
                from ui.picker_panes import visible_picker_chrome_height
                body_h = 0
                if not pdrop.center_shows_picker() and center_host is not None:
                    body_h = max(center_host.column_hint(), pdrop.center_container.sizeHint().height())
                elif stack_visible:
                    body_h = max(int(stack.height()), int(stack.minimumHeight()))
                col_top_fn = getattr(pdrop, 'extra_column_top_height', None)
                col_top_h = col_top_fn() if callable(col_top_fn) else pdrop.extra_top_height()
                picker_with = (
                    visible_picker_chrome_height(self)
                    + col_top_h
                    + body_h
                    + pdrop.extra_bottom_height()
                )
                picker_without = max(0, picker_with - picker_overhead)
                middle_overhead = max(
                    0,
                    max(picker_with, side_with_max) - max(picker_without, side_without_max),
                )
                return panel_overhead + window_top_overhead + middle_overhead
        return panel_overhead + window_top_overhead + picker_overhead

    def main_window_rect(self) -> list[int]:
        home_pos_fn = getattr(self, '_popup_home_pos_for', None)
        home_pos = home_pos_fn(self) if callable(home_pos_fn) else None
        x = home_pos.x() if home_pos is not None else self.x()
        y = home_pos.y() if home_pos is not None else self.y()
        saved_w = getattr(self, '_user_logical_width', None) or self.width()
        centre_w = max(200, int(undocked_width(self, saved_w)))
        if getattr(self, '_manual_height_override', False) and getattr(self, '_user_manual_height', None):
            h = max(240, int(self._user_manual_height))
        else:
            h = max(240, int(self.height()) - self._edit_grip_height_overhead())
        return [int(x), int(y), centre_w, h]

    def _editable_window_geometry(self) -> tuple[int, int, int, int | None]:
        home_pos_fn = getattr(self, '_popup_home_pos_for', None)
        home_pos = home_pos_fn(self) if callable(home_pos_fn) else None
        x = home_pos.x() if home_pos is not None else self.x()
        y = home_pos.y() if home_pos is not None else self.y()
        saved_w = getattr(self, '_user_logical_width', None) or self.width()
        centre_w = max(200, int(undocked_width(self, saved_w)))
        manual_h = (int(self._user_manual_height)
                    if getattr(self, '_manual_height_override', False)
                    and getattr(self, '_user_manual_height', None)
                    else None)
        return (int(x), int(y), centre_w, manual_h)

    def _apply_workspace_window_rect(self, rect, *, force_auto_height: bool = False) -> None:
        if rect is None or not layout_codec.valid_window_rect(rect):
            return
        x, y, centre_w, target_h = rect
        pos_locked = bool(self.cfg.get('lockWindowPosition', False))
        size_locked = bool(self.cfg.get('lockWindowSize', False))
        if size_locked:
            total_w = self.width()
            desired_h = self.height()
        else:
            total_w = max(200, int(docked_width(self, max(200, centre_w))))
            desired_h = max(240, int(target_h))
        clamped_x, clamped_y, clamped_w, clamped_h = _clamp_main_window_rect(
            x, y, total_w, desired_h)
        moved = False
        width_changed = False
        if not size_locked:
            width_changed = clamped_w != self.width()
            self._user_logical_width = clamped_w
            self._manual_height_override = False
            self._user_manual_height = None
            self._last_auto_height = None
            if width_changed:
                self.resize(clamped_w, self.height())
            self.update_geometries()
            self._sync_ringless_mode()
            self._adjust_content_height()
            required = getattr(self, '_last_required_height', self.height())
            if not force_auto_height and clamped_h > required + 4:
                self._manual_height_override = True
                self._user_manual_height = clamped_h
                self._last_auto_height = required
                self.resize(clamped_w, clamped_h)
                self._adjust_content_height()
        if not pos_locked:
            final_x, final_y, _, _ = _clamp_main_window_rect(
                x, y, self.width(), self.height())
            active = getattr(self, '_active_popup', None)
            if active is not None and active.window is self:
                active.orig_pos = QPoint(final_x, final_y)
            elif (self.x(), self.y()) != (final_x, final_y):
                self.move(final_x, final_y)
                moved = True
            guard = getattr(self, '_display_guard', None)
            if guard is not None:
                from ui.window.display_guard import MAIN_WINDOW_KEY
                if (final_x, final_y) != (int(x), int(y)):
                    # Preset targets a monitor currently offline (e.g. asleep):
                    # clamp visually for reachability, but keep the preset's
                    # true coordinates as the displaced anchor so disk config
                    # is not overwritten with a primary-screen edge.
                    guard.record_offscreen_anchor(
                        MAIN_WINDOW_KEY, (int(x), int(y), self.width(), self.height())
                    )
                else:
                    guard.commit_rect(
                        MAIN_WINDOW_KEY,
                        (final_x, final_y, self.width(), self.height()),
                        reason="workspace",
                    )
        save_geom = getattr(self, 'save_window_geometry', None)
        if callable(save_geom):
            save_geom()
        if moved or width_changed:
            settle_fn = getattr(self, '_schedule_settle', None)
            if callable(settle_fn):
                settle_fn(width_changed=width_changed)
        if (self._main_workspace_open and self.workspace_editor is not None
                and self.workspace_editor.isVisible()):
            self.workspace_editor._position()

    def _apply_editable_window_geometry(self, geom: tuple[int, int, int, int | None]) -> None:
        if geom == self._editable_window_geometry():
            return
        x, y, centre_w, manual_h = geom
        self._apply_workspace_window_rect(
            [x, y, centre_w, manual_h if manual_h is not None else 240],
            force_auto_height=(manual_h is None))

    def _workspace_state(self):
        self._claim_main_layout()
        self._sync_independent_edits()
        # Session-only extras never travel in a shared preset.
        extras = {k: deepcopy(self.cfg.get(k)) for k in ('historyRecordOnStroke', *PRESET_SETTINGS_KEYS)}
        extras[layout_codec.WINDOW_RECT_KEY] = self._editable_window_geometry()
        return layout_codec.capture(self.cfg), extras, self.stack.currentIndex()

    @editable
    def set_workspace_flip_hotkey(self, window, index, value) -> bool:
        """Persist a Settings edit. The caller refreshes bindings after success."""
        if (not flip.valid_hotkey(value) or type(index) is not int
                or self._workspace_restoring or self._float_mutating
                or self.editor_for(window) is not None):
            return False
        if window is not None and window not in self._unique_floating_windows():
            return False
        groups = self._window_faces(window)
        if not 0 <= index < len(groups):
            return False
        # Settings is modeless. Patch only this field, never overwrite a newer
        # preference, a group's current face, or a neighbouring window's layout.
        latest = self.cfg if config.queued_writes_enabled() else config.load_hotkey_config()
        if window is None:
            saved = flip.groups(latest)
        else:
            records = latest.get(flip.FLOATS, {})
            if not isinstance(records, dict):
                return False
            leader = next((pid for pid in window.panel_ids if pid in records), None)
            options = records.get(leader)
            if not isinstance(options, dict) or not flip.valid_groups(options.get('groups'), floating=True):
                return False
            saved = options['groups']
        identity = flip.face_identity(groups[index])
        target = next((g for g in saved if flip.face_identity(g) == identity), None)
        if target is None or not any(identity):
            return False
        flip.set_hotkey(target, value)
        config.save_hotkey_config(latest)
        flip.set_hotkey(groups[index], value)
        if window is not None:
            # Hydration can detach the live options from their serialized copy.
            self.cfg.setdefault(flip.FLOATS, {})[leader] = options
            sync_face_buttons(self.cfg, window, window._workspace_options)
        elif hasattr(getattr(self, 'title_bar', None), 'face_buttons'):
            self.title_bar.face_buttons.set_groups(
                groups, disabled=self._main_face_disabled())
        return True

    def _current_face_picker(self):
        if self.stack.currentIndex() == 1:
            return registry.lab_panel_id(self.cfg.get('visualizerMode'))
        return registry.wheel_panel_id(self._current_module)

    def _switch_face_tabs(self, previous, groups):
        docks = self.picker_drop
        hosts = [h for h in docks.all_docked_hosts() if h is not docks.center_host]
        hosts.extend(win.panel_host for win in self._unique_floating_windows()
                     if getattr(win, '_workspace_options', None) is None)
        selected = docks.selected_center_panels(self._current_face_picker())
        for host in hosts:
            selected.update(host.selected_tab_panels())
        self._face_tabs, restore = flip.switch_tabs(
            previous, groups, selected, getattr(self, '_face_tabs', {}))
        return hosts, restore

    def _select_face_picker(self, previous, groups, enable, focus, restore):
        # Several wheels may be docked in parallel. Selecting a face must
        # never move those widgets into the primary slot or steal a float.
        if focus is None and registry.PICKER in flip.members(groups):
            # Old groups mask the entire pane. They must never set its mode.
            return
        layout = workspace_layout(self)
        plane = registry.lab_panel_id(self.cfg.get('visualizerMode'))
        current = plane if self.stack.currentIndex() == 1 else layout.primary
        candidates = set(map(registry.wheel_panel_id, layout.tabs)) if self.cfg.get('showColorWheel', True) else set()
        if self.cfg.get('showLabVisualizer', True):
            candidates.update(registry.lab_panel_id(m) for m in layout.lab_tabs)
        if focus in layout.docked_planes:
            focus = None
        target = focus or flip.picker_target(previous, groups, candidates, current, enable, restore=restore)
        if mode := registry.lab_panel_mode(target):
            if self.cfg.get('visualizerMode', 'lab') != mode:
                self.set_lab_visualizer_mode(mode)
            else:
                # Hidden planes skip live projections. A face can reveal the
                # same mode before the deferred background render has run.
                sync_lab_color(self)
            self.stack.setCurrentIndex(1)
        elif key := registry.wheel_panel_key(target):
            if self._current_module != key:
                self._apply_module(key)
            self.stack.setCurrentIndex(0)

    def workspace_set_faces(self, groups, enable=None, *, focus=None):
        if not flip.valid_groups(groups):
            return
        previous = flip.groups(self.cfg)
        if enable not in flip.members(groups):
            enable = None  # Removing a row is not a request to re-enable it.
        if enable:
            if enable in self.face_locked:
                return
            if key := registry.wheel_panel_key(enable):
                if key in workspace_layout(self).tabs or not self.workspace_visible(enable):
                    enable_wheel_tab(self.cfg, key)
                    self.cfg['showColorWheel'] = True
            elif registry.is_lab_panel(enable):
                if enable not in workspace_layout(self).docked_planes:
                    enable_lab_tab(self.cfg, registry.lab_panel_mode(enable))
                    self.cfg['showLabVisualizer'] = True
            elif registry.is_color_group_panel(enable):
                gid = registry.color_group_id(enable)
                store = self.ensure_color_groups_store()
                if gid and store.get_group(gid) is not None and not registry.is_color_group_visible(enable):
                    store.set_group_option(gid, visible=True)
                    registry.register_color_groups(store.groups)
            elif enable not in workspace_layout(self).docked_planes and (key := _key(enable)):
                self.cfg[key] = True
        hosts, restore = self._switch_face_tabs(previous, groups)
        if groups:
            self.cfg[flip.KEY] = flip.normalize(groups)
        else:
            self.cfg.pop(flip.KEY, None)
        # Suppressing a face is temporary: never dock a floating window,
        # change a module's checkbox or re-register global shortcuts here.
        self._workspace_restoring = True
        try:
            self._select_face_picker(previous, groups, enable, focus, restore)
            self._sync_picker_view_constraints()
            self.refresh_slider_visibility_and_order()
            self.sync_floating_picker_visibility()
            self.picker_drop.restore_center_tab(restore, self._current_face_picker())
            for host in hosts:
                for pid in restore.intersection(host.mounted_panels()):
                    host.select_drop_page(pid)
            self.update_mode_buttons_visibility()
            self._sync_ringless_mode()
            self._update_lab_avoid()
            self._adjust_content_height()
            self.cfg['workspaceView'] = 'lab' if self.stack.currentIndex() == 1 else 'wheel'
        finally:
            self._workspace_restoring = False
        self._workspace_changed()
        # A direct group edit outside the board has no Done/Cancel callback.
        # Ordinary flips change only 'flipped' and must leave hooks untouched.
        if (not self._main_workspace_open and
                list(map(flip.hotkey_target, previous)) != list(map(flip.hotkey_target, groups))):
            self._refresh_floating_hotkeys_state(settled=True)

    def workspace_flip(self, index):
        groups = deepcopy(flip.groups(self.cfg))
        if 0 <= index < len(groups):
            groups[index]['flipped'] = not groups[index]['flipped']
            self.workspace_set_faces(groups)

    def _restore_workspace_view(self, target=None):
        want_lab = (self.cfg.get('workspaceView') == 'lab') if target is None else bool(target)
        desired = int(want_lab)
        if self.stack.currentIndex() == desired:
            return
        if flip.picker_pair(self.cfg) is None:
            self.toggle_picker_mode()
            return
        enabled = self._is_lab_enabled() if want_lab else self._is_wheel_enabled()
        if not enabled:
            return
        self.stack.setCurrentIndex(desired)
        if want_lab:
            sync_lab_color(self)
        else:
            wheel = getattr(self, 'color_wheel', None)
            if wheel is not None:
                sync_page = getattr(self, '_sync_wheel_page', None)
                if callable(sync_page):
                    sync_page(wheel)
        self.update_mode_buttons_visibility()
        self._sync_ringless_mode()
        self._update_lab_avoid()
        self._adjust_content_height()

    def _restore_workspace_state(self, state):
        self._sync_independent_edits()
        snapshot, extras, view = state
        saved_geom = extras.get(layout_codec.WINDOW_RECT_KEY)
        for k, v in extras.items():
            if k == layout_codec.WINDOW_RECT_KEY:
                continue
            if v is None:
                self.cfg.pop(k, None)
            else:
                self.cfg[k] = deepcopy(v)
        sync_preset_settings(self)
        self.workspace_apply(snapshot)
        self._restore_workspace_view(target=view)
        if saved_geom is not None:
            self._apply_editable_window_geometry(saved_geom)

    def can_reset_workspace_edits(self, window=None) -> bool:
        """Whether the active edit session differs from its pre-edit snapshot."""
        if window is not None:
            editor = self.editor_for(window)
            if editor is None or not self._float_alive(window):
                return False
            current = editor.session._workspace_state()
            initial = editor.session.initial
            return bool(current[0] and initial[0] and current[:2] != initial[:2])
        if not self._main_workspace_open or self._main_edit is None:
            return False
        drafts = self.workspace_editor.switcher.session
        if drafts and drafts.choices:
            return current_snapshot(self) != drafts.current.baseline
        current = self._workspace_state()
        return current[:2] != self._main_edit.initial[:2]

    def reset_workspace_edits(self, window=None) -> bool:
        """Restore the pre-edit snapshot while keeping the workspace editor open."""
        if is_panel_drag_active():
            return False
        if window is not None:
            editor = self.editor_for(window)
            if editor is None or editor.session._workspace_restoring or not self._float_alive(window):
                return False
            editor.changed()
            if not self.can_reset_workspace_edits(window):
                return False
            editor.session._restore_workspace_state(editor.session.initial)
            return True
        if not self._main_workspace_open or self._main_edit is None or self._workspace_restoring:
            return False
        editor = self.workspace_editor
        if editor is not None:
            editor.changed()
        if not self.can_reset_workspace_edits():
            return False
        drafts = editor.switcher.session
        if drafts and drafts.choices:
            self.workspace_apply(drafts.current.baseline)
        else:
            self._restore_workspace_state(self._main_edit.initial)
        if editor is not None:
            editor.changed()
        return True

    def finish_all_workspaces(self):
        for window in tuple(self._float_editors):
            self.finish_workspace(window)
        self.finish_workspace()

    def dock_all_floating_panels(self):
        """Take every floating panel back, closing affected non-empty editors first."""
        for window in tuple(self._float_editors):
            if getattr(window, "panel_ids", ()):
                self.finish_workspace(window)
        pids = list(store.load_floating_from(self.cfg))
        for pid in self.floating_windows():
            if pid not in pids:
                pids.append(pid)
        for pid in pids:
            self.dock_panel(pid)
        self._workspace_changed()

    def finish_workspace(self, window=None, *, cancel=False):
        editor = self.editor_for(window)
        if editor is None:
            return
        if window is None and not cancel and not editor.switcher.session.finish():
            return
        editor.end()
        if window is not None:
            if cancel:
                editor.session._restore_workspace_state(editor.session.initial)
            del self._float_editors[window]
            # QDrag.exec can reenter open_workspace. The source must keep its
            # original session until exec returns, never commit into a new edit.
            if editor.session._workspace_dragging:
                window._workspace_editor = None
            draft = getattr(window, '_workspace_draft', False)
            window._workspace_draft = False
            if draft and not window.panel_ids:
                if not editor.session._workspace_dragging:
                    editor.deleteLater()
                window.hide()
                window.deleteLater()
            elif window in self.floating_windows().values():
                window.set_drag_enabled(False)
                self._sync_float_options(window)
                window.adjust_size_for_content(shrink=True)
                self._save_floating_state()
            # Closing the grips changes saved geometry. Carry the final size,
            # not the editing height, into the still-open main session.
            self._sync_independent_edits(editor.session.claimed)
            released = editor.session.claimed.difference(self.floating_windows())
            if any(registry.group_of(pid) for pid in released):
                self.refresh_slider_visibility_and_order()
            elif any(map(registry.is_wheel_panel, editor.session.claimed)):
                self._sync_picker_tab_bar()
            self._refresh_editor_libraries()
            self._refresh_floating_hotkeys_state(settled=True)
            return
        if cancel:
            self._restore_workspace_state(self._main_edit.initial)
        saved_manual_h = (
            int(self._user_manual_height)
            if (getattr(self, '_manual_height_override', False)
                and getattr(self, '_user_manual_height', None))
            else None
        )
        self.cfg['panelDrag'] = False
        self.cfg['workspaceView'] = 'lab' if self.stack.currentIndex() == 1 else 'wheel'
        self.refresh_slider_visibility_and_order()
        if saved_manual_h is not None:
            required = getattr(self, '_last_required_height', 0)
            if saved_manual_h > required + 4:
                self._manual_height_override = True
                self._user_manual_height = saved_manual_h
                self._last_auto_height = required
                if self.height() != saved_manual_h:
                    self.resize(self.width(), saved_manual_h)
                self._adjust_content_height()
            save_geom = getattr(self, 'save_window_geometry', None)
            if callable(save_geom):
                save_geom()
        self._main_edit = None
        self._refresh_editor_libraries()
        config.save_hotkey_config(self.cfg)
        self._refresh_floating_hotkeys_state(settled=True)
        if self._needs_foreground_tracker() and not self.foreground_timer.isActive():
            self.foreground_timer.start()

    def _reveal_workspace_face(self, pid):
        groups = flip.groups(self.cfg)
        shown = flip.revealed(groups, flip.member_for(groups, pid))
        if shown is not groups:
            self.workspace_set_faces(shown)

    def workspace_customize(self, pid):
        if self.module_locked(pid):
            owner = self.floating_windows().get(pid)
            if owner is not None:
                self.workspace_float_customize(owner, pid)
            return
        if not self._main_workspace_open:
            self.open_workspace()
        # Preview the requested wheel without replacing the active tab or
        # leaving LAB. The card ID, not the selected tab, owns the controls.
        self._reveal_workspace_face(pid)
        if (registry.is_lab_panel(pid) and self.workspace_visible(pid)
                and pid not in workspace_layout(self).docked_planes):
            if registry.lab_panel_mode(pid) != self.cfg.get('visualizerMode', 'lab'):
                self.workspace_show_lab(pid)
            elif self.stack.currentIndex() != 1:
                self.toggle_picker_mode()
        elif pid == registry.PICKER and self.stack.currentIndex() != 0:
            self.toggle_picker_mode()
        self.workspace_editor.customize(pid)

    def workspace_show_lab(self, pid):
        """A card click and a drop select the same concrete plane in one edit."""
        if not registry.is_lab_panel(pid) or self.module_locked(pid):
            return False
        mode = registry.lab_panel_mode(pid)
        if pid in workspace_layout(self).docked_planes:
            # Explicit return to the tab strip is the inverse of a physical
            # drop. Remove the old slot before the primary mode is selected.
            self.picker_drop.take_docked_panel(pid)
            self.refresh_slider_visibility_and_order()
        was_enabled = bool(self.cfg.get('showLabVisualizer', True))
        if not was_enabled:
            tabs = normalize_lab_visualizer_tabs(
                self.cfg.get('labVisualizerTabs'), self.cfg.get('labVisualizerOrder'),
                self.cfg.get('visualizerMode'))
            enable_lab_tab(self.cfg, mode, replace=tabs[0] if len(tabs) == 1 else None)
        else:
            enable_lab_tab(self.cfg, mode)
        groups = flip.groups(self.cfg)
        shown = flip.revealed(groups, flip.member_for(groups, pid))
        if shown is not groups:
            self.cfg['showLabVisualizer'] = True
            self.workspace_set_faces(shown, focus=pid)
            return True
        # An ungrouped plane is a tab selection, not a face edit. In
        # particular, do not normalize or persist unrelated shortcut groups.
        if not was_enabled:
            self.cfg['visualizerMode'] = mode
            self.stack.setCurrentIndex(1)
            self.workspace_set_option('showLabVisualizer', True)
        else:
            self.stack.setCurrentIndex(1)
            self.set_lab_visualizer_mode(mode)
            self.update_mode_buttons_visibility()
            self._sync_ringless_mode()
            self._update_lab_avoid()
            self._adjust_content_height()
            self._workspace_changed()
        return True

    def workspace_toggle(self, pid):
        state = self.library_state()
        if state.module_locked(pid):
            return False
        if state.workspace_visible(pid):
            return self.workspace_hide(pid)
        if registry.is_lab_panel(pid):
            return self.workspace_show_lab(pid)
        if registry.is_wheel_panel(pid):
            if self._main_edit is not None:
                self._main_edit.claimed.add(pid)
            # Use the same placement and persistence path as a library drop.
            # An empty picker gets the first wheel; further clicks restore tabs.
            if not self.cfg.get('showColorWheel', True):
                key = registry.wheel_panel_key(pid)
                # The file format requires a fallback even with the picker off.
                # Replace that last page, not any docked/floating return slots.
                tabs = state.layout.tabs
                enable_wheel_tab(self.cfg, key, replace=tabs[0] if len(tabs) == 1 else None)
                self.cfg['colorSpaceModule'] = key
                return self.workspace_toggle(registry.PICKER)
            previous = self._current_module
            if not self.picker_drop.apply_panel_drop((pid,), rearrange.CENTER):
                return False
            # Adding a page back is the inverse of removing a non-active page.
            if previous != registry.wheel_panel_key(pid) and previous in self._wheel_visible_keys():
                self._apply_module(previous)
            self._reveal_workspace_face(pid)
            self._workspace_changed()
            return True
        if registry.is_color_group_panel(pid):
            gid = registry.color_group_id(pid)
            store = self.ensure_color_groups_store()
            if gid and store.get_group(gid) is not None:
                store.set_group_option(gid, visible=True)
                registry.register_color_groups(store.groups)
                self._reveal_workspace_face(pid)
                self._refresh_color_group_layout()
                self._workspace_changed()
                return True
            return False
        key = _key(pid)
        if not key:
            return False
        self.workspace_set_option(key, True)
        if pid == registry.PICKER and self.stack.currentIndex() != 0:
            self.toggle_picker_mode()
        return True

    def workspace_hide(self, pid):
        if registry.is_color_group_panel(pid):
            gid = registry.color_group_id(pid)
            store = self.ensure_color_groups_store()
            if gid and store.get_group(gid) is not None:
                if pid in self.floating_windows():
                    self.dock_panel(pid, refresh=False)
                groups = flip.groups(self.cfg)
                if pid in flip.members(groups):
                    updated = flip.remove_module(groups, pid)
                    if updated:
                        self.cfg[flip.KEY] = updated
                    else:
                        self.cfg.pop(flip.KEY, None)
                store.set_group_option(gid, visible=False)
                registry.register_color_groups(store.groups)
                self._refresh_color_group_layout()
                self._workspace_changed()
                return True
            return False
        groups = flip.groups(self.cfg)
        if registry.is_lab_panel(pid):
            if not self.workspace_visible(pid):
                return False
            layout = workspace_layout(self)
            mode = registry.lab_panel_mode(pid)
            current = registry.lab_panel_id(self.cfg.get('visualizerMode'))
            order = self.cfg.get('labVisualizerOrder')
            tabs = normalize_lab_visualizer_tabs(
                self.cfg.get('labVisualizerTabs'), order, self.cfg.get('visualizerMode'))
            if pid in layout.docked_planes:
                self.picker_drop.take_docked_panel(pid)
                other_docked = set(layout.docked_planes) - {pid}
                others = [m for m in tabs
                          if m != mode and registry.lab_panel_id(m) not in other_docked]
                focus = None
                if others:
                    if mode in tabs:
                        self.cfg['labVisualizerTabs'] = [m for m in tabs if m != mode]
                    if current == pid:
                        focus = registry.lab_panel_id(others[0])
                else:
                    self.cfg['showLabVisualizer'] = False
                self.workspace_set_faces(flip.remove_module(groups, pid), focus=focus)
                return True
            if len(tabs) > 1:
                remaining = [m for m in tabs if m != mode] or tabs[1:]
                self.cfg['labVisualizerTabs'] = remaining
                focus = (registry.lab_panel_id(remaining[0])
                         if current == pid or self.cfg.get('visualizerMode') == mode else None)
                self.workspace_set_faces(flip.remove_module(groups, pid), focus=focus)
                return True
            # Last remaining main LAB tab: turn the view off but keep a single
            # fallback candidate in the config so the tab bar can recover.
            updated = flip.remove_module(groups, pid)
            if updated != groups:
                self.cfg['showLabVisualizer'] = False
                self.workspace_set_faces(updated)
            else:
                self.workspace_set_option('showLabVisualizer', False)
            return True
        if registry.is_wheel_panel(pid):
            if self._main_edit is not None:
                self._main_edit.claimed.add(pid)
            key = registry.wheel_panel_key(pid)
            layout = workspace_layout(self)
            if pid in flip.members(groups):
                self.cfg[flip.KEY] = flip.remove_module(groups, pid)
            if pid == layout.primary:
                # Choose a real neighbour, never a masked return slot. Only
                # the last page is the whole picker (and its shared face).
                if len(layout.tabs) == 1:
                    return self.workspace_hide(registry.PICKER)
                index = layout.tabs.index(key)
                neighbour = index + 1 if index + 1 < len(layout.tabs) else index - 1
                mask = flip.hidden(self.cfg)
                peers = [k for k in layout.tabs if k != key and registry.wheel_panel_id(k) not in mask]
                self.cfg['colorSpaceModule'] = (layout.tabs[neighbour] if layout.tabs[neighbour] in peers
                                                else next(iter(peers), layout.tabs[neighbour]))
            else:
                if pid in self.floating_windows():
                    self.dock_panel(pid, refresh=False)
                # Unlike a tab drop, this also works while LAB owns the tab strip.
                self.picker_drop.take_docked_panel(pid)
            enabled = normalize_wheel_module_tabs(
                self.cfg.get('wheelModuleTabs'), self.cfg.get('wheelModuleOrder'), self._current_module)
            tabs = [k for k in enabled if k != key]
            if tabs:
                self.workspace_set_option('wheelModuleTabs', tabs)
                return True
            pid = registry.PICKER
        key = _key(pid)
        if not key:
            return False
        if pid in self.floating_windows() and not registry.is_lab_panel(pid):
            self.dock_panel(pid, refresh=False)
        groups = flip.groups(self.cfg)
        if any(pid in g[s] for g in groups for s in flip.SIDES):
            self.cfg[flip.KEY] = flip.remove_module(groups, pid)
        self.workspace_set_option(key, False)
        return True

    def workspace_set_wheel_option(self, pid, key, value):
        if (pid in self.floating_windows() or self._reserved_elsewhere(pid)
                or not wheel_elements.set_option(self.cfg, pid, key, value)):
            return False
        self._sync_docked_wheel_elements()
        self._sync_wheel_compare()
        self.update_mode_buttons_visibility()
        self._sync_ringless_mode()
        self._refit_preview_box()
        self._workspace_changed()
        return True

    def workspace_set_slider_channel(self, pid, channel, visible):
        if (pid in self.floating_windows() or self._reserved_elsewhere(pid)
                or not set_slider_channel_visible(self.cfg, pid, channel, visible)):
            return False
        self.apply_slider_channel_visibility(pid)
        self._manual_height_override = False
        self.update_geometries()
        self._adjust_content_height()
        self._workspace_changed()
        return True

    def workspace_set_option(self, key, value, *, source=None):
        before = self._is_wheel_enabled(), self._is_lab_enabled()
        if key == 'slidersTabs':
            set_slider_tabs(self.cfg, value)
        else:
            self.cfg[key] = value
        if key.startswith('showSliders'):
            self.refresh_slider_visibility_and_order()
        else:
            self._apply_workspace_settings(*before)
        self._workspace_changed(source=source)

    def _workspace_changed(self, *, source=None):
        config.save_hotkey_config(self.cfg)
        if not self._workspace_active:
            return
        if self._float_editors:
            self._sync_lock_mode_history(source)
        notify_settings(self, 'notify_module_changed')
        if source is not None:
            self._sync_float_presets(source)
        for editor in [self.editor_for(), *self._float_editors.values()]:
            if editor is not None:
                editor.changed()
        if self._float_editors:
            self._refresh_editor_libraries()

    def _sync_lock_mode_history(self, source):
        """Only the window that changed a cross-editor option should undo it."""
        if self._workspace_restoring:
            return
        if source is None and any(
            getattr(ed.session, '_workspace_restoring', False)
            for ed in self._float_editors.values()
        ):
            return
        for key in ('svLockSpace', 'oklchChromaClipGamut', 'oklchFixedChromaScale'):
            val = self.cfg.get(key)
            if source is not None and self._main_workspace_open:
                states = [self._main_edit.initial, *self.workspace_editor.history_states()]
                if states[-1][0].get(key) != val:
                    for snapshot, _, _ in states:
                        snapshot[key] = val
            for editor in self._float_editors.values():
                if editor.session is source or getattr(editor.session, '_workspace_restoring', False):
                    continue
                states = [editor.session.initial, *editor.history_states()]
                if key in states[-1][1]['settings'] and states[-1][1]['settings'].get(key) != val:
                    for _, extras, _ in states:
                        if key in extras['settings']:
                            extras['settings'][key] = val

    def _sync_float_presets(self, source):
        # A shared library, but Undo/Cancel only owns names edited here.
        current = self.cfg.get(PRESETS_KEY, {})
        current = current if isinstance(current, dict) else {}
        for editor in self._float_editors.values():
            if editor.session is source:
                continue
            states = [editor.session.initial, *editor.history_states()]
            previous = states[-1][1].get('presets')
            previous = previous if isinstance(previous, dict) else {}
            changed = {k for k in current.keys() | previous.keys() if previous.get(k) != current.get(k)}
            if not changed:
                continue
            for _, extras, _ in states:
                library = extras.get('presets')
                if not isinstance(library, dict):
                    library = extras['presets'] = {}
                for key in changed:
                    if key in current:
                        library[key] = deepcopy(current[key])
                    else:
                        library.pop(key, None)
            if editor.pages.currentWidget() is vars(editor).get('_presets', vars(editor).get('presets')):
                editor.presets.refresh()

    def _apply_float_geometry(self, snapshot, current=None):
        """Moving/resizing a preset does not change panel ownership or picker state."""
        records = snapshot.get('floatingPanels')
        if not isinstance(records, dict) or not records or self._float_editors:
            return False
        windows = self.floating_windows()
        if records.keys() != windows.keys():
            return False
        current = current.copy() if current is not None else current_snapshot(self)
        old = current.pop('floatingPanels', {})
        main = current.pop(layout_codec.WINDOW_RECT_KEY, None)
        target = snapshot.get(layout_codec.WINDOW_RECT_KEY, main)
        if target != main and not layout_codec.valid_window_rect(target):
            return False
        if old.keys() != records.keys():
            return False
        layout = snapshot.copy()
        layout.pop('floatingPanels', None)
        layout.pop(layout_codec.WINDOW_RECT_KEY, None)
        # Saved drafts are already canonical. Only sparse/legacy inputs need
        # the defaults and deep-copy conversion before comparing them.
        if current != layout and current != layout_codec.normalized_snapshot(layout):
            return False
        # A grouped window has several records but just one native geometry.
        # Validate the entire change set before touching the first HWND.
        from ui.window.display_guard import MAIN_WINDOW_KEY, floating_window_key
        guard = getattr(self, '_display_guard', None)
        displaced = guard is not None and guard.has_displaced()
        changed = {}
        for pid, record in records.items():
            win = windows[pid]
            if not isinstance(record, dict) or not isinstance(old[pid], dict):
                return False
            rect = record.get('rect')
            if (not layout_codec.valid_window_rect(rect) or old[pid] | {'rect': rect} != record
                    or not win.panel_ids or not isinstance(records.get(win.panel_ids[0]), dict)
                    or records[win.panel_ids[0]].get('rect') != rect):
                return False
            if (old[pid] != record or list(win.geometry_record()) != rect
                    or (displaced and guard.is_displaced(floating_window_key(win.panel_ids[0])))):
                changed[win] = win.panel_ids[0]
        self._float_mutating = True
        try:
            if changed:
                self.cfg['floatingPanels'] = deepcopy(records)
                for win, leader in changed.items():
                    win.setGeometry(*self._resolve_float_target(leader, records[leader]['rect']))
            if target != main or (displaced and guard.is_displaced(MAIN_WINDOW_KEY)):
                self._apply_workspace_window_rect(target)
        finally:
            self._float_mutating = False
        self._workspace_changed()
        return True

    def workspace_apply(self, snapshot, *, current=None):
        """Release previous mounts, then reconstruct like startup, without
        replacing live colors, global settings or any cached panel widgets.
        """
        if self._apply_float_geometry(snapshot, current):
            return True
        before = self._is_wheel_enabled(), self._is_lab_enabled()
        # Only rebuild hosts when the arrangement really changed. In particular,
        # undoing a readout toggle must not close/remap unrelated tool windows.
        replace_floats = any(self.cfg.get(k, {}) != snapshot.get(k, {}) for k in (
            'floatingPanels', 'floatingWheelPageOptions', flip.FLOATS))
        rebuild = replace_floats or any(self.cfg.get(k) != snapshot.get(k) for k in ('pickerDocks', 'panelLayout'))
        target_rect = snapshot.get(layout_codec.WINDOW_RECT_KEY)
        self._workspace_restoring = True
        self.workspace_highlight('')
        try:
            retained = set()
            if replace_floats:
                for win in set(self.floating_windows().values()):
                    if win not in self._float_editors and all(
                            self.cfg.get(k, {}).get(pid) == snapshot.get(k, {}).get(pid)
                            for pid in win.panel_ids
                            for k in ('floatingPanels', 'floatingWheelPageOptions', flip.FLOATS)):
                        retained.update(win.panel_ids)
                for window in tuple(self._float_editors):
                    editor = self._float_editors.get(window)
                    if editor is not None and (window.panel_ids or editor.session.claimed):
                        self.finish_workspace(window)
                for pid in tuple(self.floating_windows()):
                    if pid not in retained:
                        self.dock_panel(pid, refresh=False)
            elif self._float_editors:
                live_ch = self.cfg.get(SLIDER_CHANNELS_KEY, {})
                snap_ch = snapshot.get(SLIDER_CHANNELS_KEY, {})
                for window in tuple(self._float_editors):
                    editor = self._float_editors.get(window)
                    if editor is None:
                        continue
                    owned = set(window.panel_ids) | set(editor.session.claimed)
                    if any(live_ch.get(pid) != snap_ch.get(pid) for pid in owned):
                        self.finish_workspace(window)
            if rebuild:
                self.picker_drop.begin_workspace_replace()
                self.panel_host.set_tree(tree.Split(tree.VERTICAL, ()))
            self._face_tabs = {}
            layout_codec.restore(self.cfg, snapshot)
            self.cfg.pop(layout_codec.WINDOW_RECT_KEY, None)
            self._apply_workspace_settings(*before)
            self._flush_module_layout_refresh()
            if replace_floats:
                self.restore_floating_panels()
            guard = getattr(self, '_display_guard', None)
            if guard is not None and guard.has_displaced():
                # Even a retained HWND can have an obsolete recovery anchor.
                from ui.window.display_guard import floating_window_key
                for win in set(self.floating_windows().values()):
                    leader = win.panel_ids[0]
                    record = snapshot.get('floatingPanels', {}).get(leader, {})
                    if (guard.is_displaced(floating_window_key(leader))
                            and layout_codec.valid_window_rect(record.get('rect'))):
                        win.setGeometry(*self._resolve_float_target(leader, record['rect']))
            if rebuild:
                self.picker_drop.restore_from_config()
                self.refresh_slider_visibility_and_order()
            self.sync_floating_picker_visibility()
            self._restore_workspace_view()
            self.update_mode_buttons_visibility()
            self._apply_workspace_window_rect(target_rect)
        finally:
            self._workspace_restoring = False
        if not self._workspace_active:
            self._refresh_floating_hotkeys_state()
        self._workspace_changed()

    def workspace_highlight(self, pid, window=None):
        previous = getattr(self, '_workspace_outline', None)
        if previous is not None:
            if not sip.isdeleted(previous):
                previous.hide()
                previous.deleteLater()
            self._workspace_outline = None
        if window is not None:
            widget = window.panel(pid) if pid else None
            self._outline_widget(widget)
            return
        if not pid or not self.workspace_visible(pid):
            return
        if pid in _VIEW_KEYS and pid not in workspace_layout(self).docked_planes:
            visible = (registry.lab_panel_id(self.cfg.get('visualizerMode'))
                       if self.stack.currentIndex() == 1 else registry.PICKER)
            self._outline_widget(self.stack if pid == visible else None)
            return
        widget = self.panel_widget(pid)
        if widget is None or not widget.isVisible():
            widget = self.floating_windows().get(pid)
        self._outline_widget(widget)

    def _outline_widget(self, widget):
        if widget is not None and widget.isVisible():
            box = self._workspace_outline = QFrame(widget)
            box.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            accent = workspace_theme(self)['accent']
            box.setStyleSheet(f'border: 2px solid {accent}; background: #1c{accent[1:]}; border-radius: 4px;')
            box.setGeometry(widget.rect())
            box.show()
            box.raise_()

    def workspace_drag(self, pid, point, *, drop=None):
        """Reuse the native grip drop protocol, including tab and edge targets."""
        if self._workspace_dragging or self.module_locked(pid):
            return
        was_visible = self.workspace_visible(pid)
        self.workspace_highlight('')
        self._workspace_dragging = True
        try:
            if drop is not None:
                if not self.picker_drop.apply_library_drop(drop):
                    return
            elif not self._drag_from_library(pid, point):
                return
            if not was_visible:
                if self.workspace_visible(pid):
                    notify_settings(self, 'notify_module_changed')
                else:
                    self.workspace_toggle(pid)
            self._reveal_workspace_face(pid)
        finally:
            self._workspace_dragging = False
        self._refresh_editor_libraries()
        QTimer.singleShot(0, self.workspace_editor.changed)

    def _exec_card_drag(self, target, drag, *, member=None):
        """One native gesture, with the final target recorded before reparenting."""
        edit = self._main_edit
        drag.mimeData().setData(PANEL_MIME, target.encode())
        try:
            with grip.library_drag(target, self.picker_drop.all_docked_hosts()) as pending:
                pending.member_source = member
                action = drag.exec(Qt.DropAction.MoveAction)
        finally:
            self.picker_drop.hide_drop_hint(immediate=True)
        # A different edit may now be using the same editor widget.
        if edit is None or self._main_edit is not edit:
            action = Qt.DropAction.IgnoreAction
        return action, pending

    def workspace_member_drag(self, pid, drag):
        """Dragging a row onto the canvas places it; only a board drop reassigns it."""
        if self._workspace_dragging or self._main_edit is None or pid in self.face_locked:
            return Qt.DropAction.IgnoreAction
        action, pending = self._exec_card_drag(pid, drag, member=drag.source())
        if action == Qt.DropAction.MoveAction and (pending.host_drop or pending.picker_zone):
            self.workspace_drag(pid, None, drop=pending)
        return action

    def _drag_from_library(self, pid, point):
        target = registry.wheel_panel_id(self._current_module) if pid == registry.PICKER else pid
        if not registry.is_lab_panel(target) and target in self.floating_windows():
            self.floating_windows()[target].raise_()
            return False
        if self._main_edit is None:
            return False
        editor = self.workspace_editor
        drag = QDrag(editor)
        drag.setMimeData(QMimeData())
        image = editor.library.drag_preview(target)
        drag.setPixmap(image)
        drag.setHotSpot(QPoint(round(image.deviceIndependentSize().width() / 2), 10))
        try:
            action, pending = self._exec_card_drag(target, drag)
        finally:
            drag.deleteLater()
        if pending.host_drop or pending.picker_zone:
            if self.module_locked(pid):
                return False
            return action == Qt.DropAction.MoveAction and self.picker_drop.apply_library_drop(pending)
        if action != Qt.DropAction.IgnoreAction:
            # Floating windows record ownership in dropEvent but reparent on
            # the next tick. Exclude the panel before enabling its visibility.
            windows = self.floating_windows()
            if target not in windows:
                return False
            self.panel_host.set_floating_panels(off_main_panels(self, windows), remount=False)
            return True
        return False

    def schedule_app_workspace(self, app_id):
        """Debounce foreground switches; never swap layouts mid-drag or mid-edit."""
        app_id = config.normalize_app_appearance_id(app_id)
        if not app_id:
            return
        if not hasattr(self, '_workspace_switch_timer'):
            timer = self._workspace_switch_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._apply_app_workspace)
        if app_id != getattr(self, '_workspace_pending_app', None):
            self._workspace_pending_app = app_id
            self._workspace_switch_timer.start(250)

    def _apply_app_workspace(self):
        if self._workspace_active or is_panel_drag_active() or QApplication.mouseButtons():
            self._workspace_switch_timer.start(250)
            return
        bindings = self.cfg.get('workspaceByApp')
        app_id = self._workspace_pending_app
        key = bindings.get(app_id) if isinstance(bindings, dict) else None
        if isinstance(key, str):
            snapshot = preset_by_id(self.cfg, key)
            if snapshot:
                if (getattr(self, '_workspace_loaded_app', None) is None
                        and layout_codec.layout_signature(layout_codec.capture(self.cfg))
                        == layout_codec.layout_signature(snapshot)):
                    self._workspace_loaded_app = app_id
                    return
                self.workspace_apply(snapshot)
                self._workspace_loaded_app = app_id
