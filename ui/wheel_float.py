"""Decorations for a wheel module in a floating window or a separate dock."""

from __future__ import annotations

from PyQt6.QtCore import QSignalBlocker, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from core.color_modules import picker_config
from ui import preview_clearance
from ui.color_preview_box import ColorPreviewBox
from ui.panels import wheel_elements
from ui.ringless_mode import RINGLESS_ACTIVE_BORDER
from ui.widgets.color_value_readout import (
    ColorValueReadout,
    place_readout_beside_buttons,
)
from ui.widgets.picker_icon_button import PickerIconButton
from ui.window.color_updates import display_hsv
from ui.window_layout import resolve_picker_geometry


class FloatingWheelPage(QWidget):
    """Wrap one live wheel. Its host owns tabs, groups and face switching.

    Pass ``floating=False`` for a separate dock with the same decorations
    but docked element defaults. ``take_panel()`` returns the original panel.
    """

    # Fill the panel frame instead of leaving a stretch below the wheel.
    fill_holder = True

    def __init__(self, panel, owner, parent=None, panel_id: str | None = None,
                 *, floating: bool = True):
        super().__init__(parent)
        self.panel = panel
        self.owner = owner
        self.panel_id = panel_id or f"wheel.{getattr(panel, 'key', 'hsv')}"
        self.is_floating_wheel_page = floating
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(panel)
        panel.show()

        self.preview = ColorPreviewBox(self)
        # Use the main preview until the host supplies its own chrome. Later
        # colour/visibility refreshes must not overwrite that theme.
        source = getattr(owner, "preview_box", None)
        self.preview.set_theme_colors(
            getattr(source, "active_border_color", RINGLESS_ACTIVE_BORDER),
            getattr(source, "inactive_border_color", "#888888"),
            swatch_shape=getattr(source, "_swatch_shape", "circle"),
        )
        session = getattr(owner, "color_session", None)
        if session is not None:
            self.preview._color_session = session
            panel.wheel._color_session = session

        self.sv_lock_btn = PickerIconButton("", self, icon_kind="lock:sv", circular=True)
        self.sv_lock_btn.setCheckable(True)
        self.sv_lock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sv_lock_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        toggle_sv = getattr(owner, "toggle_sv_lock", None)
        if callable(toggle_sv):
            self.sv_lock_btn.clicked.connect(toggle_sv)

        self.readout = ColorValueReadout(self)
        on_mode = getattr(owner, "_on_readout_mode_changed", None)
        if callable(on_mode):
            self.readout.modeChanged.connect(on_mode)
        on_input = getattr(owner, "_on_readout_color_input", None)
        if callable(on_input):
            self.readout.colorInputSubmitted.connect(on_input)
        self.readout.layoutMetricsChanged.connect(self._place_overlays)

        self.apply_visibility_defaults()
        self.apply_chrome(getattr(owner, "_floating_chrome", None))

    def sizeHint(self):
        from PyQt6.QtCore import QSize, Qt
        from PyQt6.QtWidgets import QHBoxLayout, QSplitter

        if not self.is_floating_wheel_page:
            cur = self.parentWidget()
            in_horizontal = False
            host_width = 0
            while cur is not None:
                if isinstance(cur, QSplitter) and cur.orientation() == Qt.Orientation.Horizontal:
                    in_horizontal = True
                    break
                if isinstance(cur.layout(), QHBoxLayout):
                    in_horizontal = True
                    break
                if getattr(cur, "column_hint", None) is not None:
                    host_width = int(cur.width())
                    break
                cur = cur.parentWidget()
            if not in_horizontal and 120 <= host_width < 600:
                return QSize(host_width, host_width)
        return self.panel.sizeHint()

    def minimumSizeHint(self):
        return self.panel.minimumSizeHint()

    def showEvent(self, event):
        super().showEvent(event)
        # A window, tab or workspace face can reveal a reused page without
        # another colour event or another call to _wrap_floating_wheel.
        self.apply_visibility_defaults()
        # Soft restore writes 8-bit RGB *after* show(). Reconcile native
        # coordinates once that call has returned, using the latest colour.
        if (self.is_floating_wheel_page
                and (getattr(self.owner, "cfg", None) or {}).get("hideWheelAffectsFloating")):
            QTimer.singleShot(0, self._sync_wheel_from_owner)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event is not None and event.oldSize().width() != event.size().width():
            self.updateGeometry()
        self._place_overlays()

    def _place_overlays(self) -> None:
        width, height = max(1, self.width()), max(1, self.height())
        cfg = getattr(self.owner, "cfg", None) or {}
        scale = float(cfg.get("uiScale", 100)) / 100.0
        margin = max(4, int(6 * scale))
        bounds = (0, 0, width, height)
        geom = resolve_picker_geometry(width, height)
        circles = [(geom.circle.x, geom.circle.y, geom.circle.radius)]
        preview_clearance.fit_preview_cluster(
            self.preview,
            picker_size=geom.size,
            title_offset=0,
            window_h=height,
            sliders_h=0,
            active_slot=getattr(self.owner, "active_slot", "fg"),
            circles=circles,
            bounds=bounds,
        )
        if self.show_swatches:
            self.preview.raise_()
        if self.show_sv_lock:
            preview_clearance.place_sv_lock_beside_preview(
                self.sv_lock_btn, self.preview, scale=scale, bounds=bounds, circles=circles)
            self.sv_lock_btn.raise_()

        left_bound = margin
        if self.preview.position_mode == "bottom-left":
            gap = max(4, round(6 * scale))
            if self.show_swatches:
                left_bound = max(left_bound, self.preview.x() + self.preview.width() + gap)
            if self.show_sv_lock:
                left_bound = max(left_bound, self.sv_lock_btn.x() + self.sv_lock_btn.width() + gap)
        place_readout_beside_buttons(
            self.readout,
            enabled=self.show_readout,
            pane_w=width,
            pane_h=height,
            right_bound=width - margin,
            left_bound=left_bound,
            align_with_buttons=False,
            margin=margin,
            scale=scale,
            use_pill_backdrop=False,
        )

    def apply_visibility_defaults(self) -> None:
        """Re-read this wheel's elements after a settings or workspace change."""
        elements = wheel_elements.resolve(
            getattr(self.owner, "cfg", None) or {}, self.panel_id,
            floating=self.is_floating_wheel_page)
        self.show_swatches = elements["showPickerSwatches"]
        self.show_sv_lock = elements["showSvLockButton"]
        self.show_readout = elements["showColorValueReadout"]
        self.preview.set_compare_enabled(elements["showColorCompare"])
        self.preview.setVisible(self.show_swatches)
        self.sv_lock_btn.setVisible(self.show_sv_lock)
        self.sync_from_owner()

    def _sync_wheel_from_owner(self) -> None:
        sync = getattr(self.owner, "_sync_wheel_page", None)
        if callable(sync) and self.panel.parentWidget() is self:
            sync(getattr(self.panel, "wheel", None))

    def sync_from_owner(self) -> None:
        """Refresh the actual picker as well as its swatches and readout."""
        source = getattr(self.owner, "preview_box", None)
        cfg = getattr(self.owner, "cfg", {}) or {}
        cfg = picker_config(cfg, self.panel_id)
        self.preview.position_mode = cfg.get("previewBoxPosition", "top-left")
        if source is not None:
            self.preview.set_colors(QColor(source.fg_color), QColor(source.bg_color))
            self.preview.set_transparent("fg", bool(source.fg_transparent))
            self.preview.set_transparent("bg", bool(source.bg_transparent))
        # The main preview can hide comparison independently of this wheel.
        slot = getattr(self.owner, "active_slot", "fg")
        self.preview.update_slot_borders(slot)
        compare = getattr(self.owner, "color_compare", None)
        if compare is not None:
            self.preview.set_compare_state(*compare.get_slot_compare(slot), animate=False)
        self.readout.set_mode(cfg.get("colorValueReadoutMode", "rgb"), emit=False)
        color = getattr(getattr(self.owner, "color_state", None), "current", None)
        if color is not None:
            self._sync_wheel_from_owner()
            self.readout.set_color(color, display_hsv(self.owner, color))
        self.sync_sv_lock(place=False)
        self._place_overlays()

    def sync_sv_lock(self, *, place: bool = True) -> None:
        sv_lock = getattr(self.owner, "sv_lock", None)
        with QSignalBlocker(self.sv_lock_btn):
            self.sv_lock_btn.setChecked(bool(getattr(sv_lock, "enabled", False)))
        owner_btn = getattr(self.owner, "btn_sv_lock", None)
        if owner_btn is not None:
            self.sv_lock_btn.setToolTip(owner_btn.toolTip())
        if place and self.show_sv_lock:
            self._place_overlays()

    def apply_chrome(self, chrome) -> None:
        if chrome is None:
            return
        scale = max(0.5, float(getattr(chrome, "scale", 1.0) or 1.0))
        inactive = getattr(chrome, "swatch_inactive_border", "") or chrome.border_color
        shape = getattr(chrome, "swatch_shape", "circle") or "circle"
        self.preview.set_theme_colors(
            RINGLESS_ACTIVE_BORDER, inactive, swatch_shape=shape,
        )
        wheel = getattr(self.panel, "wheel", None)
        if wheel is not None and hasattr(wheel, "set_visual_theme"):
            wheel.set_visual_theme(
                wheel_style=getattr(chrome, "wheel_style", "default") or "default",
                ring_border_color=getattr(chrome, "wheel_ring_border", None) or None,
                slice_border_color=getattr(chrome, "wheel_slice_border", None) or None,
            )
        btn_bg = getattr(chrome, "mode_btn_bg", "") or chrome.bar_bg
        btn_fg = getattr(chrome, "mode_btn_fg", "") or getattr(chrome, "bar_text", "") or chrome.text
        self.sv_lock_btn.set_circle_theme(
            bg=chrome.background,
            bar_bg=btn_bg,
            fg=btn_fg,
            hover_fg=chrome.text,
            border=getattr(chrome, "mode_btn_border", "") or chrome.border_color,
            accent_border=getattr(chrome, "tab_accent_border", "") or "#5a94e2",
        )
        is_sharp_ps = getattr(chrome, "tab_style", "default") == "ps"
        self.readout.set_theme(
            bg=chrome.background,
            bar_bg=btn_bg,
            text=chrome.text,
            border=chrome.border_color,
            scale=scale,
            corner_radius=0.0 if is_sharp_ps else 3.5,
            chip_radius=0.5 if is_sharp_ps else 1.5,
        )
        self._place_overlays()

    def take_panel(self):
        """Hand the wheel panel back before this wrapper is discarded."""
        if self.panel.parentWidget() is self:
            self.layout().removeWidget(self.panel)
            self.panel.setParent(None)
        return self.panel
