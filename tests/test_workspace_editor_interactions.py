"""Interactions across the editor, the actual picker and independent windows."""

from tests.test_workspace_drop import _run


def test_closing_float_during_face_drag_releases_the_gesture(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QPushButton
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    local.library._cards['wheel.hls'].click()
    local.select(3)
    local.flips.create.click()
    settle()
    board = local.flips.board
    title = board.findChild(QPushButton, 'groupName')
    def close_during_drag(drag, action):
        assert is_panel_drag_active()
        local.done.click()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        return ignore
    with patch.object(QDrag, 'exec', close_during_drag):
        board.drag(title, title.rect().center())
    assert not is_panel_drag_active() and w.editor_for(win) is None
''')


def test_global_options_only_offer_pages_available_to_the_shared_picker(tmp_path):
    _run(tmp_path, r'''
    drag('wheel.rgb', w.stack, w.stack.rect().center())
    editor.customize('wheel.hsv')
    editor.switch.click()
    page = editor.pages.currentWidget()
    def check_option(combo, buttons, key, available):
        assert combo.model().item(combo.findData(key)).isEnabled() == available, key
        assert buttons[key].isEnabled() == available, key
        if not available:
            assert not buttons[key].isChecked() and buttons[key].toolTip()

    check_option(page.combo_module, page.wheel_tab_checks, 'rgb', False)
    editor.undo.click()
    settle()
    check_option(page.combo_module, page.wheel_tab_checks, 'rgb', True)
    editor.redo.click()
    settle()
    check_option(page.combo_module, page.wheel_tab_checks, 'rgb', False)
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    local.library._cards['wheel.hls'].click()
    settle()
    check_option(page.combo_module, page.wheel_tab_checks, 'hls', False)
    for key in ('vhsv', 'lch', 'hsv'):
        page.wheel_tab_checks[key].click()
        settle()
    assert page.wheel_tab_checks['hsv'].isChecked()
    assert w._wheel_visible_keys() == ['hsv']
    assert 'hls' in w.cfg['wheelModuleTabs'], 'retain the return slot'
    local.library._cards['wheel.hls'].click()
    settle()
    check_option(page.combo_module, page.wheel_tab_checks, 'hls', False)
    local.done.click()
    settle()
    check_option(page.combo_module, page.wheel_tab_checks, 'hls', True)
    assert page.wheel_tab_checks['hls'].isChecked()

    w.workspace_set_option('labVisualizerTabs', ['lab', 'oklab'])
    drag(registry.OKLAB_FLOAT_ID, host, above(host, history))
    editor.customize(registry.LAB_FLOAT_ID)
    editor.switch.click()
    lab = editor.pages.currentWidget()
    check_option(lab.combo_viz_mode, lab.lab_tab_checks, 'oklab', False)
    lab.lab_tab_checks['lab'].click()
    assert lab.lab_tab_checks['lab'].isChecked()
''')


def test_preset_highlight_follows_live_canvas_and_view_changes(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtWidgets import QToolButton
    editor.select(2)
    presets = editor.presets
    presets._add('drawing', presets._current_snapshot())
    settle()
    def current_card():
        return presets.findChild(QToolButton, 'custom:drawing')
    card = current_card()
    assert card.property('active')
    depth = len(editor._history)
    w.toggle_picker_mode()
    editor.changed()
    assert not card.property('active') and len(editor._history) == depth
    w.toggle_picker_mode()
    editor.changed()
    assert card.property('active')
    w.workspace_toggle(history)
    settle()
    assert current_card() is card and not card.property('active')
    editor.undo.click()
    settle()
    assert current_card().property('active')
''')


def test_scrolling_past_app_bindings_does_not_change_the_next_workspace(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtGui import QWheelEvent
    editor.select(2)
    settle()
    for combo in (editor.app, editor.assignment):
        before = combo.currentData()
        pos = combo.rect().center()
        app.sendEvent(combo, QWheelEvent(QPointF(pos), QPointF(combo.mapToGlobal(pos)),
                      QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                      Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
        assert combo.currentData() == before
    assert not w.cfg.get('workspaceByApp') and not editor.undo.isEnabled()
''')


def test_float_spacing_ignores_scrolling_and_records_typed_value_as_one_edit(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtTest import QTest
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    local.library._cards['wheel.hls'].click()
    local.select(1)
    settle()
    spin = local._float_layout._spacing
    before = spin.value()
    depth = len(local._history)
    pos = spin.rect().center()
    app.sendEvent(spin, QWheelEvent(QPointF(pos), QPointF(spin.mapToGlobal(pos)),
                  QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
                  Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    assert spin.value() == before and len(local._history) == depth
    spin.setFocus()
    spin.selectAll()
    QTest.keyClicks(spin, '17')
    QTest.keyClick(spin, Qt.Key.Key_Return)
    settle()
    assert win._workspace_options['spacing'] == 17 and len(local._history) == depth + 1
    local.undo.click()
    settle()
    assert spin.value() == before and win._workspace_options['spacing'] == before
''')


def test_switch_language_in_place_preserves_target_filter_and_history(tmp_path):
    _run(tmp_path, r'''
    from core import i18n
    from PyQt6.QtWidgets import QLabel
    i18n.set_language('zh')
    editor.select(1)
    editor.select(0)
    editor.library._filters['tools'].click()
    editor.customize('wheel.hls')
    editor.switch.click()
    page = editor.pages.currentWidget()
    i18n.set_language('en')
    settle()
    assert editor.pages.currentWidget() is page
    assert editor.caption.text() == 'Picker · Global' and editor.switch.text() == 'Elements'
    editor.switch.click()
    assert editor.caption.text() == 'HLS Wheel'
    editor.back.click()
    assert editor.library._filters['tools'].isChecked()
    editor.select(1)
    assert not any('\u4e00' <= ch <= '\u9fff' for label in editor.pages.currentWidget().findChildren(QLabel)
                   for ch in label.text()), 'cached layout page still contains untranslated labels'
    before = editor.hint.text()
    i18n.set_language('zh')
    settle()
    assert editor.hint.text() != before
    assert not editor.undo.isEnabled()
''')


def test_editor_drag_keeps_actions_on_screen_and_double_click_reattaches(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtTest import QTest
    label = editor.title
    home = editor.pos()
    area = editor.screen().availableGeometry()
    def move_title(button, point):
        QTest.mousePress(label, button, pos=label.rect().center())
        QTest.mouseMove(label, label.mapFromGlobal(point))
        QTest.mouseRelease(label, button, pos=label.rect().center())
        settle()
    move_title(Qt.MouseButton.RightButton, area.center())
    assert editor.pos() == home and not editor._manual_position
    move_title(Qt.MouseButton.LeftButton, area.bottomRight())
    assert editor._manual_position and area.contains(editor.frameGeometry())
    QTest.mouseDClick(label, Qt.MouseButton.LeftButton, pos=label.rect().center())
    settle()
    assert editor.pos() == home and not editor._manual_position
    assert not editor.undo.isEnabled()
''')
