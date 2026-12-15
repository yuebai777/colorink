"""Picker tab bar: wheel modules on the wheel page, LAB/OKLab on the LAB page.

Replaces the bottom-right module cycle button. Covers the panel-grip reorder
(dragging a tab reorders it without switching the active module) and the local
view shortcut over the strip. Runs a real MainWindow in a subprocess (same
pattern as test_tab_drag_and_wheel_regression).
"""

import os
import subprocess
import sys

from ui.window.module_defs import (
    normalize_lab_visualizer_order,
    normalize_wheel_module_order,
    normalize_wheel_module_tabs,
)


def test_wheel_order_keeps_every_module_once():
    assert normalize_wheel_module_order(["lch", "hsv", "lch", "bogus"]) == [
        "lch", "hsv", "vhsv", "hls", "rgb"]


def test_wheel_tabs_follow_order_and_never_empty():
    order = ["rgb", "hsv", "vhsv", "hls", "lch"]
    assert normalize_wheel_module_tabs(["hsv", "rgb"], order) == ["rgb", "hsv"]
    assert normalize_wheel_module_tabs([], order, "hls") == ["hls"]


def test_lab_order_normalizes():
    assert normalize_lab_visualizer_order(["oklab"]) == ["oklab", "lab"]
    assert normalize_lab_visualizer_order(None) == ["lab", "oklab"]


def test_empty_picker_tab_return_hint(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PyQt6.QtWidgets import QApplication

    from core import i18n
    from ui.picker_panes import PickerTabBar

    app = QApplication.instance() or QApplication([])
    bar = PickerTabBar()
    bar.setStyleSheet('QTabBar { font-size: 16px; }')
    bar.setMinimumHeight(5)
    bar.resize(640, 5)
    bar.show()
    app.processEvents()
    original = bar.minimumHeight(), bar.styleSheet()
    images = []
    for language in (i18n.LANG_ZH, i18n.LANG_EN):
        monkeypatch.setattr(i18n, 'get_language', lambda lang=language: lang)
        bar.set_return_hint(True)
        assert bar.height() >= max(20, bar.fontMetrics().height() + 6)
        assert not bar.count() and bar.acceptDrops()
        images.append(bar.grab().toImage())
    assert images[0] != images[1]
    bar.set_return_hint(False)
    assert (bar.minimumHeight(), bar.styleSheet()) == original
    bar.close()


_SCRIPT = r"""
import os, sys
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, r'ROOT')
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from core import config
import ui.main_window as main_window

app = QApplication(sys.argv)
cfg = config.load_hotkey_config()
cfg.update({'colorSpaceModule': 'hsv', 'hideHueRing': False, 'onlyShowInCsp': False,
            'floatingPanels': {}, 'visualizerMode': 'lab', 'showModuleSwitchButton': True,
            'wheelModuleTabs': ['hsv', 'vhsv', 'hls', 'rgb', 'lch'],
            'wheelModuleOrder': ['hsv', 'vhsv', 'hls', 'rgb', 'lch'],
            'labVisualizerOrder': ['lab', 'oklab'],
            'labVisualizerTabs': ['lab', 'oklab']})
with patch('core.config.load_hotkey_config', return_value=dict(cfg)), \
     patch('core.config.save_hotkey_config'), \
     patch('core.memory_sync.MemorySyncThread.start'), \
     patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), \
     patch('core.global_hotkeys.unbind_all'):
    win = main_window.MainWindow()
    win.show(); app.processEvents()
    bar = win.picker_tab_bar
    # No bottom-right module button any more.
    assert not hasattr(win, 'btn_module')
    assert bar.isVisible()
    assert win.picker_top_gap.isHidden(), 'no redundant top gap when wheel grip strip is hidden'
    assert win._top_stack_gap.isHidden(), 'picker tab bar hugs stack cleanly without wheel grip'
    assert bar.tab_keys() == ['hsv', 'vhsv', 'hls', 'rgb', 'lch'], bar.tab_keys()
    # Tab bar sits between the title bar and the picker.
    assert bar.mapTo(win.central, bar.rect().topLeft()).y() >= win.title_bar.geometry().bottom()
    assert win.stack.geometry().top() >= bar.mapTo(win.central, bar.rect().bottomLeft()).y()
    # Picker stays square and bound to the window width.
    app.processEvents()
    win._adjust_content_height(); app.processEvents()
    assert win.stack.width() == win.stack.height(), (win.stack.width(), win.stack.height())

    # Exercise the real press path: the editor records changes synchronously.
    editor = win.open_workspace()
    app.processEvents()
    before = editor.history_states()
    order = bar.tab_keys()
    rgb = bar.tabRect(order.index('rgb')).center()
    first = bar.tabRect(0).center()
    left = Qt.MouseButton.LeftButton
    assert win._current_module == bar.current_key() == 'hsv'
    QTest.mousePress(bar, left, pos=rgb)
    assert win._current_module == bar.current_key() == 'hsv', win._current_module
    QTest.mouseMove(bar, first)
    assert bar.tab_keys()[0] == 'rgb'
    assert bar.current_key() == win._current_module == 'hsv'
    QTest.mouseMove(bar, rgb)
    QTest.mouseRelease(bar, left, pos=rgb)
    assert bar.tab_keys() == order and bar.current_key() == 'hsv'
    assert editor.history_states() == before, 'dragging back is neither a click nor an edit'

    QTest.mousePress(bar, left, pos=rgb)
    QTest.mouseMove(bar, first)
    QTest.mouseRelease(bar, left, pos=first)
    assert bar.tab_keys() == ['rgb', 'hsv', 'vhsv', 'hls', 'lch'], bar.tab_keys()
    assert win.cfg['wheelModuleOrder'][0] == 'rgb', win.cfg['wheelModuleOrder']
    assert win.wheel_stack.widget(0).key == 'rgb', win.wheel_stack.widget(0).key
    assert win._current_module == bar.current_key() == 'hsv', win._current_module
    assert win.wheel_stack.currentWidget().key == 'hsv'
    assert len(editor.history_states()) == len(before) + 1, 'one reorder, no intermediate selections'

    QTest.mouseClick(bar, left, pos=bar.tabRect(0).center())
    assert win._current_module == 'rgb'
    assert win.color_wheel.wheel_mode == 'rgb-slice'
    assert len(editor.history_states()) == len(before) + 2
    editor.done.click()
    app.processEvents()

    QTest.keyClick(bar, Qt.Key.Key_Right)
    assert bar.current_key() == win._current_module == 'hsv'
    app.sendEvent(bar, QWheelEvent(QPointF(first), QPointF(bar.mapToGlobal(first)),
                                  QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
                                  Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    assert bar.current_key() == win._current_module == 'rgb'

    # Grip mode is a real panel grip: the active wheel page can be torn
    # off into a floating window, and the tab strip loses that page until it
    # is docked back.
    win.cfg['panelDrag'] = True
    win.refresh_slider_visibility_and_order()
    win._sync_picker_tab_bar(); win.apply_theme(); win._adjust_content_height()
    app.processEvents()
    # A wheel page can be dropped into the shared slider host (the same
    # PanelHost as the sliders), and its grip on the tab strip brings it back.
    host = win.panel_host
    frame = host.frame_for('sliders.hsv')
    assert frame is not None
    drop_pos = frame.mapTo(host, QPoint(frame.width() // 2,
                                       frame.height() // 2))
    assert host.apply_drop('wheel.lch', drop_pos)
    app.processEvents()
    assert 'wheel.lch' in host.tree().panels(), host.tree().panels()
    assert 'lch' not in bar.tab_keys(), bar.tab_keys()
    win._on_wheel_grip_dropped('wheel.lch', 0)
    app.processEvents()
    assert 'wheel.lch' not in host.tree().panels(), host.tree().panels()
    assert 'lch' in bar.tab_keys(), bar.tab_keys()
    assert win.wheel_grip_bar.isVisible()
    assert not win.picker_top_gap.isHidden(), 'top gap separates tab strip and grip strip in grip mode'
    assert not win._top_stack_gap.isHidden(), 'grip mode keeps spacing above color wheel'
    assert win.wheel_grip_bar.title == win._current_module.upper()
    active_before = win._current_module
    float_id = 'wheel.' + active_before
    assert win._float_active_wheel_page()
    app.processEvents()
    assert float_id in win.floating_windows()
    float_win = win.floating_windows()[float_id]
    float_page = float_win.panel()
    assert float_page.panel is win.wheel_panels[active_before]
    assert float_page.preview.isVisible()
    assert not hasattr(float_page, 'mode_btn') and float_page.sv_lock_btn.isVisible()
    assert not float_win.title_bar.face_buttons.isVisible()
    with patch('PyQt6.QtWidgets.QApplication.widgetAt', return_value=float_page.panel.wheel):
        pos = float_page.mapToGlobal(float_page.rect().center())
        assert not win._is_lab_view_shortcut_zone(pos)
        assert not win._run_lab_view_shortcut(pos)
    assert float_win.height() > 300, float_win.height()
    assert bar.current_key() != active_before or active_before not in bar.tab_keys()
    assert win.wheel_stack.indexOf(win.wheel_panels[active_before]) < 0
    # The floating wheel reports its own native space; the docked page must
    # follow it (not stay on the colour it had when the page was torn off).
    float_page.panel.wheel.set_color(10, 20, 30)
    app.processEvents()
    assert win.current_rgb == (10, 20, 30), win.current_rgb
    assert win.color_wheel.get_color() == (10, 20, 30), win.color_wheel.get_color()
    assert win.dock_panel(float_id)
    app.processEvents()
    assert float_id not in win.floating_windows()
    assert win.wheel_stack.indexOf(win.wheel_panels[active_before]) >= 0
    assert bar.current_key() == active_before, (bar.current_key(), active_before)
    win.cfg['panelDrag'] = False
    win._sync_picker_tab_bar(); app.processEvents()
    assert not win.wheel_grip_bar.isVisible()
    assert win.picker_top_gap.isHidden()
    assert win._top_stack_gap.isHidden()

    # The unified tab shortcut switches tabs over BOTH the strip AND the wheel body.
    shortcut_start = bar.current_key()
    assert win._tab_toggle_target(bar.mapToGlobal(bar.rect().center())) == (win, bar)
    assert win._run_local_view_shortcut(bar.mapToGlobal(bar.rect().center()))
    app.processEvents()
    assert bar.current_key() != shortcut_start

    wheel_body_pos = win.pane_wheel.mapToGlobal(win.pane_wheel.rect().center())
    before_wheel_body = bar.current_key()
    assert win._tab_toggle_target(wheel_body_pos) == (win, bar)
    assert win._run_tab_shortcut(wheel_body_pos)
    app.processEvents()
    assert bar.current_key() != before_wheel_body
    assert win.stack.currentIndex() == 0, "tab shortcut over wheel must switch wheel tab, not LAB"

    bar.setCurrentIndex(bar.tab_keys().index('rgb')); app.processEvents()

    # Dedicated local LAB shortcut toggles Wheel <-> LAB cleanly.
    win.cfg['toggleLabLocalKey'] = 'M'
    assert win._run_lab_view_shortcut(wheel_body_pos)
    app.processEvents()
    assert win.stack.currentIndex() == 1
    # Over LAB view with LAB/OKLab tabs, unified tab shortcut also advances LAB/OKLab!
    assert bar.tab_keys() == ['lab', 'oklab'], bar.tab_keys()
    assert bar.current_key() == 'lab'
    lab_body_pos = win.pane_lab.mapToGlobal(win.pane_lab.rect().center())
    assert win._tab_toggle_target(lab_body_pos) == (win, bar)
    assert win._run_tab_shortcut(lab_body_pos)
    app.processEvents()
    assert win.cfg['visualizerMode'] == 'oklab'
    assert win.lab_square.render_mode == 'oklab'
    QTest.mouseClick(bar, left, pos=bar.tabRect(0).center())
    assert bar.current_key() == win.cfg['visualizerMode'] == win.lab_square.render_mode == 'lab'
    assert win.stack.currentIndex() == 1
    assert win._run_lab_view_shortcut(lab_body_pos)
    app.processEvents()
    assert win.stack.currentIndex() == 0
    assert bar.current_key() == 'rgb'

    # Hiding modules from settings removes their tabs.
    win.cfg['wheelModuleTabs'] = ['hsv', 'lch']
    win._sync_picker_tab_bar()
    assert set(bar.tab_keys()) == {'hsv', 'lch'}
    # The removed active module (rgb) hands over to the selected tab.
    assert win._current_module == bar.current_key() == 'hsv', win._current_module

    # Turning the bar off hides it (even if grip mode is on, no blank gap above grip).
    win.cfg['showModuleSwitchButton'] = False
    win.cfg['panelDrag'] = True
    win._sync_picker_tab_bar(); app.processEvents()
    assert not bar.isVisible()
    assert win.picker_top_gap.isHidden()
    win.cfg['panelDrag'] = False
    win._sync_picker_tab_bar(); app.processEvents()
    if len(sys.argv) > 1:
        win.cfg['showModuleSwitchButton'] = True
        win.cfg['wheelModuleTabs'] = ['hsv', 'vhsv', 'hls', 'rgb', 'lch']
        win._sync_picker_tab_bar(); win.apply_theme(); app.processEvents()
        win.grab().save(sys.argv[1])
    print('PICKER TAB BAR OK'); sys.stdout.flush()
    os._exit(0)
"""


def run_script(*extra):
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..")).replace("\\", "/")
    return subprocess.run(
        [sys.executable, "-c", _SCRIPT.replace("ROOT", root), *extra],
        capture_output=True, text=True, timeout=120,
    )


def test_picker_tab_bar_live_window():
    result = run_script()
    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    assert "PICKER TAB BAR OK" in result.stdout
