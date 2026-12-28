"""Color-map drop controller and edge/center dock slots for MainWindow.

Makes the main Color Map ("色图": ``PickerTabBar`` + ``WheelGripBar`` + ``stack``)
a full drop target alongside ``panel_host``:

* Shows the same ``DropIndicator`` preview box for stacking (``CENTER``),
  above (``TOP``), below (``BOTTOM``), and side-by-side (``LEFT``/``RIGHT``)
  for both docked ``QDrag`` grips and dragged floating windows.
* Executes those drops compatibly:
  - ``CENTER`` returns ``wheel.*`` panels cleanly into ``PickerTabBar``, or
    tab-stacks slider/history panels alongside "色图" via ``center_host``.
  - ``BOTTOM`` inserts at the top of ``MainWindow.panel_host``.
  - ``TOP`` / ``LEFT`` / ``RIGHT`` mount into lightweight optional
    ``PanelHost`` edge slots that stay hidden (0px) until occupied.
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from core import config
from core.color_modules import normalize_lab_visualizer_tabs
from ui.panels import rearrange, registry, store
from ui.panels import tree as dock
from ui.panels.drag import PANEL_MIME, DropIndicator, LibraryDrag, active_library_drag
from ui.panels.host import PanelHost
from ui.panels.transitions import (
    animate_panel_landing,
    capture_widget_snapshot,
    capture_window_snapshot,
    register_tear_snapshot,
    snap_widget_update,
    spawn_dock_ghost,
)
from ui.picker_panes import visible_picker_chrome_height
from ui.window.placements import (
    can_accept_grip,
    configure_tab_drops,
    off_main_panels,
    undocked_width,
    workspace_layout,
)

DOCK_SLOTS = store.DOCK_SLOTS
SLOT_TOP, SLOT_LEFT, SLOT_RIGHT, SLOT_CENTER = DOCK_SLOTS


def load_picker_docks_config(cfg: dict | None) -> dict[str, dock.Node]:
    """Compatibility entry point for saved picker slots."""
    return store.load_picker_docks_from(cfg)


def picker_dock_panel_ids(cfg: dict | None) -> set[str]:
    """All panel ids currently saved in ``cfg['pickerDocks']``."""
    ids: set[str] = set()
    for node in load_picker_docks_config(cfg).values():
        ids.update(node.panels())
    return ids


class PickerDropController(QObject):
    """Coordinates Color Map drop preview, edge/stack hosts, and persistence."""

    def __init__(self, owner) -> None:
        super().__init__(owner)
        self.owner = owner
        self._hosts: dict[str, PanelHost] = {}
        self._containers: dict[str, QWidget] = {}
        self._indicator: DropIndicator | None = None
        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(20)
        self._leave_timer.timeout.connect(self._clear_indicator_now)
        self._picker_attached_home = False
        self._side_width_extra = 0
        self._suppress_dedup = False
        self._pending_restore = isinstance(
            getattr(owner, "cfg", None), dict
        ) and bool(owner.cfg.get("pickerDocks"))

        self._build_workspace()
        self._install_drop_filters()

    # ── UI Construction ──────────────────────────────────────────────────

    def _build_host(self, slot: str) -> PanelHost:
        host = PanelHost(self.owner.panel_provider(), self.owner)
        # Edge/center hosts start empty; PanelHost defaults to default_tree().
        host._tree = dock.Split(dock.VERTICAL, ())
        host.set_allow_external_drops(True)
        host.set_external_drop_filter(self._can_host_accept_external)
        host.rearranged.connect(lambda tree, s=slot: self._on_host_rearranged(s, tree))
        host.split_resized.connect(lambda _tree, s=slot: self._on_host_split_resized(s))
        host.tab_changed.connect(lambda idx, s=slot: self._on_host_tab_changed(s, idx))
        host.mount_changed.connect(lambda s=slot: self._on_host_mount_changed(s))
        host.float_requested.connect(self._on_dock_float_requested)
        host.menu_requested.connect(self.owner.show_panel_menu)
        return host

    def _build_workspace(self) -> None:
        owner = self.owner
        main_layout = owner.main_layout
        stack = owner.stack
        stack_idx = main_layout.indexOf(stack)
        if stack_idx < 0:
            stack_idx = main_layout.count()

        # 1. Top edge dock (above the color map), hidden until populated
        self.top_container = QWidget(owner.centralWidget())
        top_layout = QVBoxLayout(self.top_container)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(0)
        self.top_host = self._build_host(SLOT_TOP)
        top_layout.addWidget(self.top_host)
        self.top_container.hide()
        main_layout.insertWidget(stack_idx, self.top_container)
        self.top_dock_gap = QWidget(owner.centralWidget())
        self.top_dock_gap.setFixedHeight(4)
        self.top_dock_gap.hide()
        main_layout.insertWidget(stack_idx + 1, self.top_dock_gap)

        # 2. Middle row: [left_dock | picker_column | right_dock], stays hidden
        #    until at least one edge/center dock is visible so owner.stack
        #    remains a direct child of centralWidget() by default.
        self.middle_row = QWidget(owner.centralWidget())
        mid_layout = QHBoxLayout(self.middle_row)
        mid_layout.setContentsMargins(0, 0, 0, 0)
        mid_layout.setSpacing(4)

        self.left_container = QWidget(self.middle_row)
        left_layout = QVBoxLayout(self.left_container)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)
        self.left_host = self._build_host(SLOT_LEFT)
        left_layout.addWidget(self.left_host)
        self.left_container.hide()
        mid_layout.addWidget(self.left_container, 1)

        self.picker_column = QWidget(self.middle_row)
        col_layout = QVBoxLayout(self.picker_column)
        col_layout.setContentsMargins(0, 0, 0, 0)
        col_layout.setSpacing(2)

        self.center_tab_bar = QTabBar(self.picker_column)
        self.center_tab_bar.setObjectName("PickerDockTabBar")
        self.center_tab_bar.setDrawBase(False)
        self.center_tab_bar.setExpanding(False)
        self.center_tab_bar.setElideMode(Qt.TextElideMode.ElideRight)
        self.center_tab_bar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.center_tab_bar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.center_tab_bar.setAcceptDrops(True)
        self.center_tab_bar.currentChanged.connect(self._on_center_tab_changed)
        self.center_tab_bar.hide()
        col_layout.addWidget(self.center_tab_bar)

        self.picker_inner_stack = QStackedWidget(self.picker_column)
        self.picker_home = QWidget(self.picker_inner_stack)
        home_layout = QVBoxLayout(self.picker_home)
        home_layout.setContentsMargins(0, 0, 0, 0)
        home_layout.setSpacing(0)
        self.picker_inner_stack.addWidget(self.picker_home)

        self.center_container = QWidget(self.picker_inner_stack)
        center_layout = QVBoxLayout(self.center_container)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(0)
        self.center_host = self._build_host(SLOT_CENTER)
        center_layout.addWidget(self.center_host)
        self.picker_inner_stack.addWidget(self.center_container)

        col_layout.addWidget(self.picker_inner_stack, 1)
        mid_layout.addWidget(self.picker_column, 1)

        self.right_container = QWidget(self.middle_row)
        right_layout = QVBoxLayout(self.right_container)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        self.right_host = self._build_host(SLOT_RIGHT)
        right_layout.addWidget(self.right_host)
        self.right_container.hide()
        mid_layout.addWidget(self.right_container, 1)

        self.middle_row.hide()
        after_stack = main_layout.indexOf(stack) + 1
        main_layout.insertWidget(after_stack, self.middle_row, 1)

        self._hosts = {
            SLOT_TOP: self.top_host,
            SLOT_LEFT: self.left_host,
            SLOT_RIGHT: self.right_host,
            SLOT_CENTER: self.center_host,
        }
        self._containers = {
            SLOT_TOP: self.top_container,
            SLOT_LEFT: self.left_container,
            SLOT_RIGHT: self.right_container,
            SLOT_CENTER: self.center_container,
        }

    def _drop_targets(self) -> tuple[QWidget, ...]:
        owner = self.owner
        candidates = (
            owner.stack,
            owner.picker_tab_container,
            self.center_tab_bar,
            getattr(owner, "preview_box", None),
        )
        return tuple(target for target in candidates if target is not None)

    def _install_drop_filters(self) -> None:
        for target in self._drop_targets():
            target.setAcceptDrops(True)
            target.installEventFilter(self)
        tab_bar = getattr(self.owner, "picker_tab_bar", None)
        if tab_bar is not None and hasattr(tab_bar, "set_drop_controller"):
            tab_bar.set_drop_controller(self)
            tab_bar.installEventFilter(self)

    # ── Host Queries ─────────────────────────────────────────────────────

    def edge_hosts(self) -> tuple[PanelHost, ...]:
        return tuple(self._hosts[s] for s in DOCK_SLOTS)

    def all_docked_hosts(self) -> tuple[PanelHost, ...]:
        main_host = getattr(self.owner, "panel_host", None)
        if main_host is None:
            return self.edge_hosts()
        return (main_host, *self.edge_hosts())

    def slot_of(self, host: PanelHost) -> str | None:
        for slot, h in self._hosts.items():
            if h is host:
                return slot
        return None

    def owns_panel(self, panel_id: str) -> bool:
        for host in self._hosts.values():
            if host.widget_for(panel_id) is not None or panel_id in host.layout_ids():
                return True
        return False

    def host_owning(self, panel_id: str) -> PanelHost | None:
        for host in self.all_docked_hosts():
            if host.widget_for(panel_id) is not None or panel_id in host.layout_ids():
                return host
        return None

    def edge_host_point_at(
        self,
        global_pos: QPoint,
        panel_ids: tuple[str, ...],
        *,
        from_floating: bool = True,
    ) -> tuple[PanelHost, QPoint] | None:
        """Return ``(edge_host, point_in_host)`` when *global_pos* is over a visible dock host."""
        if not panel_ids or (from_floating and any(map(registry.is_lab_panel, panel_ids))):
            return None
        drag_mode = bool(getattr(self.owner, "cfg", {}).get("panelDrag", False))
        if from_floating and not drag_mode:
            return None
        for slot in DOCK_SLOTS:
            host = self._hosts[slot]
            if host is self.center_host and self.center_shows_picker():
                continue
            cont = self._containers[slot]
            if not cont.isVisible() or not host.isVisible():
                continue
            local = host.mapFromGlobal(global_pos)
            if host.rect().contains(local):
                return (host, local)
        return None

    def has_any_docks(self) -> bool:
        return any(bool(h.visible_panels()) for h in self._hosts.values())

    def _band_spacing(self) -> int:
        if hasattr(self.owner, "_band_spacing"):
            return max(0, int(self.owner._band_spacing()))
        return max(0, int(self.owner.main_layout.spacing()))

    def extra_top_height(self) -> int:
        extra = 0
        if self.top_container.isVisible():
            hint = max(self.top_host.column_hint(), self.top_container.sizeHint().height())
            if hint > 0:
                extra += hint + self._band_spacing()
        if self.center_tab_bar.isVisible():
            extra += self.center_tab_bar.sizeHint().height() + 2
        return extra

    def _column_metrics(self) -> tuple[int, int, int]:
        """Count restored columns even before the main window is shown."""
        sides = int(not self.left_container.isHidden()) + int(not self.right_container.isHidden())
        margins = self.owner.main_layout.contentsMargins()
        return sides, margins.left() + margins.right(), self.middle_row.layout().spacing()

    def window_width_for_centre(self, centre_width: int) -> int:
        """The saved centre includes the frame. Each new column adds only a gap and content."""
        sides, frame, gap = self._column_metrics()
        return centre_width + sides * (centre_width - frame + gap)

    def centre_width_for_window(self, total_width: int) -> int:
        sides, frame, gap = self._column_metrics()
        return frame + round((total_width - frame - sides * gap) / (sides + 1))

    def extra_side_width(self) -> int:
        return self._side_width_extra

    def left_side_offset(self) -> int:
        if self.left_container.isHidden():
            return 0
        _, frame, gap = self._column_metrics()
        return undocked_width(self.owner, self.owner.width()) - frame + gap

    def update_side_geometry(self) -> None:
        """Align the side canvases below the centre tabs, accounting for edit grips."""
        width = self.owner.width()
        self._side_width_extra = width - self.centre_width_for_window(width)
        if not self._side_width_extra:
            return
        header = visible_picker_chrome_height(self.owner) if self.center_shows_picker() else 0
        if not self.center_tab_bar.isHidden():
            header += self.center_tab_bar.sizeHint().height() + self.picker_column.layout().spacing()
        for container, host in ((self.left_container, self.left_host),
                                (self.right_container, self.right_host)):
            if container.isHidden():
                continue
            ids = host.visible_panels()
            inset = 0
            if len(ids) == 1 and registry.is_wheel_panel(ids[0]):
                frame = host.frame_for(ids[0])
                grip = frame.title_bar.height() + frame.layout().spacing() if frame else 0
                inset = max(0, header - grip)
            box = container.layout()
            if box.contentsMargins().top() != inset:
                box.setContentsMargins(0, inset, 0, 0)

    def _sync_row_minimum(self) -> None:
        # Equal stretch alone lets a long tab strip or slider squeeze its
        # neighbours below their share at the narrow end of a resize.
        sides, frame, _ = self._column_metrics()
        minimum = 0
        if sides:
            columns = (self.left_container, self.picker_column, self.right_container)
            widest = max(c.minimumSizeHint().width() for c in columns if not c.isHidden())
            minimum = self.window_width_for_centre(max(160, widest + frame)) - frame
        self.middle_row.setMinimumWidth(minimum)

    def center_shows_picker(self) -> bool:
        return (not self._picker_attached_home) or self.picker_inner_stack.currentIndex() == 0

    def _can_host_accept_external(self, panel_id: str) -> bool:
        return can_accept_grip(self.owner, panel_id, from_column=True)

    # ── Drop Zone Detection & Indicator Preview ──────────────────────────

    @staticmethod
    def _dragged_panel_from_mime(mime) -> str | None:
        if mime is None or not mime.hasFormat(PANEL_MIME):
            return None
        text = bytes(mime.data(PANEL_MIME)).decode("utf-8", "ignore").strip()
        return text or None

    def _picker_bounds_in_owner(self, *, allow_collapsed: bool = False) -> QRect | None:
        owner = self.owner
        stack = getattr(owner, "stack", None)
        ptc = getattr(owner, "picker_tab_container", None)
        rects: list[QRect] = []
        if stack is not None and stack.isVisible() and stack.width() > 0 and stack.height() > 0:
            tl = stack.mapTo(owner, QPoint(0, 0))
            rects.append(QRect(tl, stack.size()))
        if ptc is not None and ptc.isVisible() and ptc.width() > 0 and ptc.height() > 0:
            tl = ptc.mapTo(owner, QPoint(0, 0))
            rects.append(QRect(tl, ptc.size()))
        if self.center_tab_bar.isVisible() and self.center_tab_bar.width() > 0:
            tl = self.center_tab_bar.mapTo(owner, QPoint(0, 0))
            rects.append(QRect(tl, self.center_tab_bar.size()))
        if rects:
            out = rects[0]
            for r in rects[1:]:
                out = out.united(r)
            return out
        if allow_collapsed and owner.isVisible():
            top_y = 8
            tbar = getattr(owner, "title_bar", None)
            if tbar is not None and tbar.isVisible():
                top_y = tbar.mapTo(owner, QPoint(0, tbar.height())).y()
            w = max(120, owner.width() - 16)
            h = max(90, min(180, max(120, owner.height() - top_y - 8)))
            return QRect(8, top_y, w, h)
        return None

    def _stack_rect_in_owner(self) -> QRect | None:
        stack = getattr(self.owner, "stack", None)
        if stack is not None and stack.isVisible() and stack.width() > 0 and stack.height() > 0:
            return QRect(stack.mapTo(self.owner, QPoint(0, 0)), stack.size())
        return self._picker_bounds_in_owner(allow_collapsed=True)

    def _can_drop_onto_picker(
        self,
        panel_ids: tuple[str, ...],
        *,
        from_floating: bool,
    ) -> bool:
        if not panel_ids:
            return False
        drag_mode = bool(getattr(self.owner, "cfg", {}).get("panelDrag", False))
        if any(map(registry.is_lab_panel, panel_ids)):
            # A floating group owns its canvases; never detach the whole
            # group just because the first panel could return to the tabs.
            if len(panel_ids) != 1:
                return False
            if from_floating:
                return True
            pending = active_library_drag()
            if pending is not None:
                return (drag_mode and pending.panel_id == panel_ids[0]
                        and self.owner.panel_host in pending.hosts and pending.host_drop is None)
            return drag_mode and can_accept_grip(self.owner, panel_ids[0])
        if not from_floating and not workspace_layout(self.owner).accepts_main_drop(panel_ids):
            return False
        if not drag_mode:
            if not from_floating:
                return False
            # Floating wheels can return to the picker even with grips off.
            origins = getattr(self.owner, "_wheel_float_origin", None) or {}
            return any(
                registry.is_wheel_panel(pid) and origins.get(pid, "picker") != "host"
                for pid in panel_ids
            )
        return True

    def drop_target_at(
        self,
        global_pos: QPoint,
        panel_ids: tuple[str, ...],
        *,
        from_floating: bool = False,
    ) -> tuple[str, QRect] | None:
        if not self._can_drop_onto_picker(panel_ids, from_floating=from_floating):
            return None
        owner = self.owner
        local_pos = owner.mapFromGlobal(global_pos)
        lab = registry.is_lab_panel(panel_ids[0])
        has_wheel_or_lab = lab or any(map(registry.is_wheel_panel, panel_ids))
        cfg = getattr(owner, "cfg", None) or {}
        wheel_enabled = getattr(owner, "_is_wheel_enabled", None)
        lab_enabled = getattr(owner, "_is_lab_enabled", None)

        def _panel_scope_enabled(panel_id: str) -> bool:
            if registry.is_wheel_panel(panel_id):
                if callable(wheel_enabled):
                    return bool(wheel_enabled())
                return bool(cfg.get("showColorWheel", True))
            if registry.is_lab_panel(panel_id):
                if callable(lab_enabled):
                    return bool(lab_enabled())
                return bool(cfg.get("showLabVisualizer", True))
            return True

        explicitly_disabled = any(not _panel_scope_enabled(p) for p in panel_ids)
        bounds = self._picker_bounds_in_owner(
            allow_collapsed=(from_floating and has_wheel_or_lab
                             and not explicitly_disabled)
        )
        if bounds is None or not bounds.contains(local_pos):
            return None

        # Check collapsed-picker return (all wheels were floated out). A
        # scope the user explicitly disabled must never be flipped back on by
        # dropping a floating page on the empty return zone.
        if owner.stack.isHidden():
            if lab and not from_floating:
                return (rearrange.CENTER, bounds)
            if from_floating and has_wheel_or_lab and not explicitly_disabled:
                return (rearrange.CENTER, bounds)
            # The last wheel can live in the main column. Its empty strip
            # remains a real drop target while editing, not the whole window.
            if (not from_floating and not explicitly_disabled and cfg.get("panelDrag")
                    and len(panel_ids) == 1 and registry.is_wheel_panel(panel_ids[0])):
                bar = owner.picker_tab_bar
                if bar.isVisible() and bar.rect().contains(bar.mapFrom(owner, local_pos)):
                    return (rearrange.CENTER, QRect(bar.mapTo(owner, QPoint()), bar.size()))
            return None

        # If a stacked panel inside center_host is currently visible, let
        # center_host handle drops onto that page unless hovering tab bar.
        if not self.center_shows_picker():
            pt_in_ctab = self.center_tab_bar.mapFrom(owner, local_pos)
            if self.center_tab_bar.isVisible() and self.center_tab_bar.rect().contains(pt_in_ctab):
                return (rearrange.CENTER, bounds)
            return None

        drag_mode = bool(getattr(owner, "cfg", {}).get("panelDrag", False))
        if not drag_mode or (lab and from_floating):
            return (rearrange.CENTER, bounds)

        # Hovering top PickerTabBar / CenterTabBar highlights CENTER (stack).
        pt_in_tab = owner.picker_tab_bar.mapFrom(owner, local_pos)
        over_tab = (
            (owner.picker_tab_bar.isVisible() and owner.picker_tab_bar.rect().contains(pt_in_tab))
            or (
                self.center_tab_bar.isVisible()
                and self.center_tab_bar.rect().contains(self.center_tab_bar.mapFrom(owner, local_pos))
            )
        )
        stack_rect = self._stack_rect_in_owner() or bounds
        if over_tab:
            if (not from_floating and active_library_drag() is None
                    and not cfg.get('showColorWheel', True)
                    and any(map(registry.is_wheel_panel, panel_ids))):
                return None  # A grip move cannot implicitly re-enable a disabled picker.
            zone = rearrange.CENTER
        else:
            pt_in_stack = local_pos - stack_rect.topLeft()
            # Clamp slightly if user is on WheelGripBar between tab bar and wheel.
            if pt_in_stack.y() < 0:
                pt_in_stack = QPoint(max(0, min(stack_rect.width() - 1, pt_in_stack.x())), 0)
            zone = rearrange.zone_at(
                stack_rect.width(),
                stack_rect.height(),
                pt_in_stack.x(),
                pt_in_stack.y(),
                allow_center=True,
            )
            if zone is None:
                return None

        if lab:
            pid = panel_ids[0]
            if zone != rearrange.CENTER and not workspace_layout(owner).accepts_main_drop(panel_ids):
                return None
            if zone == rearrange.CENTER and active_library_drag() is None and not self.host_owning(pid):
                return None  # Dropping the active grip onto itself is a no-op.

        # Self-drop guard for the active docked wheel in PickerTabBar.
        if len(panel_ids) == 1 and registry.is_wheel_panel(panel_ids[0]) and not from_floating:
            pid = panel_ids[0]
            key = registry.wheel_panel_key(pid)
            visible_wheels = list(owner._wheel_visible_keys()) if hasattr(owner, "_wheel_visible_keys") else []
            pending = active_library_drag()
            library_wheel = pending is not None and pending.panel_id == pid
            if key in visible_wheels and not self.owns_panel(pid) and pid not in owner.panel_host.tree().panels():
                if len(visible_wheels) <= 1:
                    return None
                if zone == rearrange.CENTER and not (library_wheel and key != owner._current_module):
                    return None

        target_area = bounds if zone == rearrange.CENTER else stack_rect
        rx, ry, rw, rh = rearrange.drop_rect(target_area.width(), target_area.height(), zone)
        return (zone, QRect(target_area.x() + rx, target_area.y() + ry, rw, rh))

    def show_drop_hint(
        self,
        global_pos: QPoint,
        panel_ids: tuple[str, ...],
        *,
        from_floating: bool = False,
    ) -> tuple[str, QRect] | None:
        self._leave_timer.stop()
        hit = self.drop_target_at(global_pos, panel_ids, from_floating=from_floating)
        if hit is None:
            self._clear_indicator_now()
            return None
        zone, rect = hit
        if self._indicator is None:
            self._indicator = DropIndicator(self.owner)
        self._indicator.show_drop(rect, zone=zone)
        return hit

    def hide_drop_hint(self, *, immediate: bool = False) -> None:
        if immediate:
            self._leave_timer.stop()
            self._clear_indicator_now()
        else:
            self._leave_timer.start()

    def _clear_indicator_now(self) -> None:
        if self._indicator is not None:
            self._indicator.hide()

    # ── Event Filter for Native QDrag over Main Color Map ────────────────

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype not in (
            QEvent.Type.DragEnter,
            QEvent.Type.DragMove,
            QEvent.Type.DragLeave,
            QEvent.Type.Drop,
        ):
            return super().eventFilter(obj, event)

        pending = active_library_drag()
        # Leave ordinary tab reorders to PickerTabBar itself.
        if obj not in self._drop_targets() and not (
            pending is not None and obj is self.owner.picker_tab_bar
        ):
            return super().eventFilter(obj, event)

        if etype == QEvent.Type.DragLeave:
            self.hide_drop_hint(immediate=False)
            return False

        panel_id = self._dragged_panel_from_mime(event.mimeData())
        if not panel_id:
            return False

        if pending is not None and (panel_id != pending.panel_id or self.owner.panel_host not in pending.hosts
                                    or (pending.member_source is not None and event.source() is not pending.member_source)):
            event.ignore()
            return True

        # Translate event local point -> global point robustly even offscreen.
        local_pt = event.position().toPoint()
        global_pt = obj.mapToGlobal(local_pt)

        if etype in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            hit = self.show_drop_hint(global_pt, (panel_id,), from_floating=False)
            if hit is not None:
                event.acceptProposedAction()
                return True
            event.ignore()
            return True

        if etype == QEvent.Type.Drop:
            self.hide_drop_hint(immediate=True)
            hit = self.drop_target_at(global_pt, (panel_id,), from_floating=False)
            if hit is None:
                event.ignore()
                return True
            zone, _ = hit
            event.acceptProposedAction()
            if (pending is not None and panel_id == pending.panel_id
                    and self.owner.panel_host in pending.hosts):
                pending.picker_zone = zone
                return True
            # Defer widget reparenting cleanly past QDrag.exec() unwind!
            self.defer_panel_drop(panel_id, zone)
            return True

        return False

    # ── Drop Execution ───────────────────────────────────────────────────

    def apply_floating_drop(self, source_window, global_pos: QPoint) -> bool:
        """Handle a FloatingPanelWindow released over the Main Color Map."""
        pids = tuple(source_window.panel_ids)
        if not pids:
            return False
        hit = self.drop_target_at(global_pos, pids, from_floating=True)
        if hit is None:
            return False
        zone, hint_rect = hit
        self.hide_drop_hint(immediate=True)

        snapshot = capture_window_snapshot(source_window)
        try:
            source_window.set_drag_dimmed(False)
        except Exception:
            pass

        if registry.is_lab_panel(pids[0]):
            # The per-mode closer needs the live registration and owns the
            # canvas cleanup. Generic detachment would retire the whole group.
            pid = pids[0]
            if (self.owner.floating_windows().get(pid) is not source_window
                    or not self._show_lab(pid) or not self.owner._close_lab_float(pid)):
                return False
            target_widget = self.owner.stack
        else:
            self._detach_floating_source(source_window, pids)
            target_widget = self._place_panels_at_zone(pids, zone)

        self._finalize_arrangement(touched_wheel=any(registry.is_wheel_panel(p) for p in pids))

        if snapshot is not None:
            if target_widget is not None and target_widget.isVisible():
                dest_global = QRect(target_widget.mapToGlobal(QPoint(0, 0)), target_widget.size())
            else:
                dest_global = QRect(self.owner.mapToGlobal(hint_rect.topLeft()), hint_rect.size())
            spawn_dock_ghost(
                snapshot,
                dest_global,
                no_focus=bool(getattr(self.owner, "cfg", {}).get("noFocusMode", True)),
            )
        self._schedule_landing(pids[-1], target_widget)
        return True

    def _snapshot_for_panel(self, pid: str):
        owner = self.owner
        dock_host = self.host_owning(pid)
        if dock_host is not None:
            box = dock_host.frame_for(pid) or dock_host.widget_for(pid)
            snap = capture_widget_snapshot(box)
            if snap is not None:
                return snap
        main_host = getattr(owner, "panel_host", None)
        if main_host is not None:
            box = main_host.frame_for(pid) or main_host.widget_for(pid)
            snap = capture_widget_snapshot(box)
            if snap is not None:
                return snap
        if registry.is_wheel_panel(pid) or registry.is_lab_panel(pid):
            snap = capture_widget_snapshot(getattr(owner, "stack", None))
            if snap is not None:
                return snap
        return capture_widget_snapshot(owner.panel_widget(pid))

    def _schedule_landing(self, pid: str, fallback_widget: QWidget | None = None, snapshot=None) -> None:
        import weakref

        ctrl_ref = weakref.ref(self)
        fallback_ref = weakref.ref(fallback_widget) if fallback_widget is not None else None

        def _play() -> None:
            ctrl = ctrl_ref()
            if ctrl is None:
                return
            target = None
            dock_host = ctrl.host_owning(pid)
            if dock_host is not None:
                target = dock_host._landing_target_widget(pid)
            if target is None:
                main_host = getattr(ctrl.owner, "panel_host", None)
                if main_host is not None:
                    target = main_host._landing_target_widget(pid)
            if target is None and fallback_ref is not None:
                fb = fallback_ref()
                if fb is not None and fb.isVisible():
                    target = fb
            if target is None and registry.is_wheel_panel(pid):
                stack = getattr(ctrl.owner, "stack", None)
                if stack is not None and stack.isVisible():
                    target = stack
            if target is not None:
                animate_panel_landing(target, start_snapshot=snapshot)

        QTimer.singleShot(0, _play)

    def _show_lab(self, pid: str) -> bool:
        if not self.owner.workspace_show_lab(pid):
            return False
        if not self.center_shows_picker():
            self.center_tab_bar.setCurrentIndex(0)
        return True

    def apply_library_drop(self, pending: LibraryDrag) -> bool:
        """Place the panel using the hit captured before any visibility changes."""
        owner = self.owner
        pid = pending.panel_id
        if owner.panel_host not in pending.hosts:
            return False
        if registry.is_lab_panel(pid) and not pending.host_drop and pending.picker_zone == rearrange.CENTER:
            return self._show_lab(pid)
        if not workspace_layout(owner).accepts_main_drop((pid,)) or owner.panel_widget(pid) is None:
            return False
        if pending.host_drop:
            host, target, zone = pending.host_drop
            if (host not in pending.hosts or host not in self.all_docked_hosts()
                    or zone not in (*rearrange.ZONES, rearrange.MERGE_PAGE)):
                return False
            existing = host.tree()
            if target not in existing.panels() or target == pid:
                return False
            moved = rearrange.drop_panels(existing, (pid,), target, zone, stack_column=False)
        elif pending.picker_zone not in rearrange.ZONES:
            return False

        elif (pending.picker_zone == rearrange.CENTER and registry.is_wheel_panel(pid)
              and not owner.cfg.get('showColorWheel', True) and not owner.workspace_visible(pid)):
            # A card dropped on the LAB strip reopens the empty picker just
            # like a click. Don't first register the new page as a second tab.
            return owner.workspace_toggle(pid)

        # Set the flag without refreshing the old layout. The destination's
        # normal finalization mounts the panel and persists both changes.
        from ui.panels.menu import visibility_key
        key = visibility_key(pid)
        if key and not owner.workspace_visible(pid):
            owner.cfg[key] = True
        if not pending.host_drop:
            result = self.apply_panel_drop((pid,), pending.picker_zone)
            if pending.picker_zone == rearrange.CENTER and key:
                self._sync_center_tabs(select_panel=pid)
            return result

        if pid not in existing.panels():
            self._detach_docked((pid,), zone)
        host.set_hidden_panels(owner._disabled_slider_panel_ids(), remount=False)
        host.set_tree(moved)
        if host is owner.panel_host:
            from ui.panels import flip
            if groups := flip.groups(owner.cfg):
                owner.cfg[flip.KEY] = flip.follow_order(groups, moved.panels())
            owner.save_panel_layout(moved)
        self._finalize_arrangement(touched_wheel=registry.is_wheel_panel(pid))
        if host is self.center_host:
            self._sync_center_tabs(select_panel=pid)
        else:
            host.select_drop_page(pid)
        host.trigger_landing_animation(pid)
        return True

    def defer_panel_drop(self, panel_id: str, zone: str) -> None:
        """A queued native drop must not outlive the editing session it hit."""
        edit = getattr(self.owner, '_main_edit', None)

        def commit():
            if getattr(self.owner, '_main_edit', None) is edit:
                self.apply_panel_drop((panel_id,), zone)

        QTimer.singleShot(0, commit)

    def apply_panel_drop(self, panel_ids: tuple[str, ...], zone: str) -> bool:
        """Move docked panel(s) into *zone* around or stacked onto Color Map."""
        if zone not in rearrange.ZONES or not workspace_layout(self.owner).accepts_main_drop(panel_ids):
            return False
        if any(map(registry.is_lab_panel, panel_ids)):
            if len(panel_ids) != 1:
                return False
            if zone == rearrange.CENTER:
                pid = panel_ids[0]
                return self.host_owning(pid) is not None and self._show_lab(pid)
        if any(self.owner.panel_widget(pid) is None for pid in panel_ids):
            return False
        snapshot = self._snapshot_for_panel(panel_ids[-1])
        # Cleanly remove from previous docked owners before re-inserting.
        self._detach_docked(panel_ids, zone)

        target_widget = self._place_panels_at_zone(panel_ids, zone)
        self._finalize_arrangement(touched_wheel=any(registry.is_wheel_panel(p) for p in panel_ids))
        self._schedule_landing(panel_ids[-1], target_widget, snapshot=snapshot)
        return True

    def _detach_floating_source(self, source_window, pids: tuple[str, ...]) -> None:
        owner = self.owner
        windows = owner.floating_windows()
        pages = getattr(owner, "_floating_wheel_pages", {})
        previews = getattr(owner, "_floating_preview_boxes", None)
        for pid in pids:
            windows.pop(pid, None)
            source_window.take_panel(pid)
            page = pages.pop(pid, None)
            if page is not None:
                page.take_panel()
                if previews is not None and page.preview in previews:
                    previews.remove(page.preview)
                page.deleteLater()
        owner._retire_floating_window(source_window)
        main_host = getattr(owner, "panel_host", None)
        if main_host is not None:
            main_host.set_floating_panels(off_main_panels(self.owner, windows), remount=False)
        owner._save_floating_state()

    def apply_floating_drop_to_edge_host(
        self,
        source_window,
        target_host: PanelHost,
        host_point: QPoint,
        global_pos: QPoint,
    ) -> bool:
        """Merge or insert a dragged ``FloatingPanelWindow`` into an active edge/center host."""
        pids = tuple(source_window.panel_ids)
        if not pids or any(map(registry.is_lab_panel, pids)):
            return False
        drop_target = target_host.drop_target_at(host_point)
        slot = self.slot_of(target_host) or SLOT_TOP
        existing = target_host.tree()
        tabs = bool(getattr(self.owner, "cfg", {}).get("slidersTabs", False))
        if drop_target is not None and existing.panels():
            updated = rearrange.drop_panels(existing, pids, *drop_target, as_tabs=tabs)
        else:
            group = rearrange.node_for_panels(pids, as_page=tabs)
            updated = rearrange.insert_subtree(existing, group, prepend=slot == SLOT_TOP)
        # A stale hit must not tear down the floating source without a destination.
        if updated is None or not set(pids).issubset(updated.panels()):
            return False

        snapshot = capture_window_snapshot(source_window)
        try:
            source_window.set_drag_dimmed(False)
        except Exception:
            pass
        target_host.clear_drop_hint()
        self.hide_drop_hint(immediate=True)

        self._detach_floating_source(source_window, pids)
        origins = getattr(self.owner, "_wheel_float_origin", None)
        for pid in pids:
            if registry.is_wheel_panel(pid) and isinstance(origins, dict):
                origins[pid] = "host"

        target_host.set_tree(updated)
        if slot == SLOT_CENTER:
            self._sync_center_tabs(select_panel=pids[0])
        self._finalize_arrangement(touched_wheel=any(registry.is_wheel_panel(p) for p in pids))

        if snapshot is not None:
            if target_host.isVisible():
                dest = QRect(target_host.mapToGlobal(QPoint(0, 0)), target_host.size())
            else:
                dest = QRect(global_pos, snapshot[1].size())
            spawn_dock_ghost(
                snapshot,
                dest,
                no_focus=bool(getattr(self.owner, "cfg", {}).get("noFocusMode", True)),
            )
        self._schedule_landing(pids[-1], target_host)
        return True

    def _prune_hosts(self, hosts, panel_ids) -> bool:
        """Remount each affected source once, never saving a partial group."""
        removed = False
        taken = set(panel_ids)
        for host in hosts:
            if taken.isdisjoint(host.layout_ids()):
                continue
            tree = rearrange.remove_panels(host.tree(), taken)
            host.set_tree(tree or dock.Split(dock.VERTICAL, ()))
            if host is self.owner.panel_host:
                self.owner.save_panel_layout(host.tree())
            removed = True
        return removed

    def _detach_docked(self, panel_ids, zone: str) -> None:
        self._prune_hosts(self.all_docked_hosts(), panel_ids)
        if zone == rearrange.CENTER:
            return
        wheels = [pid for pid in panel_ids if registry.is_wheel_panel(pid)]
        owner = self.owner
        if wheels:
            origins = getattr(owner, "_wheel_float_origin", None)
            if isinstance(origins, dict):
                origins.update(dict.fromkeys(wheels, "host"))
            # A single fallback candidate must survive even when every wheel is
            # docked. The ownership mask keeps that candidate out of the picker.
            enabled = [str(k).lower() for k in (owner.cfg.get("wheelModuleTabs") or [])]
            remaining = [k for k in enabled if registry.wheel_panel_id(k) not in wheels] or enabled[-1:]
            if remaining != enabled:
                owner.cfg["wheelModuleTabs"] = remaining
                active = getattr(owner, "_current_module", None)
                if active in enabled and active not in remaining:
                    owner._apply_module(remaining[0])
                else:
                    owner._sync_wheel_stack()
        self.detach_lab_tabs(panel_ids)

    def detach_lab_tabs(self, panel_ids) -> None:
        """Drop detached LAB modes from the primary tab candidates."""
        owner = self.owner
        labs = [pid for pid in panel_ids if registry.is_lab_panel(pid)]
        if not labs:
            return
        modes = [registry.lab_panel_mode(pid) for pid in labs]
        order = owner.cfg.get("labVisualizerOrder")
        enabled = normalize_lab_visualizer_tabs(
            owner.cfg.get("labVisualizerTabs"), order,
            owner.cfg.get("visualizerMode"))
        remaining = [k for k in enabled if k not in modes] or enabled[-1:]
        if remaining != enabled:
            owner.cfg["labVisualizerTabs"] = remaining
        active = str(owner.cfg.get("visualizerMode", "lab")).lower()
        if active in modes and active not in remaining:
            setter = getattr(owner, "set_lab_visualizer_mode", None)
            if callable(setter):
                setter(remaining[0])
            else:
                owner.cfg["visualizerMode"] = remaining[0]
        else:
            sync_tabs = getattr(owner, "_sync_picker_tab_bar", None)
            if callable(sync_tabs):
                sync_tabs()

    def _place_panels_at_zone(self, pids: tuple[str, ...], zone: str) -> QWidget | None:
        owner = self.owner
        wheel_pids = [p for p in pids if registry.is_wheel_panel(p)]
        other_pids = [p for p in pids if not registry.is_wheel_panel(p)]

        if zone == rearrange.CENTER:
            # Dock wheel panels straight back into PickerTabBar!
            for pid in wheel_pids:
                key = registry.wheel_panel_key(pid)
                origins = getattr(owner, "_wheel_float_origin", None)
                if isinstance(origins, dict):
                    origins.pop(pid, None)
                if key:
                    self._dock_wheel_key_into_picker(key)
            if other_pids:
                merged = rearrange.drop_panels(self.center_host.tree(), other_pids, as_tabs=True)
                self.center_host.set_tree(merged)
                self._sync_center_tabs(select_panel=other_pids[-1])
                return self.center_container
            return getattr(owner, "stack", None)

        all_dockable = [*wheel_pids, *other_pids]
        if not all_dockable:
            return None

        if zone == rearrange.BOTTOM:
            main_host = owner.panel_host
            merged = rearrange.drop_panels(main_host.tree(), all_dockable, prepend=True)
            main_host.set_tree(merged)
            owner.save_panel_layout(merged)
            return main_host

        slot_map = {
            rearrange.TOP: SLOT_TOP,
            rearrange.LEFT: SLOT_LEFT,
            rearrange.RIGHT: SLOT_RIGHT,
        }
        slot = slot_map.get(zone, SLOT_TOP)
        target_host = self._hosts[slot]
        existing = target_host.tree()
        as_tabs = bool(not wheel_pids and not any(map(registry.is_lab_panel, pids))
                       and getattr(owner, "cfg", {}).get("slidersTabs", False)
                       and existing.panels())
        merged = rearrange.drop_panels(existing, all_dockable, prepend=slot == SLOT_TOP,
                                       as_tabs=as_tabs)
        target_host.set_tree(merged)
        return self._containers[slot]

    def _dock_wheel_key_into_picker(self, key: str) -> None:
        owner = self.owner
        from core.color_modules import enable_wheel_tab

        cfg = getattr(owner, "cfg", None)
        if cfg is not None:
            enable_wheel_tab(cfg, key)
        apply_mod = getattr(owner, "_apply_module", None)
        if callable(apply_mod):
            apply_mod(str(key).lower())
        elif hasattr(owner, "_sync_wheel_stack"):
            owner._sync_wheel_stack()
        stack = getattr(owner, "stack", None)
        if stack is not None and stack.currentIndex() != 0 and hasattr(owner, "toggle_picker_mode"):
            owner.toggle_picker_mode()

    # ── Inter-Host Synchronization & Visibility ──────────────────────────

    def deduplicate_hosts(self, winner_host: PanelHost) -> None:
        """Ensure panels mounted in *winner_host* no longer live in another host."""
        if self._suppress_dedup:
            return
        self._suppress_dedup = True
        try:
            others = (h for h in self.all_docked_hosts() if h is not winner_host)
            if self._prune_hosts(others, winner_host.layout_ids()):
                self._finalize_arrangement(touched_wheel=False)
        finally:
            self._suppress_dedup = False

    def take_docked_panel(self, panel_id: str) -> None:
        """Release an independent page before hiding it or restoring its tab."""
        self.remove_panel(panel_id)
        self._prune_hosts((self.owner.panel_host,), (panel_id,))

    def remove_panel(self, panel_id: str) -> bool:
        """Remove *panel_id* from all optional edge/center dock hosts."""
        removed = self._prune_hosts(self.edge_hosts(), (panel_id,))
        if removed:
            self.sync_docks(remount=False)
        return removed

    def sync_docks(self, *, remount: bool = False) -> None:
        """Sync drag mode, tabs, floating mask, chrome, and visibility across all edge/center hosts."""
        owner = self.owner
        # Revealing a side host may immediately grow a QWidget to its new
        # minimum. Use the pre-mount centre width, not that intermediate size.
        centre_width = undocked_width(owner, owner.width())
        cfg = getattr(owner, "cfg", {}) or {}
        drag_enabled = bool(cfg.get("panelDrag", False))
        floating = off_main_panels(owner, owner.floating_windows()) if hasattr(owner, "floating_windows") else set()
        chrome = getattr(owner, "_floating_chrome", None)
        hidden_fn = getattr(owner, "_disabled_slider_panel_ids", None)
        hidden_ids = hidden_fn() if callable(hidden_fn) else set()

        for slot, host in self._hosts.items():
            prev_hidden = (
                host.hidden_panels()
                if hasattr(host, "hidden_panels") else frozenset()
            )
            if hasattr(host, "set_hidden_panels"):
                host.set_hidden_panels(hidden_ids, remount=False)
            hidden_changed = (
                host.hidden_panels() != prev_hidden
                if hasattr(host, "hidden_panels")
                else False
            )
            host.set_floating_panels(floating, remount=False)
            host.set_drag_enabled(drag_enabled)
            configure_tab_drops(owner, host, always=slot == SLOT_CENTER)
            if (remount or hidden_changed) and host.tree().panels():
                host.set_tree(host.tree())
            if chrome is not None:
                host.apply_chrome(chrome)
            vis = host.visible_panels()
            cont = self._containers[slot]
            if slot != SLOT_CENTER:
                cont.setVisible(bool(vis))
                if slot == SLOT_TOP and hasattr(self, "top_dock_gap"):
                    self.top_dock_gap.setFixedHeight(self._band_spacing())
                    self.top_dock_gap.setVisible(bool(vis))
                if slot in (SLOT_LEFT, SLOT_RIGHT):
                    # A wheel's size hint can fall back to its startup size
                    # on wide displays. Let the row determine its height.
                    single_wheel = len(vis) == 1 and registry.is_wheel_panel(vis[0])
                    host.setSizePolicy(QSizePolicy.Policy.Preferred,
                                       QSizePolicy.Policy.Expanding if single_wheel
                                       else QSizePolicy.Policy.Maximum)

        self._sync_picker_parent()
        self._sync_center_tabs()
        self._sync_row_minimum()
        self._sync_side_window_width(centre_width)
        self.save_into_config()

    def _sync_picker_parent(self) -> None:
        """Attach ``picker_tab_container`` + ``stack`` into ``middle_row`` only when
        an edge/center dock is active so default MainWindow widget geometry stays native.
        """
        owner = self.owner
        ptc = getattr(owner, "picker_tab_container", None)
        stack = getattr(owner, "stack", None)
        top_bar = getattr(owner, "top_bar_layout", None)
        main_layout = getattr(owner, "main_layout", None)
        if ptc is None or stack is None or top_bar is None or main_layout is None:
            return
        need_home = self.has_any_docks()
        if need_home == self._picker_attached_home:
            return
        home_layout = self.picker_home.layout()
        was_ptc_hidden = ptc.isHidden()
        was_stack_hidden = stack.isHidden()
        with snap_widget_update(owner):
            if need_home:
                top_bar.removeWidget(ptc)
                main_layout.removeWidget(stack)
                home_layout.insertWidget(0, ptc)
                home_layout.addWidget(stack, 1)
                self.middle_row.show()
                if not was_ptc_hidden:
                    ptc.show()
                if not was_stack_hidden:
                    stack.show()
                self._picker_attached_home = True
            else:
                self.middle_row.hide()
                home_layout.removeWidget(ptc)
                home_layout.removeWidget(stack)
                top_bar.addWidget(ptc)
                mid_idx = main_layout.indexOf(self.middle_row)
                if mid_idx < 0:
                    mid_idx = main_layout.count()
                main_layout.insertWidget(mid_idx, stack, 1)
                if not was_ptc_hidden:
                    ptc.show()
                if not was_stack_hidden:
                    stack.show()
                self._picker_attached_home = False

    def side_tab_hosts(self) -> tuple[PanelHost, ...]:
        """The center is navigated via its outer strip, never its mirrored tabs."""
        return tuple(h for h in self.edge_hosts() if h is not self.center_host and h.isVisible())

    def selected_center_panels(self, picker):
        if self.center_shows_picker():
            return {picker}
        # A single panel still has an outer tab next to the picker even
        # though the host omits its own strip.
        return self.center_host.selected_tab_panels() or set(self.center_host.mounted_panels())

    def restore_center_tab(self, restore, picker):
        if not restore or not self.center_tab_bar.count():
            return
        if picker in restore and self._center_has_picker_tab:
            self.center_tab_bar.setCurrentIndex(0)
        else:
            for pid in self.center_host.mounted_panels():
                if pid in restore:
                    self._sync_center_tabs(select_panel=pid)
                    break

    def center_tab_at(self, global_pos: QPoint) -> QTabBar | None:
        bar = self.center_tab_bar
        if bar.isVisible() and bar.count() >= 2:
            # The picker body has its own wheel/LAB shortcut, even inside this stack.
            for widget in (bar, self.center_host):
                if widget.isVisible() and widget.rect().contains(widget.mapFromGlobal(global_pos)):
                    return bar
        return None

    def advance_tab(self, bar: QTabBar) -> bool:
        """Use the same shortcut protocol as PanelHost for the outer center strip."""
        if bar is not self.center_tab_bar or not bar.isVisible() or bar.count() < 2:
            return False
        bar.setCurrentIndex((bar.currentIndex() + 1) % bar.count())
        return True

    def _sync_center_tabs(self, *, select_panel: str | None = None) -> None:
        host = self.center_host
        # Background pages have hidden frames but remain mounted. Disabled and
        # floating panels keep layout slots without contributing a tab.
        mounted = host.mounted_panels()
        if not mounted:
            self.center_tab_bar.blockSignals(True)
            while self.center_tab_bar.count() > 0:
                self.center_tab_bar.removeTab(0)
            self.center_tab_bar.blockSignals(False)
            self.center_tab_bar.hide()
            self.picker_inner_stack.setCurrentIndex(0)
            self._sync_picker_preview_visibility()
            return

        def _title_of(pid: str) -> str:
            spec = registry.panel(pid)
            return spec.title if spec is not None else pid

        # Build clean labels matching pages inside center_host
        pages: list[tuple[str, tuple[str, ...]]] = []
        tree = host.tree()
        if isinstance(tree, dock.Tabs) and tree.pages:
            for page in tree.pages:
                vis_in_page = tuple(p for p in page if p in mounted)
                if vis_in_page:
                    title = "/".join(_title_of(p) for p in vis_in_page)
                    pages.append((title, vis_in_page))
        else:
            title = "/".join(_title_of(p) for p in mounted)
            pages.append((title, mounted))

        # Suppress duplicate inner PanelTabWidget tab bar when mirrored above.
        for tab_widget, _ in getattr(host, "_tabs", ()):
            if tab_widget is not None and tab_widget.tabBar() is not None:
                tab_widget.tabBar().setVisible(False)

        picker_hidden_fn = getattr(self.owner, "_is_picker_explicitly_hidden", None)
        picker_hidden = bool(picker_hidden_fn()) if callable(picker_hidden_fn) else False
        self._center_has_picker_tab = not picker_hidden

        prev_idx = self.center_tab_bar.currentIndex()
        self.center_tab_bar.blockSignals(True)
        while self.center_tab_bar.count() > 0:
            self.center_tab_bar.removeTab(0)
        if self._center_has_picker_tab:
            self.center_tab_bar.addTab("色图")
            target_idx = prev_idx if 0 <= prev_idx <= len(pages) else 0
            start_i = 1
        else:
            target_idx = prev_idx if 0 <= prev_idx < len(pages) else 0
            start_i = 0
        for i, (title, page_pids) in enumerate(pages, start=start_i):
            self.center_tab_bar.addTab(title)
            if select_panel and select_panel in page_pids:
                target_idx = i
        target_idx = max(0, min(target_idx, self.center_tab_bar.count() - 1))
        self.center_tab_bar.setCurrentIndex(target_idx)
        self.center_tab_bar.blockSignals(False)
        self.center_tab_bar.setVisible(self.center_tab_bar.count() > 1 or self._center_has_picker_tab)
        self._apply_center_tab_index(target_idx)

    def _apply_center_tab_index(self, idx: int) -> None:
        has_picker_tab = getattr(self, "_center_has_picker_tab", True)
        if has_picker_tab and idx <= 0:
            self.picker_inner_stack.setCurrentIndex(0)
        else:
            page_idx = (idx - 1) if has_picker_tab else max(0, idx)
            self.picker_inner_stack.setCurrentIndex(1)
            for tab_widget, _ in getattr(self.center_host, "_tabs", ()):
                if tab_widget is not None and 0 <= page_idx < tab_widget.count():
                    tab_widget.setCurrentIndex(page_idx)
                    break
        self._sync_picker_preview_visibility()

    def _on_center_tab_changed(self, idx: int) -> None:
        self._apply_center_tab_index(idx)
        adjust = getattr(self.owner, "_adjust_content_height", None)
        if callable(adjust):
            adjust()

    def _sync_picker_preview_visibility(self) -> None:
        owner = self.owner
        preview = getattr(owner, "preview_box", None)
        stack = getattr(owner, "stack", None)
        if preview is None or stack is None:
            return
        swatches_fn = getattr(owner, "_is_picker_swatches_enabled", None)
        if callable(swatches_fn):
            swatches_enabled = bool(swatches_fn())
        else:
            cfg = getattr(owner, "cfg", None) or {}
            swatches_enabled = bool(cfg.get("showPickerSwatches", True))
        should_show = (
            swatches_enabled
            and self.center_shows_picker()
            and not stack.isHidden()
            and owner.isVisible()
        )
        if owner.isVisible():
            preview.setVisible(should_show)
            if should_show:
                refit = getattr(owner, "_refit_preview_box", None)
                if callable(refit):
                    refit()
                preview.raise_()
        sync_ro = getattr(owner, "_sync_readout_clearance", None)
        if callable(sync_ro):
            sync_ro()

    def _sync_side_window_width(self, centre_width: int) -> None:
        target = self.window_width_for_centre(centre_width)
        extra = target - centre_width
        if extra == self._side_width_extra:
            return
        self._side_width_extra = extra
        if self.owner.width() > 0:
            # DPI changes preserve the whole window, not just its centre.
            self.owner._user_logical_width = max(240, target)
            self.owner.resize(self.owner._user_logical_width, self.owner.height())

    def apply_chrome(self, chrome) -> None:
        for host in self._hosts.values():
            host.apply_chrome(chrome)
        scale = float(getattr(chrome, "scale", 1.0) or 1.0)
        sp = max(2, int(4 * scale))
        self.middle_row.layout().setSpacing(sp)
        css = (
            f"QTabBar#PickerDockTabBar::tab {{"
            f" background: transparent; color: {chrome.text};"
            f" padding: {max(2, int(3 * scale))}px {max(6, int(10 * scale))}px;"
            f" border-bottom: 2px solid transparent;"
            f"}}"
            f"QTabBar#PickerDockTabBar::tab:selected {{"
            f" background: rgba(255,255,255,0.08);"
            f" border-bottom: 2px solid palette(highlight);"
            f"}}"
        )
        if getattr(self, "_applied_tab_bar_css", None) != css:
            self._applied_tab_bar_css = css
            self.center_tab_bar.setStyleSheet(css)

    # ── Host Signal Slots ────────────────────────────────────────────────

    def _on_host_rearranged(self, slot: str, new_tree: dock.Node) -> None:
        host = self._hosts[slot]
        QTimer.singleShot(0, lambda h=host: self.deduplicate_hosts(h))
        self.sync_docks()
        self._finalize_arrangement(touched_wheel=any(registry.is_wheel_panel(p) for p in new_tree.panels()))

    def _on_host_split_resized(self, _slot: str) -> None:
        self.save_into_config()
        cfg = getattr(self.owner, "cfg", None)
        if isinstance(cfg, dict):
            from core import config
            config.save_hotkey_config(cfg)

    def _on_host_tab_changed(self, slot: str, _idx: int) -> None:
        if slot == SLOT_CENTER:
            self._sync_center_tabs()
        self.save_into_config()

    def _on_host_mount_changed(self, _slot: str) -> None:
        self.sync_docks()
        adjust = getattr(self.owner, "_adjust_content_height", None)
        if callable(adjust):
            adjust()

    def _on_dock_float_requested(self, panel_id: str) -> None:
        # Capture visual before detaching so double-click/menu tear-off also animates.
        fallback_size: tuple[int, int] | None = None
        widget_fn = getattr(self.owner, "panel_widget", None)
        if callable(widget_fn):
            w = widget_fn(panel_id)
            if w is not None and w.isVisible() and w.width() > 0 and w.height() > 0:
                fallback_size = (w.width(), w.height())
            register_tear_snapshot(panel_id, capture_widget_snapshot(w))
        # Take ownership out of edge/center dock FIRST so refreshing the main
        # slider column preserves the cleaned dock tree cleanly.
        self.remove_panel(panel_id)
        self.owner.float_panel(panel_id, fallback_size=fallback_size)

    def _finalize_arrangement(self, *, touched_wheel: bool) -> None:
        owner = self.owner
        self.sync_docks()
        fn = getattr(owner, "refresh_slider_visibility_and_order", None)
        if callable(fn):
            fn()
        if touched_wheel and hasattr(owner, "_refresh_after_wheel_float"):
            owner._refresh_after_wheel_float()
        else:
            if hasattr(owner, "update_geometries"):
                owner.update_geometries()
            if hasattr(owner, "_adjust_content_height"):
                owner._adjust_content_height()
        config.save_hotkey_config(getattr(owner, "cfg", {}))

    # ── Persistence ──────────────────────────────────────────────────────

    def save_into_config(self) -> None:
        if getattr(self, "_pending_restore", False):
            return
        cfg = getattr(self.owner, "cfg", None)
        if not isinstance(cfg, dict):
            return
        data = {}
        for slot, host in self._hosts.items():
            tree = host.tree()
            if tree is not None and tree.panels():
                data[slot] = store.dump(tree)
        if data:
            cfg["pickerDocks"] = data
        else:
            cfg.pop("pickerDocks", None)

    def begin_workspace_replace(self) -> None:
        """Release old mounts before loading a different set of dock slots.

        Do not let geometry updates triggered by release write empty trees
        over the incoming snapshot. restore_from_config ends this guard.
        """
        self._pending_restore = True
        for host in self.edge_hosts():
            if host.tree().panels():
                host.set_tree(dock.Split(dock.VERTICAL, ()))

    def restore_from_config(self) -> None:
        cfg = getattr(self.owner, "cfg", None)
        docks = load_picker_docks_config(cfg)
        self._pending_restore = False
        if not docks:
            self.sync_docks()
            return
        for slot, tree in docks.items():
            # Keep only panels whose widgets currently exist and are not floating.
            floating = set(self.owner.floating_windows()) if hasattr(self.owner, "floating_windows") else set()
            valid = rearrange.remove_panels(
                tree,
                {
                    p for p in tree.panels()
                    if p in floating or self.owner.panel_widget(p) is None
                },
            )
            if valid is not None and valid.panels():
                self._hosts[slot].set_tree(valid)
        self.sync_docks()
