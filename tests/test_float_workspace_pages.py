"""The floating editor can only edit its target and the shared float library."""

import json
import os
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFileDialog,
    QInputDialog,
    QListWidget,
    QMessageBox,
    QSpinBox,
)

from core import i18n
from ui import workspace_presets as global_presets
from ui.panels import flip, store, tree
from ui.workspace_float_pages import FloatLayoutPage, FloatPresetsPage, _decode, _encode
from ui.workspace_theme import workspace_theme

KEY = 'workspaceFloatPresets'


def _snapshot():
    root = tree.Split(tree.VERTICAL, (
        tree.Tabs(('wheel.hsv', 'lab.visualizer'), 1),
        tree.Leaf('sliders.rgb'),
    ), (0.6, 0.4), False, 6, (1, 2, 3, 4))
    group = {'name': '切换', 'front': ['wheel.hsv'], 'back': ['lab.visualizer'], 'flipped': True}
    return {'tree': root.to_json(), 'groups': [group], 'tabs': False, 'spacing': 6, 'onTop': True}


@pytest.fixture(scope='module')
def app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


@pytest.fixture
def main(app, monkeypatch):
    monkeypatch.setattr(i18n, 'get_language', lambda: 'zh')
    monkeypatch.setattr(QMessageBox, 'warning', Mock())
    cfg = {'workspacePresets': {'主窗': {}}, 'panelLayout': {'version': 1}, 'slidersTabs': True}
    host = SimpleNamespace(cfg=deepcopy(cfg), workspace_float_snapshot=Mock(return_value=_snapshot()),
                           workspace_float_layout=Mock(), workspace_float_apply=Mock(return_value=True),
                           _workspace_changed=Mock())
    yield host
    assert {k: v for k, v in host.cfg.items() if k != KEY} == cfg


def _button(page, text):
    return next(b for b in page.findChildren(QAbstractButton) if b.text() == text)


def test_layout_reads_without_writing_and_only_dispatches_local_options(main):
    page = FloatLayoutPage(main)
    spin = page.findChild(QSpinBox)
    assert (spin.minimum(), spin.maximum(), spin.value()) == (0, 30, 6)
    assert _button(page, '平铺').isChecked() and _button(page, '始终置顶').isChecked()
    main.workspace_float_snapshot.return_value.update(spacing=30, tabs=True, onTop=False)
    page.refresh()
    assert spin.value() == 30 and _button(page, '堆叠').isChecked()
    main.workspace_float_layout.assert_not_called()
    spin.setValue(0)
    _button(page, '平铺').click()
    _button(page, '堆叠').click()
    _button(page, '始终置顶').click()
    assert [c.args for c in main.workspace_float_layout.call_args_list] == [
        ('spacing', 0), ('tabs', False), ('tabs', True), ('onTop', True)]
    assert not page.btn_reset_layout.isEnabled()
    main.can_reset_workspace_edits = Mock(return_value=True)
    main.reset_workspace_edits = Mock(return_value=True)
    page.refresh()
    assert page.btn_reset_layout.isEnabled()
    page.btn_reset_layout.click()
    main.reset_workspace_edits.assert_called_once_with()
    assert KEY not in main.cfg


def test_target_gone_and_language_theme_refresh(main, monkeypatch):
    layout, presets = FloatLayoutPage(main), FloatPresetsPage(main)
    main.cfg[KEY] = {'一': _snapshot()}
    main.workspace_float_snapshot.return_value = None
    main.effective_appearance = lambda: SimpleNamespace(bg='#101220')
    monkeypatch.setattr(i18n, 'get_language', lambda: i18n.LANG_EN)
    for page in (layout, presets):
        page.refresh()
        assert workspace_theme(main)['bg'] in page.styleSheet()
    assert not layout.findChild(QSpinBox).isEnabled()
    assert not _button(presets, 'Save current window').isEnabled()
    assert not _button(presets, 'Apply').isEnabled()
    main.workspace_float_apply.assert_not_called()
    main._workspace_changed.assert_not_called()
    main.workspace_float_snapshot.return_value = _snapshot()
    layout.refresh()
    presets.refresh()
    assert layout.findChild(QSpinBox).isEnabled()
    assert _button(presets, 'Apply').isEnabled()


def test_save_cancel_bad_name_duplicate_and_lost_target_do_not_write(main, monkeypatch):
    main.cfg[KEY] = {'旧': _snapshot()}
    page = FloatPresetsPage(main)
    monkeypatch.setattr(QInputDialog, 'getText', Mock(side_effect=[
        ('X', False), ('   ', True), ('旧', True), ('新', True)]))
    main.workspace_float_snapshot.return_value['spacing'] = 18
    save = _button(page, '保存当前浮窗')
    for _ in range(3):
        save.click()
    main.workspace_float_snapshot.return_value = None
    save.click()
    assert QMessageBox.warning.call_count == 3
    assert main.cfg[KEY] == {'旧': _snapshot()}
    main._workspace_changed.assert_not_called()


def test_delete_confirmation_escapes_name_and_cannot_affect_replaced_config(main, monkeypatch):
    main.cfg[KEY] = {'<b>A</b>': _snapshot()}
    page = FloatPresetsPage(main)

    def replace_cfg(*args):
        main.cfg = deepcopy(main.cfg)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, 'question', Mock(side_effect=replace_cfg))
    _button(page, '删除').click()
    assert '&lt;b&gt;' in QMessageBox.question.call_args.args[2]
    assert main.cfg[KEY] == {'<b>A</b>': _snapshot()}
    main._workspace_changed.assert_not_called()


def test_empty_library_explains_next_step_in_place_of_list(main):
    page = FloatPresetsPage(main)
    assert page.findChild(QListWidget).isHidden()
    assert not _button(page, '删除').isEnabled()
    main.cfg[KEY] = {'局部': _snapshot()}
    page.refresh()
    assert not page.findChild(QListWidget).isHidden()
    assert _button(page, '删除').isEnabled()


def test_save_share_apply_conflict_and_confirm_delete(main, monkeypatch):
    page = FloatPresetsPage(main)
    other = FloatPresetsPage(main)
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a: ('  绘画  ', True))
    _button(page, '保存当前浮窗').click()
    main.workspace_float_snapshot.return_value['groups'].clear()
    assert main.cfg[KEY] == {'绘画': _snapshot()}
    main._workspace_changed.assert_called_once_with()
    other.refresh()
    assert other.findChild(QListWidget).currentItem().text() == '绘画'
    main.workspace_float_apply.return_value = False
    _button(other, '应用').click()
    main.workspace_float_apply.assert_called_once_with(_snapshot())
    assert '占用' in QMessageBox.warning.call_args.args[2]
    main._workspace_changed.assert_called_once_with()
    main.workspace_float_apply.return_value = True
    _button(other, '应用').click()
    main.workspace_float_apply.call_args.args[0]['tree'].clear()
    assert main.cfg[KEY] == {'绘画': _snapshot()}
    main._workspace_changed.reset_mock()
    monkeypatch.setattr(QMessageBox, 'question', Mock(return_value=QMessageBox.StandardButton.No))
    _button(other, '删除').click()
    assert QMessageBox.question.call_args.args[-1] == QMessageBox.StandardButton.No
    assert main.cfg[KEY] and not main._workspace_changed.called
    QMessageBox.question.return_value = QMessageBox.StandardButton.Yes
    _button(other, '删除').click()
    main._workspace_changed.assert_called_once_with()
    assert not main.cfg.get(KEY)
    page.refresh()
    assert not _button(page, '应用').isEnabled()


def test_export_import_is_local_atomic_and_never_auto_applies(main, tmp_path, monkeypatch):
    path = tmp_path / 'float.json'
    main.cfg[KEY] = {'配色': _snapshot()}
    page = FloatPresetsPage(main)
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(path), ''))
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a: (str(path), ''))
    _button(page, '导出').click()
    assert _decode(path.read_bytes()) == ('配色', _snapshot())
    main.cfg = {k: v for k, v in main.cfg.items() if k != KEY}
    page.refresh()
    _button(page, '导入').click()
    assert main.cfg[KEY] == {'配色': _snapshot()}
    _button(page, '导入').click()  # Duplicate name must not overwrite.
    path.write_text('{"format":"colorink-workspace"}', encoding='utf-8')
    _button(page, '导入').click()
    assert QMessageBox.warning.call_count == 2
    assert main.cfg[KEY] == {'配色': _snapshot()}
    main._workspace_changed.assert_called_once_with()
    main.workspace_float_apply.assert_not_called()


def test_corrupt_config_is_not_an_apply_or_export_backdoor(main):
    main.cfg[KEY] = {'坏': _snapshot() | {'workspacePresets': {}}, '好': _snapshot()}
    page = FloatPresetsPage(main)
    assert page.findChild(QListWidget).count() == 1
    main.cfg[KEY]['好']['groups'][0]['back'].append('history')
    _button(page, '应用').click()
    page.refresh()
    assert not _button(page, '导出').isEnabled()
    main.workspace_float_apply.assert_not_called()
    main._workspace_changed.assert_not_called()


@pytest.mark.parametrize('root', [
    tree.Leaf('lab.visualizer'), tree.Leaf('wheel.hsv'),
    tree.Tabs(pages=(('sliders.rgb', 'history'), ('mixer', 'swatch_bar'))),
    tree.Split(tree.HORIZONTAL, (tree.Leaf('sliders.hsv'),)),
])
def test_float_trees_roundtrip(root):
    snap = dict(_snapshot(), tree=root.to_json(), groups=[])
    assert _decode(_encode('局部', snap)) == ('局部', snap)


@pytest.mark.parametrize('path,value', [
    (('format',), 'colorink-workspace'), (('version',), True), (('extra',), 1),
    (('name',), ' '), (('name',), 'a' * 49), (('name',), 'a\nb'),
    (('snapshot', 'tabs'), 1), (('snapshot', 'onTop'), 'true'),
    (('snapshot', 'spacing'), True), (('snapshot', 'spacing'), 31), (('snapshot', 'spacing'), -1),
    (('snapshot', 'showColorWheel'), True), (('snapshot', KEY), {}),
    (('snapshot', 'groups', 0, 'front'), ['history']),
    (('snapshot', 'groups', 0, 'front'), ['lab.visualizer']),
    (('snapshot', 'groups', 0, 'flipped'), 1), (('snapshot', 'groups', 0, 'extra'), {}),
    (('snapshot', 'tree', 'sizes'), [1]), (('snapshot', 'tree', 'spacing'), float('inf')),
    (('snapshot', 'tree', 'margins'), [0, True, 0, 0]), (('snapshot', 'tree', 'resizable'), 0),
    (('snapshot', 'tree', 'orientation'), 'other'), (('snapshot', 'tree', 'children'), []),
    (('snapshot', 'tree', 'children', 0, 'current'), True),
    (('snapshot', 'tree', 'children', 0, 'current'), 2),
    (('snapshot', 'tree', 'children', 0, 'items'), ['wheel.hsv', 'lab.visualizer', 'unknown']),
    (('snapshot', 'tree', 'children', 1, 'panel'), 'lab.visualizer'),
    (('snapshot', 'tree', 'children', 1, 'panel'), 'picker'),
    (('snapshot', 'tree', 'children', 1, 'panel'), 'lightness'),
    (('snapshot', 'tree', 'children', 1, 'panel'), 'wheel.missing'),
    (('snapshot', 'tree', 'children', 1, 'rect'), []),
])
def test_whitelist_rejects_untrusted_fields_and_cross_window_ids(path, value):
    data = json.loads(_encode('局部', _snapshot()))
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        _decode(json.dumps(data).encode())


def test_file_and_tree_limits():
    with pytest.raises(ValueError):
        _decode(b' ' * (128 * 1024) + _encode('局部', _snapshot()))
    snap = _snapshot()
    for _ in range(20):
        snap['tree'] = {'kind': 'split', 'children': [snap['tree']], 'sizes': [], 'orientation': 'vertical'}
    with pytest.raises(ValueError):
        _encode('过深', snap)


def _global_config():
    local = _snapshot()
    rect = (10, 20, 320, 260)
    cfg = {flip.FLOATS: {
        'sliders.rgb': {k: local[k] for k in ('groups', 'spacing', 'tabs')},
        'history': {'groups': [], 'spacing': 0, 'tabs': True},
    }}
    store.save_floating_into(cfg, {
        'wheel.hsv': store.FloatingState(rect, tree=tree.from_json(local['tree'])),
        'lab.visualizer': store.FloatingState(rect, group_id='wheel.hsv'),
        'sliders.rgb': store.FloatingState(rect, group_id='wheel.hsv'),
        'history': store.FloatingState(rect),
    })
    return cfg


def test_global_preset_roundtrips_mixed_lab_float_but_not_the_library():
    cfg = _global_config()
    cfg[KEY] = {'我的浮窗': _snapshot()}
    snap = global_presets.capture(cfg)
    assert KEY not in snap
    assert snap[flip.FLOATS] == cfg[flip.FLOATS]
    cfg[flip.FLOATS]['sliders.rgb']['groups'].clear()
    assert snap[flip.FLOATS] == _global_config()[flip.FLOATS]
    name, loaded = global_presets._decode(global_presets._encode('组合', snap))
    assert name == '组合' and loaded == snap
    global_presets.restore(cfg, loaded)
    loaded[flip.FLOATS].clear()
    assert cfg[flip.FLOATS] == snap[flip.FLOATS]
    global_presets.restore(cfg, global_presets.capture({}))
    assert flip.FLOATS not in cfg and cfg[KEY] == {'我的浮窗': _snapshot()}


def test_mixed_lab_tree_only_allowed_for_floating_records_even_without_options():
    snap = global_presets.capture(_global_config())
    snap.pop(flip.FLOATS, None)
    assert global_presets._valid_snapshot(snap)
    raw = snap[store.FLOATING_KEY]['wheel.hsv']['tree']
    layout = store.dump(tree.from_json(raw))
    assert not global_presets._valid_snapshot(snap | {store.CONFIG_KEY: layout})
    for dock in (raw, layout):
        assert not global_presets._valid_snapshot(snap | {'pickerDocks': {'top': dock}})


def test_global_groups_follow_window_membership_without_a_saved_tree():
    cfg = _global_config()
    del cfg[store.FLOATING_KEY]['wheel.hsv']['tree']
    cfg[flip.FLOATS]['wheel.hsv'] = cfg[flip.FLOATS].pop('sliders.rgb')
    cfg[flip.FLOATS]['wheel.hsv']['spacing'] = 30
    assert global_presets._valid_snapshot(global_presets.capture(cfg))
    cfg[flip.FLOATS]['wheel.hsv']['groups'][0]['front'] = ['history']
    assert not global_presets._valid_snapshot(global_presets.capture(cfg))


@pytest.mark.parametrize('path,value', [
    ((flip.FLOATS,), []),
    ((flip.FLOATS, 'mixer'), {'groups': [], 'spacing': 6, 'tabs': True}),
    ((flip.FLOATS, 'lab.visualizer'), {'groups': [], 'spacing': 6, 'tabs': True}),
    ((flip.FLOATS, 'sliders.rgb'), {'groups': [], 'spacing': 6}),
    ((flip.FLOATS, 'sliders.rgb'), None),
    ((flip.FLOATS, 'sliders.rgb', 'onTop'), True),
    ((flip.FLOATS, 'sliders.rgb', 'groups'), {}),
    ((flip.FLOATS, 'sliders.rgb', 'tabs'), 0),
    ((flip.FLOATS, 'sliders.rgb', 'spacing'), True),
    ((flip.FLOATS, 'sliders.rgb', 'spacing'), 0.0),
    ((flip.FLOATS, 'sliders.rgb', 'spacing'), -1),
    ((flip.FLOATS, 'sliders.rgb', 'spacing'), 31),
    ((flip.FLOATS, 'sliders.rgb', 'groups', 0, 'back'), ['picker']),
    ((flip.FLOATS, 'sliders.rgb', 'groups', 0, 'back'), ['history']),
    ((flip.FLOATS, 'sliders.rgb', 'groups', 0, 'back'), ['mixer']),
    ((flip.FLOATS, 'sliders.rgb', 'groups', 0, 'back'), ['wheel.hsv']),
    ((store.FLOATING_KEY,), {}),
    ((store.FLOATING_KEY, 'wheel.hsv', 'tree'), tree.Leaf('wheel.hsv').to_json()),
])
def test_global_float_options_require_exact_shape_and_same_window(path, value):
    snap = global_presets.capture(_global_config())
    target = snap
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert not global_presets._valid_snapshot(snap)
