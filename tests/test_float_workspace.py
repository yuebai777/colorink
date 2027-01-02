"""The editor target is a window, not the latest activated panel."""
import os
import subprocess
import sys
from pathlib import Path


def test_two_independent_floating_editors(tmp_path):
    result = subprocess.run([sys.executable, '-c', SCENARIO], capture_output=True, check=False,
                            text=True, encoding='utf-8', errors='replace', timeout=90,
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                                     PYTHONIOENCODING='utf-8'), cwd=Path(__file__).resolve().parents[1])
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]


SCENARIO = r'''
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QTimer, QPoint
from core import config
from ui.main_window import MainWindow
from ui.workspace_presets import capture, _encode, _decode
app = QApplication([])
cfg = config.default_hotkey_config()
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, panelDrag=False,
           showSlidersRGB=False,showSlidersVHSV=False, showSlidersHistory=True, showSlidersMixer=True)
config.save_hotkey_config(cfg)
with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
    w = MainWindow(); w.show(); app.processEvents()
    assert w.float_panel('history', position=QPoint(300, 50))
    assert w.float_panel('mixer', position=QPoint(500, 50))
    app.processEvents()
    a = w.floating_windows()['history']; b = w.floating_windows()['mixer']
    base = w.panel_host.visible_panels()
    w.toggle_floating_workspace(a)
    e = w.editor_for(a)
    assert not w.cfg['panelDrag'] and e.isVisible()
    assert e.library._cards['history'].isChecked() and not e.library._cards['mixer'].isEnabled()
    e.library._cards['sliders.rgb'].click(); app.processEvents()
    assert w.floating_windows()['sliders.rgb'] is a and w.panel_host.visible_panels() == base
    e.select(3); f=e.flips
    f.add_group(); f.put(0,'front','history'); f.put(0,'back','sliders.rgb')
    assert a.panel_host.visible_panels() == ('history',),a.panel_host.visible_panels()
    assert set(a.panel_ids) == {'sliders.rgb','history'}
    f.activate(0,'back'); app.processEvents()
    assert a.panel_host.visible_panels() == ('sliders.rgb',),a.panel_host.visible_panels()
    assert b.panel_host.visible_panels() == ('mixer',)
    assert not w.cfg.get('workspaceFlips')
    e.undo.click();app.processEvents()
    assert a.panel_host.visible_panels() == ('history',)
    e.select(1);e.session.workspace_float_layout('spacing', 17)
    assert e.session.workspace_float_snapshot()['spacing'] == 17
    e.select(2);e.done.click();app.processEvents()
    assert not e.isVisible() and w.floating_windows()['history'] is a
    w.toggle_floating_workspace(b); e=w.editor_for(b); e.select(3); f=e.flips
    f.add_group();f.put(0,'front','mixer');f.put(0,'back','sliders.vhsv')
    f.activate(0,'back');app.processEvents()
    assert b.panel_host.visible_panels() == ('sliders.vhsv',)
    assert a.panel_host.visible_panels() == ('history',)
    e.cancel.click();app.processEvents()
    assert w.floating_windows()['mixer'] is b and b.panel_ids == ('mixer',)
    assert not w.cfg['showSlidersVHSV'] and w.floating_windows()['history'] is a
    saved = capture(config.load_hotkey_config())
    assert _decode(_encode('Saved', saved))[1] == saved
    w.workspace_apply(capture(cfg));app.processEvents()
    assert not w.floating_windows()
    w.workspace_apply(saved);app.processEvents()
    c = w.floating_windows()['sliders.rgb']
    assert c is w.floating_windows()['history'] and c.panel_host.visible_panels()==('history',)
    w.toggle_floating_workspace(c);e=w.editor_for(c);e.select(3);e.flips.activate(0,'back');e.done.click();app.processEvents()
    assert c.panel_host.visible_panels()==('sliders.rgb',)
    w.open_workspace();e=w.workspace_editor;e.select(3);e.done.click();app.processEvents()
    assert c.panel_host.visible_panels()==('sliders.rgb',)
    for timer in w.findChildren(QTimer):timer.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''


def test_create_empty_window_and_build_local_faces(tmp_path):
    scenario = SCENARIO.split("    assert w.float_panel('history'")[0] + r'''
    from PyQt6.QtCore import Qt, QPointF
    from PyQt6.QtGui import QDrag, QDragEnterEvent, QDropEvent, QDragMoveEvent
    from PyQt6.QtWidgets import QMenu
    w.open_workspace(); e=w.workspace_editor
    base = w.panel_host.visible_panels()
    e.create_float.click(); app.processEvents()
    primary = e
    a, = w._float_editors
    e = w.editor_for(a)
    assert a and a.isVisible() and not a.panel_ids and not w.floating_windows()
    assert e.isVisible() and not e.undo.isEnabled()
    from PyQt6.QtTest import QTest
    QTest.mouseClick(a.title_bar, Qt.MouseButton.LeftButton, pos=a.title_bar.close_rect().center())
    app.processEvents()
    assert primary.isVisible() and not e.isVisible() and not w._float_editors
    assert not w.floating_windows() and not w.cfg.get('floatingWorkspaces')
    a = w.create_floating_workspace(); e=w.editor_for(a); app.processEvents()
    def place(pid, point, cancel=False):
        before=e.session._workspace_state()
        def execute(drag, action):
            args = action, drag.mimeData(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
            for cls in (QDragEnterEvent, QDragMoveEvent):
                event=cls(point,*args); app.sendEvent(a,event)
                assert event.isAccepted()
            assert before == e.session._workspace_state()
            if cancel: return Qt.DropAction.IgnoreAction
            event=QDropEvent(QPointF(point),*args); app.sendEvent(a,event)
            assert event.isAccepted() and before==e.session._workspace_state()
            return action
        with patch.object(QDrag,'exec',execute):
            e.library.dragStarted.emit(pid,point)
        app.processEvents()
        assert not cancel or before==e.session._workspace_state()
    place('sliders.rgb',a.rect().center(), True)
    place('sliders.rgb',a.rect().center())
    assert a.panel_ids==('sliders.rgb',) and a.isVisible() and e.isVisible()
    e.undo.click();app.processEvents()
    assert not a.panel_ids and not w.floating_windows() and a.isVisible() and e.isVisible()
    e.library._cards['sliders.rgb'].click();app.processEvents()
    place('sliders.vhsv',QPoint(a.width()//2,a.title_bar.height()+1))
    assert a.panel_ids==('sliders.vhsv','sliders.rgb'),a.panel_ids
    e.session.workspace_float_layout('tabs',True);app.processEvents()
    tabs=a.panel_host._tabs[0][0].tabBar()
    place('sliders.hsl',tabs.mapTo(a,tabs.tabRect(1).center()),True)
    place('sliders.hsl',tabs.mapTo(a,tabs.tabRect(1).center()))
    assert ('sliders.rgb','sliders.hsl') in a.tree().pages and a.panel('sliders.hsl').isVisible()
    w.workspace_float_customize(a,'sliders.rgb');e._float_slider._step.setValue(7)
    assert w.cfg['sliderScrollStep']==cfg['sliderScrollStep'] and a._workspace_options['sliderScrollStep']==7
    snap=capture(w.cfg);assert _decode(_encode('With step',snap))[1]==snap
    e.cancel.click();app.processEvents()
    assert w.panel_host.visible_panels()==base and not w.floating_windows()
    a=w.create_floating_workspace();e=w.editor_for(a);e.select(3);f=e.flips
    f.add_group();f.put(0,'front','wheel.rgb');f.put(0,'back','lab.visualizer')
    app.processEvents()
    assert a.panel_host.visible_panels()==('wheel.rgb',),a.panel_host.visible_panels()
    w.workspace_float_customize(a,'wheel.rgb'); e._elements._spots['showPickerSwatches'].click()
    assert not a.panel('wheel.rgb').show_swatches
    e.undo.click();app.processEvents();assert a.panel('wheel.rgb').show_swatches
    e.done.click();app.processEvents()
    a.title_bar.face_buttons.buttons[0].click();app.processEvents()
    assert a.panel_host.visible_panels()==('lab.visualizer',)
    saved=capture(config.load_hotkey_config()); assert _decode(_encode('saved',saved))[1]==saved
    w.workspace_apply(capture(cfg));app.processEvents();assert not w.floating_windows()
    w.workspace_apply(saved);app.processEvents();a=w.floating_windows()['wheel.rgb']
    assert a is w.floating_windows()['lab.visualizer'] and a.panel_host.visible_panels()==('lab.visualizer',)
    m=QMenu();w.workspace_face_menu(m,a);m.actions()[0].trigger();app.processEvents()
    assert a.panel_host.visible_panels()==('wheel.rgb',)
    a.title_bar.btn_panels.click();app.processEvents();e=w.editor_for(a);assert e.isVisible() and e._target is a
    e.library._cards['lab.visualizer'].click();app.processEvents();assert a.panel_ids==('wheel.rgb',)
    e.cancel.click();app.processEvents();assert set(a.panel_ids)=={'wheel.rgb','lab.visualizer'}
    assert w.panel_host.visible_panels()==base
    a.title_bar.face_buttons.buttons[0].click();app.processEvents()
    assert a.panel('lab.visualizer').height()>=120
    original=w._current_module
    a._on_close_requested();app.processEvents()
    assert not w.floating_windows() and not w.cfg.get('floatingWorkspaces') and original==w._current_module
    a=w.create_floating_workspace();e=w.editor_for(a);e.library._cards['sliders.rgb'].click();e.done.click();app.processEvents()
    snapshot=capture(w.cfg);w.workspace_apply(capture(cfg));w.workspace_apply(snapshot);app.processEvents()
    a=w.floating_windows()['sliders.rgb']
    assert a.panel_host.visible_panels()==('sliders.rgb',) and a.isVisible(),(a.panel_ids,a.panel_host.visible_panels(),a.isVisible(),a.panel('sliders.rgb').isHidden(),a.panel_host.hidden_panels(),a._workspace_options,w.cfg.get('floatingWorkspaces'))
    w.toggle_floating_workspace(a);e=w.editor_for(a);e.select(3);e.flips.add_group();e.flips.put(0,'front','sliders.rgb')
    a._on_close_requested();app.processEvents()
    assert not w.floating_windows() and not e.isVisible()
    for timer in w.findChildren(QTimer):timer.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''
    result = subprocess.run([sys.executable, '-c', scenario], capture_output=True, check=False,
                            text=True, encoding='utf-8', errors='replace', timeout=90,
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                                     PYTHONIOENCODING='utf-8'), cwd=Path(__file__).resolve().parents[1])
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]


def test_concurrent_editors_keep_independent_history_and_targets(tmp_path):
    scenario = SCENARIO.split("    assert w.float_panel('history'")[0] + r"""
    w.open_workspace(); primary = w.workspace_editor
    a = w.create_floating_workspace(); b = w.create_floating_workspace()
    x, y = w.editor_for(a), w.editor_for(b)
    app.processEvents()
    assert len({x, y, primary}) == 3 and all(e.isVisible() for e in (x,y,primary))
    assert w.cfg['panelDrag'] and x._target is a and y._target is b
    assert not x.frameGeometry().intersects(y.frameGeometry())
    x.library._cards['sliders.rgb'].click()
    assert not y.library._cards['sliders.rgb'].isEnabled()
    assert not primary.library._cards['sliders.rgb'].isEnabled()
    assert not primary.undo.isEnabled() and not y.undo.isEnabled()
    y.library._cards['sliders.vhsv'].click()
    x.select(1); y.select(1)
    x._float_layout._spacing.setValue(19); y._float_layout._spacing.setValue(13)
    app.processEvents()
    assert x._float_layout._spacing.value()==19 and y._float_layout._spacing.value()==13
    assert a.panel_ids==('sliders.rgb',) and b.panel_ids==('sliders.vhsv',)
    x.undo.click(); app.processEvents()
    assert a._workspace_options['spacing']!=19 and b._workspace_options['spacing']==13
    assert not primary.undo.isEnabled()
    w.workspace_set_option('showSvLockButton', False)
    y.select(3); y.flips.add_group(); y.flips.put(0,'front','sliders.vhsv')
    assert not a._workspace_options['groups']
    primary.undo.click(); app.processEvents()
    assert w.cfg['showSvLockButton'] and w.editor_for(a) is x and w.editor_for(b) is y
    assert b._workspace_options['groups'][0]['front']==['sliders.vhsv']
    x.select(2); y.select(2)
    x.presets._add('one',x.session.workspace_float_snapshot())
    y.presets._add('two',y.session.workspace_float_snapshot())
    from ui.workspace_float_pages import PRESETS_KEY
    x.cancel.click(); app.processEvents()
    assert set(w.cfg[PRESETS_KEY])=={'two'}
    assert not w.editor_for(a) and 'sliders.rgb' not in w.floating_windows()
    assert primary.isVisible() and y.isVisible() and w.cfg['panelDrag']
    assert y.library._cards['sliders.rgb'].isEnabled()
    primary.cancel.click(); app.processEvents()
    assert not w.cfg['panelDrag'] and y.isVisible() and w._workspace_active
    assert w.floating_windows()['sliders.vhsv'] is b and b._drag_enabled_pref
    b.title_bar.btn_panels.click();app.processEvents()
    assert not w._workspace_active and not b._drag_enabled_pref
    # Finishing a neighbour must leave its final size and options out of main Undo.
    w.open_workspace(); b.title_bar.btn_panels.click(); app.processEvents()
    y = w.editor_for(b)
    y.select(1); y._float_layout._spacing.setValue(17)
    y.done.click(); app.processEvents(); primary.changed()
    assert not primary.undo.isEnabled(), primary._history[-1][0]['floatingPanels']
    primary.cancel.click(); app.processEvents()
    assert w.floating_windows()['sliders.vhsv'] is b
    assert b._workspace_options['spacing']==17
    assert config.load_hotkey_config()['floatingWorkspaces']['sliders.vhsv']['spacing']==17
    for timer in w.findChildren(QTimer):timer.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
"""
    result = subprocess.run([sys.executable, '-c', scenario], capture_output=True, check=False,
                            text=True, encoding='utf-8', errors='replace', timeout=90,
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                                     PYTHONIOENCODING='utf-8'), cwd=Path(__file__).resolve().parents[1])
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]
