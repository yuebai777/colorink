"""Real editor integration: isolated Qt loop, no OS hooks or user files."""
import os
import subprocess
import sys
from pathlib import Path


def test_editing_round_trip(tmp_path):
    result = subprocess.run([sys.executable, '-c', _SCENARIO], capture_output=True, check=False,
                            text=True, encoding='utf-8', errors='replace', timeout=90,
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                                     PYTHONIOENCODING='utf-8'), cwd=Path(__file__).resolve().parents[1])
    assert result.returncode == 0, result.stdout + result.stderr[-3200:]


_SCENARIO = r'''
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QTimer, QPoint, Qt
from core import config
from ui.panels import registry as reg, store, tree
from ui.main_window import MainWindow
app = QApplication([])
cfg = config.default_hotkey_config()
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, panelDrag=False,
           showSlidersRGB=False, showSlidersHistory=True,
           labVisualizerTabs=['lab', 'oklab'],
           pickerDocks={'top':store.dump(tree.Leaf('history'))})
config.save_hotkey_config(cfg)
with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
    w = MainWindow()
    w.show()
    app.processEvents()
    assert w.picker_drop.owns_panel('history')
    w.title_bar.btn_panels.click()
    app.processEvents()
    e = w.workspace_editor
    assert e.isVisible() and w.cfg['panelDrag']
    assert not w.workspace_visible('sliders.rgb')
    e.library.toggled.emit('sliders.rgb')
    app.processEvents()
    assert 'sliders.rgb' in w.panel_host.visible_panels()
    w.workspace_hide('history')
    assert w.picker_drop.owns_panel('history') and not w.workspace_visible('history')
    w.workspace_customize(reg.OKLAB_FLOAT_ID)
    assert w.stack.currentIndex() == 1 and w.lab_square.render_mode == 'oklab'
    w.workspace_set_option('showLabShapeButton', False)
    assert w.btn_lab_shape.isHidden()
    w.workspace_toggle(reg.SWATCH_BAR)
    w.workspace_customize(reg.SWATCH_BAR)
    w.resize(480, w.height())
    app.processEvents()
    wide = e.pages.currentWidget().bar_preview.spots['swatchBarWideForeground']
    strip = w.swatch_bar._strip
    square = strip._swatch_rects()[0]
    assert not wide.isChecked() and square.width() == square.height()
    wide.click()
    app.processEvents()
    assert strip._swatch_rects()[0].width() == 2 * square.width()
    assert config.load_hotkey_config()['swatchBarWideForeground']
    e.undo.click()
    app.processEvents()
    assert not wide.isChecked() and strip._swatch_rects()[0] == square
    for pid in ('history','mixer','sliders.hsv',reg.SWATCH_BAR,'layout',reg.PICKER):
        w.workspace_customize(pid)
        app.processEvents()
    w.cfg['historyColors'] = [[5, 7, 9]]
    e.cancel.click()
    app.processEvents()
    assert not w.cfg['panelDrag'] and not e.isVisible()
    assert not w.workspace_visible('sliders.rgb') and w.workspace_visible('history')
    assert w.cfg['showLabShapeButton'] and w.picker_drop.owns_panel('history')
    assert w.cfg['historyColors'] == [[5,7,9]]
    assert w.stack.currentIndex() == 0
    assert w.float_panel('mixer', position=QPoint(100, 150))
    app.processEvents()
    w.title_bar.btn_panels.click()
    from ui.workspace_presets import capture
    # Undoing a local element edit must not recreate unrelated floating windows.
    original = w.floating_windows()['mixer']
    w.wheel_grip_bar._edit_buttons[0].click()
    assert e.pages.currentWidget() is e._preview and e._pid == 'wheel.hsv'
    lock = e._elements._spots['showSvLockButton']
    lock.click()
    assert not lock.isChecked() and w.btn_sv_lock.isHidden()
    e.undo.click()
    assert lock.isChecked() and not w.btn_sv_lock.isHidden()
    assert w.floating_windows()['mixer'] is original
    w.workspace_apply(capture(config.default_hotkey_config()))
    app.processEvents()
    assert not w.floating_windows() and not w.picker_drop.owns_panel('history')
    assert 'history' in w.panel_host.visible_panels()
    e.cancel.click()
    app.processEvents()
    assert w.workspace_floating('mixer') and w.picker_drop.owns_panel('history')
    w.title_bar.btn_panels.click()
    w.workspace_hide('mixer')
    w.workspace_toggle('sliders.rgb')
    e.done.click()
    app.processEvents()
    saved = config.load_hotkey_config()
    assert saved['showSlidersRGB'] and not saved['showSlidersMixer'] and not saved['panelDrag']
    assert not w.workspace_floating('mixer')
    w.open_workspace()
    # A live preview is reversible without rebinding shortcuts or touching colors.
    with patch.object(w, 'update_hotkey_bindings') as rebind:
        e.library._cards['sliders.rgb'].click()
        assert e.undo.isEnabled() and not w.workspace_visible('sliders.rgb')
        e.undo.click()
        assert not e.undo.isEnabled() and w.workspace_visible('sliders.rgb')
        w.workspace_customize('history')
        page = e.pages.currentWidget()
        page.cb_history_record_on_stroke.click()
        assert w.cfg['historyRecordOnStroke']
        e.undo.click()
        assert not w.cfg['historyRecordOnStroke']
        rebind.assert_not_called()
    assert w.float_lab_view(position=QPoint(100,150))
    app.processEvents()
    bar = w.floating_windows()[reg.LAB_FLOAT_ID].title_bar
    bar._edit_buttons[1].click()
    app.processEvents()
    assert not w.workspace_floating(reg.LAB_FLOAT_ID) and w.workspace_visible(reg.LAB_FLOAT_ID)
    e.select(2)
    index = e.assignment.findData('builtin:minimal')
    assert index > 0
    e.assignment.activated.emit(index)
    assert w.cfg['workspaceByApp']['csp'] == 'builtin:minimal'
    e.done.click()
    w.schedule_app_workspace('csp')
    w._workspace_switch_timer.stop()
    w._apply_app_workspace()
    app.processEvents()
    assert not w.workspace_visible('sliders.rgb') and not w.cfg['panelDrag']
    assert not w.workspace_visible(reg.LAB_FLOAT_ID)
    assert w.cfg['historyColors'] == [[5,7,9]]
    w.open_workspace()
    # Cancelling a native drag over the library must not add a module or an undo step.
    with patch('ui.window.workspace.QDrag.exec', return_value=Qt.DropAction.IgnoreAction), \
         patch('PyQt6.QtGui.QCursor.pos', return_value=e.frameGeometry().center()):
        w.workspace_drag('sliders.rgb', QPoint(140, 135))
    assert not w.workspace_visible('sliders.rgb') and not e.undo.isEnabled()
    # Perceptual starts on the OKLab plane. Saving a custom workspace
    # remembers the chosen pane independently of module visibility.
    from PyQt6.QtWidgets import QToolButton
    e.select(2)
    e.presets.findChild(QToolButton, 'builtin:perceptual').click()
    assert w.stack.currentIndex() == 1 and w.cfg['visualizerMode'] == 'oklab'
    with patch('ui.workspace_presets.QInputDialog.getText', return_value=('Saved LAB', True)):
        e.presets._save()
    w.toggle_picker_mode()
    assert w.stack.currentIndex() == 0
    w.workspace_apply(w.cfg['workspacePresets']['Saved LAB'])
    assert w.stack.currentIndex() == 1
    # Hiding a wheel on an edge while the LAB view is selected should remove
    # only that page; a user can recover it under the global picker options.
    snap = capture(w.cfg)
    snap['pickerDocks'] = {'top': store.dump(tree.Leaf('wheel.rgb'))}
    w.workspace_apply(snap)
    assert w.picker_drop.owns_panel('wheel.rgb')
    w.workspace_hide('wheel.rgb')
    assert not w.picker_drop.owns_panel('wheel.rgb') and 'rgb' not in w.cfg['wheelModuleTabs']
    assert w.workspace_visible(reg.PICKER) and w.stack.currentIndex() == 1
    e.done.click()
    for timer in w.findChildren(QTimer): timer.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''


def test_picker_grips_reopen_same_per_wheel_preview_as_cards(tmp_path):
    from tests.test_workspace_drop import _run

    _run(tmp_path, r'''
    from ui.workspace_elements import ElementsEditor
    window = w.create_floating_workspace()
    local = w.editor_for(window)
    local.library._cards['wheel.rgb'].edit.click()
    settle()
    for active, pid, bar in ((editor, 'wheel.hsv', w.wheel_grip_bar),
                             (local, 'wheel.rgb', window.title_bar)):
        active.library._cards[pid].edit.click()
        settle()
        preview = active._elements
        assert isinstance(preview, ElementsEditor)
        assert active.pages.currentWidget() is active._preview
        assert active._pid == pid and preview._active == pid.split('.')[1]
        assert preview._spots['showLabToggleButton'].isVisible() == (active is editor)
        assert preview._spots['showModuleSwitchButton'].isVisible() == (active is editor)
        active.back.click()
        assert bar._edit_buttons[0].isVisible()
        bar._edit_buttons[0].click()
        settle()
        assert active._elements is preview and active.pages.currentWidget() is active._preview
        assert active._pid == pid and preview._active == pid.split('.')[1]
    # The previous-colour crescent is local even though its source colour is shared.
    floating = window.panel('wheel.rgb')
    for active, box, other in ((local, floating.preview, w.preview_box),
                               (editor, w.preview_box, floating.preview)):
        compare = active._elements._spots['showColorCompare']
        compare.click()
        settle()
        assert not compare.isChecked() and not box._compare_enabled and other._compare_enabled
        assert box.isVisible() and other.isVisible()
        active.undo.click()
        settle()
        assert compare.isChecked() and box._compare_enabled and other._compare_enabled
    local._elements._spots['showColorValueReadout'].click()
    settle()
    assert floating.readout.isHidden() and w.readout_wheel.isVisible()
    assert floating.sv_lock_btn.isVisible() and floating.preview.isVisible()
''')
