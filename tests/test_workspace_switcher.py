"""Switch software on the live canvas, including unsaved edits and shared presets."""

from tests.test_workspace_drop import _run


def test_compact_app_strip_scrolls_without_selecting_or_moving_more(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtGui import QWheelEvent
    from ui.workspace_drafts import APP_NAMES
    bar = editor.switcher
    bar.switch('ps')
    settle()
    strip = bar.strip
    viewport = strip.viewport()
    scroll = strip.horizontalScrollBar()
    def visible(button):
        return viewport.rect().contains(button.geometry().translated(strip.widget().pos()))
    for key, name in APP_NAMES.items():
        b = bar.buttons[key]
        assert b.isVisible()
        if key == 'ps':
            assert visible(b) and b.width() > b.height() and b.text() == name
        else:
            assert b.width() == b.height() and not b.text()
        assert name in b.toolTip() and b.accessibleName() == name
    assert visible(bar.expand) and visible(bar.buttons['sai'])
    strip.setFixedWidth(195)
    settle()
    assert scroll.maximum() > 0
    anchor = bar.more.mapToGlobal(QPoint())
    before = w._workspace_state()
    def wheel(target, delta=QPoint(), pixel=QPoint()):
        pos = target.rect().center()
        app.sendEvent(target, QWheelEvent(QPointF(pos), QPointF(target.mapToGlobal(pos)),
                      pixel, delta, Qt.MouseButton.NoButton,
                      Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
        settle()
    wheel(bar.buttons['ps'], QPoint(0, -120))
    assert scroll.value() > 0
    wheel(viewport, QPoint(0, -1200))
    assert scroll.value() == scroll.maximum() and visible(bar.buttons['photocraft'])
    wheel(viewport, pixel=QPoint(15, 0))
    assert scroll.value() == scroll.maximum() - 15
    wheel(viewport, QPoint(1200, 0))
    assert scroll.value() == 0 and bar.session.app == 'ps'
    assert w._workspace_state() == before and bar.more.mapToGlobal(QPoint()) == anchor
    from PyQt6.QtWidgets import QMenu
    def select_photo(menu, *args):
        next(action for action in menu.actions() if action.text() == 'PhotoCraft').trigger()
    with patch.object(QMenu, 'exec', select_photo):
        bar.more.click()
    settle()
    assert visible(bar.buttons['photocraft']) and visible(bar.expand)
    assert bar.buttons['photocraft'].text() == 'PhotoCraft'
    assert not bar.buttons['ps'].text() and bar.buttons['ps'].width() == bar.buttons['ps'].height()
    assert bar.more.mapToGlobal(QPoint()) == anchor
    bar.general.click()
    settle()
    assert bar.session.app is None and visible(bar.general) and visible(bar.expand)
''')


def test_switch_drafts_and_save_without_leaving_editor(tmp_path):
    _run(tmp_path, r'''
    bar = editor.switcher
    assert bar.isVisible() and editor.nav_buttons[2].isHidden()
    editor.select(1)
    page = editor.pages.currentWidget()
    bar.buttons['ps'].click()
    w.workspace_toggle(rgb)
    bar.buttons['csp'].click()
    assert not w.workspace_visible(rgb) and not editor.undo.isEnabled()
    w.workspace_toggle(history)
    bar.buttons['ps'].click()
    assert editor.pages.currentWidget() == page and w.workspace_visible(rgb)
    assert w.workspace_visible(history)
    editor.undo.click()
    assert not w.workspace_visible(rgb)
    editor.redo.click()
    assert w.workspace_visible(rgb)
    bar.expand.click()
    settle()
    assert bar.drawer.isVisible() and editor.screen().availableGeometry().contains(editor.frameGeometry())
    bar.save.click()
    key = w.cfg['workspaceByApp']['ps']
    assert key.startswith('custom:')
    bar.buttons['csp'].click()
    assert not w.workspace_visible(history) and not w.workspace_visible(rgb)
    editor.done.click()
    saved = config.load_hotkey_config()
    from ui.workspace_presets import presets_by_id
    presets = presets_by_id(saved)
    assert presets[key]['showSlidersRGB']
    assert not presets[saved['workspaceByApp']['csp']]['showSlidersHistory']
    w.open_workspace()
    bar.buttons['ps'].click()
    assert w.workspace_visible(rgb)
    w.workspace_toggle(rgb)
    bar.save.click()
    w.workspace_toggle(history)
    editor.cancel.click()
    saved = config.load_hotkey_config()
    assert not presets_by_id(saved)[key]['showSlidersRGB']
    assert presets_by_id(saved)[key]['showSlidersHistory']
''')


def test_shared_and_builtin_presets_and_cancel(tmp_path):
    _run(tmp_path, r'''
    from ui.workspace_presets import presets_by_id
    editor.done.click()
    original = presets_by_id(w.cfg)['builtin:classic']
    w.cfg.update(workspaceByApp={'ps':'custom:Study','csp':'custom:Study','sai':'builtin:minimal'},
                 workspacePresets={'Study':original})
    w.open_workspace()
    bar = editor.switcher
    bar.buttons['ps'].click()
    assert w.workspace_visible(rgb)
    w.workspace_toggle(rgb)
    bar.buttons['sai'].click()
    assert not w.workspace_visible(history)
    w.workspace_toggle(history)
    editor.done.click()
    saved = config.load_hotkey_config()
    keys = saved['workspaceByApp']
    assert keys['ps'] != keys['csp'] == 'custom:Study'
    assert keys['sai'].startswith('custom:')
    assert saved['workspacePresets']['Study'] == original
    w.open_workspace()
    bar.buttons['ps'].click()
    w.workspace_toggle(history)
    bar.buttons['csp'].click()
    w.workspace_toggle(rgb)
    editor.cancel.click()
    for cfg in (config.load_hotkey_config(), w.cfg, w.settings_sidebar.cfg):
        assert cfg['workspaceByApp'] == keys and cfg['workspacePresets'] == saved['workspacePresets']
''')


def test_gallery_preserves_each_preset_and_unsaved_draft(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtWidgets import QToolButton
    from ui.workspace_presets import presets_by_id
    bar = editor.switcher
    bar.buttons['ps'].click()
    bar.expand.click()
    w.workspace_toggle(rgb)
    settle()
    def pick(key):
        next(tile for tile in bar.tiles if tile.isVisible() and tile.property('presetId') == key).click()
        settle()
    pick('builtin:minimal')
    assert not w.workspace_visible(history)
    w.workspace_toggle(history)
    pick(None)
    assert w.workspace_visible(rgb)
    pick('builtin:minimal')
    assert w.workspace_visible(history) and not w.workspace_visible(rgb)
    with patch('ui.workspace_presets.QInputDialog.getText', return_value=('Line art', True)):
        bar.save_as.click()
    assert w.cfg['workspaceByApp']['ps'] == 'custom:Line art'
    bar.all.click()
    assert editor.pages.currentWidget() is editor.presets and not bar.drawer.isVisible()
    editor.presets.findChild(QToolButton, 'builtin:mixing').click()
    assert w.workspace_visible('mixer')
    editor.select(0)
    bar.buttons['csp'].click()
    bar.buttons['ps'].click()
    assert w.workspace_visible('mixer')
    editor.done.click()
    saved = config.load_hotkey_config()
    assert saved['workspaceByApp']['ps'] == 'builtin:mixing'
    assert saved['workspaceRecentPresets']['ps'][0] == 'builtin:mixing'
    assert 'custom:Line art' in saved['workspaceRecentPresets']['ps']
    assert presets_by_id(saved)['custom:Line art']['showSlidersHistory']
    w.open_workspace()
    bar.expand.click()
    assert any(t.property('presetId') == 'custom:Line art' for t in bar.tiles)
''')


def test_software_switch_preserves_float_and_resumes_foreground_tracking(tmp_path):
    _run(tmp_path, r'''
    bar = editor.switcher
    bar.switch('photocraft')
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    local.library._cards['wheel.hls'].click()
    settle()
    bar.switch('udm')
    assert not w.workspace_floating('wheel.hls')
    bar.switch('photocraft')
    assert w.workspace_floating('wheel.hls')
    w.schedule_app_workspace('udm')
    w._apply_app_workspace()
    assert w.workspace_floating('wheel.hls')
    bar.switch('udm')
    bar.select_preset('builtin:minimal')
    bar.switch('photocraft')
    editor.done.click()
    assert 'photocraft' in w.cfg['workspaceByApp']
    w._workspace_switch_timer.stop()
    w._apply_app_workspace()
    assert not w.workspace_floating('wheel.hls') and not w.workspace_visible(history)
    w.open_workspace()
    assert bar.buttons['udm'].isChecked()
''')


def test_keyboard_save_and_reset_apply_to_current_draft(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtTest import QTest
    bar = editor.switcher
    assert bar.general.isVisible()
    bar.switch('ps')
    w.workspace_toggle(rgb)
    bar.switch('csp')
    bar.select_preset('builtin:minimal')
    editor.select(1)
    w.workspace_toggle(history)
    assert w.reset_workspace_edits()
    assert not w.workspace_visible(history)
    editor.undo.click()
    assert w.workspace_visible(history)
    editor.activateWindow()
    settle()
    QTest.keyClick(editor, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert config.load_hotkey_config()['workspaceByApp']['csp'].startswith('custom:')
    bar.switch('ps')
    assert w.workspace_visible(rgb)
    editor.done.click()
    w.open_workspace()
    assert bar.buttons['ps'].isChecked()
    w.workspace_toggle(rgb)
    bar.save.click()
    w.workspace_toggle(history)
    editor.cancel.click()
    assert not w.workspace_visible(rgb) and w.workspace_visible(history)
''')
