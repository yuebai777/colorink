"""A shared LAB view and a physical LAB panel have different ownership rules."""
from types import SimpleNamespace

import pytest

from ui.panels.placement import LibraryState, WorkspaceLayout

LAB, OKLAB = 'lab.visualizer', 'oklab.visualizer'


def test_column_and_edge_planes_remain_added_with_the_shared_canvas_off():
    layout = WorkspaceLayout.resolve(
        {'showLabVisualizer': False, 'showColorWheel': False}, active='rgb', tabs=('rgb', 'hsv'),
        column=('wheel.rgb', LAB), edges=iter(('history', OKLAB)),
    )
    assert layout.main.issuperset({LAB, OKLAB, 'wheel.rgb'})
    assert isinstance(layout.docked_planes, frozenset)
    assert layout.docked_planes == {LAB, OKLAB}
    assert layout.tabs == ('hsv',) and layout.primary is None
    assert layout.accepts_main_drop((LAB, 'history', OKLAB))
    for pid in (LAB, OKLAB):
        assert LibraryState(layout).workspace_visible(pid)
        assert not LibraryState(layout).module_locked(pid)
        assert LibraryState(layout, object()).module_locked(pid)


@pytest.mark.parametrize('pid, mode', [(LAB, 'lab'), (OKLAB, 'oklab')])
def test_shared_canvas_can_coexist_with_a_float_but_not_impersonate_it(pid, mode):
    window = object()
    layout = WorkspaceLayout.resolve(
        {'visualizerMode': mode}, active='hsv', tabs=('hsv',), floating={pid: window}, local=(pid,),
    )
    assert pid in layout.main and not layout.docked_planes
    assert layout.can_place(pid, None) and layout.can_place(pid, window)
    assert not layout.can_place(pid, object())
    assert not layout.accepts_main_drop((pid,))
    assert not layout.accepts_main_drop(('wheel.hsv', pid))


def test_plane_reservations_protect_physical_moves_not_main_view_switches():
    window = object()
    layout = WorkspaceLayout.resolve({}, active='hsv', tabs=('hsv',),
                                     reserved={LAB: window}, main_claims=(OKLAB,))
    assert layout.can_place(LAB, None) and layout.can_place(LAB, window)
    assert not layout.can_place(LAB, object())
    assert not layout.can_place(OKLAB, window)
    assert layout.accepts_main_drop((OKLAB,))
    for ids in ((), (LAB,), (OKLAB, LAB), (OKLAB, OKLAB), (OKLAB, 'picker'), (OKLAB, 'unknown')):
        assert not layout.accepts_main_drop(ids)


@pytest.mark.parametrize('from_column', [False, True])
def test_main_grip_can_leave_the_picker_but_not_a_float_or_its_undo_slot(from_column):
    from ui.window.placements import can_accept_grip

    owner = SimpleNamespace(cfg={'visualizerMode': 'oklab'}, stack=SimpleNamespace(currentIndex=lambda: 1))
    assert can_accept_grip(owner, OKLAB, from_column=from_column)
    assert not can_accept_grip(owner, LAB, from_column=from_column)
    window = object()
    owner.floating_windows = lambda: {OKLAB: window}
    owner._float_editors = {window: SimpleNamespace(session=SimpleNamespace(claimed={LAB}))}
    for pid, mode in ((LAB, 'lab'), (OKLAB, 'oklab')):
        owner.cfg['visualizerMode'] = mode
        assert not can_accept_grip(owner, pid, from_column=from_column)


def test_native_payload_requires_a_visible_matching_plane_or_an_existing_dock():
    from ui.window.placements import can_accept_grip

    owner = SimpleNamespace(cfg={'visualizerMode': 'lab'})
    assert not can_accept_grip(owner, LAB)
    owner.stack = SimpleNamespace(currentIndex=lambda: 0)
    assert not can_accept_grip(owner, LAB)
    owner.stack.currentIndex = lambda: 1
    owner.cfg['workspaceFlips'] = [{'name': 'A', 'front': [OKLAB], 'back': [LAB], 'flipped': False}]
    assert not can_accept_grip(owner, LAB)  # selected but masked
    assert not can_accept_grip(owner, OKLAB)  # assigned but not the current mode
    owner.cfg.clear()
    owner.pane_lab = SimpleNamespace(isVisible=lambda: False)
    assert not can_accept_grip(owner, LAB)
    owner.cfg['showLabVisualizer'] = False
    owner.pane_lab.isVisible = lambda: True
    assert not can_accept_grip(owner, LAB)
    owner.panel_host = SimpleNamespace(layout_ids=lambda: (LAB,))
    assert can_accept_grip(owner, LAB, from_column=True)
    assert not can_accept_grip(owner, OKLAB, from_column=True)
    owner.picker_drop = SimpleNamespace(edge_hosts=lambda: (SimpleNamespace(layout_ids=lambda: (OKLAB,)),))
    assert can_accept_grip(owner, OKLAB)


def test_only_the_local_library_can_introduce_an_unmounted_plane():
    from ui.panels.drag import library_drag
    from ui.window.placements import can_accept_grip

    host = SimpleNamespace(layout_ids=tuple, clear_drop_hint=lambda: None)
    owner = SimpleNamespace(panel_host=host, cfg={'showLabVisualizer': False})
    with library_drag(OKLAB, (host,)):
        assert can_accept_grip(owner, OKLAB)
        assert can_accept_grip(owner, OKLAB, from_column=True)
        assert not can_accept_grip(owner, LAB)
        owner.floating_windows = lambda: {OKLAB: object()}
        assert not can_accept_grip(owner, OKLAB)
    host.layout_ids = lambda: (LAB,)
    with library_drag(LAB, (SimpleNamespace(clear_drop_hint=lambda: None),)):
        assert not can_accept_grip(owner, LAB)


def test_column_reconciliation_repairs_stale_lab_dock_without_stealing_live_float():
    from ui.panels import store, tree
    from ui.window.panels_mixin import column_plan

    cfg = {store.FLOATING_KEY: {OKLAB: [2, 3, 300, 300]}}
    original = tree.Tabs((OKLAB, 'history', LAB))
    store.save_into(cfg, original, 'stack')
    owner = SimpleNamespace(cfg=cfg, arrangement_seed=lambda: 'stack', panel_widget=lambda pid: object())
    saved, resolved = column_plan(owner, ['History'], {'History': True})
    assert saved == original
    assert resolved.panels() == ('history', LAB)
    cfg[store.FLOATING_KEY][OKLAB] = [2, 3, 0, 0]
    assert column_plan(owner, ['History'], {'History': True}) == (original, original)


def test_docked_current_mode_uses_the_undocked_plane_as_the_shared_slot():
    layout = WorkspaceLayout.resolve(
        {'showLabVisualizer': True, 'visualizerMode': 'lab'},
        active='hsv', tabs=('hsv',), column=(LAB,),
    )
    assert layout.docked_planes == {LAB}
    assert OKLAB in layout.main and LAB in layout.main
