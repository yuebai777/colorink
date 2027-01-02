"""Window layout, geometry, ringless sync and local view-shortcut input.

Extracted from ``ui.main_window``: content-height policy, resize/move
handling, ringless layout propagation and the local view-switch event paths
(one shortcut, dispatched by the region under the cursor: a panel tab stack
switches page, the picker pane flips wheel ⇄ LAB).
"""

from ui.lazy_views import mounted
import math
import os
import time
import weakref

from PyQt6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QCursor, QInputDevice
from PyQt6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QTextEdit, QWidget

from core import config
from core.foreground import focus_guard
from core.logging_utils import get_logger

_logger = get_logger("layout")
from ui import preview_clearance, window_layout
from ui.hotkey_button import (
    MOUSE_BUTTON_NAME_BY_QT,
    capture_active,
    format_win_alt_space_hotkey,
    parse_key_event,
)
from ui.lab_visualizer import LabSlider
from ui.picker_panes import visible_picker_chrome_height
from ui.ringless_mode import RinglessConfig, RinglessLayout, resolve_ringless_layout
from ui.widgets import GradientSlider, _title_bar_content_offset, _visible_title_bar_height
from ui.window.lab_pages import standalone_lab_drags
from ui.window.picker_elements import (
    docked_wheels,
    lab_config,
    offers_lab_switch,
    primary_config,
    primary_elements,
)
from ui.window.placements import docked_width, undocked_width


def _pen_debug(*parts):
    """Print pen-hover diagnostics to stderr when COLORINK_DEBUG_PEN=1.

    Used to observe what the pen-cursor fix actually receives on real
    hardware (drivers vary wildly between Windows Ink and Wintab).
    """
    if os.environ.get("COLORINK_DEBUG_PEN"):
        print("[pen]", *parts, flush=True)


# Qt cursor shapes → Win32 OCR system-cursor resource IDs (used by
# _force_cursor_shape to make pen-hover cursors switch natively).
_OCR_CURSOR_BY_SHAPE = {
    Qt.CursorShape.ArrowCursor: 32512,          # OCR_NORMAL
    Qt.CursorShape.IBeamCursor: 32513,          # OCR_IBEAM
    Qt.CursorShape.WaitCursor: 32514,           # OCR_WAIT
    Qt.CursorShape.CrossCursor: 32515,          # OCR_CROSS
    Qt.CursorShape.SizeVerCursor: 32645,        # OCR_SIZENS
    Qt.CursorShape.SizeHorCursor: 32644,        # OCR_SIZEWE
    Qt.CursorShape.SizeBDiagCursor: 32643,      # OCR_SIZENESW
    Qt.CursorShape.SizeFDiagCursor: 32642,      # OCR_SIZENWSE
    Qt.CursorShape.SizeAllCursor: 32646,        # OCR_SIZEALL
    Qt.CursorShape.PointingHandCursor: 32649,   # OCR_HAND
    Qt.CursorShape.ForbiddenCursor: 32648,      # OCR_NO
}


def _ringless_control_bar_height(cfg, scale: float) -> int:
    """Return the ringless control bar height from ``ui.ringless_mode``."""
    if not isinstance(cfg, dict) or not cfg.get("hideHueRing", False):
        return 0
    rc = RinglessConfig.from_values(
        True,
        cfg.get("ringlessControlsSide", "right"),
        cfg.get("ringlessControlBarPosition", "top"),
    )
    return resolve_ringless_layout(rc, True, scale).control_bar_height


def _target_picker_height(
    eff_width,
    margins_left,
    margins_right,
    stack_min_height,
    cfg,
    scale: float,
) -> int:
    """Single source of truth for the desired picker stack height.

    Normal mode targets a square matching available width; ringless mode adds
    the control bar height so the SV slice still receives a full square.
    """
    square = window_layout.picker_square_height(
        eff_width, margins_left, margins_right, 0
    )
    cb_h = _ringless_control_bar_height(cfg, scale)
    return max(int(stack_min_height), square + cb_h)


def _stack_intrinsic_min_height(stack, *, include_current_min: bool = False) -> int:
    """Read intrinsic minimum height of *stack* without circular height ratcheting."""
    if stack is None:
        return 0
    result = 0
    msh = getattr(stack, "minimumSizeHint", None)
    if callable(msh):
        try:
            val = msh().height()
            if isinstance(val, (int, float)):
                result = max(result, int(val))
        except (TypeError, ValueError, AttributeError, RuntimeError):
            pass
    if include_current_min:
        mh = getattr(stack, "minimumHeight", None)
        if callable(mh):
            try:
                val = mh()
                if isinstance(val, (int, float)):
                    result = max(result, int(val))
            except (TypeError, ValueError, AttributeError, RuntimeError):
                pass
    return result


def _measured_sliders_height(win) -> tuple[int, bool]:
    """Return ``(sliders_height, sliders_visible)`` matching layout constraints."""
    sc = getattr(win, "sliders_container", None)
    host = getattr(win, "panel_host", None)
    sc_hidden = False
    if sc is not None:
        is_hidden = getattr(sc, "isHidden", None)
        if callable(is_hidden):
            try:
                sc_hidden = bool(is_hidden() is True)
            except RuntimeError:
                sc_hidden = False
    if sc_hidden:
        return 0, False

    hint = 0
    if host is not None:
        col_fn = getattr(host, "column_hint", None)
        if callable(col_fn):
            try:
                raw_col = col_fn()
                if isinstance(raw_col, (int, float)):
                    hint = int(raw_col)
            except (TypeError, ValueError, AttributeError, RuntimeError):
                pass
        if hint <= 0:
            for fn_name in ("sizeHint", "minimumSizeHint"):
                fn = getattr(host, fn_name, None)
                if callable(fn):
                    try:
                        val = fn().height()
                        if isinstance(val, (int, float)):
                            hint = max(hint, int(val))
                    except (TypeError, ValueError, AttributeError, RuntimeError):
                        pass
    elif sc is not None:
        sh = getattr(sc, "sizeHint", None)
        if callable(sh):
            try:
                val = sh().height()
                if isinstance(val, (int, float)):
                    hint = int(val)
            except (TypeError, ValueError, AttributeError, RuntimeError):
                pass

    outer = (
        sc.layout()
        if sc is not None and callable(getattr(sc, "layout", None))
        else None
    )
    if host is not None and outer is not None and hint > 0:
        hm = outer.contentsMargins()
        extra_spacing = outer.spacing() * max(0, outer.count() - 1)
        hint += hm.top() + hm.bottom() + extra_spacing

    if hint > 0 and sc is not None:
        # With a mounted PanelHost, only enforce minimumSizeHint() as a floor so
        # background tab pages never inflate the window while layout minimums stay covered.
        fn_names = (
            ("minimumSizeHint",) if host is not None else ("sizeHint", "minimumSizeHint")
        )
        for fn_name in fn_names:
            fn = getattr(sc, fn_name, None)
            if callable(fn):
                try:
                    val = fn().height()
                    if isinstance(val, (int, float)):
                        hint = max(hint, int(val))
                except (TypeError, ValueError, AttributeError, RuntimeError):
                    pass
    return max(0, int(hint)), True


def _activate_slider_layouts(win) -> None:
    """Invalidate and activate panel/slider layouts so size hints are fresh."""
    containers = getattr(win, "slider_containers", None)
    if isinstance(containers, dict):
        for container in containers.values():
            if container is None:
                continue
            clay = container.layout()
            if clay is not None:
                clay.invalidate()
                clay.activate()
            container.updateGeometry()
    host = getattr(win, "panel_host", None)
    if host is not None:
        hl = host.layout()
        if hl is not None:
            hl.invalidate()
        host.updateGeometry()
        if hl is not None:
            hl.activate()
    pdrop = getattr(win, "picker_drop", None)
    edge_hosts_fn = getattr(pdrop, "edge_hosts", None) if pdrop is not None else None
    if callable(edge_hosts_fn):
        for ehost in edge_hosts_fn():
            if ehost is None or ehost.isHidden():
                continue
            ehl = ehost.layout()
            if ehl is not None:
                ehl.invalidate()
            ehost.updateGeometry()
            if ehl is not None:
                ehl.activate()
    sc = getattr(win, "sliders_container", None)
    if sc is not None:
        sc.updateGeometry()
    sl = getattr(win, "sliders_layout", None)
    if sl is not None:
        sl.invalidate()
        sl.activate()
    central = getattr(win, "central", None)
    if central is not None:
        central.updateGeometry()
    ml = getattr(win, "main_layout", None)
    if ml is not None:
        ml.activate()


def _available_picker_height(
    win,
    *,
    window_height: int | None = None,
    margins=None,
    top_chrome_h: int | None = None,
    extra_bottom: int | None = None,
    band_sp: int | None = None,
    top_sp: int | None = None,
) -> int | None:
    """Upper bound on picker stack height that fits cleanly above sliders.

    Returns ``None`` on simplified unit-test harnesses without a real central layout.
    """
    central = getattr(win, "central", None)
    main_layout = getattr(win, "main_layout", None)
    if central is None or main_layout is None:
        return None
    try:
        raw_h = window_height if window_height is not None else win.height()
    except (TypeError, ValueError, AttributeError, RuntimeError):
        return None
    if not isinstance(raw_h, (int, float)) or int(raw_h) <= 0:
        return None
    total_h = int(raw_h)

    if margins is None:
        margins = main_layout.contentsMargins()

    if top_chrome_h is None:
        pdrop = getattr(win, "picker_drop", None)
        extra_top = pdrop.extra_top_height() if pdrop is not None else 0
        tb = getattr(win, "title_bar", None)
        tb_h = _visible_title_bar_height(tb) if tb is not None else 0
        top_chrome_h = tb_h + visible_picker_chrome_height(win) + extra_top

    if band_sp is None:
        band_fn = getattr(win, "_band_spacing", None)
        band_sp = band_fn() if callable(band_fn) else main_layout.spacing()
    if top_sp is None:
        top_fn = getattr(win, "_top_stack_spacing", None)
        top_sp = top_fn() if callable(top_fn) else band_sp

    top_spacer = getattr(win, "_top_stack_gap", None)
    effective_top_sp = (
        0
        if (top_spacer is not None and top_spacer.isHidden())
        else max(0, int(top_sp))
    )

    sliders_h, sliders_visible = _measured_sliders_height(win)
    bot_spacer = getattr(win, "_stack_sliders_gap", None)
    if not sliders_visible or (bot_spacer is not None and bot_spacer.isHidden()):
        bottom_band_sp = 0
    else:
        bottom_band_sp = max(0, int(band_sp))

    if extra_bottom is None:
        pdrop = getattr(win, "picker_drop", None)
        extra_bottom = (
            pdrop.extra_bottom_height()
            if (pdrop is not None and callable(getattr(pdrop, "extra_bottom_height", None)))
            else 0
        )

    consumed = (
        margins.top() + margins.bottom()
        + int(top_chrome_h)
        + effective_top_sp
        + max(0, int(extra_bottom))
        + bottom_band_sp
        + sliders_h
    )
    return max(0, total_h - consumed)


def _apply_stack_height_bounds(
    win,
    target_height: int,
    ringless: bool,
    *,
    available_height: int | None = None,
    active: bool = True,
) -> tuple[int, int]:
    """Apply picker stack min/max height bounds once without overlap.

    ``stack.minimumHeight`` never exceeds ``available_height`` so the picker yields
    before Qt can push it underneath ``sliders_container``.
    """
    stack = getattr(win, "stack", None)
    if stack is None:
        return (0, 0)
    if not active:
        if stack.minimumHeight() != 0:
            stack.setMinimumHeight(0)
        if stack.maximumHeight() != 0:
            stack.setMaximumHeight(0)
        return (0, 0)

    target = max(0, int(target_height))
    min_h = (
        min(target, max(0, int(available_height)))
        if available_height is not None
        else target
    )
    max_h = 16777215 if ringless else target
    cur_max = stack.maximumHeight()
    if isinstance(cur_max, int) and max_h > cur_max:
        stack.setMaximumHeight(max_h)
    if stack.minimumHeight() != min_h:
        stack.setMinimumHeight(min_h)
    if stack.maximumHeight() != max_h:
        stack.setMaximumHeight(max_h)
    return (min_h, max_h)


def _compute_content_height_state(win):
    """Compute ``(required, visualizer_h, ringless, picker_active, avail_kwargs)``."""
    sync_spacers = getattr(win, "_sync_band_spacers", None)
    if callable(sync_spacers):
        sync_spacers()
    _activate_slider_layouts(win)
    margins = win.main_layout.contentsMargins()
    has_real_cfg = isinstance(getattr(win, "cfg", None), dict)
    cfg = primary_config(win)
    ringless = bool(cfg.get("hideHueRing", False)) if has_real_cfg else False
    scale = cfg.get("uiScale", 100) / 100.0 if has_real_cfg else 1.0

    stack = getattr(win, "stack", None)
    stack_visible = (
        stack is not None
        and callable(getattr(stack, "isVisible", None))
        and bool(stack.isVisible())
    )
    stack_msh = (
        _stack_intrinsic_min_height(
            stack, include_current_min=not has_real_cfg
        )
        if stack_visible
        else 0
    )
    pdrop = getattr(win, "picker_drop", None)
    extra_top = pdrop.extra_top_height() if pdrop is not None else 0
    extra_window_top = (
        pdrop.extra_window_top_height()
        if (pdrop is not None and callable(getattr(pdrop, "extra_window_top_height", None)))
        else 0
    )
    extra_col_top = (
        pdrop.extra_column_top_height()
        if (pdrop is not None and callable(getattr(pdrop, "extra_column_top_height", None)))
        else max(0, extra_top - extra_window_top)
    )
    extra_bottom = (
        pdrop.extra_bottom_height()
        if (pdrop is not None and callable(getattr(pdrop, "extra_bottom_height", None)))
        else 0
    )
    extra_side = pdrop.extra_side_width() if pdrop is not None else 0
    eff_width = max(160, win.width() - extra_side)
    side_h_fn = getattr(pdrop, "side_columns_height", None) if pdrop is not None else None

    if not stack_visible:
        visualizer_h = 0
        # Hidden picker: side/center docks are the only thing in the middle
        # band, so their height must keep the content height from collapsing
        # them to zero.
        has_docks_fn = getattr(pdrop, "has_any_docks", None) if pdrop is not None else None
        if callable(has_docks_fn) and has_docks_fn() and not callable(side_h_fn):
            for _attr in ("left_container", "right_container", "center_container"):
                cont = getattr(pdrop, _attr, None)
                if cont is None:
                    continue
                try:
                    if not cont.isVisible():
                        continue
                    h = int(cont.height())
                    if h <= 0:
                        h = int(cont.sizeHint().height())
                except (RuntimeError, TypeError, ValueError, AttributeError):
                    continue
                visualizer_h = max(visualizer_h, h)
    elif has_real_cfg:
        visualizer_h = _target_picker_height(
            eff_width,
            margins.left(),
            margins.right(),
            stack_msh,
            cfg,
            scale,
        )
    else:
        visualizer_h = win._required_visualizer_height(
            eff_width,
            margins.left(),
            margins.right(),
            stack_msh,
        )

    show_picker = pdrop is None or pdrop.center_shows_picker()
    if pdrop is not None and not show_picker:
        visualizer_h = max(
            visualizer_h,
            pdrop.center_host.column_hint(),
            pdrop.center_container.sizeHint().height(),
        )

    hint, _sliders_visible = _measured_sliders_height(win)
    eff_spacers_fn = getattr(win, "_effective_band_spacers", None)
    if not stack_visible and callable(eff_spacers_fn):
        top_sp, band_sp = eff_spacers_fn(scale)
    else:
        band_fn = getattr(win, "_band_spacing", None)
        band_sp = band_fn() if callable(band_fn) else win.main_layout.spacing()
        top_fn = getattr(win, "_top_stack_spacing", None)
        top_sp = top_fn() if callable(top_fn) else band_sp
    tb_h = _visible_title_bar_height(win.title_bar)
    picker_chrome_h = visible_picker_chrome_height(win)
    top_chrome_h = tb_h + picker_chrome_h + extra_top
    side_h = side_h_fn(picker_visible=stack_visible) if callable(side_h_fn) else 0
    picker_col_h = picker_chrome_h + extra_col_top + visualizer_h + extra_bottom
    middle_h = max(picker_col_h, side_h)
    required = win._required_content_height(
        tb_h + extra_window_top,
        middle_h,
        hint,
        margins.top(),
        margins.bottom(),
        band_sp,
        top_spacing=top_sp,
        min_height=240 if stack_visible else max(44, int(44 * scale)),
    )
    avail_kwargs = {
        "margins": margins,
        "top_chrome_h": top_chrome_h,
        "extra_bottom": extra_bottom,
        "band_sp": band_sp,
        "top_sp": top_sp,
    }
    return required, visualizer_h, ringless, (stack_visible and show_picker), avail_kwargs


_INPUT_EVENTS = frozenset((
    QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseButtonRelease,
    QEvent.Type.MouseMove, QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.KeyPress,
    QEvent.Type.TabletPress, QEvent.Type.TabletRelease, QEvent.Type.TabletMove, QEvent.Type.TabletLeaveProximity,
))
_GEOMETRY_EVENTS = frozenset((QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show,
                              QEvent.Type.Hide, QEvent.Type.LayoutRequest))


class LayoutMixin:

    @staticmethod
    def _resolve_content_height(current_height, required_height,
                                last_auto_height, manual_override):
        required_height = max(1, int(required_height))
        current_height = int(current_height)
        if current_height < required_height:
            return required_height, False
        if (manual_override and last_auto_height is not None
                and abs(required_height - int(last_auto_height)) <= 40):
            return current_height, True
        return required_height, False

    @staticmethod
    def _required_content_height(title_height, stack_min_height, sliders_height,
                                 margins_top, margins_bottom, spacing,
                                 top_spacing=None, min_height: int = 240):
        top = int(spacing) if top_spacing is None else int(top_spacing)
        floor = int(min_height) if min_height is not None else 240
        return max(
            floor,
            int(title_height) + int(stack_min_height) + int(sliders_height)
            + int(margins_top) + int(margins_bottom) + top + int(spacing),
        )

    def _band_spacing(self, scale=None) -> int:
        if scale is None:
            scale = getattr(self, "cfg", {}).get("uiScale", 100) / 100.0
        return int(4 * scale)

    def _top_stack_spacing(self, scale=None) -> int:
        pdrop = getattr(self, "picker_drop", None)
        if pdrop is not None and pdrop.has_any_docks():
            return self._band_spacing(scale)
        tab_bar = getattr(self, "picker_tab_bar", None)
        grip = getattr(self, "wheel_grip_bar", None)
        if (
            tab_bar is not None
            and not tab_bar.isHidden()
            and (grip is None or grip.isHidden())
        ):
            return 0
        return self._band_spacing(scale)

    def _has_any_visible_main_content(self) -> bool:
        """Whether the main window still shows any content of its own."""
        stack = getattr(self, "stack", None)
        if stack is not None:
            try:
                if stack.isHidden() is not True:
                    return True
            except RuntimeError:
                pass

        sliders = getattr(self, "sliders_container", None)
        host = getattr(self, "panel_host", None)
        if sliders is not None and sliders.isHidden() is not True:
            if host is None:
                return True
            try:
                if host.visible_panels():
                    return True
            except (RuntimeError, AttributeError):
                return True

        pdrop = getattr(self, "picker_drop", None)
        if pdrop is not None:
            for container_attr, host_attr in (
                ("window_top_container", "window_top_host"),
                ("top_container", "top_host"),
                ("bottom_container", "bottom_host"),
                ("left_container", "left_host"),
                ("right_container", "right_host"),
                ("center_container", "center_host"),
            ):
                container = getattr(pdrop, container_attr, None)
                dock_host = getattr(pdrop, host_attr, None)
                if container is None or container.isHidden() is True:
                    continue
                if dock_host is None:
                    return True
                try:
                    if dock_host.visible_panels():
                        return True
                except (RuntimeError, AttributeError):
                    return True
        return False

    def _sync_empty_main_window_guard(self) -> None:
        """Never leave an invisible 0x0 ghost window with no content.

        With the picker collapsed and every slider/dock hidden there is no
        clickable content at all. If the title bar is configured hidden the
        user would have no drag handle, no Settings and no Close button, so it
        is forced on until any content returns.
        """
        title_bar = getattr(self, "title_bar", None)
        if title_bar is None:
            return
        cfg = getattr(self, "cfg", None) or {}
        if self._has_any_visible_main_content():
            if getattr(self, "_empty_window_forced_title_bar", False):
                self._empty_window_forced_title_bar = False
                title_bar.setVisible(bool(cfg.get("showTitleBar", True)))
            return
        if not bool(cfg.get("showTitleBar", True)):
            if title_bar.isHidden() is True:
                title_bar.show()
                self._empty_window_forced_title_bar = True

    def _effective_band_spacers(self, scale=None) -> tuple[int, int]:
        """Return ``(top_spacer_h, bot_spacer_h)`` for the current band stack.

        Single source of truth shared by ``_sync_band_spacers`` and
        ``_compute_content_height_state`` so the measured height budget and
        the physical spacer widgets can never drift apart.

        When the picker stack is collapsed, ``_stack_sliders_gap`` drops to 0
        (no stack to separate from sliders), while ``_top_stack_gap`` keeps a
        single band gap whenever content sits directly under the title bar /
        top chrome, a dock is active, or ``sliders_layout`` has 0 top margin
        (e.g. ``slidersTabs=True`` or ``panelTopGap=0``). With the title bar
        hidden and positive symmetric ``sliders_layout`` margins, the outer
        window border already mirrors the bottom edge, so ``top_spacer`` stays
        0 for top/bottom symmetry.
        """
        base = max(0, int(self._band_spacing(scale)))
        stack = getattr(self, "stack", None)
        stack_visible = stack is not None and stack.isHidden() is not True
        sc = getattr(self, "sliders_container", None)
        sliders_visible = sc is None or sc.isHidden() is not True
        if stack_visible:
            top_gap = max(0, int(self._top_stack_spacing(scale)))
            bot_gap = base if sliders_visible else 0
            return top_gap, bot_gap

        pdrop = getattr(self, "picker_drop", None)
        has_docks = bool(
            pdrop is not None
            and callable(getattr(pdrop, "has_any_docks", None))
            and pdrop.has_any_docks()
        )
        if has_docks:
            return max(0, int(self._top_stack_spacing(scale))), 0

        if not sliders_visible:
            return 0, 0

        title_bar = getattr(self, "title_bar", None)
        title_visible = title_bar is not None and title_bar.isHidden() is not True
        ptc = getattr(self, "picker_tab_container", None)
        ptc_visible = ptc is not None and ptc.isHidden() is not True
        sl = getattr(self, "sliders_layout", None)
        sliders_top_margin = sl.contentsMargins().top() if sl is not None else 0
        if getattr(self, "_picker_tab_source", None) == "docked" and ptc_visible:
            return 0, 0
        if title_visible or ptc_visible or sliders_top_margin <= 0:
            return base, 0
        return 0, 0

    def _sync_band_spacers(self, scale=None) -> None:
        top_val, bot_val = self._effective_band_spacers(scale)
        top_spacer = getattr(self, "_top_stack_gap", None)
        bot_spacer = getattr(self, "_stack_sliders_gap", None)
        if top_spacer is not None:
            top_spacer.setFixedHeight(max(0, top_val))
            top_spacer.setVisible(top_val > 0)
        if bot_spacer is not None:
            bot_spacer.setFixedHeight(max(0, bot_val))
            bot_spacer.setVisible(bot_val > 0)

    # Kept as a thin alias: the rule itself lives in ui.window_layout.
    _picker_square_height = staticmethod(window_layout.picker_square_height)

    @staticmethod
    def _required_visualizer_height(window_width, margins_left, margins_right,
                                    stack_min_height=0):
        available_width = max(1, int(window_width) - int(margins_left) - int(margins_right))
        return max(available_width, int(stack_min_height))

    # One debounce for everything that belongs *after* a drag rather than
    # during it. Three separate delays used to be scattered around
    # (500ms wheel prewarm, 80/100ms LAB prewarm, 160ms height policy).
    _SETTLE_DELAY_MS = 160

    def _schedule_settle(self, width_changed: bool = False):
        """Arm the post-drag settle: content height, then full-quality art.

        The picker area is square, so its height follows the window width —
        but the resize path deliberately skips _adjust_content_height (running
        it inline would fight the drag and re-introduce DPI drift). Without
        this the minimum height stayed at the value computed for the *old*
        width: a narrowed window could not be dragged any shorter and kept a
        tall blank band under the wheel.
        """
        if width_changed:
            self._settle_needs_height = True
        timer = getattr(self, "_settle_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._run_settle)
            self._settle_timer = timer
        timer.start(self._SETTLE_DELAY_MS)

    def _dpi_logical_size(self):
        width = getattr(self, "_user_logical_width", None)
        height = (getattr(self, "_user_manual_height", None)
                  if getattr(self, "_manual_height_override", False)
                  else getattr(self, "_last_required_height", None))
        return width or self.width(), height or self.height()

    def _run_settle(self):
        """Land the deferred work once the frame stops moving."""
        if getattr(self, "_in_native_move", False):
            # Windows pumps timers while the pointer rests on a screen
            # boundary. WM_EXITSIZEMOVE re-arms us.
            return
        if getattr(self, "resizing", False):
            # Still dragging: snapping the height now would yank the window
            # out from under the cursor. Re-arm and try again.
            self._schedule_settle()
            return
        if getattr(self, "_dpi_transition", False):
            # Keep the guard through synchronous resize notifications. Never
            # retry a correction rejected by window constraints.
            try:
                screen = self.screen()
                self._last_dpr = screen.devicePixelRatio() if screen else (self._last_dpr or 1.0)
                width, height = self._dpi_logical_size()
                if (self.width(), self.height()) != (width, height):
                    self.resize(width, height)
                self.update_geometries()
            finally:
                self._dpi_transition = False
        if getattr(self, "_settle_needs_height", False):
            self._settle_needs_height = False
            self._run_deferred_content_height()
        # Full-quality art for whichever page is up; the drag itself runs on
        # the cheap low-resolution path.
        wheel = getattr(self, "color_wheel", None)
        square = getattr(self, "lab_square", None)
        on_wheel = getattr(self, "stack", None) is None or self.stack.currentIndex() == 0
        if on_wheel and wheel is not None:
            wheel.schedule_slice_prewarm(0)
        elif square is not None:
            square.schedule_full_prewarm(0)

    # Back-compat alias: the width-driven height pass is now one part of the
    # settle.
    def _schedule_width_driven_height(self):
        self._schedule_settle(width_changed=True)

    def _run_deferred_content_height(self):
        if getattr(self, "resizing", False):
            # Still dragging the frame: snapping the height now would yank the
            # window out from under the cursor. Re-arm the settle timer and let
            # the release do it.
            self._schedule_settle(width_changed=True)
            return
        self._content_height_adjust_pending = False
        if not self.isVisible():
            # 仍处于隐藏状态：不重 arm 定时器（否则 0ms 定时器会无限自旋，
            # 单核 CPU 打满），把调整留到 showEvent 补做。
            self._content_height_adjust_pending = True
            return
        self._adjust_content_height()

    def _ensure_dpi_min_height(self):
        """Expand upward if a DPI ratio change grew chrome or fonts past window height."""
        if getattr(self, "_adjusting_content_height", False) or not self.isVisible():
            return
        try:
            (
                required,
                visualizer_h,
                ringless,
                picker_active,
                avail_kwargs,
            ) = _compute_content_height_state(self)
        except AttributeError:
            return

        self._adjusting_content_height = True
        try:
            if self.minimumHeight() != required:
                self.setMinimumHeight(required)
            self._last_required_height = required
            if self.height() < required:
                cur_avail = _available_picker_height(self, **avail_kwargs)
                _apply_stack_height_bounds(
                    self, visualizer_h, ringless,
                    available_height=cur_avail, active=picker_active,
                )
                self.resize(self.width(), required)
            final_avail = _available_picker_height(self, **avail_kwargs)
            _apply_stack_height_bounds(
                self, visualizer_h, ringless,
                available_height=final_avail, active=picker_active,
            )
        finally:
            self._adjusting_content_height = False

    def _adjust_content_height(self):
        if getattr(self, '_laying_out_panels', False) or getattr(self, "_adjusting_content_height", False):
            return
        if getattr(self, "_in_native_move", False):
            # showEvent's queued first measurement can run inside SC_MOVE.
            # Measure at the final width when WM_EXITSIZEMOVE resumes settle.
            self._settle_needs_height = True
            return
        if not self.isVisible():
            # 隐藏时只记录 pending，绝不启动 0ms 定时器；showEvent 会补一次。
            self._content_height_adjust_pending = True
            return
        self._content_height_adjust_pending = False
        try:
            (
                required,
                visualizer_h,
                ringless,
                picker_active,
                avail_kwargs,
            ) = _compute_content_height_state(self)
        except AttributeError:
            return

        self._adjusting_content_height = True
        try:
            self.setMinimumHeight(required)
            # What the content asks for right now — the yardstick a manually set
            # height is measured against (see mouseReleaseEvent).
            self._last_required_height = required
            # Height policy lives in _resolve_content_height: grow to fit; keep a
            # height the user chose as long as the content still needs the same
            # room; otherwise follow the content back down. Following it down is
            # what makes the window close up again after panels are torn off or
            # hidden — without it the picker sits above a band of nothing that
            # only a manual drag can remove.
            target, manual = self._resolve_content_height(
                self.height(), required, getattr(self, "_last_auto_height", None),
                getattr(self, "_manual_height_override", False))
            self._manual_height_override = manual
            if target != self.height():
                # Bound stack height to min(current, target) first so growing never
                # overlaps sliders for a frame and shrinking is never blocked.
                pre_avail = _available_picker_height(
                    self,
                    window_height=min(int(self.height()), int(target)),
                    **avail_kwargs,
                )
                _apply_stack_height_bounds(
                    self, visualizer_h, ringless,
                    available_height=pre_avail, active=picker_active,
                )
                self.resize(self.width(), target)

            final_avail = _available_picker_height(self, **avail_kwargs)
            _apply_stack_height_bounds(
                self, visualizer_h, ringless,
                available_height=final_avail, active=picker_active,
            )
        finally:
            self._adjusting_content_height = False

    def _sync_ringless_mode(self, wheel_size: int | None = None,
                            title_bar_height: int | None = None) -> None:
        """Parse ringless config and propagate layout to all components.

        The single orchestration entry point: reads ``hideHueRing`` /
        ``ringlessControlsSide``, resolves a ``RinglessLayout`` via
        :func:`resolve_ringless_layout` (using ``stack.currentIndex() == 0``
        for the page gate), and pushes it to ``ColorWheel``,
        ``ColorPreviewBox``, ``WheelPane``, and ``LabPane``.

        On every page the LAB layout reserves a margin equal to
        ``control_bar_height`` on the configured top or bottom edge when
        controls are enabled (ringless active), and zeros it when disabled.
        This gives LAB the same rectangle controls / mode button bar as the
        wheel pane.

        In active ringless mode the stack gets a minimum height of
        ``wheel_size + control_bar_height`` so the slice area stays
        near-square.  Otherwise the explicit ringless minimum is cleared
        (``setMinimumHeight(0)``) and the child hints apply.
        """
        cfg_dict = primary_config(self)
        enabled = cfg_dict.get("hideHueRing", False)
        raw_side = cfg_dict.get("ringlessControlsSide", "right")
        config = RinglessConfig.from_values(
            enabled, raw_side, cfg_dict.get("ringlessControlBarPosition", "top")
        )

        stack = getattr(self, "stack", None)
        views_disabled = (
            not bool(cfg_dict.get("showColorWheel", True))
            and not bool(cfg_dict.get("showLabVisualizer", True))
        )
        # "Collapsed" means the picker was intentionally folded away (the
        # explicit 0/0 bounds from _sync_main_picker_visibility, or both views
        # disabled). A bare hidden child that merely has not been shown yet
        # must keep the normal ringless minimum path.
        stack_hidden = (
            stack is not None
            and stack.isHidden()
            and (stack.maximumHeight() == 0 or views_disabled)
        )
        wheel_page_active = stack is not None and stack.currentIndex() == 0
        swatches_enabled_fn = getattr(self, "_is_picker_swatches_enabled", None)
        if callable(swatches_enabled_fn):
            swatches_enabled = bool(swatches_enabled_fn())
        else:
            swatches_enabled = bool(cfg_dict.get("showPickerSwatches", True))
        elements = primary_elements(self)
        can_switch_mode = offers_lab_switch(cfg_dict, self)
        if wheel_page_active:
            bar_has_controls = bool(
                can_switch_mode
                or elements["showSvLockButton"]
                or elements["showColorValueReadout"]
                or (getattr(self, "btn_module", None) is not None
                    and cfg_dict.get("showModuleSwitchButton", True))
            )
        else:
            bar_has_controls = bool(
                can_switch_mode
                or cfg_dict.get("showLabShapeButton", True)
                or cfg_dict.get("showLabHarmonyButton", True)
                or elements["showColorValueReadout"]
            )
        scale = self.cfg.get("uiScale", 100) / 100.0
        layout = resolve_ringless_layout(
            config,
            wheel_page_active,
            scale,
            swatches_visible=swatches_enabled,
            bar_has_controls=bar_has_controls,
        )

        # ── Push layout to every ringless-aware component ──
        _wheel_panels = getattr(self, "wheel_panels", None)
        separate = set(getattr(self, "_floating_wheel_pages", None) or {})
        separate.update(p.panel_id for p in docked_wheels(self))
        if _wheel_panels:
            disabled_layout = resolve_ringless_layout(
                RinglessConfig(enabled=False, controls_side=config.controls_side),
                wheel_page_active, scale,
            )
            for _key, _wheel_panel in _wheel_panels.items():
                pid = f"wheel.{_key}"
                if pid in separate:
                    _wheel_panel.wheel.set_ringless_layout(disabled_layout)
                else:
                    _wheel_panel.wheel.set_ringless_layout(layout)
        else:
            self.color_wheel.set_ringless_layout(layout)

        docks = getattr(self, "picker_drop", None)
        centre_width = undocked_width(self, self.width())
        _ws = wheel_size if wheel_size is not None else centre_width - int(16 * scale)
        _tbh = title_bar_height if title_bar_height is not None else (
            _title_bar_content_offset(
                self.title_bar, getattr(self, "main_layout", None)
            )
            + visible_picker_chrome_height(self)
            + (docks.extra_top_height() if docks is not None else 0)
        )
        was_ringless_preview = isinstance(
            getattr(self.preview_box, "_ringless_layout", None), RinglessLayout
        )
        if layout.controls_enabled or was_ringless_preview:
            # Ringless geometry takes over preview_box size/position without
            # changing window width/height signature keys, so invalidate the
            # legacy fit cache whenever entering or leaving ringless mode.
            self._preview_fit_signature = None
        self.preview_box.set_ringless_layout(
            layout, centre_width, _tbh,
            stack.height() if stack is not None else 0,
            left_offset=docks.left_side_offset() if layout.controls_enabled and docks else 0,
        )
        swatches_enabled_fn = getattr(self, "_is_picker_swatches_enabled", None)
        if callable(swatches_enabled_fn):
            swatches_enabled = bool(swatches_enabled_fn())
        else:
            swatches_enabled = bool(self.cfg.get("showPickerSwatches", True))
        if stack_hidden or not swatches_enabled:
            self.preview_box.hide()

        self.pane_wheel.set_ringless_layout(layout)
        self.pane_lab.set_ringless_layout(layout)

        control_margin = layout.control_bar_height if layout.controls_enabled else 0
        if layout.control_bar_position == "bottom":
            self.lab_layout.setContentsMargins(0, 0, 0, control_margin)
        else:
            self.lab_layout.setContentsMargins(0, control_margin, 0, 0)

        # ── Stack minimum height ──
        if (not getattr(self, "_skip_ringless_stack_min", False)
                and not stack_hidden and stack is not None):
            if layout.controls_enabled:
                self.stack.setMinimumHeight(max(1, _ws + layout.control_bar_height))
                self.stack.setMaximumHeight(16777215)
            else:
                self.stack.setMinimumHeight(0)

        if was_ringless_preview and not layout.controls_enabled and not stack_hidden:
            place_chrome = getattr(self, "_place_floating_chrome", None)
            if callable(place_chrome):
                place_chrome(scale)

    def _lock_picker_stack_square(self, margins=None, extra_side: int | None = None) -> None:
        """Keep the non-ringless picker stack locked to its bounded square."""
        if primary_config(self).get("hideHueRing", False):
            return
        stack = getattr(self, "stack", None)
        if stack is None or stack.isHidden() is True:
            return
        pdrop = getattr(self, "picker_drop", None)
        if pdrop is not None and not pdrop.center_shows_picker():
            return
        if margins is None:
            margins = self.main_layout.contentsMargins()
        if extra_side is None:
            extra_side = pdrop.extra_side_width() if pdrop is not None else 0
        eff_w = max(160, self.width() - extra_side)
        square = window_layout.picker_square_height(
            eff_w, margins.left(), margins.right(), 0)
        avail = _available_picker_height(self, margins=margins)
        _apply_stack_height_bounds(
            self, square, False, available_height=avail, active=True
        )

    def window_layout(self, scale=None):
        """This window's bands, computed from plain numbers.

        The single place the picker rectangle and the hue-ring circle come
        from. Reading them off the widgets instead is what produced this
        session's geometry bugs: a stacked page that has never been shown
        still reports its construction-time size, and isVisible() lies until
        the window is really up.
        """
        if scale is None:
            scale = self.cfg.get("uiScale", 100) / 100.0
        margins = self.main_layout.contentsMargins()
        # A hidden slider column takes no room: with every panel floated or
        # switched off, its sizeHint() still reports the last mounted column
        # (98px and up), and subtracting that from the picker's available
        # height capped the picker — the colour ring then shrank to a fraction
        # of the window width instead of tracking it.
        container = getattr(self, "sliders_container", None)
        sliders_height = 0
        if container is not None and container.isVisible():
            sliders_height = container.sizeHint().height()
        pdrop = getattr(self, "picker_drop", None)
        extra_top = pdrop.extra_top_height() if pdrop is not None else 0
        extra_bottom = (
            pdrop.extra_bottom_height()
            if (pdrop is not None and callable(getattr(pdrop, "extra_bottom_height", None)))
            else 0
        )
        extra_side = pdrop.extra_side_width() if pdrop is not None else 0
        left_offset = pdrop.left_side_offset() if pdrop is not None else 0
        res = window_layout.resolve_window_layout(
            window_width=max(160, self.width() - extra_side),
            window_height=self.height(),
            margins=(margins.left(), margins.top(),
                     margins.right(), margins.bottom()),
            title_height=(
                _visible_title_bar_height(self.title_bar)
                + visible_picker_chrome_height(self)
                + extra_top
            ),
            sliders_height=sliders_height + extra_bottom,
            spacing=self._band_spacing(scale),
            ui_scale=scale,
            picker_minimum=self.stack.minimumSizeHint().height(),
            top_spacing=self._top_stack_spacing(scale),
        )
        if left_offset > 0:
            from dataclasses import replace as _replace
            res = _replace(
                res,
                picker=res.picker.translated(left_offset, 0),
                picker_circle=window_layout.Circle(
                    res.picker_circle.x + left_offset,
                    res.picker_circle.y,
                    res.picker_circle.radius,
                ),
            )
        return res

    def _picker_circles(self, layout=None):
        """Round picker areas in window coordinates: hue ring + LAB disc.

        Both are needed, not just the bigger one: with the lightness bar
        shown the LAB disc is smaller than the ring BUT sits further up and
        to the left, so it reaches into the top-left corner where the ring
        does not.
        """
        circles = []
        try:
            ring = (layout or self.window_layout()).picker_circle
            if ring.radius > 0:
                circles.append((ring.x, ring.y, ring.radius))
        except (AttributeError, RuntimeError, TypeError, ValueError):
            pass
        # Only while the LAB page is actually up: a stacked page that has
        # never been shown still carries its construction-time geometry, and
        # that phantom circle would shrink the cluster for nothing.
        stack = getattr(self, "stack", None)
        on_lab_page = stack is not None and stack.currentIndex() == 1
        square = getattr(self, "lab_square", None)
        if (on_lab_page and square is not None
                and getattr(square, "shape", "") == "disc"):
            try:
                if square.width() > 0:
                    dcx, dcy, radius = square._disc_metrics()
                    origin = square.mapTo(self, square.rect().topLeft())
                    circles.append((origin.x() + dcx, origin.y() + dcy, radius))
            except (AttributeError, RuntimeError, TypeError, ValueError):
                pass
        return circles

    # Floor for the trim applied when a corner is too shallow to swallow the
    # cluster's nominal, wheel-proportional size. Deep enough to still clear
    # the disc in a very narrow window, where the picker circle eats most of
    # the corner.
    _PREVIEW_FIT_MIN = preview_clearance.PREVIEW_FIT_MIN

    def _place_preview_box(self, layout, title_offset, window_h, sliders_h):
        """Size and position the floating fg/bg + transparent cluster.

        Both are bound to the hue ring: the cluster scales with the wheel and
        is then slid along its own corner until the swatches and the capsule
        clear the ring. A narrow window leaves a corner too shallow to
        swallow the nominal size — the whole cluster is then trimmed a few
        percent (still one deterministic function of the wheel geometry)
        instead of being left grazing the arc, which is what it used to do in
        both corners.
        """
        preview = getattr(self, "preview_box", None)
        if preview is None:
            return
        if primary_config(self).get("hideHueRing", False):
            self._preview_fit_signature = None
            wheel_size = int(round(layout.picker_size))
            self._sync_ringless_mode(wheel_size=wheel_size, title_bar_height=title_offset)
            return
        # Size and cage both come from the layout, so the cluster tracks the
        # ring the window is actually drawing rather than an approximation
        # recomputed per call site.
        wheel_size = int(round(layout.picker_size))
        # Remembered so a page/shape switch can re-fit without a full
        # geometry pass (those deliberately skip apply_theme).
        self._preview_metrics = (layout, title_offset, window_h, sliders_h)
        circles = self._picker_circles(layout)
        bounds = layout.picker_bounds
        # Everything the fit depends on. A drag calls this twice per event
        # (theme pass + geometry pass) and the settled state repeats forever;
        # re-running the probe loop each time only produces identical moves.
        signature = (wheel_size, title_offset, window_h, sliders_h,
                     self.active_slot, preview.position_mode, bounds,
                     tuple(round(v, 2) for c in circles for v in c))
        if (not isinstance(getattr(preview, "_ringless_layout", None), RinglessLayout)
                and signature == getattr(self, "_preview_fit_signature", None)):
            return
        self._preview_fit_signature = signature
        pdrop = getattr(self, "picker_drop", None)
        left_offset = pdrop.left_side_offset() if pdrop is not None else 0
        preview_clearance.fit_preview_cluster(
            preview,
            picker_size=layout.picker_size,
            title_offset=title_offset,
            window_h=window_h,
            sliders_h=sliders_h,
            active_slot=self.active_slot,
            circles=circles,
            bounds=bounds,
            left_offset=left_offset,
            min_factor=self._PREVIEW_FIT_MIN,
        )
        self._clamp_preview_box(preview)
        self._place_sv_lock_button(layout=layout, circles=circles, bounds=bounds)

    def _picker_bottom_floor_y(self) -> int | None:
        """Top Y (in window coords) of the highest visible dock below the picker."""
        floors = []
        pdrop = getattr(self, "picker_drop", None)
        if pdrop is not None:
            bot = getattr(pdrop, "bottom_container", None)
            if bot is not None and bot.height() > 0 and bot.isVisible():
                y = bot.mapTo(self, QPoint(0, 0)).y()
                if y > 0:
                    floors.append(y)
        container = getattr(self, "sliders_container", None)
        if container is not None and container.height() > 0 and container.isVisible():
            y = container.mapTo(self, QPoint(0, 0)).y()
            if y > 0:
                floors.append(y)
        return min(floors) if floors else None

    def _clamp_preview_box(self, preview) -> None:
        """Keep the swatch cluster out of the sliders / bottom-dock area / tab strip.

        sliders_h passed into the fit comes from a sizeHint that can lag a
        grip-toggle re-mount (measured 182 vs the real 192), and this method
        is also called again from update_geometries after the themed pass —
        clamp on the container's real geometry whenever it exists.

        A *hidden* container has no place on screen: with every panel floated
        its geometry reads (0,0,…) and mapTo() then says the sliders start at
        the very top of the window, which yanked the cluster up into the title
        bar (the transparent tile painted over the title text). Only a
        container the user can see is a floor to clamp against.
        """
        if primary_config(self).get("hideHueRing", False):
            return
        floor_y = self._picker_bottom_floor_y()
        if floor_y is None:
            return
        scale = self.cfg.get("uiScale", 100) / 100.0
        clearance = max(4, int(6 * scale))
        if preview.y() + preview.height() > floor_y - clearance:
            preview.move(preview.x(),
                         max(0, floor_y - preview.height() - clearance))

    def _place_sv_lock_button(self, layout=None, circles=None, bounds=None) -> None:
        """Place the SV-lock sun button beside the preview transparent capsule in legacy mode."""
        btn = getattr(self, "btn_sv_lock", None)
        preview = getattr(self, "preview_box", None)
        if btn is None or preview is None:
            return
        cfg = primary_config(self)
        if cfg.get("hideHueRing", False) or btn.isHidden():
            return
        scale = float(cfg.get("uiScale", 100)) / 100.0
        if layout is None:
            metrics = getattr(self, "_preview_metrics", None)
            if metrics is not None:
                layout = metrics[0]
            else:
                try:
                    layout = self.window_layout(scale)
                except Exception:
                    layout = None
        if circles is None:
            circles = self._picker_circles(layout) if layout is not None else []
        if bounds is None and layout is not None:
            bounds = layout.picker_bounds
        max_bottom = None
        floor_y = self._picker_bottom_floor_y()
        if floor_y is not None:
            max_bottom = floor_y - max(4, int(6 * scale))
        preview_clearance.place_sv_lock_beside_preview(
            btn,
            preview,
            scale=scale,
            bounds=bounds,
            circles=circles or (),
            max_bottom=max_bottom,
        )
        btn.raise_()

    def _preview_trim_factor(self, preview, circles, bounds):
        """How much smaller the cluster must be to clear the picker circles.

        Everything in the cluster scales from its corner anchor, so an
        obstacle sitting *depth* away from that corner loses depth * (1 - f)
        of reach when the cluster is scaled by f. Solving that against the
        shortfall gives the factor directly — no search, and the result
        moves continuously with the window size.
        """
        return preview_clearance.preview_trim_factor(
            preview, circles, bounds, min_factor=self._PREVIEW_FIT_MIN,
        )

    @staticmethod
    def _anchor_preview_to_circle(preview, circle, bounds):
        """Pin the cluster's vertical edge to the wheel's own circle.

        resize_and_position anchors it to the picker area instead, so a
        window taller than its square picker dragged the cluster down with
        the bottom edge while the wheel stayed put. Riding the circle keeps
        the pair locked together at any window height — the same contract its
        size already follows.
        """
        preview_clearance.anchor_preview_to_circle(preview, circle, bounds)

    def _refit_preview_box(self):
        """Re-fit the swatch cluster after a page or LAB-shape switch.

        Those paths skip the full geometry pass on purpose, but the circle
        the cluster has to clear just changed (ring ⇄ disc), so the fit has
        to be redone with the metrics the last pass computed.
        """
        if primary_config(self).get("hideHueRing", False):
            self._sync_ringless_mode()
            preview = getattr(self, "preview_box", None)
            if preview is not None:
                preview.raise_()
            return
        metrics = getattr(self, "_preview_metrics", None)
        if metrics is None:
            return
        self._place_preview_box(*metrics)
        preview = getattr(self, "preview_box", None)
        if preview is not None:
            preview.raise_()
        self._sync_readout_clearance()

    def _sync_readout_clearance(self):
        """Tell wheel/LAB panes how much corner space bottom-left swatches,
        the vertical LAB column, and the post-stack gap provide."""
        preview = getattr(self, "preview_box", None)
        stack = getattr(self, "stack", None)
        cfg = primary_config(self)
        scale = float(cfg.get("uiScale", 100)) / 100.0
        gap = max(4, int(round(6 * scale)))
        left_clear = 0
        if (preview is not None and preview.isVisible()
                and getattr(preview, "position_mode", "top-left") == "bottom-left"
                and stack is not None):
            stack_left = stack.mapTo(self, QPoint(0, 0)).x()
            right_edge = preview.x() + preview.width()
            btn_sv_lock = getattr(self, "btn_sv_lock", None)
            if (btn_sv_lock is not None and btn_sv_lock.isVisible()
                    and not cfg.get("hideHueRing", False)):
                right_edge = max(right_edge, btn_sv_lock.x() + btn_sv_lock.width())
            left_clear = max(0, right_edge - stack_left + gap)
        lab_col = getattr(self, "lab_slider_column", None)
        lab_inset = (
            (lab_col.width() + gap)
            if (lab_col is not None and lab_col.isVisible())
            else 0
        )
        # Keep readout inside the picker box (overhang_y=0) so primary wheel/LAB
        # panes and docked/floating picker pages share the exact same Y coordinate.
        overhang_y = 0

        show_ro = primary_elements(self)["showColorValueReadout"]
        pdrop = getattr(self, "picker_drop", None)
        center_ok = pdrop is None or pdrop.center_shows_picker()
        stack_hidden = stack.isHidden() if stack is not None else False
        idx = stack.currentIndex() if stack is not None else 0

        if hasattr(self, "pane_wheel"):
            self.pane_wheel.set_readout_enabled(
                show_ro and center_ok and not stack_hidden and idx == 0
            )
            self.pane_wheel.set_readout_clearance(
                left_clear=left_clear, right_inset=0, overhang_y=overhang_y,
            )
        if hasattr(self, "pane_lab"):
            self.pane_lab.set_readout_enabled(
                show_ro and center_ok and not stack_hidden and idx == 1
            )
            self.pane_lab.set_readout_clearance(
                left_clear=left_clear, right_inset=lab_inset, overhang_y=overhang_y,
            )
        sb = mounted(self, 'settings_sidebar')
        if sb is not None and sb.isVisible():
            sb.raise_()

    def _update_lab_avoid(self):
        """Tell LabSquare how much of its top/bottom is covered by the floating
        preview box and bottom-right mode buttons, so the ab plane renders
        cleanly between them instead of being hidden underneath.

        In ringless mode the top/bottom control bar reserves space via the LAB
        layout margin, so legacy avoidance is skipped.
        """
        if not hasattr(self, 'lab_square') or not hasattr(self, 'preview_box'):
            return
        pb = self.preview_box
        ls = self.lab_square

        def _apply_avoid(top_px: int, bottom_px: int) -> None:
            if callable(getattr(ls, "set_avoid_top", None)):
                ls.set_avoid_top(top_px)
            ls.avoid_top = top_px
            if callable(getattr(ls, "set_avoid_bottom", None)):
                ls.set_avoid_bottom(bottom_px)
            ls.avoid_bottom = bottom_px

        # ── Ringless mode: layout margin owns the top/bottom spacing ──
        if primary_config(self).get("hideHueRing", False):
            _apply_avoid(0, 0)
            return

        scale = self.cfg.get("uiScale", 100) / 100.0
        pad = max(2, int(round(4 * scale)))

        # Reserve bottom clearance when any of the floating LAB buttons
        # (harmony / shape / mode toggle) are shown at the bottom-right.
        lab = lab_config(self.cfg)
        has_lab_buttons = offers_lab_switch(lab, self) or any(
            bool(lab.get(k, True))
            for k in ("showLabShapeButton", "showLabHarmonyButton")
        )
        new_avoid_bottom = 0
        if has_lab_buttons:
            pane_lab = getattr(self, "pane_lab", None)
            btn_size = int(getattr(pane_lab, "_btn_size", 0) or round(28 * scale))
            btn_margin = int(getattr(pane_lab, "_btn_margin", 0) or round(6 * scale))
            new_avoid_bottom = btn_size + btn_margin + pad

        if pb.position_mode != "top-left" or pb.isHidden():
            # Keep a small top breathing margin when the plane is pushed up by
            # bottom button avoidance so it doesn't touch the top edge.
            top_pad = int(round(6 * scale)) if new_avoid_bottom > 0 else 0
            _apply_avoid(top_pad, new_avoid_bottom)
            return
        # Both rectangles come from the layout, not from mapFromGlobal on the
        # two widgets: the LAB page keeps its construction-time geometry until
        # it is first shown, so mapping through it produced a bogus offset
        # whenever the wheel page was in front.
        try:
            picker = self.window_layout(scale).picker
            box = pb.geometry()
        except (AttributeError, RuntimeError, TypeError, ValueError):
            _apply_avoid(0, new_avoid_bottom)
            return
        # Only avoid while the cluster actually overlaps the plane's column.
        lab_margins = self.lab_layout.contentsMargins()
        plane_top = picker.y + lab_margins.top()
        if box.right() <= picker.x or box.x() >= picker.right:
            _apply_avoid(0, new_avoid_bottom)
            return
        new_avoid_top = max(0, int(box.bottom() - plane_top + pad))
        _apply_avoid(new_avoid_top, new_avoid_bottom)

    def event(self, event):
        if event.type() == QEvent.Type.WinIdChange:
            if self.windowHandle() is not None and self.effectiveWinId() is not None:
                apply_styles = getattr(self, "_apply_win32_window_styles", None)
                if callable(apply_styles):
                    apply_styles()
        return super().event(event)

    def showEvent(self, event):
        """Catch up hidden edits before painting and schedule deferred layout."""
        super().showEvent(event)
        if getattr(self, "_picker_refresh_pending", False):
            self._picker_refresh_pending = False
            self._restore_picker_colors()
        # Re-apply WS_EX_NOACTIVATE / WS_EX_APPWINDOW now that the native
        # window exists. This covers startup/hotkey-show paths where
        # update_window_flags() ran before winId()/show() created the handle.
        apply_styles = getattr(self, "_apply_win32_window_styles", None)
        if callable(apply_styles):
            apply_styles()
        else:
            apply_noactivate = getattr(self, "_apply_ws_ex_noactivate", None)
            if callable(apply_noactivate):
                cfg = getattr(self, "cfg", {})
                # Keep no-focus regardless of settings visibility: settings live in
                # their own window, and dropping NOACTIVATE here would let this
                # window steal Photoshop's foreground (Wintab context reopen →
                # first-stroke pressure loss).
                apply_noactivate(bool(cfg.get("noFocusMode", False)))
        self._content_height_adjust_pending = False
        from PyQt6.QtCore import QTimer as _QTimer
        _QTimer.singleShot(0, self._adjust_content_height)

    def resizeEvent(self, event):
        """Never resize the top-level window recursively during a DPI switch."""
        screen = self.screen()
        dpr = screen.devicePixelRatio() if screen else (self._last_dpr or 1.0)
        if self._last_dpr is not None and abs(dpr - self._last_dpr) > 0.01:
            self._dpi_transition = True
        self._last_dpr = dpr

        super().resizeEvent(event)
        if getattr(self, "_dpi_transition", False) and not getattr(self, "resizing", False):
            # A transient width would also feed the square picker's minimum
            # height back into the native move loop through apply_layout.
            self._schedule_settle()
            return

        self.update_geometries()
        old = event.oldSize()
        self._schedule_settle(width_changed=old.isValid() and event.size().width() != old.width())

    def moveEvent(self, event):
        """Block window movement when lockWindowPosition is enabled."""
        if self.cfg.get("lockWindowPosition", False):
            event.ignore()
            return
        super().moveEvent(event)

    def update_geometries(self):
        # Dimensions
        w = self.width()
        h = self.height()
        dynamic_scale = self.cfg.get("uiScale", 100) / 100.0
        
        # Geometry only: the chrome (every stylesheet in the window) does not
        # depend on the window size, and rebuilding it per resize event is
        # what used to make the drag stutter.
        self.apply_layout(dynamic_scale)
        
        pdrop = getattr(self, "picker_drop", None)
        extra_top = pdrop.extra_top_height() if pdrop is not None else 0
        extra_bottom = (
            pdrop.extra_bottom_height()
            if (pdrop is not None and callable(getattr(pdrop, "extra_bottom_height", None)))
            else 0
        )
        extra_side = pdrop.extra_side_width() if pdrop is not None else 0
        picker_tab_h = visible_picker_chrome_height(self) + extra_top
        title_offset = _title_bar_content_offset(self.title_bar, self.main_layout) + picker_tab_h
        sliders_h = (
            (self.sliders_container.sizeHint().height() if self.sliders_container.isVisible() else 0)
            + extra_bottom
        )
        margins = self.main_layout.contentsMargins()
        
        # Calculate visualizer wheel size from the width, but never taller
        # than the visualizer pane: a short/wide window (manual resize)
        # shrinks the wheel instead of clipping its lower arc.  Mirrors the
        # clamp in ColorWheel.get_wheel_geometry().
        # One layout for the whole pass — every band below reads it instead
        # of measuring widgets (ui.window_layout).
        layout = self.window_layout(dynamic_scale)
        # The picker is square, and the content-height policy sizes the window
        # so it can be. That policy is debounced, though, so mid-drag the pane
        # would take every spare pixel of height and go tall-and-narrow: the
        # wheel stops tracking the width, and the corner the swatches live in
        # collapses. Capping it keeps the picker square the whole way through
        # and parks the surplus below, where the settle removes it.
        cfg = primary_config(self)
        ringless_enabled = bool(cfg.get("hideHueRing", False)) if isinstance(cfg, dict) else False
        eff_w = max(160, w - extra_side)
        stack_obj = getattr(self, "stack", None)
        show_picker = (
            (pdrop is None or pdrop.center_shows_picker())
            and stack_obj is not None
            and stack_obj.isHidden() is not True
        )
        stack_msh = _stack_intrinsic_min_height(stack_obj) if show_picker else 0
        target_picker_h = (
            _target_picker_height(
                eff_w, margins.left(), margins.right(), stack_msh, cfg, dynamic_scale
            )
            if show_picker
            else 0
        )
        tb = getattr(self, "title_bar", None)
        tb_h = _visible_title_bar_height(tb) if tb is not None else 0
        avail_picker_h = _available_picker_height(
            self,
            margins=margins,
            top_chrome_h=tb_h + picker_tab_h,
            extra_bottom=extra_bottom,
        )
        _apply_stack_height_bounds(
            self,
            target_picker_h,
            ringless_enabled,
            available_height=avail_picker_h,
            active=show_picker,
        )
        wheel_size = int(round(layout.picker_size))
        if not ringless_enabled:
            # ── Step 1: legacy preview sizing ALWAYS runs first ──
            # This restores legacy circle sizing/position when ringless is disabled,
            # and provides a baseline that ringless may override below.
            self._place_preview_box(layout, title_offset, h, sliders_h)
            if pdrop is None or pdrop.center_shows_picker():
                self.preview_box.raise_()
            else:
                self.preview_box.hide()

        # ── Step 2: push DPI-scaled button metrics down; panes do the rest ──
        btn_size = int(28 * dynamic_scale)
        btn_margin = int(6 * dynamic_scale)
        if hasattr(self, 'pane_wheel'):
            self.pane_wheel.set_mode_button_metrics(btn_size, btn_margin)
        if hasattr(self, 'pane_lab'):
            self.pane_lab.set_mode_button_metrics(btn_size, btn_margin)

        # ── Step 3: ringless layout sync ──
        # On wheel page: applies rectangle sizing over the legacy baseline.
        # On LAB page: same rectangle controls + top bar, with layout margin.
        # Do NOT call _adjust_content_height() from resize-driven sync, and keep
        # the bounded stack height applied above intact.
        prev_skip = getattr(self, "_skip_ringless_stack_min", False)
        self._skip_ringless_stack_min = True
        try:
            self._sync_ringless_mode(wheel_size=wheel_size, title_bar_height=title_offset)
        finally:
            self._skip_ringless_stack_min = prev_skip
        lock_fn = getattr(self, "_lock_picker_stack_square", None)
        if callable(lock_fn):
            lock_fn(margins=margins, extra_side=extra_side)
        self._sync_readout_clearance()

        # ── Step 4: LAB avoidance observes FINAL preview geometry ──
        # Must run AFTER ringless sync so it sees the page-appropriate
        # (ringless rectangles or restored legacy circles) size/position.
        # In ringless mode the guard inside _update_lab_avoid skips legacy
        # avoidance because the LAB layout margin owns the top spacing.
        self._update_lab_avoid()
        # SettingsWindow is an independent top-level window positioned on open
        # (show_near_main_window); never yank it during MainWindow resizes or
        # clicking settings that grow/shrink MainWindow would dodge the cursor.

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if self.cfg.get("lockWindowSize", False):
                event.accept()
                return
            delta = event.angleDelta().y()
            factor = 1.1 if delta > 0 else 0.9
            new_w = int(undocked_width(self, self.width()) * factor)
            new_h = int(self.height() * factor)
            new_w = docked_width(self, max(180, min(1200, new_w)))
            new_h = max(240, min(1600, new_h))
            self._user_logical_width = new_w
            self._user_manual_height = new_h
            self.resize(new_w, new_h)
            if (getattr(self, "_main_workspace_open", False)
                    and getattr(self, "workspace_editor", None) is not None):
                self.workspace_editor.changed()
            event.accept()
        else:
            super().wheelEvent(event)

    def enterEvent(self, event):
        super().enterEvent(event)
        self._recover_lost_release()

    def _recover_lost_release(self):
        try:
            import win32api
            import win32con
            is_down = win32api.GetKeyState(win32con.VK_LBUTTON) < 0
        except Exception:
            is_down = True
            
        if not is_down:
            if getattr(self, "resizing", False):
                self.resizing = False
                self.resize_dir = None
                self.resize_start_pos = None
                self.resize_start_geometry = None
                self.unsetCursor()
            floating_fn = getattr(self, "floating_windows", None)
            if callable(floating_fn):
                for win in set((floating_fn() or {}).values()):
                    cancel_fn = getattr(win, "cancel_transient_interaction", None)
                    if callable(cancel_fn):
                        try:
                            cancel_fn()
                        except Exception:
                            pass
            # Tablet drags can cross a window boundary without ever setting
            # VK_LBUTTON. Only the tablet's release can settle that slider.
            pen_ref = getattr(self, "_slider_pen_down", None)
            pen_slider = pen_ref() if pen_ref is not None else None
            if hasattr(self, 'slider_widgets'):
                for chan, (slider, _) in self.slider_widgets.items():
                    if slider is not pen_slider and slider.isSliderDown():
                        slider.setSliderDown(False)
            
            # Every control already commits through its release signal. A
            # second explicit commit duplicates history and host writes.
            panels = (getattr(self, "wheel_panels", None) or {}).values()
            controls = (
                getattr(self, "color_wheel", None),
                *(getattr(panel, "wheel", None) for panel in panels),
                getattr(self, "lab_square", None),
                getattr(self, "lab_slider", None),
                *standalone_lab_drags(self),
            )
            for control in controls:
                try:
                    if control is not pen_slider and getattr(control, "dragging", False):
                        control.mouseReleaseEvent(None)
                except RuntimeError:  # An earlier release can retire a page.
                    continue

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.cfg.get("lockWindowSize", False):
            pos = event.position()
            direction = self.get_resize_direction(pos)
            if direction:
                self.resizing = True
                self.resize_dir = direction
                self.resize_start_pos = event.globalPosition().toPoint()
                self.resize_start_geometry = self.geometry()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if getattr(self, "resizing", False):
            start_pos = self.resize_start_pos
            geom = self.resize_start_geometry
            if start_pos is None or geom is None:
                return
            delta = event.globalPosition().toPoint() - start_pos
            new_geom = QRect(geom)

            min_w = 200
            min_h = 300

            resize_dir = self.resize_dir
            if resize_dir is None:
                return

            if "right" in resize_dir:
                new_w = max(min_w, geom.width() + delta.x())
                new_geom.setWidth(new_w)
            elif "left" in resize_dir:
                new_w = max(min_w, geom.width() - delta.x())
                new_geom.setLeft(geom.right() - new_w)

            if "bottom" in resize_dir:
                new_h = max(min_h, geom.height() + delta.y())
                new_geom.setHeight(new_h)
            elif "right" in resize_dir or "left" in resize_dir:
                # The square tracks one column's change, even with several wheels.
                docks = getattr(self, "picker_drop", None)
                if docks is None:
                    delta_w = new_geom.width() - geom.width()
                else:
                    delta_w = (docks.centre_width_for_window(new_geom.width())
                               - docks.centre_width_for_window(geom.width()))
                new_h = max(min_h, geom.height() + delta_w)
                new_geom.setHeight(new_h)

            if self.pos() != new_geom.topLeft():
                self.move(new_geom.topLeft())
            if self.size() != new_geom.size():
                self.resize(new_geom.size())
            else:
                self.setGeometry(new_geom)

            event.accept()
            return
        self._sync_resize_cursor(event.globalPosition().toPoint())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        resize_dir = getattr(self, "resize_dir", None)
        was_resizing = self.resizing
        self.resizing = False
        self.resize_dir = None
        self.unsetCursor()
        # Only save window geometry on actual manual resize, not on every mouse-up
        # (prevents saving DPI-corrupted sizes from cross-screen drags)
        if was_resizing:
            # Persist a whole number of equal columns. Resolve the one-pixel
            # remainder here, never by recursively resizing during a drag.
            centre = undocked_width(self, self.width())
            width = docked_width(self, centre)
            if width != self.width():
                self.resize(width, self.height())
            cfg = config.load_window_config()
            cfg["width"] = centre
            cfg["height"] = self.height()
            config.save_window_config(cfg)
            self._user_logical_width = self.width()
            if resize_dir and "bottom" in resize_dir:
                self._manual_height_override = True
                self._user_manual_height = self.height()
                self._last_auto_height = getattr(self, "_last_required_height",
                                                 self.height())
            else:
                self._manual_height_override = False
                self._user_manual_height = None
            if (getattr(self, "_main_workspace_open", False)
                    and getattr(self, "workspace_editor", None) is not None):
                self.workspace_editor.changed()
        
        super().mouseReleaseEvent(event)

    def _own_top_window(self):
        """Top-level QWidget for this window (safe even on non-QWidget test stubs)."""
        fn = getattr(self, "window", None)
        if callable(fn):
            return fn()
        stack = getattr(self, "stack", None)
        return stack.window() if stack is not None else None

    def _is_lab_toggle_zone(self, global_pos: QPoint | None = None) -> bool:
        """True when *global_pos* is inside the main window's visible picker pane."""
        try:
            if global_pos is None:
                global_pos = QCursor.pos()
            own_win = self._own_top_window()
            under = QApplication.widgetAt(global_pos)
            if under is not None and own_win is not None and under.window() is not own_win:
                return False
            if self.stack.currentIndex() == 0:
                pane = getattr(self, "pane_wheel", None)
                target = pane if (pane is not None and pane.isVisible()) else self.color_wheel
                if target.isVisible():
                    return target.rect().contains(target.mapFromGlobal(global_pos))
            if self.stack.currentIndex() == 1 and self.pane_lab.isVisible():
                pos = self.pane_lab.mapFromGlobal(global_pos)
                return self.pane_lab.rect().contains(pos)
        except Exception:
            pass
        return False

    def _tab_toggle_hosts(self) -> list:
        """Main column, side docks and distinct floating hosts; center uses its outer bar."""
        hosts = []
        main_host = getattr(self, "panel_host", None)
        if main_host is not None:
            hosts.append(main_host)
        docks = getattr(self, "picker_drop", None)
        if docks is not None:
            hosts.extend(docks.side_tab_hosts())
        windows_of = getattr(self, "floating_windows", None)
        windows = windows_of() if callable(windows_of) else {}
        seen = {id(host) for host in hosts}
        for window in (windows or {}).values():
            host = getattr(window, "panel_host", None)
            if host is None or id(host) in seen:
                continue
            seen.add(id(host))
            hosts.append(host)
        return hosts

    def _picker_tab_target(self, global_pos: QPoint):
        """The picker tab bar when *global_pos* hovers its tabs or picker body.

        Covers both the top tab strip (``picker_tab_bar``) and the docked
        wheel/LAB picker pane beneath it whenever the bar has at least two
        tabs (e.g. HSV/HLS/... on wheel view or LAB/OKLab on LAB view). That
        gives wheel/LAB tabs the exact same hover ergonomics as slider tabs.
        """
        bar = getattr(self, "picker_tab_bar", None)
        stack = getattr(self, "stack", None)
        if bar is None or stack is None:
            return None
        try:
            if not bar.isVisible() or bar.count() < 2:
                return None
            own_win = self._own_top_window()
            under = QApplication.widgetAt(global_pos)
            if under is not None and own_win is not None and under.window() is not own_win:
                return None
            for w in (bar, getattr(self, "wheel_grip_bar", None), stack):
                if (w is not None and w.isVisible()
                        and w.rect().contains(w.mapFromGlobal(global_pos))):
                    return bar
        except (RuntimeError, TypeError):
            return None
        return None

    def _tab_toggle_target(self, global_pos: QPoint | None = None):
        """The (host, tabs) pair under the cursor, or None.

        Unifies wheel/LAB picker tabs and slider tab stacks (both docked and
        in floating windows). Always prefers whichever window actually owns the
        point under the cursor.
        """
        try:
            if global_pos is None:
                global_pos = QCursor.pos()
            picker_bar = self._picker_tab_target(global_pos)
            if picker_bar is not None:
                return self, picker_bar
            under = QApplication.widgetAt(global_pos)
            top = under.window() if under is not None else None
            docks = getattr(self, "picker_drop", None)
            if docks is not None and (top is None or top is self._own_top_window()):
                center = docks.center_tab_at(global_pos)
                if center is not None:
                    return docks, center
            hosts = self._tab_toggle_hosts()
            hosts.sort(key=lambda host: 0 if host.window() is top else 1)
            for host in hosts:
                tabs = host.tab_widget_at(global_pos)
                if tabs is not None:
                    return host, tabs
        except Exception:
            pass
        return None

    def _is_tab_shortcut_zone(self, global_pos: QPoint | None = None) -> bool:
        """True when *global_pos* is over any switchable tab stack (wheel or sliders)."""
        return self._tab_toggle_target(global_pos) is not None

    def _is_lab_view_shortcut_zone(self, global_pos: QPoint | None = None) -> bool:
        """True when *global_pos* is over a wheel/LAB picker view that supports LAB toggle."""
        face_at = getattr(self, 'workspace_face_at', None)
        if callable(face_at) and face_at(global_pos) is not None:
            return True
        return self._is_lab_toggle_zone(global_pos)

    def _run_tab_shortcut(self, global_pos: QPoint | None = None) -> bool:
        """Advance the tab stack under *global_pos* (picker tabs or slider tabs)."""
        target = self._tab_toggle_target(global_pos)
        if target is None:
            return False
        host, tabs = target
        moved = tabs.advance_tab() if host is self else host.advance_tab(tabs)
        if not moved:
            return False
        _logger.debug("Local tab shortcut: tab %d/%d", tabs.currentIndex() + 1, tabs.count())
        return True

    def _run_lab_view_shortcut(self, global_pos: QPoint | None = None) -> bool:
        """Flip the group under the pointer, or switch the main picker only."""
        face_at = getattr(self, 'workspace_face_at', None)
        if callable(face_at) and (hit := face_at(global_pos)) is not None:
            self.workspace_flip_at(*hit)
            return True
        if self._is_lab_toggle_zone(global_pos):
            self.toggle_picker_mode()
            _logger.debug("Local LAB shortcut: picker wheel/LAB")
            return True
        return False

    def _run_local_view_shortcut(self, global_pos: QPoint | None = None) -> bool:
        """Compatibility alias executing the unified tab-switch action."""
        return self._run_tab_shortcut(global_pos)

    def _matches_cfg_hotkey(self, cfg_key: str, raw: str) -> bool:
        if not raw:
            return False
        expected = str(self.cfg.get(cfg_key, "")).lower().replace(" ", "")
        return bool(expected) and raw.lower().replace(" ", "") == expected

    def _consume_local_view_press(self) -> bool:
        """Single-fire guard for the local mouse/pen shortcuts."""
        now = time.monotonic()
        if now - self._last_local_view_ts < 0.06:
            return False
        self._last_local_view_ts = now
        return True

    def _maybe_handle_local_view_hotkey_str(self, pressed: str) -> bool:
        """Dispatch a parsed hotkey string to local tab-switch / LAB-toggle."""
        if not pressed:
            return False
        hit_tab = self._matches_cfg_hotkey("toggleLabKey", pressed)
        hit_lab = self._matches_cfg_hotkey("toggleLabLocalKey", pressed)
        if not (hit_tab or hit_lab):
            return False
        # Never steal the key from a text field (e.g. the Companion URL input).
        focus_widget = QApplication.focusWidget()
        if isinstance(focus_widget, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return False
        if hit_tab:
            if not self._run_tab_shortcut() and hit_lab:
                self._run_lab_view_shortcut()
        else:
            self._run_lab_view_shortcut()
        return True

    def _maybe_handle_local_view_key(self, event) -> bool:
        """Handle local tab-switch and local LAB-toggle keyboard shortcuts."""
        pressed = parse_key_event(event)
        if not (self._matches_cfg_hotkey("toggleLabKey", pressed)
                or self._matches_cfg_hotkey("toggleLabLocalKey", pressed)):
            return False
        focus_widget = QApplication.focusWidget()
        if isinstance(focus_widget, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return False
        if event.isAutoRepeat():
            return True
        return self._maybe_handle_local_view_hotkey_str(pressed)

    def _handle_win_sys_space_message(self, msg_id: int, wparam: int, lparam: int) -> bool:
        """Handle focused Windows Alt+Space combos for local hover shortcuts.

        Windows routes WM_SYSKEYDOWN(VK_SPACE) -> WM_SYSCHAR(0x20) to
        DefWindowProc(SC_KEYMENU) without emitting a Qt KeyPress event, so
        Alt+Space bound to toggleLabKey / toggleLabLocalKey would otherwise
        open the system menu whenever a Colorink window has focus.
        """
        if capture_active() or getattr(self, "_onboarding_open", False):
            return False
        if msg_id == 0x0106 and wparam == 0x20:  # WM_SYSCHAR + VK_SPACE
            if getattr(self, "_swallow_next_sys_space_char", False):
                self._swallow_next_sys_space_char = False
                return True
            return False
        if msg_id != 0x0104 or wparam != 0x20:  # WM_SYSKEYDOWN + VK_SPACE
            return False
        pressed = format_win_alt_space_hotkey()
        if not (self._matches_cfg_hotkey("toggleLabKey", pressed)
                or self._matches_cfg_hotkey("toggleLabLocalKey", pressed)):
            return False
        focus_widget = QApplication.focusWidget()
        if isinstance(focus_widget, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return False
        self._swallow_next_sys_space_char = True
        if not (lparam & 0x40000000):  # Ignore auto-repeat; still swallow message
            self._maybe_handle_local_view_hotkey_str(pressed)
        return True

    def _dispatch_local_pointer_shortcut(self, event) -> bool:
        """Handle local mouse/pen shortcuts for unified tab switch and LAB toggle."""
        name = MOUSE_BUTTON_NAME_BY_QT.get(event.button())
        if not name:
            return False
        hit_tab = self._matches_cfg_hotkey("toggleLabKey", name)
        hit_lab = self._matches_cfg_hotkey("toggleLabLocalKey", name)
        if not (hit_tab or hit_lab):
            return False
        pos = event.globalPosition().toPoint()
        if hit_lab and self._is_lab_view_shortcut_zone(pos):
            runner = self._run_lab_view_shortcut
        elif hit_tab and self._is_tab_shortcut_zone(pos):
            runner = self._run_tab_shortcut
        else:
            return False
        if not self._consume_local_view_press():
            return True
        runner(pos)
        return True

    def _maybe_handle_local_view_mouse(self, event) -> bool:
        """Handle a mouse press for local tab-switch or LAB-toggle shortcuts."""
        return self._dispatch_local_pointer_shortcut(event)

    def _maybe_handle_local_view_tablet(self, event) -> bool:
        """Handle a pen (tablet) press for local tab-switch or LAB-toggle shortcuts."""
        return self._dispatch_local_pointer_shortcut(event)

    def _slider_pen_release(self, slider, event):
        """Finish this drag before handing input back, in the same event."""
        if isinstance(slider, GradientSlider) and slider.isSliderDown():
            finished = slider.sliderReleased
        elif isinstance(slider, LabSlider) and slider.dragging:
            finished = slider.interactionFinished
        else:
            return False
        if slider.signalsBlocked():
            return False
        target = weakref.ref(slider)
        device = event.pointingDevice()
        pos = event.globalPosition().toPoint()

        def after_commit():
            self._slider_pen_up = (target, device, pos, time.monotonic())
            _pen_debug("slider committed, checking drawing app focus")
            focus_guard.restore()

        finished.connect(after_commit, Qt.ConnectionType.SingleShotConnection)
        return True

    def _is_slider_pen_mouse_echo(self, slider, event):
        # A live pen drag owns this slider even if its compatibility mouse
        # click reports the primary mouse device. Never end it on mouse-up.
        active = getattr(self, "_slider_pen_down", None)
        if active is not None and active() is slider:
            return slider.isSliderDown() if isinstance(slider, GradientSlider) else slider.dragging
        # After pen-up, only reject an identifiable stylus click at the same
        # spot. An unmarked event may be a genuine mouse click or fallback.
        last = getattr(self, "_slider_pen_up", None)
        if last is None or event.type() not in (QEvent.Type.MouseButtonPress,
                                                QEvent.Type.MouseButtonDblClick):
            return False
        # Only the next press can be the twin. A distinct drag must receive
        # its release even if it ends exactly where the pen lifted.
        self._slider_pen_up = None
        target, device, pos, ended = last
        return (target() is slider and time.monotonic() - ended <= 0.06
                and event.pointingDevice() is device
                and device.type() == QInputDevice.DeviceType.Stylus
                and (event.globalPosition().toPoint() - pos).manhattanLength() <= 3)

    def eventFilter(self, watched, event):
        try:
            # Qt routes a tablet packet through QWindow before QWidget. Only
            # the widget knows whether its slider still has a commit pending.
            kind = event.type()
            # The application filter sees thousands of child polish, palette and
            # layout events during reparenting. They cannot be pen/shortcut input.
            if kind not in _INPUT_EVENTS:
                if kind not in _GEOMETRY_EVENTS:
                    return False
                if watched is not self.sliders_container and not self.__dict__.get('_active_popup'):
                    return False
            elif self.__dict__.get('_exiting'):
                # Local shortcuts and tablet packets can bypass disabled widgets.
                return False
            # Filters are application-wide. Only the owner may capture or restore
            # pen focus for a live slider (another window can be awaiting deletion).
            if kind in (QEvent.Type.TabletPress, QEvent.Type.TabletRelease) and isinstance(
                    watched, (GradientSlider, LabSlider)):
                owner = watched.window()
                if owner is watched:
                    # A standalone slider has no MainWindow ancestor. The most
                    # recent application input filter handles it exactly once.
                    active = getattr(QApplication.instance(), '_colorink_input_owner', None)
                    if active is not None and active() not in (self, None):
                        return False
                elif owner is not self and owner not in getattr(self, '_floating_windows_map', {}).values():
                    return False
            # Entering a torn-off panel never calls the main window's enterEvent.
            if (kind == QEvent.Type.Enter and isinstance(watched, QWidget)
                    and watched.isWindow()
                    and watched in getattr(self, "_floating_windows_map", {}).values()):
                self._recover_lost_release()
            if (kind in (QEvent.Type.TabletPress, QEvent.Type.TabletRelease, QEvent.Type.TabletMove)
                    and getattr(mounted(self, 'picker_overlay'), "is_active", False)):
                # The picker owns the blank cursor and the delayed hand-back.
                # Do not overwrite its captured window or restore on pen-up.
                return super().eventFilter(watched, event)
            if kind == QEvent.Type.TabletPress and isinstance(watched, QWidget):
                self._slider_pen_up = None
                self._slider_pen_down = None
                win = watched.window()
                is_popup_or_shield = (
                    type(watched).__name__ == "_ShieldWindow"
                    or (win is not None
                        and (win.windowFlags() & Qt.WindowType.WindowType_Mask) == Qt.WindowType.Popup)
                    or QApplication.activePopupWidget() is not None
                )
                if not is_popup_or_shield:
                    if (isinstance(watched, (GradientSlider, LabSlider))
                            and event.button() == Qt.MouseButton.LeftButton):
                        self._slider_pen_down = weakref.ref(watched)
                        _pen_debug("slider pen down", type(watched).__name__)
                    if not focus_guard.capture():
                        fallback = getattr(focus_guard, "capture_drawing_app_fallback", None)
                        if callable(fallback):
                            fallback()
            elif kind == QEvent.Type.TabletRelease and isinstance(watched, QWidget):
                self._slider_pen_down = None
                win = watched.window()
                is_popup_or_shield = (
                    type(watched).__name__ == "_ShieldWindow"
                    or (win is not None
                        and (win.windowFlags() & Qt.WindowType.WindowType_Mask) == Qt.WindowType.Popup)
                    or QApplication.activePopupWidget() is not None
                )
                if not is_popup_or_shield and not self._slider_pen_release(watched, event):
                    focus_guard.restore()
            elif kind == QEvent.Type.TabletLeaveProximity:
                self._slider_pen_down = None
                lingering = getattr(self, "_lingering_shields", None)
                if lingering:
                    for shield in list(lingering):
                        pending = getattr(shield, "_pending_release", None)
                        if pending is not None and pending[0] == QEvent.Type.TabletRelease:
                            shield.dispose()
            if (kind in (QEvent.Type.Show, QEvent.Type.Hide,
                         QEvent.Type.Resize, QEvent.Type.Move)
                    and isinstance(watched, QWidget)
                    and (watched.windowFlags() & Qt.WindowType.WindowType_Mask) == Qt.WindowType.Popup):
                active_popup = getattr(self, "_active_popup", None)
                shield = getattr(active_popup, "shield", None) if active_popup is not None else None
                if shield is not None:
                    is_hide = kind == QEvent.Type.Hide
                    shield.refresh(
                        active_popup=None if is_hide else watched,
                        exclude_popup=watched if is_hide else None,
                    )
            elif (kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                           QEvent.Type.MouseButtonRelease, QEvent.Type.MouseMove)
                  and isinstance(watched, (GradientSlider, LabSlider))
                  and (event.button() == Qt.MouseButton.LeftButton
                       or event.buttons() & Qt.MouseButton.LeftButton)
                  and self._is_slider_pen_mouse_echo(watched, event)):
                _pen_debug("slider ignored pen mouse echo", kind.name)
                event.accept()
                return True
            # The swatch cluster is fitted while sliders_container may still
            # have zero real geometry (a grip-toggle rebuild happens in the
            # middle of the pass) and before the window has grown to the new
            # content height — a clamp-only correction would just squeeze it
            # up against the wheel. When the container's geometry lands,
            # re-fit the cluster against the *current* window/container
            # geometry so it returns to its natural circle-anchored spot; the
            # fit's own clearance keeps it off the tab strip.
            if (watched is getattr(self, "sliders_container", None)
                    and kind in (QEvent.Type.Resize, QEvent.Type.Move,
                                         QEvent.Type.Show,
                                         QEvent.Type.LayoutRequest)
                    and getattr(self, "preview_box", None) is not None):
                self._place_floating_chrome(
                    self.cfg.get("uiScale", 100) / 100.0)
            # The local view shortcut (keyboard or mouse button) fires while
            # the cursor is over a region it acts on: a panel tab stack
            # (next page) or the color wheel / LAB pane (wheel ⇄ LAB).
            # Skipped while a settings hotkey capture is active so the
            # recorded press wins.
            if (kind in (QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress, QEvent.Type.TabletPress)
                    and not capture_active() and not getattr(self, "_onboarding_open", False)):
                if kind == QEvent.Type.KeyPress and self._maybe_handle_local_view_key(event):
                    return True
                if kind == QEvent.Type.MouseButtonPress:
                    if self._maybe_handle_local_view_mouse(event):
                        return True
                    if (event.button() == Qt.MouseButton.LeftButton
                            and event.modifiers() == Qt.KeyboardModifier.AltModifier
                            and isinstance(watched, QWidget) and watched.window() is self
                            and self.title_bar.isHidden()
                            and not self.cfg.get("lockWindowPosition", False)
                            and getattr(getattr(self, "_active_popup", None), "window", None) is not self):
                        return self.title_bar.start_native_drag()
                # Pen (tablet) button presses — e.g. a pen side-button bound
                # to right-click — arrive as tablet events. Same handling as
                # mouse buttons; the synthetic mouse twin is deduplicated.
                if kind == QEvent.Type.TabletPress and self._maybe_handle_local_view_tablet(event):
                    return True
            # Keep the resize cursor in sync even over widgets that do not
            # enable mouse tracking. MouseMove alone can miss those areas and
            # leave a stale size cursor after leaving the 8px border zone.
            if (
                kind in (QEvent.Type.MouseMove, QEvent.Type.Enter, QEvent.Type.Leave)
                and isinstance(watched, QWidget)
                and self.window() == watched.window()
            ):
                if not getattr(self, "resizing", False):
                    if kind in (QEvent.Type.MouseMove, QEvent.Type.Enter):
                        self._sync_resize_cursor(event.globalPosition().toPoint())
                    else:
                        self.unsetCursor()
            # Pen hover arrives as QTabletEvent(TabletMove); on Windows Qt
            # does not re-run its widget-cursor machinery for those events
            # (synthetic mouse moves are compressed away), so the wheel's
            # crosshair never appears with a tablet pen.  Mirror the mouse
            # cursor logic for the pen.  The guard is intentionally loose:
            # ``_sync_tablet_cursor`` re-resolves the real widget under the
            # pen position, so it works no matter whether Qt routes the
            # tablet event to the child widget or to the application.
            elif (
                kind == QEvent.Type.TabletMove
                and not getattr(self, "resizing", False)
            ):
                self._sync_tablet_cursor(event.globalPosition().toPoint())
        except Exception:
            pass
        return super().eventFilter(watched, event)

    def _sync_resize_cursor(self, global_pos=None):
        if self.cfg.get("lockWindowSize", False):
            self.unsetCursor()
            return

        if global_pos is None:
            global_pos = QCursor.pos()
        pos_in_main = self.mapFromGlobal(global_pos)
        direction = self.get_resize_direction(pos_in_main)

        target = Qt.CursorShape.ArrowCursor
        if direction == "left" or direction == "right":
            target = Qt.CursorShape.SizeHorCursor
        elif direction == "bottom":
            target = Qt.CursorShape.SizeVerCursor
        elif direction == "bottom-left":
            target = Qt.CursorShape.SizeBDiagCursor
        elif direction == "bottom-right":
            target = Qt.CursorShape.SizeFDiagCursor

        if self.cursor().shape() != target:
            if target == Qt.CursorShape.ArrowCursor:
                self.unsetCursor()
            else:
                self.setCursor(target)

    def _force_cursor_shape(self, shape):
        """Set the OS cursor immediately without touching Qt's cursor state.

        Pen hover is delivered as QTabletEvent(TabletMove); Qt's Windows QPA
        does not re-apply widget cursors on that path, so the OS cursor keeps
        whatever shape Qt last applied (usually the arrow).  A direct
        SetCursor mirrors what the mouse path does; Qt's own resolution takes
        over again on the next real mouse event.
        """
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.SetCursor.restype = ctypes.c_void_p
            user32.SetCursor.argtypes = [ctypes.c_void_p]
            if shape == Qt.CursorShape.BlankCursor:
                handle = self._blank_cursor_handle()
                _pen_debug("force blank handle", handle)
            else:
                ocr = _OCR_CURSOR_BY_SHAPE.get(shape)
                if ocr is None:
                    _pen_debug("force skip unhandled shape", shape)
                    return
                user32.LoadCursorW.restype = ctypes.c_void_p
                user32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                handle = user32.LoadCursorW(None, ocr)
                _pen_debug("force", shape, "ocr", ocr, "handle", handle)
                if not handle:
                    return
            prev = user32.SetCursor(handle)
            _pen_debug("SetCursor -> ok (prev", prev, ")")
        except Exception as exc:  # noqa: BLE001
            _pen_debug("force exception", type(exc).__name__, exc)

    def _blank_cursor_handle(self):
        """Create (once) and keep alive a 1×1 fully-transparent cursor.

        Same technique as the picker overlay's ``_hide_cursor``.  The AND/XOR
        masks must stay alive for the lifetime of the cursor — the cached
        tuple keeps them referenced.
        """
        cached = getattr(self, "_forced_blank_cursor", None)
        if cached is not None:
            return cached[0]
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.CreateCursor.restype = ctypes.c_void_p
            andmask = (ctypes.c_ubyte * 4)(0xFF, 0xFF, 0xFF, 0xFF)
            xormask = (ctypes.c_ubyte * 4)(0x00, 0x00, 0x00, 0x00)
            handle = user32.CreateCursor(
                None, 0, 0, 1, 1,
                ctypes.cast(andmask, ctypes.c_void_p),
                ctypes.cast(xormask, ctypes.c_void_p),
            )
            if handle:
                self._forced_blank_cursor = (int(handle), andmask, xormask)
                return int(handle)
        except Exception:
            pass
        return None

    def _sync_tablet_cursor(self, global_pos=None):
        """Mirror the mouse cursor logic for pen hover (TabletMove).

        On Windows, pen hover reaches the app as QTabletEvent(TabletMove)
        (Windows Ink or Wintab) and Qt does not re-apply the widget cursor,
        so the color wheel's crosshair never shows with a pen.  Resolve the
        widget under the pen and force the same cursor the mouse would get,
        so the pen behaves identically across tablet drivers/brands.
        """
        try:
            if global_pos is None:
                global_pos = QCursor.pos()
            _pen_debug("TabletMove at", global_pos)
            if getattr(self, "resizing", False):
                _pen_debug("  (resizing, skip)")
                return

            # lockWindowSize only disables manual edge-resizing — it must NOT
            # turn the pen cursor into an arrow.  Resize-border cursors are
            # skipped when locked; the pen-under-widget shape still applies.
            size_locked = bool(self.cfg.get("lockWindowSize", False))

            # During an active drag the widgets blank the cursor themselves.
            wheel_dragging = hasattr(self, "color_wheel") and bool(self.color_wheel.dragging)
            if not wheel_dragging:
                for _wp in (getattr(self, "wheel_panels", None) or {}).values():
                    if getattr(getattr(_wp, "wheel", None), "dragging", None):
                        wheel_dragging = True
                        break
            slider_down = False
            for _chan, (slider, _) in getattr(self, "slider_widgets", {}).items():
                if slider.isSliderDown():
                    slider_down = True
                    break
            lab_s = getattr(self, "lab_slider", None)
            if lab_s is not None and getattr(lab_s, "dragging", False):
                slider_down = True
            if not slider_down:
                lab_sq = getattr(self, "lab_square", None)
                if lab_sq is not None and getattr(lab_sq, "dragging", False):
                    slider_down = True
                if standalone_lab_drags(self):
                    slider_down = True
            if wheel_dragging or slider_down:
                _pen_debug("  dragging, blank")
                self._force_cursor_shape(Qt.CursorShape.BlankCursor)
                return

            # Resize border zones keep their own cursors — unless the window
            # size is locked (then there is nothing to resize at the edge).
            if not size_locked:
                self._sync_resize_cursor(global_pos)
                direction = self.get_resize_direction(self.mapFromGlobal(global_pos))
                if direction:
                    shape = {
                        "left": Qt.CursorShape.SizeHorCursor,
                        "right": Qt.CursorShape.SizeHorCursor,
                        "bottom": Qt.CursorShape.SizeVerCursor,
                        "bottom-left": Qt.CursorShape.SizeBDiagCursor,
                        "bottom-right": Qt.CursorShape.SizeFDiagCursor,
                    }[direction]
                    _pen_debug("  resize zone", direction)
                    self._force_cursor_shape(shape)
                    return

            # The widget under the pen decides the shape — same rule as the
            # mouse.  widgetAt resolves from the native window hierarchy, so
            # it is reliable even when Qt's mouse state is stale for pens.
            w = QApplication.widgetAt(global_pos)
            _pen_debug("  widgetAt ->", type(w).__name__ if w else None)
            top_win = w.window() if w is not None else None
            floating_fn = getattr(self, "floating_windows", None)
            floating_wins = set(floating_fn().values()) if callable(floating_fn) else set()
            if w is None or (top_win != self.window() and top_win not in floating_wins):
                _pen_debug("  not our window / none -> arrow")
                self._force_cursor_shape(Qt.CursorShape.ArrowCursor)
                return
            shape = w.cursor().shape()
            _pen_debug("  widget shape ->", shape)
            self._force_cursor_shape(shape)
        except Exception as exc:  # noqa: BLE001
            _pen_debug("sync exception", type(exc).__name__, exc)

    def get_resize_direction(self, pos):
        w = self.width()
        h = self.height()
        border = 8
        
        x = pos.x()
        y = pos.y()

        if x < 0 or y < 0 or x >= w or y >= h:
            return None
        
        is_left = x <= border
        is_right = x >= w - border
        is_bottom = y >= h - border
        
        if is_left and is_bottom:
            return "bottom-left"
        elif is_right and is_bottom:
            return "bottom-right"
        elif is_left:
            return "left"
        elif is_right:
            return "right"
        elif is_bottom:
            return "bottom"
        return None
