"""Concrete face IDs in both workspace menus and shortcut descriptions."""
import os
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication, QMenu, QStyle, QVBoxLayout, QWidget

from core import i18n
from ui.panels import flip, registry
from ui.workspace_flips import FlipEditor

RGB = 'sliders.rgb'
OKLAB = registry.OKLAB_FLOAT_ID


@pytest.fixture(scope='module')
def app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


def group(front, back, name='A'):
    return {'name': name, 'front': front, 'back': back, 'flipped': False}


def display_faces(groups, lab=OKLAB):
    result = deepcopy(groups)
    if any(flip.WHEEL in g[s] for g in result for s in flip.SIDES):
        current = {flip.WHEEL: 'wheel.rgb', flip.LAB: lab}
        for g in result:
            for side in flip.SIDES:
                g[side] = [current.get(p, p) for p in g[side]]
    return result


@pytest.fixture
def editor(app):
    host = SimpleNamespace(cfg={}, face_modules=registry.library_ids(), face_locked=lambda pid: False,
                           workspace_set_faces=Mock(), workspace_display_faces=display_faces,
                           workspace_visible=lambda pid: False,
                           stack=SimpleNamespace(currentIndex=lambda: 1))
    page = FlipEditor(host)
    yield page
    page.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize('saved', [False, True])
@pytest.mark.parametrize('lab,other', [(flip.LAB, OKLAB), (OKLAB, flip.LAB)])
def test_legacy_and_implicit_pairs_show_current_modules_without_saving(editor, saved, lab, other):
    host = editor.main
    host.workspace_visible = {flip.WHEEL, 'wheel.rgb', lab}.__contains__
    host.workspace_display_faces = lambda groups: display_faces(groups, lab)
    if saved:
        host.cfg[flip.KEY] = [group([flip.WHEEL], [flip.LAB])]
    before = deepcopy(host.cfg)
    editor.refresh()
    pair, = editor._groups()
    assert pair['front'] == ['wheel.rgb'] and pair['back'] == [lab]
    assert pair['flipped'] == (not saved)
    assert host.cfg == before
    host.workspace_set_faces.assert_not_called()

    def select(menu, *_):
        actions = {a.data(): a for a in menu.actions() if not a.isSeparator()}
        assert flip.WHEEL not in actions and not actions[lab].isEnabled()
        assert actions[other].isEnabled() and actions['wheel.rgb'].isEnabled()
        return actions[other]

    with patch.object(QMenu, 'exec', select):
        editor.choose(0, 'back', editor.board.cards[0].faces[1].add)
    args, kwargs = host.workspace_set_faces.call_args
    assert kwargs == {'enable': other}
    assert args[0] == [dict(pair, back=[lab, other])]


@pytest.mark.parametrize('floating,language,side,pick', [
    (False, 'zh', 'front', 'wheel.hls'), (True, 'en', 'back', OKLAB),
])
def test_menu_catalogue_reasons_and_concrete_selection(editor, monkeypatch, floating, language, side, pick):
    monkeypatch.setattr(i18n, '_current_language', language)
    host = editor.main
    host.floating_scope = floating
    if floating:
        del host.workspace_display_faces
    locked = {'wheel.hsv', 'sliders.lab'}
    host.face_locked = locked if floating else locked.__contains__
    host.workspace_visible = {'wheel.hsv', 'history', 'mixer'}.__contains__
    target = group([], [])
    target[side] = [RGB]
    target['back' if side == 'front' else 'front'] = ['history']
    host.cfg[flip.KEY] = [target, group(['wheel.rgb'], [OKLAB], 'B & ' + 'W' * 20)]
    editor.refresh()
    target_index = next(i for i, g in enumerate(editor._groups()) if g['name'] == 'A')
    button = editor.board.cards[target_index].faces[flip.SIDES.index(side)].add
    zh = language == 'zh'

    def select(menu, *_):
        actions = {a.data(): a for a in menu.actions() if not a.isSeparator()}
        assert tuple(actions) == registry.library_ids()
        assert menu.style().styleHint(QStyle.StyleHint.SH_Menu_Scrollable, None, menu)
        assert all(not a.icon().isNull() for a in actions.values())
        assert actions['wheel.rgb'].icon().cacheKey() == editor.icons['wheel.rgb'].cacheKey()
        assert actions[OKLAB].icon().cacheKey() == editor.board.members[OKLAB].button.icon().cacheKey()
        assert {p for p, a in actions.items() if not a.isEnabled()} == {*locked, RGB}
        assert ('本面' if zh else 'this face') in actions[RGB].text()
        for p in locked:
            assert ('占用' if zh else 'in use') in actions[p].text().lower()
        for p in ('history', 'wheel.rgb', OKLAB):
            assert ('移入' if zh else 'Move from') in actions[p].text()
        assert actions['mixer'].isEnabled()
        assert ('未分组' if zh else 'Ungrouped') in actions['mixer'].text()
        assert ('未分组' if zh else 'Ungrouped') in actions['mixer'].toolTip()
        assert '\t' not in actions['wheel.hls'].text()
        assert 'B &&' in actions[OKLAB].text() and 'W' * 20 not in actions[OKLAB].text()
        assert 'W' * 20 in actions[OKLAB].toolTip()
        assert ('背面' if zh else 'Back') in actions[OKLAB].text()
        for p in registry.library_ids():
            title = registry.module_title(p, english=not zh)
            if p.startswith(registry.SLIDER_PREFIX):
                title += ' 滑块' if zh else ' sliders'
            assert actions[p].text().startswith(title)
        return actions[pick]

    with patch.object(QMenu, 'exec', select):
        editor.choose(target_index, side, button)
    args, kwargs = host.workspace_set_faces.call_args
    assert kwargs == {'enable': pick}
    assert pick in next(g for g in args[0] if g['name'] == 'A')[side]
    assert sum(g[s].count(pick) for g in args[0] for s in flip.SIDES) == 1


def test_menu_cancel_or_stale_choice_never_edits_another_group(editor):
    host = editor.main
    groups = [group(['history'], []), group([], ['mixer'])]
    host.cfg[flip.KEY] = groups
    editor.refresh()
    add = editor.board.cards[0].faces[0].add

    def select(menu, *_):
        action = next(a for a in menu.actions() if a.data() == RGB)
        groups.reverse()  # The target changed while the menu was open.
        return action

    with patch.object(QMenu, 'exec', return_value=None):
        add.click()
    with patch.object(QMenu, 'exec', select):
        editor.choose(0, 'front', add)
    editor.put(0, 'invalid', RGB)
    host.workspace_set_faces.assert_not_called()


def test_hotkey_details_use_display_ids_but_binding_keeps_original_members(app, monkeypatch):
    from ui.settings.group_hotkeys import GroupHotkeysMixin
    from ui.settings.settings_helpers import SettingsHelpersMixin
    from ui.settings_sidebar import SettingsSidebar

    class Shortcuts(GroupHotkeysMixin, SettingsHelpersMixin, QWidget):
        _hotkey_line = staticmethod(SettingsSidebar._hotkey_line)

    monkeypatch.setattr(i18n, '_current_language', 'en')
    main = group([flip.WHEEL, RGB], [flip.LAB])
    local = group([flip.LAB], ['sliders.lab'])
    window = object()
    section = Shortcuts()
    section._parent = SimpleNamespace(_window_faces=lambda w: [main if w is None else local],
                                      workspace_display_faces=Mock(side_effect=display_faces))
    section._save_group_hotkey = Mock()
    try:
        section._build_group_hotkeys_card(QVBoxLayout(section))
        section._refresh_group_hotkeys([window])
        primary, floating = section._group_hotkey_buttons
        assert 'RGB wheel + RGB sliders ⇄ OKLab view' in primary.accessibleName()
        assert 'LAB view ⇄ LAB sliders' in floating.toolTip()
        section._parent.workspace_display_faces.assert_called_once_with([main])
        primary.hotkeyChanged.emit('F7')
        section._save_group_hotkey.assert_called_once_with(None, flip.face_identity(main), 'F7')
    finally:
        section.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
