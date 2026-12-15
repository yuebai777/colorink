"""Ownership is a property of the layout, not of the current Qt parent."""
from tests.test_workspace_drop import _run


def test_newly_placed_modules_stay_reserved_until_their_editor_finishes(tmp_path):
    _run(tmp_path, r'''
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    # sliders.rgb starts unchecked: click adds, click removes (claimed),
    # Undo restores, remove again, and Done releases it to the float.
    pid = 'sliders.rgb'
    assert not w.workspace_visible(pid)
    assert local.library._cards[pid].isEnabled()
    editor.library._cards[pid].click()
    settle()
    assert w.workspace_visible(pid)
    editor.library._cards[pid].click()
    settle()
    assert not w.workspace_visible(pid)
    assert not local.library._cards[pid].isEnabled(), ('main Undo could reclaim', pid)
    assert not w._can_add_to_float(win, pid)
    editor.undo.click()
    settle()
    assert w.workspace_visible(pid) and w.panel_widget(pid).window() is w
    editor.library._cards[pid].click()
    settle()
    # wheel.rgb starts in wheelModuleTabs: checked in main, unlocked in float.
    pid = 'wheel.rgb'
    assert w.workspace_visible(pid)
    assert local.library._cards[pid].isEnabled()
    assert w._can_add_to_float(win, pid)
    editor.library._cards[pid].click()
    settle()
    assert not w.workspace_visible(pid) and 'rgb' not in w.picker_tab_bar.tab_keys()
    assert not local.library._cards[pid].isEnabled(), 'main Undo could reclaim'
    assert not w._can_add_to_float(win, pid)
    editor.undo.click()
    settle()
    assert w.workspace_visible(pid) and w.panel_widget(pid).window() is w
    editor.library._cards[pid].click()
    settle()
    editor.done.click()
    settle()
    for pid in ('wheel.rgb', 'sliders.rgb'):
        assert local.library._cards[pid].isEnabled()
        local.library._cards[pid].click()
        settle()
        assert w.floating_windows()[pid] is win
    # The draft and its editor die, but the reusable modules must outlive both.
    from PyQt6 import sip
    from PyQt6.QtCore import QEvent
    panels = [w.panel_widget(pid) for pid in ('wheel.rgb', 'sliders.rgb')]
    local.cancel.click()
    settle()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(local) and sip.isdeleted(win)
    assert not w.floating_windows() and not w._float_editors
    assert all(not sip.isdeleted(panel) for panel in panels)
''')


def test_main_drag_cannot_commit_after_its_session_ends(tmp_path):
    _run(tmp_path, r'''
    other = w.create_floating_workspace()
    def close_editor(d, action):
        args = move, d.mimeData(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        point = above(host, hsv)
        for cls in (QDragEnterEvent, QDragMoveEvent):
            event = cls(point, *args)
            app.sendEvent(host, event)
            assert event.isAccepted()
        event = QDropEvent(QPointF(point), *args)
        app.sendEvent(host, event)
        assert event.isAccepted()
        editor.cancel.click()
        w.open_workspace()  # the same QWidget is reused for this *new* session
        return move
    with patch.object(QDrag, 'exec', close_editor):
        w.workspace_drag(rgb, QPoint(10, 12))
    settle()
    assert not w.workspace_visible(rgb), 'old drag leaked into a different edit'
    assert not editor.undo.isEnabled()
    assert w.editor_for(other).library._cards[rgb].isEnabled()
    w.finish_workspace(other, cancel=True)
''')


def test_suspended_slots_do_not_become_picker_tabs_or_available_cards():
    from ui.panels.placement import WorkspaceLayout
    a, b = object(), object()
    layout = WorkspaceLayout.resolve(
        {'showSlidersRGB': False}, active='hsv', tabs=('hsv', 'rgb', 'hls', 'lch', 'vhsv'),
        column=('wheel.rgb', 'sliders.rgb'), edges=('wheel.lch',),
        floating={'wheel.hls': a}, reserved={'wheel.vhsv': b},
    )
    assert layout.tabs == ('hsv',)
    assert layout.primary == 'wheel.hsv'
    assert layout.main & {'wheel.hsv', 'wheel.rgb', 'wheel.lch', 'wheel.hls'} == {
        'wheel.rgb', 'wheel.lch', 'wheel.hsv'}
    assert layout.can_place('sliders.rgb', a)  # disabled slider = return address only
    assert not layout.can_place('wheel.rgb', a)
    assert not layout.can_place('wheel.hsv', b)
    assert not layout.can_place('wheel.lch', a)
    assert layout.can_place('wheel.hls', a) and not layout.can_place('wheel.hls', b)
    assert layout.can_place('wheel.vhsv', b) and not layout.can_place('wheel.vhsv', a)
    assert not layout.can_place('wheel.vhsv', None)
    assert layout.can_place('lab.visualizer', a)  # the LAB float has a separate canvas


def test_placement_is_detached_from_future_window_changes():
    from ui.panels.placement import WorkspaceLayout
    a, b = object(), object()
    windows = {'wheel.hsv': a, 'history': a, 'mixer': b}
    layout = WorkspaceLayout.resolve({}, active='hsv', tabs=('hsv', 'hls', 'rgb'),
                                     floating=windows, local=('history', 'wheel.hsv'))
    windows.clear()
    assert layout.primary == 'wheel.hls'
    assert layout.tabs == ('hls', 'rgb')
    assert layout.main >= {'wheel.hls', 'wheel.rgb'}
    assert 'wheel.hls' in layout.owned and 'wheel.rgb' not in layout.owned
    assert not layout.can_place('history', None)
    assert layout.can_place('mixer', None)  # a legacy tear-off follows main settings
    assert not layout.can_place('wheel.hsv', b)
    assert layout.can_place('wheel.rgb', b)  # free tab candidate stays borrowable


def test_layout_engine_is_usable_without_loading_window_or_widget_code():
    import subprocess
    import sys
    from pathlib import Path

    result = subprocess.run([sys.executable, '-c', '''
import sys
from ui.panels import slider_layout, placement, layout_codec
assert slider_layout.visibility({}, 'hsv')['RGB']
assert 'PyQt6.QtWidgets' not in sys.modules, 'reading a layout pulled in the desktop GUI'
'''], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr


def test_returning_a_tab_with_sparse_settings_does_not_disable_other_wheels():
    from core.color_modules import enable_wheel_tab, reorder_wheel_tabs
    cfg = {}
    enable_wheel_tab(cfg, 'rgb')
    assert cfg.get('wheelModuleTabs', ['hsv', 'vhsv', 'hls', 'rgb', 'lch']) == [
        'hsv', 'vhsv', 'hls', 'rgb', 'lch']
    cfg.update(wheelModuleTabs=['hsv', 'hls', 'lch'])
    reorder_wheel_tabs(cfg, ['lch', 'hsv'], active='hsv')
    assert cfg['wheelModuleOrder'] == ['lch', 'vhsv', 'hls', 'rgb', 'hsv']
    assert cfg['wheelModuleTabs'] == ['lch', 'hls', 'hsv']
    enable_wheel_tab(cfg, 'rgb')
    assert cfg['wheelModuleTabs'] == ['lch', 'hls', 'rgb', 'hsv']


def test_removing_a_float_member_parks_it_until_undo_or_done(tmp_path):
    _run(tmp_path, r'''
    editor.done.click()
    assert w.float_panel('history', position=QPoint(200, 50))
    win = w.floating_windows()['history']
    local = w.open_workspace(win)
    local.library._cards['sliders.rgb'].click()
    settle()
    local.library._cards['history'].click()
    settle()
    assert 'history' not in win.panel_ids
    assert host.widget_for('history') is None, 'an uncommitted removal remounted the panel in main'
    assert not w.panel_widget('history').isVisible()
    local.undo.click()
    settle()
    assert w.panel_widget('history').window() is win
    local.library._cards['history'].click()
    local.done.click()
    settle()
    assert host.widget_for('history') is w.panel_widget('history')
    assert w.panel_widget('history').isVisible()
''')


def test_docked_wheels_share_the_main_face_shortcut(tmp_path):
    _run(tmp_path, r'''
    drag('wheel.rgb', w.stack, w.stack.rect().center())
    editor.select(3)
    editor.flips.put(0, 'front', 'sliders.hsv')
    editor.done.click()
    settle()
    wheel = w.panel_widget('wheel.rgb').wheel
    assert wheel.isVisible()
    with patch.object(QApplication, 'widgetAt', return_value=wheel):
        assert w.workspace_face_at(QPoint(1, 1)) == (None, 0)
        assert w._run_lab_view_shortcut(QPoint(1, 1))
    settle()
    assert not wheel.isVisible() and w.pane_lab.isVisible()
    w.toggle_picker_mode()
    settle()
    assert wheel.isVisible()
''')


def test_group_move_validates_the_entire_drag_before_detaching_any_member(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import rearrange
    drag('wheel.rgb', w.stack, w.stack.rect().center())
    settle()
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    local.library._cards['wheel.hls'].click()
    settle()
    before = w._workspace_state()
    ctrl = w.picker_drop
    assert not ctrl.apply_panel_drop(('wheel.rgb', 'wheel.hls'), rearrange.TOP)
    assert not ctrl.apply_panel_drop(('wheel.rgb',), 'obsolete-zone')
    assert not ctrl.apply_panel_drop(('wheel.rgb', 'obsolete-panel'), rearrange.LEFT)
    assert w._workspace_state() == before
    assert w.panel_widget('wheel.rgb').window() is w
    assert w.panel_widget('wheel.hls').window() is win
    local.cancel.click()
''')


def test_global_picker_masks_and_local_face_masks_have_distinct_scopes():
    from ui.panels import flip
    members = ('wheel.hsv', 'wheel.rgb', 'lab.visualizer', 'history')
    cfg = {flip.KEY: [{'name': 'A', 'front': ['history'], 'back': ['picker'], 'flipped': False}]}
    local = [{'name': 'B', 'front': ['wheel.hsv'], 'back': ['wheel.rgb'], 'flipped': False}]
    assert flip.suppressed(cfg, members) == {'wheel.hsv', 'wheel.rgb'}
    assert flip.suppressed(cfg, members, local_groups=[]) == set()
    assert flip.suppressed(cfg, members, local_groups=local) == {'wheel.rgb'}
    cfg.update(hideWheelAffectsFloating=True, showLabVisualizer=False)
    assert flip.suppressed(cfg, members, local_groups=local) == {'wheel.rgb', 'lab.visualizer'}
    assert flip.suppressed(cfg, members) == {'wheel.hsv', 'wheel.rgb', 'lab.visualizer'}


def test_all_native_drop_targets_respect_a_float_undo_reservation(tmp_path):
    _run(tmp_path, r'''
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    p = 'wheel.rgb'
    ctrl = w.picker_drop
    for pid in ('wheel.hls', p, p):
        local.library._cards[pid].click()
        settle()
    assert p not in w.floating_windows() and w._reserved_elsewhere(p)
    for accept in (w._can_accept_external_panel, ctrl._can_host_accept_external,
                   lambda pid: ctrl._can_drop_onto_picker((pid,), from_floating=False)):
        assert not accept(p), accept
        assert not accept('wheel.hls'), accept
        assert accept('wheel.hsv'), accept
    assert ctrl._can_host_accept_external('history')
    local.undo.click()
    settle()
    assert w.panel_widget(p).window() is win
    local.cancel.click()
    settle()
    assert w._can_accept_external_panel(p) and ctrl._can_host_accept_external(p)
''')


def test_deferred_picker_drop_never_commits_to_a_reopened_editor(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import rearrange
    ctrl = w.picker_drop
    with patch.object(ctrl, 'apply_panel_drop') as apply:
        ctrl.defer_panel_drop('history', rearrange.LEFT)
        editor.cancel.click()
        w.open_workspace()
        settle()
        apply.assert_not_called()
        ctrl.defer_panel_drop('history', rearrange.LEFT)
        settle()
        apply.assert_called_once_with(('history',), rearrange.LEFT)
''')


def test_moving_a_group_across_hosts_never_saves_a_half_moved_column(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import rearrange, layout_codec
    ctrl = w.picker_drop
    with patch.object(w, 'save_panel_layout', wraps=w.save_panel_layout) as record:
        assert ctrl.apply_panel_drop((history, hsv), rearrange.LEFT)
        settle()
    assert record.call_count == 1, record.call_args_list
    assert ctrl.left_host.layout_ids() == (history, hsv)
    assert not set(host.layout_ids()).intersection((history, hsv))
    assert layout_codec.valid_snapshot(layout_codec.capture(w.cfg))
''')


def test_loading_overlapping_slots_repairs_the_saved_column_before_export(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import store, rearrange, layout_codec
    stale = host.tree()
    assert w.picker_drop.apply_panel_drop((history,), rearrange.LEFT)
    settle()
    store.save_into(w.cfg, stale, w.arrangement_seed())
    assert not layout_codec.valid_snapshot(layout_codec.capture(w.cfg))
    w.refresh_slider_visibility_and_order()
    settle()
    assert history not in host.layout_ids()
    assert history in w.picker_drop.left_host.layout_ids()
    assert layout_codec.valid_snapshot(layout_codec.capture(w.cfg))
''')
