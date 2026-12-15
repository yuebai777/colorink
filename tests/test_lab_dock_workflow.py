"""Physical panel moves do not reassign a face. Use real Qt drop events."""
from tests.test_workspace_drop import _run

_GRIP = r'''
    from ui.panels import flip, rearrange
    lab, ok = registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID
    w.workspace_set_option('labVisualizerTabs', ['lab', 'oklab'])
    def grip_move(grip, target, point):
        assert grip.isVisible() and target.isVisible()
        args = move, grip.mime_data(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        for cls in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
            class GripEvent(cls):
                def source(self):
                    return grip
            event = GripEvent(QPointF(point) if cls is QDropEvent else point, *args)
            app.sendEvent(target, event)
            assert event.isAccepted(), (grip.panel_id, cls)
        settle()
        editor.changed()
        settle()
    def below(pid):
        frame = host.frame_for(pid)
        return frame.mapTo(host, QPoint(frame.width() // 2, frame.height() - 2))
    def group(name, front, back, flipped=False):
        return dict(name=name, front=front, back=back, flipped=flipped)
'''


def test_grip_under_history_keeps_both_planes_visible_and_preserves_group(tmp_path):
    _run(tmp_path, _GRIP + r'''
    w.workspace_set_faces([group('Color', ['wheel.hsv'], [ok, lab], True),
                           group('Tools', [history], ['sliders.hsl'])], focus=ok)
    settle()
    assert w.wheel_grip_bar.panel_id == ok
    grip_move(w.wheel_grip_bar, host, below(history))
    def check_pair():
        shown = list(host.visible_panels())
        assert shown.index(ok) == shown.index(history) + 1, shown
        assert host.widget_for(ok).isVisible() and host.widget_for(ok).lab_square.render_mode == 'oklab'
        assert w.pane_lab.isVisible() and w.lab_square.render_mode == 'lab'
        assert w.picker_tab_bar.tab_keys() == ['lab']
        assert w.workspace_visible(ok) and w.workspace_visible(lab)
        assert [g['back'] for g in flip.groups(w.cfg)] == [[ok, lab], ['sliders.hsl']]
    check_pair()
    editor.undo.click(); settle()
    assert ok not in host.layout_ids() and w.picker_tab_bar.current_key() == 'oklab'
    editor.redo.click(); settle(); check_pair()
    w.workspace_flip(1); settle()
    assert ok in host.visible_panels() and history not in host.visible_panels()
    w.workspace_flip(1); settle(); check_pair()
    w.workspace_flip(0); settle()
    assert ok not in host.visible_panels() and w.pane_wheel.isVisible()
    w.workspace_flip(0); settle(); check_pair()
    with patch('PyQt6.QtWidgets.QApplication.widgetAt', return_value=host.widget_for(ok).lab_square):
        assert w.workspace_face_at(QPoint(1, 1)) == (None, 0)
    grip_move(host.frame_for(ok).title_bar, w.picker_tab_bar, w.picker_tab_bar.tabRect(0).center())
    assert ok not in host.layout_ids() and w.picker_tab_bar.current_key() == 'oklab'
    assert w.lab_square.render_mode == 'oklab' and w.pane_lab.isVisible()
    assert flip.groups(w.cfg)[0]['back'] == [ok, lab]
''')


def test_independent_plane_library_move_hide_presets_and_cancel(tmp_path):
    _run(tmp_path, _GRIP + r'''
    from ui.workspace_presets import _encode, _decode
    assert w.workspace_show_lab(lab); settle()
    drag(ok, host, below(history), cancel=True)
    assert not w.picker_drop.host_owning(ok)
    drag(ok, host, below(history))
    assert host.widget_for(ok).isVisible() and w.pane_lab.isVisible()
    assert w.lab_square.render_mode == 'lab'
    drag(ok, w.stack, QPoint(w.stack.width() - 2, w.stack.height() // 2))
    edge = w.picker_drop.right_host
    assert ok not in host.layout_ids() and edge.widget_for(ok).isVisible()
    _, saved = _decode(_encode('Paired', editor.presets._current_snapshot()))
    w.workspace_customize(ok); settle()
    assert w.lab_square.render_mode == 'lab' and editor._elements._pid == ok
    spots = editor._elements._spots
    assert {k for k, spot in spots.items() if not spot.isHidden()} == {
        'showPickerSwatches', 'showColorCompare', 'showColorValueReadout', 'showLabLightnessSlider'}
    w.workspace_customize(lab); settle()
    assert editor._elements._tabs == ['lab']
    assert not editor._elements._spots['showLabCheckerboard'].isHidden()
    assert w.workspace_hide(ok); settle()
    assert not w.workspace_visible(ok) and w.pane_lab.isVisible()
    assert not w.picker_drop.host_owning(ok)
    w.workspace_apply(saved); settle()
    assert edge.widget_for(ok).isVisible() and w.picker_tab_bar.tab_keys() == ['lab'], (
        edge.visible_panels(), w.picker_tab_bar.tab_keys(), saved['workspaceView'], w.stack.currentIndex())
    editor.cancel.click(); settle()
    assert not w.picker_drop.host_owning(ok) and w.pane_wheel.isVisible()
''')


def test_two_planes_can_both_leave_primary_without_an_extra_copy(tmp_path):
    _run(tmp_path, _GRIP + r'''
    w.workspace_set_faces([group('Pair', ['wheel.hsv'], [ok, lab], True)], focus=lab)
    settle()
    grip_move(w.wheel_grip_bar, host, below(history))
    assert w.wheel_grip_bar.panel_id == ok
    grip_move(w.wheel_grip_bar, host, below(lab))
    assert not w.stack.isVisible() and {ok, lab}.issubset(host.visible_panels())
    assert host.widget_for(lab).lab_square.render_mode == 'lab'
    assert host.widget_for(ok).lab_square.render_mode == 'oklab'
    w.workspace_flip(0);settle()
    assert w.pane_wheel.isVisible() and not set(host.visible_panels()).intersection((lab,ok))
    w.workspace_flip(0);settle()
    assert not w.stack.isVisible() and {ok,lab}.issubset(host.visible_panels())
    assert w.workspace_hide(lab);settle()
    assert w.workspace_visible(ok) and not w.workspace_visible(lab)
    assert host.widget_for(ok).isVisible() and not w.pane_lab.isVisible()
''')


def test_docked_lab_edge_tab_return_and_undo_claim(tmp_path):
    _run(tmp_path, _GRIP + r'''
    w.workspace_set_faces([group('Color', ['wheel.hsv'], [lab,ok], True)],focus=lab)
    settle()
    grip_move(w.wheel_grip_bar, w.stack, QPoint(1, w.stack.height() // 2))
    assert w.picker_drop.left_host.widget_for(lab).isVisible()
    assert w.pane_lab.isVisible() and w.lab_square.render_mode == 'oklab'
    assert w.picker_tab_bar.tab_keys() == ['oklab']
    assert w.workspace_hide(lab); settle()
    assert not w.workspace_visible(lab)
    a = w.create_floating_workspace()
    assert w.editor_for(a) is not None
    assert not w._can_add_to_float(a, lab), 'reserved until the edit closes'
    editor.undo.click(); settle()
    assert w.picker_drop.left_host.widget_for(lab).isVisible()
    editor.cancel.click(); settle()
    assert not w.picker_drop.host_owning(lab)
    assert w._can_add_to_float(a, lab)
''')


def test_after_docking_only_board_drop_transfers_the_plane_between_groups(tmp_path):
    _run(tmp_path, _GRIP + r'''
    from tests.test_workspace_face_board import drag as move_member, member, point
    w.workspace_set_faces([group('Picker', ['wheel.hsv'], [ok,lab], True),
                           group('Other', [history], ['sliders.hsl'])], focus=ok)
    editor.select(3); settle()
    grip_move(w.wheel_grip_bar, host, below(history))
    board = editor.flips
    def check_owner(index):
        groups = flip.groups(w.cfg)
        assert [(i,side) for i,g in enumerate(groups) for side in flip.SIDES if ok in g[side]] == [(index,'back')]
        assert member(board,ok).index == index and ok in host.layout_ids()
        assert w.picker_drop.host_owning(ok) is host
        assert config.load_hotkey_config()[flip.KEY] == groups
    check_owner(0)
    move_member(board, member(board, ok), point(board,member(board,'sliders.hsl')))
    settle(); check_owner(1)
    assert ok not in host.visible_panels() and w.pane_lab.isVisible()
    editor.undo.click(); settle(); check_owner(0)
    assert ok in host.visible_panels()
    editor.redo.click(); settle(); check_owner(1)
    assert ok not in host.visible_panels()
    buttons = w.title_bar.face_buttons.buttons
    buttons[1].click(); settle()
    assert ok in host.visible_panels() and history not in host.visible_panels() and w.pane_lab.isVisible()
    buttons[0].click(); settle()
    assert ok in host.visible_panels() and w.pane_wheel.isVisible() and not w.pane_lab.isVisible()
    buttons[1].click(); settle()
    assert ok not in host.visible_panels() and history in host.visible_panels()
    assert w.pane_wheel.isVisible()
''')


def test_saved_group_dock_reopens_and_retains_its_only_physical_slot(tmp_path):
    from tests.test_workspace_drop import _CLEANUP

    _run(tmp_path, _GRIP + r'''
    w.workspace_set_faces([group('Picker', ['wheel.hsv'], [lab], True),
                           group('Other', [history], [ok], False)], focus=lab)
    settle()
    drag(ok, host, below(history))
    assert host.widget_for(ok).isVisible() and w.pane_lab.isVisible()
    editor.done.click(); settle()
''' + _CLEANUP + r'''
    w = MainWindow()
    w.show(); settle()
    host = w.panel_host
    assert w.pane_lab.isVisible() and w.lab_square.render_mode == 'lab'
    assert host.widget_for(ok).isVisible() and history not in host.visible_panels()
    assert not w.float_lab_view(pid=ok) and ok not in w.floating_windows()
    w.workspace_flip(0); settle()
    assert w.pane_wheel.isVisible() and host.widget_for(ok).isVisible()
    w.workspace_flip(1); settle()
    assert ok not in host.visible_panels() and history in host.visible_panels()
''')


def test_legacy_shared_lab_face_includes_docked_sibling_until_board_edit(tmp_path):
    _run(tmp_path, _GRIP + r'''
    w.workspace_set_faces([group('Picker', [flip.WHEEL], [lab], True)], focus=ok)
    settle()
    grip_move(w.wheel_grip_bar, host, below(history))
    assert ok in host.visible_panels() and w.pane_lab.isVisible()
    editor.select(3); settle()
    assert set(editor.flips._groups()[0]['back']) == {ok, lab}, editor.flips._groups()
    with patch('PyQt6.QtWidgets.QApplication.widgetAt', return_value=host.widget_for(ok).lab_square):
        assert w.workspace_face_at(QPoint(1, 1)) == (None, 0)
    w.workspace_flip(0); settle()
    assert ok not in host.visible_panels() and w.pane_wheel.isVisible()
    w.workspace_flip(0); settle()
    assert ok in host.visible_panels() and w.pane_lab.isVisible()
    assert flip.groups(w.cfg)[0]['front'] == [flip.WHEEL]
''')


def test_drag_inactive_lab_tab_and_wheel_from_face_board_directly_under_history(tmp_path):
    _run(tmp_path, _GRIP + r'''
    from tests.test_workspace_face_board import member
    # Switching faces can reveal the same LAB mode before its deferred render.
    w._project_color(w.color_state.set_from('rgb', (185, 170, 126)), source='picker')
    w.workspace_set_faces([group('Picker', ['wheel.hsv'], [ok,lab], True),
                           group('Other', [history], ['sliders.hsl'])], focus=lab)
    editor.select(3); settle()
    assert abs(w.lab_square.L - w.color_state.current.to('lab')[0]) < 0.001, w.lab_square.L
    board = editor.flips.board
    before = w._workspace_state()
    def from_board(pid, cancel=False):
        button = member(editor.flips, pid)
        def execute(drag, action):
            assert drag.source() is button and is_panel_drag_active()
            assert bytes(drag.mimeData().data(PANEL_MIME)).decode() == pid
            position = below(history)
            args = move, drag.mimeData(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
            for cls in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
                class BoardEvent(cls):
                    def source(self):
                        return button
                event = BoardEvent(QPointF(position) if cls is QDropEvent else position, *args)
                app.sendEvent(host, event)
                assert event.isAccepted(), cls
                assert w._workspace_state() == before
            return ignore if cancel else move
        with patch.object(QDrag, 'exec', execute):
            board.drag(button, button.rect().center())
        settle()
        assert not is_panel_drag_active() and host.drop_hint_rect() is None
    assert w.wheel_grip_bar.panel_id == lab
    from_board(ok, cancel=True)
    assert w._workspace_state() == before
    from_board(ok)
    assert host.widget_for(ok).isVisible() and w.pane_lab.isVisible()
    assert list(host.visible_panels()).index(ok) == list(host.visible_panels()).index(history) + 1
    assert flip.groups(w.cfg)[0]['back'] == [ok, lab]
    assert w.picker_tab_bar.tab_keys() == ['lab']
    editor.undo.click(); settle()
    assert w._workspace_state() == before
    # Pinning the colour group on the board must not pull the wheel back
    # above History when the drop reveals its face.
    from_board('wheel.hsv')
    shown = list(host.visible_panels())
    assert shown.index('wheel.hsv') == shown.index(history) + 1, shown
    assert flip.groups(w.cfg)[0]['front'] == ['wheel.hsv']
    w.workspace_flip(0); settle()
    assert w.pane_lab.isVisible() and 'wheel.hsv' not in host.visible_panels()
    w.workspace_flip(0); settle()
    assert list(host.visible_panels()) == shown
''')
