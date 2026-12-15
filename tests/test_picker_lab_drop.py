"""LAB tab and center drops select modes; edges and column slots are physical docks."""

from tests.test_workspace_drop import _run


def test_lab_cards_switch_the_same_canvas_from_stack_and_tab_bar(tmp_path):
    _run(tmp_path, r'''
    canvas = w.lab_square
    for pid, target in ((registry.OKLAB_FLOAT_ID, w.stack), (registry.LAB_FLOAT_ID, w.picker_tab_bar)):
        # OKLab is the default tab. Revealing it changes the view only,
        # whereas adding LAB actually changes the workspace.
        drag(pid, target, target.rect().center(), view_only=pid == registry.OKLAB_FLOAT_ID)
        assert w.pane_lab.isVisible() and w.lab_square is canvas
        assert canvas.render_mode == w.picker_tab_bar.current_key() == registry.lab_panel_mode(pid)
        assert not w.picker_drop.host_owning(pid)
''')


def test_library_lab_center_drop_waits_for_drag_to_return(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import rearrange
    from ui.panels.drag import active_library_drag

    ctrl = w.picker_drop
    bar = w.picker_tab_bar
    w.workspace_set_option('showLabVisualizer', False)
    settle()
    before = tuple(h.layout_ids() for h in ctrl.all_docked_hosts())
    for pid, target, point in (
        (registry.OKLAB_FLOAT_ID, w.stack, w.stack.rect().center()),
        (registry.LAB_FLOAT_ID, bar, bar.tabRect(0).center()),
    ):
        def execute(d, action):
            pending = active_library_drag()
            assert pending.panel_id == pid
            args = move, d.mimeData(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
            for cls in (QDragEnterEvent, QDragMoveEvent):
                event = cls(point, *args)
                app.sendEvent(target, event)
                assert event.isAccepted(), (pid, cls)
                assert pending.picker_zone is None
            event = QDropEvent(QPointF(point), *args)
            app.sendEvent(target, event)
            assert event.isAccepted() and pending.picker_zone == rearrange.CENTER
            assert pending.host_drop is None
            settle()
            defer.assert_not_called()
            show.assert_not_called()
            return move

        with patch.object(QDrag, 'exec', execute), patch.object(ctrl, 'defer_panel_drop') as defer, \
             patch.object(w, 'workspace_show_lab', create=True, return_value=True) as show:
            assert w._drag_from_library(pid, QPoint())
            show.assert_called_once_with(pid)
        assert tuple(h.layout_ids() for h in ctrl.all_docked_hosts()) == before
''')


def test_lab_grips_require_a_valid_source_and_library_targets_are_window_scoped(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtCore import QMimeData
    from ui.panels import rearrange
    from ui.panels.drag import LibraryDrag, library_drag

    ctrl = w.picker_drop
    hosts = ctrl.all_docked_hosts()
    point = w.stack.mapToGlobal(w.stack.rect().center())
    for pid in registry.LAB_PANELS:
        assert ctrl.drop_target_at(point, (pid,)) is None
        with library_drag(pid, (ctrl.left_host,)):
            assert ctrl.drop_target_at(point, (pid,)) is None
        with library_drag(hsv, hosts):
            assert ctrl.drop_target_at(point, (pid,)) is None
        with library_drag(pid, (ctrl.left_host,)):
            mime = QMimeData()
            mime.setData(PANEL_MIME, pid.encode())
            for h in (host, ctrl.right_host):
                event = QDragEnterEvent(h.rect().center(), move, mime, Qt.MouseButton.LeftButton,
                                        Qt.KeyboardModifier.NoModifier)
                h.dragEnterEvent(event)
                assert not event.isAccepted()
        with patch.object(w, 'workspace_show_lab', create=True, return_value=False) as show:
            foreign = (ctrl.left_host,)
            assert not ctrl.apply_library_drop(LibraryDrag(pid, foreign, host_drop=(host, hsv, rearrange.TOP)))
            assert not ctrl.apply_library_drop(LibraryDrag(pid, foreign, picker_zone=rearrange.LEFT))
            assert not ctrl.apply_panel_drop((pid,), rearrange.CENTER)
            show.assert_not_called()
            assert not ctrl.apply_library_drop(LibraryDrag(pid, hosts, picker_zone=rearrange.CENTER))
            show.assert_called_once_with(pid)
''')


def test_floating_lab_return_never_detaches_a_group_or_another_mode(tmp_path):
    _run(tmp_path, r'''
    from unittest.mock import Mock

    ctrl = w.picker_drop
    pos = w.stack.mapToGlobal(w.stack.rect().center())
    source = Mock()
    with patch.object(ctrl, '_detach_floating_source') as detach, \
         patch.object(w, '_close_lab_float', return_value=True) as close, \
         patch.object(w, 'workspace_show_lab', create=True, return_value=True) as show, \
         patch('ui.window.picker_drop.capture_window_snapshot', return_value=None), \
         patch.object(ctrl, '_finalize_arrangement'), patch.object(ctrl, '_schedule_landing'):
        for pid in registry.LAB_PANELS:
            source.panel_ids = (hsv, pid)
            assert ctrl.drop_target_at(pos, source.panel_ids, from_floating=True) is None
            assert not ctrl.apply_floating_drop(source, pos)
            assert not ctrl.apply_floating_drop_to_edge_host(source, ctrl.left_host, QPoint(), pos)
            source.panel_ids = (pid,)
            with patch.object(w, 'floating_windows', return_value={pid: source}):
                assert ctrl.apply_floating_drop(source, pos)
            close.assert_called_once_with(pid)
            show.assert_called_once_with(pid)
            close.reset_mock()
            show.reset_mock()
        detach.assert_not_called()
''')
