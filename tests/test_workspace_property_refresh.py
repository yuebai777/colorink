"""Open picker options follow live tabs without retargeting the edited card."""

from tests.test_workspace_drop import _run


def test_explicit_global_options_follow_space_and_scroll_before_save(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtTest import QSignalSpy, QTest

    bar = w.picker_tab_bar
    editor.library._cards['wheel.hsv'].edit.click()
    assert 'HSV' in editor.caption.text()
    assert '共用设置' not in editor.caption.text() and 'Shared' not in editor.caption.text()
    assert editor.switch.text() in ('全局参数', 'Global options')
    editor.switch.click()
    assert 'HSV' not in editor.caption.text()
    settle()
    page = editor.pages.currentWidget()
    combo = page.combo_module
    assert combo.currentData() == bar.current_key() == 'hsv'
    changes = QSignalSpy(combo.currentIndexChanged)

    pos = bar.rect().center()
    screen_pos = bar.mapToGlobal(pos)
    with patch('PyQt6.QtGui.QCursor.pos', return_value=screen_pos):
        QTest.keyClick(bar, Qt.Key.Key_Space)
    assert bar.current_key() == w.cfg['colorSpaceModule'] == 'vhsv'
    after_space = combo.currentData()
    app.sendEvent(bar, QWheelEvent(QPointF(pos), QPointF(screen_pos), QPoint(), QPoint(0, -120),
                                   Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                   Qt.ScrollPhase.NoScrollPhase, False))
    assert bar.current_key() == w.cfg['colorSpaceModule'] == 'hls'
    assert editor.pages.currentWidget() is page
    values = after_space, combo.currentData()
    assert values == ('vhsv', 'hls'), values
    assert not changes, 'refresh must not save another edit'
''')


def test_lab_options_follow_tab_and_undo_redo(tmp_path):
    _run(tmp_path, r'''
    w.workspace_set_option('labVisualizerTabs', ['lab', 'oklab'])
    w.workspace_set_option('visualizerMode', 'lab')
    settle()
    editor.library._cards[registry.LAB_FLOAT_ID].edit.click()
    editor.switch.click()
    settle()
    bar = w.picker_tab_bar
    combo = editor.pages.currentWidget().combo_viz_mode
    assert combo.currentData() == bar.current_key() == 'lab'
    bar.setCurrentIndex(1)
    assert bar.current_key() == w.cfg['visualizerMode'] == 'oklab'
    assert combo.currentData() == 'oklab', combo.currentData()
    # Undo can return the main picker to the wheel while LAB options stay open.
    editor.undo.click()
    assert combo.currentData() == w.cfg['visualizerMode'] == 'lab'
    editor.redo.click()
    assert combo.currentData() == w.cfg['visualizerMode'] == 'oklab'
''')


def test_main_slot_controls_live_in_global_options_not_wheel_elements(tmp_path):
    _run(tmp_path, r'''
    editor.library._cards['wheel.hls'].edit.click()
    editor.switch.click()
    settle()
    tabs, switch = editor.picker_tabs, editor.picker_lab_switch
    assert tabs.isVisible() and switch.isVisible()
    assert w._current_module == 'hsv'
    switch.click()
    assert not w.cfg['showLabToggleButton'] and 'wheel.hls' not in w.cfg.get('wheelElements', {})
    editor.undo.click()
    assert switch.isChecked() and w.cfg['showLabToggleButton']
    tabs.click()
    assert not w.cfg['showModuleSwitchButton'] and not w.picker_tab_bar.isVisible()
    editor.undo.click()
    assert tabs.isChecked() and w.picker_tab_bar.isVisible()
    w.workspace_set_faces([dict(name='Group', front=['wheel.hsv'], back=['history'], flipped=False)])
    settle()
    assert switch.isHidden() and tabs.isVisible()
    editor.switch.click()
    assert not tabs.isVisible()
    assert editor._elements._active == 'hls'
''')


def test_element_edits_pin_the_card_not_the_live_tab_and_float_undo_is_local(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import wheel_elements
    from ui.workspace_elements import ElementsEditor
    window = w.create_floating_workspace()
    local = w.editor_for(window)
    card = local.library._cards['wheel.rgb']
    card.click()
    card.edit.click()
    settle()
    assert isinstance(local._elements, ElementsEditor) and local.pages.currentWidget() is local._preview
    assert local.switch.isHidden() and local._elements._active == 'rgb'
    swatches = local._elements._spots['showPickerSwatches']
    assert swatches.isVisible() and swatches.isChecked()
    swatches.click()
    settle()
    assert not window.panel('wheel.rgb').show_swatches and not swatches.isChecked()
    assert w.preview_box.isVisible()

    editor.library._cards['wheel.hls'].edit.click()
    assert editor._elements._active == 'hls'
    assert w._current_module == 'hsv'
    lock = editor._elements._spots['showSvLockButton']
    lock.click()
    settle()
    assert not lock.isChecked() and w.btn_sv_lock.isVisible()
    assert not wheel_elements.resolve(w.cfg, 'wheel.hls')['showSvLockButton']
    editor.switch.click()
    combo = editor.pages.currentWidget().combo_module
    assert combo.currentData() == w._current_module == 'hsv'
    w.picker_tab_bar.setCurrentIndex(1)
    assert combo.currentData() == w._current_module == 'vhsv', combo.currentData()
    editor.switch.click()
    assert 'HLS' in editor.caption.text() and not lock.isChecked()
    assert editor._elements._active == 'hls' and w._current_module == 'vhsv'
    assert local.pages.currentWidget() is local._preview
    assert not swatches.isChecked() and not window.panel('wheel.rgb').show_swatches
    local.undo.click()
    settle()
    assert swatches.isChecked() and window.panel('wheel.rgb').show_swatches
    assert not lock.isChecked()
    local.redo.click()
    settle()
    assert not swatches.isChecked() and not window.panel('wheel.rgb').show_swatches
''')
