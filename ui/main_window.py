import os
import sys

from PyQt6.QtCore import QEvent, QSize, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core import config
from core.history_commit import HistoryCommitController
from core.logging_utils import get_logger

_logger = get_logger("main_window")
# Re-exported for backwards compatibility (main.py / tests import these from
# ui.main_window even though the implementations now live in mixin modules).
from core.foreground import (
    _exe_matches_drawing_app,  # noqa: F401  (re-export)
    _resolve_process_exe,  # noqa: F401  (re-export)
    _title_matches_drawing_app,  # noqa: F401  (re-export)
    bring_process_to_foreground,  # noqa: F401  (re-export)
    identify_drawing_app,  # noqa: F401  (re-export)
    is_drawing_app_menu_open,  # noqa: F401  (re-export)
    is_known_non_drawing_exe,  # noqa: F401  (re-export)
    find_running_drawing_software,  # noqa: F401  (re-export)
)
from ui.panels.edit_history import queue_history
from ui.window.workspace import WorkspaceMixin
from ui.window.lab_pages import standalone_lab_pages
from ui.color_model import ColorState
from ui.color_compare import ColorCompareState
from ui.color_history_stack import ColorHistoryStack
from core.color_modules import picker_config
from ui.panels import registry
from ui.window.picker_elements import compare_in_use, lab_config, primary_config
from ui.color_session import ColorSession
from ui.sv_lock import SvLockState
from ui.panels.host import PanelHost
from ui.color_preview_box import ColorPreviewBox
from ui.lab_visualizer import LabSlider, LabSquare
from ui.picker_panes import LabPane, PickerTabBar, WheelPane
from ui.wheel_grip import WheelGripBar
from ui.wheel_modules import WheelModulePanel
from functools import cached_property
from ui.lazy_views import WheelPages
from ui.widgets import ColorValueReadout, PickerIconButton, TitleBar, _title_bar_content_offset  # noqa: F401  (re-export)
from ui.window.module_defs import _MODULE_DEFS, _MODULE_NAMES, _MODULE_ORDER
from ui.window import (
    ColorSlotsMixin,
    ColorUpdatesMixin,
    FloatingPanelsMixin,
    HotkeyMixin,
    LayoutMixin,
    PanelProviderMixin,
    PickerActionsMixin,
    PopupPanelMixin,
    SyncMixin,
    ThemeMixin,
    TrayMixin,
)

class MainWindow(WorkspaceMixin, PickerActionsMixin, ThemeMixin, LayoutMixin, ColorUpdatesMixin,
                 TrayMixin, SyncMixin, HotkeyMixin, ColorSlotsMixin,
                 PanelProviderMixin, FloatingPanelsMixin, PopupPanelMixin, QMainWindow):

    def _panel_mount_changed(self):
        """The panel mount changed: the content height may have, re-evaluate.

        Mounting happens during construction (before the window is shown) and
        on arrangement changes. Defer: size hints are unreliable until the
        surrounding layouts have run.
        """
        self._panel_mount_pending = True
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(0, self._panel_mount_apply)

    def _panel_mount_apply(self):
        if not getattr(self, "_panel_mount_pending", False):
            return
        self._panel_mount_pending = False
        # An empty column takes no room at all — otherwise its margins keep
        # a band of nothing under the picker and the window's minimum height
        # stops hugging it. Empty means "nothing the user can see": groups
        # that are merely mounted but switched off must not hold a band open.
        host = getattr(self, "panel_host", None)
        if host is not None:
            self.sliders_container.setVisible(bool(host.visible_panels()))
        if getattr(self, "_syncing_picker_tabs", False):
            self._adjust_content_height()
            return
        sync_tabs = getattr(self, "_sync_picker_tab_bar", None)
        if callable(sync_tabs):
            self._syncing_picker_tabs = True
            try:
                sync_tabs()
            finally:
                self._syncing_picker_tabs = False
        else:
            self._adjust_content_height()

    def _can_accept_external_panel(self, panel_id: str) -> bool:
        from ui.window.placements import can_accept_grip
        return can_accept_grip(self, panel_id)

    def _panel_rearranged(self, tree):
        """The user dragged a panel somewhere else.

        The host has already re-mounted it, so all that is left is to write
        the arrangement down and re-run the one path that applies visibility
        and the height policy — the same one every other arrangement change
        goes through.
        """
        pdrop = getattr(self, "picker_drop", None)
        claimed_from_edge = False
        if pdrop is not None:
            moved_ids = tuple(tree.panels())
            claimed_from_edge = any(
                not set(moved_ids).isdisjoint(ehost.layout_ids())
                for ehost in pdrop.edge_hosts()
            )
            QTimer.singleShot(
                0,
                lambda ids=moved_ids: pdrop.deduplicate_hosts(
                    self.panel_host, panel_ids=ids
                ),
            )
            # A direct grip drop onto the slider column bypasses the picker
            # drop controller, so release the detached LAB modes here too.
            mounted = getattr(self.panel_host, "mounted_panels", None)
            docked = set(mounted()) if callable(mounted) else set(tree.panels())
            detach = getattr(pdrop, "detach_lab_tabs", None)
            if callable(detach):
                detach([pid for pid in tree.panels() if pid in docked])
        from ui.panels import flip
        if groups := flip.groups(self.cfg):
            self.cfg[flip.KEY] = flip.follow_order(groups, tree.panels())
        self.save_panel_layout(tree)
        # When a panel arrives from an edge dock, defer column rebuild until
        # deduplicate_hosts() prunes the source edge host after QDrag unwinds;
        # rebuilding immediately would see the stale pickerDocks claim and
        # evict the just-dropped panel back out of panel_host.
        if not claimed_from_edge:
            config.save_hotkey_config(self.cfg)
            self.refresh_slider_visibility_and_order()
        queue_history(self)

    def _on_panel_split_resized(self, tree):
        record = getattr(self, "save_panel_layout", None)
        if callable(record):
            record(tree)
            config.save_hotkey_config(self.cfg)
            queue_history(self)

    def _on_panel_tab_changed(self, idx: int):
        record = getattr(self, "save_panel_layout", None)
        if callable(record):
            record(self.panel_host.tree())
            config.save_hotkey_config(self.cfg)
        self._adjust_content_height()
        queue_history(self)

    def _on_wheel_panel_shown(self, panel: WheelModulePanel) -> None:
        # Picker tabs and floating pages have their own activation paths.
        # Raw dock tabs can become visible without a module or colour change.
        if panel.window() is self and not self.wheel_stack.isAncestorOf(panel):
            self._sync_wheel_page(panel.wheel)

    def __init__(self, startup_cfg=None):
        super().__init__()
        self.cfg = config.load_hotkey_config() if startup_cfg is None else startup_cfg
        from ui.panels import transitions as _transitions
        _transitions.set_animation_mode(self.cfg.get("uiAnimationMode", "standard"))
        # Resolve the UI language before any widget is built so every tr()
        # lookup sees the configured language.
        from core import i18n
        i18n.set_language(i18n.resolve_language(self.cfg.get("language", "auto")))
        self.current_ui_scale = self.cfg.get("uiScale", 100)
        self.current_rgb = (180, 130, 30)
        # Unified colour model: single source of truth for the picked colour.
        self.color_state = ColorState()
        self.sv_lock = SvLockState(
            enabled=bool(self.cfg.get("svLockEnabled", False)),
            space=self.cfg.get("svLockSpace", "oklch"),
        )
        # Shared picker session: interaction state + slot commands. Picker
        # widgets talk to this instead of climbing up to the window, which is
        # what lets a panel move into its own window later.
        self.color_session = ColorSession(self)
        self.color_session.interactionChanged.connect(self._on_session_interaction_changed)
        self.color_session.slotRequested.connect(self._on_slot_requested)
        self._panel_mount_pending = False
        self.color_session.transparentRequested.connect(
            lambda: self.set_active_transparent())
        self.color_session.compareRevertRequested.connect(
            self.revert_to_compare_color)
        self.color_compare = ColorCompareState(
            enabled=compare_in_use(self.cfg),
        )
        self.color_undo_stack = ColorHistoryStack(capacity=20)
        self.color_undo_stack.seed("fg", getattr(self, "current_rgb", (0, 0, 0)))
        self.color_undo_stack.seed("bg", (255, 255, 255))
        self.history_commit = HistoryCommitController(
            record_on_stroke=bool(self.cfg.get("historyRecordOnStroke", False)),
        )
        self.active_slot = "fg"  # "fg" | "bg"
        # Transparent-color state per slot. When set, the swatch renders the
        # checker tile and CSP writes are sent with IsColorTransparent=true
        # (companion mode) / shortcut fallback (memory mode).
        self._fg_transparent = False
        self._bg_transparent = False
        self._ps_restart_notified: set[int] = set()

        # Deferred-render coalescer.
        # update_video_colors() does heavy pure-visual work (18 slider groove
        # gradients + L-gamut ranges binary search) on every slider/wheel drag
        # step. Running that synchronously inside the dragged widget's
        # mouseMoveEvent blocks the GUI thread and delays the slider handle /
        # color-wheel indicator paints, so they stop following the cursor
        # ("不跟手"). We defer exactly that visual-only work with a coalesced
        # single-shot QTimer so handle/indicator paints flush first and the
        # heavy cosmetics lag by at most one event-loop iteration (~16ms).
        self._deferred_color_timer = QTimer(self)
        self._deferred_color_timer.setSingleShot(True)
        self._deferred_color_timer.setInterval(16)
        self._deferred_color_timer.timeout.connect(self._apply_deferred_color_updates)
        self._deferred_color_pending: tuple[int, int, int] | None = None  # latest (r, g, b) awaiting render
        self._lab_gamut_timer: QTimer = QTimer(self)
        self._lab_gamut_timer.setSingleShot(True)
        self._lab_gamut_timer.timeout.connect(self._update_lab_slider_gamut_range)
        self._lab_prerender_timer: QTimer = QTimer(self)
        self._lab_prerender_timer.setSingleShot(True)
        self._lab_prerender_timer.timeout.connect(self._prerender_lab)
        self._module_layout_timer: QTimer = QTimer(self)
        self._module_layout_timer.setSingleShot(True)
        self._module_layout_timer.timeout.connect(self._flush_module_layout_refresh)
        self._module_layout_refresh_pending: bool = False
        self._module_save_timer: QTimer = QTimer(self)
        self._module_save_timer.setSingleShot(True)
        self._module_save_timer.timeout.connect(self._flush_module_config_save)
        self._module_save_pending: bool = False
        self._deferred_dynamic_gradients_pending: bool = False
        self._gamut_oklch_C = None
        self._gamut_oklch_h = None

        # Content-driven window height state
        self._last_auto_height = None
        self._last_required_height = None
        self._manual_height_override = False
        self._adjusting_content_height = False
        self._content_height_adjust_pending = False
        self._content_height_timer = QTimer(self)
        self._content_height_timer.setSingleShot(True)
        self._content_height_timer.timeout.connect(self._run_deferred_content_height)
        
        # Dragging state (mouse click-through toggle override)
        self.follow_mouse_active = self.cfg.get("followMouseEnabled", False)
        app_inst = QApplication.instance()
        started_at_login = bool(getattr(app_inst, "started_at_login", False))
        self.auto_hidden = bool(started_at_login and self.cfg.get("onlyShowInCsp", False))
        # True after the user explicitly hides via hotkey/tray/close-to-tray, or
        # when launched at Windows login with "onlyShowInCsp" off (start in tray).
        self._user_hidden = bool(started_at_login and not self.cfg.get("onlyShowInCsp", False))

        self.slider_row_layouts = []
        self.slider_rows = {}
        self.slider_labels = {}
        self.resizing = False
        self.resize_dir = None
        self.resize_start_pos = None
        self.resize_start_geometry = None
        
        # DPI-aware screen tracking to prevent size drift when dragging across monitors
        self._last_dpr = None       # Previous screen devicePixelRatio
        self._user_logical_width = None
        self._user_manual_height = None
        self._dpi_transition = False
        self._in_native_move = False

        from ui.window.display_guard import DisplayPlacementGuard
        self._display_guard = DisplayPlacementGuard()
        self._display_restore_timer = QTimer(self)
        self._display_restore_timer.setSingleShot(True)
        self._display_restore_timer.timeout.connect(self._restore_displaced_windows)

        # Park restored floating panels during construction so they never flash
        # or steal focus before init_foreground_tracker() checks the real
        # foreground app and before login background startup settles.
        self._suppress_initial_float_reveal = True
        try:
            self.init_ui()
            self.init_hotkeys()
            if startup_cfg is None:
                self.init_memory_sync()
            else:
                self.init_memory_sync(deferred=True)
            self.init_foreground_tracker()
            if hasattr(self, '_style_ratio'):
                self.apply_layout()
                self._adjust_content_height()
                self.update_geometries()
            else:
                self.apply_theme()
            self.init_tray()
        finally:
            self._suppress_initial_float_reveal = False
        if (not started_at_login
                and not getattr(self, "auto_hidden", False)
                and not getattr(self, "_user_hidden", False)):
            self.set_floating_foreground_visible(True)
        # Timestamp of the last consumed local view-shortcut press (wheel ⇄
        # LAB or next tab), used to deduplicate the tablet + synthetic-mouse
        # event pair.
        self._last_local_view_ts = 0.0
        self._has_app_event_filter = False
        app = QApplication.instance()
        if app is not None:
            container = getattr(self, '_sliders_filter_installed_on', None)
            if container is not None:
                container.removeEventFilter(self)
                self._sliders_filter_installed_on = None
            import weakref
            app._colorink_input_owner = weakref.ref(self)
            app.installEventFilter(self)
            self._has_app_event_filter = True
            self._connect_display_signals(app)
        # Deferred background update check → tray notification, not a modal.
        self._startup_update_checked = False
        self._pending_update = None
        self._update_check_timer = QTimer(self)
        self._update_check_timer.setSingleShot(True)
        self._update_check_timer.timeout.connect(self._check_updates_silently)
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            self._update_check_timer.start(4000)

    @cached_property
    def settings_sidebar(self):
        from ui.settings_sidebar import SettingsSidebar
        sidebar = SettingsSidebar(self)
        sidebar.hide()
        sidebar.settingChanged.connect(self.on_settings_saved)
        return sidebar

    @cached_property
    def picker_overlay(self):
        from ui.color_picker_overlay import ColorPickerOverlay
        overlay = ColorPickerOverlay(None)
        overlay.set_zoom(self.cfg.get("pickerZoom", 6))
        overlay.set_sample_size(self.cfg.get("pickerSampleSize", 1))
        overlay.set_shortcuts_hint_visible(
            self.cfg.get("pickerShowShortcutsHint", True)
        )
        overlay.colorPicked.connect(self._on_picker_color_picked)
        overlay.zoomChanged.connect(self._on_picker_zoom_changed)
        overlay.sampleSizeChanged.connect(self._on_picker_sample_size_changed)
        overlay.shortcutsHintVisibleChanged.connect(
            self._on_picker_shortcuts_hint_changed
        )
        # Pause the sync thread while the picker is up: its GIL traffic
        # and repaint signals make the picker's 16 ms tick drop frames
        # while sweeping, shifting the picked position.
        overlay.activated.connect(self._on_picker_activated)
        overlay.deactivated.connect(self._on_picker_deactivated)

        return overlay

    def _grayscale_options(self):
        from core.dcomp_grayscale import VALID_DCOMP_PRESENT_MODES, VALID_INSPECTION_MODES

        mode = self.cfg.get("grayscaleFilterMode", "oklch")
        region_mode = self.cfg.get("regionGrayscaleFilterMode", "oklch")
        backend = self.cfg.get("grayscaleFilterBackend", "dcomp")
        present_mode = self.cfg.get("grayscaleDcompPresentMode", "gdi")
        if mode not in VALID_INSPECTION_MODES:
            mode = "oklch"
        if region_mode not in VALID_INSPECTION_MODES:
            region_mode = "oklch"
        if present_mode not in VALID_DCOMP_PRESENT_MODES:
            present_mode = "gdi"

        return backend, mode, region_mode, present_mode, self.cfg.get('grayscaleFilterScreen', 'all')

    @cached_property
    def grayscale_overlay(self):
        backend, mode, _, present_mode, screen_target = self._grayscale_options()
        if backend == "mag":
            from core.mag_grayscale import MagFilterController
            controller = MagFilterController(mode="luma")
        else:  # dcomp (默认优先推荐)
            from core.dcomp_grayscale import DCompGrayscaleController
            controller = DCompGrayscaleController(mode=mode)
            controller.set_present_mode(present_mode)
            if (not controller.is_available or not controller.is_healthy) and mode in ("oklch", "luma"):
                _logger.warning("DComp backend unavailable — falling back to Mag (Luma)")
                from core.mag_grayscale import MagFilterController as _Mag
                mag_fb = _Mag(mode="luma")
                if mag_fb.is_available:
                    controller = mag_fb

        controller.set_target(screen_target)

        return controller

    @cached_property
    def region_grayscale_overlay(self):
        backend, _, region_mode, present_mode, screen_target = self._grayscale_options()
        # Window / Region grayscale filter (默认最大化无边框无任务栏窗口，支持自定义框选多区域)
        from core.region_grayscale import (
            RegionGrayscaleController,
            active_region_tuples,
            read_region_entries_from_config,
        )
        region_backend = "mag" if backend == "mag" else "auto"
        region_entries = read_region_entries_from_config(self.cfg)
        controller = RegionGrayscaleController(
            mode="luma" if backend == "mag" else region_mode,
            backend=region_backend,
            regions=active_region_tuples(region_entries),
        )
        controller.set_present_mode(present_mode)
        controller.set_target(screen_target)
        return controller

    def _prepare_grayscale_backend(self):
        from core.dcomp_grayscale import prewarm_device
        prewarm_device()

    def ensure_wheel(self, key):
        if key not in _MODULE_DEFS:
            raise KeyError(key)
        if key not in self.wheel_panels:
            panel = WheelModulePanel(key, _MODULE_DEFS[key]["wheel"],
                                      cfg=picker_config(self.cfg, registry.wheel_panel_id(key)))
            panel.wheel.color_state = self.color_state
            panel.wheel.sv_lock = self.sv_lock
            panel.shown.connect(self._on_wheel_panel_shown)
            panel.wheel.colorChanged.connect(self.on_wheel_color_changed)
            panel.wheel.interactionStarted.connect(self.color_session.begin_interaction)
            panel.wheel.interactionFinished.connect(self.color_session.end_interaction)
            panel.wheel.interactionFinished.connect(self.on_interaction_finished)
            self.wheel_panels[key] = panel
            self.wheel_stack.addWidget(panel)
            self._sync_wheel_page(panel.wheel)
            if hasattr(self, '_wheel_theme'):
                panel.wheel.set_visual_theme(**self._wheel_theme)
        return self.wheel_panels[key]

    def init_ui(self):
        self.setWindowTitle("Colorink")
        # Frameless, transparent, stays on top, taskbar icon based on config
        from ui.chrome_opacity import resolve_chrome_opacity
        from ui.surface_policy import SurfacePolicy
        SurfacePolicy.apply(self, opacity=resolve_chrome_opacity(self.cfg) / 100, resize_layer=True)
        self.update_window_flags()
        
        # Load window dimensions (persisted in logical pixels)
        win_cfg = config.load_window_config()
        scale = self.cfg.get("uiScale", 100) / 100.0
        
        w = win_cfg.get("width", int(320 * scale))
        h = win_cfg.get("height", int(710 * scale))
        self._user_logical_width = w
        self._user_manual_height = h
        
        self.resize(w, h)
        if "x" in win_cfg and "y" in win_cfg:
            sx, sy = int(win_cfg["x"]), int(win_cfg["y"])
            from ui.window.display_guard import MAIN_WINDOW_KEY
            from ui.window.workspace import _clamp_main_window_rect
            cx, cy, _, _ = _clamp_main_window_rect(sx, sy, w, h)
            self.move(cx, cy)
            if (cx, cy) != (sx, sy):
                self._display_guard.record_offscreen_anchor(MAIN_WINDOW_KEY, (sx, sy, w, h))
            else:
                self._display_guard.commit_rect(MAIN_WINDOW_KEY, (sx, sy, w, h), reason="startup")
        else:
            from ui.window.display_guard import MAIN_WINDOW_KEY
            self._display_guard.commit_window(MAIN_WINDOW_KEY, self, reason="startup")

        # Central Widget
        self.central = QWidget(self)
        self.central.setObjectName("CentralWidget")
        self.central.setMouseTracking(True)
        self.setCentralWidget(self.central)
        self.setMouseTracking(True)

        # Main Layout
        self.main_layout = QVBoxLayout(self.central)
        self.main_layout.setContentsMargins(8, 0, 8, 8)  # Thin frame border
        self.main_layout.setSpacing(0)

        # Top chrome (TitleBar + PickerTabBar stacked with 0px gap)
        self.top_bar_layout = QVBoxLayout()
        self.top_bar_layout.setContentsMargins(0, 0, 0, 0)
        self.top_bar_layout.setSpacing(0)
        self.main_layout.addLayout(self.top_bar_layout)

        # Title Bar
        self.title_bar = TitleBar(self)
        self.title_bar.setVisible(self.cfg.get("showTitleBar", True))
        self.title_bar.btn_close.clicked.connect(self.close_application)
        self.title_bar.btn_settings.clicked.connect(self.toggle_settings_sidebar)
        self.top_bar_layout.addWidget(self.title_bar)

        # Picker Tab Bar + grip strip share the same inset as the slider tab
        # strip (4px inside the central widget) so both strips line up.
        self.picker_tab_container = QWidget()
        self.picker_tab_layout = QVBoxLayout(self.picker_tab_container)
        self.picker_tab_layout.setContentsMargins(4, 0, 4, 0)
        self.picker_tab_layout.setSpacing(0)
        self.top_bar_layout.addWidget(self.picker_tab_container)

        # Picker Tab Bar (wheel modules on Wheel page, LAB/OKLab on LAB page)
        self.picker_tab_bar = PickerTabBar(self.picker_tab_container)
        self.picker_tab_layout.addWidget(self.picker_tab_bar)

        # Spacer between the wheel module tabs and the wheel grip strip (when
        # panelDrag=True); hidden when no grip strip is shown so the wheel
        # sits directly below the tab strip without extra blank space.
        self.picker_top_gap = QWidget()
        self.picker_top_gap.setFixedHeight(6)
        self.picker_top_gap.setVisible(False)
        self.picker_tab_layout.addWidget(self.picker_top_gap)

        # Grip strip for the wheel module currently shown. It lives above the
        # picker square so showing it grows the window instead of shrinking
        # the wheel (the slider grips do the same below the picker).
        self.wheel_grip_bar = WheelGripBar("wheel.hsv", "HSV", self.picker_tab_container)
        self.wheel_grip_bar.setVisible(False)
        self.picker_tab_layout.addWidget(self.wheel_grip_bar)

        # Stacked pane for visualizers
        self._top_stack_gap = QWidget(self.central)
        self._top_stack_gap.setFixedHeight(4)
        self.main_layout.addWidget(self._top_stack_gap)

        self.stack = QStackedWidget()
        # The picker takes the spare height (stretch 1). Someone has to: with
        # every item content-sized, a QVBoxLayout spreads the leftover
        # *around* them and the title bar drifts off the top edge.
        self.main_layout.addWidget(self.stack, 1)

        # Pane 1: HSV Color Wheel
        self.pane_wheel = WheelPane()
        wheel_layout = QVBoxLayout(self.pane_wheel)
        wheel_layout.setContentsMargins(0, 0, 0, 0)
        # One real page per wheel module. The stack is switched by the top tab
        # strip; the pages themselves are what the grip strip tears off.
        self.wheel_panels = WheelPages(self)
        self.wheel_stack = QStackedWidget()
        self._floating_wheel_pages = {}
        self._floating_preview_boxes = []
        self._wheel_float_origin = {}
        self._floating_lab_pages = {}
        self._floating_lab_page = None
        self._current_module = str(
            self.cfg.get("colorSpaceModule", "hsv")
        ).lower()
        if self._current_module not in _MODULE_DEFS:
            self._current_module = "hsv"
        self.color_wheel = self.ensure_wheel(self._current_module).wheel
        wheel_layout.addWidget(self.wheel_stack)

        # Source-space tracking — carries the "native" color space the user
        # last interacted with, so sync backends can write source→memory
        # without an RGB→source round-trip.
        self._source_space = "rgb"     # "hsv" | "hls" | "rgb" | "lab" | "oklab" | "oklch" | "cmyk"
        self._source_values = None     # {ch: float, ...}  — float values in that space
        # Per-slot source tracking (fg / bg)
        self._fg_source_space = "rgb"
        self._fg_source_values = None
        self._bg_source_space = "rgb"
        self._bg_source_values = None

        # Floating mode buttons parented to their respective views
        self.btn_mode_wheel = PickerIconButton("☉", self.pane_wheel, icon_kind="mode:lab")
        self.btn_mode_wheel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_wheel.setToolTip("切换模式 (色轮 / LAB)")
        self.btn_mode_wheel.clicked.connect(self.toggle_picker_mode)
        # Never keep keyboard focus: otherwise Space (the default LAB-toggle
        # hotkey) would "click" the focused button from anywhere in the window.
        self.btn_mode_wheel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pane_wheel.set_mode_button(self.btn_mode_wheel)
        
        self.stack.addWidget(self.pane_wheel)
        # Parent readout_wheel to MainWindow (like preview_box) after pane_wheel
        # is in stack so it can hug the gap below stack without clipping.
        self.readout_wheel = self._attach_readout(self.pane_wheel, host=self)

        # Pane 2: LAB Space
        self.pane_lab = LabPane(self)
        self.pane_lab.set_show_checkerboard(lab_config(self.cfg).get("showLabCheckerboard", True))
        self.lab_layout = QHBoxLayout(self.pane_lab)
        self.lab_layout.setContentsMargins(0, 0, 0, 0)
        self.lab_layout.setSpacing(6)
        
        self.lab_square = LabSquare()
        self.lab_square.colorChanged.connect(self.on_lab_square_color_changed)
        self.lab_square.interactionStarted.connect(self.color_session.begin_interaction)
        self.lab_square.interactionFinished.connect(self.color_session.end_interaction)
        self.lab_square.interactionFinished.connect(self.on_interaction_finished)
        self.lab_square.saveHarmonyToGroupRequested.connect(self.on_harmony_save_to_group)
        self.lab_square.sendHarmonyToMixerRequested.connect(self.on_harmony_send_to_mixer)
        # Whenever the plane's box moves (resize, preview-box avoidance,
        # square ⇄ disc) the lightness bar must be re-aligned with it.
        self.lab_square.planeGeometryChanged.connect(self._sync_lab_lightness_bar)
        
        # Set initial visualizer mode from config
        viz_mode = self.cfg.get("visualizerMode", "lab")
        self.lab_square.set_render_mode(viz_mode)
        self.lab_square.set_shape(lab_config(self.cfg).get("labViewShape", "square"))
        self.lab_square.set_harmony_mode(lab_config(self.cfg).get("labHarmonyMode", "analogous"))
        
        # Wrap vertical lightness slider in a column widget to support height adjustment and hiding
        self.lab_slider_column = QWidget()
        slider_col_layout = QVBoxLayout(self.lab_slider_column)
        slider_col_layout.setContentsMargins(0, 0, 0, 0)
        slider_col_layout.setSpacing(4)
        
        self.lab_slider = LabSlider()
        self.lab_slider.lightnessChanged.connect(self._on_lab_lightness_changed)
        # Feed the shared session: the LAB plane asks it whether anything is
        # being dragged instead of reaching up to this window for the answer.
        self.lab_slider.interactionStarted.connect(
            self.color_session.begin_interaction)
        self.lab_slider.interactionFinished.connect(
            self.color_session.end_interaction)
        self.lab_slider.interactionFinished.connect(self.on_interaction_finished)
        slider_col_layout.addWidget(self.lab_slider)
        
        self.lab_layout.addWidget(self.lab_square, stretch=1)
        self.lab_layout.addWidget(self.lab_slider_column)
        # The bar column owns the whole margin between the plane and the
        # window edge (see _sync_lab_lightness_bar), so no extra spacing.
        self.lab_layout.setSpacing(0)
        
        # Floating mode button parented directly to self.pane_lab
        self.btn_mode_lab = PickerIconButton("△", self.pane_lab, icon_kind="mode:wheel")
        self.btn_mode_lab.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_lab.setToolTip("切换模式 (色轮 / LAB)")
        self.btn_mode_lab.clicked.connect(self.toggle_picker_mode)
        self.btn_mode_lab.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pane_lab.set_mode_button(self.btn_mode_lab)
        
        self.stack.addWidget(self.pane_lab)
        # Parent readout_lab to MainWindow too so wheel and LAB share the exact
        # same baseline Y coordinate with zero vertical jump on mode switch.
        self.readout_lab = self._attach_readout(
            self.pane_lab, host=self, pill_backdrop=True, align_with_buttons=False,
        )

        # Sliders Area
        self.sliders_container = QWidget()
        # Content-sized, never greedy: an expanding column swallows whatever
        # room the window has spare — with every panel torn off it grew to
        # hundreds of pixels of nothing, and the window's minimum height
        # stopped hugging the picker (a band of empty space under the LAB
        # checkerboard).
        self.sliders_container.setSizePolicy(QSizePolicy.Policy.Preferred,
                                             QSizePolicy.Policy.Maximum)
        self.sliders_layout = QVBoxLayout(self.sliders_container)
        self.sliders_layout.setContentsMargins(10, 6, 10, 10)
        self.sliders_layout.setSpacing(8)
        self._stack_sliders_gap = QWidget(self.central)
        self._stack_sliders_gap.setFixedHeight(4)
        self.main_layout.addWidget(self._stack_sliders_gap)

        self.main_layout.addWidget(self.sliders_container)
        # Whatever the picker cannot use (it is square, so it stops growing
        # once width caps it) parks at the bottom instead of being spread
        # around the items — that spreading is what pushed the title bar off
        # the top edge.
        self.main_layout.addStretch(0)

        self.setup_sliders()

        # The slider column is assembled by the panel host from a dock tree:
        # the arrangement is data, and the widgets are mounted into it rather
        # than added by hand. Visibility and order still come from the config
        # (refresh_slider_visibility_and_order drives both).
        self.panel_host = PanelHost(self.panel_provider(), self.sliders_container, persistent_column=True)
        # Wheel pages are dragged out of the picker into this host.
        self.panel_host.set_allow_external_drops(True)
        self.panel_host.set_external_drop_filter(self._can_accept_external_panel)
        self.sliders_layout.addWidget(self.panel_host)
        self.panel_host.mount_changed.connect(self._panel_mount_changed)
        self.panel_host.rearranged.connect(self._panel_rearranged)
        self.panel_host.split_resized.connect(self._on_panel_split_resized)
        self.panel_host.tab_changed.connect(self._on_panel_tab_changed)
        # A grip dragged clear of every host means "give it its own window".
        self.panel_host.float_requested.connect(self.float_panel)
        self.panel_host.menu_requested.connect(self.show_panel_menu)

        # Overlapping swatches box (Floating on MainWindow to avoid clipping)
        self.preview_box = ColorPreviewBox(self)
        self.preview_box.position_mode = primary_config(self).get("previewBoxPosition", "top-left")
        self.preview_box.set_colors(QColor(*self.current_rgb), QColor(255, 255, 255))

        # Sun lock button: locks Lightness/Value + Saturation/Chroma during hue changes
        self.btn_sv_lock = PickerIconButton("", self, icon_kind="lock:sv", circular=True)
        self.btn_sv_lock.setCheckable(True)
        self.btn_sv_lock.setChecked(self.sv_lock.enabled)
        self.btn_sv_lock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sv_lock.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_sv_lock.clicked.connect(self.toggle_sv_lock)
        self.pane_wheel.set_ringless_extra_button(self.btn_sv_lock)
        self._update_sv_lock_button()

        from ui.window.picker_drop import PickerDropController
        self.picker_drop = PickerDropController(self)
        


        # Sync slider state
        init_color = self.color_state.set_from("rgb", self.current_rgb)
        self._project_color(init_color, source="init")

        # Initialize top picker tab bar + LAB pane buttons
        self._init_picker_tab_bar()
        self._init_lab_toggle_buttons()

        # Apply color-space module (wheel mode + slider set from config or default)
        self._apply_module(self._current_module, initializing=True)
        
        self.panel_host.set_non_picker_side_margin(int(4 * self.current_ui_scale / 100))
        # Re-open whatever was torn off last time (after the column exists,
        # so the panels have somewhere to come back to).
        with self.panel_host.batch_update():
            self.restore_floating_panels()
            self.picker_drop.restore_from_config()
            self.refresh_slider_visibility_and_order()
        # Docks mounted before final chrome must use the persisted centre and
        # final margins, not QWidget's unpolished default frame width.
        self.picker_drop._sync_side_window_width(w)
        self._restore_workspace_view()
        self.update_mode_buttons_visibility()
        self.update_no_focus_policies()

        # Apply persisted ringless state after all components and button
        # visibility are known
        self._sync_ringless_mode()
        self._update_lab_avoid()
        has_floating_wheel = bool(getattr(self, "_floating_wheel_pages", None))
        has_floating_lab = (getattr(self, "_floating_lab_page", None) is not None
                            or bool(standalone_lab_pages(self)))
        if self._is_wheel_enabled() or has_floating_wheel:
            self.color_wheel.schedule_slice_prewarm(350)
        if self._is_lab_enabled() or has_floating_lab:
            self._schedule_lab_prerender(100)

    def _attach_readout(
        self,
        pane,
        *,
        host=None,
        pill_backdrop: bool = False,
        align_with_buttons: bool = False,
    ) -> ColorValueReadout:
        readout = ColorValueReadout(host or pane, pill_backdrop=pill_backdrop)
        # Hide unpositioned readout until its pane has valid geometry and is active
        # (page 1 in QStackedWidget stays size 0x0 until first shown).
        readout.hide()
        readout.set_mode(self.cfg.get("colorValueReadoutMode", "rgb"))
        readout.modeChanged.connect(self._on_readout_mode_changed)
        readout.colorInputSubmitted.connect(self._on_readout_color_input)
        pane.set_readout_enabled(self.cfg.get("showColorValueReadout", True))
        pane.set_readout_widget(
            readout,
            pill_backdrop=pill_backdrop,
            align_with_buttons=align_with_buttons,
        )
        return readout

    def keyPressEvent(self, event):  # noqa: N802
        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            from PyQt6.QtWidgets import QAbstractSpinBox, QLineEdit, QPlainTextEdit, QTextEdit

            focus = QApplication.focusWidget()
            if not isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
                key = event.key()
                if key == Qt.Key.Key_Z:
                    if mods & Qt.KeyboardModifier.ShiftModifier:
                        if self.redo_color_edit():
                            event.accept()
                            return
                    elif self.undo_color_edit():
                        event.accept()
                        return
                elif key == Qt.Key.Key_Y and self.redo_color_edit():
                    event.accept()
                    return
        super().keyPressEvent(event)

    def _connect_display_signals(self, app) -> None:
        import weakref
        from PyQt6 import sip
        from PyQt6.QtCore import QObject

        self._display_signal_slots = []
        win_ref = weakref.ref(self)
        app_ref = weakref.ref(app) if app is not None else (lambda: None)
        slots_ref = self._display_signal_slots

        for sig_name in ("screenAdded", "screenRemoved", "primaryScreenChanged"):
            sig = getattr(app, sig_name, None)
            if sig is None:
                continue

            def _make_slot(name: str, signal_obj):
                def _slot(*_args) -> None:
                    win = win_ref()
                    if win is None or sip.isdeleted(win):
                        try:
                            signal_obj.disconnect(_slot)
                        except Exception:
                            pass
                        return
                    try:
                        win._on_display_topology_changed(name)
                    except RuntimeError:
                        pass
                return _slot

            slot = _make_slot(sig_name, sig)
            try:
                sig.connect(slot)
                slots_ref.append((sig, slot))
            except Exception:
                pass

        def _cleanup_slots(_obj=None, pairs=slots_ref) -> None:
            app_obj = app_ref()
            if app_obj is None or (isinstance(app_obj, QObject) and sip.isdeleted(app_obj)):
                pairs.clear()
                return
            for sig, slot in list(pairs):
                try:
                    sig.disconnect(slot)
                except Exception:
                    pass
            pairs.clear()

        if hasattr(self, "destroyed"):
            self.destroyed.connect(_cleanup_slots)

    def _disconnect_display_signals(self) -> None:
        slots = getattr(self, "_display_signal_slots", None)
        if not slots:
            return
        for sig, slot in list(slots):
            try:
                sig.disconnect(slot)
            except Exception:
                pass
        slots.clear()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WinIdChange:
            ensure_notify = getattr(self, "_ensure_os_resume_notifications", None)
            if callable(ensure_notify):
                ensure_notify()

    def nativeEvent(self, eventType, message):
        """Intercept native OS messages for DPI scaling, no-focus clicks, and
        power/session transitions.

        When moving between monitors with different DPI scalings on Windows,
        Windows sends WM_GETDPISCALEDSIZE and WM_DPICHANGED.
        1. WM_GETDPISCALEDSIZE (0x02E4): Windows asks for the exact desired physical
           dimensions before moving across monitors. Returning TRUE with the exact
           scaled physical dimensions ensures Windows allocates the correct size.
        2. WM_DPICHANGED (0x02E0): Windows provides a suggested pixel rect. By adapting
           the suggested rect in-place to exactly match intended logical dimensions
           scaled by the new DPR, Qt seamlessly adapts its backing store and screen
           tracking without modifying the window's logical size.
        3. WM_POWERBROADCAST (0x0218) & WM_WTSSESSION_CHANGE (0x02B1): Windows notifies
           us of hibernation/sleep suspend-resume, Modern Standby display-on, and
           lock-screen unlock so global keyboard/mouse hooks are refreshed cleanly.
        """
        if sys.platform == "win32" and eventType == b"windows_generic_MSG":
            try:
                import ctypes
                import ctypes.wintypes
                from core.win_hotkey_hooks import classify_win32_power_session_message
                msg = ctypes.wintypes.MSG.from_address(int(message))
                power_action = classify_win32_power_session_message(
                    int(msg.message), int(msg.wParam), int(msg.lParam)
                )
                if power_action == "suspend":
                    on_suspend = getattr(self, "_on_system_suspend_or_lock", None)
                    if callable(on_suspend):
                        on_suspend()
                    return False, 0
                if power_action and power_action.startswith("resume:"):
                    on_resume = getattr(self, "_on_system_resume_or_unlock", None)
                    if callable(on_resume):
                        on_resume(power_action.split(":", 1)[1])
                    return False, 0
                if msg.message == 0x007E:  # WM_DISPLAYCHANGE
                    on_disp = getattr(self, "_on_display_topology_changed", None)
                    if callable(on_disp):
                        on_disp("wm_displaychange")
                    return False, 0
                if msg.message in (0x0215, 0x001F):  # WM_CAPTURECHANGED / WM_CANCELMODE
                    reset_fn = getattr(self, "_reset_transient_interactions", None)
                    if callable(reset_fn):
                        reset_fn(reason="capture_cancel")
                    return False, 0
                if msg.message in (0x0104, 0x0106):  # WM_SYSKEYDOWN / WM_SYSCHAR
                    handle_sys_space = getattr(self, "_handle_win_sys_space_message", None)
                    if callable(handle_sys_space) and handle_sys_space(
                        int(msg.message), int(msg.wParam), int(msg.lParam)
                    ):
                        return True, 0
                if msg.message == 0x0021:  # WM_MOUSEACTIVATE
                    no_focus = bool(getattr(self, "cfg", {}).get("noFocusMode", False))
                    if no_focus:
                        # MA_NOACTIVATE (3): Do not activate this window, but
                        # deliver the mouse message to the clicked child widget.
                        # This prevents Windows 10 from firing WM_NCACTIVATE(FALSE)
                        # to the foreground drawing app (e.g. Photoshop), which would
                        # otherwise suspend its WinTab context and lose pressure on the
                        # next stroke.
                        return True, 3
                elif msg.message == 0x0231:  # WM_ENTERSIZEMOVE
                    self._in_native_move = True
                elif msg.message == 0x0232:  # WM_EXITSIZEMOVE
                    self._in_native_move = False
                    self._schedule_settle()
                elif msg.message in (0x02E4, 0x02E0):
                    raw_dpi = msg.wParam & 0xFFFF
                    if raw_dpi >= 48:
                        dpr = raw_dpi / 96.0
                    else:
                        dpr = max(0.5, float(getattr(self, "_last_dpr", None) or 1.0))
                    width, height = self._dpi_logical_size()
                    physical_w = max(1, round(width * dpr))
                    physical_h = max(1, round(height * dpr))
                    if msg.message == 0x02E4:  # WM_GETDPISCALEDSIZE
                        size = ctypes.wintypes.SIZE.from_address(msg.lParam)
                        size.cx, size.cy = physical_w, physical_h
                        return True, 1
                    # WM_DPICHANGED may leave the logical size unchanged,
                    # in which case Qt never delivers a resizeEvent.
                    rect = ctypes.wintypes.RECT.from_address(msg.lParam)
                    rect.right = rect.left + physical_w
                    rect.bottom = rect.top + physical_h
                    self._dpi_transition = True
                    self._schedule_settle()
                    return False, 0
            except Exception:
                pass
        return False, 0
