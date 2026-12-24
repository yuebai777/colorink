"""Picker panes: PaneWithModeButton, WheelPane, and LabPane for the color-wheel / LAB visualizer stack.

Extracted from ui.main_window to keep the two picker UI concerns —
floating mode-button layout and pane construction — in a focused module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPixmap
from PyQt6.QtWidgets import QTabBar, QWidget

from ui.ringless_mode import centered_control_offset
from ui.panels.drag import PANEL_MIME
from ui.widgets.color_value_readout import place_readout_beside_buttons

if TYPE_CHECKING:
    from ui.ringless_mode import RinglessLayout


@dataclass(frozen=True, slots=True)
class ButtonPositions:
    """Pixel positions for the mode-button cluster in ringless top-bar layout."""
    module_x: int
    mode_x: int
    y: int


def ringless_button_positions(
    pane_width: int,
    button_size: int,
    layout: RinglessLayout,
    pane_height: int | None = None,
) -> ButtonPositions:
    """Compute top-bar horizontal positions and vertical center for ringless buttons.

    Swatches-right → buttons-anchor-left; swatches-left → buttons-anchor-right.
    In both clusters module button is left of mode button in screen coordinates.
    """
    y = centered_control_offset(layout.control_bar_height, button_size)
    if layout.control_bar_position == "bottom" and pane_height is not None:
        y += max(0, pane_height - layout.control_bar_height)
    if layout.controls_side == "right":
        module_x = layout.margin
        mode_x = module_x + button_size + layout.button_gap
    else:
        mode_x = pane_width - layout.margin - button_size
        module_x = mode_x - layout.button_gap - button_size
    return ButtonPositions(module_x=module_x, mode_x=mode_x, y=y)


class PaneWithModeButton(QWidget):
    """Base for stacked panes that own a floating mode-switcher button.

    When ringless mode is active (``_ringless_layout.controls_enabled``), the
    mode/module buttons anchor to the top control-bar opposite the swatches.
    Otherwise they keep the classic bottom-right corner placement.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mode_btn = None
        self._module_btn = None       # optional second button (left of mode)
        self._extra_btn = None        # optional third button (left of module)
        self._ringless_extra_btn = None  # optional button packed only in ringless mode
        self._ringless_extra_enabled = True
        self._btn_size = 28           # px, updated by MainWindow from uiScale
        self._btn_margin = 6
        self._btn_gap = 4
        self._reserve_module_slot = False
        self._ringless_layout: RinglessLayout | None = None
        self._readout = None
        self._readout_enabled = True
        self._readout_align_buttons = False
        self._readout_pill_backdrop = False
        self._readout_left_clear = 0
        self._readout_right_inset = 0
        self._readout_overhang_y = 0

    def set_readout_widget(
        self, widget, *, pill_backdrop: bool = False, align_with_buttons: bool = False,
    ):
        """Attach the compact inline numeric readout anchored beside buttons."""
        self._readout = widget
        self._readout_pill_backdrop = bool(pill_backdrop)
        self._readout_align_buttons = bool(align_with_buttons)
        if widget is not None and hasattr(widget, "layoutMetricsChanged"):
            widget.layoutMetricsChanged.connect(self._reposition_mode_button)
        self._reposition_mode_button()

    def set_readout_enabled(self, enabled: bool):
        enabled = bool(enabled)
        if self._readout_enabled != enabled:
            self._readout_enabled = enabled
        if not enabled and self._readout is not None:
            self._readout.hide()
        # Always sync immediately when enabled/disabled toggles (external parent case).
        self._reposition_mode_button()

    def set_readout_clearance(
        self, *, left_clear: int = 0, right_inset: int = 0, overhang_y: int | None = None,
    ):
        lc = max(0, int(left_clear))
        ri = max(0, int(right_inset))
        oy = self._readout_overhang_y if overhang_y is None else max(0, int(overhang_y))
        if (lc != self._readout_left_clear
                or ri != self._readout_right_inset
                or oy != self._readout_overhang_y):
            self._readout_left_clear = lc
            self._readout_right_inset = ri
            self._readout_overhang_y = oy
        self._reposition_mode_button()

    # ── Button setters (trigger reposition) ──────────────────────────────

    def set_mode_button(self, btn):
        self._mode_btn = btn
        self._reposition_mode_button()

    def set_module_button(self, btn):
        """Optional second button placed to the LEFT of the mode button."""
        self._module_btn = btn
        self._reserve_module_slot = btn is not None
        self._reposition_mode_button()

    def set_extra_button(self, btn):
        """Optional third button placed to the LEFT of the module button."""
        self._extra_btn = btn
        self._reposition_mode_button()

    def set_ringless_extra_button(self, btn):
        """Optional button packed into the control bar only in ringless mode."""
        self._ringless_extra_btn = btn
        self._reposition_mode_button()

    def set_ringless_extra_visible(self, visible: bool) -> None:
        """Record whether the ringless-only extra button wants to be shown."""
        self._ringless_extra_enabled = bool(visible)
        if self._ringless_extra_btn is not None:
            self._ringless_extra_btn.setVisible(self._ringless_extra_enabled)
        self._reposition_mode_button()

    def set_module_slot_reserved(self, reserved: bool) -> None:
        self._reserve_module_slot = reserved
        self._reposition_mode_button()

    def set_mode_button_metrics(self, size, margin):
        self._btn_size = size
        self._btn_margin = margin
        self._reposition_mode_button()

    def set_ringless_layout(self, layout: RinglessLayout) -> None:
        """Apply a ringless layout (or None to revert to legacy bottom-right)."""
        self._ringless_layout = layout
        self._reposition_mode_button()

    # ── Qt event overrides ───────────────────────────────────────────────

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reposition_mode_button()

    def showEvent(self, event):
        super().showEvent(event)
        self._reposition_mode_button()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._readout is not None and not self._is_readout_pane_active(self._readout):
            self._readout.hide()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._reposition_mode_button()

    # ── Reposition dispatch ──────────────────────────────────────────────

    def _reposition_mode_button(self):
        if self._ringless_layout is not None and self._ringless_layout.controls_enabled:
            self._reposition_ringless()
        else:
            self._reposition_legacy()

    # ── Generic visible-button packing ────────────────────────────────────

    def _pack_visible_buttons(
        self, order, edge, y, bw, bh, gap, anchor_left,
    ) -> None:
        """Pack only *visible* buttons consecutively from an edge.

        *order* is the spatial left→right order of the full button cluster;
        hidden buttons do not reserve space, so a lone visible button sits
        right at the edge (corner / control-bar edge).
        """
        visible = [b for b in order if b is not None and not b.isHidden()]
        def _place(btn, bx: int) -> None:
            btn.setFixedSize(bw, bh)
            bp = btn.parentWidget()
            if bp is not None and bp is not self and bp.isAncestorOf(self):
                mapped = self.mapTo(bp, QPoint(bx, y))
                btn.setGeometry(mapped.x(), mapped.y(), bw, bh)
            else:
                btn.setGeometry(bx, y, bw, bh)
            btn.raise_()

        if anchor_left:
            x = edge
            for btn in visible:
                _place(btn, x)
                x += bw + gap
        else:
            x = edge
            for btn in reversed(visible):
                _place(btn, x - bw)
                x -= bw + gap

    # ── Legacy bottom-right ───────────────────────────────────────────────

    def _reposition_legacy(self):
        bw = self._btn_size
        bh = self._btn_size
        m = self._btn_margin
        gap = self._btn_gap
        pw = self.width()
        ph = self.height()
        y = ph - m - bh
        if y < 0 or pw <= 0:
            if self._readout is not None:
                self._readout.hide()
            return
        # Full cluster, left→right: [extra, module, mode].
        order = [self._extra_btn, self._module_btn, self._mode_btn]
        self._pack_visible_buttons(
            order, pw - m, y, bw, bh, gap, anchor_left=False)
        self._reposition_readout_legacy(order, pw, ph, m, bh, gap)

    # ── Ringless top-bar anchoring ────────────────────────────────────────

    def _reposition_ringless(self):
        bw = self._btn_size
        layout = self._ringless_layout
        assert layout is not None
        positions = ringless_button_positions(
            self.width(), bw, layout, self.height(),
        )
        extra = self._ringless_extra_btn
        if extra is not None:
            extra.setVisible(self._ringless_extra_enabled)
            # If the numeric readout is active in the same bar and cannot fit
            # alongside the extra button (e.g. narrow width or wide fallback
            # font), let the readout keep its slot and yield the extra button.
            if (self._ringless_extra_enabled
                    and self._readout_enabled
                    and self._readout is not None
                    and self._is_readout_pane_active(self._readout)):
                swatches_w = (
                    2 * layout.swatch_padding
                    + 3 * layout.swatch_width
                    + 2 * layout.swatch_gap
                ) if getattr(layout, "swatches_visible", True) else 0
                base_btns = [
                    b for b in (self._extra_btn, self._module_btn, self._mode_btn)
                    if b is not None and not b.isHidden()
                ]
                base_w = len(base_btns) * bw + max(0, len(base_btns) - 1) * layout.button_gap
                with_extra_w = (len(base_btns) + 1) * bw + len(base_btns) * layout.button_gap
                bar_span = self.width() - 2 * layout.margin - swatches_w - 2 * layout.button_gap
                avail_with = max(0, bar_span - with_extra_w)
                avail_without = max(0, bar_span - base_w)
                min_ro = self._readout.minimumSizeHint().width()
                if avail_with < min_ro <= avail_without:
                    extra.hide()

        if layout.controls_side == "right":
            # Swatches on the right → button cluster anchored at the left edge.
            # Full cluster, left→right: [module, mode, extra, ringless_extra].
            order = [self._module_btn, self._mode_btn, self._extra_btn, extra]
            edge = layout.margin
        else:
            # Swatches on the left → button cluster anchored at the right edge.
            # Full cluster, left→right: [ringless_extra, extra, module, mode].
            order = [extra, self._extra_btn, self._module_btn, self._mode_btn]
            edge = self.width() - layout.margin
        self._pack_visible_buttons(
            order, edge, positions.y, bw, bw, layout.button_gap,
            anchor_left=(layout.controls_side == "right"),
        )
        self._reposition_readout_ringless(order, layout, positions, bw)

    def _readout_parent_origin(self, readout) -> QPoint | None:
        parent = readout.parentWidget() if hasattr(readout, "parentWidget") else None
        if parent is None or parent is self:
            return QPoint(0, 0)
        if not parent.isAncestorOf(self):
            return None
        return self.mapTo(parent, QPoint(0, 0))

    def _is_readout_pane_active(self, readout) -> bool:
        parent = readout.parentWidget() if hasattr(readout, "parentWidget") else None
        if not self._readout_enabled:
            return False
        if parent is None or parent is self:
            return True
        return bool(parent.isAncestorOf(self) and self.isVisibleTo(parent))

    def _reposition_readout_legacy(self, order, pw, ph, m, bh, gap):
        readout = self._readout
        if readout is None:
            return
        origin = self._readout_parent_origin(readout)
        pane_active = origin is not None and self._is_readout_pane_active(readout)
        visible = [b for b in order if b is not None and not b.isHidden()]
        right_bound = (
            min(b.x() for b in visible) - gap
            if visible
            else (pw - m - self._readout_right_inset)
        )
        left_bound = max(m, self._readout_left_clear)
        place_readout_beside_buttons(
            readout,
            enabled=pane_active,
            pane_w=pw,
            pane_h=ph,
            right_bound=right_bound,
            left_bound=left_bound,
            align_with_buttons=self._readout_align_buttons,
            margin=m,
            scale=getattr(readout, "_scale", 1.0),
            pane_origin=origin,
            overhang_y=self._readout_overhang_y,
            use_pill_backdrop=self._readout_pill_backdrop,
        )

    def _reposition_readout_ringless(self, order, layout, positions, bw):
        readout = self._readout
        if readout is None:
            return
        pw = self.width()
        origin = self._readout_parent_origin(readout)
        if origin is None or not self._is_readout_pane_active(readout) or pw <= 0 or self.height() <= 0:
            readout.hide()
            return
        if hasattr(readout, "set_pill_backdrop"):
            readout.set_pill_backdrop(False)
        swatches_w = (
            2 * layout.swatch_padding
            + 3 * layout.swatch_width
            + 2 * layout.swatch_gap
        ) if getattr(layout, "swatches_visible", True) else 0
        visible = [b for b in order if b is not None and not b.isHidden()]
        def _local_x(btn) -> int:
            bp = btn.parentWidget()
            if bp is not None and bp is not self and bp.isAncestorOf(self):
                return btn.x() - self.mapTo(bp, QPoint(0, 0)).x()
            return btn.x()

        if layout.controls_side == "right":
            left_bound = (
                max(_local_x(b) + b.width() for b in visible) if visible else layout.margin
            )
            right_bound = pw - layout.margin - swatches_w
        else:
            left_bound = layout.margin + swatches_w
            right_bound = (
                min(_local_x(b) for b in visible) if visible else (pw - layout.margin)
            )
        avail_left = left_bound + layout.button_gap
        avail_right = right_bound - layout.button_gap
        avail = max(0, avail_right - avail_left)
        if hasattr(readout, "fit_width"):
            size = readout.fit_width(avail)
            if size is None:
                readout.hide()
                return
        else:
            size = readout.sizeHint()
            if avail < size.width():
                readout.hide()
                return
        rw, rh = size.width(), size.height()
        rx = avail_left + (avail_right - avail_left - rw) // 2
        ry = max(0, positions.y + (bw - rh) // 2)
        readout.setGeometry(origin.x() + rx, origin.y() + ry, rw, rh)
        readout.show()
        readout.raise_()


class WheelPane(PaneWithModeButton):
    """Pane hosting the HSV/OKLCh color wheel + its floating mode button."""
    pass


class LabPane(PaneWithModeButton):
    """Pane for the LAB visualizer; also paints a tiled checkerboard background."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._show_checkerboard = True
        self.checker_pixmap = QPixmap(16, 16)
        self.checker_pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(self.checker_pixmap)
        painter.fillRect(0, 0, 8, 8, QColor(255, 255, 255, 40))
        painter.fillRect(8, 8, 8, 8, QColor(255, 255, 255, 40))
        painter.fillRect(8, 0, 8, 8, QColor(0, 0, 0, 15))
        painter.fillRect(0, 8, 8, 8, QColor(0, 0, 0, 15))
        painter.end()

    def set_show_checkerboard(self, show: bool):
        show = bool(show)
        if self._show_checkerboard != show:
            self._show_checkerboard = show
            self.update()

    def paintEvent(self, event):
        if self._show_checkerboard:
            painter = QPainter(self)
            painter.drawTiledPixmap(self.rect(), self.checker_pixmap)
            painter.end()


def _is_chrome_effectively_visible(widget, container=None) -> bool:
    """Whether *widget* counts as visible chrome, including before show().

    During MainWindow.__init__() the top-level window is not shown yet, so
    Qt reports isVisible() as False even for widgets that are explicitly
    visible. Fall back to explicit hiddenness until the window is shown, and
    honour an explicitly hidden container in both states.
    """
    if widget is None:
        return False
    is_hidden = getattr(widget, "isHidden", None)
    win_fn = getattr(widget, "window", None)
    if callable(win_fn):
        win = win_fn()
        if (win is not None
                and callable(getattr(win, "isVisible", None))
                and not win.isVisible()):
            if callable(is_hidden) and is_hidden():
                return False
            if container is not None:
                container_hidden = getattr(container, "isHidden", None)
                if callable(container_hidden) and container_hidden():
                    return False
            return True
    visible_fn = getattr(widget, "isVisible", None)
    if callable(visible_fn):
        return bool(visible_fn())
    if callable(is_hidden):
        return not bool(is_hidden())
    return False


def _visible_picker_tab_height(tab_bar, container=None) -> int:
    """Height of the picker tab bar when visible; 0 when absent or hidden."""
    if not _is_chrome_effectively_visible(tab_bar, container):
        return 0
    sh = getattr(tab_bar, "sizeHint", None)
    if callable(sh):
        try:
            h = int(sh().height())
            if h > 0:
                return h
        except (TypeError, ValueError):
            pass
    height = getattr(tab_bar, "height", None)
    if callable(height):
        try:
            return max(0, int(height()))
        except (TypeError, ValueError):
            pass
    return 0


def visible_picker_chrome_height(owner) -> int:
    """Tab strip + wheel grip strip: the chrome above the picker squared area."""
    from ui.wheel_grip import visible_wheel_grip_height
    container = getattr(owner, "picker_tab_container", None)
    total = (
        _visible_picker_tab_height(
            getattr(owner, "picker_tab_bar", None), container
        )
        + visible_wheel_grip_height(
            getattr(owner, "wheel_grip_bar", None), container
        )
    )
    gap = getattr(owner, "picker_top_gap", None)
    if _is_chrome_effectively_visible(gap, container):
        total += max(0, int(gap.height()))
    return total


class PickerTabBar(QTabBar):
    """Draggable tab strip at the top of the picker area.

    Switches among enabled wheel modules (HSV / VHSV / HLS / RGB / LCH) on the
    wheel page and between LAB / OKLab on the LAB page. Matches the visual
    chrome of PanelHost's slider tab strip.
    """

    #: A wheel grip was dropped on the strip: (panel id, tab index).
    wheelGripDropped = pyqtSignal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PickerTabBar")
        self.setAcceptDrops(True)
        self.setMovable(True)
        self.setExpanding(False)
        self.setDrawBase(False)
        self.setUsesScrollButtons(True)
        self.setElideMode(Qt.TextElideMode.ElideRight)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._panel_css = None
        self._drop_controller = None
        self._tab_press = None
        self._minimum_before_hint = None
        self._hint_color = None
        self._indicator_rect = None
        self._indicator_anim = None
        self._suppress_indicator_anim = False
        self.currentChanged.connect(self._on_indicator_tab_changed)

    def _target_indicator_rect(self, index: int | None = None):
        from PyQt6.QtCore import QRectF

        idx = self.currentIndex() if index is None else index
        if idx < 0 or idx >= self.count():
            return QRectF()
        tab_rect = self.tabRect(idx)
        if not tab_rect.isValid():
            return QRectF()
        return QRectF(
            tab_rect.x() + 2.0,
            tab_rect.bottom() - 1.5,
            max(4.0, tab_rect.width() - 4.0),
            2.0,
        )

    def _stop_indicator_anim(self) -> None:
        anim = self._indicator_anim
        self._indicator_anim = None
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass

    def _snap_indicator(self) -> None:
        self._stop_indicator_anim()
        self._indicator_rect = self._target_indicator_rect()
        self.update()

    def _on_indicator_tab_changed(self, index: int) -> None:
        from PyQt6.QtCore import QEasingCurve, QRectF, QVariantAnimation
        from ui.panels.transitions import scaled_duration_ms

        target = self._target_indicator_rect(index)
        if self._suppress_indicator_anim or not target.isValid():
            self._snap_indicator()
            return
        start = QRectF(self._indicator_rect) if (
            self._indicator_rect is not None and self._indicator_rect.isValid()
        ) else QRectF(target)
        eff_ms = scaled_duration_ms(100)
        if eff_ms <= 0 or start == target:
            self._snap_indicator()
            return
        self._stop_indicator_anim()
        anim = QVariantAnimation(self)
        anim.setDuration(eff_ms)
        anim.setStartValue(start)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _on_val(val) -> None:
            self._indicator_rect = QRectF(val)
            self.update()

        def _on_done() -> None:
            if self._indicator_anim is anim:
                self._indicator_anim = None
            anim.deleteLater()
            self._indicator_rect = self._target_indicator_rect()
            self.update()

        anim.valueChanged.connect(_on_val)
        anim.finished.connect(_on_done)
        self._indicator_anim = anim
        anim.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._snap_indicator()

    def set_return_hint(self, enabled: bool) -> None:
        """Keep the empty strip tall enough to receive a wheel grip."""
        if enabled and not self.count():
            if self._minimum_before_hint is None:
                self._minimum_before_hint = self.minimumHeight()
            self.setMinimumHeight(max(self._minimum_before_hint, 20, self.fontMetrics().height() + 6))
        elif self._minimum_before_hint is not None:
            self.setMinimumHeight(self._minimum_before_hint)
            self._minimum_before_hint = None
        else:
            return
        self.update()

    def paintEvent(self, event):
        from PyQt6.QtGui import QColor

        super().paintEvent(event)
        if self.count() > 0:
            rect = self._indicator_rect
            if rect is None or not rect.isValid():
                rect = self._target_indicator_rect()
                self._indicator_rect = rect
            if rect.isValid():
                painter = QPainter(self)
                painter.fillRect(rect, QColor("#5a94e2"))
                painter.end()
        if self._minimum_before_hint is None or self.count():
            return
        from core import i18n

        text = ("Drop a wheel here to restore its tab" if i18n.get_language() == i18n.LANG_EN
                else "拖入色轮以恢复标签")
        painter = QPainter(self)
        painter.setPen(self._hint_color or self.palette().windowText().color())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)
        painter.end()

    def _track_tab_mouse(self, handler, event):
        # Let Qt track and animate its pressed tab, but don't publish its
        # press-time selection or the intermediate crossings to undo history.
        from PyQt6.QtCore import QSignalBlocker

        active = self.current_key()
        with QSignalBlocker(self):
            handler(event)
            if active is not None and self.current_key() != active:
                self.setCurrentIndex(self.tab_keys().index(active))

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        index = self.tabAt(pos)
        if (event.button() != Qt.MouseButton.LeftButton or not self.isMovable()
                or index < 0 or not self.isTabEnabled(index)):
            return super().mousePressEvent(event)
        self._tab_press = index, self.tabData(index), self.currentIndex()
        self._click_pos = pos
        self._track_tab_mouse(super().mousePressEvent, event)

    def mouseMoveEvent(self, event):
        if self._tab_press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return super().mouseMoveEvent(event)
        from PyQt6.QtWidgets import QApplication

        if self._click_pos is not None:
            moved = (event.position().toPoint() - self._click_pos).manhattanLength()
            if moved >= QApplication.startDragDistance():
                self._click_pos = None  # Dragging back to the origin isn't a click.
        self._track_tab_mouse(super().mouseMoveEvent, event)

    def mouseReleaseEvent(self, event):
        if self._tab_press is None or event.button() != Qt.MouseButton.LeftButton:
            return super().mouseReleaseEvent(event)
        start, key, previous_index = self._tab_press
        self._tab_press = None
        self._track_tab_mouse(super().mouseReleaseEvent, event)
        keys = self.tab_keys()
        if key not in keys:
            return
        end = keys.index(key)
        if start != end:
            # Publish one final move, then the active tab's new index, in Qt order.
            self.tabMoved.emit(start, end)
            if previous_index != self.currentIndex():
                self.currentChanged.emit(self.currentIndex())
        elif self._click_pos is not None and self.tabAt(event.position().toPoint()) == start:
            self.tabBarClicked.emit(start)
            self.setCurrentIndex(start)

    def set_drop_controller(self, controller) -> None:
        """Delegate drag hover preview and non-wheel drops to MainWindow's controller."""
        self._drop_controller = controller

    @staticmethod
    def _wheel_payload(mime):
        """The wheel panel id carried by a drag, or None."""
        if not mime.hasFormat(PANEL_MIME):
            return None
        try:
            panel_id = bytes(mime.data(PANEL_MIME)).decode("utf-8")
        except (TypeError, ValueError, UnicodeDecodeError):
            return None
        return panel_id if panel_id.startswith("wheel.") else None

    def dragEnterEvent(self, event):
        ctrl = getattr(self, "_drop_controller", None)
        if ctrl is not None:
            pid = ctrl._dragged_panel_from_mime(event.mimeData())
            if pid:
                gp = self.mapToGlobal(event.position().toPoint())
                if ctrl.show_drop_hint(gp, (pid,), from_floating=False) is not None:
                    event.acceptProposedAction()
                    return
                event.ignore()
                return
        if self._wheel_payload(event.mimeData()) is not None:
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        ctrl = getattr(self, "_drop_controller", None)
        if ctrl is not None:
            pid = ctrl._dragged_panel_from_mime(event.mimeData())
            if pid:
                gp = self.mapToGlobal(event.position().toPoint())
                if ctrl.show_drop_hint(gp, (pid,), from_floating=False) is not None:
                    event.acceptProposedAction()
                    return
                event.ignore()
                return
        if self._wheel_payload(event.mimeData()) is not None:
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event):
        ctrl = getattr(self, "_drop_controller", None)
        if ctrl is not None:
            ctrl.hide_drop_hint(immediate=False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        ctrl = getattr(self, "_drop_controller", None)
        if ctrl is not None:
            ctrl.hide_drop_hint(immediate=True)
        panel_id = self._wheel_payload(event.mimeData())
        if panel_id is not None:
            index = self.tabAt(event.position().toPoint())
            if index < 0:
                index = max(0, self.count() - 1)
            self.wheelGripDropped.emit(panel_id, index)
            event.acceptProposedAction()
            return
        if ctrl is not None:
            any_pid = ctrl._dragged_panel_from_mime(event.mimeData())
            if any_pid:
                gp = self.mapToGlobal(event.position().toPoint())
                hit = ctrl.drop_target_at(gp, (any_pid,), from_floating=False)
                if hit is not None:
                    zone, _ = hit
                    event.acceptProposedAction()
                    ctrl.defer_panel_drop(any_pid, zone)
                    return
        super().dropEvent(event)

    def minimumTabSizeHint(self, index: int) -> QSize:
        """Never compress a label below its preferred width.

        The styled first tab otherwise lost a few pixels to the margin and
        "LAB" was painted as "L..." even though the strip had room to spare.
        """
        hint = super().minimumTabSizeHint(index)
        preferred = self.tabSizeHint(index)
        return QSize(max(int(hint.width()), int(preferred.width())),
                     max(int(hint.height()), int(preferred.height())))

    def set_tabs(self, items: list[tuple[str, str]], active_key: str) -> None:
        """Populate tabs with (key, label) pairs and select active_key."""
        current_items = [
            (str(self.tabData(i)), self.tabText(i))
            for i in range(self.count())
        ]
        self.blockSignals(True)
        self._suppress_indicator_anim = True
        try:
            if current_items != items:
                while self.count():
                    self.removeTab(0)
                for key, label in items:
                    idx = self.addTab(label)
                    self.setTabData(idx, key)
                    self.setTabToolTip(idx, label)
            target_idx = 0
            for i in range(self.count()):
                if str(self.tabData(i)) == str(active_key):
                    target_idx = i
                    break
            if 0 <= target_idx < self.count():
                self.setCurrentIndex(target_idx)
        finally:
            self._suppress_indicator_anim = False
            self.blockSignals(False)
            self._snap_indicator()

    def tab_keys(self) -> list[str]:
        """Return the ordered list of tab keys currently in the bar."""
        return [
            str(self.tabData(i))
            for i in range(self.count())
            if self.tabData(i) is not None
        ]

    def current_key(self) -> str | None:
        """Return the key of the currently selected tab, or None."""
        idx = self.currentIndex()
        if 0 <= idx < self.count() and self.tabData(idx) is not None:
            return str(self.tabData(idx))
        return None

    def advance_tab(self) -> bool:
        """Select the next tab (wrapping past the end). Returns True if moved."""
        count = self.count()
        current = self.currentIndex()
        if count < 2 or current < 0:
            return False
        self.setCurrentIndex((current + 1) % count)
        return True

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta != 0 and self.count() >= 2:
            step = -1 if delta > 0 else 1
            self.setCurrentIndex((self.currentIndex() + step) % self.count())
            event.accept()
            return
        super().wheelEvent(event)

    def apply_chrome(self, chrome) -> None:
        """Apply PanelChrome styling matching PanelHost._style_tabs."""
        if chrome is None:
            return
        from ui.theme_contrast import build_tab_bar_css

        self._hint_color = QColor(chrome.text) if getattr(chrome, "text", None) else None
        scale = max(0.5, float(getattr(chrome, "scale", 1.0) or 1.0))
        pad_y = max(2, int(round(3 * scale)))
        css = build_tab_bar_css(
            chrome,
            bar_selector="QTabBar#PickerTabBar",
            tab_selector="QTabBar#PickerTabBar::tab",
            pad_bottom=max(1, pad_y - 1),
        )
        if self._panel_css == css:
            return
        self._panel_css = css
        self.setStyleSheet(css)
        self.updateGeometry()
