"""Picker edits belong to the selected floating page, not the main picker."""

import os
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QAbstractButton, QApplication, QCheckBox, QWidget

from core import i18n
from ui.lab_float import FloatingLabPage
from ui.panels import wheel_elements
from ui.wheel_float import FloatingWheelPage
from ui.workspace_elements import ElementsEditor
from ui.workspace_float_picker import (
    FloatPickerProperties,
    capture_picker,
    restore_picker,
)
from ui.workspace_theme import workspace_theme


@pytest.fixture(scope='module')
def app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


@pytest.fixture
def main(app, monkeypatch):
    monkeypatch.setattr(i18n, 'get_language', lambda: 'zh')
    return SimpleNamespace(
        cfg={'showPickerSwatches': False, 'showLabVisualizer': True,
             'floatingWheelPageOptions': {'wheel.rgb': {'buttons': False}}},
        _schedule_module_config_save=Mock(), _workspace_changed=Mock(),
    )


def _wheel(main, pid='wheel.hsv'):
    return FloatingWheelPage(QWidget(), main, panel_id=pid)


def _editor(main, *pages):
    main._workspace_window = SimpleNamespace(panel={p.panel_id: p for p in pages}.get)
    editor = FloatPickerProperties(main)
    editor.set_panel(pages[0].panel_id)
    return editor


def _button(editor, text):
    return next(b for b in editor.findChildren(QAbstractButton) if b.text() == text)


def test_wheel_preview_uses_float_defaults_and_session_not_main_or_legacy_controls(main):
    wheel, other = _wheel(main), _wheel(main, 'wheel.rgb')
    main.cfg.update(hideHueRing=True, showColorValueReadout=False)
    original = deepcopy(main.cfg)
    pages = {page.panel_id: page for page in (wheel, other)}
    session = SimpleNamespace(cfg=main.cfg, owner=main, _workspace_window=SimpleNamespace(panel=pages.get))

    def edit(pid, key, value):
        wheel_elements.set_option(main.cfg, pid, key, value)
        editor.refresh()

    session.workspace_set_wheel_option = Mock(side_effect=edit)
    editor = ElementsEditor(session)
    editor.set_panel(other.panel_id)
    assert not editor._wheel._is_ringless()
    spots = editor._spots
    assert {k for k, b in spots.items() if not b.isHidden()} == {
        'showPickerSwatches', 'showSvLockButton', 'showColorValueReadout', 'showColorCompare'}
    assert spots['showPickerSwatches'].isChecked() and not spots['showSvLockButton'].isChecked()
    assert not spots['showColorValueReadout'].isChecked() and spots['showColorCompare'].isChecked()
    session.workspace_set_wheel_option.assert_not_called()
    for key, value in [('showPickerSwatches', False), ('showSvLockButton', True),
                       ('showColorValueReadout', True), ('showColorCompare', False)]:
        spots[key].click()
        session.workspace_set_wheel_option.assert_called_with(other.panel_id, key, value)
        assert spots[key].isChecked() == value
    assert session.workspace_set_wheel_option.call_count == 4
    assert main.cfg == original | {'wheelElements': {'wheel.rgb': {
        'showPickerSwatches': False, 'showSvLockButton': True,
        'showColorValueReadout': True, 'showColorCompare': False}}}
    editor.set_panel(wheel.panel_id)
    assert spots['showPickerSwatches'].isChecked() and spots['showSvLockButton'].isChecked()
    assert not spots['showColorValueReadout'].isChecked() and spots['showColorCompare'].isChecked()
    pages.clear()
    editor.refresh()
    assert not spots['showSvLockButton'].isEnabled()
    spots['showSvLockButton'].click()
    assert session.workspace_set_wheel_option.call_count == 4
    main._workspace_changed.assert_not_called()
    main._schedule_module_config_save.assert_not_called()


def test_wheels_have_no_legacy_picker_controls_or_history_state(main):
    wheel = _wheel(main)
    editor = _editor(main, wheel)
    assert not editor.isEnabled()
    assert not [b for b in editor.findChildren(QAbstractButton) if not b.isHidden()]
    assert capture_picker(wheel) == {}
    stale = {'show_buttons': False, 'lab_enabled': True, 'follow_global_lab': True,
             'view_mode': 'lab', 'show_swatches': False, 'sv_lock_visible': False}
    restore_picker(wheel, stale)
    assert wheel.show_swatches and not wheel.sv_lock_btn.isHidden()
    main._schedule_module_config_save.assert_not_called()
    main._workspace_changed.assert_not_called()


def test_standalone_lab_only_exposes_swatches_and_restore_is_ui_only(main):
    wheel, lab = _wheel(main), FloatingLabPage(main)
    editor = _editor(main, wheel, lab)
    editor.set_panel(lab.panel_id)
    assert [b.text() for b in editor.findChildren(QCheckBox) if not b.isHidden()] == ['显示前景/背景色']
    assert [b.objectName() for b in editor.findChildren(QAbstractButton)] == ['show_swatches']
    before = capture_picker(lab)
    _button(editor, '显示前景/背景色').click()
    assert lab.preview.isHidden() and wheel.show_swatches
    assert main.cfg['floatingLabSwatches'] is False
    main._schedule_module_config_save.reset_mock()
    restore_picker(lab, before)
    editor.refresh()
    assert not lab.preview.isHidden() and _button(editor, '显示前景/背景色').isChecked()
    assert main.cfg['floatingLabSwatches'] is False
    main._schedule_module_config_save.assert_not_called()
    main._workspace_changed.assert_called_once_with()


def test_refresh_handles_replaced_or_missing_target_and_retranslates(main, monkeypatch):
    lab = FloatingLabPage(main)
    editor = _editor(main, lab)
    replacement = FloatingLabPage(main)
    replacement.set_show_swatches(False, remember=False)
    main._workspace_window = SimpleNamespace(panel={lab.panel_id: replacement}.get)
    main.effective_appearance = lambda: SimpleNamespace(bg='#101220')
    monkeypatch.setattr(i18n, 'get_language', lambda: i18n.LANG_EN)
    editor.refresh()
    assert workspace_theme(main)['bg'] in editor.styleSheet()
    swatches = _button(editor, 'Show foreground/background colors')
    assert not swatches.isChecked()
    main._workspace_window = None
    swatches.click()
    assert not replacement.show_swatches and not swatches.isEnabled()
    main._workspace_window = SimpleNamespace(panel=lambda pid: QWidget())
    editor.set_panel('sliders.rgb')
    assert not swatches.isEnabled()
    assert capture_picker(None) == capture_picker(QWidget()) == {}
    restore_picker(None, capture_picker(lab))
    main._workspace_changed.assert_not_called()
    main._schedule_module_config_save.assert_not_called()


def test_lab_swatches_survive_reopening_without_changing_wheel_defaults(main):
    original = deepcopy(main.cfg)
    lab = FloatingLabPage(main)
    assert lab.show_swatches and not lab.preview.isHidden()
    lab.set_show_swatches(False)
    assert main.cfg == {**original, 'floatingLabSwatches': False}
    main._schedule_module_config_save.assert_called_once_with()
    reopened = FloatingLabPage(main)
    assert not reopened.show_swatches and reopened.preview.isHidden()
    assert _wheel(main).show_swatches
