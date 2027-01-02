"""Workspace snapshot history and its two real editor targets."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ui.panels.edit_history import EditHistory


def _state(value, view=0):
    return {'layout': value}, {'presets': {}}, view


def _restore(state):
    return state


def test_empty_limit_oldest_and_newest_boundaries():
    with pytest.raises(ValueError):
        EditHistory(limit=0)
    h = EditHistory(limit=3)
    assert not h.states() and not h.can_undo and not h.can_redo
    assert not h.undo(_restore) and not h.redo(_restore)
    for value in range(5):
        assert h.record(_state(value))
    assert h.past == [_state(2), _state(3), _state(4)]
    assert h.undo(_restore) and h.undo(_restore)
    assert not h.undo(_restore) and h.current == _state(2)
    assert len(h.states()) == 3 and h.past == [_state(2)]
    assert h.redo(_restore) and h.redo(_restore)
    assert not h.redo(_restore) and h.current == _state(4)
    h.reset(_state(5))
    assert not h.can_undo and not h.can_redo
    h.reset()
    assert not h.states() and h.current is None


def test_duplicate_and_view_only_updates_preserve_redo_but_edit_branches():
    h = EditHistory()
    h.reset(_state('a'))
    h.record(_state('b'))
    assert h.undo(_restore)
    assert not h.record(_state('a'))
    assert not h.record(_state('a', view=1))
    assert not h.can_undo and h.can_redo
    assert h.redo(_restore) and h.undo(_restore)
    assert h.current == _state('a', view=1)
    edit = _state('a', view=1)
    edit[1]['presets']['mine'] = 1
    assert h.record(edit) and not h.can_redo
    assert h.undo(_restore) and h.redo(_restore) and h.current == edit


def test_rebasing_all_snapshots_skips_steps_that_became_identical():
    h = EditHistory()
    for value in ('a', 'b', 'c', 'd'):
        h.record(_state(value))
    assert h.undo(_restore) and h.undo(_restore)
    states = h.states()
    assert len(states) == 4 and states[-1] is h.current
    for layout, extras, _ in states:
        extras['presets']['other'] = 42
        if layout['layout'] != 'd':
            layout['layout'] = 'shared'
    assert not h.can_undo and not h.undo(_restore)
    assert h.can_redo and h.redo(_restore) and h.current[0]['layout'] == 'd'
    assert h.current[1]['presets'] == {'other': 42}
    assert h.undo(_restore) and not h.can_undo


def test_replay_is_local_and_does_not_record_callbacks_or_normalization():
    h, other = EditHistory(), EditHistory()
    h.reset(_state('a'))
    h.record(_state('b'))

    def restore(target):
        assert target == _state('a') and h.replaying
        assert not h.record(_state('intermediate'))
        assert not h.undo(_restore) and not h.redo(_restore)
        assert other.record(_state('independent'))
        return _state('normalized')

    assert h.undo(restore) and not h.replaying
    assert not h.record(_state('normalized'))
    assert h.redo(_restore) and h.current == _state('b')
    assert h.undo(_restore) and h.current == _state('normalized')


def test_failed_restore_keeps_cursor_and_releases_guard():
    h = EditHistory()
    h.reset(_state('a'))
    h.record(_state('b'))

    def fail(target):
        raise RuntimeError('restore failed')

    with pytest.raises(RuntimeError, match='restore failed'):
        h.undo(fail)
    assert not h.replaying and h.current == _state('b')
    # A session can also reject a restore by leaving the live layout unchanged.
    assert not h.undo(lambda target: _state('b'))
    assert h.can_undo and not h.can_redo and h.undo(_restore)


def _run_editor(tmp_path, scenario):
    result = subprocess.run(
        [sys.executable, '-c', _SETUP + scenario + _TEARDOWN],
        cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path), PYTHONIOENCODING='utf-8'),
        check=False, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]


_SETUP = r'''
from unittest.mock import patch
from PyQt6.QtCore import QPoint, QTimer
from PyQt6.QtGui import QDrag, QKeySequence, QShortcut
from PyQt6.QtWidgets import QApplication
from core import config
from ui.main_window import MainWindow

app = QApplication([])
cfg = config.default_hotkey_config()
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, panelDrag=False,
           showSlidersRGB=False, showSlidersVHSV=False, showSlidersHistory=True, showSvLockButton=True)
config.save_hotkey_config(cfg)
with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
    w = MainWindow()
    w.show()
    app.processEvents()
'''
_TEARDOWN = r'''
    w.finish_all_workspaces()
    for timer in w.findChildren(QTimer):
        timer.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''


def test_main_replay_guards_pending_changes_and_reopen(tmp_path):
    _run_editor(tmp_path, r'''
    e = w.open_workspace()
    assert not e.undo.isEnabled() and not e.redo.isEnabled()
    w.workspace_set_option('showSvLockButton', False)
    assert e.undo.isEnabled() and not e.redo.isEnabled()
    for flag in ('_workspace_dragging', '_workspace_restoring'):
        setattr(w, flag, True)
        e._undo()
        setattr(w, flag, False)
        assert not w.cfg['showSvLockButton'], flag
    with patch('ui.workspace_editor.is_panel_drag_active', return_value=True):
        e._undo()
        assert not w.cfg['showSvLockButton']
    e.undo.click()
    e.changed()
    assert w.cfg['showSvLockButton'] and not e.undo.isEnabled() and e.redo.isEnabled()
    assert len(e._history) == 1 and len(e.history_states()) == 2
    assert e.history_states()[-1] is e._history[-1]
    redo = next(s for s in e.findChildren(QShortcut) if s.key() == QKeySequence(QKeySequence.StandardKey.Redo))
    redo.activated.emit()
    assert not w.cfg['showSvLockButton'] and e.undo.isEnabled() and not e.redo.isEnabled()
    # A native change can land between timer ticks, even before a Redo.
    e._undo()
    w.cfg['historyRecordOnStroke'] = not w.cfg['historyRecordOnStroke']
    e._redo()
    assert w.cfg['showSvLockButton'] and e.undo.isEnabled() and not e.redo.isEnabled()
    e._undo()
    assert w.cfg['historyRecordOnStroke'] == cfg['historyRecordOnStroke']
    e.done.click()
    assert not e.history_states() and not e.redo.isEnabled()
    assert w.open_workspace() is e
    e._redo()
    assert len(e.history_states()) == 1 and not e.undo.isEnabled() and not e.redo.isEnabled()
''')


def test_parallel_edits_rebase_main_and_float_redo_and_refresh_controls(tmp_path):
    _run_editor(tmp_path, r'''
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from ui.workspace_float_pages import PRESETS_KEY
    main = w.open_workspace()
    w.workspace_set_option('showSvLockButton', False)
    main.undo.click()
    window = w.create_floating_workspace()
    e = w.editor_for(window)
    assert main.redo.isEnabled() and not e.redo.isEnabled()
    e.library._cards['sliders.rgb'].click()
    e.select(1)
    spacing = e._float_layout._spacing
    before = spacing.value()
    spacing.setValue(19)
    e.undo.click()
    assert spacing.value() == before and e.undo.isEnabled() and e.redo.isEnabled()
    # The other editor owns this preset, even on the two pending redo branches.
    neighbour = w.create_floating_workspace()
    other = w.editor_for(neighbour)
    other.library._cards['sliders.vhsv'].click()
    preset = other.session.workspace_float_snapshot()
    other.presets._add('other', preset)
    assert e.history_states()[-1][0]['spacing'] == before
    QTest.mouseClick(e.redo, Qt.MouseButton.LeftButton)
    e.changed()
    assert not e.redo.isEnabled() and main.redo.isEnabled()
    assert spacing.value() == 19 and window._workspace_options['spacing'] == 19
    assert w.cfg[PRESETS_KEY] == {'other': preset}
    other.done.click()
    QTest.mouseClick(main.redo, Qt.MouseButton.LeftButton)
    assert main.undo.isEnabled() and not main.redo.isEnabled()
    assert not w.cfg['showSvLockButton'] and w.editor_for(window) is e
    assert w.floating_windows()['sliders.vhsv'] is neighbour
    assert window._workspace_options['spacing'] == 19
    e._undo()
    e._undo()
    assert not window.panel_ids and not e.undo.isEnabled() and e.redo.isEnabled()
    e.redo.click()
    assert window.panel_ids == ('sliders.rgb',) and e.undo.isEnabled() and e.redo.isEnabled()
    spacing.setValue(17)
    assert not e.redo.isEnabled()
    e.redo.click()
    assert spacing.value() == 17
''')


@pytest.mark.parametrize('scale', ['1', '1.25', '1.5', '2'])
def test_history_buttons_keep_title_draggable_and_library_two_columns(tmp_path, monkeypatch, scale):
    monkeypatch.setenv('QT_SCALE_FACTOR', scale)
    _run_editor(tmp_path, r'''
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from core import i18n
    from ui.theme_contrast import blend_colors

    i18n.set_language('en')
    main = w.open_workspace()
    window = w.create_floating_workspace()
    local = w.editor_for(window)
    local.library._cards['sliders.rgb'].click()
    window.setWindowTitle('Long floating workspace title for the RGB slider panel')
    w.workspace_set_option('showSvLockButton', False)
    main.undo.click()
    for lang, labels in [('en', ('Undo', 'Redo')), ('zh', ('撤销', '重做'))]:
        i18n.set_language(lang)
        for mode, ui_scale in (('white', 100), ('black', 150)):
            w.cfg.update({'ui-theme': mode, 'uiScale': ui_scale})
            w.refresh_effective_appearance()
            app.processEvents()
            app.processEvents()
            for e in (main, local):
                assert (e.undo.text(), e.redo.text()) == labels
                for b in (e.undo, e.redo):
                    assert b.accessibleName() == b.text() and b.text() in b.toolTip()
                    assert e.childAt(b.geometry().center()) is b
                assert e.width() == 330, (lang, mode, e.width())
                assert all(b.fontMetrics().horizontalAdvance(b.text()) <= b.width() for b in e.nav_buttons)
                assert e.title.width() >= 72 and e.title.cursor().shape() == Qt.CursorShape.SizeAllCursor
                assert e.title.fontMetrics().horizontalAdvance(e.title.text()) <= e.title.contentsRect().width()
                assert e.title.toolTip() == e.windowTitle()
                right = e.title.geometry().right()
                for b in (e.undo, e.redo, e.cancel, e.done):
                    assert b.isVisible() and b.focusPolicy() == Qt.FocusPolicy.NoFocus
                    assert b.x() == right + 2 and e.rect().contains(b.geometry())
                    assert b.width() >= max(32, b.fontMetrics().horizontalAdvance(b.text()))
                    right = b.geometry().right()
                enabled, disabled = (e.redo, e.undo) if e is main else (e.undo, e.redo)
                assert enabled.isEnabled() and not disabled.isEnabled()
                bar, ink = e._chrome.bar_bg, e._chrome.bar_text
                assert enabled.palette().buttonText().color().name() == ink
                assert disabled.palette().buttonText().color().name() == blend_colors(bar, ink, .42)
                first, second = list(e.library._cards.values())[:2]
                assert first.y() == second.y() and first.geometry().right() < second.x()
                assert abs(first.width() - second.width()) <= 1
    for e in (main, local):
        label = e.title
        start = label.rect().center()
        before = e.pos()
        QTest.mousePress(label, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(label, start + QPoint(8, 4))
        QTest.mouseRelease(label, Qt.MouseButton.LeftButton, pos=start)
        assert e.pos() != before and e._drag_origin is None
''')


@pytest.mark.parametrize('dispose', [False, True])
def test_float_drop_does_not_commit_to_reopened_editor(tmp_path, dispose):
    _run_editor(tmp_path, f'    dispose = {dispose}\n' + r'''
    from PyQt6.QtCore import QEvent
    assert w.float_panel('history', position=QPoint(300, 50))
    window = w.floating_windows()['history']
    e = w.open_workspace(window)
    def reopen(drag, action):
        e._landing = ('history', 'bottom')
        w.finish_workspace(window)
        if dispose:
            app.sendPostedEvents(e, QEvent.Type.DeferredDelete)
        assert w.open_workspace(window) is not e
        return action
    with patch.object(QDrag, 'exec', reopen), patch.object(e.session, 'workspace_float_apply') as apply:
        e._drag_float('sliders.rgb', QPoint())
        apply.assert_not_called()
    assert window.panel_ids == ('history',) and not e.session._workspace_dragging
''')


def test_workspace_reset_restores_pre_edit_state_for_main_and_float(tmp_path):
    _run_editor(tmp_path, r'''
    from ui.panels import registry, store, tree

    # Set up a custom pre-edit tabbed arrangement before entering edit mode.
    w.cfg.update(showSlidersRGB=True, showSlidersVHSV=True, showSlidersLAB=True,
                 showSlidersHistory=True, showSlidersHSL=False, showSlidersOKLab=False,
                 panelTopGap=9)
    custom_tree = tree.Tabs((), 0, (
        (registry.HISTORY, registry.slider_panel_id('RGB')),
        (registry.slider_panel_id('VHSV'), registry.slider_panel_id('LAB')),
    ))
    store.save_into(w.cfg, custom_tree, w.arrangement_seed())
    config.save_hotkey_config(w.cfg)
    w.refresh_slider_visibility_and_order()
    app.processEvents()
    before_tree = w.panel_host.tree()
    assert isinstance(before_tree, tree.Tabs)
    assert before_tree.pages[0] == (registry.HISTORY, registry.slider_panel_id('RGB'))
    assert before_tree.pages[1][:2] == (registry.slider_panel_id('VHSV'), registry.slider_panel_id('LAB'))

    # Enter main workspace editor: reset starts disabled.
    editor = w.open_workspace()
    editor.select(1)
    layout_page = editor.pages.currentWidget()
    reset_btn = layout_page.btn_reset_panel_layout
    assert not reset_btn.isEnabled()
    assert not w.can_reset_workspace_edits()

    # Make several edits: alter layout, hide a panel, change spacing.
    w.workspace_set_option('panelTopGap', 15)
    w.workspace_hide(registry.slider_panel_id('RGB'))
    w.save_panel_layout(tree.Split(tree.VERTICAL, (tree.Leaf(registry.HISTORY),)))
    w.panel_host.set_tree(tree.Split(tree.VERTICAL, (tree.Leaf(registry.HISTORY),)))
    editor.changed()
    app.processEvents()
    assert reset_btn.isEnabled()
    assert w.cfg['panelTopGap'] == 15
    assert w.panel_host.tree() != before_tree

    # Clicking reset restores exact pre-edit state, stays in edit mode, and is undoable.
    reset_btn.click()
    app.processEvents()
    assert w._main_workspace_open and w.cfg['panelDrag'] is True
    assert w.cfg['panelTopGap'] == 9
    assert w.cfg['showSlidersRGB'] is True
    assert w.panel_host.tree() == before_tree
    assert not reset_btn.isEnabled()
    assert editor.undo.isEnabled()

    # Undo brings the pre-reset edits back, and reset works again.
    editor.undo.click()
    app.processEvents()
    assert w.cfg['panelTopGap'] == 15
    assert reset_btn.isEnabled()
    reset_btn.click()
    app.processEvents()
    assert w.cfg['panelTopGap'] == 9 and w.panel_host.tree() == before_tree
    w.finish_workspace()

    # Floating window edit session: create a float, finish it, then edit and reset.
    fw = w.create_floating_workspace()
    fe = w.editor_for(fw)
    fe.library._cards['sliders.hsl'].click()
    fe.library._cards['sliders.oklab'].click()
    w.finish_workspace(fw)
    app.processEvents()
    assert set(fw.panel_ids) == {'sliders.hsl', 'sliders.oklab'}
    initial_spacing = fw.panel_host._stack_spacing

    # Re-open float editor AND main editor in parallel.
    main_ed = w.open_workspace()
    main_ed.select(1)
    main_reset = main_ed.pages.currentWidget().btn_reset_panel_layout
    w.workspace_set_option('panelTopGap', 18)
    assert main_reset.isEnabled()

    fe2 = w.open_workspace(fw)
    fe2.select(1)
    float_reset = fe2._float_layout.btn_reset_layout
    assert not float_reset.isEnabled()
    fe2.session.workspace_float_layout('tabs', True)
    fe2.session.workspace_float_layout('spacing', 22)
    app.processEvents()
    assert float_reset.isEnabled()
    assert isinstance(fw.tree(), tree.Tabs)

    # Resetting float restores its pre-edit state, stays in edit mode, and is undoable.
    float_reset.click()
    app.processEvents()
    assert w.editor_for(fw) is fe2
    assert not isinstance(fw.tree(), tree.Tabs)
    assert fw.panel_host._stack_spacing == initial_spacing
    assert not float_reset.isEnabled()
    assert fe2.undo.isEnabled()

    # Undo edit on float, commit float, then reset main: float commit survives!
    fe2.undo.click()
    app.processEvents()
    assert isinstance(fw.tree(), tree.Tabs)
    w.finish_workspace(fw)
    app.processEvents()

    main_reset.click()
    app.processEvents()
    assert w.cfg['panelTopGap'] == 9
    assert isinstance(fw.tree(), tree.Tabs)
    w.dock_all_floating_panels()
''')
