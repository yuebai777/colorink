"""Standalone compact fg/bg swatch bar panel.

This is the independent counterpart of the picker's satellite swatch cluster:
a single-row bar holding the foreground/background swatches, the transparent
tile, the before/after compare crescent, an inline colour readout and the
SV-lock toggle.  It speaks the same broadcast API as
:class:`ui.color_preview_box.ColorPreviewBox` (``set_colors``,
``set_transparent``, ``update_slot_borders``, ``set_compare_state``), so the
main window keeps every preview in sync through one loop and this panel can be
docked or torn off without any extra plumbing.

The bar is deliberately passive: slot/transparent/compare clicks are
dispatched to the owning window (or the shared colour session), while the
SV-lock button only reports its click through ``svLockToggled`` — the window
wires that button to its own ``toggle_sv_lock`` so a click is never applied
twice.
"""

from __future__ import annotations

import math

from PyQt6.QtCore import QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from core.color_modules import bar_elements
from ui import color_compare as _cmp
from ui.color_context_menu import show_color_context_menu
from ui.color_session import (
    request_compare_revert,
    request_slot,
    request_transparent,
    session_of,
)
from ui.ringless_mode import RINGLESS_ACTIVE_BORDER, RINGLESS_INACTIVE_BORDER
from ui.panels.transitions import PulseAnimator
from ui.transparent_swatch import TransparentTile
from ui.widgets.color_value_readout import ColorValueReadout
from ui.widgets.picker_icon_button import PickerIconButton

_BAR_HEIGHT = 36
_MIN_WIDTH = 180


class _SwatchStrip(QWidget):
    """Paint + hit-test the fg/bg swatches, compare crescent and tile."""

    def __init__(self, panel: "SwatchBarPanel") -> None:
        super().__init__(panel)
        self._panel = panel
        self._parent = panel.owner
        self._scale = 1.0
        self._bar_height = _BAR_HEIGHT
        self._swatch_shape = "circle"
        self._swatch_radius = 3.5
        self.fg_color = QColor(255, 255, 255)
        self.bg_color = QColor(128, 128, 128)
        self.fg_transparent = False
        self.bg_transparent = False
        self.active_slot = "fg"
        self.active_border_color = QColor(RINGLESS_ACTIVE_BORDER)
        self.inactive_border_color = QColor(RINGLESS_INACTIVE_BORDER)
        self._compare = _cmp.CompareAnimator(self)
        self._pulse = PulseAnimator(self)
        self._trans_tile = TransparentTile(self)
        self._trans_tile.clicked.connect(self._panel._dispatch_transparent)
        # TransparentTile reads these from its parent widget.
        self._ringless_layout = None
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._apply_metrics()

    # ── geometry ──────────────────────────────────────────────────────────

    def apply_scale(self, scale: float, bar_height: int) -> None:
        self._scale = max(0.25, float(scale))
        self._bar_height = max(24, int(bar_height))
        self._apply_metrics()

    def _apply_metrics(self) -> None:
        cfg = getattr(self._parent, "cfg", None) or {}
        self._wide_foreground = bool(cfg.get("swatchBarWideForeground", False))
        flags = bar_elements(cfg)
        self._show_bg = flags["showBackground"]
        self._show_tile = flags["showTransparent"]
        self._trans_tile.setVisible(self._show_tile)
        self.setMinimumSize(self.minimumSizeHint())
        self.setMaximumSize(self.sizeHint())
        self._sync_tile_geometry()
        self.updateGeometry()
        self.update()

    def _metrics_for(self, height: float) -> tuple[float, float, float]:
        """Return ``(pad, size, gap)`` for a strip of *height* px."""
        s = self._scale
        pad = max(1.0, float(round(2.0 * s)))
        gap = max(2.0, float(round(3.0 * s)))
        size = max(8.0, float(height) - 2.0 * pad)
        return pad, size, gap

    def _hint_size(self, wide: bool) -> QSize:
        pad, size, gap = self._metrics_for(float(self._bar_height))
        width = pad * 2.0 + size * (2 if wide else 1) + (size + gap) * (self._show_bg + self._show_tile)
        return QSize(max(1, int(math.ceil(width))), self._bar_height)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return self._hint_size(self._wide_foreground)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return self._hint_size(False)

    def _swatch_rects(self) -> tuple[QRectF, QRectF, QRectF]:
        height = float(self.height() if self.height() > 0 else self._bar_height)
        pad, size, gap = self._metrics_for(height)
        # Hidden controls reserve neither space nor a mouse target.
        end = self.width() - pad
        tile = QRectF(end - size, pad, size, size) if self._show_tile else QRectF()
        if self._show_tile:
            end -= size + gap
        bg = QRectF(end - size, pad, size, size) if self._show_bg else QRectF()
        if self._show_bg:
            end -= size + gap
        fg = QRectF(pad, pad, end - pad, size)
        return fg, bg, tile

    def _sync_tile_geometry(self) -> None:
        if not self._show_tile:
            return
        _fg, _bg, tile = self._swatch_rects()
        self._trans_tile.setGeometry(
            int(round(tile.x())), int(round(tile.y())),
            max(1, int(round(tile.width()))), max(1, int(round(tile.height()))),
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._sync_tile_geometry()
        super().resizeEvent(event)

    # ── broadcast API (mirrors ColorPreviewBox) ───────────────────────────

    def set_colors(self, fg: QColor, bg: QColor) -> None:
        self.fg_color = QColor(fg)
        self.bg_color = QColor(bg)
        self.update()

    def set_transparent(self, slot: str, transparent: bool) -> None:
        setattr(self, f"{slot}_transparent", bool(transparent))
        if slot == self.active_slot and transparent:
            self._compare.set_state(self._compare.color, False, animate=False)
        self.update()
        self._trans_tile.update()

    def update_slot_borders(self, active_slot: str) -> None:
        self.active_slot = "bg" if active_slot == "bg" else "fg"
        self.update()
        self._trans_tile.update()

    def trigger_pulse(
        self,
        slot: str | None = None,
        color: QColor | str | None = None,
        *,
        duration_ms: int = 140,
    ) -> bool:
        target_slot = slot if slot in ("fg", "bg") else self.active_slot
        pulse_color = color if color is not None else self.active_border_color
        return self._pulse.trigger(pulse_color, duration_ms=duration_ms, slot=target_slot)

    def set_compare_state(
        self, color: QColor | None, active: bool, *, animate: bool = True,
    ) -> None:
        transparent = (self.fg_transparent if self.active_slot == "fg"
                       else self.bg_transparent)
        self._compare.set_state(color, bool(active and not transparent),
                                animate=animate)

    def set_theme_colors(
        self, active_border, inactive_border, swatch_shape: str | None = None,
    ) -> None:
        self.active_border_color = QColor(active_border)
        self.inactive_border_color = QColor(inactive_border)
        if swatch_shape in ("circle", "square"):
            self._swatch_shape = swatch_shape
            self._trans_tile.set_sharp_corners(swatch_shape == "square")
        self.update()
        self._trans_tile.update()

    def apply_theme(
        self,
        *,
        scale: float,
        swatch_shape: str | None,
        corner_radius: float | None,
    ) -> None:
        self._scale = max(0.25, float(scale))
        if swatch_shape in ("circle", "square"):
            self._swatch_shape = swatch_shape
            self._trans_tile.set_sharp_corners(swatch_shape == "square")
        if corner_radius is not None:
            self._swatch_radius = max(0.0, float(corner_radius))
        self.update()

    # ── hit-testing ───────────────────────────────────────────────────────

    def _active_rect(self) -> QRectF:
        fg, bg, _tile = self._swatch_rects()
        return fg if self.active_slot == "fg" else bg

    def _is_active_transparent(self) -> bool:
        return (self.fg_transparent if self.active_slot == "fg"
                else self.bg_transparent)

    def _compare_hit(self, x: float, y: float) -> bool:
        if (self._is_active_transparent() or not self._compare.active
                or self._compare.color is None):
            return False
        return _cmp.hit_test_rect_compare(
            x, y, self._active_rect(), self._compare.progress)

    def _slot_at(self, x: float, y: float) -> str | None:
        fg, bg, _tile = self._swatch_rects()
        fg_hit = fg.contains(x, y)
        bg_hit = bg.contains(x, y)
        if self.active_slot == "fg":
            return "fg" if fg_hit else ("bg" if bg_hit else None)
        return "bg" if bg_hit else ("fg" if fg_hit else None)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        pos = event.position()
        self._compare.set_hovered(self._compare_hit(pos.x(), pos.y()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._compare.set_hovered(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        pos = event.position()
        x, y = pos.x(), pos.y()
        if self._compare_hit(x, y):
            if event.button() == Qt.MouseButton.LeftButton:
                self._panel._dispatch_compare_revert()
            elif (event.button() == Qt.MouseButton.RightButton
                    and self._compare.color is not None):
                show_color_context_menu(self, self._compare.color)
            event.accept()
            return
        slot = self._slot_at(x, y)
        if slot is not None:
            if event.button() == Qt.MouseButton.LeftButton:
                self._panel._dispatch_slot(slot)
            elif event.button() == Qt.MouseButton.RightButton:
                color = self.fg_color if slot == "fg" else self.bg_color
                show_color_context_menu(self, color)
        event.accept()

    # ── painting ──────────────────────────────────────────────────────────

    def _paint_swatch(
        self, painter: QPainter, rect: QRectF, color: QColor, active: bool,
    ) -> None:
        radius = 1.0 if self._swatch_shape == "square" else self._swatch_radius
        bw = 2.0 if active else 1.0
        inner = rect.adjusted(bw / 2.0, bw / 2.0, -bw / 2.0, -bw / 2.0)
        if inner.width() <= 0 or inner.height() <= 0:
            return
        if active and self._compare.visible:
            _cmp.paint_rect_compare(
                painter, inner, radius, color,
                self._compare.color, self._compare.progress,
                self._compare.hovered,
            )
        else:
            path = QPainterPath()
            path.addRoundedRect(inner, radius, radius)
            painter.fillPath(path, QBrush(color))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        border = (self.active_border_color if active
                  else self.inactive_border_color)
        painter.setPen(QPen(border, bw))
        painter.drawRoundedRect(inner, radius, radius)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            fg_rect, bg_rect, _tile = self._swatch_rects()
            fg_active = self.active_slot == "fg" and not self.fg_transparent
            bg_active = self.active_slot == "bg" and not self.bg_transparent
            # Paint the background swatch first so the active one reads on top.
            self._paint_swatch(painter, bg_rect, self.bg_color, bg_active)
            self._paint_swatch(painter, fg_rect, self.fg_color, fg_active)
            if self._pulse.active and self._pulse.strength > 0.01:
                s = self._pulse.strength
                slot = self._pulse.slot if self._pulse.slot in ("fg", "bg") else self.active_slot
                target = fg_rect if slot == "fg" else bg_rect
                if target.isValid() and target.width() > 0 and target.height() > 0:
                    radius = 1.0 if self._swatch_shape == "square" else self._swatch_radius
                    c = QColor(self._pulse.color or self.active_border_color)
                    c.setAlpha(int(round(225 * s)))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(c, 1.5 + 1.5 * s))
                    painter.drawRoundedRect(target.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        finally:
            painter.end()


class SwatchBarPanel(QWidget):
    """Compact single-row fg/bg swatch bar, dockable and floatable."""

    #: The inline SV-lock button was clicked. Carries the new checked state.
    svLockToggled = pyqtSignal(bool)

    def __init__(self, owner=None, parent=None) -> None:
        super().__init__(parent)
        self.owner = owner
        # Legacy host attribute used by the shared context-menu resolver.
        self._parent = owner
        self._scale = 1.0
        self._bar_height = _BAR_HEIGHT
        self._active_border_color = QColor(RINGLESS_ACTIVE_BORDER)
        self._inactive_border_color = QColor(RINGLESS_INACTIVE_BORDER)
        self._swatch_shape = "circle"
        self._corner_radius = 3.5

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)

        self._strip = _SwatchStrip(self)
        # A change in channel digits must not shift the swatches under the cursor.
        self.readout = ColorValueReadout(self, reserve_digits=True)
        self._show_readout = True
        self.readout.layoutMetricsChanged.connect(self._fit_readout)
        self.btn_sv_lock = PickerIconButton(
            "", self, icon_kind="lock:sv", circular=True)
        self.btn_sv_lock.setCheckable(True)
        self.btn_sv_lock.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_sv_lock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sv_lock.clicked.connect(self._on_sv_lock_clicked)

        self._layout.addWidget(self._strip, 0, Qt.AlignmentFlag.AlignVCenter)
        self._layout.addStretch(1)
        self._layout.addWidget(self.readout, 0, Qt.AlignmentFlag.AlignVCenter)
        self._layout.addWidget(
            self.btn_sv_lock, 0, Qt.AlignmentFlag.AlignVCenter)

        self._apply_scale(self._scale)

    # ── dispatch ──────────────────────────────────────────────────────────

    def _session(self):
        owner = self.owner
        own = getattr(owner, "color_session", None) if owner is not None else None
        if own is not None:
            return own
        return session_of(self)

    def _dispatch_slot(self, slot: str) -> None:
        name = "select_bg_slot" if slot == "bg" else "select_fg_slot"
        handler = getattr(self.owner, name, None)
        if callable(handler):
            handler()
            return
        session = self._session()
        if session is not None:
            select = getattr(session, "select_slot", None)
            if callable(select):
                select(slot)
                return
            request = getattr(session, "request_slot", None)
            if callable(request):
                request(slot)
                return
        request_slot(self._strip, slot)

    def _dispatch_transparent(self) -> None:
        handler = getattr(self.owner, "set_active_transparent", None)
        if callable(handler):
            handler()
            return
        session = self._session()
        if session is not None:
            request = getattr(session, "request_transparent", None)
            if callable(request):
                request()
                return
        request_transparent(self._strip)

    def _dispatch_compare_revert(self) -> None:
        handler = getattr(self.owner, "revert_to_compare_color", None)
        if callable(handler):
            handler()
            return
        session = self._session()
        if session is not None:
            request = getattr(session, "request_compare_revert", None)
            if callable(request):
                request()
                return
        request_compare_revert(self._strip)

    def _on_sv_lock_clicked(self, _checked: bool = False) -> None:
        self.svLockToggled.emit(bool(self.btn_sv_lock.isChecked()))

    # ── broadcast API (compatible with ColorPreviewBox) ───────────────────

    def set_colors(self, fg: QColor, bg: QColor) -> None:
        self._strip.set_colors(fg, bg)

    def set_transparent(self, slot: str, transparent: bool) -> None:
        self._strip.set_transparent(slot, transparent)

    def update_slot_borders(self, active_slot: str) -> None:
        self._strip.update_slot_borders(active_slot)

    def set_compare_state(
        self, color: QColor | None, active: bool, *, animate: bool = True,
    ) -> None:
        cfg = getattr(self.owner, "cfg", None) or {}
        self._strip.set_compare_state(color, active and bar_elements(cfg)["showColorCompare"], animate=animate)

    def set_theme_colors(
        self, active_border, inactive_border, swatch_shape: str | None = None,
    ) -> None:
        self._active_border_color = QColor(active_border)
        self._inactive_border_color = QColor(inactive_border)
        self._strip.set_theme_colors(
            self._active_border_color, self._inactive_border_color,
            swatch_shape)
        if swatch_shape in ("circle", "square"):
            self._swatch_shape = swatch_shape

    def trigger_pulse(
        self,
        slot: str | None = None,
        color: QColor | str | None = None,
        *,
        duration_ms: int = 140,
    ) -> bool:
        """Forward a decaying swatch pulse to the inner strip."""
        return self._strip.trigger_pulse(slot=slot, color=color, duration_ms=duration_ms)

    def set_sv_lock_state(self, enabled: bool, tooltip: str = "") -> None:
        self.btn_sv_lock.blockSignals(True)
        try:
            self.btn_sv_lock.setChecked(bool(enabled))
        finally:
            self.btn_sv_lock.blockSignals(False)
        if tooltip:
            self.btn_sv_lock.setToolTip(tooltip)
        self.btn_sv_lock.update()

    def set_controls_visibility(
        self, *, show_sv_lock: bool, show_readout: bool,
    ) -> None:
        self.btn_sv_lock.setVisible(bool(show_sv_lock))
        self._show_readout = bool(show_readout)
        self._fit_readout()
        self.updateGeometry()

    def _fit_readout(self) -> None:
        # Reserve both square controls and the lock before fitting the text.
        margins = self._layout.contentsMargins()
        reserved = margins.left() + margins.right()
        if not self.btn_sv_lock.isHidden():
            reserved += self.btn_sv_lock.width() + self._layout.spacing()
        self.setMinimumWidth(max(_MIN_WIDTH, reserved + self._strip.minimumWidth()))
        if not self._show_readout:
            self.readout.hide()
            return
        available = self.width() - reserved - self._layout.spacing()
        size = self.readout.fit_width(available - self._strip.maximumWidth())
        if size is None:
            size = self.readout.fit_width(available - self._strip.minimumWidth())
        if size is not None:
            self.readout.setFixedWidth(size.width())
        self.readout.setVisible(size is not None)

    def resizeEvent(self, event) -> None:
        self._fit_readout()
        super().resizeEvent(event)

    # ── theme / scale ─────────────────────────────────────────────────────

    def _apply_scale(self, scale: float) -> None:
        self._scale = max(0.25, float(scale))
        self._bar_height = max(32, int(round(_BAR_HEIGHT * self._scale)))
        margin = max(0, int(round(4.0 * self._scale)))
        self._layout.setContentsMargins(margin, 0, margin, 0)
        self._layout.setSpacing(max(2, int(round(6.0 * self._scale))))
        self._strip.apply_scale(self._scale, self._bar_height)
        button_side = max(16, int(round(24.0 * self._scale)))
        self.btn_sv_lock.setFixedSize(button_side, button_side)
        self.setFixedHeight(self._bar_height)
        self._fit_readout()
        self.updateGeometry()

    def apply_scale_and_theme(
        self,
        *,
        scale: float,
        bg: str,
        bar_bg: str,
        text: str,
        border: str,
        active_border,
        inactive_border,
        swatch_shape: str | None = None,
        corner_radius: float | None = None,
    ) -> None:
        """Apply the window theme, matching the picker readout/button chrome."""
        self._apply_scale(scale)
        self._active_border_color = QColor(active_border)
        self._inactive_border_color = QColor(inactive_border)
        if swatch_shape in ("circle", "square"):
            self._swatch_shape = swatch_shape
        if corner_radius is not None:
            self._corner_radius = max(0.0, float(corner_radius))

        self._strip.set_theme_colors(
            self._active_border_color, self._inactive_border_color,
            self._swatch_shape)
        self._strip.apply_theme(
            scale=self._scale,
            swatch_shape=self._swatch_shape,
            corner_radius=self._corner_radius,
        )

        is_sharp = self._corner_radius <= 0.5
        self.readout.set_theme(
            bg=bg,
            bar_bg=bar_bg,
            text=text,
            border=border,
            scale=self._scale,
            corner_radius=self._corner_radius,
            chip_radius=0.5 if is_sharp else 1.5,
        )

        self.btn_sv_lock.set_circle_theme(
            bg=bg,
            bar_bg=bar_bg,
            fg=text,
            hover_fg=text,
            border=border,
        )
        self.updateGeometry()
        self.update()

    # ── size ──────────────────────────────────────────────────────────────

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        hint = self._layout.sizeHint()
        return QSize(max(_MIN_WIDTH, int(hint.width())), self._bar_height)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return QSize(_MIN_WIDTH, self._bar_height)
