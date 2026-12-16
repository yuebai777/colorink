"""Open picker options follow live tabs without retargeting the edited card."""

from tests.test_workspace_drop import _run


def test_wheel_options_in_preview_stay_on_the_selected_card(tmp_path):
    _run(tmp_path, r'''
    w.workspace_set_option('flipColorWheelHorizontally', False)
    editor.library._cards['wheel.hls'].edit.click()
    settle()
    page = editor._elements
    assert editor.pages.currentWidget().widget() is page and page._pid == 'wheel.hls'
    from PyQt6.QtWidgets import QCheckBox, QComboBox
    assert not editor._preview.findChildren((QCheckBox, QComboBox))
    assert w._current_module == 'hsv'
    page._spots['showLabToggleButton'].click()
    page._choices['flipColorWheelHorizontally'][True].click()
    settle()
    assert w.wheel_panels['hls'].wheel.cfg['flipColorWheelHorizontally']
    page._choices['previewBoxPosition']['bottom-left'].click()
    page._choices['hideHueRing'][True].click()
    settle()
    assert w.btn_mode_wheel.isVisible() and not w.color_wheel.cfg['flipColorWheelHorizontally']
    assert w.preview_box.position_mode == 'top-left'
    w._apply_module('hls')
    settle()
    assert not w.btn_mode_wheel.isVisible() and w.color_wheel.cfg['flipColorWheelHorizontally']
    assert w.preview_box.position_mode == 'bottom-left'
    assert w.color_wheel._ringless_layout.wheel_enabled
    w._apply_module('hsv')
    settle()
    assert not page._spots['showLabToggleButton'].isChecked() and editor._elements._active == 'hls'
    assert w.btn_mode_wheel.isVisible() and not w.color_wheel._ringless_layout.wheel_enabled
    assert config.load_hotkey_config()['pickerOptions']['wheel.hls']['showLabToggleButton'] is False
''')


def test_lab_appearance_and_switch_are_independent_with_undo(tmp_path):
    _run(tmp_path, r'''
    w.workspace_set_option('labVisualizerTabs', ['lab', 'oklab'])
    w.workspace_show_lab(registry.LAB_FLOAT_ID)
    w.workspace_customize(registry.LAB_FLOAT_ID)
    settle()
    page = editor._elements
    page._spots['showLabToggleButton'].click()
    page._choices['labViewShape']['disc'].click()
    page._choices['labHarmonyMode']['triadic'].click()
    editor._elements._spots['showLabShapeButton'].click()
    settle()
    assert not w.btn_mode_lab.isVisible() and not w.btn_lab_shape.isVisible()
    assert (w.lab_square.shape, w.lab_square.harmony_mode) == ('disc', 'triadic')
    editor.undo.click()
    settle()
    assert w.btn_lab_shape.isVisible() and not w.btn_mode_lab.isVisible()
    editor.redo.click()
    settle()
    assert not w.btn_lab_shape.isVisible()
    w.set_lab_visualizer_mode('oklab')
    settle()
    assert w.btn_mode_lab.isVisible() and w.btn_lab_shape.isVisible()
    assert (w.lab_square.shape, w.lab_square.harmony_mode) == ('square', 'analogous')
    assert page._choices['labViewShape']['disc'].isChecked()
    w.set_lab_visualizer_mode('lab')
    settle()
    assert not w.btn_mode_lab.isVisible() and w.lab_square.shape == 'disc'
''')


def test_switch_and_tabs_restore_without_changing_other_wheels(tmp_path):
    _run(tmp_path, r'''
    editor.customize('wheel.hsv')
    settle()
    page = editor._elements
    spot = page._spots['showLabToggleButton']
    assert spot.isVisible()
    spot.click()
    settle()
    assert not w.btn_mode_wheel.isVisible() and not spot.isChecked() and spot.isVisible()
    editor.undo.click()
    settle()
    assert page._spots['showLabToggleButton'].isChecked() and w.btn_mode_wheel.isVisible()
    page._spots['showModuleSwitchButton'].click()
    settle()
    assert not w.picker_tab_bar.isVisible()
    w._apply_module('rgb')
    settle()
    assert w.picker_tab_bar.isVisible()
    w._apply_module('hsv')
    settle()
    assert not w.picker_tab_bar.isVisible()
    page._spots['showModuleSwitchButton'].click()
    settle()
    assert w.picker_tab_bar.isVisible()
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
    assert local._elements._active == 'rgb'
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
    w.picker_tab_bar.setCurrentIndex(1)
    assert w._current_module == 'vhsv'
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
