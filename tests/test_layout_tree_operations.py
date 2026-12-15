"""Layout operations without a host, a widget or a running application."""

import pytest

from ui.panels import rearrange as ops
from ui.panels.tree import HORIZONTAL, VERTICAL, Leaf, Split, Tabs, from_json


def test_build_and_drop_into_empty_tree():
    empty = Split(VERTICAL, ())
    assert ops.node_for_panels(()) is None
    assert ops.node_for_panels(['x', 'x']) == Leaf('x')
    assert ops.node_for_panels(iter('xxy'), vertical=False) == Split(
        HORIZONTAL, (Leaf('x'), Leaf('y')))
    assert ops.remove_panels(empty, ()) is None
    assert ops.remove_panels(None, ['a']) is None
    assert ops.insert_subtree(None, empty) is None
    assert ops.drop_panels(None, ()) is None
    assert ops.drop_panels(empty, ['x', 'x'], as_tabs=True) == Leaf('x')


def test_batch_pruning_keeps_original_child_weights_and_selected_page():
    tabs = Tabs(pages=(('a',), ('b', 'c'), ('d',), ('e',)), current=2)
    original = Split(HORIZONTAL, (Leaf('x'), Leaf('y'), tabs),
                     (.2, .3, .5), False, 7, (1, 2, 3, 4))
    result = ops.remove_panels(original, iter(['y', 'a', 'c', 'y']))
    assert result.children == (Leaf('x'), Tabs(('b', 'd', 'e'), current=1))
    assert result.sizes == pytest.approx((2 / 7, 5 / 7))
    assert result.orientation == HORIZONTAL and not result.resizable
    assert result.spacing == 7 and result.margins == original.margins
    assert original.children[-1] is tabs and tabs.current == 2
    assert ops.remove_panels(result, result.panels()) is None


def test_pruning_selects_next_survivor_then_previous_and_collapses_one_page():
    tabs = Tabs(pages=(('a', 'b'), ('c',), ('d',), ('e',)), current=2)
    assert ops.remove_panels(tabs, ['c', 'd']).current == 1
    assert ops.remove_panels(tabs, ['d', 'e']).current == 1
    assert ops.remove_panels(tabs, ['c', 'd', 'e']) == Split(
        VERTICAL, (Leaf('a'), Leaf('b')), resizable=False)


@pytest.mark.parametrize('legacy', [False, True])
def test_saved_and_live_pruning_agree_about_indices(legacy):
    pages = ['unknown', 'history', 'mixer', 'sliders.rgb']
    raw = {'kind': 'tabs', 'current': 2}
    if legacy:
        raw['items'] = pages
    else:
        raw['pages'] = [[pid] for pid in pages]
    result = from_json({'kind': 'split', 'orientation': HORIZONTAL,
                        'children': [Leaf('picker').to_json(), Leaf('gone').to_json(), raw],
                        'sizes': [2, 3, 5]})
    assert result.sizes == pytest.approx((2 / 7, 5 / 7))
    assert result.children[-1] == Tabs(tuple(pages[1:]), current=1)


@pytest.mark.parametrize('sizes', [(1, 2), (0, 1, 0), (-1, 2, 3), (float('nan'), 1, 2)])
def test_invalid_weights_do_not_migrate_to_other_children(sizes):
    original = Split(HORIZONTAL, (Leaf('history'), Leaf('gone'), Leaf('mixer')), sizes)
    assert from_json(original.to_json()).sizes == ()
    assert ops.remove_panel(original, 'gone').sizes == ()


def test_subtree_overlap_keeps_existing_placement_and_incoming_proportions():
    existing = Tabs(('a', 'b'), current=0)
    incoming = Split(HORIZONTAL, (Leaf('c'), Leaf('b'), Leaf('d'), Leaf('c')),
                     (.1, .2, .3, .4))
    result = ops.insert_subtree(existing, incoming, prepend=False)
    assert result.children[0] == existing
    assert result.panels() == ('a', 'b', 'c', 'd')
    assert result.children[1].sizes == pytest.approx((.25, .75))
    assert ops.insert_subtree(existing, Leaf('b'), as_tabs=True) == existing
    assert ops.insert_subtree(existing, None) == existing


def test_inserting_as_tabs_keeps_existing_pages_and_selects_last_new_panel():
    existing = Tabs(pages=(('a', 'b'), ('c',)), current=0)
    incoming = Tabs(('b', 'd', 'e', 'd'))
    result = ops.insert_subtree(existing, incoming, as_tabs=True)
    assert result.pages == (('a', 'b'), ('c',), ('d',), ('e',))
    assert result.current == 3 and result.items == result.panels()
    column = Split(VERTICAL, (Leaf('a'), Leaf('b')))
    assert ops.insert_subtree(column, Leaf('c'), as_tabs=True) == Tabs(
        pages=(('a', 'b'), ('c',)), current=1)


def test_drop_group_uses_picker_order_and_preserves_existing_split():
    root = Split(HORIZONTAL, (Leaf('a'), Leaf('b')), (.3, .7))
    group = Split(VERTICAL, (Leaf('x'), Leaf('y')))
    assert ops.drop_panels(root, ['x', 'y'], 'b', ops.LEFT) == Split(VERTICAL, (group, root))
    assert ops.drop_panels(root, ['x', 'y'], prepend=False) == Split(VERTICAL, (root, group))
    assert ops.drop_panels(root, ['x', 'y'], 'a', ops.CENTER) == Tabs(
        pages=(('a', 'b'), ('x',), ('y',)), current=2)
    assert ops.drop_panels(root, ['x'], 'b', ops.RIGHT).sizes == pytest.approx((.3, .35, .35))


def test_merge_group_into_nested_header_preserves_request_order():
    tabs = Tabs(pages=(('x',), ('a', 'b'), ('c',)), current=2)
    root = Split(HORIZONTAL, (Leaf('y'), tabs, Leaf('d')), (.2, .3, .5))
    result = ops.drop_panels(root, ['x', 'z', 'y', 'z'], 'a', ops.MERGE_PAGE)
    assert result.children == (Tabs(pages=(('a', 'x', 'z', 'y', 'b'), ('c',)), current=0),
                               Leaf('d'))
    assert result.sizes == pytest.approx((3 / 8, 5 / 8))
    assert root.panels() == ('y', 'x', 'a', 'b', 'c', 'd')


def test_legacy_merge_moves_between_branches_but_still_rejects_unknown_source():
    tabs = Tabs(('a', 'b'), current=1)
    root = Split(HORIZONTAL, (tabs, Leaf('x')), (.6, .4))
    result = ops.merge_panel_into_page(root, 'x', 'a')
    assert result == Tabs(pages=(('a', 'x'), ('b',)), current=1)
    assert ops.merge_panel_into_page(tabs, 'external', 'a') is tabs
    assert ops.drop_panels(tabs, ['external'], 'a', ops.MERGE_PAGE) == Tabs(
        pages=(('a', 'external'), ('b',)), current=0)


@pytest.mark.parametrize('zone', [*ops.ZONES, ops.MERGE_PAGE])
def test_drops_do_not_duplicate_sources_or_lose_unrelated_panels(zone):
    root = Split(HORIZONTAL, (Tabs(('a', 'b')), Leaf('x')), (.6, .4))
    moved = ops.drop_panels(root, ['x', 'y', 'x'], 'a', zone)
    assert sorted(moved.panels()) == ['a', 'b', 'x', 'y']
    assert ops.drop_panels(root, ['a'], 'a', zone) == root


def test_insert_rejects_already_present_panel_or_unknown_zone():
    root = Split(HORIZONTAL, (Leaf('a'), Leaf('b')), (.6, .4))
    assert ops.insert_panel(root, 'a', 'b', ops.LEFT) == root
    assert ops.insert_panel(root, 'x', 'b', 'unknown') == root


def test_normalizing_a_mixed_stack_never_discards_other_branches():
    tabs = Tabs(('a', 'b'))
    for other in (Tabs(('c', 'd')), Split(HORIZONTAL, (Leaf('c'), Leaf('d')))):
        root = Split(VERTICAL, (tabs, Leaf('x'), other), resizable=False)
        assert ops.normalize_tabs_in_split(root) == root
    root = Split(VERTICAL, (tabs, Leaf('b'), Leaf('x')), resizable=False)
    assert ops.normalize_tabs_in_split(root) == Tabs(pages=(('a', 'x'), ('b',)))


def test_reconcile_consumes_dock_iterator_once_and_keeps_first_saved_placement():
    saved = Split(HORIZONTAL, (Leaf('a'), Tabs(('b', 'c', 'a'))), (.2, .8))
    assert ops.reconcile_panel_tree(saved, ['b', 'c', 'd'], dock_panels=iter(['b'])) == Split(
        HORIZONTAL, (Leaf('a'), Split(VERTICAL, (Leaf('c'), Leaf('d')), resizable=False)),
        (.2, .8))


def test_replacing_a_mixed_tab_slot_keeps_wheels_outside_new_column():
    original = Split(HORIZONTAL, (Tabs(pages=(('w1', 's1'), ('s2', 'w2')), current=1),
                                  Leaf('w3')), (.4, .6))
    column = Tabs(('s1', 's2', 's3'))
    result = ops.replace_panels(original, ['s1', 's2'], column)
    assert result == Split(HORIZONTAL, (Split(VERTICAL, (Tabs(('w1', 'w2'), 1), column)),
                                        Leaf('w3')), (.4, .6))


def test_slider_replacement_does_not_reintroduce_an_excluded_slot():
    from ui.panels import slider_layout

    root = Split(HORIZONTAL, (Leaf('history'), Leaf('wheel.lch')), (.6, .4))
    result = slider_layout.with_slider_mode({'slidersTabs': False}, root, iter(['mixer']))
    assert 'mixer' not in result.panels()
    assert result.children[1] == root.children[1] and result.sizes == root.sizes


@pytest.mark.parametrize('tabs', [False, True])
def test_slider_mode_keeps_independent_planes_and_excludes_edge_slots(tabs):
    from ui.panels import slider_layout

    side = Leaf('oklab.visualizer')
    root = Split(HORIZONTAL, (Tabs(('history', 'lab.visualizer')), side), (.6, .4))
    result = slider_layout.with_slider_mode({'slidersTabs': tabs, 'showLabVisualizer': False},
                                            root, iter(['lab.visualizer']))
    assert result is not None and result.children[1] == side and result.sizes == root.sizes
    assert 'history' in result.panels() and 'lab.visualizer' not in result.panels()
    mixed = Tabs(('wheel.hsv', 'lab.visualizer', 'history'))
    result = slider_layout.with_slider_mode({'slidersTabs': tabs}, mixed, ())
    assert result.children[0] == Tabs(('wheel.hsv', 'lab.visualizer'))


def test_picker_membership_reads_hidden_slots_without_measuring_splitters():
    from types import SimpleNamespace

    from ui.window.picker_drop import PickerDropController

    host = SimpleNamespace(widget_for=lambda pid: None, layout_ids=lambda: ('hidden',),
                           tree=lambda: pytest.fail('unexpected splitter read'))
    controller = SimpleNamespace(_hosts={'top': host}, all_docked_hosts=lambda: (host,))
    assert PickerDropController.owns_panel(controller, 'hidden')
    assert PickerDropController.host_owning(controller, 'hidden') is host
    assert not PickerDropController.owns_panel(controller, 'absent')
    assert PickerDropController.host_owning(controller, 'absent') is None


@pytest.mark.parametrize('hit', [('a', ops.MERGE_PAGE), ('stale', ops.RIGHT), None])
def test_edge_drop_keeps_the_whole_payload_or_leaves_the_source_alone(monkeypatch, hit):
    from types import SimpleNamespace

    from ui.window import picker_drop

    root = Tabs(('a', 'b'))
    mounted, detached = [], []
    host = SimpleNamespace(tree=lambda: root, drop_target_at=lambda pos: hit,
                           clear_drop_hint=lambda: None, set_tree=mounted.append)
    source = SimpleNamespace(panel_ids=('x', 'y'), set_drag_dimmed=lambda dimmed: None)
    controller = SimpleNamespace(
        owner=SimpleNamespace(cfg={'slidersTabs': True}), slot_of=lambda host: 'top',
        hide_drop_hint=lambda **kw: None, _schedule_landing=lambda *args: None,
        _detach_floating_source=lambda window, ids: detached.append(ids),
        _finalize_arrangement=lambda **kw: None)
    monkeypatch.setattr(picker_drop, 'capture_window_snapshot', lambda source: None)
    accepted = picker_drop.PickerDropController.apply_floating_drop_to_edge_host(
        controller, source, host, None, None)
    if hit and hit[0] == 'stale':
        assert not accepted and not detached and not mounted
    else:
        assert accepted and detached == [source.panel_ids]
        if hit:
            assert mounted == [Tabs(pages=(('a', 'x', 'y'), ('b',)))]
        else:
            group = Tabs(pages=(('x', 'y'),))
            assert mounted == [Split(VERTICAL, (group, root))]


def test_picker_config_entry_point_uses_store_for_legacy_and_versioned_docks():
    from ui.panels import store
    from ui.window import picker_drop

    cfg = {'pickerDocks': {'top': Leaf('history').to_json(),
                           'left': store.dump(Tabs(('history', 'mixer'))),
                           'center': Leaf('picker').to_json()}}
    assert picker_drop.load_picker_docks_config(cfg) == store.load_picker_docks_from(cfg)
    assert picker_drop.DOCK_SLOTS is store.DOCK_SLOTS
    assert picker_drop.picker_dock_panel_ids(cfg) == {'history', 'mixer'}
    assert picker_drop.load_picker_docks_config(None) == {}


def test_center_drop_only_flattens_a_plain_column_not_unrelated_tabs_or_splits():
    tabs = Tabs(('a', 'b'), current=1)
    side = Split(HORIZONTAL, (Leaf('c'), Leaf('d')), (.3, .7))
    root = Split(VERTICAL, (tabs, side), resizable=False, spacing=6)
    result = ops.drop_panels(root, ['x'], 'a', ops.CENTER)
    assert result == Split(VERTICAL, (Tabs(('a', 'x', 'b'), current=1), side),
                           resizable=False, spacing=6)


def test_direct_insert_cannot_duplicate_the_payload_at_a_repeated_target():
    root = Split(HORIZONTAL, (Tabs(('a', 'b')), Leaf('a')), (.3, .7))
    result = ops.insert_panel(root, 'x', 'a', ops.CENTER)
    assert result == Tabs(('a', 'x', 'b'), current=1)


def test_same_axis_insertion_discards_invalid_sizes_instead_of_splitting_them():
    root = Split(HORIZONTAL, (Leaf('a'), Leaf('b')), (-.3, 1.3))
    assert ops.drop_panels(root, ['x'], 'b', ops.RIGHT).sizes == ()


def test_derived_trees_never_repeat_ids_or_write_a_phantom_column_weight():
    from ui.panels import slider_layout, store, tree

    column = slider_layout.column({}, ['History', 'History'], {}, lambda pid: True)
    assert column.panels() == ('history',)
    assert tree.tabbed_tree(['history', 'mixer', 'history']).panels() == ('history', 'mixer')
    single = tree.two_column_tree(['history', 'history'])
    assert single.panels() == ('history',) and not single.sizes
    assert store.parse_optional(store.dump(single)) == Leaf('history')


def test_legacy_non_tab_merge_still_accepts_an_external_panel():
    assert ops.merge_panel_into_page(Leaf('a'), 'x', 'a') == Tabs(('a', 'x'), 1)


def test_tree_and_column_operations_run_without_qt():
    import subprocess
    import sys
    from pathlib import Path

    subprocess.run([sys.executable, '-B', '-S', '-c', '''
from ui.panels import rearrange, slider_layout, tree
column = slider_layout.column({}, ['History', 'Mixer'], {}, lambda pid: True)
node = rearrange.drop_panels(column, ('sliders.hsv',), 'history', rearrange.CENTER)
assert node.pages == (('history', 'mixer'), ('sliders.hsv',))
assert rearrange.remove_panels(node, column.panels()) == tree.Leaf('sliders.hsv')
'''], cwd=Path(__file__).resolve().parents[1], check=True)


def test_reordering_only_visible_pages_preserves_hidden_slots_and_the_selected_group():
    strip = Tabs(current=0, pages=(('a', 'b'), ('c',), ('d',), ('e',)))
    visible = (('a', 'b'), ('d',), ('e',))
    moves = [(0, 1), (1, 2)]
    after = ops.reorder_visible_pages(strip, visible, moves)
    assert after.pages == (('d',), ('c',), ('e',), ('a', 'b'))
    assert after.current == 3
    assert ops.reorder_visible_pages(strip, visible, moves, selected=1).current == 2
    assert ops.reorder_visible_pages(strip, (), moves) is strip
    assert ops.reorder_visible_pages(strip, (('d',), ('missing',)), moves) is strip
    assert ops.reorder_visible_pages(strip, visible, [(0, 1), (1, 0)]) is strip
