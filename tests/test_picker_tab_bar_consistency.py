"""Picker tab bar consistency across all wheel/LAB modes and docked layouts.

Covers the 7 peer picker modes on startup and at runtime, the lone docked
top-picker header, negative docked guards, flip-masked stale mode/config
recovery, and pre-show chrome height measurement.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]

_LIB = r'''
import copy
import os
import sys
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, r"ROOT")

from PyQt6.QtCore import QEvent, QPoint, QPointF, QThreadPool, Qt, QTimer
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from core import config
from ui.main_window import MainWindow
from ui.panels import flip, registry, store
from ui.panels import tree as dock
from ui.picker_panes import visible_picker_chrome_height
from ui.window.module_defs import _MODULE_DEFS, _MODULE_ORDER

app = QApplication.instance() or QApplication([])
BASE = config.default_hotkey_config()
BASE.update({
    "onlyShowInCsp": False,
    "hideHueRing": False,
    "panelDrag": False,
    "floatingPanels": {},
    "floatingWindowHotkeys": {},
    "pickerDocks": {},
    "showModuleSwitchButton": True,
    "showTitleBar": True,
    "hideWheelAffectsFloating": False,
    "workspaceFlips": [],
    "historyColors": [],
    "showSlidersRGB": False,
    "showSlidersHSV": False,
    "showSlidersVHSV": False,
    "showSlidersHSL": False,
    "showSlidersLAB": False,
    "showSlidersOKLab": False,
    "showSlidersOKLCh": False,
    "showSlidersHistory": True,
    "showSlidersMixer": False,
    "showSlidersSwatchBar": False,
})
CFG = {}


def settle(n=6):
    for _ in range(n):
        app.processEvents()


@contextmanager
def session(overrides=None, *, show=True):
    global CFG
    cfg = copy.deepcopy(BASE)
    if overrides:
        cfg.update(copy.deepcopy(overrides))
    CFG = cfg
    patches = [
        patch("core.config.load_hotkey_config",
              side_effect=lambda: copy.deepcopy(CFG)),
        patch("core.config.save_hotkey_config",
              side_effect=lambda c: CFG.update(copy.deepcopy(c))),
        patch("core.config.load_window_config",
              return_value={"width": 360, "height": 760}),
        patch("core.config.save_window_config"),
        patch("core.memory_sync.MemorySyncThread.start"),
        patch("core.global_hotkeys.bind_hotkey"),
        patch("core.global_hotkeys.bind_mouse_hotkey"),
        patch("core.global_hotkeys.unbind_all"),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        win = MainWindow()
        settle()
        if show:
            win.show()
            settle()
        try:
            yield win
        finally:
            app.removeEventFilter(win)
            win.hide()
            for timer in win.findChildren(QTimer):
                timer.stop()
            settle()
            for top in app.topLevelWidgets():
                for pool in top.findChildren(QThreadPool):
                    pool.waitForDone(10000)
            win.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            settle(2)


def make_panel_layout(*nodes):
    return store.dump(
        dock.Split(dock.VERTICAL, tuple(nodes), resizable=False), "stack",
    )


def assert_single_tab(win, key, *, on_lab):
    bar = win.picker_tab_bar
    assert win.stack.isHidden() is False, key
    assert win.stack.currentIndex() == (1 if on_lab else 0), (
        key, win.stack.currentIndex(),
    )
    assert not bar.isHidden() and bar.isVisible(), key
    assert bar.tab_keys() == [key], (key, bar.tab_keys())
    assert bar.current_key() == key, (key, bar.current_key())
    assert win.picker_top_gap.isHidden(), key
    assert win._top_stack_gap.isHidden(), key
    assert win._picker_tab_source == ("lab" if on_lab else "wheel"), (
        key, win._picker_tab_source,
    )
    if on_lab:
        assert win.lab_square.render_mode == key, (key, win.lab_square.render_mode)
        assert win.cfg["visualizerMode"] == key, (key, win.cfg["visualizerMode"])
    else:
        assert win._current_module == key, (key, win._current_module)
        assert win.cfg["colorSpaceModule"] == key, (key, win.cfg["colorSpaceModule"])
        assert win.color_wheel.wheel_mode == _MODULE_DEFS[key]["wheel"], (
            key, win.color_wheel.wheel_mode,
        )
'''


def _run(tmp_path, scenario, timeout=120):
    script = (
        _LIB.replace("ROOT", str(_ROOT).replace("\\", "/"))
        + scenario
        + '\nprint("PICKER TAB BAR CONSISTENCY OK")\nsys.stdout.flush()\nos._exit(0)\n'
    )
    env = dict(
        os.environ,
        QT_QPA_PLATFORM="offscreen",
        APPDATA=str(tmp_path),
        PYTHONIOENCODING="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(_ROOT),
        env=env,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    assert result.returncode == 0, (
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    assert "PICKER TAB BAR CONSISTENCY OK" in result.stdout


def test_all_seven_single_picker_modes_on_startup(tmp_path):
    _run(tmp_path, r'''
    heights = {}
    for key in _MODULE_ORDER:
        with session({
            "showColorWheel": True,
            "showLabVisualizer": False,
            "wheelModuleTabs": [key],
            "wheelModuleOrder": list(_MODULE_ORDER),
            "colorSpaceModule": key,
            "visualizerMode": "lab",
            "showModuleSwitchButton": True,
            "panelDrag": False,
            "workspaceFlips": [],
        }) as win:
            assert_single_tab(win, key, on_lab=False)
            heights[key] = win.height()

    for mode in ("lab", "oklab"):
        other = "oklab" if mode == "lab" else "lab"
        pid = registry.lab_panel_id(mode)
        other_pid = registry.lab_panel_id(other)
        with session({
            "showColorWheel": False,
            "showLabVisualizer": True,
            "wheelModuleTabs": ["hsv"],
            "colorSpaceModule": "hsv",
            "visualizerMode": mode,
            "showModuleSwitchButton": True,
            "panelDrag": False,
            "workspaceFlips": [{
                "name": "Planes",
                "front": [pid],
                "back": [other_pid],
                "flipped": False,
            }],
        }) as win:
            assert_single_tab(win, mode, on_lab=True)
            heights[mode] = win.height()

    spread = max(heights.values()) - min(heights.values())
    assert spread <= 2, heights
''')


def test_all_seven_single_picker_modes_runtime_and_settings_reload(tmp_path):
    _run(tmp_path, r'''
    with session({
        "showColorWheel": True,
        "showLabVisualizer": True,
        "wheelModuleTabs": list(_MODULE_ORDER),
        "wheelModuleOrder": list(_MODULE_ORDER),
        "colorSpaceModule": "hsv",
        "visualizerMode": "lab",
        "workspaceView": "wheel",
        "showModuleSwitchButton": True,
        "panelDrag": False,
        "workspaceFlips": [],
    }) as win:
        for key in _MODULE_ORDER:
            win.workspace_set_option("showLabVisualizer", False)
            win.workspace_set_option("showColorWheel", True)
            win.workspace_set_option("wheelModuleTabs", [key])
            win.workspace_set_option("colorSpaceModule", key)
            settle()
            assert_single_tab(win, key, on_lab=False)

        for mode in ("lab", "oklab"):
            other = "oklab" if mode == "lab" else "lab"
            pid = registry.lab_panel_id(mode)
            other_pid = registry.lab_panel_id(other)
            win.workspace_set_option("showLabVisualizer", True)
            win.workspace_set_option("showColorWheel", False)
            win.workspace_set_faces([{
                "name": "Planes",
                "front": [pid],
                "back": [other_pid],
                "flipped": False,
            }])
            settle()
            assert_single_tab(win, mode, on_lab=True)

        lab = registry.lab_panel_id("lab")
        ok = registry.lab_panel_id("oklab")
        win.workspace_set_option("showLabVisualizer", True)
        win.workspace_set_option("showColorWheel", False)
        win.workspace_set_faces([{
            "name": "Planes", "front": [lab], "back": [ok], "flipped": False,
        }])
        settle()
        assert_single_tab(win, "lab", on_lab=True)
        win.workspace_flip(0)
        settle()
        assert_single_tab(win, "oklab", on_lab=True)
        win.workspace_flip(0)
        settle()
        assert_single_tab(win, "lab", on_lab=True)

        win.workspace_set_option("showColorWheel", True)
        win.workspace_set_option("showLabVisualizer", False)
        win.workspace_set_option("wheelModuleTabs", ["hsv", "rgb"])
        win.workspace_set_faces([{
            "name": "Wheels",
            "front": ["wheel.hsv"],
            "back": ["wheel.rgb"],
            "flipped": False,
        }])
        settle()
        assert_single_tab(win, "hsv", on_lab=False)
        win.workspace_flip(0)
        settle()
        assert_single_tab(win, "rgb", on_lab=False)

        # on_settings_saved path: reload a single wheel mode from config.
        reloaded = copy.deepcopy(CFG)
        reloaded.update({
            "showColorWheel": True,
            "showLabVisualizer": False,
            "wheelModuleTabs": ["vhsv"],
            "colorSpaceModule": "vhsv",
            "workspaceFlips": [],
        })
        CFG.clear()
        CFG.update(reloaded)
        with patch.object(win, "check_foreground_window", lambda *a, **k: None):
            win.on_settings_saved()
        settle()
        assert_single_tab(win, "vhsv", on_lab=False)

        # _apply_workspace_settings direct path.
        win.cfg.update({
            "showColorWheel": True,
            "showLabVisualizer": False,
            "wheelModuleTabs": ["hls"],
            "colorSpaceModule": "hls",
            "workspaceFlips": [],
        })
        win._apply_workspace_settings(True, True)
        settle()
        assert_single_tab(win, "hls", on_lab=False)
''')


_DOCKED_OVERRIDES = r'''
    ok = registry.OKLAB_FLOAT_ID
    lab_layout = make_panel_layout(dock.Leaf(ok), dock.Leaf(registry.HISTORY))
    docked_overrides = {
        "showColorWheel": True,
        "showLabVisualizer": False,
        "wheelModuleTabs": ["hsv"],
        "wheelModuleOrder": list(_MODULE_ORDER),
        "colorSpaceModule": "hsv",
        "visualizerMode": "lab",
        "showModuleSwitchButton": True,
        "panelDrag": False,
        "workspaceFlips": [{
            "name": "Picker",
            "front": ["wheel.hsv"],
            "back": [ok],
            "flipped": False,
        }],
        "panelLayout": lab_layout,
    }
'''


def test_docked_lone_top_picker_header_and_edit_mode(tmp_path):
    _run(tmp_path, _DOCKED_OVERRIDES + r'''
    with session(docked_overrides) as win:
        bar = win.picker_tab_bar
        host = win.panel_host
        assert_single_tab(win, "hsv", on_lab=False)
        assert ok not in host.visible_panels()
        hsv_height = win.height()
        hsv_bar_height = bar.height()

        win.workspace_flip(0)
        settle()
        visible = host.visible_panels()
        assert win.stack.isHidden()
        assert visible and visible[0] == ok, visible
        assert not bar.isHidden() and bar.isVisible()
        assert bar.tab_keys() == ["oklab"], bar.tab_keys()
        assert bar.current_key() == "oklab"
        assert win._picker_tab_source == "docked"
        assert win.picker_top_gap.isHidden()
        assert win._top_stack_gap.isHidden()
        assert not win.picker_tab_container.isHidden()
        assert win._effective_band_spacers(1.0) == (0, 0)
        ptc_bottom = win.picker_tab_container.mapTo(
            win.central, QPoint(0, win.picker_tab_container.height()),
        ).y()
        sliders_top = win.sliders_container.mapTo(win.central, QPoint(0, 0)).y()
        assert sliders_top - ptc_bottom == 0, (sliders_top, ptc_bottom)
        assert bar.height() == hsv_bar_height, (bar.height(), hsv_bar_height)
        assert win.height() == hsv_height, (win.height(), hsv_height)

        # showModuleSwitchButton=False hides the bar cleanly on both faces.
        win.cfg["showModuleSwitchButton"] = False
        win._sync_picker_tab_bar()
        settle()
        assert bar.isHidden() and not bar.isVisible()
        assert win.picker_tab_container.isHidden()
        win.workspace_flip(0)
        settle()
        assert not win.stack.isHidden()
        assert bar.isHidden() and not bar.isVisible()
        assert win.picker_tab_container.isHidden()
        win.cfg["showModuleSwitchButton"] = True
        win.workspace_flip(0)
        settle()
        assert bar.tab_keys() == ["oklab"] and bar.current_key() == "oklab"

        # panelDrag=True keeps the same OKLab header tab + top gap (no empty
        # wheel return strip and no height jump compared to the primary face).
        win.cfg["panelDrag"] = True
        win.refresh_slider_visibility_and_order()
        settle()
        assert win._picker_tab_source == "docked"
        assert not bar.isHidden() and bar.isVisible()
        assert bar.tab_keys() == ["oklab"] and bar.current_key() == "oklab"
        assert not win.picker_top_gap.isHidden()
        win.cfg["panelDrag"] = False
        win.refresh_slider_visibility_and_order()
        settle()
        assert win._picker_tab_source == "docked"
        assert bar.tab_keys() == ["oklab"] and bar.isVisible()
        assert win.picker_top_gap.isHidden()

        # Clicking/scrolling/dragging the read-only docked tab never mutates cfg.
        before_module = win.cfg["colorSpaceModule"]
        before_mode = win.cfg["visualizerMode"]
        center = bar.tabRect(0).center()
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=center)
        settle()
        app.sendEvent(bar, QWheelEvent(
            QPointF(center), QPointF(bar.mapToGlobal(center)),
            QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        ))
        win._on_picker_tab_changed(0)
        win._on_picker_tab_moved(0, 0)
        settle()
        assert win.cfg["colorSpaceModule"] == before_module
        assert win.cfg["visualizerMode"] == before_mode
        assert bar.tab_keys() == ["oklab"] and bar.current_key() == "oklab"

    # Startup directly on the flipped (back) face.
    back_overrides = copy.deepcopy(docked_overrides)
    back_overrides["workspaceFlips"][0]["flipped"] = True
    with session(back_overrides, show=False) as win:
        bar = win.picker_tab_bar
        assert not bar.isHidden() and not win.picker_tab_container.isHidden()
        assert win._picker_tab_source == "docked"
        pre_height = visible_picker_chrome_height(win)
        assert pre_height > 0, pre_height
        win.show()
        settle()
        post_height = visible_picker_chrome_height(win)
        assert post_height > 0, post_height
        assert abs(post_height - pre_height) <= 2, (post_height, pre_height)
        assert win.stack.isHidden()
        assert bar.isVisible() and not bar.isHidden()
        assert bar.tab_keys() == ["oklab"], bar.tab_keys()
        assert bar.current_key() == "oklab"
        assert win._picker_tab_source == "docked"
        assert win._top_stack_gap.isHidden()
''')


def test_docked_top_picker_negative_guards(tmp_path):
    _run(tmp_path, r'''
    lab = registry.LAB_FLOAT_ID
    ok = registry.OKLAB_FLOAT_ID
    off = {
        "showColorWheel": False,
        "showLabVisualizer": False,
        "showModuleSwitchButton": True,
        "panelDrag": False,
        "workspaceFlips": [],
    }

    # Two docked pickers visible: no single misleading header.
    two = dict(off, panelLayout=make_panel_layout(
        dock.Leaf(lab), dock.Leaf(ok), dock.Leaf(registry.HISTORY),
    ))
    with session(two) as win:
        visible = win.panel_host.visible_panels()
        assert {lab, ok}.issubset(visible), visible
        assert win._docked_top_picker_tab() is None
        assert win.picker_tab_bar.isHidden()
        assert win._picker_tab_source == "none"
        assert win.picker_tab_container.isHidden()

    # Docked picker below history: not a top header.
    below = dict(off, panelLayout=make_panel_layout(
        dock.Leaf(registry.HISTORY), dock.Leaf(ok),
    ))
    with session(below) as win:
        visible = win.panel_host.visible_panels()
        assert visible and visible[0] == registry.HISTORY and ok in visible, visible
        assert win._docked_top_picker_tab() is None
        assert win.picker_tab_bar.isHidden()
        assert win.picker_tab_container.isHidden()

    # Docked picker inside a multi-page PanelTabWidget: no duplicate header.
    tabs_layout = store.dump(
        dock.Tabs((), 0, ((ok,), (registry.HISTORY,))), "stack",
    )
    multipage = dict(off, panelLayout=tabs_layout)
    with session(multipage) as win:
        host = win.panel_host
        assert len(host._tabs) == 1 and host._tabs[0][0].count() > 1
        assert win._docked_top_picker_tab() is None
        assert win.picker_tab_bar.isHidden()
        assert win.picker_tab_container.isHidden()

    # Every wheel page floating: no picker chrome container.
    with session({
        "showColorWheel": True,
        "showLabVisualizer": False,
        "wheelModuleTabs": list(_MODULE_ORDER),
        "wheelModuleOrder": list(_MODULE_ORDER),
        "colorSpaceModule": "hsv",
        "showModuleSwitchButton": True,
        "panelDrag": False,
        "workspaceFlips": [],
    }) as win:
        for key in list(win._wheel_visible_keys()):
            win.float_wheel_module(key)
            settle()
        win._sync_picker_tab_bar()
        win._adjust_content_height()
        settle()
        assert win._docked_top_picker_tab() is None
        assert win.picker_tab_bar.isHidden()
        assert win.picker_tab_container.isHidden()
''')


def test_flip_masked_stale_mode_and_module_recovery(tmp_path):
    _run(tmp_path, r'''
    lab = registry.LAB_FLOAT_ID
    ok = registry.OKLAB_FLOAT_ID

    # Startup: stale visualizerMode hidden by the back face recovers to OKLab.
    with session({
        "showColorWheel": False,
        "showLabVisualizer": True,
        "visualizerMode": "lab",
        "wheelModuleTabs": ["hsv"],
        "colorSpaceModule": "hsv",
        "workspaceFlips": [{
            "name": "Planes",
            "front": [lab],
            "back": [ok],
            "flipped": True,
        }],
    }) as win:
        assert win.cfg["visualizerMode"] == "oklab", win.cfg["visualizerMode"]
        assert win.lab_square.render_mode == "oklab"
        assert win.stack.isHidden() is False and win.stack.currentIndex() == 1
        assert not win.picker_tab_bar.isHidden() and win.picker_tab_bar.isVisible()
        assert win.picker_tab_bar.tab_keys() == ["oklab"], win.picker_tab_bar.tab_keys()
        assert win.picker_tab_bar.current_key() == "oklab"
        assert win._picker_tab_source == "lab"

    # Startup: stale colorSpaceModule hidden by the back face recovers to RGB.
    with session({
        "showColorWheel": True,
        "showLabVisualizer": False,
        "wheelModuleTabs": ["hsv", "rgb"],
        "wheelModuleOrder": list(_MODULE_ORDER),
        "colorSpaceModule": "hsv",
        "workspaceFlips": [{
            "name": "Wheels",
            "front": ["wheel.hsv"],
            "back": ["wheel.rgb"],
            "flipped": True,
        }],
    }) as win:
        assert win.cfg["colorSpaceModule"] == "rgb", win.cfg["colorSpaceModule"]
        assert win._current_module == "rgb"
        assert win.color_wheel.wheel_mode == _MODULE_DEFS["rgb"]["wheel"]
        assert win.stack.isHidden() is False and win.stack.currentIndex() == 0
        assert not win.picker_tab_bar.isHidden() and win.picker_tab_bar.isVisible()
        assert win.picker_tab_bar.tab_keys() == ["rgb"], win.picker_tab_bar.tab_keys()
        assert win.picker_tab_bar.current_key() == "rgb"
        assert win._picker_tab_source == "wheel"

    # Ungrouped lab.visualizer must not hijack the front wheel face.
    with session({
        "showColorWheel": True,
        "showLabVisualizer": True,
        "wheelModuleTabs": ["hsv"],
        "wheelModuleOrder": list(_MODULE_ORDER),
        "colorSpaceModule": "hsv",
        "visualizerMode": "lab",
        "workspaceView": "wheel",
        "workspaceFlips": [{
            "name": "Mixed",
            "front": ["wheel.hsv"],
            "back": [ok],
            "flipped": False,
        }],
    }) as win:
        assert win.stack.isHidden() is False and win.stack.currentIndex() == 0
        assert win._current_module == "hsv"
        assert win.cfg["visualizerMode"] == "lab"
        assert win.picker_tab_bar.tab_keys() == ["hsv"], win.picker_tab_bar.tab_keys()
        assert win.picker_tab_bar.current_key() == "hsv"
        assert win.wheel_panels["hsv"].isVisible()

    # Runtime settings reload with a stale flip-masked lab mode.
    with session({
        "showColorWheel": False,
        "showLabVisualizer": True,
        "visualizerMode": "lab",
        "wheelModuleTabs": ["hsv"],
        "colorSpaceModule": "hsv",
        "workspaceFlips": [{
            "name": "Planes",
            "front": [lab],
            "back": [ok],
            "flipped": False,
        }],
    }) as win:
        stale = copy.deepcopy(CFG)
        stale["workspaceFlips"][0]["flipped"] = True
        stale["visualizerMode"] = "lab"
        CFG.clear()
        CFG.update(stale)
        with patch.object(win, "check_foreground_window", lambda *a, **k: None):
            win.on_settings_saved()
        settle()
        assert win.cfg["visualizerMode"] == "oklab", win.cfg["visualizerMode"]
        assert win.lab_square.render_mode == "oklab"
        assert win.stack.isHidden() is False and win.stack.currentIndex() == 1
        assert win.picker_tab_bar.tab_keys() == ["oklab"], win.picker_tab_bar.tab_keys()
        assert win.picker_tab_bar.current_key() == "oklab"

    # Runtime settings reload with a stale flip-masked wheel module.
    with session({
        "showColorWheel": True,
        "showLabVisualizer": False,
        "wheelModuleTabs": ["hsv", "rgb"],
        "wheelModuleOrder": list(_MODULE_ORDER),
        "colorSpaceModule": "hsv",
        "workspaceFlips": [{
            "name": "Wheels",
            "front": ["wheel.hsv"],
            "back": ["wheel.rgb"],
            "flipped": False,
        }],
    }) as win:
        stale = copy.deepcopy(CFG)
        stale["workspaceFlips"][0]["flipped"] = True
        stale["colorSpaceModule"] = "hsv"
        CFG.clear()
        CFG.update(stale)
        with patch.object(win, "check_foreground_window", lambda *a, **k: None):
            win.on_settings_saved()
        settle()
        assert win.cfg["colorSpaceModule"] == "rgb", win.cfg["colorSpaceModule"]
        assert win._current_module == "rgb"
        assert win.stack.isHidden() is False and win.stack.currentIndex() == 0
        assert win.picker_tab_bar.tab_keys() == ["rgb"], win.picker_tab_bar.tab_keys()
        assert win.picker_tab_bar.current_key() == "rgb"
''')


def test_pre_show_startup_chrome_height(tmp_path):
    _run(tmp_path, r'''
    with session({
        "showColorWheel": True,
        "showLabVisualizer": False,
        "wheelModuleTabs": ["hsv"],
        "colorSpaceModule": "hsv",
        "visualizerMode": "lab",
        "showModuleSwitchButton": True,
        "panelDrag": False,
        "workspaceFlips": [],
    }, show=False) as win:
        bar = win.picker_tab_bar
        container = win.picker_tab_container
        assert not bar.isHidden() and not container.isHidden()
        assert visible_picker_chrome_height(win) > 0
        container.hide()
        assert visible_picker_chrome_height(win) == 0
        container.show()
        bar.hide()
        assert visible_picker_chrome_height(win) == 0
        bar.show()
        assert visible_picker_chrome_height(win) > 0
        win.show()
        settle()
        assert visible_picker_chrome_height(win) > 0
        win.cfg["showModuleSwitchButton"] = False
        win._sync_picker_tab_bar()
        settle()
        assert bar.isHidden()
        assert visible_picker_chrome_height(win) == 0
''')


def test_docked_picker_matches_primary_picker_geometry_and_overlays(tmp_path):
    _run(tmp_path, r'''
    from ui.window_layout import resolve_picker_geometry

    # 1. Flip group: front = wheel.hsv in primary stack, back = oklab.visualizer
    #    docked at the top of panel_host above history + sliders.
    cfg = {
        "showColorWheel": True,
        "showLabVisualizer": False,
        "wheelModuleTabs": ["hsv"],
        "colorSpaceModule": "hsv",
        "visualizerMode": "lab",
        "labViewShape": "disc",
        "previewBoxPosition": "bottom-left",
        "showPickerSwatches": True,
        "showColorValueReadout": True,
        "showModuleSwitchButton": True,
        "panelDrag": False,
        "showSlidersHistory": True,
        "showSlidersRGB": True,
        "showSlidersHSV": True,
        "showSlidersLAB": True,
        "workspaceFlips": [{
            "name": "取色",
            "front": ["wheel.hsv"],
            "back": ["oklab.visualizer"],
            "flipped": False,
            "showButton": False,
        }],
        "panelLayout": {
            "version": 1,
            "root": {
                "kind": "split",
                "orientation": "vertical",
                "children": [
                    {"kind": "leaf", "panel": "oklab.visualizer"},
                    {
                        "kind": "split",
                        "orientation": "vertical",
                        "children": [
                            {"kind": "leaf", "panel": "history"},
                            {"kind": "leaf", "panel": "sliders.rgb"},
                            {"kind": "leaf", "panel": "sliders.hsv"},
                            {"kind": "leaf", "panel": "sliders.lab"},
                        ],
                        "sizes": [],
                        "resizable": False,
                    },
                ],
                "sizes": [],
            },
            "seed": "tabs",
        },
    }
    with session(cfg) as win:
        stack_rect = win.stack.geometry()
        front_preview = win.preview_box.geometry()
        front_readout = win.readout_wheel.geometry()
        front_hist = win.panel_host.widget_for("history")
        front_hist_x = front_hist.mapTo(win, front_hist.rect().topLeft()).x()
        front_hist_w = front_hist.width()
        expected_circle = resolve_picker_geometry(
            stack_rect.width(), stack_rect.height()
        ).circle

        win.workspace_flip(0)
        settle()

        page = win.panel_host.widget_for("oklab.visualizer")
        assert page is not None and page.isVisible()
        page_tl = page.mapTo(win, page.rect().topLeft())
        assert page_tl.x() == stack_rect.x(), (page_tl.x(), stack_rect.x())
        assert page_tl.y() == stack_rect.y(), (page_tl.y(), stack_rect.y())
        assert page.width() == stack_rect.width(), (page.width(), stack_rect.width())
        assert page.height() == stack_rect.height(), (page.height(), stack_rect.height())

        dcx, dcy, dr = page.lab_square._disc_metrics()
        assert abs(dcx - expected_circle.x) <= 0.5, (dcx, expected_circle.x)
        assert abs(dcy - expected_circle.y) <= 0.5, (dcy, expected_circle.y)
        assert abs(dr - expected_circle.radius) <= 0.5, (dr, expected_circle.radius)

        pv_tl = page.preview.mapTo(win, page.preview.rect().topLeft())
        assert page.preview.size() == front_preview.size(), (page.preview.size(), front_preview.size())
        assert abs(pv_tl.x() - front_preview.x()) <= 2, (pv_tl.x(), front_preview.x())
        assert abs(pv_tl.y() - front_preview.y()) <= 2, (pv_tl.y(), front_preview.y())

        ro_tl = page.readout.mapTo(win, page.readout.rect().topLeft())
        assert page.readout._pill_backdrop is False
        assert ro_tl.x() == front_readout.x(), (ro_tl.x(), front_readout.x())
        assert ro_tl.y() == front_readout.y(), (ro_tl.y(), front_readout.y())

        back_hist = win.panel_host.widget_for("history")
        back_hist_x = back_hist.mapTo(win, back_hist.rect().topLeft()).x()
        assert back_hist_x == front_hist_x, (back_hist_x, front_hist_x)
        assert back_hist.width() == front_hist_w, (back_hist.width(), front_hist_w)

    # 2. Docked wheel.rgb in panel_host also matches primary width, square height,
    #    and overlay placement without horizontal slider jump.
    wheel_cfg = dict(cfg)
    wheel_cfg["showColorWheel"] = False
    wheel_cfg["workspaceFlips"] = []
    wheel_cfg["panelLayout"] = {
        "version": 1,
        "root": {
            "kind": "split",
            "orientation": "vertical",
            "children": [
                {"kind": "leaf", "panel": "wheel.rgb"},
                {
                    "kind": "split",
                    "orientation": "vertical",
                    "children": [
                        {"kind": "leaf", "panel": "history"},
                        {"kind": "leaf", "panel": "sliders.rgb"},
                    ],
                    "sizes": [],
                    "resizable": False,
                },
            ],
            "sizes": [],
        },
        "seed": "tabs",
    }
    with session(wheel_cfg) as win:
        wpage = win.panel_host.widget_for("wheel.rgb")
        assert wpage is not None and wpage.isVisible()
        wpage_tl = wpage.mapTo(win, wpage.rect().topLeft())
        expected_w = win.width() - win.main_layout.contentsMargins().left() - win.main_layout.contentsMargins().right()
        assert wpage_tl.x() == win.main_layout.contentsMargins().left()
        assert wpage.width() == expected_w, (wpage.width(), expected_w)
        assert wpage.height() == expected_w, (wpage.height(), expected_w)
        assert win.picker_tab_bar.isVisible()
        assert win.picker_tab_bar.tab_keys() == ["rgb"]
        assert wpage.readout._pill_backdrop is False
''')


def test_plan_b_wysiwyg_wheel_tabs_and_float_borrowing(tmp_path):
    """Plan B: all visible picker tabs show as checked in main library,
    click toggles tab membership symmetrically without jarring active wheel,
    and non-active ungrouped tab wheels remain borrowable into floating windows.
    """
    _run(tmp_path, r'''
    from ui.panels.placement import workspace_layout

    cfg = {
        "showColorWheel": True,
        "showLabVisualizer": False,
        "wheelModuleTabs": ["vhsv", "hls", "rgb", "lch"],
        "wheelModuleOrder": list(_MODULE_ORDER),
        "colorSpaceModule": "vhsv",
        "showModuleSwitchButton": True,
        "panelDrag": False,
        "workspaceFlips": [],
    }
    with session(cfg) as win:
        editor = win.open_workspace()
        settle()
        bar = win.picker_tab_bar
        cards = editor.library._cards

        # 1. WYSIWYG: every wheel in the top tab strip is checked in main library;
        #    wheel.hsv (not in wheelModuleTabs) is unchecked.
        assert bar.tab_keys() == ["vhsv", "hls", "rgb", "lch"], bar.tab_keys()
        for key in ("vhsv", "hls", "rgb", "lch"):
            assert cards["wheel." + key].isChecked(), key
            assert win.workspace_visible("wheel." + key), key
        assert not cards["wheel.hsv"].isChecked()
        assert not win.workspace_visible("wheel.hsv")

        # 2. Clicking a checked non-active wheel card removes it from the tab bar;
        #    clicking it again restores it without jarring the active wheel (vhsv).
        cards["wheel.rgb"].click()
        settle()
        assert bar.tab_keys() == ["vhsv", "hls", "lch"], bar.tab_keys()
        assert not cards["wheel.rgb"].isChecked()
        assert win._current_module == "vhsv"

        cards["wheel.rgb"].click()
        settle()
        assert set(bar.tab_keys()) == {"vhsv", "hls", "rgb", "lch"}, bar.tab_keys()
        assert cards["wheel.rgb"].isChecked()
        assert win._current_module == "vhsv"

        # 3. Free tab wheels stay excluded from layout.owned so a floating window
        #    can still borrow them while the primary wheel (vhsv) stays locked.
        layout = workspace_layout(win)
        assert "wheel.vhsv" in layout.owned
        for key in ("hls", "rgb", "lch"):
            assert "wheel." + key in layout.main, key
            assert "wheel." + key not in layout.owned, key

        float_win = win.create_floating_workspace()
        local = win.editor_for(float_win)
        settle()
        assert not local.library._cards["wheel.vhsv"].isEnabled()
        for key in ("hls", "rgb", "lch"):
            assert local.library._cards["wheel." + key].isEnabled(), key

        local.library._cards["wheel.hls"].click()
        settle()
        assert win.floating_windows()["wheel.hls"] is float_win
        assert "hls" not in bar.tab_keys()
        assert not cards["wheel.hls"].isEnabled()

        local.cancel.click()
        editor.cancel.click()
        settle()
''')


def test_flip_roundtrip_never_traps_ungrouped_wheel_tabs(tmp_path):
    """Flipping a grouped LAB pane away must return the stack to ungrouped
    enabled wheel tabs so checked wheel cards never vanish irreversibly.
    """
    _run(tmp_path, r'''
    lab = registry.LAB_FLOAT_ID
    ok = registry.OKLAB_FLOAT_ID
    cfg = {
        "showColorWheel": True,
        "showLabVisualizer": True,
        "visualizerMode": "oklab",
        "wheelModuleTabs": ["vhsv", "hls", "rgb", "lch"],
        "wheelModuleOrder": list(_MODULE_ORDER),
        "colorSpaceModule": "vhsv",
        "workspaceView": "lab",
        "showModuleSwitchButton": True,
        "panelDrag": False,
        "workspaceFlips": [{
            "name": "Picker",
            "front": ["wheel.hsv"],
            "back": [ok, lab],
            "flipped": False,
        }],
        "panelLayout": make_panel_layout(
            dock.Leaf(registry.HISTORY), dock.Leaf("wheel.hsv"),
        ),
    }
    with session(cfg) as win:
        bar = win.picker_tab_bar
        # Even starting with stale workspaceView="lab" on front face, ungrouped
        # enabled wheel tabs must show in the primary stack, matching Module Library.
        assert not win.stack.isHidden() and win.stack.currentIndex() == 0
        assert bar.tab_keys() == ["vhsv", "hls", "rgb", "lch"], bar.tab_keys()
        assert "wheel.hsv" in win.panel_host.visible_panels()

        # Flip to back: LAB/OKLab takes the primary stack; docked HSV hides.
        win.workspace_flip(0)
        settle()
        assert not win.stack.isHidden() and win.stack.currentIndex() == 1
        assert bar.tab_keys() == ["lab", "oklab"], bar.tab_keys()
        assert "wheel.hsv" not in win.panel_host.visible_panels()

        # Flip back to front: ungrouped wheel tabs return symmetrically and
        # unchecking a card updates the live tab strip immediately.
        win.workspace_flip(0)
        settle()
        assert not win.stack.isHidden() and win.stack.currentIndex() == 0
        assert bar.tab_keys() == ["vhsv", "hls", "rgb", "lch"], bar.tab_keys()
        assert "wheel.hsv" in win.panel_host.visible_panels()

        editor = win.open_workspace()
        settle()
        assert all(editor.library._cards["wheel." + k].isChecked()
                   for k in ("hsv", "vhsv", "hls", "rgb", "lch"))
        editor.library._cards["wheel.vhsv"].click()
        settle()
        assert bar.tab_keys() == ["hls", "rgb", "lch"], bar.tab_keys()
        assert not editor.library._cards["wheel.vhsv"].isChecked()
        editor.cancel.click()
        settle()
''')
