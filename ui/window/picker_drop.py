"""Color-map drop controller and edge/center dock slots for MainWindow.

Makes the main Color Map ("色图": ``PickerTabBar`` + ``WheelGripBar`` + ``stack``)
a full drop target alongside ``panel_host``:

* Shows the same ``DropIndicator`` preview box for stacking (``CENTER``),
  above (``TOP``), below (``BOTTOM``), and side-by-side (``LEFT``/``RIGHT``)
  for both docked ``QDrag`` grips and dragged floating windows.
* Executes those drops compatibly:
  - ``CENTER`` returns ``wheel.*`` panels cleanly into ``PickerTabBar``, or
    tab-stacks slider/history panels alongside "色图" via ``center_host``.
  - ``TOP`` / ``BOTTOM`` mount into ``top_host`` / ``bottom_host`` directly
    above/below the picker inside ``picker_column`` (order-independent: panels
    stay attached to the picker column when side docks are added later).
  - ``WINDOW_TOP`` / ``WINDOW_BOTTOM`` (outer top/bottom rims of the window
    when side docks exist and the corresponding full-width band is empty)
    mount into ``window_top_host`` / ``MainWindow.panel_host`` spanning the
    full window width above/below all columns.
  - ``LEFT`` / ``RIGHT`` mount into lightweight optional ``PanelHost``
    side columns that stay hidden (0px) until occupied.
"""

from __future__ import annotations

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter, QPalette, QPen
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
from ui.panels.edit_history import queue_history
from ui.panels import rearrange, registry, store
from ui.panels import tree as dock
from ui.panels.drag import (
    PANEL_MIME,
    DropIndicator,
    LibraryDrag,
    active_library_drag,
    active_panel_qdrag,
    on_panel_drag_change,
)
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
SLOT_WINDOW_TOP, SLOT_TOP, SLOT_BOTTOM, SLOT_LEFT, SLOT_RIGHT, SLOT_CENTER = DOCK_SLOTS


def load_picker_docks_config(cfg: dict | None) -> dict[str, dock.Node]:
    """Compatibility entry point for saved picker slots."""
    return store.load_picker_docks_from(cfg)


def picker_dock_panel_ids(cfg: dict | None) -> set[str]:
    """All panel ids currently saved in ``cfg['pickerDocks']``."""
    ids: set[str] = set()
    for node in load_picker_docks_config(cfg).values():
        ids.update(node.panels())
    return ids


class _CurrentPageStackedWidget(QStackedWidget):
    """QStackedWidget sized by its active page only, never a hidden sibling."""

    def sizeHint(self) -> QSize:  # noqa: N802
        page = self.currentWidget()
        if page is None or page.isHidden():
            return QSize(0, 0)
        return page.sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        page = self.currentWidget()
        if page is None or page.isHidden():
            return QSize(0, 0)
        return page.minimumSizeHint()


class _EdgeGuideRail(QWidget):
    """Subtle dashed full-width guide rail shown only while dragging panels."""

    def __init__(self, parent: QWidget, *, is_top: bool) -> None:
        super().__init__(parent)
        self._is_top = is_top
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.hide()

    def _label_text(self) -> str:
        from core import i18n

        if i18n.get_language() == i18n.LANG_EN:
            return "Full-width top" if self._is_top else "Full-width bottom"
        return "顶部全宽" if self._is_top else "底部全宽"

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = self.palette().color(QPalette.ColorRole.Highlight)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = min(6.0, rect.height() / 2.0)

        painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 34))
        painter.setPen(
            QPen(QColor(accent.red(), accent.green(), accent.blue(), 170), 1.0, Qt.PenStyle.DashLine)
        )
        painter.drawRoundedRect(rect, radius, radius)

        label = self._label_text()
        font = QFont(self.font())
        base_pt = font.pointSizeF() if font.pointSizeF() > 0 else 9.0
        font.setPointSizeF(max(7.5, min(9.0, base_pt - 0.5)))
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(label)
        if rect.width() >= tw + 16 and rect.height() >= 14:
            pill_w = tw + 14
            pill_h = min(rect.height() - 2.0, fm.height() + 2.0)
            pill = QRectF(
                rect.center().x() - pill_w / 2.0,
                rect.center().y() - pill_h / 2.0,
                pill_w,
                pill_h,
            )
            painter.setPen(Qt.PenStyle.NoPen)
            dark = accent.darker(140)
            painter.setBrush(QColor(dark.red(), dark.green(), dark.blue(), 190))
            painter.drawRoundedRect(pill, pill_h / 2.0, pill_h / 2.0)
            painter.setPen(QColor(255, 255, 255, 240))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)
        painter.end()


class PickerDropController(QObject):
    """Coordinates Color Map drop preview, edge/stack hosts, and persistence."""

    def __init__(self, owner) -> None:
        super().__init__(owner)
        self.owner = owner
        self._hosts: dict[str, PanelHost] = {}
        self._containers: dict[str, QWidget] = {}
        self._indicator: DropIndicator | None = None
        self._indicator_zone: str = ""
        self._top_guide: _EdgeGuideRail | None = None
        self._bottom_guide: _EdgeGuideRail | None = None
        self._floating_guides_active = False
        self._floating_guides_pids: tuple[str, ...] = ()
        self._side_margin = 0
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
        on_panel_drag_change(self._on_panel_drag_change)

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
        host.installEventFilter(self)
        return host

    def _build_workspace(self) -> None:
        owner = self.owner
        main_layout = owner.main_layout
        stack = owner.stack
        stack_idx = main_layout.indexOf(stack)
        if stack_idx < 0:
            stack_idx = main_layout.count()

        # 0. Full-width top band (above middle_row), hidden (0px) until populated
        self.window_top_container = QWidget(owner.centralWidget())
        wtop_layout = QVBoxLayout(self.window_top_container)
        wtop_layout.setContentsMargins(0, 0, 0, 0)
        wtop_layout.setSpacing(0)
        self.window_top_host = self._build_host(SLOT_WINDOW_TOP)
        wtop_layout.addWidget(self.window_top_host)
        self.window_top_container.hide()
        main_layout.insertWidget(stack_idx, self.window_top_container)
        self.window_top_dock_gap = QWidget(owner.centralWidget())
        self.window_top_dock_gap.setFixedHeight(4)
        self.window_top_dock_gap.hide()
        main_layout.insertWidget(stack_idx + 1, self.window_top_dock_gap)

        # Middle row: [left_dock | picker_column | right_dock], stays hidden
        # until at least one edge/center dock is visible so owner.stack
        # remains a direct child of centralWidget() by default.
        # Top and bottom picker docks live *inside* picker_column so panels
        # dropped above or below the picker stay stacked in the same column
        # instead of spanning full width across unrelated side columns.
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
        col_layout.setSpacing(0)

        # 1. Top dock directly above the color map inside picker_column
        self.top_container = QWidget(self.picker_column)
        top_layout = QVBoxLayout(self.top_container)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(0)
        self.top_host = self._build_host(SLOT_TOP)
        top_layout.addWidget(self.top_host)
        self.top_container.hide()
        self._col_idx_top = col_layout.count()
        col_layout.addWidget(self.top_container)
        self.top_dock_gap = QWidget(self.picker_column)
        self.top_dock_gap.setFixedHeight(4)
        self.top_dock_gap.hide()
        col_layout.addWidget(self.top_dock_gap)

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
        self.center_tab_gap = QWidget(self.picker_column)
        self.center_tab_gap.setFixedHeight(2)
        self.center_tab_gap.hide()
        col_layout.addWidget(self.center_tab_gap)

        self.picker_inner_stack = _CurrentPageStackedWidget(self.picker_column)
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

        self._col_idx_picker = col_layout.count()
        col_layout.addWidget(self.picker_inner_stack, 1)

        # 2. Bottom dock directly below the color map inside picker_column
        self.bottom_dock_gap = QWidget(self.picker_column)
        self.bottom_dock_gap.setFixedHeight(4)
        self.bottom_dock_gap.hide()
        col_layout.addWidget(self.bottom_dock_gap)
        self.bottom_container = QWidget(self.picker_column)
        bottom_layout = QVBoxLayout(self.bottom_container)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(0)
        self.bottom_host = self._build_host(SLOT_BOTTOM)
        bottom_layout.addWidget(self.bottom_host)
        self.bottom_container.hide()
        self._col_idx_bottom = col_layout.count()
        col_layout.addWidget(self.bottom_container)

        self._col_idx_spacer = col_layout.count()
        col_layout.addStretch(0)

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
            SLOT_WINDOW_TOP: self.window_top_host,
            SLOT_TOP: self.top_host,
            SLOT_BOTTOM: self.bottom_host,
            SLOT_LEFT: self.left_host,
            SLOT_RIGHT: self.right_host,
            SLOT_CENTER: self.center_host,
        }
        self._containers = {
            SLOT_WINDOW_TOP: self.window_top_container,
            SLOT_TOP: self.top_container,
            SLOT_BOTTOM: self.bottom_container,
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
        for outer in (
            self.middle_row,
            self.owner.centralWidget(),
            getattr(self.owner, "title_bar", None),
        ):
            if outer is not None:
                outer.setAcceptDrops(True)
                outer.installEventFilter(self)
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
        if self.window_edge_drop_at(global_pos, panel_ids, from_floating=from_floating) is not None:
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

    def extra_window_top_height(self) -> int:
        if not self.window_top_container.isVisible():
            return 0
        hint = max(
            self.window_top_host.column_hint(),
            self.window_top_container.sizeHint().height(),
        )
        if hint <= 0:
            return 0
        gap = self._band_spacing() if not self.window_top_dock_gap.isHidden() else 0
        return hint + gap

    def extra_column_top_height(self) -> int:
        extra = 0
        if self.top_container.isVisible():
            hint = max(self.top_host.column_hint(), self.top_container.sizeHint().height())
            if hint > 0:
                gap = self._band_spacing() if not self.top_dock_gap.isHidden() else 0
                extra += hint + gap
        if self.center_tab_bar.isVisible():
            tab_gap = self.center_tab_gap.height() if not self.center_tab_gap.isHidden() else 0
            extra += self.center_tab_bar.sizeHint().height() + tab_gap
        return extra

    def extra_top_height(self) -> int:
        return self.extra_window_top_height() + self.extra_column_top_height()

    def extra_bottom_height(self) -> int:
        if not self.bottom_container.isVisible():
            return 0
        hint = max(self.bottom_host.column_hint(), self.bottom_container.sizeHint().height())
        if hint <= 0:
            return 0
        gap = self._band_spacing() if not self.bottom_dock_gap.isHidden() else 0
        return hint + gap

    def side_columns_height(self, *, picker_visible: bool = True) -> int:
        """Height required by visible side columns (excluding single side wheels when picker shows)."""
        tallest = 0
        for container, host in ((self.left_container, self.left_host),
                                (self.right_container, self.right_host)):
            if not container.isVisible():
                continue
            vis = host.visible_panels()
            if not vis:
                continue
            if picker_visible and len(vis) == 1 and registry.is_wheel_panel(vis[0]):
                continue
            h = max(host.column_hint(), container.minimumSizeHint().height())
            if not picker_visible:
                h = max(h, container.sizeHint().height())
            if h > tallest:
                tallest = h
        return tallest

    def _host_has_active_panels(self, host: PanelHost) -> bool:
        if host.visible_panels():
            return True
        ids = host.layout_ids()
        if not ids:
            return False
        layout = workspace_layout(self.owner)
        return any(
            pid in layout.main and pid not in layout.floating and pid not in layout.reserved
            for pid in ids
        )

    def _has_side_docks(self) -> bool:
        return any(
            self._host_has_active_panels(self._hosts[s])
            for s in (SLOT_LEFT, SLOT_RIGHT)
        )

    def sync_side_margins(self, side: int | None = None) -> None:
        """Align single-column top/bottom and full-width top margins with panel_host."""
        if side is not None:
            self._side_margin = max(0, int(side))
        elif self._side_margin == 0:
            sl = getattr(self.owner, "sliders_layout", None)
            if sl is not None:
                self._side_margin = max(0, int(sl.contentsMargins().left()))
        margin = self._side_margin
        col_margin = 0 if self._has_side_docks() else margin
        self.window_top_host.set_non_picker_side_margin(margin)
        self.top_host.set_non_picker_side_margin(col_margin)
        self.bottom_host.set_non_picker_side_margin(col_margin)

    def _window_edge_drag_allowed(
        self,
        panel_ids: tuple[str, ...],
        *,
        from_floating: bool,
    ) -> bool:
        if not panel_ids or not self._has_side_docks():
            return False
        if from_floating and any(map(registry.is_lab_panel, panel_ids)):
            return False
        owner = self.owner
        if not self.middle_row.isVisible():
            return False
        if not bool(getattr(owner, "cfg", {}).get("panelDrag", False)):
            return False
        if not self._can_drop_onto_picker(panel_ids, from_floating=from_floating):
            return False
        main_host = getattr(owner, "panel_host", None)
        if (
            len(panel_ids) == 1
            and registry.is_wheel_panel(panel_ids[0])
            and not from_floating
            and not self.owns_panel(panel_ids[0])
            and (main_host is None or panel_ids[0] not in main_host.tree().panels())
        ):
            visible_wheels = (
                list(owner._wheel_visible_keys())
                if hasattr(owner, "_wheel_visible_keys")
                else []
            )
            if (
                len(visible_wheels) <= 1
                and registry.wheel_panel_key(panel_ids[0]) in visible_wheels
            ):
                return False
        return True

    def _adaptive_inner_lip(self, local_pos: QPoint, *, is_top: bool) -> int:
        """Inner edge band thickness, capped to 1/3 of any short edge panel underneath."""
        owner = self.owner
        scale = float(getattr(owner, "cfg", {}).get("uiScale", 100) or 100) / 100.0
        lip = max(8, int(round(10 * scale)))
        for slot in (SLOT_LEFT, SLOT_RIGHT, SLOT_TOP, SLOT_BOTTOM):
            host = self._hosts[slot]
            if not host.isVisible():
                continue
            host_tl = host.mapTo(owner, QPoint(0, 0))
            host_rect = QRect(host_tl, host.size())
            if not (host_rect.left() <= local_pos.x() <= host_rect.right()):
                continue
            for pid in host.visible_panels():
                box = host.frame_for(pid) or host.widget_for(pid)
                if box is None or not box.isVisible():
                    continue
                b_rect = QRect(box.mapTo(owner, QPoint(0, 0)), box.size())
                if not (b_rect.left() <= local_pos.x() <= b_rect.right()):
                    continue
                if is_top and abs(b_rect.top() - host_rect.top()) <= 2:
                    if b_rect.height() > 0:
                        lip = min(lip, max(6, b_rect.height() // 3))
                elif not is_top and abs(b_rect.bottom() - host_rect.bottom()) <= 2:
                    if b_rect.height() > 0:
                        lip = min(lip, max(6, b_rect.height() // 3))
        return lip

    def window_top_drop_rect(
        self,
        global_pos: QPoint,
        panel_ids: tuple[str, ...],
        *,
        from_floating: bool = False,
    ) -> QRect | None:
        """Full-width top drop target along TitleBar / top outer rim of middle_row."""
        if bool(self.window_top_host.visible_panels()):
            return None
        if not self._window_edge_drag_allowed(panel_ids, from_floating=from_floating):
            return None
        owner = self.owner
        # Never hijack drops aimed directly at a visible picker/center tab strip.
        for bar in (getattr(owner, "picker_tab_bar", None), self.center_tab_bar):
            if bar is not None and bar.isVisible() and bar.rect().contains(bar.mapFromGlobal(global_pos)):
                return None
        local_pos = owner.mapFromGlobal(global_pos)
        mid_tl = self.middle_row.mapTo(owner, QPoint(0, 0))
        mid_rect = QRect(mid_tl, self.middle_row.size())
        if not mid_rect.isValid() or mid_rect.width() <= 0 or mid_rect.height() <= 0:
            return None
        inner_lip = self._adaptive_inner_lip(local_pos, is_top=True)
        strip_bottom = min(mid_rect.bottom(), mid_rect.top() + inner_lip - 1)
        hit_rect = QRect(mid_rect.left(), 0, mid_rect.width(), max(1, strip_bottom + 1))
        if not hit_rect.contains(local_pos):
            return None
        preview_h = max(40, min(68, mid_rect.height() // 4))
        return QRect(mid_rect.left(), mid_rect.top(), mid_rect.width(), preview_h)

    def window_bottom_drop_rect(
        self,
        global_pos: QPoint,
        panel_ids: tuple[str, ...],
        *,
        from_floating: bool = False,
    ) -> QRect | None:
        """Full-width bottom drop target along the window's bottom outer rim."""
        owner = self.owner
        main_host = getattr(owner, "panel_host", None)
        if main_host is None or bool(main_host.visible_panels()):
            return None
        if not self._window_edge_drag_allowed(panel_ids, from_floating=from_floating):
            return None
        local_pos = owner.mapFromGlobal(global_pos)
        mid_tl = self.middle_row.mapTo(owner, QPoint(0, 0))
        mid_rect = QRect(mid_tl, self.middle_row.size())
        if not mid_rect.isValid() or mid_rect.width() <= 0 or mid_rect.height() <= 0:
            return None
        inner_lip = self._adaptive_inner_lip(local_pos, is_top=False)
        strip_top = max(mid_rect.top(), mid_rect.bottom() - inner_lip + 1)
        hit_rect = QRect(
            mid_rect.left(),
            strip_top,
            mid_rect.width(),
            max(inner_lip, owner.height() - strip_top),
        )
        if not hit_rect.contains(local_pos):
            return None
        preview_h = max(40, min(68, mid_rect.height() // 4))
        return QRect(
            mid_rect.left(),
            mid_rect.bottom() - preview_h + 1,
            mid_rect.width(),
            preview_h,
        )

    def window_edge_drop_at(
        self,
        global_pos: QPoint,
        panel_ids: tuple[str, ...],
        *,
        from_floating: bool = False,
    ) -> tuple[str, QRect] | None:
        top_rect = self.window_top_drop_rect(global_pos, panel_ids, from_floating=from_floating)
        if top_rect is not None:
            return (rearrange.WINDOW_TOP, top_rect)
        bot_rect = self.window_bottom_drop_rect(global_pos, panel_ids, from_floating=from_floating)
        if bot_rect is not None:
            return (rearrange.WINDOW_BOTTOM, bot_rect)
        return None

    def _has_open_window_edge_slot(self) -> bool:
        if not self._has_side_docks() or not self.middle_row.isVisible():
            return False
        main_host = getattr(self.owner, "panel_host", None)
        need_top = not bool(self.window_top_host.visible_panels())
        need_bot = main_host is not None and not bool(main_host.visible_panels())
        return need_top or need_bot

    # ── Drag-Time Full-Width Guide Rails ─────────────────────────────────

    def _on_panel_drag_change(self, active: bool) -> None:
        if sip.isdeleted(self) or sip.isdeleted(self.owner):
            return
        if not active:
            self._floating_guides_active = False
            self._floating_guides_pids = ()
            self.hide_drag_guides()
            return
        self._refresh_drag_guides()

    def set_floating_drag_guides(
        self,
        active: bool,
        *,
        panel_ids: tuple[str, ...] = (),
    ) -> None:
        """Show/hide full-width guide rails while a floating window hovers over MainWindow."""
        if sip.isdeleted(self) or sip.isdeleted(self.owner):
            return
        self._floating_guides_active = bool(active)
        self._floating_guides_pids = tuple(panel_ids) if active else ()
        if active:
            self._refresh_drag_guides()
        else:
            self.hide_drag_guides()

    def hide_drag_guides(self) -> None:
        if sip.isdeleted(self):
            return
        for rail in (self._top_guide, self._bottom_guide):
            if rail is not None and not sip.isdeleted(rail):
                rail.hide()

    def _refresh_drag_guides(self) -> None:
        if sip.isdeleted(self) or sip.isdeleted(self.owner):
            return
        owner = self.owner
        if (
            not owner.isVisible()
            or not self.middle_row.isVisible()
            or not self._has_side_docks()
            or not bool(getattr(owner, "cfg", {}).get("panelDrag", False))
        ):
            self.hide_drag_guides()
            return
        qdrag_pid = active_panel_qdrag()
        if qdrag_pid:
            pending = active_library_drag()
            if pending is not None and getattr(owner, "panel_host", None) not in pending.hosts:
                self.hide_drag_guides()
                return
            if not self._window_edge_drag_allowed((qdrag_pid,), from_floating=False):
                self.hide_drag_guides()
                return
        elif self._floating_guides_active:
            if self._floating_guides_pids and not self._window_edge_drag_allowed(
                self._floating_guides_pids, from_floating=True
            ):
                self.hide_drag_guides()
                return
        else:
            self.hide_drag_guides()
            return
        mid_tl = self.middle_row.mapTo(owner, QPoint(0, 0))
        mid_rect = QRect(mid_tl, self.middle_row.size())
        if not mid_rect.isValid() or mid_rect.width() < 80 or mid_rect.height() < 60:
            self.hide_drag_guides()
            return
        scale = float(getattr(owner, "cfg", {}).get("uiScale", 100) or 100) / 100.0
        rail_h = max(16, int(round(18 * scale)))
        base_lip = max(8, int(round(10 * scale)))
        inset_x = max(4, int(round(6 * scale)))
        ind_visible = self._indicator is not None and not sip.isdeleted(self._indicator) and self._indicator.isVisible()
        active_zone = self._indicator_zone if ind_visible else ""

        show_top = (
            not bool(self.window_top_host.visible_panels())
            and active_zone != rearrange.WINDOW_TOP
        )
        main_host = getattr(owner, "panel_host", None)
        show_bot = (
            main_host is not None
            and not bool(main_host.visible_panels())
            and active_zone != rearrange.WINDOW_BOTTOM
        )

        if show_top:
            if self._top_guide is None or sip.isdeleted(self._top_guide):
                self._top_guide = _EdgeGuideRail(owner, is_top=True)
            tbar = getattr(owner, "title_bar", None)
            if tbar is not None and tbar.isVisible():
                top_y = max(2, mid_rect.top() - rail_h // 2)
            else:
                top_y = max(2, mid_rect.top() - 2)
            self._top_guide.setGeometry(
                QRect(mid_rect.left() + inset_x, top_y, max(20, mid_rect.width() - 2 * inset_x), rail_h)
            )
            self._top_guide.show()
            self._top_guide.raise_()
        elif self._top_guide is not None and not sip.isdeleted(self._top_guide):
            self._top_guide.hide()

        if show_bot:
            if self._bottom_guide is None or sip.isdeleted(self._bottom_guide):
                self._bottom_guide = _EdgeGuideRail(owner, is_top=False)
            bot_y = min(owner.height() - rail_h - 2, mid_rect.bottom() - base_lip + 1)
            bot_y = max(mid_rect.top(), bot_y)
            self._bottom_guide.setGeometry(
                QRect(
                    mid_rect.left() + inset_x,
                    bot_y,
                    max(20, mid_rect.width() - 2 * inset_x),
                    rail_h,
                )
            )
            self._bottom_guide.show()
            self._bottom_guide.raise_()
        elif self._bottom_guide is not None and not sip.isdeleted(self._bottom_guide):
            self._bottom_guide.hide()

        if ind_visible and self._indicator is not None:
            self._indicator.raise_()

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
        self._sync_column_layout()
        width = self.owner.width()
        self._side_width_extra = width - self.centre_width_for_window(width)
        if (
            (self._top_guide is not None and not sip.isdeleted(self._top_guide) and self._top_guide.isVisible())
            or (self._bottom_guide is not None and not sip.isdeleted(self._bottom_guide) and self._bottom_guide.isVisible())
        ):
            self._refresh_drag_guides()
        if not self._side_width_extra:
            return
        header = (
            visible_picker_chrome_height(self.owner)
            if (self.center_shows_picker() and self.top_container.isHidden())
            else 0
        )
        if self.top_container.isHidden() and not self.center_tab_bar.isHidden():
            header += self.center_tab_bar.sizeHint().height() + self.center_tab_gap.height()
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

    def _sync_column_layout(self) -> None:
        """Keep picker_column gaps and vertical stretch policy deterministic."""
        owner = self.owner
        stack = getattr(owner, "stack", None)
        ptc = getattr(owner, "picker_tab_container", None)
        stack_shown = stack is not None and not stack.isHidden()
        ptc_shown = ptc is not None and not ptc.isHidden()
        center_page_shown = (
            not self.center_shows_picker()
            and bool(self.center_host.visible_panels())
        )
        picker_body_shown = stack_shown or ptc_shown or center_page_shown

        gap = self._band_spacing()
        wtop_vis = not self.window_top_container.isHidden()
        top_vis = not self.top_container.isHidden()
        bot_vis = not self.bottom_container.isHidden()
        ctab_vis = not self.center_tab_bar.isHidden()
        left_vis = not self.left_container.isHidden()
        right_vis = not self.right_container.isHidden()
        sliders_cont = getattr(owner, "sliders_container", None)
        sliders_vis = sliders_cont is not None and not sliders_cont.isHidden()
        below_wtop_shown = (
            picker_body_shown or top_vis or bot_vis or ctab_vis
            or left_vis or right_vis or sliders_vis
        )

        self.window_top_dock_gap.setFixedHeight(gap)
        self.window_top_dock_gap.setVisible(wtop_vis and below_wtop_shown)
        self.top_dock_gap.setFixedHeight(gap)
        self.top_dock_gap.setVisible(top_vis and (ctab_vis or picker_body_shown or bot_vis))
        self.center_tab_gap.setVisible(ctab_vis and picker_body_shown)
        self.bottom_dock_gap.setFixedHeight(gap)
        self.bottom_dock_gap.setVisible(bot_vis and (picker_body_shown or ctab_vis))
        self.picker_inner_stack.updateGeometry()

        cfg = getattr(owner, "cfg", None)
        ringless = False
        if isinstance(cfg, dict):
            if callable(getattr(stack, "currentIndex", None)):
                from ui.window.picker_elements import primary_config
                ringless = bool(primary_config(owner).get("hideHueRing", False))
            else:
                ringless = bool(cfg.get("hideHueRing", False))

        picker_expands = picker_body_shown and (
            (self.center_shows_picker() and stack_shown and ringless)
            or (not self.center_shows_picker() and self.center_host.has_fill_holder())
        )
        # Never stretch top_container or bottom_container past their sizeHint():
        # expanding top_container would push stack below window_layout()'s
        # predicted extra_top_height() and shift preview_box off the wheel.
        col_layout = self.picker_column.layout()
        col_layout.setStretch(self._col_idx_top, 0)
        col_layout.setStretch(self._col_idx_picker, 1 if picker_expands else 0)
        col_layout.setStretch(self._col_idx_bottom, 0)
        col_layout.setStretch(self._col_idx_spacer, 0 if picker_expands else 1)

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
        edge_hit = self.window_edge_drop_at(
            global_pos, panel_ids, from_floating=from_floating
        )
        if edge_hit is not None:
            return edge_hit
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

    def _show_indicator(self, rect: QRect, zone: str) -> None:
        if self._indicator is None:
            self._indicator = DropIndicator(self.owner)
        self._indicator_zone = str(zone or "")
        self._indicator.show_drop(rect, zone=zone)
        self._refresh_drag_guides()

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
        self._show_indicator(rect, zone)
        return hit

    def hide_drop_hint(self, *, immediate: bool = False) -> None:
        if immediate:
            self._leave_timer.stop()
            self._clear_indicator_now()
        else:
            self._leave_timer.start()

    def _clear_indicator_now(self) -> None:
        self._indicator_zone = ""
        if self._indicator is not None:
            self._indicator.hide()
        self._refresh_drag_guides()

    # ── Event Filter for Native QDrag over Main Color Map ────────────────

    def _valid_library_drag(self, pending: LibraryDrag | None, panel_id: str, event) -> bool:
        if pending is None:
            return True
        return (
            panel_id == pending.panel_id
            and getattr(self.owner, "panel_host", None) in pending.hosts
            and (pending.member_source is None or event.source() is pending.member_source)
        )

    def _commit_drop_zone(self, panel_id: str, zone: str, pending: LibraryDrag | None) -> None:
        if (
            pending is not None
            and panel_id == pending.panel_id
            and getattr(self.owner, "panel_host", None) in pending.hosts
        ):
            pending.picker_zone = zone
            return
        # Defer widget reparenting cleanly past QDrag.exec() unwind!
        self.defer_panel_drop(panel_id, zone)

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

        # 1. Intercept the outer full-width top/bottom rims across docked edge hosts.
        if obj in self._hosts.values():
            if etype == QEvent.Type.DragLeave:
                self.hide_drop_hint(immediate=False)
                return False
            panel_id = self._dragged_panel_from_mime(event.mimeData())
            if not panel_id or not self._valid_library_drag(pending, panel_id, event):
                return False
            global_pt = obj.mapToGlobal(event.position().toPoint())
            edge_hit = self.window_edge_drop_at(global_pt, (panel_id,), from_floating=False)
            if edge_hit is None:
                self.hide_drop_hint(immediate=True)
                return False
            edge_zone, edge_rect = edge_hit
            obj.clear_drop_hint()
            if etype in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                self._leave_timer.stop()
                self._show_indicator(edge_rect, edge_zone)
                event.acceptProposedAction()
                return True
            if etype == QEvent.Type.Drop:
                self.hide_drop_hint(immediate=True)
                event.acceptProposedAction()
                self._commit_drop_zone(panel_id, edge_zone, pending)
                return True
            return False

        # 2. Outer containers (middle_row / centralWidget / title_bar) catch full-width top/bottom rims.
        title_bar = getattr(self.owner, "title_bar", None)
        outer_targets = (
            self.middle_row,
            self.owner.centralWidget(),
            title_bar,
        )
        if obj in outer_targets:
            if not self._has_open_window_edge_slot():
                return False
            if obj is title_bar and bool(self.window_top_host.visible_panels()):
                event.ignore()
                return True
            if etype == QEvent.Type.DragLeave:
                self.hide_drop_hint(immediate=False)
                return False
            panel_id = self._dragged_panel_from_mime(event.mimeData())
            if not panel_id or not self._valid_library_drag(pending, panel_id, event):
                return False
            if not self._can_drop_onto_picker((panel_id,), from_floating=False):
                return False
            global_pt = obj.mapToGlobal(event.position().toPoint())
            if (
                obj is self.owner.centralWidget()
                and title_bar is not None
                and title_bar.isVisible()
                and bool(self.window_top_host.visible_panels())
                and title_bar.rect().contains(title_bar.mapFromGlobal(global_pt))
            ):
                event.ignore()
                return True
            edge_hit = self.window_edge_drop_at(global_pt, (panel_id,), from_floating=False)
            if etype == QEvent.Type.DragEnter:
                if edge_hit is not None:
                    self._leave_timer.stop()
                    self._show_indicator(edge_hit[1], edge_hit[0])
                # Accept DragEnter so Qt keeps sending DragMove as the cursor
                # moves toward the top/bottom outer rim.
                event.acceptProposedAction()
                return True
            if etype == QEvent.Type.DragMove:
                if edge_hit is not None:
                    self._leave_timer.stop()
                    self._show_indicator(edge_hit[1], edge_hit[0])
                    event.acceptProposedAction()
                    return True
                self.hide_drop_hint(immediate=True)
                event.ignore()
                return True
            if etype == QEvent.Type.Drop:
                self.hide_drop_hint(immediate=True)
                if edge_hit is None:
                    event.ignore()
                    return True
                event.acceptProposedAction()
                self._commit_drop_zone(panel_id, edge_hit[0], pending)
                return True
            return False

        # 3. Leave ordinary tab reorders to PickerTabBar itself.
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

        if not self._valid_library_drag(pending, panel_id, event):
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
            self._commit_drop_zone(panel_id, zone, pending)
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
        elif pending.picker_zone not in (*rearrange.ZONES, rearrange.WINDOW_TOP, rearrange.WINDOW_BOTTOM):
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
        if (zone not in (*rearrange.ZONES, rearrange.WINDOW_TOP, rearrange.WINDOW_BOTTOM)
                or not workspace_layout(self.owner).accepts_main_drop(panel_ids)):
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
            updated = rearrange.insert_subtree(
                existing, group, prepend=slot in (SLOT_WINDOW_TOP, SLOT_TOP)
            )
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

        if zone == rearrange.WINDOW_BOTTOM:
            main_host = owner.panel_host
            merged = rearrange.drop_panels(main_host.tree(), all_dockable, prepend=True)
            main_host.set_tree(merged)
            owner.save_panel_layout(merged)
            return main_host

        slot_map = {
            rearrange.WINDOW_TOP: SLOT_WINDOW_TOP,
            rearrange.TOP: SLOT_TOP,
            rearrange.BOTTOM: SLOT_BOTTOM,
            rearrange.LEFT: SLOT_LEFT,
            rearrange.RIGHT: SLOT_RIGHT,
        }
        slot = slot_map.get(zone, SLOT_TOP)
        target_host = self._hosts[slot]
        existing = target_host.tree()
        as_tabs = bool(not wheel_pids and not any(map(registry.is_lab_panel, pids))
                       and getattr(owner, "cfg", {}).get("slidersTabs", False)
                       and existing.panels())
        merged = rearrange.drop_panels(
            existing, all_dockable,
            prepend=slot in (SLOT_WINDOW_TOP, SLOT_TOP, SLOT_BOTTOM),
            as_tabs=as_tabs,
        )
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

    def deduplicate_hosts(
        self,
        winner_host: PanelHost,
        *,
        panel_ids: tuple[str, ...] | None = None,
    ) -> None:
        """Ensure panels mounted in *winner_host* no longer live in another host."""
        if (
            self._suppress_dedup
            or sip.isdeleted(self)
            or sip.isdeleted(self.owner)
            or sip.isdeleted(winner_host)
        ):
            return
        ids = tuple(panel_ids) if panel_ids is not None else tuple(winner_host.layout_ids())
        self._suppress_dedup = True
        try:
            others = (h for h in self.all_docked_hosts() if h is not winner_host)
            if self._prune_hosts(others, ids):
                self._finalize_arrangement(
                    touched_wheel=any(registry.is_wheel_panel(p) for p in ids)
                )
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
            host.set_drag_enabled(drag_enabled, remount=not (remount or hidden_changed))
            configure_tab_drops(owner, host, always=slot == SLOT_CENTER)
            if (remount or hidden_changed) and host.tree().panels():
                host.set_tree(host.tree())
            if chrome is not None:
                host.apply_chrome(chrome)
            vis = host.visible_panels()
            cont = self._containers[slot]
            if slot != SLOT_CENTER:
                cont.setVisible(bool(vis))
                if slot in (SLOT_WINDOW_TOP, SLOT_TOP, SLOT_BOTTOM):
                    host.setSizePolicy(
                        QSizePolicy.Policy.Preferred,
                        QSizePolicy.Policy.Maximum,
                    )
                if slot in (SLOT_LEFT, SLOT_RIGHT):
                    # A wheel's size hint can fall back to its startup size
                    # on wide displays. Let the row determine its height.
                    single_wheel = len(vis) == 1 and registry.is_wheel_panel(vis[0])
                    host.setSizePolicy(QSizePolicy.Policy.Preferred,
                                       QSizePolicy.Policy.Expanding if single_wheel
                                       else QSizePolicy.Policy.Maximum)
                    cont.layout().setAlignment(
                        host,
                        Qt.AlignmentFlag(0) if single_wheel else Qt.AlignmentFlag.AlignTop,
                    )

        self._sync_picker_parent()
        self._sync_center_tabs()
        self._sync_column_layout()
        self.sync_side_margins()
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
            self.center_tab_gap.hide()
            self.picker_inner_stack.setCurrentIndex(0)
            self._sync_picker_preview_visibility()
            self._sync_column_layout()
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
        self._sync_column_layout()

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
        self._sync_column_layout()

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
        self._sync_column_layout()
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
            queue_history(self.owner)

    def _on_host_tab_changed(self, slot: str, _idx: int) -> None:
        if slot == SLOT_CENTER:
            self._sync_center_tabs()
        self.save_into_config()
        queue_history(self.owner)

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
        queue_history(owner)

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
