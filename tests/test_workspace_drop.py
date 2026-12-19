"""Real Qt drop targets; only the platform drag loop and OS services are replaced."""
import os
import subprocess
import sys
from pathlib import Path


def _run(tmp_path, scenario):
    result = subprocess.run(
        [sys.executable, '-X', 'faulthandler', '-c', _SETUP + scenario + _CLEANUP],
        cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                 PYTHONIOENCODING='utf-8'),
        check=False, capture_output=True, encoding='utf-8', errors='replace', timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]


def test_center_stacks_wheel_in_picker(tmp_path):
    _run(tmp_path, r'''
    bar = w.picker_tab_bar
    editor.library._cards['wheel.rgb'].click()
    settle()
    assert 'rgb' not in bar.tab_keys()
    drag('wheel.rgb', w.stack, w.stack.rect().center())
    assert bar.current_key() == 'rgb' and 'hsv' in bar.tab_keys()
    assert not w.picker_drop.owns_panel('wheel.rgb')
    editor.undo.click()
    settle()
    assert 'rgb' not in bar.tab_keys()
''')


def test_center_stacks_only_target_slider_in_tiled_workspace(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import rearrange
    frame = host.frame_for(hsv)
    point = frame.mapTo(host, frame.rect().center())
    assert host.show_drop_hint(point) == (hsv, rearrange.CENTER)
    drag(rgb, host, point)
    assert host.widget_for(history).isVisible()
    assert host.widget_for(rgb).isVisible()
    assert not host.widget_for(hsv).isVisible()
    assert host._tabs[0][1].pages == ((hsv,), (rgb,))
    assert not w.cfg['slidersTabs']
    editor.undo.click()
    settle()
    assert not host._tabs and host.widget_for(hsv).isVisible()
    # A grip from the main column uses the same panel-sized target.
    frame = host.frame_for(hsv)
    assert host.apply_drop(history, frame.mapTo(host, frame.rect().center()))
    settle()
    assert host._tabs[0][1].pages == ((hsv,), (history,))
    assert host.widget_for(history).isVisible()
''')


def test_library_drop(tmp_path):
    _run(tmp_path, _MODULES)


def test_library_places_individual_wheels(tmp_path):
    _run(tmp_path, _WHEELS)


def test_wheel_ownership_across_live_editors(tmp_path):
    _run(tmp_path, _OWNERS)


_SETUP = r'''
from unittest.mock import patch
from PyQt6.QtCore import QPoint, QPointF, Qt, QTimer
from PyQt6.QtGui import QDrag, QDragEnterEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtWidgets import QApplication
from core import config
from ui.main_window import MainWindow
from ui.panels import menu, registry, tree
from ui.panels.drag import PANEL_MIME, is_panel_drag_active

app = QApplication([])
move, ignore = Qt.DropAction.MoveAction, Qt.DropAction.IgnoreAction
rgb, hsv, history = 'sliders.rgb', 'sliders.hsv', 'history'
cfg = config.default_hotkey_config()
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, panelDrag=False,
           showSlidersRGB=False, showSlidersHSV=True, showSlidersHistory=True,
           showSlidersMixer=False, showSlidersSwatchBar=False, slidersTabs=False)
config.save_hotkey_config(cfg)

def settle():
    for _ in range(4):
        app.processEvents()

def drag(pid, widget=None, point=None, *, hover=None, cancel=False, outside=None, view_only=False):
    before = w._workspace_state()
    size = w.size()
    undo = len(editor._history)
    def execute(d, action):
        assert action == move and is_panel_drag_active()
        target = registry.wheel_panel_id(w._current_module) if pid == registry.PICKER else pid
        assert bytes(d.mimeData().data(PANEL_MIME)).decode() == target
        assert not d.pixmap().isNull()
        assert w._workspace_state() == before, 'drag start changed layout'
        assert w.size() == size
        if widget is None:
            return ignore
        args = move, d.mimeData(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        hover_point = hover if hover is not None else point
        for cls in (QDragEnterEvent, QDragMoveEvent):
            event = cls(hover_point, *args)
            app.sendEvent(widget, event)
            assert event.isAccepted(), cls
        settle()
        if widget in w.picker_drop.all_docked_hosts():
            assert widget.drop_hint_rect().contains(hover_point), (widget.drop_hint_rect(), hover_point)
        assert w._workspace_state() == before, 'hover changed layout'
        assert w.size() == size
        if cancel:
            return ignore
        event = QDropEvent(QPointF(point), *args)
        app.sendEvent(widget, event)
        assert event.isAccepted(), (pid, point)
        assert w._workspace_state() == before, 'layout changed before drag loop returned'
        return move
    cursor = outside if outside is not None else editor.frameGeometry().center()
    with patch.object(QDrag, 'exec', execute), patch('PyQt6.QtGui.QCursor.pos', return_value=cursor):
        w.workspace_drag(pid, QPoint(10, 12))
    settle()
    assert not is_panel_drag_active() and not w._workspace_dragging
    if cancel:
        assert w._workspace_state() == before and len(editor._history) == undo
        assert w.panel_host.drop_hint_rect() is None
    elif view_only:
        after = w._workspace_state()
        assert w.workspace_visible(pid) and after[:2] == before[:2] and after[2] != before[2]
        assert len(editor._history) == undo
    else:
        assert w.workspace_visible(pid) and len(editor._history) == undo + 1
        if key := menu.visibility_key(pid):
            assert config.load_hotkey_config()[key]

def tile_wheel(pid, *, left=False):
    x = 1 if left else w.stack.width() - 2
    drag(pid, w.stack, QPoint(x, w.stack.height() // 2))

def above(host, pid):
    frame = host.frame_for(pid)
    return frame.mapTo(host, QPoint(frame.width() // 2, 1))

with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
    w = MainWindow()
    w.show()
    w.open_workspace()
    editor = w.workspace_editor
    host = w.panel_host
    settle()
'''

_WHEELS = r'''
    # Plan B: every wheel in the top tab bar is shown as added in main.
    assert set(w.picker_tab_bar.tab_keys()) == {'hsv', 'vhsv', 'hls', 'rgb', 'lch'}
    for pid in registry.WHEEL_PANELS:
        assert w.workspace_visible(pid), pid

    # Clicking a checked card removes that page from the tab bar.
    editor.library._cards['wheel.rgb'].click()
    settle()
    assert not w.workspace_visible('wheel.rgb')
    assert 'rgb' not in w.picker_tab_bar.tab_keys()
    assert 'rgb' not in w.cfg['wheelModuleTabs']
    editor.undo.click()
    settle()
    assert w.workspace_visible('wheel.rgb')
    assert 'rgb' in w.picker_tab_bar.tab_keys()

    # Clicking + is the exact inverse of clicking the checked card.
    editor.library._cards['wheel.rgb'].click()
    settle()
    assert not w.workspace_visible('wheel.rgb')
    assert 'rgb' not in w.picker_tab_bar.tab_keys()
    editor.library._cards['wheel.rgb'].click()
    settle()
    assert w.workspace_visible('wheel.rgb')
    assert 'rgb' in w.picker_tab_bar.tab_keys()

    # Opposite edges create two independent siblings.
    tile_wheel('wheel.rgb')
    drag('wheel.hls', w.stack, QPoint(1, w.stack.height() // 2))
    def check_tiled():
        tiles = [w.panel_widget('wheel.' + key) for key in ('hsv', 'hls', 'rgb')]
        assert all(t.isVisible() and t.window() is w for t in tiles)
        areas = [t.rect().translated(t.mapTo(w, QPoint())) for t in tiles]
        assert all(min(a.width(), a.height()) >= 100 for a in areas), areas
        assert all(not a.intersects(b) for i, a in enumerate(areas) for b in areas[i+1:]), areas
    check_tiled()
    assert w.workspace_toggle('wheel.hls')
    settle()
    assert not w.workspace_visible('wheel.hls') and w.panel_widget('wheel.rgb').isVisible()
    editor.undo.click()
    settle()
    check_tiled()
    editor.cancel.click()
    settle()
    w.open_workspace()
    settle()
    # Cancel restores the default tabs; dragging tiles all five side-by-side.
    for pid in registry.WHEEL_PANELS:
        assert w.workspace_visible(pid), pid
    for i, pid in enumerate(('wheel.rgb', 'wheel.lch', 'wheel.hls', 'wheel.vhsv')):
        tile_wheel(pid, left=i % 2 == 1)
    for pid in registry.WHEEL_PANELS:
        panel = w.panel_widget(pid)
        assert panel.isVisible() and min(panel.width(), panel.height()) >= 100, (pid, panel.size())
    editor.cancel.click()
    settle()
    w.open_workspace()
    settle()
    # Removing the last tab must not silently insert another one.
    w.workspace_set_option('wheelModuleTabs', ['hsv'])
    editor.library._cards['wheel.hsv'].click()
    settle()
    assert not any(w.workspace_visible(pid) for pid in registry.WHEEL_PANELS)
    assert w.stack.currentIndex() == 1
    editor.library._cards['wheel.hls'].click()
    settle()
    assert w._current_module == 'hls' and w.panel_widget('wheel.hls').isVisible()
    editor.cancel.click()
    settle()
    w.open_workspace()
    settle()
'''

_OWNERS = r'''
    # A wheel in the main slider host is just as occupied as one on an edge.
    drag('wheel.rgb', host, above(host, hsv))
    editor.done.click()
    settle()
    editor = w.open_workspace()
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    settle()
    assert not local.library._cards['wheel.rgb'].isEnabled()
    assert not local.library._cards['wheel.hsv'].isEnabled()
    editor.library._cards['wheel.rgb'].edit.click()
    settle()
    assert editor._elements._wheel.wheel_mode == 'rgb-slice'
    assert w._current_module == 'hsv'
    assert editor._elements._pid == 'wheel.rgb'
    assert editor._elements._choices['flipColorWheelHorizontally'][True].isEnabled()
    editor.back.click()
    editor.library._cards['wheel.rgb'].click()
    settle()
    assert not local.library._cards['wheel.rgb'].isEnabled(), 'still reserved for main Undo'
    editor.done.click()
    settle()
    assert local.library._cards['wheel.rgb'].isEnabled()
    local.library._cards['wheel.rgb'].click()
    settle()
    assert w.floating_windows()['wheel.rgb'] is win
    editor = w.open_workspace()
    assert not editor.library._cards['wheel.rgb'].isEnabled()
    local.library._cards['wheel.rgb'].click()
    settle()
    assert not editor.library._cards['wheel.rgb'].isEnabled(), 'still reserved for local Undo'
    local.done.click()
    settle()
    assert editor.library._cards['wheel.rgb'].isEnabled()
    editor.done.click()
    settle()
    # A floating library left open follows the user's current picker tab.
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    w.picker_tab_bar.setCurrentIndex(w.picker_tab_bar.tab_keys().index('hls'))
    settle()
    assert not local.library._cards['wheel.hls'].isEnabled()
    assert local.library._cards['wheel.hsv'].isEnabled()
    local.cancel.click()
'''

_MODULES = r'''
    # Cancelling must not even briefly rebuild the main column or persist anything.
    with patch.object(host, 'set_tree', wraps=host.set_tree) as mount, \
         patch('core.config.save_hotkey_config') as save:
        drag(rgb, host, above(host, hsv), cancel=True)
        drag('wheel.hsv', cancel=True)
        drag(registry.LAB_FLOAT_ID, cancel=True)
        with patch.object(QApplication, 'mouseButtons', return_value=Qt.MouseButton.LeftButton):
            drag(rgb, cancel=True, outside=QPoint(-300, -300))
        with patch.object(w, 'float_panel', return_value=False):
            drag(rgb, cancel=True, outside=QPoint(-300, -300))
        mount.assert_not_called()
        save.assert_not_called()
    # Drop on an existing frame, including a disabled slot already in the tree.
    drag(rgb, host, above(host, hsv), hover=above(host, history))
    ids = host.tree().panels()
    assert ids.count(rgb) == 1 and ids.index(rgb) + 1 == ids.index(hsv), ids
    editor.undo.click()
    settle()
    assert rgb not in host.visible_panels() and not w.workspace_visible(rgb)
    # Picker top, then a hidden module into the existing top host.
    drag(rgb, w.stack, QPoint(w.stack.width() // 2, 2), hover=w.stack.rect().center())
    top = w.picker_drop.top_host
    assert top.visible_panels() == (rgb,) and rgb not in host.tree().panels()
    drag('mixer', top, above(top, rgb))
    assert tuple(top.tree().panels()) == ('mixer', rgb)
    w.workspace_hide(rgb)
    settle()
    # No premature mount back in the saved edge slot when moving to the center.
    drag(rgb, w.stack, w.stack.rect().center())
    assert rgb not in top.tree().panels() and rgb not in host.tree().panels()
    assert w.picker_drop.center_host.widget_for(rgb).isVisible()
    # Reposition an already visible module without toggling it or duplicating it.
    drag(rgb, host, above(host, hsv))
    assert not w.picker_drop.owns_panel(rgb) and host.widget_for(rgb).isVisible()
    w.workspace_hide(rgb)
    settle()
    # Tabs may omit hidden IDs entirely. Hover does not switch pages; release merges.
    w.workspace_set_option('slidersTabs', True)
    tabs = tree.Tabs((), 0, ((hsv,), (history,)))
    w.save_panel_layout(tabs)
    w.refresh_slider_visibility_and_order()
    settle()
    editor.changed()
    assert rgb not in host.tree().panels()
    bar = host._tabs[0][0].tabBar()
    point = bar.mapTo(host, bar.tabRect(1).center())
    drag(rgb, host, point, cancel=True)
    assert bar.currentIndex() == 0
    drag(rgb, host, point)
    assert (history, rgb) in host.tree().pages, host.tree()
    assert host.widget_for(rgb).isVisible() and not w.picker_drop.owns_panel(rgb)
    w.workspace_hide(rgb)
    settle()
    drag(rgb, cancel=True, outside=QPoint(-300, -300))
    assert not w.floating_windows()
    assert w.float_panel(rgb, position=QPoint(250, 100))
    settle()
    editor.changed()
    assert rgb in w.floating_windows() and rgb not in host.visible_panels()
    # The existing floating target schedules its reparenting for the next tick.
    # The intervening visibility refresh must not put the new widget in main.
    floating = w.floating_windows()[rgb]
    swatch = registry.SWATCH_BAR
    mounted = []
    host.mount_changed.connect(lambda: mounted.append(host.widget_for(swatch)))
    drag(swatch, floating, floating.rect().center())
    assert w.floating_windows()[swatch] is floating and swatch in floating.panel_ids
    assert not any(mounted), 'temporarily mounted in main before the floating handoff'
'''

_CLEANUP = r'''
    from PyQt6 import sip
    from PyQt6.QtCore import QEvent, QThreadPool
    w.finish_all_workspaces()
    app.removeEventFilter(w)
    for timer in w.findChildren(QTimer):
        timer.stop()
    w.hide()
    settle()
    # Individual wheels and LAB own rendering pools. Drain work before Qt
    # destructors run; detached widgets need not be children of w anymore.
    for top in app.topLevelWidgets():
        for pool in top.findChildren(QThreadPool):
            assert pool.waitForDone(10000), 'renderer failed to finish before teardown'
    w.deleteLater()
    # processEvents() alone never drains DeferredDelete in this manual loop.
    # Destroy windows while QApplication and the OS-service patches are live.
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(w)
'''


def test_wheel_card_and_grip_share_center_and_edge_targets():
    from PyQt6.QtWidgets import QApplication, QWidget

    from ui.panels import rearrange, tree
    from ui.panels.drag import library_drag
    from ui.panels.host import PanelHost

    app = QApplication.instance() or QApplication([])
    wheel = QWidget()
    host = PanelHost(lambda pid: wheel)
    host.set_allow_tab_drops(True)
    host.set_tree(tree.Leaf('wheel.rgb'))
    host.resize(240, 240)
    host.show()
    app.processEvents()
    try:
        center = host.rect().center()
        assert host.drop_target_at(center) == ('wheel.rgb', rearrange.CENTER)
        with library_drag('wheel.hls', (host,)):
            assert host.show_drop_hint(center) == ('wheel.rgb', rearrange.CENTER)
            assert host.drop_target_at(center) == ('wheel.rgb', rearrange.CENTER)
            assert host.drop_target_at(host.rect().topLeft()) == ('wheel.rgb', rearrange.LEFT)
        with library_drag('history', (host,)):
            assert host.drop_target_at(center) == ('wheel.rgb', rearrange.CENTER)
    finally:
        host.close()
