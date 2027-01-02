"""GUI-thread handoff barrier shared by update, elevation and tray exit."""
from functools import wraps

from core import config, startup_gate
from core.system_state import current
from ui.lazy_views import mounted


def editable(action):
    """Admission for commands and asynchronous mutations, including non-widget events."""
    @wraps(action)
    def dispatch(self, *args, **kwargs):
        owner = getattr(self, '_parent', None) or self
        if not getattr(owner, '_exiting', False):
            return action(self, *args, **kwargs)
        return False

    # Preserve zero-argument Qt slots: clicked(bool) would pass an otherwise
    # unused checked argument to a variadic wrapper.
    if action.__code__.co_argcount == 1 and not action.__code__.co_kwonlyargcount:
        @wraps(action)
        def invoke(self):
            return dispatch(self)
        return invoke
    return dispatch


def cancel_exit(owner):
    config.resume_writes()
    owner._exiting = False
    for widget in getattr(owner, '_exit_disabled', ()):
        try:
            widget.setEnabled(True)
        except RuntimeError:  # A committed import retired this old float.
            pass
    owner._exit_disabled = []
    if getattr(owner, '_exit_was_enabled', False):
        owner.setEnabled(True)
    sidebar = mounted(owner, 'settings_sidebar')
    if sidebar is not None and not getattr(sidebar, '_transaction', None):
        sidebar.setEnabled(True)
    if startup_gate._primary is not None:
        startup_gate._primary.cancel_exit()


def prepare_exit(owner, sidebar=None):
    """No event pumping: edits cannot race the final snapshot or launch."""
    if getattr(owner, '_exiting', False):
        raise RuntimeError('Exit already in progress')
    owner._exiting = True
    try:
        with config.write_scope(config.begin_handoff()):
            _collect(owner, sidebar)
    except Exception:
        cancel_exit(owner)
        raise


def _collect(owner, sidebar):
    if startup_gate._primary is not None:
        startup_gate._primary.begin_exit()
    owner._exit_was_enabled = bool(getattr(owner, 'isEnabled', lambda: False)())
    if owner._exit_was_enabled:
        owner.setEnabled(False)
    if sidebar is None:
        sidebar = mounted(owner, 'settings_sidebar')
    owner._exit_disabled = []
    _freeze_controls(owner, sidebar)
    if config.backup_owns_disk():
        # Restore takes effect on restart. The old controls are no longer a
        # source of persisted state, even after a cancelled updater launch.
        config.finish_writes()
    else:
        _snapshot(owner, sidebar)


def _freeze_controls(owner, sidebar):
    # Top-level editors, floats and tray menus are not necessarily children
    # of the main widget. Restore only controls we disabled on cancellation.
    menu = getattr(owner, 'tray_menu', None)
    # A disabled menu alone does not stop QAction.trigger() mutating its
    # check state before the business callback gets control.
    actions = menu.actions() if menu is not None else ()
    for widget in (*actions, menu, sidebar, mounted(owner, 'workspace_editor'),
                   *set(getattr(owner, 'floating_windows', dict)().values()),
                   *getattr(owner, '_float_editors', {}).values()):
        if widget is not None and getattr(widget, 'isEnabled', lambda: False)():
            widget.setEnabled(False)
            owner._exit_disabled.append(widget)


def _snapshot(owner, sidebar):
    dismiss = getattr(owner, 'dismiss_active_popup', None)
    if callable(dismiss):
        dismiss(restore_pos=True)
    timer = getattr(owner, '_save_zoom_timer', None)
    if timer is not None:
        timer.stop()
    picker = mounted(owner, 'picker_drop')
    docked = picker.all_docked_hosts() if picker is not None else ()
    for host in [getattr(owner, 'panel_host', None), *docked,
                 *(win.panel_host for win in set(getattr(owner, 'floating_windows', dict)().values()))]:
        if host is not None:
            host.flush_pending_split_resize()
    if getattr(owner, 'floating_windows', dict)():
        owner._save_floating_state(persist=False, committed_only=True)
    if getattr(owner, '_workspace_active', False) and not config.queued_writes_enabled():
        owner.finish_all_workspaces()
        if getattr(owner, '_main_edit', None) is not None:
            raise OSError('Workspace edit still open')
    flush = getattr(owner, '_flush_module_config_save', None)
    if callable(flush):
        flush()
    if sidebar is not None:
        slider = mounted(sidebar, 'zoom_slider')
        if slider is not None and slider.isSliderDown():
            sidebar.collect_zoom_slider()
        sidebar._persist_config()
    geometry = getattr(owner, 'save_window_geometry', None)
    if callable(geometry):
        geometry()
    if (service := current()) is not None:
        service.join()
    if sidebar is not None and getattr(sidebar, '_transaction', None):
        if not sidebar._consume_transaction(exiting=True):
            raise OSError('Settings transaction failed')
        _freeze_controls(owner, sidebar)  # language/layout may have replaced menu or floats
    if config.queued_writes_enabled() and isinstance(getattr(owner, 'cfg', None), dict):
        document = owner.cfg
        if getattr(owner, '_main_workspace_open', False):
            # Do not tear down the live widgets/history on a failed handoff.
            document = dict(document, panelDrag=False,
                            workspaceView='lab' if owner.stack.currentIndex() == 1 else 'wheel')
            if not owner.workspace_editor.switcher.session.finish(into=document):
                raise OSError('Workspace edit cannot be saved')
        config.save_hotkey_config_checked(document)
    config.finish_writes()
