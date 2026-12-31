"""Floating-window drag handoff and legacy cross-window drop support."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from PyQt6.QtCore import QPoint, QRect, QTimer
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QWidget

from ui.panels import rearrange, registry, transitions
from ui.panels.drag import PanelTitleBar, active_library_drag, is_panel_drag_active
from ui.panels.floating import FloatingPanelWindow
from ui.panels.tree import Node
from ui.window.placements import off_main_panels


@dataclass(frozen=True, slots=True)
class _FloatingDrop:
    target: tuple[str, str]
    window: FloatingPanelWindow
    tree: Node
    source: FloatingPanelWindow | None
    source_tree: Node | None
    widget: QWidget
    main_edit: object | None


class FloatingHandoffMixin:

    @cached_property
    def _pending_floating_drops(self) -> dict[str, _FloatingDrop]:
        return {}

    def _floating_panel_busy(self, pid, window=None) -> bool:
        reserved = getattr(self, '_reserved_elsewhere', None)
        return pid in self._pending_floating_drops or bool(reserved and reserved(pid, window))

    def _is_over_main_window(self, global_pos) -> bool:
        """True when global_pos falls inside the visible main window."""
        if not hasattr(self, "mapToGlobal") or not hasattr(self, "size"):
            return False
        if not self.isVisible() or self.isHidden():
            return False
        rect = QRect(self.mapToGlobal(QPoint(0, 0)), self.size())
        return rect.contains(global_pos)

    def _point_over_picker(self, global_pos) -> bool:
        """True when the point is over the main picker view or its strip."""
        for name in ("stack", "picker_tab_container"):
            widget = getattr(self, name, None)
            if widget is None or not widget.isVisible():
                continue
            try:
                rect = QRect(widget.mapToGlobal(QPoint(0, 0)),
                             widget.size())
            except RuntimeError:
                continue
            if rect.contains(global_pos):
                return True
        return False

    def _host_point(self, global_pos):
        """Where a global point falls inside the panel host, or None."""
        host = getattr(self, "panel_host", None)
        # isHidden(), not isVisible(): the latter is False for a window that
        # simply has not been shown yet, and this runs during startup too.
        if host is None or host.isHidden():
            return None
        rect = QRect(host.mapToGlobal(QPoint(0, 0)), host.size())
        if not rect.contains(global_pos):
            return None
        return host.mapFromGlobal(global_pos)

    def _floating_moving(self, panel_id: str, global_pos) -> None:
        """Dragging a floating window over the column, Color Map, or another floating window previews the landing."""
        windows = self.floating_windows()
        source_window = windows.get(panel_id)
        if not panel_id or source_window is None or not self._movable_float(source_window):
            return
        host = getattr(self, "panel_host", None)
        pdrop = getattr(self, "picker_drop", None)

        if any(map(registry.is_lab_panel, source_window.panel_ids)):
            for win in set(windows.values()):
                if not self._floating_window_dead(win):
                    win.clear_drop_hint()
            if host is not None:
                host.clear_drop_hint()
            if pdrop is not None:
                pdrop.set_floating_drag_guides(False)
                pdrop.hide_drop_hint(immediate=True)
                for edge_host in pdrop.edge_hosts():
                    edge_host.clear_drop_hint()
            return

        target_win = None
        target_pos = None
        for win in set(windows.values()):
            if win is source_window or not self._ordinary_float(win) or not win.isVisible():
                continue
            hp = win.host_point_from_global(global_pos)
            if hp is not None:
                target_win = win
                target_pos = win.mapFromGlobal(global_pos)
                break

        source_pids = source_window.panel_ids

        edge_hit = None
        picker_hit = None
        if target_win is None and pdrop is not None:
            pdrop.set_floating_drag_guides(
                self._is_over_main_window(global_pos),
                panel_ids=source_pids,
            )
            edge_hit = pdrop.edge_host_point_at(global_pos, source_pids, from_floating=True)
            if edge_hit is None:
                picker_hit = pdrop.show_drop_hint(global_pos, source_pids, from_floating=True)
            else:
                pdrop.hide_drop_hint(immediate=True)
        elif pdrop is not None:
            pdrop.set_floating_drag_guides(False)
            pdrop.hide_drop_hint(immediate=True)

        main_point = (
            self._host_point(global_pos)
            if (target_win is None and edge_hit is None and picker_hit is None)
            else None
        )
        if (main_point is not None
                and registry.is_wheel_panel(panel_id)
                and not bool(getattr(self, "cfg", {}).get("panelDrag", False))):
            origins = getattr(self, "_wheel_float_origin", None) or {}
            if origins.get(panel_id, "picker") != "host":
                main_point = None

        for win in set(windows.values()):
            if self._floating_window_dead(win):
                continue
            if win is target_win and target_pos is not None:
                win.show_drop_hint(target_pos)
            else:
                win.clear_drop_hint()

        if pdrop is not None:
            for edge_host in pdrop.edge_hosts():
                if edge_hit is not None and edge_host is edge_hit[0]:
                    edge_host.show_drop_hint(edge_hit[1])
                else:
                    edge_host.clear_drop_hint()

        if host is not None:
            if target_win is None and main_point is not None:
                host.show_drop_hint(main_point)
            else:
                host.clear_drop_hint()

        if source_window is not None and not self._floating_window_dead(source_window):
            hover_dock = bool(target_win is not None or edge_hit is not None or picker_hit is not None or main_point is not None)
            source_window.set_drag_dimmed(hover_dock)

    def _floating_dropped(self, panel_id: str, global_pos) -> None:
        """A floating window was dragged and released."""
        windows = self.floating_windows()
        source_window = windows.get(panel_id)
        if source_window is None or self._floating_window_dead(source_window):
            return

        source_window.set_drag_dimmed(False)
        for win in set(windows.values()):
            if self._floating_window_dead(win):
                continue
            win.clear_drop_hint()
        host = getattr(self, "panel_host", None)
        if host is not None:
            host.clear_drop_hint()
        pdrop = getattr(self, "picker_drop", None)
        if pdrop is not None:
            pdrop.set_floating_drag_guides(False)
            pdrop.hide_drop_hint(immediate=True)
            for edge_host in pdrop.edge_hosts():
                edge_host.clear_drop_hint()

        # A plane is a separate canvas. Moving a window containing one is
        # never an implicit close/dock, regardless of the first tab's ID.
        if not self._movable_float(source_window) or any(map(registry.is_lab_panel, source_window.panel_ids)):
            self._save_floating_state()
            return

        snapshot = transitions.capture_window_snapshot(source_window)
        no_focus = bool(getattr(self, "cfg", {}).get("noFocusMode", True))

        # 1. Dropped on another floating window?
        for target_win in set(windows.values()):
            if (target_win is source_window or not self._ordinary_float(target_win)
                    or not target_win.isVisible()):
                continue
            hp = target_win.host_point_from_global(global_pos)
            if hp is not None:
                drop_target = target_win.drop_target_at(target_win.mapFromGlobal(global_pos))
                if drop_target is not None:
                    source_pids = source_window.panel_ids
                    src_old_leader = source_pids[0] if source_pids else panel_id
                    tgt_old_pids = getattr(target_win, "panel_ids", None) or (target_win.panel_id,)
                    tgt_old_leader = tgt_old_pids[0] if tgt_old_pids else ""
                    moved = rearrange.drop_panels(target_win.tree(), source_pids, *drop_target)
                    if moved is None or not set(source_pids).issubset(moved.panels()):
                        return
                    widgets = {}
                    for pid in source_pids:
                        widget = source_window.take_panel(pid)
                        if registry.is_wheel_panel(pid):
                            widget = self._wrap_floating_wheel(pid, widget)
                        widgets[pid] = widget
                        windows[pid] = target_win
                    target_win.adopt_panels(widgets, moved)
                    tgt_new_pids = getattr(target_win, "panel_ids", None) or (target_win.panel_id,)
                    tgt_new_leader = tgt_new_pids[0] if tgt_new_pids else ""
                    self._forget_floating_anchor(src_old_leader)
                    if tgt_old_leader and tgt_new_leader and tgt_old_leader != tgt_new_leader:
                        self._migrate_floating_anchor(tgt_old_leader, tgt_new_leader)
                    self._retire_floating_window(source_window)
                    try:
                        target_win.show()
                        target_win.raise_()
                    except RuntimeError:
                        pass
                    self._save_floating_state()
                    self._refresh_floating_hotkeys_state()
                    if snapshot is not None and target_win.isVisible():
                        dest = QRect(target_win.mapToGlobal(QPoint(0, 0)), target_win.size())
                        transitions.spawn_dock_ghost(snapshot, dest, no_focus=no_focus)
                    target_win.panel_host.trigger_landing_animation(source_pids[-1])
                    return

        # 2. Dropped on Main Color Map (top/bottom/left/right/center stack) or edge docks?
        if pdrop is not None:
            edge_hit = pdrop.edge_host_point_at(global_pos, tuple(source_window.panel_ids), from_floating=True)
            if edge_hit is not None:
                if pdrop.apply_floating_drop_to_edge_host(source_window, edge_hit[0], edge_hit[1], global_pos):
                    return
            if pdrop.apply_floating_drop(source_window, global_pos):
                return

        # 3. Dropped on main window (primary slider column or collapsed picker fallback)?
        point = self._host_point(global_pos)
        over_picker = self._point_over_picker(global_pos)
        wheel_panel = registry.is_wheel_panel(panel_id)
        if (wheel_panel and point is None and not over_picker
                and self._is_over_main_window(global_pos)):
            stack = getattr(self, "stack", None)
            if stack is not None and stack.isHidden():
                over_picker = True
        if wheel_panel and point is None and not over_picker:
            # A colour page only docks when released over a real dock area.
            # Merely passing the main window while repositioning the float
            # must not make it vanish into the picker.
            self._save_floating_state()
            return
        is_over_main = (point is not None) or over_picker
        if not wheel_panel and self._is_over_main_window(global_pos):
            is_over_main = True
        if is_over_main:
            target = host.drop_target_at(point) if (host is not None and point is not None) else None
            source_pids = list(source_window.panel_ids)
            origins = dict(getattr(self, "_wheel_float_origin", None) or {})
            drag_mode = bool(getattr(self, "cfg", {}).get("panelDrag", False))
            # Dock every panel first, then re-arrange, then refresh once: the
            # refresh re-mounts the whole column, so doing it per panel made a
            # single drop re-mount the column eight times.
            for pid in source_pids:
                self.dock_panel(
                    pid, refresh=False,
                    reveal=(over_picker or point is not None))
            docked_wheel_in_host = False
            if target is not None:
                curr_target = target
                for pid in source_pids:
                    if registry.is_lab_panel(pid):
                        continue
                    if registry.is_wheel_panel(pid):
                        if over_picker or (not drag_mode and origins.get(pid, "picker") != "host"):
                            continue
                        docked_wheel_in_host = True
                    if curr_target[0] != pid:
                        self._dock_at(pid, curr_target, refresh=False)
                        curr_target = (pid, rearrange.BOTTOM if target[1] != rearrange.MERGE_PAGE else rearrange.MERGE_PAGE)
            fn = getattr(self, "refresh_slider_visibility_and_order", None)
            if callable(fn):
                fn()
            if docked_wheel_in_host or any(registry.is_wheel_panel(p) for p in source_pids):
                self._refresh_after_wheel_float()
            if snapshot is not None:
                dest_widget = host if (point is not None and host is not None and host.isVisible()) else getattr(self, "stack", None)
                if dest_widget is not None and dest_widget.isVisible():
                    dest = QRect(dest_widget.mapToGlobal(QPoint(0, 0)), dest_widget.size())
                    transitions.spawn_dock_ghost(snapshot, dest, no_focus=no_focus)
            if point is not None and host is not None:
                host.trigger_landing_animation(source_pids[-1])
            elif over_picker and (stack := getattr(self, "stack", None)) is not None:
                QTimer.singleShot(
                    0, lambda s=stack: transitions.animate_panel_landing(s)
                )
            return

        # 4. Dropped in empty space
        self._save_floating_state()

    def _dock_at(self, panel_id: str, target, refresh: bool = True) -> None:
        """Move a just-docked panel to where it was dropped.

        With *refresh* off the caller owns the re-assembly: a gesture that
        lands several panels runs one pass at the end instead of one per
        panel.
        """
        host = getattr(self, "panel_host", None)
        if host is None:
            return
        if target[1] == getattr(rearrange, "MERGE_PAGE", None):
            # Dropped on a page's tab header: join that page rather than
            # creating a new one (the same rule as dragging inside the host).
            moved = rearrange.merge_panel_into_page(
                host.tree(), panel_id, target[0])
        else:
            moved = rearrange.move_panel(
                host.tree(), panel_id, target[0], target[1])
        if moved == host.tree():
            return
        host.set_tree(moved)
        record = getattr(self, "save_panel_layout", None)
        if callable(record):
            record(moved)
        self._save_floating_state()
        if not refresh:
            return
        # set_tree mounts every panel it holds with setVisible(True) — the
        # showSliders visibility policy must run again or groups the user
        # turned off in settings pop back on the screen.
        fn = getattr(self, "refresh_slider_visibility_and_order", None)
        if callable(fn):
            fn()

    def _on_floating_panel_float_requested(self, panel_id: str, source_window: FloatingPanelWindow) -> None:
        """A panel inside a multi-panel floating window was dragged out or double-clicked."""
        if (self.floating_windows().get(panel_id) is not source_window
                or self._floating_panel_busy(panel_id)
                or not self._ordinary_float(source_window)
                or panel_id not in source_window.panel_ids or len(source_window.panel_ids) <= 1):
            return
        # Measure the *window's* content box before the panel leaves: the
        # widget itself can still be reporting an unlaid-out default width
        # (it was just mounted into this window), and the width the user sees
        # is the one the window gave it.
        source_size = None
        body = getattr(source_window, "body", None)
        layout = body.layout() if body is not None else None
        if layout is not None:
            margins = layout.contentsMargins()
            source_size = (max(1, source_window.width() - margins.left()
                               - margins.right()), 0)
        snap_src = None
        src_host = getattr(source_window, "panel_host", None)
        if src_host is not None:
            snap_src = src_host.frame_for(panel_id) or src_host.widget_for(panel_id)
        if registry.is_wheel_panel(panel_id):
            wheel_key = registry.wheel_panel_key(panel_id)
            live_panel = (
                (getattr(self, "wheel_panels", None) or {}).get(str(wheel_key).lower())
                if wheel_key is not None
                else None
            )
            if (
                live_panel is not None
                and live_panel.isVisible()
                and live_panel.width() > 1
                and live_panel.height() > 1
            ):
                source_size = (live_panel.width(), live_panel.height())
        transitions.register_tear_snapshot(
            panel_id, transitions.capture_widget_snapshot(snap_src or source_window)
        )
        old_src_pids = getattr(source_window, "panel_ids", None) or (source_window.panel_id,)
        old_src_leader = old_src_pids[0] if old_src_pids else ""
        widget = source_window.take_panel(panel_id)
        if widget is None:
            return
        new_src_pids = getattr(source_window, "panel_ids", None) or ()
        new_src_leader = new_src_pids[0] if new_src_pids else ""
        if old_src_leader and new_src_leader and old_src_leader != new_src_leader:
            self._migrate_floating_anchor(old_src_leader, new_src_leader)
        elif old_src_leader and not new_src_leader:
            self._forget_floating_anchor(old_src_leader)
        if registry.is_wheel_panel(panel_id):
            # The wrapper belongs to the old window. Pull the raw wheel out
            # and let float_wheel_module wrap it in a fresh page with its
            # current view/controls; reusing the old wrapper loses a page
            # that was hidden behind another tab.
            old_page = getattr(self, "_floating_wheel_pages", {}).pop(
                panel_id, None)
            if old_page is not None:
                previews = getattr(self, "_floating_preview_boxes", None)
                if previews is not None and old_page.preview in previews:
                    previews.remove(old_page.preview)
                try:
                    old_page.take_panel()
                except RuntimeError:
                    pass
                old_page.deleteLater()
        windows = self.floating_windows()
        windows.pop(panel_id, None)
        pos = None if transitions.has_pending_drag_handoff(panel_id) else QCursor.pos()
        self.float_panel(panel_id, position=pos, fallback_size=source_size)

    def _ordinary_float(self, window) -> bool:
        """Only live, registered groups participate in legacy cross-window moves.

        Independently edited groups have their own library and undo protocol.
        A provisional entry alone must never keep a retired window alive.
        """
        if (window is None or not window._drag_target_alive() or getattr(window, '_workspace_options', None)
                or window in getattr(self, '_float_editors', {})
                or window in getattr(self, '_retired_floating_windows', ())):
            return False
        windows = self.floating_windows()
        ids = window.panel_host.layout_ids()
        # take_panel leaves the last leaf behind even after the widget left.
        return bool(ids) and all(windows.get(pid) is window and window.panel(pid) is not None
                                 for pid in ids)

    def _movable_float(self, window) -> bool:
        return self._ordinary_float(window) and all(
            not self._floating_panel_busy(pid) for pid in window.panel_host.layout_ids())

    def _floating_drop_widget(self, pid, window, source):
        library = active_library_drag()
        if library is not None and (library.panel_id != pid or source is not None
                                    or library.member_source is not None
                                    or library.host_drop or library.picker_zone):
            return None
        if (registry.is_lab_panel(pid) or self._floating_panel_busy(pid, window)
                or not self._ordinary_float(window) or pid in window.panel_host.layout_ids()):
            return None
        if source is None:
            widget = self.panel_widget(pid)
        else:
            if not self._ordinary_float(source) or pid not in source.panel_host.layout_ids():
                return None
            widget = source.panel(pid)
        return None if widget is None or self._floating_window_dead(widget) else widget

    def _can_receive_floating_drop(self, pid, window, grip) -> bool:
        source = self.floating_windows().get(pid)
        # A stale grip or a main-library drag is not permission to take the
        # module from a different window that acquired it during QDrag.exec().
        if isinstance(grip, PanelTitleBar) and (
                self._floating_window_dead(grip) or grip.window() is not (source or self)):
            return False
        return self._floating_drop_widget(pid, window, source) is not None

    def _cancel_floating_drops(self, window) -> None:
        for pid, drop in tuple(self._pending_floating_drops.items()):
            if window is drop.window or window is drop.source:
                self._pending_floating_drops.pop(pid)
                self._release_floating_drop(pid, drop)

    def _release_floating_drop(self, pid, drop) -> None:
        """Release a provisional or orphaned entry, never a later placement."""
        windows = self.floating_windows()
        expected = drop.source or drop.window
        if windows.get(pid) is expected:
            if (expected._drag_target_alive() and pid in expected.panel_host.layout_ids()
                    and expected.panel(pid) is not None):
                return
            windows.pop(pid)
        elif pid in windows or drop.source is not None:
            return
        host = getattr(self, 'panel_host', None)
        # A library drag may already have masked this panel on return from
        # exec(). Ordinary grip drops have not touched any host yet.
        if host is not None and not self._floating_window_dead(host) and pid in host._floating:
            refresh = getattr(self, 'refresh_slider_visibility_and_order', None)
            if self._floating_window_dead(self.panel_widget(pid)):
                host.set_floating_panels(host._floating - {pid}, remount=False)
                return
            host.set_floating_panels(host._floating - {pid}, remount=not callable(refresh))
            if callable(refresh):
                refresh()

    def _on_panel_dropped_into_floating(self, panel_id: str, target: tuple,
                                        target_window: FloatingPanelWindow) -> None:
        """A panel from main window or another floating window was dropped via QDrag into target_window.

        The widget surgery is deferred until after the QDrag loop returns:
        dropping the third panel into one floating window used to delete /
        re-parent the *source* frame synchronously inside ``dropEvent``,
        while QDrag still considered it the drag source — the process then
        died with a native access violation ("拖 3 个就闪退").
        """
        windows = self.floating_windows()
        old_win = windows.get(panel_id)
        widget = self._floating_drop_widget(panel_id, target_window, old_win)
        if widget is None or target[0] not in target_window.panel_ids:
            return
        drop = _FloatingDrop(target, target_window, target_window.tree(), old_win,
                             old_win.tree() if old_win is not None else None, widget,
                             getattr(self, '_main_edit', None))
        self._pending_floating_drops[panel_id] = drop
        # The main library needs an immediate exclusion. Between two floats
        # keep the real owner until commit, so closing either still works.
        if old_win is None:
            windows[panel_id] = target_window
        QTimer.singleShot(0, lambda: self._finish_panel_drop_into_floating(panel_id, drop))

    def _finish_panel_drop_into_floating(self, panel_id: str, drop: _FloatingDrop) -> None:
        if (self._floating_window_dead(self)
                or self._pending_floating_drops.get(panel_id) is not drop):
            return
        if is_panel_drag_active():
            # A nested Qt event loop can run the first timer inside exec().
            # Keep the claim but never reparent the still-live drag source.
            QTimer.singleShot(10, lambda: self._finish_panel_drop_into_floating(panel_id, drop))
            return
        del self._pending_floating_drops[panel_id]
        windows = self.floating_windows()
        target_window, old_win = drop.window, drop.source
        if (getattr(self, '_main_edit', None) is not drop.main_edit
                or windows.get(panel_id) is not (old_win or target_window)
                or self._floating_drop_widget(panel_id, target_window, old_win) is not drop.widget
                or target_window.tree() != drop.tree
                or (old_win is not None and old_win.tree() != drop.source_tree)):
            self._release_floating_drop(panel_id, drop)
            return

        moved = rearrange.drop_panels(drop.tree, (panel_id,), *drop.target, stack_column=drop.main_edit is None)
        if moved is None or panel_id not in moved.panels():
            self._release_floating_drop(panel_id, drop)
            return
        widget = drop.widget
        source_snapshot = (transitions.capture_window_snapshot(old_win) if old_win is not None
                           else transitions.capture_widget_snapshot(widget))
        old_win_leader = ""
        if old_win is not None:
            old_pids = getattr(old_win, "panel_ids", None) or (old_win.panel_id,)
            old_win_leader = old_pids[0] if old_pids else ""
        tgt_old_pids = getattr(target_window, "panel_ids", None) or (target_window.panel_id,)
        tgt_old_leader = tgt_old_pids[0] if tgt_old_pids else ""
        if old_win is not None:
            if old_win.take_panel(panel_id) is None:
                return
            windows[panel_id] = target_window
            if old_win not in windows.values():
                self._forget_floating_anchor(old_win_leader)
                self._retire_floating_window(old_win)
            else:
                new_old_pids = getattr(old_win, "panel_ids", None) or ()
                new_old_leader = new_old_pids[0] if new_old_pids else ""
                if old_win_leader and new_old_leader and old_win_leader != new_old_leader:
                    self._migrate_floating_anchor(old_win_leader, new_old_leader)

        fn = getattr(self, "refresh_slider_visibility_and_order", None)
        pdrop = getattr(self, "picker_drop", None)
        was_in_pdrop = False
        if old_win is None and pdrop is not None:
            was_in_pdrop = bool(pdrop.remove_panel(panel_id))

        host = getattr(self, "panel_host", None)
        if host is not None:
            host.set_floating_panels(off_main_panels(self, windows), remount=not callable(fn))

        if registry.is_wheel_panel(panel_id):
            origins = getattr(self, "_wheel_float_origin", None)
            if origins is None:
                origins = self._wheel_float_origin = {}
            if old_win is None and panel_id not in origins:
                origin = "picker"
                try:
                    in_host = was_in_pdrop or (
                        (panel_id in set(host.tree().panels())
                         or host.widget_for(panel_id) is not None) if host else False
                    )
                except RuntimeError:
                    in_host = was_in_pdrop
                if in_host:
                    origin = "host"
                origins[panel_id] = origin
            widget = self._wrap_floating_wheel(panel_id, widget)

        target_window.adopt_panels({panel_id: widget}, moved)
        tgt_new_pids = getattr(target_window, "panel_ids", None) or (target_window.panel_id,)
        tgt_new_leader = tgt_new_pids[0] if tgt_new_pids else ""
        if tgt_old_leader and tgt_new_leader and tgt_old_leader != tgt_new_leader:
            self._migrate_floating_anchor(tgt_old_leader, tgt_new_leader)
        # The main host may have just re-mounted its remaining panels; re-apply
        # visibility so a hidden group cannot reappear after a drop.
        if callable(fn):
            fn()
        self._save_floating_state()
        if source_snapshot is not None and target_window.isVisible():
            dest = QRect(target_window.mapToGlobal(QPoint(0, 0)), target_window.size())
            transitions.spawn_dock_ghost(
                source_snapshot,
                dest,
                no_focus=bool(getattr(self, "cfg", {}).get("noFocusMode", True)),
            )
        if getattr(target_window, "panel_host", None) is not None:
            target_window.panel_host.trigger_landing_animation(panel_id)
        self._refresh_floating_hotkeys_state()
