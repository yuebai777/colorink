"""Workspace cards, face boards and saved group IDs share one catalogue."""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication

from core import i18n
from ui.panels import flip, registry
from ui.workspace_flips import FlipEditor, face_module_label
from ui.workspace_library import ModuleLibrary


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def library(app):
    host = SimpleNamespace(workspace_visible=lambda pid: False, workspace_floating=lambda pid: False)
    page = ModuleLibrary(host)
    yield page
    page.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _group(*front):
    return {"name": "A", "front": list(front), "back": [], "flipped": False}


def test_catalog_preserves_order_and_config_group_names():
    groups = (*registry.SLIDER_GROUPS, "History", "Mixer", "SwatchBar", "ShadingRamp", "MixingPad")
    panels = tuple(map(registry.panel_id_for_group, groups))
    assert tuple(map(registry.group_of, panels)) == groups
    assert registry.library_ids() == (*registry.WHEEL_PANELS, registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID, *panels)
    assert registry.face_ids() == (registry.PICKER, *registry.library_ids())
    assert registry.face_ids(floating=True) == registry.library_ids()
    assert flip.MODULES == registry.face_ids()
    assert flip.FLOAT_MODULES == registry.face_ids(floating=True)
    assert flip.PICKERS == {"showColorWheel": registry.PICKER, "showLabVisualizer": registry.LAB_FLOAT_ID}
    for pid in registry.library_ids():
        assert registry.panel(pid) and not registry.is_satellite(pid)


def test_face_mapping_is_not_validation_or_an_ownership_filter():
    for pid in registry.WHEEL_PANELS:
        assert registry.face_id(pid) == registry.PICKER
        assert registry.face_id(pid, floating=True) == pid
    for mode in ("lab", "oklab"):
        pid = registry.lab_panel_id(mode)
        assert registry.lab_panel_mode(pid) == mode and registry.is_lab_panel(pid)
        assert registry.face_id(pid) == pid
    for floating in (False, True):
        assert flip.valid_groups([_group(*registry.library_ids())], floating=floating)
    assert flip.valid_groups([_group(registry.PICKER)])
    assert not flip.valid_groups([_group(registry.PICKER)], floating=True)
    assert not flip.valid_groups([_group(registry.PICKER, "wheel.hsv")])


def test_picker_pinning_is_only_for_the_main_board():
    for pid in registry.PICKER_KEYS:
        group = _group(registry.HISTORY, pid)
        assert flip.pinned(group)
        assert flip.normalize([group])[0]["front"] == [pid, registry.HISTORY]
    for pid in ("wheel.hsv", registry.LAB_FLOAT_ID):
        group = _group(registry.HISTORY, pid)
        assert not flip.pinned(group, floating=True)
        assert flip.normalize([group], floating=True) == [group]


def test_picker_pair_requires_two_visible_pages_on_opposite_sides():
    pair = _group(registry.LAB_FLOAT_ID, registry.PICKER)
    cfg = {flip.KEY: [_group(registry.HISTORY), pair]}
    assert flip.picker_pair(cfg) is None
    pair["back"].append(pair["front"].pop())
    assert flip.picker_pair(cfg) == 1
    pair["front"], pair["back"] = pair["back"], pair["front"]
    assert flip.picker_pair(cfg) == 1
    for key in flip.PICKERS:
        assert flip.picker_pair({**cfg, key: False}) is None


def test_board_defaults_to_its_scope_but_keeps_the_host_offer_and_assigned_rows(app):
    host = SimpleNamespace(cfg={}, floating_scope=True)
    board = FlipEditor(host)
    try:
        assert board._modules([]) == flip.FLOAT_MODULES
        host.face_modules = ("wheel.rgb",)
        assert board._modules([_group("wheel.hsv")]) == ("wheel.rgb", "wheel.hsv")
    finally:
        board.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_library_and_face_titles_follow_language(library, monkeypatch):
    assert tuple(library._cards) == registry.library_ids()
    for lang, wheel, picker in ((i18n.LANG_ZH, "HSV 色轮", "色轮"),
                                (i18n.LANG_EN, "HSV wheel", "Color wheel")):
        monkeypatch.setattr(i18n, "_current_language", lang)
        library.refresh()
        assert face_module_label(registry.PICKER) == picker
        assert face_module_label("wheel.hsv") == face_module_label("wheel.HSV") == wheel
        for pid, card in library._cards.items():
            title = registry.module_title(pid, english=lang == i18n.LANG_EN)
            assert card.text() == face_module_label(pid) == title
            category, zh, en = library.modules[pid]
            assert category in library._sections and title == (en if lang == i18n.LANG_EN else zh)


def test_refresh_reads_one_fresh_library_state_for_all_cards(library):
    first = SimpleNamespace(workspace_visible=lambda pid: pid == "wheel.rgb",
                            workspace_floating=lambda pid: pid == registry.HISTORY,
                            module_locked=lambda pid: pid == registry.MIXER)
    second = SimpleNamespace(workspace_visible=lambda pid: False, workspace_floating=lambda pid: False)
    host = library._main
    host.cfg = {flip.KEY: [_group(registry.PICKER)]}
    host.library_state = Mock(side_effect=[first, second])
    library.refresh()
    host.library_state.assert_called_once_with()
    cards = library._cards
    assert cards["wheel.rgb"].isChecked() and cards["wheel.rgb"].face_active
    assert cards[registry.HISTORY].floating and not cards[registry.MIXER].isEnabled()
    library.refresh()
    assert host.library_state.call_count == 2
    assert not cards["wheel.rgb"].isChecked()
    assert not cards["wheel.rgb"].face and not cards["wheel.rgb"].face_active
    assert not cards[registry.HISTORY].floating and cards[registry.MIXER].isEnabled()


def test_preset_summary_uses_real_picker_types_and_qualified_slider_names(monkeypatch):
    from ui.workspace_presets import _summary, capture

    cfg = capture({'colorSpaceModule': 'rgb', 'visualizerMode': 'oklab', 'showSlidersOKLab': True})
    monkeypatch.setattr(i18n, '_current_language', i18n.LANG_EN)
    parts = _summary('A', cfg).splitlines()[-1].split(' · ')
    assert {'RGB wheel', 'OKLab view', 'OKLab sliders'} <= set(parts)
    assert 'LAB view' not in parts


def test_preset_summary_includes_only_the_visible_docked_pickers(monkeypatch):
    from ui.panels import store, tree
    from ui.workspace_presets import _preview_snapshot, _summary, capture

    monkeypatch.setattr(i18n, '_current_language', i18n.LANG_EN)
    cfg = capture({'visualizerMode': 'lab', 'showLabVisualizer': True,
                   'labVisualizerTabs': ['lab']})
    store.save_into(cfg, tree.Tabs((registry.OKLAB_FLOAT_ID, 'history')), 'stack')
    cfg['pickerDocks'] = {'right': store.dump(tree.Leaf('wheel.rgb'))}
    cfg[flip.KEY] = [{'name': 'A', 'front': [registry.OKLAB_FLOAT_ID], 'back': ['wheel.rgb'], 'flipped': False}]
    parts = _summary('A', _preview_snapshot(cfg)).splitlines()[-1].split(' · ')
    assert parts.count('LAB view') == parts.count('OKLab view') == 1
    assert 'RGB wheel' not in parts
    cfg[flip.KEY][0]['flipped'] = True
    parts = _summary('A', _preview_snapshot(cfg)).splitlines()[-1].split(' · ')
    assert 'RGB wheel' in parts and 'OKLab view' not in parts
