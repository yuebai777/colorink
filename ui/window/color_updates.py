"""Colour projection, slider updates and gradient/LAB-gamut refresh.

Extracted from ``ui.main_window``: everything that fans a unified Color out to
the sliders/wheel/LAB visualizer and keeps the slider grooves and gamut masks
in sync.
"""

import colorsys
import weakref
from functools import lru_cache

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.color_conversions import (
    OklchPosition,
    clamp_rgb,
    find_max_oklch_c,
    lab_to_rgb,
    map_oklch_to_gamut,
    oklab_to_rgb,
    oklch_lightness_range,
    oklch_to_rgb,
    rgb_to_hsl,
    rgb_to_lab,
    rgb_to_oklab,
    rgb_to_oklch,
    rgb_to_vhsv,
    vhsv_to_rgb,
)
from core import config
from core.color_groups import ColorGroupsStore
from core.color_modules import (
    SLIDER_CHANNELS,
    slider_channel_visibility,
    slider_panel_group,
)
from ui.color_history import ColorHistoryWidget
from ui.panels import registry as _panel_registry
from ui.color_mixer import ColorMixerWidget
from ui.color_model import Color
from ui.color_wheel import ColorWheel, hsv_to_rgb, rgb_to_hsv
from ui.widgets import GradientSlider, SliderValueLabel
from ui.window.lab_pages import standalone_lab_pages, sync_lab_color
from ui.window.module_defs import _C_FRACTION_STEPS, _C_SCALE, _C_SLIDER_MAX
from ui.window.picker_elements import decorated_wheels

_HUE_CHANNELS = {
    "HSV": ("H_hsv", "S_hsv", "V_hsv"),
    "VHSV": ("H_vhsv", "S_vhsv", "V_vhsv"),
    "HSL": ("H_hsl", "L_hsl", "S_hsl"),
}

_HUE_RAINBOW_STOPS_RAW = (
    (0.0, (255, 0, 0)),
    (0.17, (255, 255, 0)),
    (0.33, (0, 255, 0)),
    (0.5, (0, 255, 255)),
    (0.67, (0, 0, 255)),
    (0.83, (255, 0, 255)),
    (1.0, (255, 0, 0)),
)
_HUE_RAINBOW_CACHE: list[tuple[float, QColor]] | None = None


def _hue_rainbow_stops() -> list[tuple[float, QColor]]:
    """Return cached static 7-stop HSV/HSL rainbow stops (zero per-frame alloc)."""
    global _HUE_RAINBOW_CACHE
    if _HUE_RAINBOW_CACHE is None:
        _HUE_RAINBOW_CACHE = [(pos, QColor(r, g, b)) for pos, (r, g, b) in _HUE_RAINBOW_STOPS_RAW]
    return _HUE_RAINBOW_CACHE


def _sample_channel_stops(color_fn, start: float, end: float, count: int) -> list[tuple[float, QColor]]:
    """Sample *count* evenly spaced perceptual stops along ``[start, end]``."""
    steps = max(2, int(count))
    stops: list[tuple[float, QColor]] = []
    for idx in range(steps):
        t = idx / (steps - 1)
        val = start + (end - start) * t
        rr, gg, bb = color_fn(val)
        stops.append((
            t,
            QColor(
                max(0, min(255, int(round(rr)))),
                max(0, min(255, int(round(gg)))),
                max(0, min(255, int(round(bb)))),
            ),
        ))
    return stops


def _dirty_slider_channels(owner) -> set[str]:
    dirty = getattr(owner, "_dirty_slider_gradient_channels", None)
    if dirty is None:
        dirty = set()
        owner._dirty_slider_gradient_channels = dirty
    return dirty


def _dirty_l_gamut_channels(owner) -> set[str]:
    dirty = getattr(owner, "_dirty_l_gamut_channels_set", None)
    if dirty is None:
        dirty = set()
        owner._dirty_l_gamut_channels_set = dirty
    return dirty


def _is_slider_channel_visible(owner, chan: str) -> bool:
    widgets = getattr(owner, "slider_widgets", None)
    if isinstance(widgets, dict) and chan in widgets:
        slider = widgets[chan][0]
        is_hidden = getattr(slider, "isHidden", None)
        if callable(is_hidden):
            return not is_hidden()
    return True


def _should_update_slider_channel(owner, chan: str, force: bool = False) -> bool:
    dirty = _dirty_slider_channels(owner)
    if not force and not _is_slider_channel_visible(owner, chan):
        dirty.add(chan)
        return False
    dirty.discard(chan)
    return True


class _SliderGroupContainer(QWidget):
    """Lightweight slider group container that flushes deferred gradients on show."""

    def __init__(self, owner, group_name: str, parent=None):
        super().__init__(parent)
        self._owner_ref = weakref.ref(owner)
        self._group_name = group_name

    def showEvent(self, event):
        super().showEvent(event)
        owner = self._owner_ref()
        if owner is not None:
            if self._group_name in getattr(owner, '_tool_panels', ()):
                owner.ensure_panel(self._group_name)
                # A child added during its parent's Show event missed Qt's
                # recursive show pass. Reveal it before the first paint.
                getattr(owner, owner._tool_panels[self._group_name]).show()
                return
            on_shown = getattr(owner, "_on_slider_group_shown", None)
            if callable(on_shown):
                on_shown(self._group_name)


def apply_slider_bleed(owner, bleed) -> int:
    """Size every row's cursor-bleed spacers to `bleed` px.

    See `ColorUpdatesMixin.create_group_sliders`: the slider's slot is pulled
    out by this much on both sides so the cursor — whose centre is the value
    anchor and which therefore overhangs the groove's ends by half its own
    width — has room to do so. `GradientSlider.paintEvent` insets the groove
    by the same amount, so the groove's own span is untouched.

    Returns the amount actually applied, so callers/tests can see what the
    active theme and uiScale work out to.
    """
    amount = max(0, int(bleed))
    changed = getattr(owner, "_applied_slider_bleed", None) != amount
    for pair in getattr(owner, "slider_bleed_spacers", []):
        for spacer in pair:
            if spacer is not None:
                hint_fn = getattr(spacer, "sizeHint", None)
                if callable(hint_fn) and hint_fn().width() != -amount:
                    changed = True
                spacer.changeSize(-amount, 0, QSizePolicy.Policy.Fixed,
                                  QSizePolicy.Policy.Minimum)
    if changed:
        try:
            owner._applied_slider_bleed = amount
        except AttributeError:
            pass
        for row in getattr(owner, "slider_row_layouts", ()):
            if row is not None and callable(getattr(row, "invalidate", None)):
                row.invalidate()
        containers = getattr(owner, "slider_containers", None)
        if isinstance(containers, dict):
            for container in containers.values():
                if (container is not None
                        and callable(getattr(container, "updateGeometry", None))):
                    container.updateGeometry()
    return amount


def _chroma_text(value):
    return f"{value / _C_SCALE:.3f}"


def slider_unit(channel):
    if channel in ("H_hsv", "H_vhsv", "H_hsl", "h_oklch"):
        return "°"
    if channel in ("S_hsv", "V_hsv", "S_vhsv", "V_vhsv", "S_hsl", "L_hsl",
                   "L_lab", "L_oklab", "L_oklch"):
        return "%"
    return ""


@lru_cache(maxsize=128)
def slider_value_formatter(channel, style="default"):
    """Use the same formatting for range measurement and live readouts."""
    if style == "sai" and (channel in ("R", "G", "B") or channel.endswith(("_hsv", "_vhsv", "_hsl"))):
        return "{:03d}".format
    if style == "csp" and slider_unit(channel) == "%":
        return "{}%".format
    return _chroma_text if channel == "C_oklch" else str


def slider_readout_value(channel, slider):
    """The unlocked C track uses a fraction, but its readout always shows absolute C."""
    if channel == "C_oklch" and getattr(slider, "absolute_chroma", None) is not None:
        return slider.absolute_chroma
    return slider.value()


def _set_hue_slider(slider, hue):
    # Both endpoints represent the same angle. Keep the selected end
    # when releasing the thumb or projecting the same hue again.
    value = round(hue)
    if abs(slider.value() - value) != 360:
        slider.setValue(value)


def display_hsv(owner, color: Color) -> tuple[float, float, float]:
    """Resolve the same HSV for live projections and pages shown later."""
    # A companion hint belongs to one snapshot only. RGB can't recover its
    # hue on grey or saturation at black.
    hint = getattr(owner, "_display_hsv_override", None)
    if hint is not None and hint[0] is color:
        return hint[1]
    if color.source_space == "rgb" and color.hsv[1] == 0:
        # Slots/history can supply a Color built outside ColorState.
        hue = getattr(getattr(owner, "color_state", None), "_hue_hsv", None)
        if hue is not None:
            return hue, color.hsv[1], color.hsv[2]
    return color.hsv


@lru_cache(maxsize=8)
def lab_lightness_range(mode, a, b, lightness, include_current=False):
    """Vertical L-bar mask, shared only for identical native coordinates."""
    def in_gamut(L):
        if mode == "oklab":
            r, g, bv = oklab_to_rgb(L / 100.0, a, b, snap_gray=False)
        else:
            r, g, bv = lab_to_rgb(L, a, b)
        return 0.0 <= r <= 255.0 and 0.0 <= g <= 255.0 and 0.0 <= bv <= 255.0

    return ColorUpdatesMixin._compute_L_gamut_range(
        in_gamut, current_L=lightness, as_int=False, include_current=include_current)


from functools import cached_property
from ui.lazy_views import mounted


class ColorUpdatesMixin:

    def setup_sliders(self):
        # Create standard RGB, HSV, HSL, LAB groups
        self.slider_widgets = {}
        self.slider_rows = {}
        self.slider_containers = {}
        # Per-row spacer items that give the cursor room to overhang the
        # groove's ends; sized by `apply_theme` (see create_group_sliders).
        self.slider_bleed_spacers = []
        same_space_base = self.cfg.get("sliderSameSpace", 6)
        
        # 1. RGB
        self.slider_containers["RGB"] = _SliderGroupContainer(self, "RGB")
        rgb_lay = QVBoxLayout(self.slider_containers["RGB"])
        rgb_lay.setContentsMargins(0, 0, 0, 0)
        rgb_lay.setSpacing(same_space_base)
        self.create_group_sliders("RGB", ["R", "G", "B"], rgb_lay)
        self.sliders_layout.addWidget(self.slider_containers["RGB"])
        
        # 2. HSV
        self.slider_containers["HSV"] = _SliderGroupContainer(self, "HSV")
        hsv_lay = QVBoxLayout(self.slider_containers["HSV"])
        hsv_lay.setContentsMargins(0, 0, 0, 0)
        hsv_lay.setSpacing(same_space_base)
        self.create_group_sliders("HSV", _HUE_CHANNELS["HSV"], hsv_lay)
        self.sliders_layout.addWidget(self.slider_containers["HSV"])
        
        # VHSV
        self.slider_containers["VHSV"] = _SliderGroupContainer(self, "VHSV")
        vhsv_lay = QVBoxLayout(self.slider_containers["VHSV"])
        vhsv_lay.setContentsMargins(0, 0, 0, 0)
        vhsv_lay.setSpacing(same_space_base)
        self.create_group_sliders("VHSV", _HUE_CHANNELS["VHSV"], vhsv_lay)
        self.sliders_layout.addWidget(self.slider_containers["VHSV"])
        
        # 3. HSL
        self.slider_containers["HSL"] = _SliderGroupContainer(self, "HSL")
        hsl_lay = QVBoxLayout(self.slider_containers["HSL"])
        hsl_lay.setContentsMargins(0, 0, 0, 0)
        hsl_lay.setSpacing(same_space_base)
        self.create_group_sliders("HSL", _HUE_CHANNELS["HSL"], hsl_lay)
        self.sliders_layout.addWidget(self.slider_containers["HSL"])
        
        # 4. LAB
        self.slider_containers["LAB"] = _SliderGroupContainer(self, "LAB")
        lab_lay = QVBoxLayout(self.slider_containers["LAB"])
        lab_lay.setContentsMargins(0, 0, 0, 0)
        lab_lay.setSpacing(same_space_base)
        self.create_group_sliders("LAB", ["L_lab", "a_lab", "b_lab"], lab_lay)
        self.sliders_layout.addWidget(self.slider_containers["LAB"])
        
        # 5. OKLab
        self.slider_containers["OKLab"] = _SliderGroupContainer(self, "OKLab")
        oklab_lay = QVBoxLayout(self.slider_containers["OKLab"])
        oklab_lay.setContentsMargins(0, 0, 0, 0)
        oklab_lay.setSpacing(same_space_base)
        self.create_group_sliders("OKLab", ["L_oklab", "a_oklab", "b_oklab"], oklab_lay)
        self.sliders_layout.addWidget(self.slider_containers["OKLab"])
        
        # 6. OKLCh
        self.slider_containers["OKLCh"] = _SliderGroupContainer(self, "OKLCh")
        oklch_lay = QVBoxLayout(self.slider_containers["OKLCh"])
        oklch_lay.setContentsMargins(0, 0, 0, 0)
        oklch_lay.setSpacing(same_space_base)
        self.create_group_sliders("OKLCh", ["L_oklch", "C_oklch", "h_oklch"], oklch_lay)
        self.sliders_layout.addWidget(self.slider_containers["OKLCh"])
        self.apply_slider_channel_visibility(refresh_gradients=False)

        # 7. Color History — shares the sliders_layout's order mechanism so it
        # can be reordered among the slider groups via the settings sidebar.
        self.slider_containers["History"] = QWidget()
        history_lay = QVBoxLayout(self.slider_containers["History"])
        history_lay.setContentsMargins(0, 0, 0, 0)
        history_lay.setSpacing(0)
        history_lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.color_history = ColorHistoryWidget(self.slider_containers["History"])
        self.color_history.menu_host = self
        self.color_history.color_picked.connect(self.on_history_color_picked)
        # Initial grid geometry from config
        self.color_history.configure(
            self.cfg.get("historyColumns", 8),
            self.cfg.get("historyRows", 2),
        )
        # Restore persisted colors (config stores a list of entries — old
        # format [r,g,b] or new format {"rgb":[r,g,b],"s":"hsv","v":[h,s,v]})
        persisted = self.cfg.get("historyColors", [])
        self._color_source_store = {}  # hex_key → {"rgb":..., "s":..., "v":...}
        self._SOURCE_CHANNELS = {
            "rgb": ("r", "g", "b"), "cmyk": ("c", "m", "y", "k"),
            "hsv": ("h", "s", "v"), "vhsv": ("h", "s", "v"), "hls": ("h", "l", "s"),
            "lab": ("l", "a", "b"), "oklab": ("L", "a", "b"), "oklch": ("L", "C", "h"),
        }
        if persisted:
            from PyQt6.QtGui import QColor as _QColor
            initial_colors = []
            for entry in persisted:
                src = vals = None
                try:
                    if isinstance(entry, (list, tuple)) and len(entry) >= 3:
                        r, g, b = int(entry[0]), int(entry[1]), int(entry[2])
                    elif isinstance(entry, dict):
                        rgb = entry.get("rgb")
                        if not isinstance(rgb, (list, tuple)) or len(rgb) < 3:
                            continue
                        r, g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
                        src = entry.get("s")
                        vals = entry.get("v")
                    else:
                        continue
                except (TypeError, ValueError, IndexError):
                    continue
                r = max(0, min(255, r))
                g = max(0, min(255, g))
                b = max(0, min(255, b))
                hex_key = f"#{r:02x}{g:02x}{b:02x}"
                initial_colors.append(_QColor(r, g, b))
                if src and isinstance(vals, (list, tuple)):
                    self._color_source_store[hex_key] = {"rgb": [r, g, b], "s": src, "v": list(vals)}
            self.color_history.set_colors(initial_colors)
        history_lay.addWidget(self.color_history)
        self.sliders_layout.addWidget(self.slider_containers["History"])

        # 8. Intermediate Color Mixer (SAI-style two-color interpolation bars)
        self.slider_containers["Mixer"] = QWidget()
        mixer_lay = QVBoxLayout(self.slider_containers["Mixer"])
        mixer_lay.setContentsMargins(0, 0, 0, 0)
        mixer_lay.setSpacing(0)
        mixer_lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.color_mixer = ColorMixerWidget(self.slider_containers["Mixer"])
        self.color_mixer.configure(
            rows=self.cfg.get("mixerRows", 4),
            row_height=self.cfg.get("mixerRowHeight", 16),
            row_spacing=self.cfg.get("mixerRowSpacing", 2),
            color_space=self.cfg.get("mixerColorSpace", "srgb"),
            steps=(self.cfg.get("mixerSteps", 5)
                   if self.cfg.get("mixerStepped", False) else 0),
            pairs=self.cfg.get("mixerColors", []),
        )
        self.color_mixer.color_picked.connect(self.on_mixer_color_picked)
        self.color_mixer.endpoint_fill_requested.connect(self.on_mixer_endpoint_fill)
        self.color_mixer.endpoints_changed.connect(self.on_mixer_endpoints_changed)
        self.color_mixer.fill_row_fg_bg_requested.connect(self.on_mixer_fill_fg_bg)
        self.color_mixer.save_ramp_requested.connect(self.on_mixer_save_ramp)
        self.color_mixer.interactionFinished.connect(self.on_interaction_finished)
        session = getattr(self, "color_session", None)
        if session is not None:
            self.color_mixer.interactionStarted.connect(session.begin_interaction)
            self.color_mixer.interactionFinished.connect(session.end_interaction)
        mixer_lay.addWidget(self.color_mixer)
        self.sliders_layout.addWidget(self.slider_containers["Mixer"])

        # Empty layout slots carry visibility/order without constructing hidden tools.
        for group in self._tool_panels:
            self.slider_containers[group] = _SliderGroupContainer(self, group)
            self.sliders_layout.addWidget(self.slider_containers[group])

        # 10. Independent named color-group panels — one real workspace module
        # per user-created group, backed by standalone color_groups.json.
        self.color_groups_store = ColorGroupsStore(path=config.get_color_groups_path())
        self.color_group_panels = {}
        self._cg_layout_signature = None
        _panel_registry.register_color_groups(self.color_groups_store.groups)
        self.color_groups_store.subscribe(self._on_color_groups_store_changed)
        self._sync_color_group_panels(refresh_layout=False)

    _tool_panels = {'SwatchBar': 'swatch_bar', 'ShadingRamp': 'shading_ramp', 'MixingPad': 'mixing_pad'}

    def ensure_panel(self, group):
        """A provider request, not a passive color/theme update, owns first construction."""
        name = self._tool_panels.get(group)
        if name is not None and name not in vars(self):
            getattr(self, name)
            if hasattr(self, '_style_ratio'):
                from ui.window.theme import _apply_title_bar_and_control_styles, resolve_style_tokens
                _apply_title_bar_and_control_styles(self, resolve_style_tokens(self))
        return self.slider_containers[group]

    @cached_property
    def swatch_bar(self):
        from ui.swatch_bar import SwatchBarPanel
        bar_lay = QVBoxLayout(self.slider_containers["SwatchBar"])
        bar_lay.setContentsMargins(0, 0, 0, 0)
        bar_lay.setSpacing(0)
        bar_lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        panel = SwatchBarPanel(
            self, self.slider_containers["SwatchBar"])
        preview = self.preview_box
        panel.set_colors(QColor(preview.fg_color), QColor(preview.bg_color))
        panel.update_slot_borders(self.active_slot)
        panel.set_transparent('fg', self._fg_transparent)
        panel.set_transparent('bg', self._bg_transparent)
        color, active = self.color_compare.get_slot_compare(self.active_slot)
        panel.set_compare_state(color, active, animate=False)
        panel.set_sv_lock_state(self.sv_lock.enabled, self.btn_sv_lock.toolTip())
        panel.readout.set_compare_bg(preview.bg_color if self.active_slot == 'fg' else preview.fg_color)
        current = self.color_state.current
        if current is not None:
            panel.readout.set_color_deferred(current, display_hsv(self, current))
        panel.readout.set_mode(
            self.cfg.get("colorValueReadoutMode", "rgb"))
        panel.readout.modeChanged.connect(
            self._on_readout_mode_changed)
        panel.readout.colorInputSubmitted.connect(
            self._on_readout_color_input)
        panel.btn_sv_lock.clicked.connect(self.toggle_sv_lock)
        bar_lay.addWidget(panel)
        return panel

    @cached_property
    def shading_ramp(self):
        from ui.shading_ramp import ShadingRampWidget
        session = getattr(self, "color_session", None)
        ramp_lay = QVBoxLayout(self.slider_containers["ShadingRamp"])
        ramp_lay.setContentsMargins(0, 0, 0, 0)
        ramp_lay.setSpacing(0)
        ramp_lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        panel = ShadingRampWidget(self.slider_containers["ShadingRamp"])
        panel.configure(
            steps=self.cfg.get("shadingRampSteps", 7),
            preset=self.cfg.get("shadingRampPreset", "warm_light"),
            hue_shift_deg=self.cfg.get("shadingRampHueShift", 28),
            lightness_span=self.cfg.get("shadingRampLightnessSpan", 0.36),
            chroma_curve=self.cfg.get("shadingRampChromaCurve", 0.15),
        )
        panel.set_base_color(*self.current_rgb, force=True)
        panel.color_picked.connect(self.on_shading_ramp_color_picked)
        panel.config_changed.connect(self.on_shading_ramp_config_changed)
        panel.save_ramp_requested.connect(self.on_shading_ramp_save_group)
        panel.send_endpoints_to_mixer_requested.connect(self.on_shading_ramp_send_to_mixer)
        panel.interactionFinished.connect(self.on_interaction_finished)
        if session is not None:
            panel.interactionStarted.connect(session.begin_interaction)
            panel.interactionFinished.connect(session.end_interaction)
        ramp_lay.addWidget(panel)
        return panel

    @cached_property
    def mixing_pad(self):
        from ui.color_mixing_pad import ColorMixingPadWidget
        session = getattr(self, "color_session", None)
        pad_lay = QVBoxLayout(self.slider_containers["MixingPad"])
        pad_lay.setContentsMargins(0, 0, 0, 0)
        pad_lay.setSpacing(0)
        pad_lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        panel = ColorMixingPadWidget(self.slider_containers["MixingPad"])
        panel.configure(
            color_space=self.cfg.get("mixingPadColorSpace", "pigment"),
            stepped=bool(self.cfg.get("mixingPadStepped", False)),
            grid_size=self.cfg.get("mixingPadGridSize", 5),
            corners=self.cfg.get("mixingPadCorners"),
        )
        panel.color_picked.connect(self.on_mixing_pad_color_picked)
        panel.corner_fill_requested.connect(self.on_mixing_pad_corner_fill)
        panel.corners_changed.connect(self.on_mixing_pad_corners_changed)
        panel.config_changed.connect(self.on_mixing_pad_config_changed)
        panel.save_palette_requested.connect(self.on_mixing_pad_save_palette)
        panel.interactionFinished.connect(self.on_interaction_finished)
        if session is not None:
            panel.interactionStarted.connect(session.begin_interaction)
            panel.interactionFinished.connect(session.end_interaction)
        pad_lay.addWidget(panel)
        panel.sync_external_color(*self.current_rgb)
        return panel

    def create_group_sliders(self, group, channels, layout):
        slider_rows = getattr(self, "slider_rows", None)
        if slider_rows is None:
            slider_rows = self.slider_rows = {}
        for chan in channels:
            row = QHBoxLayout()
            row.setSpacing(1)
            self.slider_row_layouts.append(row)
            
            # Label
            label_text = chan.split("_")[0].upper()
            label = QLabel(label_text)
            label.setObjectName("ChannelLabel")
            self.slider_labels[chan] = label
            
            slider = GradientSlider(Qt.Orientation.Horizontal)
            if group in _HUE_CHANNELS:
                label.setToolTip(group)
                slider.setAccessibleName(f"{group} {label_text}")
            if "H" in chan:
                slider.setRange(0, 360)
            elif chan in ("S_hsv", "V_hsv", "S_vhsv", "V_vhsv", "L_hsl", "S_hsl", "L_lab"):
                slider.setRange(0, 100)
            elif chan in ("a_lab", "b_lab"):
                slider.setRange(-128, 127)
            elif chan in ("a_oklab", "b_oklab"):
                slider.setRange(-40, 40)
            elif chan in ("L_oklab", "L_oklch"):
                slider.setRange(0, 100)
            elif chan == "C_oklch":
                slider.setRange(0, _C_SLIDER_MAX)
            elif chan == "h_oklch":
                slider.setRange(0, 360)
            else:
                slider.setRange(0, 255)
                
            val_label = SliderValueLabel(slider)
            val_label.setObjectName("ValueLabel")
            val_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            
            row.addWidget(label)
            # The cursor is anchored by its geometric centre: at min / max
            # that centre sits on the groove's own end and the cursor itself
            # hangs half its width past it. These two negative spacers widen
            # the slider's *slot* by exactly that much per side, so the widget
            # has room for the overhang and simply overlaps the letter / value
            # box a little — the groove keeps its full span instead of being
            # shortened by half a cursor at each end. `apply_theme` re-sizes
            # them from the active slider theme and uiScale.
            row.addSpacing(0)
            left_bleed = row.itemAt(row.count() - 1).spacerItem()
            row.addWidget(slider)
            row.addSpacing(0)
            right_bleed = row.itemAt(row.count() - 1).spacerItem()
            row.addSpacing(4)
            row.addWidget(val_label)
            # PS displays the unit on the panel, outside the numeric box.
            val_label.unit_label = QLabel()
            val_label.unit_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            val_label.unit_label.hide()
            row.addWidget(val_label.unit_label)
            layout.addLayout(row)
            slider_rows[chan] = row

            bleed_spacers = getattr(self, "slider_bleed_spacers", None)
            if bleed_spacers is None:
                bleed_spacers = self.slider_bleed_spacers = []
            bleed_spacers.append((left_bleed, right_bleed))
            
            self.slider_widgets[chan] = (slider, val_label)
            
            # Connect signals
            slider.sliderReleased.connect(self.on_interaction_finished)
            # Shared session: the wheel / LAB plane ask it whether a drag is
            # in flight, instead of scanning this dict from the window.
            session = getattr(self, "color_session", None)
            if session is not None:
                slider.sliderPressed.connect(session.begin_interaction)
                slider.sliderReleased.connect(session.end_interaction)
            if group in ("RGB", "HSV", "VHSV", "HSL", "LAB", "OKLab", "OKLCh"):
                slider.valueChanged.connect(
                    lambda _val, _g=group, _c=chan: self._on_channel_slider_changed(_g, _c)
                )

    def on_wheel_color_changed(self, r, g, b):
        # The wheel reports its own native space + values, so the unified
        # Color keeps the exact hue (no HSV→RGB→OKLCh round-trip drift).
        # With the wheel pages there can be more than one wheel: a floating
        # wheel must report its own native state, not the page on screen.
        wheel = self.sender()
        if not hasattr(wheel, "native_color_values"):
            wheel = self.color_wheel
        color = wheel.drag_color
        hue_edit = wheel.dragging == "hue"
        if color is None and hue_edit:
            # Programmatic edits may emit colorChanged directly.
            hue = wheel._oklch_h if wheel.wheel_mode == "oklch-slice" else wheel.h
            color = wheel.resolve_hue_color(hue)
        if color is None:
            space, values = wheel.native_color_values()
            # An idle RGB setter leaves the previous OKLCh intact.
            previous = self.color_state.current
            if (space == "oklch" and not wheel.dragging and previous is not None
                    and values == previous.oklch and (r, g, b) != previous.rgb):
                color = self.color_state.set_from("rgb", (r, g, b))
                self._sync_wheel_page(wheel, color)
            else:
                color = self.color_state.set_from(space, values)
        if hue_edit:
            self.color_state.remember_hue_edit(color)
        self._wheel_event_source = wheel
        try:
            if hue_edit and self.sv_lock.enabled:
                self._project_sv_locked_color(color, source="wheel")
            else:
                self._project_color(color, source="wheel")
        finally:
            self._wheel_event_source = None

    def _project_sv_locked_color(self, color: Color, source: str) -> None:
        self.color_state.apply(color)
        self._sv_lock_projection = True
        try:
            self._project_color(color, source=source)
        finally:
            self._sv_lock_projection = False

    def _apply_slider_hue(self, space, hue, values, source):
        current = self.color_state.current
        if self.sv_lock.enabled:
            color = self.sv_lock.apply_hue(hue, space, fallback_color=current)
            self.color_state.remember_hue_edit(color)
            self._project_sv_locked_color(color, source)
            return

        # Keep absolute (L, C) constant throughout unlocked OKLCh hue edits;
        # narrow-gamut hues clamp output C via gamut mapping without shifting L
        # or mutating the gesture's target C.
        if current is not None and space == "oklch":
            lc = getattr(self, "_slider_hue_position", None) or current.oklch[:2]
            if self.slider_widgets["h_oklch"][0].isSliderDown():
                self._slider_hue_position = lc
            values = (lc[0], lc[1], hue)
        color = Color.from_hue_edit(space, values, hue, current=current)
        self.color_state.remember_hue_edit(color)
        self._project_color(color, source=source)

    def _apply_sv_lock_slider_saturation(self, space: str, sat_val: float, source: str) -> bool:
        sv_lock = getattr(self, "sv_lock", None)
        if sv_lock is None or not sv_lock.enabled:
            return False
        color = sv_lock.apply_saturation(
            sat_val,
            space,
            fallback_color=self.color_state.current,
            hue_hsv=self.color_state._hue_hsv,
            hue_oklch=self.color_state._hue_oklch,
        )
        self._project_sv_locked_color(color, source=source)
        return True

    def _apply_sv_lock_chromaticity(self, candidate_color: Color, source: str) -> bool:
        sv_lock = getattr(self, "sv_lock", None)
        if sv_lock is None or not sv_lock.enabled:
            return False
        color = sv_lock.apply_chromaticity(
            candidate_color,
            fallback_color=self.color_state.current,
            hue_hsv=self.color_state._hue_hsv,
            hue_oklch=self.color_state._hue_oklch,
        )
        self._project_sv_locked_color(color, source=source)
        return True

    def _wheel_is_floating(self, key: str) -> bool:
        windows = getattr(self, "floating_windows", None)
        if not callable(windows):
            return False
        try:
            from ui.panels import registry
            return registry.wheel_panel_id(key) in windows()
        except Exception:
            return False

    def _sync_wheel_page(self, wheel, color=None) -> None:
        """Bring a page's wheel up to date without a round-trip loss."""
        if (wheel is None or getattr(wheel, "dragging", None)
                or wheel is getattr(self, "_wheel_event_source", None)):
            return
        if color is None:
            color = self.color_state.current
        if color is None:
            return
        mode = wheel.wheel_mode
        hsv = display_hsv(self, color)
        # Setters clear the exact release anchor, even on a no-op refresh.
        if mode == "vhsv-square":
            values = color.vhsv if color.vhsv[1] else (hsv[0], 0.0, color.vhsv[2])
            if wheel.native_color_values()[1] != values:
                wheel.set_vhsv(*values)
            return
        if (wheel.h, wheel.s, wheel.v) != hsv:
            wheel.set_hsv(*hsv)
        if (mode == "oklch-slice"
                and wheel.native_color_values() != ("oklch", color.oklch)):
            wheel.set_oklch(*color.oklch)

    def _sync_other_wheels(self, source=None, *, visible_only=False) -> None:
        """Keep the other visible wheel pages / floating wheels in sync."""
        panels = getattr(self, "wheel_panels", None)
        if not panels:
            return
        color = self.color_state.current
        if color is None:
            return
        if source is None:
            source = getattr(self, "_wheel_event_source", None)
        for key, panel in panels.items():
            wheel = getattr(panel, "wheel", None)
            if wheel is None or wheel is source:
                continue
            if not wheel.isVisible() and (visible_only or not self._wheel_is_floating(key)):
                continue
            self._sync_wheel_page(wheel, color)

    def _restore_picker_colors(self) -> None:
        """Catch up only views skipped while hidden, without replaying an edit."""
        self._sync_other_wheels(visible_only=True)
        if (self.lab_square.isVisible() and not self.lab_square.dragging
                and not self.lab_slider.dragging):
            sync_lab_color(self)
        # The deferred gradient pass may already have run while hidden.
        self._update_oklab_slider_gradients()
        if self.slider_containers["OKLCh"].isVisible():
            self._update_oklch_slider_gradients()

    def on_lab_square_color_changed(self, r, g, b):
        self.lab_slider.set_lightness(self.lab_square.L)
        self._on_lab_square_color_changed(self.lab_square, r, g, b)

    def on_floating_lab_color_changed(self, square, r, g, b):
        """A floating window's own LAB square moved; keep the center in sync."""
        self._on_lab_square_color_changed(square, r, g, b)

    def _on_lab_square_color_changed(self, square, r, g, b):
        if square is None:
            return
        space, values = square.native_color_values()
        sv_lock = getattr(self, "sv_lock", None)
        if (sv_lock is not None and sv_lock.enabled
                and getattr(square, "dragging", False)):
            candidate = Color.from_space(
                space,
                values,
                self.color_state._hue_hsv,
                self.color_state._hue_oklch,
            )
            color = sv_lock.apply_chromaticity(
                candidate,
                fallback_color=self.color_state.current,
                hue_hsv=self.color_state._hue_hsv,
                hue_oklch=self.color_state._hue_oklch,
            )
            self._lab_square_source = square
            try:
                self._project_sv_locked_color(color, source="lab")
            finally:
                self._lab_square_source = None
            return
        color = self.color_state.set_from(space, values)
        self._lab_square_source = square
        try:
            self._project_color(color, source="lab")
        finally:
            self._lab_square_source = None

    def _sender_channel_for(self, channels: tuple[str, ...]) -> str | None:
        sender = self.sender()
        if sender is None:
            return None
        for chan in channels:
            entry = self.slider_widgets.get(chan)
            if entry is not None and entry[0] == sender:
                return chan
        return None

    def _on_channel_slider_changed(self, group: str, channel: str | None) -> None:
        """Unified slider edit pipeline across all 7 colour groups.

        Routes hue / saturation / chromaticity channels through ``sv_lock``
        when enabled so lightness (and for hue edits, anchored chroma) stays
        strictly locked regardless of which slider group the user drags.
        """
        from ui.sv_lock import channel_edit_kind

        edit_kind = channel_edit_kind(channel) if channel else "free"
        sv_lock = getattr(self, "sv_lock", None)
        lock_active = bool(sv_lock is not None and sv_lock.enabled)

        if group == "RGB":
            r = self.slider_widgets["R"][0].value()
            g = self.slider_widgets["G"][0].value()
            b = self.slider_widgets["B"][0].value()
            color = self.color_state.set_from("rgb", (r, g, b))
            self._project_color(color, source="sliders_rgb")
            return

        if group in _HUE_CHANNELS:
            suffix = group.lower()
            space = "hls" if group == "HSL" else suffix
            source = f"sliders_{suffix}"
            channels = _HUE_CHANNELS[group]
            current = self.color_state.current
            # Only the edited control is an input. Rounded readouts can
            # otherwise turn V=0.39% into black, or L=99.8% into white.
            if current is not None and channel in channels:
                coords = display_hsv(self, current) if space == "hsv" else current.to(space)
                values = list(coords)
                values[channels.index(channel)] = self.slider_widgets[channel][0].value()
            else:
                values = [self.slider_widgets[key][0].value() for key in channels]
            if edit_kind == "hue":
                self._apply_slider_hue(space, values[0], values, source + "_H")
                return
            if lock_active and edit_kind == "saturation":
                sat = values[2] if space == "hls" else values[1]
                if self._apply_sv_lock_slider_saturation(space, sat, source + "_S"):
                    return
            color = self.color_state.set_from(space, values)
            self._project_color(color, source=source)
            return

        if group in ("LAB", "OKLab"):
            space = group.lower()
            scale = 100.0 if space == "oklab" else 1.0
            channels = (f"L_{space}", f"a_{space}", f"b_{space}")
            current = self.color_state.current
            if current is not None and channel in channels:
                # Retain the requested a/b through a lightness sweep even
                # where gamut mapping temporarily reduces them to zero.
                coords = current.source_values if current.source_space == space else current.to(space)
                values = list(coords)
                values[channels.index(channel)] = self.slider_widgets[channel][0].value() / scale
            else:
                values = [self.slider_widgets[key][0].value() / scale for key in channels]
            source = f"sliders_{space}"
            if space == "oklab":
                self._deferred_dynamic_gradients_pending = True
            if lock_active and edit_kind == "chromaticity":
                candidate = self.color_state.preview(space, values)
                if self._apply_sv_lock_chromaticity(candidate, f"{source}_{channel[0]}"):
                    return
            color = self.color_state.set_from(space, values)
            self._project_color(color, source=source + "_L" if edit_kind == "lightness" else source)
            return

        if group == "OKLCh":
            current = self.color_state.current
            L = self.slider_widgets["L_oklch"][0].value() / 100.0
            h = self.slider_widgets["h_oklch"][0].value()
            slider = self.slider_widgets["C_oklch"][0]
            if current is not None and channel == "C_oklch":
                L, _, h = current.oklch
            if self._oklch_chroma_clipped():
                C = (slider.value() / slider.maximum()) * find_max_oklch_c(L, h)
            else:
                C = slider.value() / _C_SCALE
            if edit_kind == "hue":
                self._apply_slider_hue("oklch", h, (L, C, h), "sliders_oklch_h")
                self._deferred_dynamic_gradients_pending = True
                return
            if (lock_active and edit_kind == "saturation"
                    and self._apply_sv_lock_slider_saturation("oklch", C, "sliders_oklch_C")):
                self._deferred_dynamic_gradients_pending = True
                return
            if current is not None and channel == "L_oklch":
                # Keep the requested C through a lightness sweep beyond the gamut.
                coords = current.source_values if current.source_space == "oklch" else current.oklch
                _, C, h = coords
            color = self.color_state.set_from("oklch", (L, C, h))
            if channel == "L_oklch":
                source = "sliders_oklch_L"
            elif channel == "C_oklch":
                source = "sliders_oklch_C"
            else:
                source = "sliders_oklch"
            self._project_color(color, source=source)
            self._deferred_dynamic_gradients_pending = True

    def on_rgb_slider_changed(self):
        self._on_channel_slider_changed("RGB", self._sender_channel_for(("R", "G", "B")))

    def on_hsv_slider_changed(self):
        self._on_channel_slider_changed("HSV", self._sender_channel_for(_HUE_CHANNELS["HSV"]))

    def on_vhsv_slider_changed(self):
        self._on_channel_slider_changed("VHSV", self._sender_channel_for(_HUE_CHANNELS["VHSV"]))

    def on_hsl_slider_changed(self):
        self._on_channel_slider_changed("HSL", self._sender_channel_for(_HUE_CHANNELS["HSL"]))

    def on_lab_slider_changed(self):
        self._on_channel_slider_changed("LAB", self._sender_channel_for(("L_lab", "a_lab", "b_lab")))

    def on_oklab_slider_changed(self):
        self._on_channel_slider_changed("OKLab", self._sender_channel_for(("L_oklab", "a_oklab", "b_oklab")))

    def on_oklch_slider_changed(self):
        self._on_channel_slider_changed("OKLCh", self._sender_channel_for(("L_oklch", "C_oklch", "h_oklch")))

    def _oklch_chroma_clipped(self) -> bool:
        """Whether the OKLCh C track clips out-of-gamut chroma (0..max_c)."""
        cfg = getattr(self, "cfg", None)
        if isinstance(cfg, dict):
            return bool(cfg.get("oklchChromaClipGamut", True))
        return True

    def _project_chroma_slider(self, oklch):
        """Keep Qt hit testing, cursor position and readout on the same scale."""
        slider = self.slider_widgets["C_oklch"][0]
        light, chroma, hue = oklch
        with QSignalBlocker(slider):
            if self._oklch_chroma_clipped():
                position = OklchPosition.from_values(light, chroma, hue)
                maximum = find_max_oklch_c(light, hue)
                slider.setMaximum(_C_FRACTION_STEPS)
                # A wheel tick or readout arrow still edits about 0.001 C.
                step = _C_FRACTION_STEPS / max(1, maximum * _C_SCALE)
                slider.setSingleStep(max(1, round(step)))
                slider.absolute_chroma = round(chroma * _C_SCALE)
                # Repeated division can wobble either side of a half tick.
                ticks = round(position.fraction * _C_FRACTION_STEPS, 9)
                slider.setValue(round(ticks))
            else:
                slider.absolute_chroma = None
                slider.setMaximum(_C_SLIDER_MAX)
                slider.setSingleStep(1)
                slider.setValue(round(chroma * _C_SCALE))

    def _refresh_oklch_lock_mode(self):
        color = self.color_state.current
        if color is None or "C_oklch" not in self.slider_widgets:
            return
        self._project_chroma_slider(color.oklch)
        slider, label = self.slider_widgets["C_oklch"]
        label.setText(_chroma_text(slider_readout_value("C_oklch", slider)))
        self._update_oklch_slider_gradients()

    def _update_oklch_slider_gradients(self, *, force_hidden: bool = False):
        """更新 OKLCh 三个滑块的背景渐变。

        - L 条: 固定 C 和 H，显示 L 从 0→100 的渐变
        - C 条: 固定 L 和 H，显示 C 从 0→max 的渐变
        - H 条: 按当前太阳锁模式预览换色结果
        """
        current = self.color_state.current
        if current is None:
            return
        force_group = force_hidden or bool(getattr(self, "_force_slider_gradients", False))
        if not force_group and not self._is_slider_group_visible("OKLCh"):
            self._dirty_slider_groups().add("OKLCh")
            return
        L_cur, C_cur, h_cur = current.oklch
        need_l = _should_update_slider_channel(self, "L_oklch", force_hidden)
        need_c = _should_update_slider_channel(self, "C_oklch", force_hidden)
        need_h = _should_update_slider_channel(self, "h_oklch", force_hidden)
        if not (need_l or need_c or need_h):
            return
        max_c = find_max_oklch_c(L_cur, h_cur) if need_c else 0.0

        # L slider — fixed C/h, L varies 0→1 (each step gamut-maps C)
        if need_l:
            c0 = min(C_cur, find_max_oklch_c(0.0, h_cur))
            cm = min(C_cur, find_max_oklch_c(0.5, h_cur))
            c1 = min(C_cur, find_max_oklch_c(1.0, h_cur))
            okcl0_r, okcl0_g, okcl0_b = oklch_to_rgb(0.0, c0, h_cur)
            okcl_mid_r, okcl_mid_g, okcl_mid_b = oklch_to_rgb(0.5, cm, h_cur)
            okcl1_r, okcl1_g, okcl1_b = oklch_to_rgb(1.0, c1, h_cur)
            self.slider_widgets["L_oklch"][0].set_gradient([
                (0.0, QColor(int(max(0, min(255, okcl0_r))), int(max(0, min(255, okcl0_g))), int(max(0, min(255, okcl0_b))))),
                (0.5, QColor(int(max(0, min(255, okcl_mid_r))), int(max(0, min(255, okcl_mid_g))), int(max(0, min(255, okcl_mid_b))))),
                (1.0, QColor(int(max(0, min(255, okcl1_r))), int(max(0, min(255, okcl1_g))), int(max(0, min(255, okcl1_b))))),
            ])

        # Either clip the C track to the current lightness row or show the full
        # absolute range (0.._C_SLIDER_MAX) with an out-of-gamut mask.
        if need_c:
            c_slider = self.slider_widgets["C_oklch"][0]
            if self._oklch_chroma_clipped():
                frac_max = 1.0
                c_slider.clear_in_gamut_range()
            else:
                frac_max = min(1.0, max_c * _C_SCALE / _C_SLIDER_MAX)
                c_slider.set_in_gamut_range(0, round(max_c * _C_SCALE))
            okcc0_r, okcc0_g, okcc0_b = oklch_to_rgb(L_cur, 0.0, h_cur)
            okcc1_r, okcc1_g, okcc1_b = oklch_to_rgb(L_cur, max_c, h_cur)
            c_slider.set_gradient([
                (0.0, QColor(int(max(0, min(255, okcc0_r))), int(max(0, min(255, okcc0_g))), int(max(0, min(255, okcc0_b))))),
                (frac_max, QColor(int(max(0, min(255, okcc1_r))), int(max(0, min(255, okcc1_g))), int(max(0, min(255, okcc1_b))))),
            ])

        if need_h:
            self._update_oklch_hue_gradient(force_hidden=force_hidden)

    def _update_oklch_hue_gradient(self, *, force_hidden: bool = False):
        """Preview the same absolute OKLCh (L, C) or lock target as the hue gesture."""
        current = getattr(getattr(self, "color_state", None), "current", None)
        if current is None or "h_oklch" not in self.slider_widgets:
            return
        force_group = force_hidden or bool(getattr(self, "_force_slider_gradients", False))
        if not force_group and not self._is_slider_group_visible("OKLCh"):
            self._dirty_slider_groups().add("OKLCh")
            return
        if not _should_update_slider_channel(self, "h_oklch", force_hidden):
            return
        lock = getattr(self, "sv_lock", None)
        locked = lock is not None and lock.enabled
        if not locked:
            lc = getattr(self, "_slider_hue_position", None) or current.oklch[:2]
        stops = []
        for i in range(13):
            hue = (i % 12) * 30.0
            if locked:
                rgb = lock.apply_hue(hue, "oklch", fallback_color=current).rgb
            else:
                L_m, C_m, h_m = map_oklch_to_gamut(lc[0], lc[1], hue)
                rgb = tuple(int(round(v)) for v in clamp_rgb(*oklch_to_rgb(L_m, C_m, h_m)))
            stops.append((i / 12, QColor(*rgb)))
        self.slider_widgets["h_oklch"][0].set_gradient(stops)

    def _update_oklab_slider_gradients(self):
        """Update OKLab slider groove gradients synchronously.

        Mirrors _update_oklch_slider_gradients so that OKLab sliders
        get their coloured bars at the same instant as OKLCh sliders
        rather than trailing by one ~16 ms deferred frame.
        """
        if "a_oklab" not in self.slider_widgets or "b_oklab" not in self.slider_widgets:
            return
        if not self._is_slider_group_visible("OKLab"):
            self._dirty_slider_groups().add("OKLab")
            return

        # Use the OKLab slider positions directly (matching _update_oklch_slider_gradients)
        # so an L-only drag preserves (a, b) and keeps the L groove gradient stable.
        L_cur = self.slider_widgets["L_oklab"][0].value() / 100.0
        a_val = self.slider_widgets["a_oklab"][0].value() / 100.0
        b_val = self.slider_widgets["b_oklab"][0].value() / 100.0

        self._set_oklab_gradients(L_cur, a_val, b_val)

    def _set_oklab_gradients(self, lightness, a, b, *, force: bool = False):
        """Sample multi-stop perceptual gradients for OKLab sliders."""
        if _should_update_slider_channel(self, "L_oklab", force):
            self.slider_widgets["L_oklab"][0].set_gradient(
                _sample_channel_stops(lambda level: oklab_to_rgb(level, a, b, snap_gray=False), 0.0, 1.0, 5)
            )
        if _should_update_slider_channel(self, "a_oklab", force):
            self.slider_widgets["a_oklab"][0].set_gradient(
                _sample_channel_stops(lambda val: oklab_to_rgb(lightness, val, b, snap_gray=False), -0.4, 0.4, 9)
            )
        if _should_update_slider_channel(self, "b_oklab", force):
            self.slider_widgets["b_oklab"][0].set_gradient(
                _sample_channel_stops(lambda val: oklab_to_rgb(lightness, a, val, snap_gray=False), -0.4, 0.4, 9)
            )

    def _on_lab_lightness_changed(self, lightness):
        """Update LAB state and keep the existing low-quality drag path."""
        self.lab_square.set_lightness(
            lightness
        )

    def _settle_color_slider(self, slider):
        """Reconcile the dragged thumb with the reachable value on release."""
        color = self.color_state.current
        if color is None:
            return
        if slider is self.slider_widgets["C_oklch"][0]:
            self._refresh_oklch_lock_mode()
            return
        hsv = display_hsv(self, color)
        for channel, value in (
            ("H_hsv", hsv[0]), ("H_vhsv", color.vhsv[0]), ("H_hsl", hsv[0]),
            ("h_oklch", color.oklch[2]), ("S_hsv", hsv[1]),
            ("S_vhsv", color.vhsv[1]), ("S_hsl", color.hls[2]),
        ):
            control, label = self.slider_widgets[channel]
            if control is not slider:
                continue
            with QSignalBlocker(control):
                if channel.startswith("S_"):
                    control.setValue(round(value))
                else:
                    _set_hue_slider(control, value)
            style = getattr(self, "_slider_readout_style", "default")
            label.setText(slider_value_formatter(channel, style)(control.value()))
            break

    def on_interaction_finished(self):
        sender = self.sender() if hasattr(self, "sender") else None
        if isinstance(sender, ColorWheel):
            # External picks were held back from the active wheel while the
            # pointer was down. Reconcile them before committing the result.
            self._sync_wheel_page(sender)
        elif isinstance(sender, GradientSlider):
            self._slider_hue_position = None
            self._settle_color_slider(sender)
        if hasattr(self, "color_compare"):
            self.color_compare.finish_interaction(self.active_slot)
        self.color_wheel.schedule_slice_prewarm(350)
        if not self.lab_square.isVisible():
            self._schedule_lab_prerender(50)
        self.color_wheel.update()
        self.lab_square.update()
        for _wpanel in (getattr(self, "wheel_panels", None) or {}).values():
            _wheel = getattr(_wpanel, "wheel", None)
            if _wheel is not None and _wheel is not self.color_wheel:
                try:
                    if _wheel.isVisible():
                        _wheel.schedule_slice_prewarm(350)
                        _wheel.update()
                except RuntimeError:
                    continue
        for page in standalone_lab_pages(self):
            try:
                square = page.lab_square
                if not square.isVisible():
                    continue
                square.schedule_full_prewarm(50)
                square.update()
            except (RuntimeError, AttributeError):
                continue
        r, g, b = self.current_rgb
        undo_stack = getattr(self, "color_undo_stack", None)
        if undo_stack is not None:
            undo_stack.push(self.active_slot, (r, g, b))
        # Dispatch the background sync write immediately so SAI2/CSP/PS update
        # in parallel with the synchronous Qt release rendering below.
        if hasattr(self, 'sync_thread') and self.sync_thread.isRunning():
            color_index = 0 if self.active_slot == "fg" else 1
            hsv_override = None
            if self.sync_thread.software_mode == 'companion':
                hsv_override = self._get_hsv_u32_for_sync(color_index)
            # Source-space sync for CSP memory mode (source is already
            # recorded by _project_color from the unified Color).
            src_sp, src_v = self._resolve_sync_source()
            is_transparent = (
                self._fg_transparent if color_index == 0 else self._bg_transparent
            )
            self.sync_thread.write_color(r, g, b, hsv_u32=hsv_override,
                                         source_space=src_sp, source_values=src_v,
                                         transparent=is_transparent,
                                         color_index=color_index)
        # On drag release, cancel any pending deferred render and run the
        # heavy visual work synchronously so the settled color's groove
        # gradients + gamut masks are immediately consistent (rather than
        # trailing by one frame). During the drag these were deferred so the
        # slider handle / wheel indicator could paint first and stay glued
        # to the cursor.
        self._deferred_color_timer.stop()
        self._deferred_color_pending = None
        rf, gf, bf = getattr(self, "_current_rgb_float", (float(r), float(g), float(b)))
        self._force_slider_gradients = True
        try:
            self.update_slider_gradients(rf, gf, bf)
        finally:
            self._force_slider_gradients = False
        self._deferred_dynamic_gradients_pending = False
        # An L-only release must keep the chromaticity snapshots from before
        # the drag. Recomputing them from the quantized RGB would turn a
        # chromatic OKLCh color into a different (often gray) mask on release.
        if hasattr(self, "color_state") and self.color_state.current is not None:
            cur = self.color_state.current
            _, a_ok_snap, b_ok_snap = cur.oklab
            _, a_lb_snap, b_lb_snap = cur.lab
            _, c_ok_snap, h_ok_snap = cur.oklch
        else:
            _, a_ok_snap, b_ok_snap = rgb_to_oklab(rf, gf, bf)
            _, a_lb_snap, b_lb_snap = rgb_to_lab(rf, gf, bf)
            _, c_ok_snap, h_ok_snap = rgb_to_oklch(rf, gf, bf)
        self._gamut_oklab_a = a_ok_snap
        self._gamut_oklab_b = b_ok_snap
        self._gamut_lab_a = a_lb_snap
        self._gamut_lab_b = b_lb_snap
        self._gamut_oklch_C = c_ok_snap
        self._gamut_oklch_h = h_ok_snap
        if self._source_space == "oklch" and self._source_values:
            self._gamut_oklch_C = self._source_values.get("C", self._gamut_oklch_C)
            self._gamut_oklch_h = self._source_values.get("h", self._gamut_oklch_h)
        self._update_all_L_gamut_ranges()
        # Record into history before pushing to drawing software so the
        # persisted state reflects *what the user just settled on* (in
        # stroke-commit mode this defers history insertion until a canvas stroke).
        on_settled = getattr(self, "_on_color_settled_for_history", None)
        if callable(on_settled):
            on_settled("interaction")
        else:
            self._record_color_history()

    def _schedule_lab_gamut_range(self, delay_ms: int = 50):
        """Coalesce the expensive LAB gamut-range refresh during fast toggles."""
        if not hasattr(self, "lab_slider_column") or not self.lab_slider_column.isVisible():
            return
        self._lab_gamut_timer.start(delay_ms)

    def _schedule_lab_prerender(self, delay_ms: int = 50):
        """Coalesce LAB preview warmups without stacking timers."""
        if self.lab_square.isVisible():
            return
        self._lab_prerender_timer.start(delay_ms)

    def _prerender_lab(self):
        """Background pre-render of the LAB visualizer."""
        if not self.lab_square.isVisible() and hasattr(self, "stack"):
            self.lab_square.resize(self.stack.size())
            sync_lab_color(self)
            self.lab_square.prerender()

    def _schedule_deferred_color_updates(self, r, g, b, rgb_float=None):
        """Schedule the heavy visual-only rendering (slider groove gradients
        + L out-of-gamut masks) to run on the next idle event-loop iteration.

        Why: these computations are not safety-critical and only affect the
        colored bars behind the other sliders. Calling them synchronously
        inside every drag step blocks the GUI thread and delays the dragged
        widget's own paint, so the handle/indicator stops tracking the cursor.
        By deferring and coalescing (only one pending run is ever armed), the
        handle/indicator paints flush first and the cosmetics trail by at
        most ~16ms. Latest (r,g,b) wins if multiple moves arrive before the
        timer fires.
        """
        if rgb_float is None:
            rgb_float = (float(r), float(g), float(b))
        self._deferred_color_pending = (r, g, b, rgb_float)
        if not self._deferred_color_timer.isActive():
            self._deferred_color_timer.start()

    def _apply_deferred_color_updates(self):
        """Run the deferred visual-only work, then clear the pending slot.

        Safe to call directly (used by on_interaction_finished to flush the
        final state synchronously); clears the pending rgb regardless.
        """
        pending = self._deferred_color_pending
        self._deferred_color_pending = None
        if pending is None:
            return
        if len(pending) == 4:
            r, g, b, rgb_float = pending
        else:
            r, g, b = pending
            rgb_float = (float(r), float(g), float(b))
        self.update_slider_gradients(*rgb_float)
        self._deferred_dynamic_gradients_pending = False
        self._update_all_L_gamut_ranges()

    def _dirty_slider_groups(self) -> set[str]:
        dirty = getattr(self, "_dirty_slider_gradient_groups", None)
        if dirty is None:
            dirty = set()
            self._dirty_slider_gradient_groups = dirty
        return dirty

    def _dirty_slider_channels(self) -> set[str]:
        return _dirty_slider_channels(self)

    def _is_slider_channel_visible(self, chan: str) -> bool:
        return _is_slider_channel_visible(self, chan)

    def _should_update_slider_channel(self, chan: str, force: bool = False) -> bool:
        return _should_update_slider_channel(self, chan, force)

    def apply_slider_channel_visibility(self, groups=None, *, refresh_gradients: bool = True) -> bool:
        """Show or hide individual channel rows from ``self.cfg['sliderChannels']``.

        All slider widgets stay instantiated and value-synced so sibling reads
        and Sun-lock projection keep working when 1 or 2 channels are hidden.
        """
        widgets = getattr(self, "slider_widgets", None)
        if not isinstance(widgets, dict) or not widgets:
            return False
        if groups is None:
            target_groups = tuple(SLIDER_CHANNELS)
        elif isinstance(groups, str):
            resolved = slider_panel_group(groups)
            target_groups = (resolved,) if resolved is not None else ()
        else:
            seen = []
            for item in groups:
                resolved = slider_panel_group(item)
                if resolved is not None and resolved not in seen:
                    seen.append(resolved)
            target_groups = tuple(seen)

        cfg = getattr(self, "cfg", None)
        labels = getattr(self, "slider_labels", {})
        rows = getattr(self, "slider_rows", {})
        show_units = getattr(self, "_slider_readout_style", "") == "ps"
        dirty_channels = self._dirty_slider_channels()
        dirty_l_gamut = _dirty_l_gamut_channels(self)
        containers = getattr(self, "slider_containers", {})
        host = getattr(self, "panel_host", None)
        changed = False
        shown_groups: set[str] = set()
        shown_c_oklch = False
        shown_l_channel = False

        for group in target_groups:
            vis = slider_channel_visibility(cfg, group)
            group_changed = False
            for chan, should_show in vis.items():
                pair = widgets.get(chan)
                if pair is None:
                    continue
                slider, val_label = pair
                label = labels.get(chan)
                unit = getattr(val_label, "unit_label", None)
                was_hidden = slider.isHidden()
                if was_hidden == should_show:
                    if label is not None:
                        label.setVisible(should_show)
                    slider.setVisible(should_show)
                    val_label.setVisible(should_show)
                    if unit is not None:
                        unit.setVisible(should_show and show_units)
                    row = rows.get(chan)
                    if row is not None and callable(getattr(row, "invalidate", None)):
                        row.invalidate()
                    group_changed = True
                    if should_show:
                        shown_groups.add(group)
                        if chan == "C_oklch":
                            shown_c_oklch = True
                        elif chan in ("L_lab", "L_oklab", "L_oklch"):
                            shown_l_channel = True
                else:
                    # Keep PS unit label aligned even if style changed while hidden/shown.
                    want_unit = should_show and show_units
                    if unit is not None and unit.isHidden() == want_unit:
                        unit.setVisible(want_unit)
                        group_changed = True
                    if should_show and chan in dirty_channels:
                        shown_groups.add(group)
                    if should_show and chan in dirty_l_gamut:
                        shown_l_channel = True
            if group_changed:
                changed = True
                container = containers.get(group)
                if container is not None:
                    lay = container.layout()
                    if lay is not None:
                        lay.invalidate()
                        lay.activate()
                    container.updateGeometry()
                    parent = container.parentWidget()
                    while parent is not None and parent is not self:
                        play = parent.layout()
                        if play is not None:
                            play.invalidate()
                        parent.updateGeometry()
                        if host is not None and parent is host:
                            break
                        parent = parent.parentWidget()

        if refresh_gradients:
            if shown_c_oklch and "C_oklch" in widgets:
                color = getattr(getattr(self, "color_state", None), "current", None)
                project_chroma = getattr(self, "_project_chroma_slider", None)
                if color is not None and callable(project_chroma):
                    project_chroma(color.oklch)
                    c_slider, c_label = widgets["C_oklch"]
                    c_label.setText(_chroma_text(slider_readout_value("C_oklch", c_slider)))
            if shown_groups:
                rgb = getattr(self, "current_rgb", (0, 0, 0))
                rf, gf, bf = getattr(
                    self, "_current_rgb_float", (float(rgb[0]), float(rgb[1]), float(rgb[2]))
                )
                self.update_slider_gradients(rf, gf, bf, groups=shown_groups)
            if shown_l_channel and callable(getattr(self, "_update_all_L_gamut_ranges", None)):
                self._update_all_L_gamut_ranges()
        return changed

    def _is_slider_group_visible(self, group: str) -> bool:
        container = getattr(self, "slider_containers", {}).get(group)
        if container is None:
            return True
        if isinstance(self, QWidget) and self.isVisible():
            return bool(container.isVisible())
        return not container.isHidden()

    def _on_slider_group_shown(self, group: str) -> None:
        dirty = self._dirty_slider_groups()
        dirty_channels = self._dirty_slider_channels()
        group_channels = SLIDER_CHANNELS.get(group, ())
        has_dirty_channel = any(
            chan in dirty_channels and self._is_slider_channel_visible(chan)
            for chan in group_channels
        )
        if group not in dirty and not has_dirty_channel:
            return
        dirty.discard(group)
        rgb = getattr(self, "current_rgb", (0, 0, 0))
        rf, gf, bf = getattr(self, "_current_rgb_float", (float(rgb[0]), float(rgb[1]), float(rgb[2])))
        self.update_slider_gradients(rf, gf, bf, groups={group})

    def _on_readout_color_input(self, space: str, values: tuple) -> None:
        """Apply a color pasted or typed into any inline ColorValueReadout."""
        try:
            color = self.color_state.set_from(space, values)
        except (ValueError, TypeError):
            return
        self._project_color(color, source="readout")
        self.on_interaction_finished()

    def update_slider_gradients(
        self, r, g, b, *, groups: set[str] | None = None, force_hidden: bool = False,
    ):
        dirty = self._dirty_slider_groups()
        force_group = force_hidden or bool(getattr(self, "_force_slider_gradients", False))
        force = force_hidden
        wanted = set(groups) if groups is not None else {"RGB", "HSV", "VHSV", "HSL", "LAB", "OKLab", "OKLCh"}

        def should_update(name: str) -> bool:
            if name not in wanted:
                return False
            if not force_group and not self._is_slider_group_visible(name):
                dirty.add(name)
                return False
            dirty.discard(name)
            return True

        current = getattr(getattr(self, "color_state", None), "current", None)
        matches_current = current is not None and current.rgb_float == (r, g, b)
        cached_hsv = None

        def _get_hsv():
            nonlocal cached_hsv
            if cached_hsv is None:
                cached_hsv = display_hsv(self, current) if matches_current else rgb_to_hsv(r, g, b)
            return cached_hsv

        # 1) RGB Sliders
        if should_update("RGB"):
            ri = int(round(max(0.0, min(255.0, r))))
            gi = int(round(max(0.0, min(255.0, g))))
            bi = int(round(max(0.0, min(255.0, b))))
            if _should_update_slider_channel(self, "R", force):
                self.slider_widgets["R"][0].set_gradient([
                    (0.0, QColor(0, gi, bi)),
                    (1.0, QColor(255, gi, bi)),
                ])
            if _should_update_slider_channel(self, "G", force):
                self.slider_widgets["G"][0].set_gradient([
                    (0.0, QColor(ri, 0, bi)),
                    (1.0, QColor(ri, 255, bi)),
                ])
            if _should_update_slider_channel(self, "B", force):
                self.slider_widgets["B"][0].set_gradient([
                    (0.0, QColor(ri, gi, 0)),
                    (1.0, QColor(ri, gi, 255)),
                ])

        # 2) HSV Sliders
        if should_update("HSV"):
            need_h = _should_update_slider_channel(self, "H_hsv", force)
            need_s = _should_update_slider_channel(self, "S_hsv", force)
            need_v = _should_update_slider_channel(self, "V_hsv", force)
            if need_h:
                self.slider_widgets["H_hsv"][0].set_gradient(_hue_rainbow_stops())
            if need_s or need_v:
                h_hsv, s_hsv, v_hsv = _get_hsv()
                if need_s:
                    r0, g0, b0 = hsv_to_rgb(h_hsv, 0.0, v_hsv)
                    r1, g1, b1 = hsv_to_rgb(h_hsv, 100.0, v_hsv)
                    self.slider_widgets["S_hsv"][0].set_gradient([
                        (0.0, QColor(int(r0), int(g0), int(b0))),
                        (1.0, QColor(int(r1), int(g1), int(b1))),
                    ])
                if need_v:
                    rv0, gv0, bv0 = hsv_to_rgb(h_hsv, s_hsv, 0.0)
                    rv1, gv1, bv1 = hsv_to_rgb(h_hsv, s_hsv, 100.0)
                    self.slider_widgets["V_hsv"][0].set_gradient([
                        (0.0, QColor(int(rv0), int(gv0), int(bv0))),
                        (1.0, QColor(int(rv1), int(gv1), int(bv1))),
                    ])

        # 3) VHSV Sliders
        if should_update("VHSV"):
            need_h = "H_vhsv" in self.slider_widgets and _should_update_slider_channel(self, "H_vhsv", force)
            need_s = "S_vhsv" in self.slider_widgets and _should_update_slider_channel(self, "S_vhsv", force)
            need_v = "V_vhsv" in self.slider_widgets and _should_update_slider_channel(self, "V_vhsv", force)
            if need_h:
                self.slider_widgets["H_vhsv"][0].set_gradient(_hue_rainbow_stops())
            if need_s or need_v:
                h_vhsv, s_vhsv, v_vhsv = current.vhsv if matches_current else rgb_to_vhsv(r, g, b)
                if need_s:
                    self.slider_widgets["S_vhsv"][0].set_gradient(
                        _sample_channel_stops(lambda val: vhsv_to_rgb(h_vhsv, val, v_vhsv), 0.0, 100.0, 17)
                    )
                if need_v:
                    self.slider_widgets["V_vhsv"][0].set_gradient(
                        _sample_channel_stops(lambda val: vhsv_to_rgb(h_vhsv, s_vhsv, val), 0.0, 100.0, 17)
                    )

        # 4) HSL Sliders
        if should_update("HSL"):
            need_h = _should_update_slider_channel(self, "H_hsl", force)
            need_l = _should_update_slider_channel(self, "L_hsl", force)
            need_s = _should_update_slider_channel(self, "S_hsl", force)
            if need_h:
                self.slider_widgets["H_hsl"][0].set_gradient(_hue_rainbow_stops())
            if need_l or need_s:
                if matches_current:
                    h_hsl, l_hsl, s_hsl = _get_hsv()[0] / 360, current.hls[1] / 100, current.hls[2] / 100
                else:
                    h_hsl, l_hsl, s_hsl = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
                if need_l:
                    rl0, gl0, bl0 = colorsys.hls_to_rgb(h_hsl, 0.0, s_hsl)
                    rl05, gl05, bl05 = colorsys.hls_to_rgb(h_hsl, 0.5, s_hsl)
                    rl1, gl1, bl1 = colorsys.hls_to_rgb(h_hsl, 1.0, s_hsl)
                    self.slider_widgets["L_hsl"][0].set_gradient([
                        (0.0, QColor(int(rl0 * 255), int(gl0 * 255), int(bl0 * 255))),
                        (0.5, QColor(int(rl05 * 255), int(gl05 * 255), int(bl05 * 255))),
                        (1.0, QColor(int(rl1 * 255), int(gl1 * 255), int(bl1 * 255))),
                    ])
                if need_s:
                    rs0, gs0, bs0 = colorsys.hls_to_rgb(h_hsl, l_hsl, 0.0)
                    rs1, gs1, bs1 = colorsys.hls_to_rgb(h_hsl, l_hsl, 1.0)
                    self.slider_widgets["S_hsl"][0].set_gradient([
                        (0.0, QColor(int(rs0 * 255), int(gs0 * 255), int(bs0 * 255))),
                        (1.0, QColor(int(rs1 * 255), int(gs1 * 255), int(bs1 * 255))),
                    ])

        # 5) LAB Sliders (multi-stop perceptual sampling avoids muddy mid-gray ramps)
        if should_update("LAB"):
            if "L_lab" in self.slider_widgets and "a_lab" in self.slider_widgets and "b_lab" in self.slider_widgets:
                l_lab = float(self.slider_widgets["L_lab"][0].value())
                a_lab = float(self.slider_widgets["a_lab"][0].value())
                b_lab = float(self.slider_widgets["b_lab"][0].value())
            else:
                l_lab, a_lab, b_lab = rgb_to_lab(r, g, b)
            if _should_update_slider_channel(self, "L_lab", force):
                self.slider_widgets["L_lab"][0].set_gradient(
                    _sample_channel_stops(lambda val: lab_to_rgb(val, a_lab, b_lab), 0.0, 100.0, 5)
                )
            if _should_update_slider_channel(self, "a_lab", force):
                self.slider_widgets["a_lab"][0].set_gradient(
                    _sample_channel_stops(lambda val: lab_to_rgb(l_lab, val, b_lab), -128.0, 127.0, 9)
                )
            if _should_update_slider_channel(self, "b_lab", force):
                self.slider_widgets["b_lab"][0].set_gradient(
                    _sample_channel_stops(lambda val: lab_to_rgb(l_lab, a_lab, val), -128.0, 127.0, 9)
                )

        # 6) OKLab Sliders
        if should_update("OKLab"):
            if "L_oklab" in self.slider_widgets and "a_oklab" in self.slider_widgets and "b_oklab" in self.slider_widgets:
                L_oklab = self.slider_widgets["L_oklab"][0].value() / 100.0
                a_oklab = self.slider_widgets["a_oklab"][0].value() / 100.0
                b_oklab = self.slider_widgets["b_oklab"][0].value() / 100.0
            else:
                L_oklab, a_oklab, b_oklab = rgb_to_oklab(r, g, b)
            self._set_oklab_gradients(L_oklab, a_oklab, b_oklab, force=force)

        # 7) OKLCh Sliders
        if should_update("OKLCh"):
            self._update_oklch_slider_gradients(force_hidden=force)

    def _compute_lab_L_gamut_range(self, include_current=False):
        """Return (min_L, max_L) for L_lab at the snapshot LAB chromaticity."""
        if "a_lab" not in self.slider_widgets or "b_lab" not in self.slider_widgets:
            return 0, 100
        a_fixed = getattr(self, '_gamut_lab_a', None)
        b_fixed = getattr(self, '_gamut_lab_b', None)
        if a_fixed is None or b_fixed is None:
            return 0, 100
        def in_gamut(L):
            rr, gg, bb = lab_to_rgb(L, a_fixed, b_fixed)
            return 0.0 <= rr <= 255.0 and 0.0 <= gg <= 255.0 and 0.0 <= bb <= 255.0
        current_L = None
        if "L_lab" in self.slider_widgets:
            current_L = self.slider_widgets["L_lab"][0].value()
        return self._compute_L_gamut_range(
            in_gamut, current_L=current_L, as_int=True,
            include_current=include_current)

    @staticmethod
    def _compute_L_gamut_range(in_gamut, current_L=None, as_int=True,
                               include_current=False):
        """Shared binary search: find [min_L, max_L] of in-gamut L values.

        Does NOT assume L=50 is in gamut — high-chroma colours near the
        gamut boundary can push mid-L out of gamut while low/high L
        remain valid.  Scans for any in-gamut reference point first (prioritizing
        current_L if valid), then searches outward in both directions from it.
        """
        # ── Find any in-gamut reference L ──
        ref_L = None
        if current_L is not None and 0.0 <= current_L <= 100.0 and in_gamut(current_L):
            ref_L = float(current_L)
        else:
            for test_L in (50.0, 60.0, 40.0, 70.0, 30.0, 80.0, 20.0, 90.0, 10.0,
                           0.0, 100.0, 25.0, 35.0, 45.0, 55.0, 65.0, 75.0, 85.0, 95.0, 5.0, 15.0):
                if in_gamut(test_L):
                    ref_L = test_L
                    break
        if ref_L is None:
            return (0, 100) if as_int else (0.0, 100.0)  # colour is unreachable at this chromaticity

        # ── min_L: lowest in-gamut L ──
        if in_gamut(0.0):
            min_L = 0.0
        else:
            lo, hi = 0.0, ref_L
            for _ in range(24):
                mid = (lo + hi) * 0.5
                if in_gamut(mid):
                    hi = mid
                else:
                    lo = mid
            min_L = hi

        # ── max_L: highest in-gamut L ──
        if in_gamut(100.0):
            max_L = 100.0
        else:
            lo, hi = ref_L, 100.0
            for _ in range(24):
                mid = (lo + hi) * 0.5
                if in_gamut(mid):
                    lo = mid
                else:
                    hi = mid
            max_L = lo

        # The handle may have been dragged outside the colour's real gamut.
        # Keep it inside the marked range so the rail follows the handle
        # instead of leaving it in the grey zone; the chromaticity itself is
        # preserved separately by the L-only drag path.
        if include_current and current_L is not None and 0.0 <= current_L <= 100.0:
            if as_int:
                min_L = min(min_L, int(round(current_L)))
                max_L = max(max_L, int(round(current_L)))
            else:
                min_L = min(min_L, float(current_L))
                max_L = max(max_L, float(current_L))
        if as_int:
            return int(round(min_L)), int(round(max_L))
        return round(min_L, 1), round(max_L, 1)

    def _compute_oklab_L_gamut_range(self, include_current=False):
        """Return (min_L, max_L) for L_oklab at the snapshot OKLab chromaticity."""
        if "a_oklab" not in self.slider_widgets or "b_oklab" not in self.slider_widgets:
            return 0, 100
        a_fixed = getattr(self, '_gamut_oklab_a', None)
        b_fixed = getattr(self, '_gamut_oklab_b', None)
        if a_fixed is None or b_fixed is None:
            return 0, 100
        def in_gamut(L):
            rr, gg, bb = oklab_to_rgb(L / 100.0, a_fixed, b_fixed, snap_gray=False)
            return 0.0 <= rr <= 255.0 and 0.0 <= gg <= 255.0 and 0.0 <= bb <= 255.0
        current_L = None
        if "L_oklab" in self.slider_widgets:
            current_L = self.slider_widgets["L_oklab"][0].value()
        return self._compute_L_gamut_range(
            in_gamut, current_L=current_L, as_int=True,
            include_current=include_current)

    def _compute_oklch_L_gamut_range(self, include_current=False):
        """Return (min_L, max_L) for L_oklch at the snapshot chromaticity."""
        if "C_oklch" not in self.slider_widgets or "h_oklch" not in self.slider_widgets:
            return 0, 100
        if "L_oklch" not in self.slider_widgets:
            return 0, 100
        c_val = self._gamut_oklch_C
        h_val = self._gamut_oklch_h
        if c_val is None or h_val is None or c_val < 0.001:
            return 0, 100
        low, high = oklch_lightness_range(c_val, h_val)
        mn, mx = round(low * 100), round(high * 100)
        if include_current:
            lightness = self.slider_widgets["L_oklch"][0].value()
            mn, mx = min(mn, lightness), max(mx, lightness)
        return mn, mx

    def _update_lab_slider_gamut_range(self, include_current=False):
        """Update the vertical LabSlider's out-of-gamut L range
        based on the current LabSquare (a, b) and render mode."""
        if not hasattr(self, 'lab_square') or not hasattr(self, 'lab_slider'):
            return
        mode = self.lab_square.render_mode
        if self.lab_square.isVisible():
            a_val = self.lab_square.a
            b_val = self.lab_square.b
        elif mode == "oklab":
            a_val = getattr(self, "_gamut_oklab_a", self.lab_square.a)
            b_val = getattr(self, "_gamut_oklab_b", self.lab_square.b)
        else:
            a_val = getattr(self, "_gamut_lab_a", self.lab_square.a)
            b_val = getattr(self, "_gamut_lab_b", self.lab_square.b)

        current_L = getattr(self.lab_slider, "L", getattr(self.lab_square, "L", None))
        self.lab_slider.set_in_gamut_range(*lab_lightness_range(
            mode, a_val, b_val, current_L, include_current))
        for page in standalone_lab_pages(self):
            try:
                square, slider = page.lab_square, page.lab_slider
                slider.set_in_gamut_range(*lab_lightness_range(
                    square.render_mode, square.a, square.b, slider.L, include_current))
            except (RuntimeError, AttributeError):
                continue

    def _update_all_L_gamut_ranges(self, *, force: bool = False):
        """Update out-of-gamut visual marking on all visible L sliders."""
        if not hasattr(self, 'slider_widgets'):
            return
        source = getattr(self, "_last_update_source", "")
        dirty_l = _dirty_l_gamut_channels(self)
        # L_lab
        if "L_lab" in self.slider_widgets:
            if not force and not _is_slider_channel_visible(self, "L_lab"):
                dirty_l.add("L_lab")
            else:
                dirty_l.discard("L_lab")
                mn, mx = self._compute_lab_L_gamut_range(
                    include_current=(source == "sliders_lab_L"))
                self.slider_widgets["L_lab"][0].set_in_gamut_range(mn, mx)
        # L_oklab
        if "L_oklab" in self.slider_widgets:
            if not force and not _is_slider_channel_visible(self, "L_oklab"):
                dirty_l.add("L_oklab")
            else:
                dirty_l.discard("L_oklab")
                mn, mx = self._compute_oklab_L_gamut_range(
                    include_current=(source == "sliders_oklab_L"))
                self.slider_widgets["L_oklab"][0].set_in_gamut_range(mn, mx)
        # L_oklch
        if "L_oklch" in self.slider_widgets:
            if not force and not _is_slider_channel_visible(self, "L_oklch"):
                dirty_l.add("L_oklch")
            else:
                dirty_l.discard("L_oklch")
                mn, mx = self._compute_oklch_L_gamut_range(
                    include_current=(source == "sliders_oklch_L"))
                self.slider_widgets["L_oklch"][0].set_in_gamut_range(mn, mx)
        # Vertical LabSlider
        self._update_lab_slider_gamut_range(
            include_current=(source in ("sliders_lab_L", "sliders_oklab_L")))

    def _iter_readouts(self):
        """Yield all live inline readouts, including inactive tabs and floats."""
        for _ro_attr in ("readout_wheel", "readout_lab"):
            _ro = getattr(self, _ro_attr, None)
            if _ro is not None:
                yield _ro
        _swatch_ro = getattr(mounted(self, "swatch_bar"), "readout", None)
        if _swatch_ro is not None:
            yield _swatch_ro
        for page in (*decorated_wheels(self), *standalone_lab_pages(self)):
            _ro = getattr(page, "readout", None)
            if _ro is not None:
                yield _ro

    def _project_color(self, color: Color, source: str = "", hsv=None):
        """Project a unified :class:`Color` onto every widget (single fan-out).

        The Color already carries every space (computed exactly once by
        ui.color_model) plus its native source space, so this only fans the
        snapshot out to the UI and the sync backend.  It records the source
        space/values and delegates to :meth:`update_ui_colors`, which consumes
        the precomputed hsv/oklch/oklab hints without any RGB round-trip.

        *hsv* optionally overrides the H/S/V used for display — used by the
        companion sync read-back to honour CSP's reported hue/saturation
        through grayscale/black (where RGB carries no hue/sat info).
        """
        # Keep color_state.current in sync with every projected color.  Some
        # callers (slot changes, history picks, external active-slot changes)
        # build a Color directly and would otherwise leave color_state pointing
        # at the previous active slot's color.
        prev_color = getattr(self.color_state, "current", None)
        self.color_state.apply(color)
        sv_lock = getattr(self, "sv_lock", None)
        if (sv_lock is not None and sv_lock.enabled
                and not getattr(self, "_sv_lock_projection", False)):
            _is_sync_echo = (
                source == "sync"
                and prev_color is not None
                # A single RGB step can enter or leave the neutral axis.
                # Reusing a black/white anchor would erase that new tint.
                and (color.rgb == prev_color.rgb or (
                    len(set(color.rgb)) > 1 and len(set(prev_color.rgb)) > 1
                    and all(abs(a - b) <= 1 for a, b in zip(color.rgb, prev_color.rgb))
                ))
            )
            if not _is_sync_echo:
                sv_lock.capture(color)
        self._source_space = color.source_space
        self._source_values = self._color_source_dict(color)
        self._current_rgb_float = color.rgb_float
        self._display_hsv_override = (color, hsv) if hsv is not None else None
        resolved_hsv = display_hsv(self, color)
        iter_ro = getattr(self, "_iter_readouts", None)
        if callable(iter_ro):
            pbox = getattr(self, "preview_box", None)
            other_qcolor = None
            if pbox is not None:
                other_qcolor = pbox.bg_color if getattr(self, "active_slot", "fg") == "fg" else pbox.fg_color
            for _ro in iter_ro():
                if other_qcolor is not None and hasattr(_ro, "set_compare_bg"):
                    _ro.set_compare_bg(other_qcolor)
                if (
                    hasattr(_ro, "isVisible")
                    and not _ro.isVisible()
                    and hasattr(_ro, "set_color_deferred")
                ):
                    _ro.set_color_deferred(color, resolved_hsv)
                else:
                    _ro.set_color(color, resolved_hsv)
        try:
            self.update_ui_colors(color.r, color.g, color.b, source=source,
                                  hsv=resolved_hsv,
                                  oklch=color.oklch, oklab=color.oklab,
                                  rgb_float=color.rgb_float,
                                  lab=color.lab,
                                  vhsv=color.vhsv, hls=color.hls)
        except TypeError:
            self.update_ui_colors(color.r, color.g, color.b, source=source,
                                  hsv=resolved_hsv,
                                  oklch=color.oklch, oklab=color.oklab)
        sync_wheels = getattr(self, "_sync_other_wheels", None)
        if callable(sync_wheels):
            sync_wheels()

    def _color_source_dict(self, color: Color):
        """Convert a Color's mapped source coordinates into the dict form the
        sync/history layers expect (keyed by the channel names per space)."""
        names = getattr(self, "_SOURCE_CHANNELS", {}).get(color.source_space)
        if not names:
            return None
        coords = color.to(color.source_space)
        return {ch: float(v) for ch, v in zip(names, coords)}

    def _color_from_source(self, space, values_dict, fallback_rgb):
        """Rebuild a Color from a persisted source (space + channel dict).

        Falls back to an RGB-derived Color when the saved source is missing
        or malformed (e.g. a legacy entry without source info).
        """
        names = getattr(self, "_SOURCE_CHANNELS", {}).get(space)
        if names and values_dict:
            try:
                return self.color_state.preview(space, tuple(float(values_dict[ch]) for ch in names))
            except (KeyError, TypeError, ValueError):
                pass
        return self.color_state.preview("rgb", fallback_rgb)

    def update_ui_colors(self, r, g, b, source="", hsv=None, oklch=None, oklab=None, rgb_float=None, lab=None, vhsv=None, hls=None):
        if isinstance(self, QWidget) and not self.isVisible():
            self._picker_refresh_pending = True
        self._last_update_source = source
        r_i, g_i, b_i = int(round(r)), int(round(g)), int(round(b))
        self.current_rgb = (r_i, g_i, b_i)
        if rgb_float is None:
            rgb_float = getattr(self, "_current_rgb_float", (float(r), float(g), float(b)))
        self._current_rgb_float = rgb_float
        rf, gf, bf = rgb_float
        color = QColor(r_i, g_i, b_i)

        # User picked a new real color (wheel/slider/picker/history/CSP
        # read-back) → clear the transparent state on the active slot.
        # init/slot_change/swap are internal state transitions that must
        # NOT clear it (swap already exchanged the flags).
        if source not in ("init", "slot_change", "swap"):
            if self.active_slot == "fg":
                self._fg_transparent = False
            else:
                self._bg_transparent = False
        self.preview_box.set_transparent("fg", self._fg_transparent)
        self.preview_box.set_transparent("bg", self._bg_transparent)

        # 1) Update before/after comparison anchor BEFORE overwriting the swatch.
        compare = getattr(self, "color_compare", None)
        if compare is not None:
            if self.active_slot == "fg":
                prev_color = QColor(self.preview_box.fg_color)
                prev_space = getattr(self, "_fg_source_space", "rgb")
                prev_values = getattr(self, "_fg_source_values", None)
            else:
                prev_color = QColor(self.preview_box.bg_color)
                prev_space = getattr(self, "_bg_source_space", "rgb")
                prev_values = getattr(self, "_bg_source_values", None)
            if source in ("init", "picker", "sync", "compare_revert"):
                prev_space = getattr(self, "_source_space", prev_space)
                prev_values = getattr(self, "_source_values", prev_values)
            compare.on_color_change(
                self.active_slot, prev_color, prev_space, prev_values, color, source,
            )

        # 2) Sync swatches based on active slot
        if self.active_slot == "fg":
            self.preview_box.fg_color = color
        else:
            self.preview_box.bg_color = color
        self.preview_box.update_slot_borders(self.active_slot)
        cmp_color, cmp_active = (
            compare.get_slot_compare(self.active_slot) if compare is not None else (None, False)
        )
        cmp_animate = source not in ("init", "slot_change", "swap")
        if hasattr(self.preview_box, "set_compare_state"):
            self.preview_box.set_compare_state(cmp_color, cmp_active, animate=cmp_animate)
        iter_previews = getattr(self, "_iter_floating_previews", None)
        floating_boxes = (iter_previews() if callable(iter_previews)
                          else getattr(self, "_floating_preview_boxes", []))
        for _pbox in floating_boxes:
            try:
                _pbox.set_colors(QColor(self.preview_box.fg_color),
                                 QColor(self.preview_box.bg_color))
                _pbox.set_transparent("fg", self._fg_transparent)
                _pbox.set_transparent("bg", self._bg_transparent)
                _pbox.update_slot_borders(self.active_slot)
                if hasattr(_pbox, "set_compare_state"):
                    _pbox.set_compare_state(cmp_color, cmp_active, animate=cmp_animate)
            except RuntimeError:
                continue

        # Persist source to the active slot (skip for slot_change/swap — those
        # restore, not overwrite, the per-slot source).
        if source not in ("slot_change", "swap") and self._source_values:
            if self.active_slot == "fg":
                self._fg_source_space = self._source_space
                self._fg_source_values = self._source_values
            else:
                self._bg_source_space = self._source_space
                self._bg_source_values = self._source_values

        # Clear the intermediate mixer's active ring marker when another source
        # sets a color that no longer matches it.
        if source != "mixer" and hasattr(self, "color_mixer"):
            self.color_mixer.sync_external_color(r_i, g_i, b_i)
        if mounted(self, "shading_ramp") is not None:
            if source == "init":
                self.shading_ramp.set_base_color(r_i, g_i, b_i, force=True)
            elif source != "shading_ramp":
                if self._is_slider_group_visible("ShadingRamp"):
                    self.shading_ramp.sync_external_color(r_i, g_i, b_i)
                else:
                    self.shading_ramp._pending_external_rgb = (r_i, g_i, b_i)
        if source != "mixing_pad" and mounted(self, "mixing_pad") is not None:
            self.mixing_pad.sync_external_color(r_i, g_i, b_i)
        for cg_panel in getattr(self, "color_group_panels", {}).values():
            cg_panel.sync_external_color(r_i, g_i, b_i)

        # 2) Seed the picker before first show. _project_color already syncs
        # every visible wheel, including color_wheel if it has been docked.
        # A separate write here would bypass the drag and no-op guards.
        if source == "init":
            self._sync_wheel_page(self.color_wheel)

        # 3) Sync LAB Square / Slider (Only if visible or during init)
        lab_source = getattr(self, "_lab_square_source", None)
        if (source == "init"
                or (source != "lab" or lab_source is not self.lab_square)
                and self.lab_square.isVisible()):
            sync_lab_color(self, rgb_float=rgb_float, oklab=oklab, lab=lab)
        # Every standalone LAB page follows the same central colour; the page
        # that produced this event already has it and is skipped.
        for lab_page in standalone_lab_pages(self):
            try:
                lsq = getattr(lab_page, "lab_square", None)
                lsl = getattr(lab_page, "lab_slider", None)
                if getattr(lsq, "dragging", False) or getattr(lsl, "dragging", False):
                    # Keep the handle under the pointer. Reconcile a newer
                    # external colour or an SV-locked projection on release.
                    lab_page._sync_after_drag = (lsq is not lab_source
                                                 or getattr(self, "_sv_lock_projection", False))
                elif lsq is not lab_source:
                    is_hidden_page = (
                        source != "init"
                        and hasattr(lab_page, "isVisible")
                        and not lab_page.isVisible()
                        and (
                            not getattr(lab_page, "is_floating_lab_page", False)
                            or getattr(lab_page, "_was_shown_once", False)
                            or (hasattr(lab_page, "parentWidget") and lab_page.parentWidget() is not None)
                        )
                    )
                    if is_hidden_page:
                        lab_page._pending_owner_sync = True
                    else:
                        lab_page._sync_lab_from_owner()
            except (RuntimeError, AttributeError):
                continue

        # 4) Sync Sliders
        # Block signals for all sliders during sync
        all_chans = ["R", "G", "B", "H_hsv", "S_hsv", "V_hsv", "H_vhsv", "S_vhsv", "V_vhsv", "H_hsl", "L_hsl", "S_hsl", "L_lab", "a_lab", "b_lab", "L_oklab", "a_oklab", "b_oklab", "L_oklch", "C_oklch", "h_oklch"]
        for chan in all_chans:
            if chan in self.slider_widgets:
                self.slider_widgets[chan][0].blockSignals(True)
            
        # RGB Values
        if source != "sliders_rgb":
            self.slider_widgets["R"][0].setValue(r_i)
            self.slider_widgets["G"][0].setValue(g_i)
            self.slider_widgets["B"][0].setValue(b_i)
        
        # The originating widget may be in a different window or using a
        # cross-space lock. All channels describe the same mapped snapshot.
        if source != "sliders_hsv":
            h_hsv, s_hsv, v_hsv = hsv if hsv is not None else rgb_to_hsv(rf, gf, bf)
            if source != "sliders_hsv_S":
                self.slider_widgets["S_hsv"][0].setValue(round(s_hsv))
            self.slider_widgets["V_hsv"][0].setValue(round(v_hsv))
            if source != "sliders_hsv_H" and (s_hsv > 0 or hsv is not None):
                _set_hue_slider(self.slider_widgets["H_hsv"][0], h_hsv)
        
        # VHSV Values
        if source != "sliders_vhsv":
            h_vhsv, s_vhsv, v_vhsv = vhsv if vhsv is not None else rgb_to_vhsv(rf, gf, bf)
            if "S_vhsv" in self.slider_widgets and source != "sliders_vhsv_S":
                self.slider_widgets["S_vhsv"][0].setValue(round(s_vhsv))
            if "V_vhsv" in self.slider_widgets:
                self.slider_widgets["V_vhsv"][0].setValue(round(v_vhsv))
            if "H_vhsv" in self.slider_widgets:
                if source != "sliders_vhsv_H" and (s_vhsv > 0 or vhsv is not None):
                    _set_hue_slider(self.slider_widgets["H_vhsv"][0], h_vhsv)
        
        # HSL Values
        if source != "sliders_hsl":
            h_deg, l_hsl, s_hsl = hls if hls is not None else rgb_to_hsl(rf, gf, bf)
            if hsv is not None:
                h_deg = hsv[0]
            if source != "sliders_hsl_H":
                _set_hue_slider(self.slider_widgets["H_hsl"][0], h_deg)
            self.slider_widgets["L_hsl"][0].setValue(round(l_hsl))
            if source != "sliders_hsl_S":
                self.slider_widgets["S_hsl"][0].setValue(round(s_hsl))
        
        # LAB Values
        if source != "sliders_lab":
            l_lab, a_lab, b_lab = lab if lab is not None else rgb_to_lab(rf, gf, bf)
            self.slider_widgets["L_lab"][0].setValue(round(l_lab))
            # An L-only drag must not overwrite the chroma handles: at L=0/100
            # the gamut maps the colour to gray, and snapping a/b to (0, 0)
            # destroys the user's chroma for the way back up.
            if source not in ("sliders_lab_L", "sliders_lab_a"):
                self.slider_widgets["a_lab"][0].setValue(round(a_lab))
            if source not in ("sliders_lab_L", "sliders_lab_b"):
                self.slider_widgets["b_lab"][0].setValue(round(b_lab))
        
        # OKLab Values
        if source != "sliders_oklab":
            if oklab is not None:
                L_ok, a_ok, b_ok = oklab
            else:
                L_ok, a_ok, b_ok = rgb_to_oklab(rf, gf, bf)
            if "L_oklab" in self.slider_widgets:
                self.slider_widgets["L_oklab"][0].setValue(round(L_ok * 100))
            if source not in ("sliders_oklab_L", "sliders_oklab_a"):
                self.slider_widgets["a_oklab"][0].setValue(round(a_ok * 100))
            if source not in ("sliders_oklab_L", "sliders_oklab_b"):
                self.slider_widgets["b_oklab"][0].setValue(round(b_ok * 100))
        
        # Keep unrounded coordinates for both track projection and the readout.
        coords = oklch if oklch is not None else rgb_to_oklch(rf, gf, bf)
        editing_lc = source in ("sliders_oklch_L", "sliders_oklch_C")
        locked_c = source == "sliders_oklch_C" and getattr(self, "_sv_lock_projection", False)
        if not editing_lc or locked_c:
            self.slider_widgets["L_oklch"][0].setValue(round(coords[0] * 100))
            if source != "sliders_oklch_h":
                _set_hue_slider(self.slider_widgets["h_oklch"][0], coords[2])
        if source != "sliders_oklch_C" or self._oklch_chroma_clipped():
            self._project_chroma_slider(coords)

        for chan in all_chans:
            if chan in self.slider_widgets:
                self.slider_widgets[chan][0].blockSignals(False)

        # Update labels and gradient stylesheets
        readout_style = getattr(self, "_slider_readout_style", "default")
        for chan in all_chans:
            if chan in self.slider_widgets:
                slider, label = self.slider_widgets[chan]
                formatter = slider_value_formatter(chan, readout_style)
                label.setText(formatter(slider_readout_value(chan, slider)))
            
        # ── Gamut-range chromaticity snapshots ─────
        # Direct high-precision floats: inside gamut, coordinates are constant (zero jitter).
        # When dragged out of gamut, Color.from_space / LabSquare gamut-maps to the boundary
        # so the effective range dynamically tracks the handle out of the original range.
        if source != "sliders_oklab_L":
            if oklab is not None:
                _, a_ok, b_ok = oklab
            else:
                _, a_ok, b_ok = rgb_to_oklab(rf, gf, bf)
            self._gamut_oklab_a = a_ok
            self._gamut_oklab_b = b_ok

        if source != "sliders_lab_L":
            if lab is not None:
                _, a_lb, b_lb = lab
            else:
                _, a_lb, b_lb = rgb_to_lab(rf, gf, bf)
            self._gamut_lab_a = a_lb
            self._gamut_lab_b = b_lb

        if oklch is not None:
            _, c_ok, h_ok = oklch
        else:
            _, c_ok, h_ok = rgb_to_oklch(rf, gf, bf)
        self._gamut_oklch_C = c_ok
        self._gamut_oklch_h = h_ok

        # Heavy visual-only cosmetics (slider groove gradients + L out-of-gamut
        # masks) are deferred + coalesced so they never block the dragged
        # widget's paint. This is what keeps every slider handle and the color
        # wheel indicator perfectly following the cursor on every mouse move;
        # the colored groove bars / grayed gamut regions trail by ≤~16ms.
        self._schedule_deferred_color_updates(r_i, g_i, b_i, rgb_float=(rf, gf, bf))

        # 5) Push to drawing software — delegated to SyncMixin so the god
        # class no longer owns the companion/memory write path.
        self._push_color_to_sync(r_i, g_i, b_i, source, hsv)
