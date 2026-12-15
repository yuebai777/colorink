"""Face-board moves, independent of native panel placement."""
from copy import deepcopy

import pytest

from tests.test_workspace_drop import _run
from ui.panels import flip, registry


@pytest.mark.parametrize('floating', [False, True])
@pytest.mark.parametrize('pid', [flip.LAB, registry.OKLAB_FLOAT_ID, 'wheel.hsv', 'sliders.rgb'])
def test_move_last_active_member_repairs_only_its_source(pid, floating):
    source = {'name': 'Same', 'front': ['history'], 'back': [pid], 'flipped': True, 'hotkey': 'F6'}
    other = {'name': 'Same', 'front': [], 'back': ['mixer'], 'flipped': False}
    target = {'name': 'Same', 'front': ['sliders.hsv'], 'back': [], 'flipped': False, 'showButton': False}
    groups = [source, other, target]
    before = deepcopy(groups)
    moved = flip.assign(groups, 2, 'back', pid, 0, floating=floating)
    assert groups == before
    assert flip.valid_groups(moved, floating=floating)
    emptied = dict(source, back=[], flipped=False)
    filled = dict(target, back=[pid])
    if not floating and pid != 'sliders.rgb':
        assert moved == [filled, emptied, other]
    else:
        assert moved == [emptied, other, filled]
    assert flip.hidden({flip.KEY: moved}, floating=floating) == {pid, 'mixer'}


def test_revealing_the_source_peer_does_not_override_the_moved_active_picker():
    wheel = 'wheel.hsv'
    groups = [{'name': 'Same', 'front': [wheel], 'back': [flip.LAB], 'flipped': False},
              {'name': 'Same', 'front': ['history'], 'back': [], 'flipped': False}]
    moved = flip.assign(groups, 1, 'front', wheel)
    assert moved[0]['flipped'] and moved[1]['front'] == [wheel, 'history']
    assert flip.picker_target(groups, moved, {wheel, flip.LAB}, wheel, wheel) == wheel


def test_main_drag_to_inactive_blank_reorders_pinned_groups_in_one_edit(tmp_path):
    _run(tmp_path, r'''
    from tests.test_workspace_face_board import drag, member, point
    from ui.panels import flip
    ok = registry.OKLAB_FLOAT_ID
    source = dict(name='Same', front=[history], back=[ok], flipped=True, hotkey='F6')
    other = dict(name='Same', front=[], back=['mixer'], flipped=True)
    target = dict(name='Same', front=[hsv], back=[], flipped=False, showButton=False)
    before = [source, other, target]
    w.workspace_set_faces(before, enable=ok)
    editor.done.click()
    w.open_workspace()
    editor.select(3)
    settle()
    f = editor.flips
    blank, = f.board.cards[2].faces[1].blanks
    pos = point(f, blank)
    drag(f, member(f, ok), pos, result=ignore)
    assert not editor.undo.isEnabled()
    drag(f, member(f, ok), pos)
    settle()
    after = [dict(target, back=[ok]), dict(source, back=[], flipped=False), other]
    def check(expected):
        settle()
        assert w.cfg[flip.KEY] == f._groups() == expected, w.cfg[flip.KEY]
        assert config.load_hotkey_config()[flip.KEY] == expected
        assert (history in host.visible_panels()) == (expected == after)
    check(after)
    assert member(f, ok).index == 0 and member(f, ok).side == 'back'
    editor.undo.click()
    check(before)
    editor.redo.click()
    check(after)
    editor.cancel.click()
    check(before)
''')


def test_float_last_visible_member_reveals_destination_not_first_group(tmp_path):
    _run(tmp_path, r'''
    from tests.test_workspace_face_board import drag, member, point
    from ui.panels import flip
    win = w.create_floating_workspace()
    e = w.editor_for(win)
    other = dict(name='Same', front=[], back=['wheel.rgb'], flipped=False)
    source = dict(name='Same', front=[flip.LAB], back=[], flipped=False, showButton=False)
    target = dict(name='Same', front=[], back=[], flipped=False, hotkey='F7')
    before = [other, source, target]
    snap = e.session.workspace_float_snapshot()
    node = tree.Split(tree.VERTICAL, (tree.Leaf('wheel.rgb'), tree.Leaf(flip.LAB)))
    snap.update(tree=node.to_json(), groups=before)
    assert e.session.workspace_float_apply(snap)
    e.done.click()
    e = w.open_workspace(win)
    e.select(3)
    settle()
    f = e.flips
    blank, = f.board.cards[2].faces[1].blanks
    drag(f, member(f, flip.LAB), point(f, blank))
    after = [other, dict(source, front=[]), dict(target, back=[flip.LAB], flipped=True)]
    def check(expected):
        settle()
        assert w._window_faces(win) == expected, w._window_faces(win)
        assert win.panel_host.visible_panels() == (flip.LAB,)
        assert set(win.panel_ids) == {flip.LAB, 'wheel.rgb'} and not flip.groups(w.cfg)
        saved, = config.load_hotkey_config()[flip.FLOATS].values()
        assert saved['groups'] == expected
    check(after)
    # Previewing the now empty front must not flip the unrelated wheel.
    f.activate(2, 'front')
    check(after)
    e.undo.click()
    check(before)
    e.redo.click()
    check(after)
    e.cancel.click()
    check(before)
''')


def test_hover_docked_planes_and_legacy_primary_alias(tmp_path):
    _run(tmp_path, r'''
    from tests.test_workspace_face_board import bottom, drag, member
    from ui.panels import flip, rearrange
    lab, ok = registry.LAB_PANELS
    assert w.picker_drop.apply_panel_drop((lab,), rearrange.RIGHT)
    w.set_lab_visualizer_mode('oklab')
    w.workspace_set_faces([dict(name='Old', front=[flip.WHEEL], back=[lab], flipped=True)])
    w.stack.setCurrentIndex(1)
    settle()
    assert w.pane_lab.isVisible() and w.cfg['visualizerMode'] == 'oklab'
    with patch.object(QApplication, 'widgetAt', return_value=w.pane_lab):
        assert w.workspace_face_at(QPoint(1, 1)) == (None, 0)
    w.workspace_set_faces([])
    w.stack.setCurrentIndex(0)
    assert w.picker_drop.apply_panel_drop((ok,), rearrange.RIGHT)
    w.workspace_set_faces([dict(name='Same', front=[lab], back=[history], flipped=False),
                           dict(name='Same', front=[ok], back=[hsv], flipped=False)])
    settle()
    for index, pid in enumerate((lab, ok)):
        child = w.picker_drop.host_owning(pid).widget_for(pid).lab_square
        assert child.isVisible() and w.stack.currentIndex() == 0
        with patch.object(QApplication, 'widgetAt', return_value=child):
            assert w.workspace_face_at(QPoint(1, 1)) == (None, index)
    editor.select(3)
    settle()
    f = editor.flips
    dock = w.picker_drop.host_owning(ok)
    order = dock.layout_ids()
    drag(f, member(f, ok), bottom(f, member(f, lab)))
    settle()
    target, source = flip.groups(w.cfg)
    assert target['front'] == [lab, ok] and not source['front'] and source['flipped']
    assert dock.layout_ids() == order and dock.widget_for(ok).lab_square is child
    with patch.object(QApplication, 'widgetAt', return_value=child):
        assert w.workspace_face_at(QPoint(1, 1)) == (None, 0)
        assert w._run_lab_view_shortcut(QPoint(1, 1))
    settle()
    assert [g['flipped'] for g in flip.groups(w.cfg)] == [True, True]
    assert not child.isVisible() and w.stack.currentIndex() == 0
''')
