"""Read current host membership once, without taking geometry or history snapshots."""
from core.color_modules import normalize_wheel_module_tabs
from ui.panels import flip, registry
from ui.panels.placement import LibraryState, WorkspaceLayout


def float_reservations(owner):
    return {p: w for w, editor in getattr(owner, '_float_editors', {}).items()
            for p in editor.session.claimed}


def off_main_panels(owner, windows):
    """Park removed float members until their Undo/Cancel path is closed."""
    return set(windows).union(float_reservations(owner))


def applied_side_width(owner) -> int:
    """Space already added by the controller, not Qt's transient size hint."""
    return getattr(getattr(owner, 'picker_drop', None), '_side_width_extra', 0)


def undocked_width(owner, total_width: int) -> int:
    """Persist the centre only. Side columns are reconstructed from pickerDocks."""
    return total_width - applied_side_width(owner)


def docked_width(owner, centre_width: int) -> int:
    """Zoom the centre and any matching side wheels together."""
    docks = getattr(owner, 'picker_drop', None)
    return docks.window_width_for_centre(centre_width) if docks is not None else centre_width


def configure_tab_drops(owner, target, *, always=False):
    """Main workspace grips cover the column, edge docks and ordinary floats."""
    cfg = getattr(owner, 'cfg', None) or {}
    editing = bool(cfg.get('panelDrag') and getattr(owner, '_main_workspace_open', False))
    target.set_allow_tab_drops(always or cfg.get('slidersTabs', False), editing=editing)


def can_accept_grip(owner, pid, *, from_column=False):
    """Check the source of a main-host drop, never a floating return."""
    layout = workspace_layout(owner)
    if not layout.accepts_main_drop((pid,)):
        return False
    if registry.is_wheel_panel(pid):
        return True
    if registry.is_lab_panel(pid):
        from ui.panels.drag import active_library_drag

        # Only this window's library may introduce an unmounted plane.
        pending = active_library_drag()
        if pending is not None:
            return pending.panel_id == pid and getattr(owner, 'panel_host', None) in pending.hosts
        if pid in layout.docked_planes:
            return True
        # An ordinary grip must match the canvas showing in the shared slot.
        cfg = getattr(owner, 'cfg', {})
        stack = getattr(owner, 'stack', None)
        pane = getattr(owner, 'pane_lab', None)
        return (stack is not None and stack.currentIndex() == 1
                and pid in layout.main and pid == registry.lab_panel_id(cfg.get('visualizerMode'))
                and not flip.picker_masked(cfg, 'showLabVisualizer')
                and (pane is None or pane.isVisible()))
    ctrl = getattr(owner, 'picker_drop', None)
    if ctrl is None:
        return False
    return ctrl.host_owning(pid) is not None if from_column else ctrl.owns_panel(pid)


def workspace_layout(owner):
    cfg = getattr(owner, 'cfg', {})
    active = getattr(owner, '_current_module', 'hsv')
    tabs = normalize_wheel_module_tabs(cfg.get('wheelModuleTabs'), cfg.get('wheelModuleOrder'), active)
    host = getattr(owner, 'panel_host', None)
    docks = getattr(owner, 'picker_drop', None) if host is not None else None
    windows = owner.floating_windows() if hasattr(owner, 'floating_windows') else {}
    main = getattr(owner, '_main_edit', None)
    return WorkspaceLayout.resolve(
        cfg, active=active, tabs=tabs,
        column=host.layout_ids() if host is not None else (),
        edges=(pid for h in docks.edge_hosts() for pid in h.layout_ids()) if docks is not None else (),
        floating=windows,
        local=(p for p, w in windows.items() if getattr(w, '_workspace_options', None)),
        reserved=float_reservations(owner),
        main_claims=main.claimed if main is not None else (),
    )


def library_state(owner, window=None):
    layout = workspace_layout(owner)
    if window is None:
        return LibraryState(layout)
    missing = frozenset(p for p in registry.all_face_ids(floating=True)
                        if not registry.is_lab_panel(p) and p not in layout.floating
                        and owner.panel_widget(p) is None)
    return LibraryState(layout, window, missing)
