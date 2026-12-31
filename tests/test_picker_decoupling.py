"""Batch 1: core picker decoupling, sync truth, scope soft-hide and layout.

The tests are split in two layers:

* focused unit tests use small fakes so the exact rule (which HSV is pushed,
  which page the stack keeps, which panel ids are soft-hidden) is asserted
  without a display;
* one offscreen integration test drives a real ``MainWindow`` through the
  orthogonal visibility combinations, ringless mode, picker swatches and the
  empty-window guard.
"""

import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QTest

from core import config
from ui.color_conversions import rgb_to_hsv
from ui.color_model import Color, ColorState
from ui.panels import registry
from ui.panels import tree as dock
from ui.window.floating_mixin import FloatingPanelsMixin
from ui.window.layout import LayoutMixin
from ui.window.picker_actions import PickerActionsMixin
from ui.window.panels_mixin import PanelProviderMixin
from ui.window.picker_drop import PickerDropController
from ui.window.sync_mixin import SyncMixin

from .test_ringless_preview_support import qapp  # noqa: F401

_U32 = 4294967295

NEW_BOOL_KEYS = (
    "showColorWheel",
    "showLabVisualizer",
    "hideWheelAffectsFloating",
    "showPickerSwatches",
    "showSlidersSwatchBar",
    "swatchBarWideForeground",
)


def _scaled_hsv(h, s, v):
    return (round(h / 360 * _U32), round(s / 100 * _U32), round(v / 100 * _U32))


# ── 1. config schema and defaults ──────────────────────────────────────────


def test_schema_v9_forward_migration_and_defaults():
    assert config.CONFIG_SCHEMA_VERSION >= 9
    assert config.CONFIG_SCHEMA_KEY in config.default_hotkey_config()

    old = {"schemaVersion": 8, "showColorWheel": False, "custom": "keep"}
    migrated = config.migrate_config(dict(old))
    assert migrated["schemaVersion"] == config.CONFIG_SCHEMA_VERSION
    assert migrated["custom"] == "keep"
    assert migrated["showColorWheel"] is False

    defaults = config.default_hotkey_config()
    assert defaults["showColorWheel"] is True
    assert defaults["showLabVisualizer"] is True
    assert defaults["hideWheelAffectsFloating"] is False
    assert defaults["showPickerSwatches"] is True
    assert defaults["showSlidersSwatchBar"] is False
    assert defaults["orderSlidersSwatchBar"] == 0


def test_new_boolean_keys_are_sanitized_and_defaulted():
    for key in NEW_BOOL_KEYS:
        coerced = config._sanitize_types({key: 0})
        assert coerced[key] is False
        coerced = config._sanitize_types({key: 1})
        assert coerced[key] is True
        dropped = config._sanitize_types({key: "not-a-bool"})
        assert key not in dropped

    merged = config.merge_imported_config(
        {"schemaVersion": 8, "showColorWheel": 0, "showLabVisualizer": 1}
    )
    assert merged["showColorWheel"] is False
    assert merged["showLabVisualizer"] is True
    # Unknown/absent keys are back-filled from the defaults.
    assert merged["hideWheelAffectsFloating"] is False
    assert merged["showPickerSwatches"] is True
    assert merged["showSlidersSwatchBar"] is False


# ── 2. sync truth: hidden wheel HSV must not leak ──────────────────────────


class _FakeWheel:
    def __init__(self, h=200.0, s=90.0, v=90.0, *, visible=False, mode="hsv"):
        self.h, self.s, self.v = h, s, v
        self._visible = visible
        self.wheel_mode = mode
        self.dragging = False

    def isVisible(self):
        return self._visible

    def get_color(self):
        return (0, 0, 0)

    def set_color(self, *args, **kwargs):
        return True


class _FakePreview:
    def __init__(self, fg=(0, 0, 0), bg=(255, 255, 255)):
        self.fg_color = QColor(*fg)
        self.bg_color = QColor(*bg)


class _FakeSyncThread:
    software_mode = "companion"

    def __init__(self):
        self.calls = []

    def isRunning(self):
        return True

    def write_color(self, r, g, b, **kwargs):
        self.calls.append({"rgb": (r, g, b), **kwargs})


def _sync_harness(state=None):
    obj = object.__new__(SyncMixin)
    obj.sync_thread = _FakeSyncThread()
    obj.color_state = state or ColorState()
    obj.color_wheel = _FakeWheel(visible=False)
    obj.preview_box = _FakePreview()
    obj.slider_widgets = {}
    obj._source_space = None
    obj._source_values = None
    obj.active_slot = "fg"
    obj._fg_transparent = False
    obj._bg_transparent = False
    obj._suppress_external_slot_push = False
    return obj


def test_companion_push_uses_color_state_not_stale_hidden_wheel():
    state = ColorState()
    state.set_from("rgb", (12, 34, 56))
    obj = _sync_harness(state)
    obj.color_wheel = _FakeWheel(200.0, 90.0, 90.0, visible=False)

    obj._push_color_to_sync(12, 34, 56, "sliders_rgb", None)

    h, s, v = rgb_to_hsv(12, 34, 56)
    assert obj.sync_thread.calls[0]["hsv_u32"] == _scaled_hsv(h, s, v)
    # And specifically not the hidden wheel's stale HSV.
    assert obj.sync_thread.calls[0]["hsv_u32"] != _scaled_hsv(200.0, 90.0, 90.0)


def test_grayscale_preserves_hue_memory_for_push_and_u32_getter():
    state = ColorState()
    state.set_from("hsv", (210.0, 80.0, 70.0))
    state.set_from("rgb", (128, 128, 128))
    assert state._hue_hsv == pytest.approx(210.0)

    obj = _sync_harness(state)
    obj.color_wheel = _FakeWheel(5.0, 80.0, 70.0, visible=False)

    obj._push_color_to_sync(128, 128, 128, "sliders_rgb", None)
    pushed = obj.sync_thread.calls[0]["hsv_u32"]
    assert pushed[0] == round(210.0 / 360.0 * _U32)
    assert pushed[1] == 0

    raw = obj._get_hsv_u32_for_sync(0)
    assert raw[0] == round(210.0 / 360.0 * _U32)
    assert raw[1] == 0


def test_u32_getter_prefers_color_state_and_falls_back_to_slot_qcolor():
    state = ColorState()
    state.set_from("rgb", (40, 80, 120))
    obj = _sync_harness(state)
    obj.color_wheel = _FakeWheel(300.0, 90.0, 90.0, visible=False)

    h, s, v = rgb_to_hsv(40, 80, 120)
    assert obj._get_hsv_u32_for_sync(0) == _scaled_hsv(h, s, v)

    # No unified current colour: the active slot falls back to its QColor,
    # keeping the remembered hue through grayscale.
    state.current = None
    state._hue_hsv = 210.0
    obj.preview_box = _FakePreview(fg=(128, 128, 128))
    raw = obj._get_hsv_u32_for_sync(0)
    assert raw[0] == round(210.0 / 360.0 * _U32)
    assert raw[1] == 0


# ── 3/4. orthogonal picker visibility and ringless conflict ────────────────


class _Widget:
    def __init__(self, visible=True):
        self.visible = bool(visible)
        self.visible_calls = []

    def setVisible(self, value):
        self.visible = bool(value)
        self.visible_calls.append(bool(value))

    def isVisible(self):
        return self.visible

    def isHidden(self):
        return not self.visible

    def hide(self):
        self.visible = False

    def show(self):
        self.visible = True

    def raise_(self):
        pass


class _Stack(_Widget):
    def __init__(self, index=0, hidden=False):
        super().__init__(visible=not hidden)
        self.index = index
        self.min_h = 0
        self.max_h = 0
        self.height_value = 300

    def currentIndex(self):
        return self.index

    def setCurrentIndex(self, index):
        self.index = index

    def setMinimumHeight(self, value):
        self.min_h = int(value)

    def setMaximumHeight(self, value):
        self.max_h = int(value)

    def minimumHeight(self):
        return self.min_h

    def maximumHeight(self):
        return self.max_h

    def height(self):
        return self.height_value


class _TabBar(_Widget):
    def __init__(self):
        super().__init__(visible=True)
        self.items = []
        self.active = ""

    def set_return_hint(self, enabled):
        self.return_hint = enabled

    def set_tabs(self, items, active):
        self.items = list(items)
        self.active = active

    def count(self):
        return len(self.items)

    def tab_keys(self):
        return [key for key, _label in self.items]

    def current_key(self):
        return self.active


class _Pane:
    def __init__(self):
        self.readout_enabled = True
        self.extra_visible = None
        self.visible = True

    def isVisible(self):
        return self.visible

    def set_module_slot_reserved(self, _value):
        pass

    def set_ringless_layout(self, _layout):
        pass

    def set_readout_enabled(self, enabled):
        self.readout_enabled = bool(enabled)

    def _reposition_mode_button(self):
        pass

    def set_ringless_extra_visible(self, visible):
        self.extra_visible = bool(visible)


class _FakeDrop:
    owns = False

    def owns_panel(self, _panel_id):
        return self.owns

    def host_owning(self, panel_id):
        return self if self.owns_panel(panel_id) else None

    def center_shows_picker(self):
        return True

    def has_any_docks(self):
        return False


class _FakeLabSquare:
    L = 50.0

    def __init__(self):
        self.colors = []

    def set_color(self, r, g, b, block_signals=False):
        self.colors.append((r, g, b))
        return True


class _FakeLabSlider:
    def __init__(self):
        self.lightness = None

    def set_lightness(self, value):
        self.lightness = value


class _PickerHarness(PickerActionsMixin, LayoutMixin):
    def __init__(self, cfg, stack_index=0):
        self.cfg = dict(cfg)
        self.stack = _Stack(stack_index)
        self.picker_tab_bar = _TabBar()
        self.picker_tab_container = _Widget(True)
        self.preview_box = _Widget(True)
        self.wheel_grip_bar = _Widget(False)
        self.picker_top_gap = _Widget(False)
        self.pane_wheel = _Pane()
        self.pane_lab = _Pane()
        self.btn_mode_wheel = _Widget(True)
        self.btn_mode_lab = _Widget(False)
        self.btn_module = _Widget(True)
        self.btn_sv_lock = _Widget(True)
        self.lab_square = _FakeLabSquare()
        self.lab_slider = _FakeLabSlider()
        self.color_wheel = _FakeWheel()
        self.current_rgb = (10, 20, 30)
        self._current_module = "hsv"
        self._floating_wheel_pages = {}
        self.panel_host = None
        self.picker_drop = _FakeDrop()
        self.floating_windows = lambda: {}
        self._host_owned_wheel = lambda: False
        self._sync_band_spacers = lambda *args, **kwargs: None
        self._sync_empty_main_window_guard = lambda: None
        self._adjust_content_height = lambda: None
        self._place_sv_lock_button = None
        self._sync_readout_clearance = None


def _base_cfg(**overrides):
    cfg = dict(config.default_hotkey_config())
    cfg["panelDrag"] = False
    cfg.update(overrides)
    return cfg


def test_semantic_b_lab_only_forces_lab_and_disables_toggle():
    harness = _PickerHarness(
        _base_cfg(showColorWheel=False, showLabVisualizer=True), stack_index=0
    )
    harness._sync_picker_tab_bar()
    assert harness.stack.currentIndex() == 1
    assert harness.stack.isHidden() is False
    assert harness.preview_box.isVisible() is True
    assert harness.picker_tab_bar.tab_keys() == ["oklab"]

    harness.update_mode_buttons_visibility()
    assert harness.btn_mode_wheel.isHidden() is True
    assert harness.btn_mode_lab.isHidden() is True

    harness.toggle_picker_mode()
    assert harness.stack.currentIndex() == 1
    harness.toggle_lab_global()
    assert harness.stack.currentIndex() == 1


def test_semantic_c_wheel_only_forces_wheel_and_disables_toggle():
    harness = _PickerHarness(
        _base_cfg(showColorWheel=True, showLabVisualizer=False), stack_index=1
    )
    harness._sync_picker_tab_bar()
    assert harness.stack.currentIndex() == 0
    assert harness.stack.isHidden() is False

    harness.update_mode_buttons_visibility()
    assert harness.btn_mode_wheel.isHidden() is True
    assert harness.btn_mode_lab.isHidden() is True

    harness.toggle_picker_mode()
    assert harness.stack.currentIndex() == 0
    harness.toggle_lab_global()
    assert harness.stack.currentIndex() == 0


def test_semantic_a_collapses_stack_preview_sv_lock_and_readout():
    harness = _PickerHarness(
        _base_cfg(showColorWheel=False, showLabVisualizer=False), stack_index=0
    )
    harness.update_mode_buttons_visibility()

    assert harness.stack.isHidden() is True
    assert harness.stack.maximumHeight() == 0
    assert harness.stack.minimumHeight() == 0
    assert harness.preview_box.isHidden() is True
    assert harness.pane_wheel.extra_visible is False
    assert harness.pane_wheel.readout_enabled is False
    assert harness.pane_lab.readout_enabled is False
    assert harness._is_picker_explicitly_hidden() is True

    compact = harness._required_content_height(
        28, 0, 0, 0, 8, 4, min_height=44
    )
    assert compact < 240


def test_picker_swatches_off_hides_preview_but_keeps_wheel_visible():
    harness = _PickerHarness(
        _base_cfg(showColorWheel=True, showLabVisualizer=True,
                  showPickerSwatches=False),
        stack_index=0,
    )
    harness._sync_picker_tab_bar()
    assert harness.stack.isHidden() is False
    assert harness.preview_box.isHidden() is True


class _RinglessHarness(PickerActionsMixin, LayoutMixin):
    def __init__(self, cfg, hidden=True):
        self.cfg = dict(cfg)
        self.stack = _Stack(0, hidden=hidden)
        self.color_wheel = _Pane()
        self.wheel_panels = {}
        self._floating_wheel_pages = {}
        self.preview_box = _Widget(True)
        self.preview_box._ringless_layout = None
        self.preview_box.set_ringless_layout = lambda *args, **kwargs: None
        self.pane_wheel = _Pane()
        self.pane_lab = _Pane()
        self.lab_layout = SimpleNamespace(setContentsMargins=lambda *args: None)
        self.title_bar = SimpleNamespace(
            isVisible=lambda: False, height=lambda: 0)
        self.main_layout = SimpleNamespace(contentsMargins=lambda: SimpleNamespace(top=lambda: 0))
        self.picker_tab_bar = None
        self.wheel_grip_bar = None
        self.picker_top_gap = None
        self._width = 400

    def width(self):
        return self._width


def test_ringless_sync_does_not_reopen_collapsed_stack():
    harness = _RinglessHarness(
        _base_cfg(hideHueRing=True, showColorWheel=False,
                  showLabVisualizer=False, showPickerSwatches=True),
        hidden=True,
    )
    harness.stack.setMinimumHeight(0)
    harness.stack.setMaximumHeight(0)

    harness._sync_ringless_mode()

    assert harness.stack.minimumHeight() == 0
    assert harness.stack.maximumHeight() == 0
    assert harness.preview_box.isHidden() is True


def test_ringless_sync_hides_preview_when_swatches_disabled():
    harness = _RinglessHarness(
        _base_cfg(hideHueRing=True, showColorWheel=True,
                  showLabVisualizer=True, showPickerSwatches=False),
        hidden=False,
    )
    harness._sync_ringless_mode()
    assert harness.preview_box.isHidden() is True


# ── 7. empty-window guard ─────────────────────────────────────────────────


class _TitleBar(_Widget):
    def __init__(self, visible=False):
        super().__init__(visible=visible)
        self.forced_show = 0

    def show(self):
        self.forced_show += 1
        self.visible = True


class _GuardHarness(LayoutMixin):
    def __init__(self):
        self.cfg = {"showTitleBar": False}
        self.stack = _Stack(0, hidden=True)
        self.sliders_container = _Widget(False)
        self.panel_host = None
        self.picker_drop = None
        self.title_bar = _TitleBar(False)


def test_empty_window_forces_title_bar_and_restores_setting():
    harness = _GuardHarness()
    assert harness._has_any_visible_main_content() is False

    harness._sync_empty_main_window_guard()
    assert harness.title_bar.isHidden() is False
    assert harness._empty_window_forced_title_bar is True

    harness.stack.show()
    harness._sync_empty_main_window_guard()
    assert harness._empty_window_forced_title_bar is False
    assert harness.title_bar.isHidden() is True


# ── panel-host hidden set ─────────────────────────────────────────────────


class _ProviderHarness(PanelProviderMixin):
    def __init__(self, cfg):
        self.cfg = cfg
        self._current_module = "hsv"


def test_disabled_panel_ids_include_wheel_pages_only_for_scope_soft_hide():
    cfg = _base_cfg(
        showColorWheel=False,
        showLabVisualizer=True,
        hideWheelAffectsFloating=True,
    )
    host = _ProviderHarness(cfg)
    hidden = host._disabled_slider_panel_ids()
    for key in registry.WHEEL_MODULES:
        assert registry.wheel_panel_id(key) in hidden

    # The same switch alone (without hiding floating scope) must not hide
    # wheel pages that were dragged into the shared host.
    cfg["hideWheelAffectsFloating"] = False
    hidden = host._disabled_slider_panel_ids()
    assert not any(registry.is_wheel_panel(pid) for pid in hidden)

    cfg["hideWheelAffectsFloating"] = True
    cfg["showColorWheel"] = True
    hidden = host._disabled_slider_panel_ids()
    assert not any(registry.is_wheel_panel(pid) for pid in hidden)


# ── 6. explicit-hidden picker drop target ─────────────────────────────────


def _drop_controller(*, wheel_enabled=True, lab_enabled=True, hidden=True):
    controller = SimpleNamespace(
        owner=SimpleNamespace(
            cfg={
                "panelDrag": False,
                "showColorWheel": wheel_enabled,
                "showLabVisualizer": lab_enabled,
            },
            mapFromGlobal=lambda _pos: QPoint(10, 10),
            stack=_Stack(0, hidden=hidden),
            _wheel_float_origin={},
        ),
        center_tab_bar=_Widget(False),
        _picker_bounds_in_owner=lambda **kwargs: QRect(0, 0, 100, 100),
        _can_drop_onto_picker=lambda *args, **kwargs: True,
        center_shows_picker=lambda: True,
        window_edge_drop_at=lambda *args, **kwargs: None,
    )
    return controller


def test_collapsed_picker_drop_refuses_explicitly_disabled_wheel():
    controller = _drop_controller(wheel_enabled=False)
    assert PickerDropController.drop_target_at(
        controller, QPoint(10, 10), ("wheel.hsv",), from_floating=True
    ) is None


def test_collapsed_picker_drop_allows_enabled_wheel():
    controller = _drop_controller(wheel_enabled=True)
    hit = PickerDropController.drop_target_at(
        controller, QPoint(10, 10), ("wheel.hsv",), from_floating=True
    )
    assert hit is not None


def test_collapsed_picker_drop_refuses_explicitly_disabled_lab():
    controller = _drop_controller(lab_enabled=False)
    assert PickerDropController.drop_target_at(
        controller, QPoint(10, 10), ("lab.visualizer",), from_floating=True
    ) is None


# ── 5. Semantic C: non-destructive floating scope suppression ─────────────


class _FakeHost:
    def __init__(self):
        self.hidden_sets = []

    def set_hidden_panels(self, panel_ids, remount=True):
        self.hidden_sets.append(set(panel_ids))

    def visible_panels(self):
        return ()

    def widget_for(self, _panel_id):
        return None


class _FakeWindow:
    def __init__(self, panel_ids, page=None):
        self._pids = tuple(panel_ids)
        self._page = page
        self.panel_host = _FakeHost()
        self._visibility_suppressed = False
        self._foreground_hidden = False
        self._qr_hidden = False
        self.visible = True
        self.hide_calls = 0
        self.show_calls = 0
        self.native_calls = []

    @property
    def panel_ids(self):
        return self._pids

    def panel(self, _panel_id=None):
        return self._page

    def hide(self):
        self.hide_calls += 1
        self.visible = False

    def show_without_stealing_focus(self):
        self.show_calls += 1
        self.visible = True

    def force_native_visible(self, visible):
        self.native_calls.append(bool(visible))

    def set_foreground_hidden(self, hidden):
        self._foreground_hidden = bool(hidden)

    def isVisible(self):
        return self.visible


class _FakeFloatingPage:
    is_floating_wheel_page = True

    def __init__(self):
        self.lab_enabled = True
        self.view_mode = "lab"
        self.view_calls = []
        self.lab_calls = []

    def set_view_mode(self, mode, remember=False):
        self.view_calls.append((mode, remember))
        self.view_mode = mode

    def set_lab_enabled(self, enabled, remember=False):
        self.lab_calls.append((bool(enabled), remember))
        self.lab_enabled = bool(enabled)


class _FloatingHarness(FloatingPanelsMixin):
    def __init__(self, cfg, windows):
        self.cfg = cfg
        self._floating_windows_map = {str(i): w for i, w in enumerate(windows)}

    def isVisible(self):
        return True

    def _disabled_slider_panel_ids(self):
        return set()

    def _refresh_floating_hotkeys_state(self):
        pass


def test_semantic_c_soft_hides_and_restores_floating_wheel():
    cfg = _base_cfg(
        showColorWheel=False,
        showLabVisualizer=True,
        hideWheelAffectsFloating=True,
        floatingPanels={"wheel.hsv": {"rect": [10, 10, 200, 200]}},
        floatingWindowHotkeys={"wheel.hsv": {"tab_key": "T"}},
    )
    window = _FakeWindow(("wheel.hsv",))
    harness = _FloatingHarness(cfg, [window])

    harness.sync_floating_picker_visibility()
    assert window._visibility_suppressed is True
    assert window.hide_calls == 1
    assert cfg["floatingPanels"] == {"wheel.hsv": {"rect": [10, 10, 200, 200]}}
    assert cfg["floatingWindowHotkeys"] == {"wheel.hsv": {"tab_key": "T"}}

    # The foreground restore must not wake a scope-suppressed window.
    window.show_calls = 0
    harness.set_floating_foreground_visible(True)
    assert window.show_calls == 0

    cfg["showColorWheel"] = True
    harness.sync_floating_picker_visibility()
    assert window._visibility_suppressed is False
    assert window.show_calls == 1
    assert window.native_calls[-1] is True


def test_semantic_c_mixed_window_soft_hides_only_suppressed_page():
    cfg = _base_cfg(
        showColorWheel=False,
        showLabVisualizer=True,
        hideWheelAffectsFloating=True,
    )
    window = _FakeWindow(("wheel.hsv", "sliders.hsv"))
    harness = _FloatingHarness(cfg, [window])

    harness.sync_floating_picker_visibility()
    assert window._visibility_suppressed is False
    assert window.hide_calls == 0
    assert window.panel_host.hidden_sets[-1] == {"wheel.hsv"}


def test_semantic_c_lab_scope_soft_hides_lab_window():
    cfg = _base_cfg(
        showColorWheel=True,
        showLabVisualizer=False,
        hideWheelAffectsFloating=True,
    )
    window = _FakeWindow(("lab.visualizer",))
    harness = _FloatingHarness(cfg, [window])

    harness.sync_floating_picker_visibility()
    assert window._visibility_suppressed is True
    assert window.hide_calls == 1


def test_lab_visibility_never_reactivates_embedded_lab_on_a_wheel():
    cfg = _base_cfg(
        showColorWheel=True,
        showLabVisualizer=False,
        hideWheelAffectsFloating=True,
    )
    page = _FakeFloatingPage()
    window = _FakeWindow(("wheel.hsv",), page=page)
    harness = _FloatingHarness(cfg, [window])

    harness.sync_floating_picker_visibility()
    assert not page.view_calls and not page.lab_calls
    assert not window._visibility_suppressed

    cfg["showLabVisualizer"] = True
    harness.sync_floating_picker_visibility()
    assert not page.view_calls and not page.lab_calls
    assert not window._visibility_suppressed


# ── 8. standalone swatch bar panel ────────────────────────────────────────


def test_swatch_bar_registration_keeps_the_satellite_contract():
    assert registry.SWATCH_BAR == "swatch_bar"
    # The picker's satellites must stay exactly as they were: the standalone
    # bar is a sibling panel, not a replacement for the overlay swatches.
    assert registry.satellites_of(registry.PICKER) == (
        registry.LIGHTNESS, registry.SWATCHES)
    assert registry.SWATCH_BAR not in registry.satellites_of(registry.PICKER)
    assert registry.group_of(registry.SWATCH_BAR) == "SwatchBar"
    assert registry.panel_id_for_group("SwatchBar") == registry.SWATCH_BAR
    spec = registry.panel(registry.SWATCH_BAR)
    assert spec is not None and spec.min_size == (180, 32)
    assert dock.missing_panels(dock.default_tree()) == ()

    cfg = config.default_hotkey_config()
    assert config.SLIDER_GROUPS[0] == "SwatchBar"
    assert config.get_slider_order(cfg, "SwatchBar") == 0
    assert config.sorted_slider_groups(cfg)[0] == "SwatchBar"


def _swatch_owner(calls):
    return SimpleNamespace(
        select_fg_slot=lambda: calls.append("fg"),
        select_bg_slot=lambda: calls.append("bg"),
        set_active_transparent=lambda: calls.append("transparent"),
        revert_to_compare_color=lambda: calls.append("revert"),
    )


def test_swatch_bar_standalone_broadcast_api(qapp):
    from ui.swatch_bar import SwatchBarPanel

    calls = []
    panel = SwatchBarPanel(_swatch_owner(calls))
    try:
        panel.set_colors(QColor(10, 20, 30), QColor(40, 50, 60))
        strip = panel._strip
        assert strip.fg_color.getRgb()[:3] == (10, 20, 30)
        assert strip.bg_color.getRgb()[:3] == (40, 50, 60)

        panel.set_compare_state(QColor(200, 0, 0), True, animate=False)
        assert strip._compare.active is True
        assert strip._compare.progress == 1.0

        panel.set_transparent("bg", True)
        assert strip.bg_transparent is True
        panel.update_slot_borders("bg")
        assert strip.active_slot == "bg"
        panel.set_transparent("bg", False)
        panel.update_slot_borders("fg")

        panel.set_sv_lock_state(True, "锁定")
        assert panel.btn_sv_lock.isChecked() is True
        assert panel.btn_sv_lock.toolTip() == "锁定"

        panel.set_controls_visibility(show_sv_lock=False, show_readout=False)
        assert panel.btn_sv_lock.isHidden() is True
        assert panel.readout.isHidden() is True
        panel.set_controls_visibility(show_sv_lock=True, show_readout=True)
        assert panel.btn_sv_lock.isHidden() is False
        assert panel.readout.isHidden() is False

        hint = panel.sizeHint()
        assert 32 <= hint.height() <= 36
        assert hint.width() >= 180
        assert panel.minimumSizeHint().width() >= 180
        assert panel.minimumSizeHint().height() == hint.height()
        assert panel.readout.mode == "rgb"
    finally:
        panel.deleteLater()


def test_swatch_bar_clicks_dispatch_to_owner(qapp):
    from ui.swatch_bar import SwatchBarPanel

    calls = []
    panel = SwatchBarPanel(_swatch_owner(calls))
    try:
        panel.resize(panel.sizeHint())
        panel.show()
        qapp.processEvents()
        strip = panel._strip
        fg_rect, bg_rect, _tile = strip._swatch_rects()
        QTest.mouseClick(strip, Qt.MouseButton.LeftButton,
                         pos=fg_rect.center().toPoint())
        QTest.mouseClick(strip, Qt.MouseButton.LeftButton,
                         pos=bg_rect.center().toPoint())
        QTest.mouseClick(strip._trans_tile, Qt.MouseButton.LeftButton)

        emitted = []
        panel.svLockToggled.connect(emitted.append)
        QTest.mouseClick(panel.btn_sv_lock, Qt.MouseButton.LeftButton)

        assert calls == ["fg", "bg", "transparent"]
        assert emitted == [True]
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize("wide", [False, True])
def test_swatch_bar_compare_click_reverts_to_previous_color(qapp, wide):
    from ui.swatch_bar import SwatchBarPanel

    calls = []
    owner = _swatch_owner(calls)
    owner.cfg = {"swatchBarWideForeground": wide}
    panel = SwatchBarPanel(owner)
    try:
        panel.resize(panel.sizeHint())
        panel.show()
        qapp.processEvents()
        panel.set_colors(QColor(10, 20, 30), QColor(40, 50, 60))
        panel.set_compare_state(QColor(200, 0, 0), True, animate=False)
        strip = panel._strip
        rect, bg, tile = strip._swatch_rects()
        assert rect.width() == rect.height() * (2 if wide else 1)
        assert bg.width() == tile.width() == rect.height()
        assert rect.right() < bg.left() < bg.right() < tile.left()
        assert strip._trans_tile.geometry() == tile.toRect()
        point = QPoint(int(rect.right() - 6),
                       int(rect.center().y() + rect.height() * 0.15))
        image = strip.grab().toImage()
        assert image.pixelColor(point * image.devicePixelRatio()) == QColor(200, 0, 0)
        QTest.mouseClick(strip, Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseClick(strip, Qt.MouseButton.LeftButton, pos=bg.center().toPoint())
        assert calls == ["revert", "bg"]
    finally:
        panel.close()
        panel.deleteLater()


def test_wide_swatch_keeps_controls_separate_in_narrow_bars(qapp):  # noqa: F811
    from ui.swatch_bar import SwatchBarPanel

    panel = SwatchBarPanel(SimpleNamespace(cfg={"swatchBarWideForeground": True}))
    try:
        panel.apply_scale_and_theme(
            scale=1, bg="#222", bar_bg="#333", text="#fff", border="#444",
            active_border="#fff", inactive_border="#aaa")
        panel.readout.set_color(Color.from_rgb(123, 159, 225))
        panel.resize(180, panel.height())
        panel.show()
        qapp.processEvents()
        assert not panel._strip.geometry().intersects(panel.btn_sv_lock.geometry())
        assert panel.readout.isHidden() or not panel._strip.geometry().intersects(panel.readout.geometry())
        # Compact values must still fit when a channel grows from one digit to three.
        panel.readout.set_color(Color.from_rgb(1, 2, 3))
        panel.resize(400, panel.height())
        qapp.processEvents()
        panel.resize(panel.sizeHint().width() - 1, panel.height())
        qapp.processEvents()
        panel.readout.set_color(Color.from_rgb(255, 255, 255))
        qapp.processEvents()
        assert panel.readout.isVisible()
        assert panel.readout.width() >= panel.readout.minimumSizeHint().width()
        fg = panel._strip._swatch_rects()[0]
        assert fg.width() == 2 * fg.height()
    finally:
        panel.close()
        panel.deleteLater()


def test_swatch_bar_right_click_opens_the_color_menu(qapp):
    from ui.swatch_bar import SwatchBarPanel

    panel = SwatchBarPanel(_swatch_owner([]))
    try:
        panel.resize(panel.sizeHint())
        panel.show()
        qapp.processEvents()
        strip = panel._strip
        fg_rect, _bg_rect, _tile = strip._swatch_rects()
        with patch("ui.swatch_bar.show_color_context_menu") as show:
            QTest.mouseClick(strip, Qt.MouseButton.RightButton,
                             pos=fg_rect.center().toPoint())
        show.assert_called_once()
        assert show.call_args.args[1].getRgb()[:3] == (255, 255, 255)
    finally:
        panel.close()
        panel.deleteLater()


# ── Workspace: module membership, inline elements and property pages ──────


@pytest.fixture
def workspace_host(qapp, tmp_path, monkeypatch):  # noqa: F811
    """Exercise the real workspace save/refresh path without OS hooks or a tray."""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QWidget

    from ui.settings_sidebar import SettingsSidebar
    from ui.window.workspace import WorkspaceMixin
    from ui.workspace_elements import ElementsEditor
    from ui.workspace_library import ModuleLibrary

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    cfg = config.load_hotkey_config()
    cfg.update(historyColors=[[12, 34, 56]], popupBlockOutsideClick=True, wheelModuleTabs=["hsv"],
               visualizerMode="lab", labVisualizerTabs=["lab"])
    config.save_hotkey_config(cfg)

    class Host(WorkspaceMixin, _PickerHarness, QWidget):
        _main_workspace_open = True

        def __init__(self):
            QWidget.__init__(self)
            _PickerHarness.__init__(self, config.load_hotkey_config())

        def _apply_workspace_settings(self, *previous):
            self._sync_picker_tab_bar()
            self.update_mode_buttons_visibility()

        def refresh_slider_visibility_and_order(self):
            # No dock host in this fixture. The library reads membership from cfg.
            pass

        def toggle_picker_mode(self):
            self.stack.setCurrentIndex(1 - self.stack.currentIndex())
            self._sync_picker_tab_bar()

    main = Host()
    main.settings_sidebar = SettingsSidebar(main)
    main.library = ModuleLibrary(main, main)
    main.library.toggled.connect(main.workspace_toggle)
    main.elements = ElementsEditor(main, main)

    def refresh():
        main.library.refresh()
        main.elements.refresh()

    main.workspace_editor = SimpleNamespace(changed=refresh)
    yield main
    main.deleteLater()
    qapp.sendPostedEvents(main, QEvent.Type.DeferredDelete)


def test_workspace_picker_visibility_round_trip(workspace_host):
    from PyQt6.QtWidgets import QAbstractButton

    main = workspace_host
    sidebar = main.settings_sidebar
    wheel = sidebar.workspace_properties(registry.PICKER, main)
    layout = sidebar.workspace_properties('layout', main)
    wheel_card = main.library.findChild(QAbstractButton, "module_wheel.hsv")
    lab_card = main.library.findChild(QAbstractButton, "module_" + registry.LAB_FLOAT_ID)
    bar_card = main.library.findChild(QAbstractButton, "module_" + registry.SWATCH_BAR)
    swatches = main.elements.findChild(QAbstractButton, "showPickerSwatches")
    switch = main.elements.findChild(QAbstractButton, "showLabToggleButton")
    tabs = main.elements.findChild(QAbstractButton, "showModuleSwitchButton")
    assert wheel_card.isChecked() and lab_card.isChecked() and not bar_card.isChecked()
    assert not layout.cb_hide_wheel_affects_floating.isChecked()
    assert swatches.isChecked() and switch.isEnabled()
    before = config.load_hotkey_config()

    wheel_card.click()
    assert not wheel_card.isChecked() and main.stack.currentIndex() == 1
    assert not switch.isEnabled() and not main.stack.isHidden()
    main.elements.set_panel(registry.LAB_FLOAT_ID)
    assert swatches.isEnabled() and wheel.combo_pos.isEnabled()
    assert main.preview_box.isVisible()
    swatches.click()
    assert not swatches.isChecked() and main.preview_box.isHidden()
    assert not main.stack.isHidden()

    lab_card.click()
    assert not lab_card.isChecked() and main.stack.isHidden()
    assert main.picker_tab_bar.isHidden() and not switch.isEnabled()
    # Hidden modules remain configurable in the editor, unlike the old sidebar.
    layout.cb_hide_wheel_affects_floating.click()
    assert layout.cb_hide_wheel_affects_floating.isChecked()
    bar_card.click()
    assert bar_card.isChecked()
    assert config.load_hotkey_config() == dict(
        before, showColorWheel=False, showLabVisualizer=False,
        hideWheelAffectsFloating=True, showSlidersSwatchBar=True,
        pickerOptions={registry.LAB_FLOAT_ID: {"showPickerSwatches": False}},
    )

    wheel_card.click()
    assert main.stack.currentIndex() == 0 and not main.stack.isHidden()
    assert not switch.isEnabled()
    lab_card.click()
    main.elements.set_panel(registry.PICKER)
    assert wheel_card.isChecked() and lab_card.isChecked() and switch.isEnabled()
    assert wheel.cb_flip_wheel.isEnabled()
    assert wheel.ringless_settings.isEnabled() and wheel.combo_pos.isEnabled()
    assert swatches.isEnabled() and swatches.isChecked() and tabs.isEnabled()
    assert config.load_hotkey_config() == dict(
        before, hideWheelAffectsFloating=True, showSlidersSwatchBar=True,
        pickerOptions={registry.LAB_FLOAT_ID: {"showPickerSwatches": False}},
    )


# ── real-window integration ───────────────────────────────────────────────

_INTEGRATION_SCRIPT = r"""
import os, sys
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, r'ROOT')
from unittest.mock import patch
from PyQt6.QtCore import QEvent, QThreadPool, QTimer
from PyQt6.QtWidgets import QApplication
from core import config
from ui.panels import registry
import ui.main_window as main_window

app = QApplication(sys.argv)

PATCHES = [
    # Visibility checks do not need background wheel renders.
    patch('ui.color_wheel.ColorWheel.schedule_slice_prewarm'),
    patch('core.config.load_hotkey_config', side_effect=lambda: dict(CFG)),
    patch('core.config.save_hotkey_config', side_effect=lambda c: CFG.update(c)),
    patch('core.memory_sync.MemorySyncThread.start'),
    patch('core.global_hotkeys.bind_hotkey'),
    patch('core.global_hotkeys.bind_mouse_hotkey'),
    patch('core.global_hotkeys.unbind_all'),
]

def run(overrides, body):
    global CFG
    CFG = dict(config.default_hotkey_config())
    CFG.update({'onlyShowInCsp': False, 'floatingPanels': {},
                'floatingWindowHotkeys': {}, 'panelDrag': False,
                'hideHueRing': False, 'showModuleSwitchButton': True})
    CFG.update(overrides)
    with __import__('contextlib').ExitStack() as stack:
        for p in PATCHES:
            stack.enter_context(p)
        win = main_window.MainWindow()
        win.show(); app.processEvents()
        try:
            body(win, CFG)
        finally:
            # close() only hides to the tray. Retire this scenario's event
            # filters, timers and render workers before constructing the next
            # window with a different config in the same QApplication.
            app.removeEventFilter(win)
            win.hide()
            for timer in win.findChildren(QTimer):
                timer.stop()
            for pool in win.findChildren(QThreadPool):
                assert pool.waitForDone(10000), 'picker renderer did not finish'
            win.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

def lab_only(win, cfg):
    assert win.stack.currentIndex() == 1, win.stack.currentIndex()
    assert win.stack.isHidden() is False
    assert win.btn_mode_wheel.isHidden()
    assert win.btn_mode_lab.isHidden()
    win.toggle_picker_mode()
    assert win.stack.currentIndex() == 1
    win.toggle_lab_global()
    assert win.stack.currentIndex() == 1

def wheel_only(win, cfg):
    assert win.stack.currentIndex() == 0
    assert win.stack.isHidden() is False
    assert win.btn_mode_wheel.isHidden()
    assert win.btn_mode_lab.isHidden()
    win.toggle_picker_mode()
    assert win.stack.currentIndex() == 0

def both_off(win, cfg):
    assert win.stack.isHidden() is True
    assert win.stack.maximumHeight() == 0
    assert win.preview_box.isHidden() is True
    assert win.btn_sv_lock.isHidden() is True
    assert win.pane_wheel._readout_enabled is False
    assert win.pane_lab._readout_enabled is False
    assert win._required_content_height(28, 0, 0, 0, 8, 4, min_height=44) < 240

def no_swatches(win, cfg):
    assert win.stack.isHidden() is False
    assert win.preview_box.isHidden() is True

def swatch_bar(win, cfg):
    sb = win.swatch_bar
    assert sb is not None
    assert win.panel_widget(registry.SWATCH_BAR) is win.slider_containers["SwatchBar"]
    assert win.panel_host.isAncestorOf(sb) is True
    assert sb.isVisible() is True
    assert win.preview_box.isHidden() is True

    win._project_color(
        win.color_state.set_from("rgb", (12, 34, 56)), source="sliders_rgb")
    assert sb._strip.fg_color.getRgb()[:3] == (12, 34, 56)
    assert sb._strip.active_slot == "fg"

    win.select_bg_slot()
    assert sb._strip.active_slot == "bg"
    win._project_color(
        win.color_state.set_from("rgb", (200, 10, 30)), source="sliders_rgb")
    assert sb._strip.bg_color.getRgb()[:3] == (200, 10, 30)
    panel_ro = sb.readout
    assert panel_ro.mode == "rgb"
    assert panel_ro.isHidden() is False

    sb.btn_sv_lock.click()
    assert win.sv_lock.enabled is True
    assert sb.btn_sv_lock.isChecked() is True

def ringless_conflict(win, cfg):
    win._sync_ringless_mode()
    assert win.stack.maximumHeight() == 0
    assert win.preview_box.isHidden() is True

def empty_guard(win, cfg):
    assert win._empty_window_forced_title_bar is True
    assert win.title_bar.isHidden() is False
    win.cfg['showColorWheel'] = True
    win._sync_picker_tab_bar()
    win._sync_empty_main_window_guard()
    assert win._empty_window_forced_title_bar is False
    assert win.title_bar.isHidden() is True

run({'showColorWheel': False, 'showLabVisualizer': True}, lab_only)
run({'showColorWheel': True, 'showLabVisualizer': False}, wheel_only)
run({'showColorWheel': False, 'showLabVisualizer': False}, both_off)
run({'showColorWheel': False, 'showLabVisualizer': False,
     'showSlidersSwatchBar': True}, swatch_bar)
run({'showColorWheel': True, 'showLabVisualizer': True,
     'showPickerSwatches': False}, no_swatches)
run({'showColorWheel': False, 'showLabVisualizer': False,
     'hideHueRing': True}, ringless_conflict)

ALL_SLIDERS_OFF = {
    'showSlidersRGB': False, 'showSlidersHSV': False,
    'showSlidersVHSV': False, 'showSlidersHSL': False,
    'showSlidersLAB': False, 'showSlidersOKLab': False,
    'showSlidersOKLCh': False, 'showSlidersHistory': False,
    'showSlidersMixer': False, 'showTitleBar': False,
}
empty_cfg = dict(ALL_SLIDERS_OFF)
empty_cfg.update({'showColorWheel': False, 'showLabVisualizer': False})
run(empty_cfg, empty_guard)

print('PICKER DECOUPLING INTEGRATION OK')
sys.stdout.flush()
os._exit(0)
"""


def test_real_window_integration():
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..")).replace("\\", "/")
    script = _INTEGRATION_SCRIPT.replace("ROOT", root)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert result.returncode == 0, (
        f"Integration test failed with exit code {result.returncode}:\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    assert "PICKER DECOUPLING INTEGRATION OK" in result.stdout


# ── 8. Audited edge cases (ringless swatches off, popup suppression, tray guard) ──


def test_ringless_layout_clears_swatches_and_collapses_empty_bar():
    from ui.ringless_mode import RinglessConfig, resolve_ringless_layout

    cfg = RinglessConfig(enabled=True, controls_side="right", control_bar_position="top")
    with_buttons = resolve_ringless_layout(
        cfg, True, 1.0, swatches_visible=False, bar_has_controls=True,
    )
    assert with_buttons.wheel_enabled is True
    assert with_buttons.controls_enabled is True
    assert with_buttons.swatches_visible is False
    assert with_buttons.control_bar_height > 0

    empty_bar = resolve_ringless_layout(
        cfg, True, 1.0, swatches_visible=False, bar_has_controls=False,
    )
    assert empty_bar.wheel_enabled is True
    assert empty_bar.controls_enabled is False
    assert empty_bar.control_bar_height == 0


def test_popup_resolver_skips_scope_suppressed_floating_window():
    from ui.window.popup_mixin import PopupPanelMixin

    suppressed_win = SimpleNamespace(_visibility_suppressed=True)
    host = SimpleNamespace(
        _floating_hotkey_window_for=lambda _wid: suppressed_win,
        _floating_window_has_visible_content=lambda _w: True,
    )
    assert PopupPanelMixin._resolve_popup_window(host, "wheel.hsv") is None


def test_tray_set_title_bar_visible_false_respects_empty_window_guard():
    from unittest.mock import patch
    from ui.window.tray_mixin import TrayMixin

    guard_calls = []

    class _TitleBar:
        def __init__(self):
            self._vis = True

        def isVisible(self):
            return self._vis

        def setVisible(self, v):
            self._vis = bool(v)

    host = SimpleNamespace(
        cfg={"showTitleBar": True},
        title_bar=_TitleBar(),
        _sync_empty_main_window_guard=lambda: (
            guard_calls.append(True),
            host.title_bar.setVisible(True),
        ),
        apply_style=lambda: None,
        update_geometries=lambda: None,
        _adjust_content_height=lambda: None,
    )
    with patch("core.config.save_hotkey_config"):
        TrayMixin.set_title_bar_visible(host, False)
    assert len(guard_calls) == 1
    assert host.title_bar.isVisible() is True


def test_collapsed_picker_keeps_top_breathing_gap_under_title_bar():
    from PyQt6.QtCore import QMargins
    from ui.window.layout import LayoutMixin

    class _Layout:
        def __init__(self, top):
            self._m = QMargins(4, top, 4, 6)

        def contentsMargins(self):
            return self._m

    class _Spacer:
        def __init__(self):
            self.h = None
            self.visible = None

        def setFixedHeight(self, h):
            self.h = h

        def setVisible(self, v):
            self.visible = bool(v)

    class _Host(LayoutMixin):
        def __init__(self, *, title_hidden=False, sliders_top=6):
            self.cfg = {"uiScale": 100}
            self.stack = _Stack(0, hidden=True)
            self.sliders_container = _Widget(visible=True)
            self.title_bar = _Widget(visible=not title_hidden)
            self.picker_tab_container = _Widget(visible=False)
            self.sliders_layout = _Layout(sliders_top)
            self._top_stack_gap = _Spacer()
            self._stack_sliders_gap = _Spacer()

    # Title bar visible → single 4px band gap above sliders, bottom gap 0
    h_title = _Host(title_hidden=False, sliders_top=6)
    h_title._sync_band_spacers(1.0)
    assert h_title._effective_band_spacers(1.0) == (4, 0)
    assert h_title._top_stack_gap.h == 4 and h_title._top_stack_gap.visible is True
    assert h_title._stack_sliders_gap.h == 0 and h_title._stack_sliders_gap.visible is False

    # Title bar hidden + positive symmetric sliders margin → 0 extra top gap
    h_notitle = _Host(title_hidden=True, sliders_top=6)
    assert h_notitle._effective_band_spacers(1.0) == (0, 0)

    # Title bar hidden + 0 sliders top margin (e.g. panelTopGap=0 / tabs) → keep 4px breathing room
    h_zero_margin = _Host(title_hidden=True, sliders_top=0)
    assert h_zero_margin._effective_band_spacers(1.0) == (4, 0)
