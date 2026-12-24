"""The same saved placements must be safe in an import and at startup."""

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from ui.panels import layout_codec as codec
from ui.panels import store, tree

RECT = [-240, 30, 300, 210]
TABS = tree.Tabs(('history', 'mixer'), 1).to_json()
SPLIT = tree.Split(tree.HORIZONTAL, (tree.Leaf('history'), tree.Leaf('mixer'))).to_json()


def local(root):
    return {'tree': root, 'groups': [], 'tabs': True, 'spacing': 6, 'onTop': False}


def test_codec_can_read_and_write_both_formats_without_qt():
    subprocess.run([sys.executable, '-S', '-c', '''
from ui.panels import layout_codec as codec
snap = codec.capture({'historyRows': 3, 'panelDrag': True})
assert 'panelDrag' not in snap
name, loaded = codec.decode_preset(codec.encode_preset('Desk', snap))
cfg = {'panelDrag': False}
codec.restore(cfg, loaded)
assert name == 'Desk' and cfg['historyRows'] == 3 and not cfg['panelDrag']
local = dict(tree={'kind': 'leaf', 'panel': 'history'}, groups=[], tabs=False, spacing=0, onTop=True)
raw = codec.encode_preset('Local', local, floating=True)
assert codec.decode_preset(raw, floating=True) == ('Local', local)
'''], cwd=Path(__file__).resolve().parents[1], check=True)


@pytest.mark.parametrize('bad', [
    TABS | {'current': True}, TABS | {'current': 1.0}, TABS | {'current': 2},
    TABS | {'items': None}, TABS | {'pages': [['history'], ['mixer']]},
    SPLIT | {'sizes': [1]}, SPLIT | {'margins': [1, 2]}, SPLIT | {'children': 3},
    SPLIT | {'sizes': [float('nan'), 1]}, SPLIT | {'spacing': float('inf')},
])
def test_invalid_tree_cannot_mount_or_enter_either_library(bad):
    layout = {'version': 1, 'root': bad}
    assert not codec.valid_snapshot(codec.capture({'panelLayout': layout}))
    assert not codec.valid_snapshot(codec.capture({'pickerDocks': {'left': bad}}))
    assert not codec.valid_float_snapshot(local(bad))
    assert store.parse_optional(layout) is None


@pytest.mark.parametrize('root', [
    SPLIT | {'children': [TABS, tree.Leaf('history').to_json()]},
    {'kind': 'tabs', 'pages': [['history', 'mixer'], ['history']], 'current': 0},
    {'kind': 'tabs', 'items': ['history', 'history', 'mixer'], 'current': 2},
])
def test_startup_keeps_first_placement_instead_of_losing_the_tree(root):
    records = {'history': {'rect': RECT, 'tree': root}, 'mixer': {'rect': RECT, 'group': 'history'}}
    layout = {'version': 1, 'root': root}
    cfg = {'floatingPanels': records, 'pickerDocks': {'left': layout}}
    for node in (store.parse_optional(layout), store.load_picker_docks_from(cfg)['left'],
                 store.load_floating_from(cfg)['history'].tree):
        assert node.panels() == ('history', 'mixer')
        if isinstance(node, tree.Tabs):
            assert node.current == 1
    assert not codec.valid_float_snapshot(local(root))
    for key, value in (('panelLayout', layout), ('pickerDocks', {'left': root}), ('floatingPanels', records)):
        assert not codec.valid_snapshot(codec.capture({key: value}))


def test_empty_float_is_an_explicit_editor_only_exception():
    empty = tree.Split(tree.VERTICAL, ()).to_json()
    group = {'name': 'Blank', 'front': [], 'back': [], 'flipped': False}
    draft = local(empty) | {'groups': [group], 'sliderScrollStep': 10}
    assert codec.valid_float_snapshot(draft, allow_empty=True)
    assert codec.valid_float_snapshot(local(TABS), allow_empty=True)
    assert not codec.valid_float_snapshot(draft)
    with pytest.raises(ValueError):
        codec.encode_preset('Blank', draft, floating=True)
    for patch in ({'groups': [group | {'back': ['history']}]}, {'spacing': True}, {'onTop': 1},
                  {'sliderScrollStep': 11}, {'tabs': None}, {'extra': {}}, {'tree': None},
                  {'tree': empty | {'orientation': 'horizontal'}}, {'tree': TABS | {'items': []}}):
        assert not codec.valid_float_snapshot(draft | patch, allow_empty=True)


def test_version_depth_and_unknown_panels_at_startup():
    raw = tree.Leaf('history').to_json()
    assert store.parse_optional({'version': True, 'root': raw}) is None
    mixed = SPLIT | {'children': [tree.Leaf('obsolete').to_json(), raw]}
    assert store.parse_optional({'version': 1, 'root': mixed}) == tree.Leaf('history')
    for _ in range(1100):
        raw = SPLIT | {'children': [raw]}
    assert store.parse_optional({'version': 1, 'root': raw}) is None


@pytest.mark.parametrize('root', [TABS, {'kind': 'tabs', 'pages': [['history'], ['mixer']], 'current': 1},
                                  {'kind': 'tabs', 'pages': [['history', 'mixer']], 'current': 0}])
def test_legacy_tab_representations_round_trip_without_rewriting(root):
    snap = codec.capture({'pickerDocks': {'center': root}})
    for floating, value in ((False, snap), (True, local(root))):
        raw = codec.encode_preset('Desk', value, floating=floating)
        assert json.loads(raw)['version'] == 1
        assert codec.decode_preset(raw, floating=floating) == ('Desk', value)
    assert store.load_picker_docks_from(snap)['center'].panels() == ('history', 'mixer')


def test_explicit_docks_are_exclusive_but_wheel_candidates_and_float_homes_are_not():
    snap = codec.capture({
        'wheelModuleTabs': ['rgb', 'hsv'],
        'panelLayout': store.dump(tree.Tabs(('wheel.hsv', 'history')), 'stack'),
        'pickerDocks': {'left': tree.Leaf('wheel.rgb').to_json()},
        'floatingPanels': {'wheel.rgb': RECT, 'history': RECT},
    })
    assert codec.decode_preset(codec.encode_preset('Desk', snap))[1] == snap
    snap['pickerDocks']['right'] = store.dump(tree.Tabs(('mixer', 'history')))
    assert not codec.valid_snapshot(snap)
    assert store.load_optional_from(snap, 'stack') == tree.Leaf('wheel.hsv')


@pytest.mark.parametrize('edge, column', [('lab.visualizer', 'oklab.visualizer'),
                                         ('oklab.visualizer', 'lab.visualizer')])
def test_independent_planes_round_trip_with_the_shared_view_disabled(edge, column):
    side = tree.Tabs((edge, 'history'), 1)
    root = tree.Split(tree.HORIZONTAL, (tree.Leaf(column), tree.Leaf('wheel.rgb')), (.4, .6))
    cfg = {'showLabVisualizer': False, 'pickerDocks': {'right': store.dump(side)}}
    store.save_into(cfg, root, 'stack')
    snap = codec.capture(cfg)
    restored = {}
    codec.restore(restored, codec.decode_preset(codec.encode_preset('Planes', snap))[1])
    assert not restored['showLabVisualizer']
    assert store.load_optional_from(restored, 'stack') == root
    assert store.load_picker_docks_from(restored) == {'right': side}
    restored['pickerDocks']['left'] = tree.Leaf(column).to_json()
    assert not codec.valid_snapshot(restored)
    assert store.load_optional_from(restored) == tree.Leaf('wheel.rgb')


@pytest.mark.parametrize('pid, mode', [('lab.visualizer', 'lab'), ('oklab.visualizer', 'oklab')])
def test_float_can_share_a_main_view_id_but_not_an_independent_dock(pid, mode):
    cfg = {'visualizerMode': mode, 'showLabVisualizer': True, 'floatingPanels': {pid: RECT}}
    assert codec.valid_snapshot(codec.capture(cfg))
    mixed = tree.Tabs((pid, 'history'))
    column = cfg | {'panelLayout': store.dump(mixed)}
    edge = cfg | {'pickerDocks': {'left': mixed.to_json()}}
    for conflict in (column, edge):
        assert not codec.valid_snapshot(codec.capture(conflict))
        assert pid in store.load_floating_from(conflict)
    assert store.load_optional_from(column) == tree.Leaf('history')
    assert store.load_picker_docks_from(edge) == {'left': tree.Leaf('history')}
    edge['floatingPanels'] = {pid: [0, 0, 0, 0]}
    assert store.load_picker_docks_from(edge) == {'left': mixed}


def test_startup_recovers_distinct_dock_members_without_mutating_cfg():
    cfg = {'pickerDocks': {'left': store.dump(tree.Tabs(('history', 'mixer'))),
                           'top': tree.Leaf('history').to_json(),
                           'right': tree.Leaf('lab.visualizer').to_json(),
                           'center': TABS | {'items': 42}}}
    before = deepcopy(cfg)
    assert store.load_picker_docks_from(cfg) == {'top': tree.Leaf('history'), 'left': tree.Leaf('mixer'),
                                                 'right': tree.Leaf('lab.visualizer')}
    assert cfg == before


def test_default_column_does_not_reclaim_a_panel_from_its_picker_dock():
    cfg = {'pickerDocks': {'top': tree.Leaf('history').to_json()}}
    expected = tuple(pid for pid in tree.default_tree().panels() if pid != 'history')
    assert store.load_from(cfg).panels() == expected
    cfg['panelLayout'] = store.dump(tree.Leaf('history'))
    assert store.load_from(cfg).panels() == expected


def test_float_member_inherits_tree_but_does_not_write_a_second_copy():
    records = {'mixer': {'rect': RECT, 'group': 'history', 'userResized': True},
               'history': {'rect': RECT, 'tree': TABS, 'onTop': False}}
    cfg = {'floatingPanels': records}
    states = store.load_floating_from(cfg)
    assert states['mixer'].tree is states['history'].tree
    assert states['mixer'].user_resized and not states['history'].on_top
    store.save_floating_into(cfg, states)
    assert 'tree' not in cfg['floatingPanels']['mixer']
    assert store.load_floating_from(cfg) == states
    # Earlier versions wrote the inherited tree back on every member.
    records['mixer']['tree'] = deepcopy(TABS)
    assert codec.valid_snapshot(codec.capture({'floatingPanels': records}))
    records['mixer']['tree'] = SPLIT
    assert not codec.valid_snapshot(codec.capture({'floatingPanels': records}))


def test_legacy_group_can_use_a_bare_rect_and_options_on_a_follower():
    records = {'mixer': {'rect': RECT, 'group': 'history'}, 'history': RECT}
    opts = {'groups': [], 'tabs': False, 'spacing': 12}
    snap = codec.capture({'floatingPanels': records, 'floatingWorkspaces': {'mixer': opts}})
    assert codec.decode_preset(codec.encode_preset('Desk', snap))[1] == snap
    assert store.load_floating_from(snap)['mixer'].group_id == 'history'


@pytest.mark.parametrize('group', [['history'], {}, 'missing', 'mixer', 'sliders.rgb'])
def test_bad_group_links_cannot_steal_another_window(group):
    records = {'mixer': {'rect': RECT, 'group': group}, 'history': {'rect': RECT, 'tree': TABS},
               'sliders.rgb': {'rect': RECT, 'group': 'mixer'}, 'wheel.rgb': RECT}
    cfg = {'floatingPanels': records}
    assert not codec.valid_snapshot(codec.capture(cfg))
    states = store.load_floating_from(cfg)
    assert states['history'].tree is None and states['mixer'].group_id is None
    assert states['wheel.rgb'] == store.FloatingState(tuple(RECT))


def test_invalid_float_shapes_do_not_discard_unrelated_windows_or_reserve_fake_panels():
    cfg = {'floatingPanels': {'history': {'rect': RECT, 'tree': SPLIT | {'children': None}},
                              'mixer': [1, 2, 10**40, 40], 'lightness': RECT, 'picker': RECT,
                              'lab.visualizer': RECT, 'wheel.rgb': RECT}}
    states = store.load_floating_from(cfg)
    assert set(states) == {'history', 'lab.visualizer', 'wheel.rgb'}
    assert states['history'].tree is None


@pytest.mark.parametrize('mutation', [{'extra': {}}, {'version': True}])
def test_both_preset_envelopes_are_closed(mutation):
    for floating, value in ((False, codec.capture({})), (True, local(TABS))):
        data = json.loads(codec.encode_preset('Desk', value, floating=floating))
        with pytest.raises(ValueError):
            codec.decode_preset(json.dumps(data | mutation).encode(), floating=floating)


def test_v1_wheel_overrides_replace_instead_of_merging_and_old_presets_clear_them():
    legacy = {'floatingWheelPageOptions': {'wheel.rgb': {'buttons': False, 'view': 'lab'}}}
    old = codec.capture(legacy)
    assert 'wheelElements' not in old
    cfg = deepcopy(legacy)
    cfg['wheelElements'] = {'wheel.rgb': {'showSvLockButton': True, 'showColorCompare': False},
                            'wheel.lch': {'showColorValueReadout': False}}
    snap = codec.capture(cfg)
    assert snap == old | {'wheelElements': cfg['wheelElements']}
    cfg['wheelElements']['wheel.rgb'].clear()
    assert snap['wheelElements']['wheel.rgb']['showSvLockButton'] is True
    raw = codec.encode_preset('Desk', snap)
    assert json.loads(raw)['version'] == 1
    assert codec.decode_preset(raw) == ('Desk', snap)
    dst = {'wheelElements': {'wheel.hsv': {'showPickerSwatches': False}}, 'panelDrag': True}
    codec.restore(dst, snap)
    assert dst['wheelElements'] == snap['wheelElements']
    dst['wheelElements']['wheel.rgb'].clear()
    assert snap['wheelElements']['wheel.rgb']['showSvLockButton'] is True
    codec.restore(dst, codec.decode_preset(codec.encode_preset('Old', old))[1])
    assert dst == old | {'panelDrag': True}


def test_float_v1_wheel_elements_are_limited_to_members_including_inactive_tabs():
    root = tree.Tabs(('history', 'wheel.rgb', 'wheel.hsv')).to_json()
    snap = local(root) | {'sliderScrollStep': 3, 'wheelElements': {
        'wheel.rgb': {'showPickerSwatches': False}, 'wheel.hsv': {'showColorValueReadout': True},
    }}
    raw = codec.encode_preset('Local', snap, floating=True)
    assert json.loads(raw)['version'] == 1
    assert codec.decode_preset(raw, floating=True) == ('Local', snap)
    snap['wheelElements']['wheel.lch'] = {'showColorCompare': True}
    assert not codec.valid_float_snapshot(snap)
    assert not codec.valid_float_snapshot(snap, allow_empty=True)
    empty = tree.Split(tree.VERTICAL, ()).to_json()
    assert not codec.valid_float_snapshot(snap | {'tree': empty}, allow_empty=True)


@pytest.mark.parametrize('bad', [
    None, [], False, {'wheel.rgb': []}, {'wheel.rgb': None},
    {'rgb': {'showColorCompare': False}}, {'picker': {'showColorCompare': True}},
    {'wheel.RGB': {'showColorCompare': False}}, {'wheel.unknown': {'showColorCompare': True}},
    {'history': {'showPickerSwatches': True}}, {'lab.visualizer': {'showColorValueReadout': False}},
    {'wheel.rgb': {'showColorCompare': False, 'buttons': True}}, {'wheel.rgb': {'view': 'wheel'}},
    {'wheel.rgb': {'showPickerSwatches': 0}}, {'wheel.rgb': {'showColorCompare': 1}},
    {'wheel.rgb': {'showSvLockButton': None}}, {'wheel.rgb': {'showColorValueReadout': 'false'}},
])
def test_both_v1_formats_strictly_validate_wheel_elements(bad):
    root = tree.Tabs(('history', 'wheel.rgb')).to_json()
    for floating, snap in ((False, codec.capture({})), (True, local(root))):
        data = json.loads(codec.encode_preset('Desk', snap, floating=floating))
        data['snapshot']['wheelElements'] = bad
        with pytest.raises(ValueError):
            codec.decode_preset(json.dumps(data).encode(), floating=floating)


def test_main_preset_does_not_allow_a_second_copy_in_floating_workspaces():
    options = {'groups': [], 'tabs': True, 'spacing': 3,
               'wheelElements': {'wheel.rgb': {'showColorCompare': False}}}
    snap = codec.capture({'floatingPanels': {'wheel.rgb': RECT},
                          'floatingWorkspaces': {'wheel.rgb': options}})
    assert not codec.valid_snapshot(snap)


def test_window_rect_round_trip_and_optional_clear():
    rect = [120, 80, 360, 740]
    snap = codec.capture({codec.WINDOW_RECT_KEY: rect})
    assert snap[codec.WINDOW_RECT_KEY] == rect
    assert codec.decode_preset(codec.encode_preset('Desk', snap)) == ('Desk', snap)
    cfg = {}
    codec.restore(cfg, snap)
    assert cfg[codec.WINDOW_RECT_KEY] == rect
    snap[codec.WINDOW_RECT_KEY][0] = 999
    assert cfg[codec.WINDOW_RECT_KEY] == rect
    legacy = codec.capture({})
    assert codec.WINDOW_RECT_KEY not in legacy
    assert codec.decode_preset(codec.encode_preset('Legacy', legacy)) == ('Legacy', legacy)
    codec.restore(cfg, legacy)
    assert codec.WINDOW_RECT_KEY not in cfg


@pytest.mark.parametrize('bad', [
    [0, 0, 300],
    [0, 0, 0, 300],
    [0, 0, True, 300],
    [0, 0, 300.5, 400],
    [99999, 0, 300, 400],
    [0, 0, 20000, 400],
    'bad',
])
def test_window_rect_strictly_validated(bad):
    snap = codec.capture({})
    snap[codec.WINDOW_RECT_KEY] = bad
    assert not codec.valid_snapshot(snap)
    data = json.loads(codec.encode_preset('Desk', codec.capture({})))
    data['snapshot'][codec.WINDOW_RECT_KEY] = bad
    with pytest.raises(ValueError):
        codec.decode_preset(json.dumps(data).encode())
