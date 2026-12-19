"""The two editors must address the same concrete picker, not just draw its name."""
from tests.test_workspace_drop import _run


def test_face_preview_returns_to_the_selected_wheel_after_oklab(tmp_path):
    _run(tmp_path, r'''
    bar = w.picker_tab_bar
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'rgb'])
    w.workspace_set_faces([dict(name='Picker', front=['wheel.hsv', 'wheel.rgb'],
                                back=['oklab.visualizer'], flipped=False)])
    editor.select(3)
    settle()
    bar.setCurrentIndex(bar.tab_keys().index('rgb'))
    settle()
    assert bar.current_key() == 'rgb'
    editor.flips.activate(0, 'back')
    settle()
    assert bar.current_key() == 'oklab' and w.pane_lab.isVisible()
    editor.flips.activate(0, 'front')
    settle()
    assert bar.current_key() == w._current_module == 'rgb'
    assert w.wheel_panels['rgb'].isVisible()
    bar.setCurrentIndex(bar.tab_keys().index('hsv'))
    w.toggle_picker_mode()
    w.toggle_picker_mode()
    settle()
    assert bar.current_key() == 'hsv' and w.wheel_panels['hsv'].isVisible()
''')


def test_two_wheel_stacks_remember_independent_selections(tmp_path):
    _run(tmp_path, r'''
    bar = w.picker_tab_bar
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'rgb', 'hls', 'vhsv'])
    w.workspace_set_faces([dict(name='Wheels', front=['wheel.hsv', 'wheel.rgb'],
                                back=['wheel.hls', 'wheel.vhsv'], flipped=False)])
    settle()
    for key in ('rgb', 'vhsv'):
        bar.setCurrentIndex(bar.tab_keys().index(key))
        settle()
        assert bar.current_key() == key
        w.workspace_flip(0)
        settle()
    assert bar.current_key() == 'rgb'
    w.workspace_flip(0)
    settle()
    assert bar.current_key() == 'vhsv'
''')


def test_legacy_board_expands_only_owned_pickers_without_mutating_layout(tmp_path):
    _run(tmp_path, r'''
    from copy import deepcopy
    from ui.panels import flip
    from ui.window.placements import workspace_layout
    tile_wheel('wheel.rgb')
    w.set_lab_visualizer_mode('oklab')
    w.workspace_set_faces([dict(name='Colors', front=['picker'], back=['lab.visualizer'],
                                flipped=False, hotkey='F4')])
    saved = deepcopy(flip.groups(w.cfg))
    editor.select(3)
    settle()
    front, back = ['wheel.hsv', 'wheel.rgb'], ['oklab.visualizer']
    assert editor.flips._groups() == [dict(saved[0], front=front, back=back)]
    assert flip.groups(w.cfg) == saved
    editor.flips.put(0, 'back', 'wheel.vhsv')
    assert flip.groups(w.cfg) == [dict(saved[0], front=front, back=back + ['wheel.vhsv'])]
    assert w.workspace_visible('wheel.vhsv')
    assert 'wheel.hls' not in workspace_layout(w).owned
    assert 'vhsv' not in w.picker_tab_bar.tab_keys()
    editor.undo.click()
    assert flip.groups(w.cfg) == saved
''')


def test_specific_wheels_flip_restore_and_hide_independently(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip, layout_codec
    w.workspace_set_option('wheelModuleTabs', ['hsv'])
    w.workspace_set_faces([dict(name='Wheels', front=['wheel.hsv'], back=['wheel.rgb'], flipped=False)],
                          enable='wheel.rgb')
    settle()
    def check(active, inactive):
        settle()
        assert w._current_module == active and w.stack.currentIndex() == 0
        assert w.wheel_panels[active].isVisible() and not w.wheel_panels[inactive].isVisible()
        assert w.picker_tab_bar.tab_keys() == [active], w.picker_tab_bar.tab_keys()
        assert all(w.workspace_visible('wheel.' + key) for key in (active, inactive))
        assert flip.picker_pair(w.cfg) is None
    check('hsv', 'rgb')
    w.workspace_flip(0)
    check('rgb', 'hsv')
    snapshot = layout_codec.capture(w.cfg)
    assert layout_codec.valid_snapshot(snapshot)
    editor.undo.click()
    check('hsv', 'rgb')
    editor.redo.click()
    check('rgb', 'hsv')
    assert w.workspace_hide('wheel.rgb')
    settle()
    assert w.wheel_panels['hsv'].isVisible() and not w.workspace_visible('wheel.rgb')
    assert not flip.groups(w.cfg)[0]['back']
    w.workspace_apply(snapshot)
    check('rgb', 'hsv')
''')


def test_lab_cards_and_faces_render_the_requested_plane(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    lab, ok = registry.LAB_PANELS
    cards = editor.library._cards
    def check(pid):
        settle()
        mode = registry.lab_panel_mode(pid)
        assert w.stack.currentIndex() == 1 and w.pane_lab.isVisible()
        assert w.cfg['visualizerMode'] == w.lab_square.render_mode == w.picker_tab_bar.current_key() == mode
        assert w.wheel_grip_bar.panel_id == pid
        assert cards[pid].isChecked()
    # Fresh installs expose a single OKLab page; enabling LAB adds a sibling.
    assert not cards[lab].isChecked() and cards[ok].isChecked()
    cards[lab].click()
    check(lab)
    assert cards[ok].isChecked() and w.picker_tab_bar.tab_keys() == ['lab', 'oklab']
    editor.undo.click()
    settle()
    assert w.stack.currentIndex() == 0 and cards[ok].isChecked() and not cards[lab].isChecked()
    editor.redo.click()
    check(lab)
    # Hiding one of two tabs keeps the other and leaves the LAB view enabled.
    cards[lab].click()
    check(ok)
    assert not cards[lab].isChecked() and w.cfg['showLabVisualizer']
    assert w.picker_tab_bar.tab_keys() == ['oklab']
    editor.undo.click()
    check(lab)
    # Assigning a disabled LAB mode to a face enables its tab in the same edit.
    w.workspace_set_faces([dict(name='Planes', front=[ok], back=[lab], flipped=False)], enable=lab)
    assert cards[lab].isChecked() and cards[ok].isChecked()
    assert w.picker_tab_bar.tab_keys() == ['oklab']
    assert flip.picker_pair(w.cfg) is None
    w.workspace_flip(0)
    check(lab)
    assert w.picker_tab_bar.tab_keys() == ['lab']
    cards[lab].click()
    check(ok)
    assert not cards[lab].isChecked() and w.cfg['showLabVisualizer']
    editor.undo.click()
    check(lab)
''')


def test_wheel_to_oklab_flip_roundtrip_including_startup(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    ok = registry.OKLAB_FLOAT_ID
    w.workspace_set_faces([dict(name='Mixed', front=['wheel.hsv'], back=[ok], flipped=False)], enable=ok)
    assert flip.picker_pair(w.cfg) == 0
    w.toggle_picker_mode()
    settle()
    assert w.stack.currentIndex() == 1 and w.lab_square.render_mode == 'oklab'
    editor.done.click()
    w.hide()
    restored = MainWindow()
    restored.show()
    settle()
    assert restored.pane_lab.isVisible() and restored.lab_square.render_mode == 'oklab'
    restored.toggle_picker_mode()
    settle()
    assert restored.wheel_panels['hsv'].isVisible() and restored._current_module == 'hsv'
    app.removeEventFilter(restored)
    for timer in restored.findChildren(QTimer):
        timer.stop()
    restored.hide()
    restored.deleteLater()
''')


def test_legacy_pair_follows_oklab_and_survives_other_group_flips(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    w.set_lab_visualizer_mode('oklab')
    pair = dict(name='Picker', front=['picker'], back=['lab.visualizer'], flipped=False)
    tools = dict(name='Tools', front=['history'], back=['mixer'], flipped=False)
    w.workspace_set_faces([pair, tools])
    w.toggle_picker_mode()
    settle()
    assert w.pane_lab.isVisible() and w.lab_square.render_mode == 'oklab'
    assert w.workspace_visible(registry.OKLAB_FLOAT_ID) and not w.workspace_visible(registry.LAB_FLOAT_ID)
    w.workspace_flip(1)
    assert w.pane_lab.isVisible() and w.lab_square.render_mode == 'oklab'
    assert flip.groups(w.cfg)[0] == dict(pair, flipped=True)
    w.toggle_picker_mode()
    assert w.stack.currentIndex() == 0 and w.cfg['visualizerMode'] == 'oklab'
''')


def test_hiding_an_inactive_plane_never_steals_focus_from_a_wheel(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    lab, ok = registry.LAB_PANELS
    w.workspace_set_option('labVisualizerTabs', ['lab', 'oklab'])
    w.workspace_set_option('visualizerMode', 'lab')
    w.workspace_set_faces([dict(name='Both', front=['wheel.hsv'], back=[lab, ok], flipped=False)])
    assert w.stack.currentIndex() == 0
    editor.library._cards[ok].click()
    settle()
    assert flip.groups(w.cfg)[0]['back'] == [lab]
    assert w.stack.currentIndex() == 0 and w.wheel_panels['hsv'].isVisible()
    assert w.workspace_visible(lab) and not w.workspace_visible(ok)
    w.toggle_picker_mode()
    assert w.stack.currentIndex() == 1 and w.lab_square.render_mode == 'lab'
''')


def test_real_main_drop_selects_each_plane_even_when_both_are_in_a_float(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import layout_codec
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    for pid in registry.LAB_PANELS:
        local.library._cards[pid].click()
    settle()
    local.done.click()
    assert set(win.panel_ids) == registry.LAB_PANELS.keys()
    w.workspace_set_option('showLabVisualizer', False)
    settle()
    for pid in reversed(registry.LAB_PANELS):
        drag(pid, w.stack, w.stack.rect().center())
        settle()
        assert w.pane_lab.isVisible() and w.lab_square.render_mode == registry.lab_panel_mode(pid)
        for p, mode in registry.LAB_PANELS.items():
            assert win.panel(p).lab_square.render_mode == mode
        assert layout_codec.valid_snapshot(layout_codec.capture(w.cfg))
''')


def test_mode_button_follows_active_pair_instead_of_flipping_the_first_group(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    w.workspace_set_faces([
        dict(name='First', front=['wheel.hsv'], back=[registry.LAB_FLOAT_ID], flipped=False),
        dict(name='Second', front=['wheel.rgb'], back=[registry.OKLAB_FLOAT_ID], flipped=False),
    ])
    bar = w.picker_tab_bar
    bar.setCurrentIndex(bar.tab_keys().index('rgb'))
    w.toggle_picker_mode()
    settle()
    assert [g['flipped'] for g in flip.groups(w.cfg)] == [False, True]
    assert w.pane_lab.isVisible() and w.lab_square.render_mode == 'oklab'
    w.toggle_picker_mode()
    settle()
    assert not any(g['flipped'] for g in flip.groups(w.cfg))
    assert w.wheel_panels['rgb'].isVisible()
''')


def test_local_properties_edit_the_selected_face_without_flipping(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    for first, second in (
        ('wheel.hsv', 'wheel.rgb'),
        (registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID),
    ):
        w.workspace_set_faces([dict(name='Pair', front=[first], back=[second], flipped=False)], enable=first)
        editor.library._cards[first].edit.click()
        settle()
        page = editor._elements
        assert not page._spots['showLabToggleButton'].isVisible()
        before = len(editor._history)
        page._choices['previewBoxPosition']['bottom-left'].click()
        settle()
        assert not flip.groups(w.cfg)[0]['flipped']
        assert w.cfg['pickerOptions'][first]['previewBoxPosition'] == 'bottom-left'
        assert second not in w.cfg['pickerOptions']
        assert len(editor._history) == before + 1
        editor.undo.click()
        settle()
        assert not flip.groups(w.cfg)[0]['flipped']
''')
