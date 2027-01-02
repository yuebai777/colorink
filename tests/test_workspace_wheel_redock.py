"""A docked wheel grip must restore its page through the real picker tab bar."""
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize('destination', ['right', 'bottom', 'column'])
def test_wheel_grip_returns_to_picker_tabs(tmp_path, destination):
    result = subprocess.run(
        [sys.executable, '-c', _SCENARIO, destination], cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                 PYTHONIOENCODING='utf-8'),
        check=False, capture_output=True, encoding='utf-8', errors='replace', timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]


_SCENARIO = r'''
import sys
from unittest.mock import patch
from PyQt6.QtCore import QPoint, QPointF, Qt, QTimer
from PyQt6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtWidgets import QApplication
from core import config
from ui.main_window import MainWindow

app = QApplication([])
order = ['hls', 'rgb', 'lch', 'hsv', 'vhsv']
enabled = ['hls', 'rgb', 'hsv']
cfg = config.default_hotkey_config()
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, colorSpaceModule='rgb',
           wheelModuleTabs=enabled, wheelModuleOrder=order, showModuleSwitchButton=True)
config.save_hotkey_config(cfg)

def settle():
    for _ in range(4):
        app.processEvents()

def drop(grip, target, point):
    assert grip.isVisible() and target.isVisible()
    args = (Qt.DropAction.MoveAction, grip.mime_data(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier)
    for cls in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
        event = cls(QPointF(point) if cls is QDropEvent else point, *args)
        app.sendEvent(target, event)
        assert event.isAccepted(), cls
    settle()

with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
    w = MainWindow()
    w.show()
    editor = w.open_workspace()
    settle()
    bar = w.picker_tab_bar
    page = w.wheel_panels['rgb']
    assert bar.tab_keys() == enabled and w.wheel_stack.currentWidget() is page
    destination = sys.argv[1]
    host = {
        'right': w.picker_drop.right_host,
        'bottom': w.picker_drop.bottom_host,
        'column': w.panel_host,
    }[destination]
    if destination == 'column':
        # Direct host drops mask an enabled tab, unlike the picker's edge zones.
        frame = host.frame_for('sliders.hsv')
        drop(w.wheel_grip_bar, host, frame.mapTo(host, QPoint(frame.width() // 2, 1)))
        assert w.cfg['wheelModuleTabs'] == enabled
    else:
        point = (QPoint(w.stack.width() - 2, w.stack.height() // 2) if destination == 'right'
                 else QPoint(w.stack.width() // 2, w.stack.height() - 2))
        drop(w.wheel_grip_bar, w.stack, point)
        assert w.cfg['wheelModuleTabs'] == ['hls', 'hsv']
    assert host.widget_for('wheel.rgb') is page and w.wheel_stack.indexOf(page) == -1
    assert bar.tab_keys() == ['hls', 'hsv'] and bar.current_key() == 'hls'

    editor.changed()  # Record the first drop without waiting for the idle timer.
    drop(host.frame_for('wheel.rgb').title_bar, bar, bar.tabRect(1).center())
    assert w.picker_drop.host_owning('wheel.rgb') is None
    assert bar.tab_keys() == enabled, bar.tab_keys()
    assert w.cfg['wheelModuleTabs'] == enabled
    if destination == 'column':
        assert bar.current_key() == 'hls', 'unmasking an enabled tab must not change selection'
        bar.setCurrentIndex(bar.tab_keys().index('rgb'))
    assert bar.current_key() == 'rgb' and w.wheel_stack.currentWidget() is page
    assert page.isVisible() and 'wheel.rgb' not in w._wheel_float_origin
    saved = config.load_hotkey_config()
    assert saved['wheelModuleTabs'] == enabled and saved['wheelModuleOrder'] == order
    if destination != 'column':
        editor.undo.click()
        settle()
        assert host.widget_for('wheel.rgb') is page and w.wheel_stack.indexOf(page) == -1
        assert bar.tab_keys() == w.cfg['wheelModuleTabs'] == ['hls', 'hsv']
    for timer in w.findChildren(QTimer):
        timer.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''
