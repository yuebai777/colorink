"""Per-software edit sessions. Only the active layout is mounted in the main window."""
from copy import deepcopy
from dataclasses import dataclass

from core import config
from ui.panels import layout_codec
from ui.panels.edit_history import EditHistory
from ui.workspace_presets import PRESETS_KEY, current_snapshot, preset_by_id, presets_by_id, sync_preset_settings
from ui.workspace_theme import tr_bi as _tr

APP_NAMES = {'ps': 'Photoshop', 'csp': 'CSP', 'sai': 'SAI 2',
             'udm': '优动漫 PAINT', 'photocraft': 'PhotoCraft'}


@dataclass
class Draft:
    baseline: dict
    snapshot: dict
    history: EditHistory

    @property
    def dirty(self):
        return self.snapshot != self.baseline


def _mapping(cfg, key):
    value = cfg.get(key)
    return value if isinstance(value, dict) else {}


class WorkspaceDrafts:
    def __init__(self, editor):
        self.editor = editor
        self.main = editor.main
        self.initial = current_snapshot(self.main)
        self.switching = False
        self.drafts = {}
        self.choices = {}
        # An unmatched canvas is a general workspace, never silently overwrite
        # a drawing app's preset just because that app was detected earlier.
        app = getattr(self.main, '_workspace_loaded_app', None)
        if not app:
            app = getattr(self.main, '_workspace_foreground_app', None)
        if not app:
            app = self.main.cfg.get('syncSoftware')
        self.app = config.normalize_app_appearance_id(app)
        key = _mapping(self.main.cfg, 'workspaceByApp').get(self.app)
        bound = preset_by_id(self.main.cfg, key)
        self.key = key if bound else None
        if bound and layout_codec.layout_signature(self.initial) != layout_codec.layout_signature(bound):
            self.app = self.key = None
        self.start_app = self.app
        self._start(self.initial, editor._edit_history)

    def binding(self, app, catalog):
        key = _mapping(self.main.cfg, 'workspaceByApp').get(app)
        return key if isinstance(key, str) and key in catalog else None

    def recent(self, app, cfg=None):
        values = _mapping(self.main.cfg if cfg is None else cfg, 'workspaceRecentPresets').get(app)
        return [key for key in values if isinstance(key, str)] if isinstance(values, list) else []

    def _remember(self, app, key, cfg=None):
        if app and key:
            cfg = self.main.cfg if cfg is None else cfg
            recents = _mapping(cfg, 'workspaceRecentPresets')
            names = list(dict.fromkeys([key, *self.recent(app, cfg)]))[:3]
            cfg['workspaceRecentPresets'] = {**recents, app: names}

    def _start(self, live, history):
        self.current = Draft(live, live, history)
        self.drafts[self.app, self.key] = self.current

    def capture(self):
        self.current.snapshot = current_snapshot(self.main)

    def switch(self, app, key=None, *, choose=False):
        editor = self.editor
        if self.switching or not editor._history_active():
            return
        if not choose:
            key = self.choices.get(app, _mapping(self.main.cfg, 'workspaceByApp').get(app))
        selected = preset_by_id(self.main.cfg, key)
        if selected is None:
            key = None
        if (app, key) == (self.app, self.key):
            return
        # Close live grips before capture so temporary grip heights never
        # leak into another draft's floating window geometry.
        for window in tuple(self.main._float_editors):
            self.main.finish_workspace(window)
        editor.changed()
        self.capture()
        target = self.drafts.get((app, key))
        snapshot = target.snapshot if target else selected or self.initial
        self.switching = True
        try:
            geometry_only = self.main.workspace_apply(snapshot, current=self.current.snapshot)
            self.app, self.key = app, key
            self.choices[app] = key
            state = self.main._workspace_state()
            live = current_snapshot(self.main)
            if target is None:
                history = EditHistory()
                history.reset(state)
                self._start(live, history)
            else:
                self.current = target
                # Library and global preferences belong to the whole editor.
                # Undoing a layout must never rewind another app's saves.
                for _, extras, _ in target.history.states():
                    for field, value in state[1].items():
                        if field != layout_codec.WINDOW_RECT_KEY and extras.get(field) != value:
                            extras[field] = deepcopy(value)
                target.history.current = state
                if not target.dirty:
                    target.baseline = live
                target.snapshot = live
            editor._edit_history = self.current.history
        finally:
            self.switching = False
        editor._sync_history_buttons()
        # We just captured live. Moving HWNDs cannot change module ownership.
        if geometry_only:
            editor.switcher.refresh()
            if editor.pages.currentWidget() is editor._presets:
                editor.presets.refresh_active()
        else:
            editor._refresh_after_change(captured=True)
        if editor.pages.currentWidget() is editor._presets:
            editor.app.setCurrentIndex(max(0, editor.app.findData(app)))
            editor._refresh_binding()

    def _write(self, app, key, snapshot, *, name=None, cfg=None):
        """Copy on edit for built-ins and layouts shared by multiple apps."""
        cfg = self.main.cfg if cfg is None else cfg
        bindings = _mapping(cfg, 'workspaceByApp')
        library = _mapping(cfg, PRESETS_KEY)
        if name is None:
            shared = any(other != app and value == key for other, value in
                         (*bindings.items(), *self.choices.items(), *self.drafts))
            if key and key.startswith('custom:') and not shared:
                name = key[7:]
            else:
                base = APP_NAMES.get(app, _tr('我的工作区', 'My workspace'))
                name = base
                i = 2
                while name in library:
                    name = f'{base} {i}'
                    i += 1
        cfg[PRESETS_KEY] = {**library, name: deepcopy(snapshot)}
        return 'custom:' + name

    def save(self, name=None):
        """Explicit saves survive Cancel. Do not checkpoint any other draft."""
        self.capture()
        if not layout_codec.valid_snapshot(self.current.snapshot):
            self.editor.presets._error()
            return
        old = (self.app, self.key)
        self.key = self._write(*old, self.current.snapshot, name=name)
        self.drafts.pop(old)
        self.drafts[self.app, self.key] = self.current
        self.choices[self.app] = self.key
        self.current.baseline = self.current.snapshot
        cfg = self.main.cfg
        if self.app:
            cfg['workspaceByApp'] = {**_mapping(cfg, 'workspaceByApp'), self.app: self.key}
            self._remember(self.app, self.key)
        # Patch only the committed name and binding into the cancel/undo states.
        for _, extras, _ in [self.main._main_edit.initial, *self.current.history.states()]:
            extras[PRESETS_KEY] = {**_mapping(extras, PRESETS_KEY),
                                   self.key[7:]: deepcopy(self.current.snapshot)}
            if self.app:
                extras['workspaceByApp'] = {**_mapping(extras, 'workspaceByApp'), self.app: self.key}
        self._persist(changed_apps=(self.app,) if self.app else ())
        if self.app == self.start_app:
            edit = self.main._main_edit
            edit.initial = deepcopy(self.current.snapshot), edit.initial[1], self.main.stack.currentIndex()
        if self.editor._presets is not None:
            self.editor.presets.refresh()
        self.editor._refresh_binding()
        self.editor.changed()
        self.editor.switcher.refresh()

    def _persist(self, *, changed_apps=()):
        sync_preset_settings(self.main)
        timer = getattr(self.main, '_workspace_switch_timer', None)
        if not timer or not timer.isActive():
            fg = config.normalize_app_appearance_id(
                getattr(self.main, '_workspace_foreground_app', None))
            if fg and (self.app == fg or (self.app is None and fg not in changed_apps)):
                self.main._workspace_pending_app = fg
            else:
                self.main._workspace_pending_app = None
        config.save_hotkey_config(self.main.cfg)

    def finish(self, *, into=None):
        """Stage into an exit document without retiring a still-retryable editor."""
        self.capture()
        cfg = self.main.cfg if into is None else into
        catalog = presets_by_id(cfg)
        old_bindings = dict(_mapping(cfg, 'workspaceByApp'))
        bindings = dict(old_bindings)
        # Validate all drafts before writing any of them. Deleted presets
        # must stay deleted even when a previous edit is still in memory.
        live = {slot: draft for slot, draft in self.drafts.items()
                if not slot[1] or slot[1] in catalog}
        dirty = {slot for slot, draft in live.items()
                 if draft.dirty and (any(slot) or len(live) > 1)}
        if any(not layout_codec.valid_snapshot(live[slot].snapshot) for slot in dirty):
            self.editor.presets._error()
            return False
        written_keys = set()
        for (app, key), draft in live.items():
            selected = self.choices.get(app, self.binding(app, catalog)) == key
            if (app, key) in dirty:
                key = self._write(app, key, draft.snapshot, cfg=cfg)
                written_keys.add(key)
                self._remember(app, key, cfg)
            if app and selected and key:
                bindings[app] = key
        for app in self.choices:
            self._remember(app, bindings.get(app), cfg)
        if bindings != _mapping(cfg, 'workspaceByApp'):
            cfg['workspaceByApp'] = bindings
        if into is not None:
            return True
        self.main._workspace_loaded_app = self.app
        if self.choices or dirty:
            changed_apps = {app for app in set(bindings) | set(old_bindings)
                            if bindings.get(app) != old_bindings.get(app)}
            changed_apps.update(app for app, _ in dirty if app)
            changed_apps.update(app for app, key in bindings.items() if key in written_keys)
            self._persist(changed_apps=changed_apps)
        return True
