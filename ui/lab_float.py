"""Independent LAB visualizers for floating windows and main-window docks."""

from __future__ import annotations

from PyQt6.QtCore import QSize
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from core.color_modules import PICKER_OPTIONS, picker_config
from ui import preview_clearance
from ui.color_preview_box import ColorPreviewBox
from ui.lab_visualizer import LabSlider, LabSquare
from ui.panels import registry
from ui.ringless_mode import RINGLESS_ACTIVE_BORDER
from ui.widgets.color_value_readout import (
    ColorValueReadout,
    place_readout_beside_buttons,
)
from ui.window_layout import resolve_picker_geometry

LAB_FLOAT_ID = registry.LAB_FLOAT_ID  # compatibility for the original tear-off
LAB_SWATCH_KEYS = {
    LAB_FLOAT_ID: "floatingLabSwatches",
    registry.OKLAB_FLOAT_ID: "floatingOKLabSwatches",
}


class _PageLabSquare(LabSquare):
    """Make plane drags participate in the same session as the L slider."""

    def _begin_press(self, pos, on_point):
        session = getattr(self, "_color_session", None)
        if session is not None and not self.dragging:
            session.begin_interaction()
        super()._begin_press(pos, on_point)

    def end_drag(self):
        if not self.dragging:  # a hide or lost-release recovery already ended it
            return
        session = getattr(self, "_color_session", None)
        if session is not None:
            session.end_interaction()
        super().end_drag()


class FloatingLabPage(QWidget):
    """One canvas and its controls; a dock never borrows a floating page."""

    fill_holder = True

    def __init__(self, owner, parent=None, *, pid=None, floating=True):
        super().__init__(parent)
        self.owner = owner
        self.is_floating_lab_page = floating
        self._sync_after_drag = False
        # An unqualified tear-off follows the main page. Workspace cards
        # always have a concrete mode, even when displaying a hidden face.
        self.panel_id = pid or LAB_FLOAT_ID
        self._locked_mode = registry.lab_panel_mode(pid if floating else self.panel_id)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        self.lab_square = _PageLabSquare(self)
        self.lab_square.setSizePolicy(QSizePolicy.Policy.Expanding,
                                      QSizePolicy.Policy.Expanding)
        session = getattr(owner, "color_session", None)
        if session is not None:
            self.lab_square._color_session = session
        box.addWidget(self.lab_square, 1)

        cfg = getattr(owner, "cfg", {}) or {}
        self._scale = float(cfg.get("uiScale", 100)) / 100.0
        self.lab_slider = LabSlider(self)
        self.lab_slider.setFixedWidth(max(14, round(18 * self._scale)))
        self.lab_slider.lightnessChanged.connect(self._on_lightness)
        if session is not None:
            self.lab_slider.interactionStarted.connect(session.begin_interaction)
            self.lab_slider.interactionFinished.connect(session.end_interaction)
        self.lab_slider.interactionFinished.connect(self._on_interaction_finished)
        self.lab_square.interactionFinished.connect(self._on_interaction_finished)
        box.addWidget(self.lab_slider)
        self.lab_square.planeGeometryChanged.connect(self._align_lab_slider)
        self.lab_square.colorChanged.connect(self._on_color_changed)

        self.preview = ColorPreviewBox(self)
        if session is not None:
            self.preview._color_session = session
        source = getattr(owner, "preview_box", None)
        self.preview.set_theme_colors(
            getattr(source, "active_border_color", RINGLESS_ACTIVE_BORDER),
            getattr(source, "inactive_border_color", "#888888"),
            swatch_shape=getattr(source, "_swatch_shape", "circle"))
        swatch_key = LAB_SWATCH_KEYS[self.panel_id] if floating else "showPickerSwatches"
        self.show_swatches = bool(cfg.get(swatch_key, True))
        self.readout = ColorValueReadout(self, pill_backdrop=False)
        on_mode = getattr(owner, "_on_readout_mode_changed", None)
        if callable(on_mode):
            self.readout.modeChanged.connect(on_mode)
        self.readout.layoutMetricsChanged.connect(self._place_overlays)
        self.sync_lab_settings()
        self._sync_lab_from_owner()
        self.sync_from_owner()
        self.apply_chrome(getattr(owner, "_floating_chrome", None))

    def _square_side_hint(self) -> int:
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QHBoxLayout, QSplitter

        width = int(self.width())
        if not self.is_floating_lab_page:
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
                return host_width
        if width < 120 and self.parentWidget() is not None:
            parent_w = int(self.parentWidget().width())
            if 120 <= parent_w < 600:
                width = parent_w
        return width if 120 <= width < 600 else 220

    def sizeHint(self):
        # The raw painting surface has no layout and reports (-1, -1). A
        # mixed window needs an actual row height, just like a wheel page.
        side = self._square_side_hint()
        return QSize(side, side)

    def minimumSizeHint(self):
        return QSize(120, 120)

    def showEvent(self, event):
        super().showEvent(event)
        # Tabs, flips and reparenting can reveal a cached page without a
        # fresh colour event. Restore native coordinates, not 8-bit RGB.
        self.sync_lab_settings()
        self._sync_lab_from_owner()
        self.sync_from_owner()

    def hideEvent(self, event):
        # A tab switch can swallow the release. Balance the shared session
        # before parking the controls, or future colour writes stay deferred.
        for control in (self.lab_square, self.lab_slider):
            if control.dragging:
                control.mouseReleaseEvent(None)
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event is not None and event.oldSize().width() != event.size().width():
            self.updateGeometry()
        self._place_overlays()

    def _align_lab_slider(self) -> None:
        try:
            _gap, _x, y, size = self.lab_square.plane_geometry()
            if size > 0:
                self.lab_slider.set_track_band(y, size)
        except RuntimeError:  # Qt can already have retired a hidden dock.
            return

    def _place_overlays(self) -> None:
        width = max(1, self.width())
        height = max(1, self.height())
        lab_w = max(1, self.lab_square.width())
        if self.lab_square.width() <= 1 and self.lab_slider.isHidden():
            lab_w = width
        picker_size = resolve_picker_geometry(lab_w, height).size
        circles = []
        if (getattr(self.lab_square, "shape", "") == "disc"
                and self.lab_square.width() > 0):
            try:
                dcx, dcy, radius = self.lab_square._disc_metrics()
            except RuntimeError:
                dcx = dcy = radius = 0.0
            if radius > 0:
                circles = [(dcx, dcy, radius)]
        preview_clearance.fit_preview_cluster(
            self.preview,
            picker_size=picker_size,
            title_offset=0,
            window_h=height,
            sliders_h=0,
            active_slot=getattr(self.owner, "active_slot", "fg"),
            circles=circles,
            bounds=(0, 0, lab_w, height),
        )
        margin = max(4, round(6 * self._scale))
        left = margin
        if self.show_swatches and self.preview.position_mode == "bottom-left":
            left = self.preview.geometry().right() + 1 + margin
        right = width - margin
        if not self.lab_slider.isHidden():
            right -= self.lab_slider.width()
        place_readout_beside_buttons(
            self.readout, enabled=self.show_readout, pane_w=width, pane_h=height,
            right_bound=right, left_bound=left, align_with_buttons=False,
            margin=margin, scale=self._scale, use_pill_backdrop=False)
        self.lab_square.set_avoid_bottom(
            0 if self.readout.isHidden() else self.readout.height() + margin)
        self._align_lab_slider()
        self.preview.raise_()

    def set_mode_locked(self, locked: bool) -> None:
        """Promote a tear-off to a workspace card, or undo that edit."""
        if not self.is_floating_lab_page:
            return
        mode = registry.lab_panel_mode(self.panel_id) if locked else None
        if self._locked_mode != mode:
            self._locked_mode = mode
            self.sync_lab_settings()
            self._sync_lab_from_owner()

    def sync_lab_settings(self) -> None:
        main = getattr(self.owner, "lab_square", None)
        cfg = getattr(self.owner, "cfg", {}) or {}
        main_mode = getattr(main, "render_mode", None) or cfg.get("visualizerMode", "lab")
        self.lab_square.set_render_mode(self._locked_mode or main_mode)
        pid = registry.lab_panel_id(self.lab_square.render_mode)
        if not registry.LAB_PANELS.keys().isdisjoint(cfg.get(PICKER_OPTIONS, {})):
            cfg = picker_config(cfg, pid)
            self.lab_square.set_shape(cfg.get("labViewShape", "square"))
            self.lab_square.set_harmony_mode(cfg.get("labHarmonyMode", "analogous"))
        else:
            self.lab_square.set_shape(getattr(main, "shape", None) or cfg.get("labViewShape", "square"))
            self.lab_square.set_harmony_mode(
                getattr(main, "harmony_mode", None) or cfg.get("labHarmonyMode", "analogous"))
        if not self.is_floating_lab_page:
            self.lab_slider.setVisible(bool(cfg.get("showLabLightnessSlider", False)))
        main_slider = getattr(self.owner, "lab_slider", None)
        if main_slider is not None and self.lab_square.render_mode == main_mode:
            self.lab_slider.set_in_gamut_range(
                getattr(main_slider, "_gamut_min", 0.0),
                getattr(main_slider, "_gamut_max", 100.0))
        else:
            # A late mount can miss the last deferred gamut update. The
            # primary bar's mask cannot be reused across colour spaces.
            color = getattr(getattr(self.owner, "color_state", None), "current", None)
            if color is not None:
                mode = self.lab_square.render_mode
                lightness, a, b = color.to(mode)
                if mode == "oklab":
                    lightness *= 100.0
                from ui.window.color_updates import lab_lightness_range
                self.lab_slider.set_in_gamut_range(*lab_lightness_range(mode, a, b, lightness))

    def _on_lightness(self, lightness) -> None:
        self.lab_square.set_lightness(lightness)

    def _on_color_changed(self, r, g, b) -> None:
        # The projection deliberately skips the source plane. Its own bar
        # must still follow a native pick that changed L.
        self.lab_slider.set_lightness(self.lab_square.L)
        callback = ("on_floating_lab_color_changed" if self.is_floating_lab_page
                    else "_on_lab_square_color_changed")
        changed = getattr(self.owner, callback, None)
        if callable(changed):
            changed(self.lab_square, r, g, b)

    def _on_interaction_finished(self) -> None:
        if self._sync_after_drag:
            self._sync_lab_from_owner()
        finished = getattr(self.owner, "on_interaction_finished", None)
        if callable(finished):
            finished()

    def _sync_lab_from_owner(self) -> None:
        if not self.lab_square.dragging and not self.lab_slider.dragging:
            self._sync_after_drag = False
            from ui.window.lab_pages import sync_lab_color
            sync_lab_color(self.owner, self)

    def sync_from_owner(self) -> None:
        source = getattr(self.owner, "preview_box", None)
        cfg = getattr(self.owner, "cfg", {}) or {}
        cfg = picker_config(cfg, registry.lab_panel_id(self.lab_square.render_mode))
        self.preview.position_mode = cfg.get("previewBoxPosition", "top-left")
        if not self.is_floating_lab_page:
            self.show_swatches = bool(cfg.get("showPickerSwatches", True))
        self.preview.setVisible(self.show_swatches)
        if source is not None:
            self.preview.set_colors(QColor(source.fg_color), QColor(source.bg_color))
            self.preview.set_transparent("fg", bool(source.fg_transparent))
            self.preview.set_transparent("bg", bool(source.bg_transparent))
        self.preview.update_slot_borders(getattr(self.owner, "active_slot", "fg"))
        # The active wheel can hide comparison without disabling other views.
        self.preview.set_compare_enabled(cfg.get("showColorCompare", True))
        compare = getattr(self.owner, "color_compare", None)
        if compare is not None:
            self.preview.set_compare_state(*compare.get_slot_compare(self.preview.active_slot), animate=False)
        self.show_readout = bool(cfg.get("showColorValueReadout", True))
        self.readout.set_mode(cfg.get("colorValueReadoutMode", "rgb"), emit=False)
        color = getattr(getattr(self.owner, "color_state", None), "current", None)
        if color is not None:
            from ui.window.color_updates import display_hsv
            self.readout.set_color(color, display_hsv(self.owner, color))
        self._place_overlays()

    def set_show_swatches(self, visible: bool, remember: bool = True) -> None:
        self.show_swatches = bool(visible)
        self.preview.setVisible(self.show_swatches)
        cfg = getattr(self.owner, "cfg", None)
        if remember and self.is_floating_lab_page and cfg is not None:
            cfg[LAB_SWATCH_KEYS[self.panel_id]] = self.show_swatches
            save = getattr(self.owner, "_schedule_module_config_save", None)
            if callable(save):
                save()
        self._place_overlays()

    def apply_chrome(self, chrome) -> None:
        if chrome is None:
            return
        self._scale = max(0.5, float(getattr(chrome, "scale", 1.0) or 1.0))
        self.lab_slider.setFixedWidth(max(14, round(18 * self._scale)))
        inactive = getattr(chrome, "swatch_inactive_border", "") or chrome.border_color
        shape = getattr(chrome, "swatch_shape", "circle") or "circle"
        self.preview.set_theme_colors(
            RINGLESS_ACTIVE_BORDER, inactive, swatch_shape=shape,
        )
        if hasattr(self.lab_slider, "set_border_theme"):
            self.lab_slider.set_border_theme(
                border_w=int(getattr(chrome, "groove_border_w", 0) or 0),
                border_color=getattr(chrome, "groove_border_color", "") or "#888888",
                inner_w=int(getattr(chrome, "groove_inner_border_w", 0) or 0),
                inner_color=getattr(chrome, "groove_inner_border_color", "") or "#ffffff",
            )
        sharp = getattr(chrome, "tab_style", "default") == "ps"
        self.readout.set_theme(
            bg=chrome.background, bar_bg=getattr(chrome, "mode_btn_bg", "") or chrome.bar_bg,
            text=chrome.text, border=chrome.border_color, scale=self._scale,
            corner_radius=0.0 if sharp else 3.5, chip_radius=0.5 if sharp else 1.5)
        self._place_overlays()
