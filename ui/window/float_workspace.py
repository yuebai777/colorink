"""Window-scoped workspace editing. No cloned live panels or global layout swaps."""
from copy import deepcopy

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication, QLabel

from core.color_modules import (
    BAR_ELEMENTS,
    SLIDER_CHANNEL_PANELS,
    SLIDER_CHANNELS_KEY,
    restore_slider_channels,
    set_slider_channel_visible,
    snapshot_slider_channels,
)
from ui.lab_float import LAB_SWATCH_KEYS
from ui.panels import flip, layout_codec, rearrange, registry, tree, wheel_elements
from ui.window.placements import library_state, off_main_panels
from ui.workspace_float_pages import PRESETS_KEY
from ui.workspace_float_picker import capture_picker, restore_picker
from ui.workspace_theme import tr_bi as _tr


def _tile(ids, spacing):
    if len(ids) == 1:
        return tree.Leaf(ids[0])
    return tree.Split(tree.VERTICAL, tuple(map(tree.Leaf, ids)), (), False, spacing)


def _keep_members(groups, ids):
    """Keep empty in-progress groups, but don't strand a window on an empty face."""
    groups = flip.normalize(groups, floating=True)
    for g in groups:
        active, inactive = ('back', 'front') if g['flipped'] else flip.SIDES
        removed_active = any(p not in ids for p in g[active])
        for side in flip.SIDES:
            g[side] = [p for p in g[side] if p in ids]
        if removed_active and not g[active] and g[inactive]:
            g['flipped'] = not g['flipped']
    if ids and not set(ids).difference(flip.hidden({flip.KEY: groups}, floating=True)):
        for g in groups:
            if g['front'] or g['back']:
                g['flipped'] = not g['flipped']
                break
    return groups


def local_options(cfg, window):
    """Hydrate once. The key may change when the first module is moved."""
    options = getattr(window, '_workspace_options', None)
    if options is not None:
        return options
    records = cfg.get(flip.FLOATS)
    if not isinstance(records, dict):
        return None
    for pid in window.panel_ids:
        value = records.get(pid)
        if (isinstance(value, dict) and type(value.get('tabs')) is bool
                and type(value.get('spacing')) is int and 0 <= value['spacing'] <= 30
                and flip.valid_groups(value.get('groups'), floating=True)):
            options = {'tabs': value['tabs'], 'spacing': value['spacing'],
                       'groups': _keep_members(value['groups'], window.panel_ids)}
            if type(value.get('sliderScrollStep')) is int and 1 <= value['sliderScrollStep'] <= 10:
                options['sliderScrollStep'] = value['sliderScrollStep']
            window._workspace_options = options
            return options
    return None


def sync_face_buttons(cfg, window, options):
    strip = getattr(getattr(window, 'title_bar', None), 'face_buttons', None)
    if strip is not None:
        disabled = flip.suppressed(cfg, window.panel_ids, local_groups=[])
        strip.set_groups(options['groups'] if options else [], disabled=disabled)


class FloatScope:
    """Supply the same library and face board with this window's real panel ids."""
    floating_scope = True

    def __init__(self, session):
        self.session = session
        self.owner = session.owner
        self.window = session._workspace_window

    def effective_appearance(self):
        return self.session.effective_appearance()

    @property
    def cfg(self):
        data = {flip.KEY: self.owner._window_faces(self.window)}
        channels = self.owner.cfg.get(SLIDER_CHANNELS_KEY)
        if channels:
            data[SLIDER_CHANNELS_KEY] = channels
        return data

    def library_state(self):
        return library_state(self.owner, self.window)

    @property
    def face_modules(self):
        return registry.all_library_ids()

    @property
    def face_locked(self):
        state = self.library_state()
        return frozenset(p for p in self.face_modules if state.module_locked(p))

    def module_locked(self, pid):
        return not self.owner._can_add_to_float(self.window, pid)

    def workspace_visible(self, pid):
        return self.library_state().workspace_visible(pid)

    def workspace_floating(self, pid):
        return False

    def workspace_set_faces(self, groups, enable=None):
        session = self.session
        snap = session.workspace_float_snapshot()
        if snap is None or not flip.valid_groups(groups, floating=True):
            return
        ids = set(self.window.panel_ids)
        if enable and enable in flip.members(groups):
            if enable not in ids:
                self.owner._place_float_module(snap, enable)
                ids.add(enable)
            # If this would hide the entire window, reveal the destination
            # rather than letting _keep_members pick an unrelated first group.
            if ids <= flip.suppressed(self.owner.cfg, ids, local_groups=groups):
                groups = flip.revealed(groups, enable)
        elif ids and ids <= flip.hidden({flip.KEY: groups}, floating=True):
            return  # An empty-face preview has no destination to reveal.
        snap['groups'] = groups
        session.workspace_float_apply(snap)

    def toggle(self, pid):
        session = self.session
        if self.workspace_visible(pid):
            self.owner.workspace_float_hide(self.window, pid)
        elif (snap := session.workspace_float_snapshot()) is not None:
            self.owner._place_float_module(snap, pid)
            session.workspace_float_apply(snap, select=pid)

    def customize(self, pid):
        if self.module_locked(pid):
            return
        if not self.workspace_visible(pid):
            self.toggle(pid)
        if self.workspace_visible(pid):
            self.owner.workspace_float_customize(self.window, pid)


_SETTINGS = {
    registry.SWATCH_BAR: ('swatchBarWideForeground', BAR_ELEMENTS),
    registry.HISTORY: ('historyRecordOnStroke', 'historyColumns', 'historyRows'),
    registry.MIXER: ('mixerRows', 'mixerRowHeight', 'mixerRowSpacing', 'mixerSteps',
                     'mixerStepped', 'mixerColorSpace'),
    registry.COLOR_GROUPS: ('colorGroupsCols', 'colorGroupsRows', 'colorGroupsStyle',
                            'colorGroupsAllowDuplicates'),
    registry.SHADING_RAMP: ('shadingRampSteps', 'shadingRampPreset', 'shadingRampHueShift',
                            'shadingRampLightnessSpan', 'shadingRampChromaCurve'),
    registry.MIXING_PAD: ('mixingPadColorSpace', 'mixingPadStepped', 'mixingPadGridSize'),
    registry.slider_panel_id("OKLCh"): ('oklchChromaClipGamut',),
    registry.wheel_panel_id("lch"): ('oklchFixedChromaScale',),
    **{pid: (key,) for pid, key in LAB_SWATCH_KEYS.items()},
}


def float_settings(ids):
    return {key for pid in ids for key in _SETTINGS.get(pid, ())}


class FloatSession:
    """Stable target for callbacks, timers and nested Qt drag loops."""
    _workspace_dragging = False
    _workspace_restoring = False

    def __init__(self, owner, window):
        self.owner = owner
        self._workspace_window = window
        self.reset()

    def reset(self):
        self.claimed = set(self._workspace_window.panel_ids)
        self.initial = self._workspace_state()

    @property
    def cfg(self):
        return self.owner.cfg

    def effective_appearance(self):
        return self.owner.effective_appearance()

    def claim(self, ids):
        # Removed panels stay reserved for Undo until Done/Cancel. Record
        # settings before mounting new members, not on their first edit.
        added = set(ids) - self.claimed
        if not added:
            return
        self.claimed.update(added)
        editor = self.owner.editor_for(self._workspace_window)
        for _, extras, _ in [self.initial, *editor.history_states()]:
            for key in float_settings(added):
                extras['settings'][key] = deepcopy(self.cfg.get(key))
            extras['options'].update(wheel_elements.snapshot(self.cfg, added))
            extras.setdefault('slider_channels', {}).update(snapshot_slider_channels(self.cfg, added))

    def _workspace_changed(self):
        self.owner._workspace_changed(source=self)

    def can_reset_workspace_edits(self) -> bool:
        return self.owner.can_reset_workspace_edits(self._workspace_window)

    def reset_workspace_edits(self) -> bool:
        return self.owner.reset_workspace_edits(self._workspace_window)

    def workspace_set_option(self, key, value):
        if self.owner.editor_for(self._workspace_window) is None:
            return
        if key == 'svLockSpace' or (
            key == 'oklchChromaClipGamut'
            and registry.slider_panel_id("OKLCh") in self._workspace_window.panel_ids
        ) or (
            key == 'oklchFixedChromaScale'
            and registry.wheel_panel_id("lch") in self._workspace_window.panel_ids
        ):
            self.owner.workspace_set_option(key, value, source=self)

    def workspace_set_wheel_option(self, pid, key, value):
        window = self._workspace_window
        editor = self.owner.editor_for(window)
        if editor is None or editor.session is not self or self.owner.floating_windows().get(pid) is not window:
            return False
        if not wheel_elements.set_option(self.cfg, pid, key, value):
            return False
        window.panel(pid).apply_visibility_defaults()
        self.owner._sync_wheel_compare()
        self._workspace_changed()
        return True

    def workspace_set_slider_channel(self, pid, channel, visible):
        window = self._workspace_window
        editor = self.owner.editor_for(window)
        if editor is None or editor.session is not self or self.owner.floating_windows().get(pid) is not window:
            return False
        if not set_slider_channel_visible(self.cfg, pid, channel, visible):
            return False
        self.owner.apply_slider_channel_visibility(pid)
        window.adjust_size_for_content(shrink=True)
        self._workspace_changed()
        return True

    def workspace_float_snapshot(self):
        window = self._workspace_window
        if not self.owner._float_alive(window):
            return None
        node = window.tree()
        opts = local_options(self.cfg, window)
        if opts is None:
            opts = {'groups': [], 'spacing': int(self.cfg.get('sliderDiffSpace', 8)), 'tabs': isinstance(node, tree.Tabs)}
        snapshot = dict(deepcopy(opts), tree=node.to_json(), onTop=window.always_on_top())
        owned = wheel_elements.snapshot(self.cfg, window.panel_ids)
        if owned:
            snapshot[wheel_elements.KEY] = owned
        channels = {p: v for p, v in snapshot_slider_channels(self.cfg, window.panel_ids).items() if v}
        if channels:
            snapshot[SLIDER_CHANNELS_KEY] = channels
        return snapshot

    def _workspace_state(self):
        window = self._workspace_window
        snap = self.workspace_float_snapshot()
        if snap is None:
            return None, {}, None
        keys = float_settings(self.claimed)
        # The shared mode can be edited from any wheel or the swatch bar.
        # Keep it separate from the settings owned exclusively by a panel.
        keys.add('svLockSpace')
        pages = {p: capture_picker(window.panel(p)) for p in window.panel_ids
                 if registry.is_lab_panel(p)}
        extras = {'settings': deepcopy({k: self.cfg.get(k) for k in keys}), 'pages': pages,
                  'options': wheel_elements.snapshot(self.cfg, self.claimed),
                  'slider_channels': snapshot_slider_channels(self.cfg, self.claimed),
                  'presets': deepcopy(self.cfg.get(PRESETS_KEY, {})),
                  'local': local_options(self.cfg, window) is not None,
                  'rect': window.geometry_record(), 'manual': window._user_resized}
        return snap, extras, None

    def _restore_workspace_state(self, state):
        snap, extras, _ = state
        window = self._workspace_window
        if not snap or not self.owner._float_alive(window):
            return
        self._workspace_restoring = True
        try:
            if not self.workspace_float_apply(snap):
                return
            self.cfg[PRESETS_KEY] = deepcopy(extras['presets'])
            changed = False
            for key, value in extras['settings'].items():
                if self.cfg.get(key) != value:
                    changed = True
                    if value is None:
                        self.cfg.pop(key, None)
                    else:
                        self.cfg[key] = deepcopy(value)
            # Include temporarily removed members: Cancel must restore their
            # overrides even when no live widget remains in this window.
            self.owner._restore_wheel_elements(window, extras['options'])
            self.owner._restore_slider_channels(window, extras.get('slider_channels', {}))
            for pid, page_state in extras['pages'].items():
                restore_picker(window.panel(pid), page_state)
            if not extras['local']:
                window._workspace_options = None
                records = self.cfg.get(flip.FLOATS, {})
                for pid in window.panel_ids:
                    records.pop(pid, None)
                self.owner._sync_float_options(window)
                self.owner.sync_floating_picker_visibility()
            if changed:
                self.owner._apply_workspace_settings(self.owner._is_wheel_enabled(), self.owner._is_lab_enabled())
            # Geometry belongs to this edit only, not exported float layouts.
            window._user_resized = extras['manual']
            window.setGeometry(*extras['rect'])
            self.owner._save_floating_state()
        finally:
            self._workspace_restoring = False
        self._workspace_changed()

    def workspace_float_layout(self, key, value):
        snap = self.workspace_float_snapshot()
        if not snap or key not in ('spacing', 'tabs', 'onTop', 'sliderScrollStep') or snap.get(key) == value:
            return
        snap[key] = value
        if key == 'tabs':
            ids = self._workspace_window.tree().panels()
            node = tree.Tabs(ids) if value and len(ids) > 1 else _tile(ids, snap['spacing'])
            snap['tree'] = node.to_json()
        self.workspace_float_apply(snap)

    def workspace_float_apply(self, snapshot, *, select=None):
        window = self._workspace_window
        if not self.owner._float_alive(window):
            return False
        draft = getattr(window, '_workspace_draft', False)
        if not layout_codec.valid_float_snapshot(snapshot, allow_empty=draft):
            return False
        node = tree.from_json(snapshot['tree']) or tree.Split(tree.VERTICAL, ())
        state = library_state(self.owner, window)
        if any(state.module_locked(p) for p in node.panels()):
            return False
        # A normal remount favours the live page, but replay owns the selection.
        if select is None and isinstance(node, tree.Tabs):
            select = node.pages[node.current][0]
        return self.owner._apply_float(window, node, snapshot, select=select)


class FloatWorkspaceMixin:
    _float_mutating = False

    def create_floating_workspace(self):
        """An empty target is an editor draft, never a saved phantom panel."""
        from ui.panels.floating import FloatingPanelWindow
        name = _tr('新浮窗', 'New window')
        window = FloatingPanelWindow('', name, self, no_focus=self.cfg.get('noFocusMode', False))
        window._workspace_draft = True
        self._wire_floating_window(window)
        window.geometry_changed.connect(lambda _: self._save_floating_state())
        window.set_tree(tree.Split(tree.VERTICAL, ()))
        window.setWindowTitle(name)
        window.title_bar.set_title(name)
        window._workspace_options = {'groups': [], 'tabs': False, 'spacing': int(self.cfg.get('sliderDiffSpace', 8))}
        hint = window._draft_hint = QLabel(_tr('从模块库点击或拖入第一个模块', 'Click or drag in your first module'))
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setMinimumHeight(110)
        window.body.layout().insertWidget(0, hint)
        window.resize(288, 160)
        scr = self.screen() or QApplication.primaryScreen()
        screen = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
        pos = self.frameGeometry().topRight()
        x = pos.x() + 12 if pos.x() + 700 < screen.right() else self.x() - 300
        from ui.workspace_editor import free_position
        window.move(free_position(self, window, self, screen, x, pos.y()))
        window.show_without_stealing_focus()
        self.open_workspace(window)
        return window

    def _float_alive(self, window):
        return window is not None and (getattr(window, '_workspace_draft', False) or window in self.floating_windows().values())

    def toggle_floating_workspace(self, window):
        if not self._float_alive(window):
            return
        if self.editor_for(window):
            self.finish_workspace(window)
        else:
            self.open_workspace(window)

    def close_floating_workspace(self, window):
        """Close a local group atomically, without activating a different main wheel."""
        if not self._float_alive(window):
            return
        if getattr(window, '_workspace_draft', False):
            self.finish_workspace(window, cancel=True)
            return
        if self.editor_for(window) is not None:
            self.finish_workspace(window)
        self._float_mutating = True
        try:
            self._set_float_members(window, window.panel_ids, ())
            self._retire_floating_window(window)
            self._sync_wheel_stack()
            self.refresh_slider_visibility_and_order()
        finally:
            self._float_mutating = False
        self._save_floating_state(persist=False)
        self._refresh_floating_hotkeys_state(settled=True)
        self._workspace_changed()

    def _can_add_to_float(self, window, pid):
        return window is not None and not library_state(self, window).module_locked(pid)

    def _window_faces(self, window):
        if window is None:
            return flip.groups(self.cfg)
        return (local_options(self.cfg, window) or {}).get('groups', [])

    def _sync_float_options(self, window):
        opts = local_options(self.cfg, window)
        sync_face_buttons(self.cfg, window, opts)
        # A pre-existing tear-off can acquire local options without being
        # remounted. Cancelling that edit must also restore its old mode.
        lab = window._panels.get(registry.LAB_FLOAT_ID)
        if getattr(lab, 'is_floating_lab_page', False):
            lab.set_mode_locked(opts is not None or registry.OKLAB_FLOAT_ID in window._panels)
            window._update_window_title()
        editing = self.editor_for(window) is not None
        window.set_allow_tab_drops(opts['tabs'] if opts else bool(self.cfg.get('slidersTabs')), editing=editing)
        if opts:
            window.panel_host.set_stack_spacing(opts['spacing'])

    def workspace_float_customize(self, window, pid):
        if window is None or self.floating_windows().get(pid) is not window:
            return
        if not self.editor_for(window):
            self.open_workspace(window)
        for i, group in enumerate(self._window_faces(window)):
            if pid in group['front' if group['flipped'] else 'back']:
                self.workspace_flip_at(window, i)
                break
        self.editor_for(window).customize(pid)

    def workspace_float_hide(self, window, pid):
        if window is None or self.floating_windows().get(pid) is not window:
            return
        if len(window.panel_ids) == 1:
            if getattr(window, '_workspace_draft', False):
                snap = self.editor_for(window).session.workspace_float_snapshot()
                snap.pop(wheel_elements.KEY, None)
                snap.pop(SLIDER_CHANNELS_KEY, None)
                snap.update(tree=tree.Split(tree.VERTICAL, ()).to_json(), groups=_keep_members(snap['groups'], ()))
                self.editor_for(window).session.workspace_float_apply(snap)
                return
            if local_options(self.cfg, window):
                self.close_floating_workspace(window)
                return
            if self.editor_for(window) is not None:
                self.finish_workspace(window)
            if registry.is_lab_panel(pid):
                self.dock_panel(pid)
            else:
                self.workspace_hide(pid)
            return
        editor = self.editor_for(window) or self.open_workspace(window)
        # A tab switch may not have reached the idle history tick yet.
        node = window.tree()
        if isinstance(node, tree.Tabs):
            editor.changed()
        snap = editor.session.workspace_float_snapshot()
        node = rearrange.remove_panel(node, pid)
        snap.get(wheel_elements.KEY, {}).pop(pid, None)
        channels = snap.get(SLIDER_CHANNELS_KEY)
        if isinstance(channels, dict):
            channels.pop(pid, None)
            if not channels:
                snap.pop(SLIDER_CHANNELS_KEY, None)
        snap.update(tree=node.to_json(), groups=_keep_members(snap['groups'], node.panels()))
        editor.session.workspace_float_apply(snap)

    def _place_float_module(self, snap, pid, target=None):
        node = tree.from_json(snap['tree'])
        if node is None or not node.panels():
            node = tree.Leaf(pid)
        elif target:
            node = rearrange.drop_panels(node, (pid,), *target, stack_column=False)
            snap['groups'] = flip.follow_order(snap['groups'], node.panels(), floating=True)
        elif pid not in node.panels():
            if snap['tabs']:
                anchor = node.pages[node.current][-1] if isinstance(node, tree.Tabs) else node.panels()[-1]
                node = rearrange.insert_panel(node, pid, anchor, rearrange.CENTER)
            elif isinstance(node, tree.Split) and node.orientation == tree.VERTICAL and not node.resizable:
                node = rearrange.append_panel(node, pid)
            else:
                # A click has no target. Keep the new row outside any nested tabs.
                node = tree.Split(tree.VERTICAL, (node, tree.Leaf(pid)), (), False, snap['spacing'])
        snap['tree'] = node.to_json()
        if len(node.panels()) > 1:
            snap['tabs'] = isinstance(node, tree.Tabs)
        existing_ch = snapshot_slider_channels(self.cfg, (pid,)).get(pid)
        if existing_ch:
            snap.setdefault(SLIDER_CHANNELS_KEY, {})[pid] = existing_ch

    def _set_float_members(self, window, old, ids):
        windows = self.floating_windows()
        added = [p for p in ids if p not in old]
        for pid in added:
            windows[pid] = window
        self.panel_host.set_floating_panels(off_main_panels(self, windows), remount=False)
        for pid in added:
            if registry.is_lab_panel(pid):
                widget = self._new_floating_lab_page(pid)
            else:
                widget = self.panel_widget(pid)
                if registry.is_wheel_panel(pid):
                    self.wheel_stack.removeWidget(widget)
                    widget = self._wrap_floating_wheel(pid, widget)
            window._panels[pid] = widget
            widget.installEventFilter(window)
        if len(ids) > 1 or ids[:1] != old[:1]:
            window._title_override = None
        # Register replacements first so removing the last former member never
        # retires this window or changes the editor target midway through apply.
        for pid in old:
            if pid in ids:
                continue
            windows.pop(pid, None)
            window.take_panel(pid)
            if registry.is_lab_panel(pid):
                self._release_floating_lab_page(pid)
            elif registry.is_wheel_panel(pid):
                page = self._floating_wheel_pages.pop(pid)
                page.take_panel()
                self._floating_preview_boxes.remove(page.preview)
                page.deleteLater()
                getattr(self, '_wheel_float_origin', {}).pop(pid, None)
        self.panel_host.set_floating_panels(off_main_panels(self, windows), remount=False)

    def _restore_wheel_elements(self, window, options):
        changed = wheel_elements.restore(self.cfg, options)
        if changed:
            for pid in changed.intersection(window._panels):
                window.panel(pid).apply_visibility_defaults()
            self._sync_wheel_compare()

    def _restore_slider_channels(self, window, channels):
        changed = restore_slider_channels(self.cfg, channels)
        if changed:
            self.apply_slider_channel_visibility(changed)
            if window is not None and self._float_alive(window) and window.panel_ids:
                window.adjust_size_for_content(shrink=True)

    def _apply_float(self, window, node, snapshot, *, select=None):
        opts = {k: deepcopy(snapshot[k]) for k in ('groups', 'spacing', 'tabs', 'sliderScrollStep') if k in snapshot}
        opts['groups'] = _keep_members(opts['groups'], node.panels())
        node = flip.arrange(node, opts['groups'])
        old = window.panel_ids
        editor = self.editor_for(window)
        if editor:
            editor.session.claim(node.panels())
        members_changed = set(node.panels()) != set(old)
        window._face_tabs, restore = flip.switch_tabs(
            self._window_faces(window), opts['groups'], window.panel_host.selected_tab_panels(),
            getattr(window, '_face_tabs', {}))
        self._float_mutating = True
        try:
            if members_changed:
                self._set_float_members(window, old, node.panels())
            self._restore_wheel_elements(window, snapshot.get(wheel_elements.KEY, {}))
            snap_channels = snapshot.get(SLIDER_CHANNELS_KEY, {})
            target_channels = {
                pid: dict(snap_channels.get(pid, {}))
                for pid in node.panels()
                if pid in SLIDER_CHANNEL_PANELS
            }
            self._restore_slider_channels(window, target_channels)
            if getattr(window, '_workspace_draft', False):
                window._draft_hint.setVisible(not node.panels())
                if not node.panels():
                    window.panel_id = window.title_bar.panel_id = ''
                    window.setWindowTitle(_tr('新浮窗', 'New window'))
                    window.title_bar.set_title(window.windowTitle())
            window._workspace_options = opts
            self._sync_float_options(window)
            if members_changed or node != window.tree():
                window.set_tree(node)
            if members_changed:
                self._sync_wheel_stack()
                self.refresh_slider_visibility_and_order()
            self.sync_floating_picker_visibility()
            window.panel_host.set_stack_spacing(opts['spacing'])
            for pid in restore:
                window.panel_host.select_drop_page(pid)
            if select is not None:
                window.panel_host.select_drop_page(select)
            if window.always_on_top() != snapshot['onTop']:
                window.set_always_on_top(snapshot['onTop'])
            if node.panels():
                window.adjust_size_for_content(shrink=True)
            else:
                window.setMinimumHeight(120)
                window.resize(window.width(), 160)
                window.show_without_stealing_focus()
        finally:
            self._float_mutating = False
        self._save_floating_state(persist=False)
        self._workspace_changed()
        return True

    def _float_order_changed(self, window, node):
        opts = local_options(self.cfg, window)
        if opts and not self._float_mutating:
            opts['groups'] = flip.follow_order(opts['groups'], node.panels(), floating=True)
            opts['tabs'] = isinstance(node, tree.Tabs)
            sync_face_buttons(self.cfg, window, opts)
            self._save_floating_state()

    def workspace_flip_at(self, window, index):
        if window is None:
            self.workspace_flip(index)
            return
        if not self._float_alive(window):
            return
        opts = deepcopy(local_options(self.cfg, window))
        if opts and 0 <= index < len(opts['groups']):
            group = opts['groups'][index]
            group['flipped'] = not group['flipped']
            # _keep_members repairs a fully hidden preset by revealing the
            # first populated group. A targeted flip must never flip a neighbour.
            hidden = flip.suppressed(self.cfg, window.panel_ids, local_groups=opts['groups'])
            if set(window.panel_ids) <= hidden:
                return
            self._apply_float(window, window.tree(), dict(opts, onTop=window.always_on_top()))

    def workspace_flip_target(self, window, target, *, from_button=False):
        # A drag can reorder groups while a menu is open. Resolve by members,
        # never by name or position. Only direct buttons require two faces.
        if window is not None and not self._float_alive(window):
            return
        for index, group in enumerate(self._window_faces(window)):
            if flip.face_identity(group) != target:
                continue
            if from_button:
                disabled = (flip.suppressed(self.cfg, window.panel_ids, local_groups=[])
                            if window else self._main_face_disabled())
                if not flip.button_available(group, disabled):
                    return
            self.workspace_flip_at(window, index)
            return

    def workspace_face_at(self, global_pos=None):
        pos = global_pos if global_pos is not None else QCursor.pos()
        widget = QApplication.widgetAt(pos)
        if widget is None:
            return None
        window = widget.window()
        if window is self:
            window = None
        elif not self._float_alive(window):
            return None

        def hit(panel):
            return panel is not None and (widget is panel or panel.isAncestorOf(widget))

        groups = self._window_faces(window)
        for index, g in enumerate(groups):
            for pid in g['back' if g['flipped'] else 'front']:
                if window is not None:
                    panel = window.panel(pid)
                elif pid == flip.WHEEL:
                    # Older layouts used one face for the whole picker.
                    if any(map(hit, self.wheel_panels.values())):
                        return None, index
                    panel = self.stack if self.stack.currentIndex() == 0 else None
                elif registry.is_lab_panel(pid):
                    # A legacy LAB member covers all physical planes as well
                    # as the active tab until the board is edited explicitly.
                    for plane in registry.LAB_PANELS:
                        if flip.member_for(groups, plane) != pid:
                            continue
                        host = self.picker_drop.host_owning(plane)
                        if host is not None and hit(host.widget_for(plane)):
                            return None, index
                    current = registry.lab_panel_id(self.cfg.get('visualizerMode'))
                    if self.stack.currentIndex() != 1 or pid != flip.member_for(groups, current):
                        continue
                    panel = self.stack
                else:
                    panel = self.panel_widget(pid)
                if hit(panel):
                    return window, index
        return None

    def workspace_face_menu(self, menu, window=None):
        count = 0
        for group in self._window_faces(window):
            if not group['front'] and not group['back']:
                continue
            side = _tr('正面', 'Front') if group['flipped'] else _tr('背面', 'Back')
            label = group['name'].replace('&', '&&')
            action = menu.addAction(f'{label} → {side}')
            target = flip.face_identity(group)
            action.triggered.connect(lambda _, t=target: self.workspace_flip_target(window, t))
            count += 1
        if count:
            menu.addSeparator()
