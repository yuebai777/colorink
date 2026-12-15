"""A wheel grip and its library card address a page, not the entire picker."""
import pytest

from tests.test_workspace_drop import _run


@pytest.mark.parametrize('control', ['minus', 'card'])
def test_hiding_one_of_two_picker_tabs_keeps_the_other_and_the_float(tmp_path, control):
    _run(tmp_path, f'    control = {control!r}\n' + r'''
    from PyQt6.QtWidgets import QToolButton
    from ui.panels import flip

    w.workspace_set_option('wheelModuleTabs', ['hsv', 'vhsv', 'hls'])
    window = w.create_floating_workspace()
    local = w.editor_for(window)
    local.library._cards['wheel.hls'].click()
    local.done.click()
    w.workspace_set_faces([dict(name='Picker', front=['picker'], back=[registry.LAB_FLOAT_ID], flipped=False)])
    w.workspace_set_option('hideWheelAffectsFloating', True)
    bar = w.picker_tab_bar
    bar.setCurrentIndex(1)
    editor.done.click()
    editor = w.open_workspace()
    settle()
    cards = editor.library._cards
    hls = w.panel_widget('wheel.hls')
    faces = flip.groups(w.cfg)

    def check(keys, active):
        settle()
        assert bar.tab_keys() == keys, (control, bar.tab_keys(), w.cfg['showColorWheel'])
        assert w.cfg['showColorWheel'] and w.stack.currentIndex() == 0
        assert bar.current_key() == w._current_module == w.cfg['colorSpaceModule'] == active
        assert w.wheel_stack.currentWidget() is w.wheel_panels[active]
        assert w.color_wheel is w.wheel_panels[active].wheel and w.color_wheel.isVisible()
        assert w.wheel_grip_bar.panel_id == 'wheel.' + active
        assert [k for k in ('hsv', 'vhsv') if cards['wheel.' + k].isChecked()] == keys
        assert flip.groups(w.cfg) == faces and flip.picker_pair(w.cfg) == 0
        assert not cards['wheel.hls'].isEnabled()
        assert hls.window() is window and hls.isVisible()

    check(['hsv', 'vhsv'], 'vhsv')
    if control == 'minus':
        next(b for b in w.wheel_grip_bar.findChildren(QToolButton) if getattr(b, '_hide', False)).click()
    else:
        cards['wheel.vhsv'].click()
    check(['hsv'], 'hsv')
    assert w.cfg['wheelModuleTabs'] == ['hsv', 'hls'], 'a float keeps its return slot'
    editor.undo.click()
    check(['hsv', 'vhsv'], 'vhsv')
    editor.redo.click()
    check(['hsv'], 'hsv')
    editor.done.click()
    saved = config.load_hotkey_config()
    assert saved['wheelModuleTabs'] == ['hsv', 'hls'] and saved['colorSpaceModule'] == 'hsv'
    assert saved['showColorWheel'] and 'wheel.hls' in saved['floatingPanels']
    w.hide()
    restored = MainWindow()
    restored.show()
    settle()
    assert restored.picker_tab_bar.tab_keys() == ['hsv']
    assert restored.wheel_panels['hsv'].isVisible() and not restored.wheel_panels['vhsv'].isVisible()
    assert restored.wheel_panels['hls'].window() is restored.floating_windows()['wheel.hls']
    app.removeEventFilter(restored)
    for timer in restored.findChildren(QTimer):
        timer.stop()
    restored.hide()
    restored.deleteLater()
''')


def test_main_library_face_badge_follows_current_wheel_immediately(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtWidgets import QToolButton
    from core import i18n

    i18n.set_language(i18n.LANG_ZH)
    w.workspace_set_option('labVisualizerTabs', ['lab'])
    w.workspace_set_option('visualizerMode', 'lab')
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'vhsv', 'hls'])
    window = w.create_floating_workspace()
    local = w.editor_for(window)
    local.library._cards['wheel.hls'].click()
    local.done.click()
    lab = registry.LAB_FLOAT_ID
    w.workspace_set_faces([dict(name='Picker', front=['picker'], back=[lab], flipped=False)])
    settle()
    editor._settle.setInterval(60_000)  # No idle refresh between checks.
    bar, cards = w.picker_tab_bar, editor.library._cards
    assert bar.tab_keys() == ['hsv', 'vhsv']
    assert w.panel_widget('wheel.hls').window() is window

    def check(key):
        active = 'wheel.' + key
        assert bar.current_key() == key
        assert not cards['wheel.hls'].isEnabled()
        checked = {pid for pid in (*registry.WHEEL_PANELS, lab) if cards[pid].isChecked()}
        expected_wheels = {'wheel.' + k for k in bar.tab_keys()}
        assert checked == expected_wheels | {lab}, checked
        badges = {pid: card.face for pid, card in cards.items() if card.face}
        assert badges == {**{pid: '1正' for pid in expected_wheels}, lab: '1背'}, badges

    check('hsv')
    bar.setCurrentIndex(1)
    check('vhsv')
    next(b for b in w.wheel_grip_bar.findChildren(QToolButton) if getattr(b, '_hide', False)).click()
    assert bar.tab_keys() == ['hsv']
    check('hsv')
    editor.undo.click()
    check('vhsv')
''')


def test_remove_middle_uses_neighbour_then_last_tab_can_hide_picker(tmp_path):
    _run(tmp_path, r'''
    bar = w.picker_tab_bar
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'vhsv', 'rgb'])
    bar.setCurrentIndex(1)
    editor.done.click()
    editor = w.open_workspace()
    settle()
    cards = editor.library._cards
    cards['wheel.vhsv'].click()
    settle()
    assert bar.tab_keys() == ['hsv', 'rgb'] and bar.current_key() == 'rgb', bar.tab_keys()
    drag('wheel.hsv', w.stack, w.stack.rect().center())  # An inactive tab can still be tiled by drag.
    settle()
    assert w.picker_drop.host_owning('wheel.hsv') is not None
    assert bar.tab_keys() == ['rgb'] and w.wheel_panels['hsv'].isVisible()
    cards['wheel.rgb'].click()
    settle()
    assert not w.cfg['showColorWheel'] and w.pane_lab.isVisible()
    assert w.wheel_panels['hsv'].isVisible()
    editor.cancel.click()
    settle()
    assert bar.tab_keys() == ['hsv', 'vhsv', 'rgb'] and bar.current_key() == 'vhsv'
    assert w.wheel_panels['vhsv'].isVisible() and not w.wheel_panels['hsv'].isVisible()
''')


def test_immediate_tab_switch_hide_undo_and_drag_back(tmp_path):
    _run(tmp_path, r'''
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'vhsv'])
    editor.done.click()
    editor = w.open_workspace()
    settle()
    editor._settle.setInterval(60_000)  # No idle tick between the interactions.
    bar, cards = w.picker_tab_bar, editor.library._cards
    bar.setCurrentIndex(1)
    assert cards['wheel.vhsv'].isChecked() and cards['wheel.hsv'].isChecked()
    cards['wheel.vhsv'].click()
    assert bar.tab_keys() == ['hsv'] and not cards['wheel.vhsv'].isChecked()
    editor.undo.click()
    assert bar.tab_keys() == ['hsv', 'vhsv'] and bar.current_key() == 'vhsv'
    editor.redo.click()
    assert bar.tab_keys() == ['hsv']
    drag('wheel.vhsv', bar, bar.tabRect(0).center())
    assert bar.tab_keys() == ['hsv', 'vhsv'] and bar.current_key() == 'vhsv'
    assert not w.picker_drop.owns_panel('wheel.vhsv')
''')


@pytest.mark.parametrize('action', ['click', 'drop'])
def test_replacing_the_last_hidden_tab_does_not_add_it_back(tmp_path, action):
    _run(tmp_path, f'    action = {action!r}\n' + r'''
    w.workspace_set_option('wheelModuleTabs', ['hsv'])
    bar, cards = w.picker_tab_bar, editor.library._cards
    cards['wheel.hsv'].click()
    settle()
    assert not w.cfg['showColorWheel'] and w.pane_lab.isVisible()
    if action == 'click':
        cards['wheel.rgb'].click()
    else:
        drag('wheel.rgb', bar, bar.tabRect(0).center())
    settle()
    assert bar.tab_keys() == ['rgb'] and w.wheel_panels['rgb'].isVisible(), bar.tab_keys()
    editor.undo.click()
    settle()
    assert not w.cfg['showColorWheel'] and w.pane_lab.isVisible()
    editor.redo.click()
    settle()
    assert bar.tab_keys() == ['rgb'] and w.wheel_panels['rgb'].isVisible(), bar.tab_keys()
''')


def test_hiding_last_member_of_paired_face_reveals_the_remaining_picker(tmp_path):
    _run(tmp_path, r'''
    w.workspace_set_option('wheelModuleTabs', ['hsv'])
    w.workspace_set_option('labVisualizerTabs', ['lab'])
    w.workspace_set_option('visualizerMode', 'lab')
    lab = registry.LAB_FLOAT_ID
    w.workspace_set_faces([dict(name='Picker', front=['picker'], back=[lab], flipped=False)])
    editor.library._cards['wheel.hsv'].click()
    settle()
    assert w.cfg['showLabVisualizer'] and w.pane_lab.isVisible() and not w.stack.isHidden()
    editor.undo.click()
    settle()
    assert w.wheel_panels['hsv'].isVisible()
    w.toggle_picker_mode()
    assert w.pane_lab.isVisible()
    editor.library._cards[lab].click()
    settle()
    assert w.cfg['showColorWheel'] and w.wheel_panels['hsv'].isVisible()
''')


_GRIP = r'''
    bar = w.picker_tab_bar
    editor._settle.setInterval(60_000)

    def drop_grip(grip, target, pos):
        assert grip.isVisible() and target.isVisible()
        args = (move, grip.mime_data(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        for event_type in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
            ev = event_type(QPointF(pos) if event_type == QDropEvent else pos, *args)
            app.sendEvent(target, ev)
            assert ev.isAccepted(), event_type
        settle()
'''


def test_last_wheel_in_column_can_be_dragged_back_to_empty_tab_strip(tmp_path):
    _run(tmp_path, _GRIP + r'''
    w.workspace_set_option('wheelModuleTabs', ['hsv'])
    drop_grip(w.wheel_grip_bar, host, above(host, hsv))
    editor.changed()
    pid = 'wheel.hsv'
    assert host.widget_for(pid) is w.wheel_panels['hsv'] and w.stack.isHidden()
    assert bar.count() == 0 and bar.isVisible() and bar.height() >= 16, bar.geometry()
    drop_grip(host.frame_for(pid).title_bar, bar, bar.rect().center())
    assert bar.tab_keys() == ['hsv'] and bar.current_key() == 'hsv'
    assert w.wheel_panels['hsv'].isVisible() and host.widget_for(pid) is None
    assert w.stack.width() == w.stack.height()
    editor.undo.click()
    settle()
    assert host.widget_for(pid) is w.wheel_panels['hsv'] and bar.height() >= 16
    editor.redo.click()
    settle()
    assert bar.tab_keys() == ['hsv'] and w.stack.isVisible()
''')


def test_grip_dropped_on_lab_strip_returns_wheel_and_shows_it(tmp_path):
    _run(tmp_path, _GRIP + r'''
    side = w.picker_drop.right_host
    pid = 'wheel.hsv'
    drop_grip(w.wheel_grip_bar, w.stack, QPoint(w.stack.width()-2, w.stack.height()//2))
    assert side.widget_for(pid) is w.wheel_panels['hsv']
    w.toggle_picker_mode()
    settle()
    assert w.pane_lab.isVisible() and bar.current_key() == 'oklab'
    editor.changed()
    drop_grip(side.frame_for(pid).title_bar, bar, bar.tabRect(1).center())
    assert bar.current_key() == 'hsv' and w.wheel_panels['hsv'].isVisible(), bar.tab_keys()
    assert not w.picker_drop.owns_panel(pid) and w.stack.currentIndex() == 0
    editor.undo.click()
    settle()
    assert side.widget_for(pid) is w.wheel_panels['hsv'] and w.pane_lab.isVisible()
''')


def test_edge_wheel_can_return_when_only_remaining_tab_is_floating(tmp_path):
    _run(tmp_path, _GRIP + r'''
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'hls'])
    side = w.picker_drop.right_host
    drop_grip(w.wheel_grip_bar, w.stack, QPoint(w.stack.width()-2, w.stack.height()//2))
    assert bar.tab_keys() == ['hls']
    assert w.float_wheel_module('hls')
    settle()
    assert w.stack.isHidden() and side.widget_for('wheel.hsv').isVisible()
    assert bar.count() == 0 and bar.isVisible() and bar.height() >= 16, bar.geometry()
    drop_grip(side.frame_for('wheel.hsv').title_bar, bar, bar.rect().center())
    assert bar.tab_keys() == ['hsv'] and w.wheel_panels['hsv'].isVisible()
    assert w.wheel_panels['hls'].window() is w.floating_windows()['wheel.hls']
''')


def test_reordering_two_inactive_tabs_is_immediately_undoable(tmp_path):
    _run(tmp_path, r'''
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'vhsv', 'rgb'])
    editor.done.click()
    editor = w.open_workspace()
    settle()
    editor._settle.setInterval(60_000)
    bar = w.picker_tab_bar
    assert not editor.undo.isEnabled()
    bar.moveTab(2, 1)
    assert bar.current_key() == 'hsv' and bar.tab_keys() == ['hsv', 'rgb', 'vhsv']
    assert editor.undo.isEnabled()
    editor.undo.click()
    assert bar.current_key() == 'hsv' and bar.tab_keys() == ['hsv', 'vhsv', 'rgb']
    assert not editor.undo.isEnabled()
''')
