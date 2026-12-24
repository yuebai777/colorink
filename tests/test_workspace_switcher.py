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


def test_flipped_app_workspace_keeps_binding_and_removes_wheel_permanently(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import layout_codec
    editor.done.click()
    settle()
    csp_snap = layout_codec.capture(w.cfg)
    csp_snap.update(
        wheelModuleTabs=['hsv', 'lch'],
        colorSpaceModule='lch',
        workspaceView='lab',
        workspaceFlips=[{'name': '取色', 'front': ['wheel.hsv'], 'back': ['oklab.visualizer'], 'flipped': True}],
    )
    w.cfg['workspacePresets'] = {'CSP': csp_snap}
    w.cfg['workspaceByApp'] = {'csp': 'custom:CSP'}
    w._workspace_foreground_app = 'csp'
    w._workspace_pending_app = None
    w.schedule_app_workspace('csp')
    w._workspace_switch_timer.stop()
    w._apply_app_workspace()
    settle()
    assert w.stack.currentIndex() == 1
    assert w.picker_tab_bar.tab_keys() == ['oklab']
    # Flip once during normal painting; editor must still recognize custom:CSP.
    w.workspace_flip(0)
    settle()
    assert w.stack.currentIndex() == 0
    assert w.picker_tab_bar.tab_keys() == ['hsv', 'lch']
    w.open_workspace()
    settle()
    bar = editor.switcher
    assert bar.session.app == 'csp'
    assert bar.session.key == 'custom:CSP'
    assert w.workspace_hide('wheel.lch')
    settle()
    bar.save.click()
    settle()
    editor.done.click()
    settle()
    assert w.cfg['workspacePresets']['CSP']['wheelModuleTabs'] == ['hsv']
    assert w.cfg['workspaceByApp']['csp'] == 'custom:CSP'
    assert list(w.cfg['workspacePresets']) == ['CSP']
    assert w._workspace_pending_app == 'csp'
    # Subsequent foreground ticks and flips must not resurrect LCH.
    for _ in range(5):
        w.schedule_app_workspace('csp')
        if w._workspace_switch_timer.isActive():
            w._workspace_switch_timer.stop()
            w._apply_app_workspace()
        w.workspace_flip(0)
        settle()
        assert 'lch' not in w.cfg['wheelModuleTabs']
        assert 'lch' not in w.picker_tab_bar.tab_keys()
''')


def test_general_workspace_edit_not_clobbered_by_same_foreground_app_and_structural_mismatch_stays_general(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import layout_codec
    editor.done.click()
    settle()
    csp_snap = layout_codec.capture(w.cfg)
    csp_snap.update(
        wheelModuleTabs=['hsv', 'lch'],
        colorSpaceModule='hsv',
        workspaceView='wheel',
    )
    w.cfg['workspacePresets'] = {'CSP': csp_snap}
    w.cfg['workspaceByApp'] = {'csp': 'custom:CSP'}
    w._workspace_foreground_app = 'csp'
    w._workspace_pending_app = 'csp'
    w._workspace_loaded_app = 'csp'
    w.open_workspace()
    settle()
    bar = editor.switcher
    bar.switch(None)
    settle()
    bar.select_preset('builtin:minimal')
    settle()
    assert not w.workspace_visible(history)
    bar.save.click()
    settle()
    editor.done.click()
    settle()
    assert w._workspace_pending_app == 'csp'
    w._workspace_switch_timer.stop() if hasattr(w, '_workspace_switch_timer') else None
    w.schedule_app_workspace('csp')
    assert not (hasattr(w, '_workspace_switch_timer') and w._workspace_switch_timer.isActive())
    assert not w.workspace_visible(history)
    # Reopening while live layout structurally differs from custom:CSP stays General.
    w._workspace_loaded_app = None
    w._workspace_foreground_app = 'csp'
    w.open_workspace()
    settle()
    assert bar.session.app is None and bar.session.key is None
    editor.done.click()
    settle()
    # Switching to another app and back to CSP still triggers auto-switch normally.
    w.schedule_app_workspace('sai')
    assert w._workspace_switch_timer.isActive()
    w._workspace_switch_timer.stop()
    w._apply_app_workspace()
    w.schedule_app_workspace('csp')
    assert w._workspace_switch_timer.isActive()
    w._workspace_switch_timer.stop()
    w._apply_app_workspace()
    assert w.cfg['wheelModuleTabs'] == ['hsv', 'lch']
''')


def test_workspace_preset_saves_and_restores_window_position_and_size(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import layout_codec
    from ui.workspace_presets import presets_by_id
    bar = editor.switcher
    bar.switch('csp')
    settle()
    # Hide two slider groups so manual tall height 760 sits clearly above required height.
    w.workspace_toggle('sliders.oklab')
    w.workspace_toggle('sliders.oklch')
    settle()
    # Set CSP geometry while edit grips are visible; height must not bake grip overhead.
    w.move(140, 90)
    w._user_logical_width = 380
    w.resize(380, w.height())
    w.update_geometries()
    w._adjust_content_height()
    w._last_auto_height = getattr(w, '_last_required_height', w.height())
    w._manual_height_override = True
    w._user_manual_height = 760
    w.resize(380, 760)
    settle()
    assert w._manual_height_override and w.height() == 760
    editor.changed()
    bar.save.click()
    settle()
    csp_key = w.cfg['workspaceByApp']['csp']
    csp_saved = presets_by_id(w.cfg)[csp_key]
    assert csp_saved['windowRect'] == [140, 90, 380, 760], csp_saved.get('windowRect')
    assert layout_codec.WINDOW_RECT_KEY not in config.load_hotkey_config()
    # Configure SAI 2 with a different position, narrower width, and auto height.
    bar.switch('sai')
    settle()
    w.move(420, 180)
    w._user_logical_width = 300
    w._manual_height_override = False
    w._user_manual_height = None
    w.resize(300, w.height())
    w.update_geometries()
    w._adjust_content_height()
    settle()
    sai_expected_h = w.main_window_rect()[3]
    editor.changed()
    bar.save.click()
    settle()
    sai_key = w.cfg['workspaceByApp']['sai']
    sai_saved = presets_by_id(w.cfg)[sai_key]
    assert sai_saved['windowRect'][:3] == [420, 180, 300]
    assert sai_saved['windowRect'][3] == sai_expected_h
    editor.done.click()
    settle()
    # Grip overhead subtraction matches the real closed-editor auto height to the pixel.
    assert w.height() == sai_expected_h, (w.height(), sai_expected_h)
    # App auto-switch restores both geometry and window-config.json.
    for app_id, expected in (('csp', [140, 90, 380, 760]), ('sai', sai_saved['windowRect'])):
        w.schedule_app_workspace(app_id)
        w._workspace_switch_timer.stop()
        w._apply_app_workspace()
        settle()
        assert (w.x(), w.y()) == (expected[0], expected[1]), (app_id, w.pos(), expected)
        assert w.width() == expected[2], (app_id, w.width(), expected)
        if app_id == 'csp':
            assert w.height() == 760
        win_cfg = config.load_window_config()
        assert win_cfg['x'] == expected[0] and win_cfg['y'] == expected[1]
        assert win_cfg['width'] == expected[2]
    # Side-docked wheel width must not be double-counted in windowRect.
    w.open_workspace()
    settle()
    bar.switch('csp')
    settle()
    tile_wheel('wheel.rgb')
    settle()
    extra = w.picker_drop.extra_side_width()
    assert extra > 0
    docked_rect = w.main_window_rect()
    assert docked_rect[2] == w._user_logical_width - extra
    editor.changed()
    bar.save.click()
    settle()
    bar.switch('sai')
    settle()
    assert w.picker_drop.extra_side_width() == 0
    bar.switch('csp')
    settle()
    assert w.picker_drop.extra_side_width() == extra
    assert w.width() == docked_rect[2] + extra
    # Built-in preset without windowRect leaves position and centre width untouched and still marks active.
    from ui.window.placements import undocked_width
    pos_before = w.pos()
    centre_before = undocked_width(w, w.width())
    bar.select_preset('builtin:minimal')
    settle()
    assert w.pos() == pos_before and undocked_width(w, w.width()) == centre_before
    editor.select(2)
    settle()
    from PyQt6.QtWidgets import QToolButton
    assert editor.presets.findChild(QToolButton, 'builtin:minimal').property('active')
    editor.done.click()
    settle()
''')


def test_workspace_window_rect_guards_locks_popup_clamping_and_edit_undo(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import layout_codec
    from ui.window.popup_mixin import MAIN_POPUP_TARGET, _PopupState
    bar = editor.switcher
    bar.switch('csp')
    settle()
    w.move(110, 80)
    w._user_logical_width = 340
    w._manual_height_override = True
    w._user_manual_height = 680
    w.resize(340, 680)
    settle()
    editor.changed()
    bar.save.click()
    settle()
    editor.done.click()
    settle()
    # Off-screen coordinates clamp back inside availableGeometry().
    off_snap = layout_codec.capture(w.cfg)
    off_snap['windowRect'] = [9999, 9999, 340, 620]
    w.workspace_apply(off_snap)
    settle()
    ag = w.screen().availableGeometry()
    assert ag.left() <= w.x() <= max(ag.left(), ag.right() - w.width() + 1)
    assert ag.top() <= w.y() <= max(ag.top(), ag.bottom() - w.height() + 1)
    # Position lock prevents moving.
    w.move(100, 70)
    w.cfg['lockWindowPosition'] = True
    pos_locked = w.pos()
    moved_snap = layout_codec.capture(w.cfg)
    moved_snap['windowRect'] = [320, 210, 340, 620]
    w.workspace_apply(moved_snap)
    settle()
    assert w.pos() == pos_locked
    w.cfg['lockWindowPosition'] = False
    # Size lock prevents resizing width/manual height.
    w.cfg['lockWindowSize'] = True
    size_locked = w.size()
    sized_snap = layout_codec.capture(w.cfg)
    sized_snap['windowRect'] = [120, 90, 420, 740]
    w.workspace_apply(sized_snap)
    settle()
    assert w.size() == size_locked
    w.cfg['lockWindowSize'] = False
    # Active popup captures and updates orig_pos instead of yanking the window.
    w._active_popup = _PopupState(target_id=MAIN_POPUP_TARGET, window=w, orig_pos=QPoint(60, 70))
    w.move(300, 300)
    assert w.main_window_rect()[:2] == [60, 70]
    pop_snap = layout_codec.capture(w.cfg)
    pop_snap['windowRect'] = [180, 120, 320, 500]
    w.workspace_apply(pop_snap)
    settle()
    assert w.pos() == QPoint(300, 300)
    assert w._active_popup.orig_pos == QPoint(180, 120)
    w._active_popup = None
    # Normal-use drag does not detach app workspace binding.
    csp_key = w.cfg['workspaceByApp']['csp']
    w.workspace_apply(w.cfg['workspacePresets'][csp_key[7:]])
    settle()
    w.move(260, 160)
    w._workspace_loaded_app = None
    w._workspace_foreground_app = 'csp'
    pre_edit_pos, pre_edit_size = w.pos(), w.size()
    w.open_workspace()
    settle()
    assert bar.session.app == 'csp' and bar.session.key == csp_key
    assert not w.can_reset_workspace_edits() and not editor.undo.isEnabled()
    # Edit-mode move and resize participate in Undo and Cancel.
    edit_pos = w.pos()
    w.move(310, 200)
    editor.changed()
    settle()
    assert editor.undo.isEnabled() and w.can_reset_workspace_edits()
    editor.undo.click()
    settle()
    assert w.pos() == edit_pos
    w.move(350, 220)
    w._user_logical_width = 400
    w._last_auto_height = getattr(w, '_last_required_height', w.height())
    w._manual_height_override = True
    w._user_manual_height = 720
    w.resize(400, 720)
    editor.changed()
    settle()
    editor.cancel.click()
    settle()
    assert w.pos() == pre_edit_pos and w.size() == pre_edit_size
''')
