"""Version 1 layouts emitted before the strict workspace readers."""

from copy import deepcopy

import pytest

from ui.panels import layout_codec as codec
from ui.panels import store, tree

EMPTY = {"kind": "split", "orientation": "vertical", "children": [], "sizes": []}
RECT = [-120, 30, 320, 240]


def assert_preset_round_trip(cfg):
    snapshot = codec.capture(cfg)
    before = deepcopy(snapshot)
    raw = codec.encode_preset("Desk", snapshot)
    assert codec.decode_preset(raw) == ("Desk", before)
    assert snapshot == before


def test_last_panel_moved_to_picker_leaves_a_valid_empty_main_column():
    cfg = {"slidersTabs": True, "pickerDocks": {"left": store.dump(tree.Leaf("history"))}}
    store.save_into(cfg, tree.Split(tree.VERTICAL, ()), "tabs")
    assert cfg["panelLayout"]["root"] == EMPTY
    assert store.load_optional_from(cfg, "tabs") == tree.Split(tree.VERTICAL, ())
    assert store.load_optional_from(cfg, "stack") is None
    assert store.load_picker_docks_from(cfg) == {"left": tree.Leaf("history")}
    assert_preset_round_trip(cfg)


def test_only_the_exact_versioned_empty_main_column_is_accepted():
    layout = {"version": 1, "seed": "stack", "root": EMPTY}
    assert codec.valid_snapshot(codec.capture({"panelLayout": layout}))
    for patch in ({"version": True}, {"version": 2}, {"seed": "other"}, {"extra": 0},
                  {"root": EMPTY | {"orientation": "horizontal"}},
                  {"root": EMPTY | {"resizable": False}}, {"root": EMPTY | {"sizes": [1]}},
                  {"root": EMPTY | {"children": [EMPTY]}},
                  {"root": {k: v for k, v in EMPTY.items() if k != "sizes"}}):
        assert not codec.valid_snapshot(codec.capture({"panelLayout": layout | patch})), patch


def test_empty_column_is_not_a_picker_dock_or_floating_tree():
    for entry in (EMPTY, {"version": 1, "root": EMPTY}):
        cfg = {"pickerDocks": {"left": entry}}
        assert store.load_picker_docks_from(cfg) == {}
        assert not codec.valid_snapshot(codec.capture(cfg))
    cfg = {"floatingPanels": {"history": {"rect": RECT, "tree": EMPTY}}}
    assert not codec.valid_snapshot(codec.capture(cfg))
    local = {"tree": EMPTY, "groups": [], "tabs": False, "spacing": 0, "onTop": True}
    assert not codec.valid_float_snapshot(local)


def old_single_column(*ids, spacing=0):
    # The old two_column_tree wrote both shares even when the other column was absent.
    column = tree.Split(tree.VERTICAL, tuple(tree.Leaf(pid) for pid in ids),
                        resizable=False, spacing=spacing)
    return tree.Split(tree.HORIZONTAL, (column,), (0.5, 0.5), False, spacing).to_json()


@pytest.mark.parametrize("root, expected", [
    (old_single_column("history"), tree.Leaf("history")),
    (old_single_column("mixer", "history", spacing=6),
     tree.Split(tree.VERTICAL, (tree.Leaf("mixer"), tree.Leaf("history")),
                resizable=False, spacing=6)),
])
def test_old_two_column_weights_collapse_without_rewriting_the_record(root, expected):
    cfg = {"panelLayout": {"version": 1, "seed": "stack", "root": deepcopy(root)}}
    assert store.load_optional_from(cfg, "stack") == expected
    assert_preset_round_trip(cfg)
    assert cfg["panelLayout"]["root"] == root


def test_phantom_weights_are_not_a_general_size_mismatch_exception():
    root = old_single_column("history")
    column = root["children"][0]
    tabs = tree.Tabs(("history", "mixer")).to_json()
    for patch in ({"sizes": [0.4, 0.6]}, {"orientation": "vertical"}, {"resizable": True},
                  {"children": [tree.Leaf("history").to_json()]},
                  {"children": [column | {"resizable": True}]},
                  {"children": [column | {"spacing": 4}]},
                  {"children": [column | {"children": [tabs]}]}):
        layout = {"version": 1, "root": root | patch}
        assert store.parse_optional(layout) is None, patch
        assert not codec.valid_snapshot(codec.capture({"panelLayout": layout})), patch


@pytest.mark.parametrize("versioned", [False, True])
def test_picker_docks_preserve_satellites_and_their_neighboring_panels(versioned):
    tabs = tree.Tabs(("lightness", "history", "swatches"), 1)
    cfg = {"pickerDocks": {"left": store.dump(tabs) if versioned else tabs.to_json()}}
    assert store.load_picker_docks_from(cfg) == {"left": tabs}
    assert_preset_round_trip(cfg)


def test_picker_docks_still_exclude_the_shared_picker():
    for entry in (tree.Leaf("picker").to_json(), store.dump(tree.Leaf("picker"))):
        cfg = {"pickerDocks": {"left": entry}}
        assert store.load_picker_docks_from(cfg) == {}
        assert not codec.valid_snapshot(codec.capture(cfg))


@pytest.mark.parametrize("pid", ["lightness", "swatches"])
def test_picker_satellites_are_not_main_or_floating_modules(pid):
    layout = store.dump(tree.Leaf(pid))
    assert store.parse_optional(layout) is None
    assert store.parse_tree(layout["root"], floating=True) is None
    assert store.load_floating_from({"floatingPanels": {pid: RECT}}) == {}
    for cfg in ({"panelLayout": layout}, {"floatingPanels": {pid: RECT}}):
        assert not codec.valid_snapshot(codec.capture(cfg))


def test_wide_and_tall_floats_restore_in_both_record_formats():
    cfg = {"floatingPanels": {"history": [0, 0, 8193, 240],
                              "mixer": {"rect": [-120, 5, 320, 15360], "userResized": True}}}
    assert store.load_floating_from(cfg) == {
        "history": store.FloatingState((0, 0, 8193, 240)),
        "mixer": store.FloatingState((-120, 5, 320, 15360), user_resized=True),
    }
    assert_preset_round_trip(cfg)


@pytest.mark.parametrize("width, height", [(10**40, 1), (240, 50000), (12000, 12000)])
def test_extreme_float_lengths_or_area_never_reach_a_window(width, height):
    cfg = {"floatingPanels": {"history": RECT, "mixer": [0, 0, width, height]}}
    assert set(store.load_floating_from(cfg)) == {"history"}
    assert not codec.valid_snapshot(codec.capture(cfg))
