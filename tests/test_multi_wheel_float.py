"""Exercise the floating module library with real wheels and offscreen Qt."""

import os
import subprocess
import sys
from itertools import combinations
from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QPoint, QPointF, QRect, Qt, QTimer
from PyQt6.QtGui import QDrag, QDragEnterEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QAbstractButton, QApplication, QTabBar

LEFT = Qt.MouseButton.LeftButton
PAIR = ('hls', 'vhsv')
TRIO = (*PAIR, 'rgb')


@pytest.mark.parametrize('scenario', ['two_wheels', 'center_drop', 'edge_drop', 'tabs_from_one', 'tabs_from_two'])
def test_multi_wheel_float(tmp_path, scenario):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, __file__, scenario], cwd=root, timeout=90, capture_output=True, check=False,
        encoding='utf-8', errors='replace',
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                 PYTHONPATH=str(root), PYTHONIOENCODING='utf-8'),
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]


def _settle():
    # Reparenting a wheel posts further layout requests to its new ancestors.
    for _ in range(4):
        QApplication.processEvents()


def _click(widget, pos=None):
    assert widget.isVisible() and widget.isEnabled(), widget.objectName()
    QTest.mouseClick(widget, LEFT, pos=pos if pos is not None else widget.rect().center())
    _settle()


def _card(editor, space):
    return editor.library.findChild(QAbstractButton, 'module_wheel.' + space)


def _visible(win):
    from ui.color_wheel import ColorWheel

    wheels = [wheel for wheel in win.findChildren(ColorWheel) if wheel.isVisible()]
    by_space = {wheel.native_color_values()[0]: wheel for wheel in wheels}
    assert len(by_space) == len(wheels), ('duplicate wheels', tuple(by_space))
    return by_space


def _check_tiles(main, win, spaces, rgb):
    wheels = _visible(win)
    assert set(wheels) == set(spaces), (spaces, 'visible:', tuple(wheels))
    assert main.color_wheel.isVisible()
    assert main.color_wheel.get_color() == main.color_state.current.rgb == rgb, (
        'main wheel', main.color_wheel.get_color(), 'shared', main.color_state.current.rgb, 'picked', rgb)

    boxes = {}
    for space, wheel in wheels.items():
        assert main.floating_windows()['wheel.' + space] is win
        assert wheel.get_color() == rgb, (space, wheel.get_color(), rgb)
        box = QRect(wheel.mapTo(win, QPoint()), wheel.size())
        assert box.isValid() and win.rect().contains(box), (space, box, win.rect())
        assert wheel.visibleRegion().contains(wheel.rect().center()), space
        boxes[space] = box
    for a, b in combinations(boxes.values(), 2):
        assert not a.intersects(b), boxes
    if 'rgb' in boxes:
        # A right-edge drop should place RGB beside HLS, not append it below VHSV.
        target, peer = boxes['hls'], boxes['rgb']
        assert max(target.top(), peer.top()) <= min(target.bottom(), peer.bottom()), boxes
    return wheels


def _pick(wheel):
    before = wheel.get_color()
    _click(wheel, wheel.rect().center() + QPoint(wheel.width() // 12, 0))
    assert wheel.get_color() != before, wheel.native_color_values()[0]
    return wheel.get_color()


def _drop_rgb(editor, win, target, *, edge=False):
    card = _card(editor, 'rgb')
    assert card.isVisible() and card.isEnabled()
    point = target.mapTo(win, target.rect().center())
    if edge:
        point.setX(target.mapTo(win, target.rect().topRight()).x() - 1)
    accepted = []

    # Only replace the platform drag loop. The card starts the drag and the
    # window receives its real payload at the chosen wheel position.
    def execute(drag, action):
        args = action, drag.mimeData(), LEFT, Qt.KeyboardModifier.NoModifier
        for event in (QDragEnterEvent(point, *args), QDragMoveEvent(point, *args),
                      QDropEvent(QPointF(point), *args)):
            QApplication.sendEvent(win, event)
            accepted.append(event.isAccepted())
        return action if all(accepted) else Qt.DropAction.IgnoreAction

    with patch.object(QDrag, 'exec', execute):
        QTest.mousePress(card, LEFT)
        QTest.mouseMove(card, card.rect().center() + QPoint(QApplication.startDragDistance() + 1, 0))
        QTest.mouseRelease(card, LEFT)
    _settle()
    assert accepted == [True, True, True], accepted


def _check_pages(win, spaces):
    bars = [bar for bar in win.findChildren(QTabBar) if bar.isVisible()]
    assert len(bars) == 1, ('expected tabs for', spaces, 'visible wheels:', tuple(_visible(win)))
    bar, = bars
    pages = []
    for index in range(bar.count()):
        _click(bar, bar.tabRect(index).center())
        pages.append(tuple(_visible(win)))
    assert sorted(pages) == sorted((space,) for space in spaces), ('visible per tab:', pages)


def _scenario(main, original, scenario):
    from core import config
    from ui.panels.floating import FloatingPanelWindow
    from ui.workspace_presets import capture

    primary = main.open_workspace()
    _click(primary.create_float)
    win, = (w for w in QApplication.topLevelWidgets()
            if isinstance(w, FloatingPanelWindow) and w.isVisible())
    # Leave room for the draft to grow on Qt's small virtual screen.
    win.move(win.screen().availableGeometry().topLeft())
    editor = main.editor_for(win)
    assert not win.panel_ids

    # With only one wheel, the user can choose tabs before a tab bar exists.
    initial = ('hls',) if scenario == 'tabs_from_one' else PAIR
    for space in initial:
        _click(_card(editor, space))
    _check_tiles(main, win, initial, main.color_state.current.rgb)

    rgb = _pick(main.color_wheel)
    wheels = _check_tiles(main, win, initial, rgb)
    rgb = _pick(wheels['hls'])
    wheels = _check_tiles(main, win, initial, rgb)

    if scenario in ('tabs_from_one', 'tabs_from_two'):
        _click(editor.nav_buttons[1])
        _click(editor._float_layout._stack)
        _click(editor.nav_buttons[0])
        if len(initial) > 1:
            _check_pages(win, initial)
        target, = _visible(win).values()
        _drop_rgb(editor, win, target)
        _check_pages(win, (*initial, 'rgb'))
        return

    spaces = PAIR
    if scenario == 'center_drop':
        _drop_rgb(editor, win, wheels['hls'])
        assert set(_visible(win)) == {'rgb', 'vhsv'}
        assert win.panel_host._tabs[0][1].pages == (('wheel.hls',), ('wheel.rgb',)), win.tree()
        _click(editor.undo)
        _check_tiles(main, win, PAIR, rgb)
        _click(editor.redo)
        assert set(_visible(win)) == {'rgb', 'vhsv'}
        _click(editor.done)
        saved = capture(config.load_hotkey_config())
        _click(primary.done)
        main.workspace_apply(capture(original))
        _settle()
        main.workspace_apply(saved)
        _settle()
        win = main.floating_windows()['wheel.hls']
        bar, = (b for b in win.findChildren(QTabBar) if b.isVisible())
        for index, space in enumerate(('hls', 'rgb')):
            _click(bar, bar.tabRect(index).center())
            assert set(_visible(win)) == {space, 'vhsv'}
        return
    if scenario == 'edge_drop':
        _drop_rgb(editor, win, wheels['hls'], edge=True)
        spaces = TRIO
        wheels = _check_tiles(main, win, spaces, rgb)
        rgb = _pick(wheels['rgb'])
        _check_tiles(main, win, spaces, rgb)

        _click(editor.undo)
        wheels = _check_tiles(main, win, PAIR, rgb)
        _drop_rgb(editor, win, wheels['hls'], edge=True)
        _check_tiles(main, win, TRIO, rgb)

    _click(editor.done)
    assert main.editor_for(win) is None
    _check_tiles(main, win, spaces, rgb)
    saved = capture(config.load_hotkey_config())
    _click(primary.done)

    # Unmount first: reapplying an unchanged layout can otherwise be a no-op.
    main.workspace_apply(capture(original))
    _settle()
    assert not main.floating_windows()
    rgb = _pick(main.color_wheel)
    main.workspace_apply(saved)
    _settle()
    win = main.floating_windows()['wheel.hls']
    wheels = _check_tiles(main, win, spaces, rgb)
    rgb = _pick(wheels['vhsv'])
    _check_tiles(main, win, spaces, rgb)

    _click(win.title_bar.btn_panels)
    editor = main.editor_for(win)
    _click(_card(editor, spaces[-1]))
    _check_tiles(main, win, spaces[:-1], rgb)
    _click(editor.cancel)
    _check_tiles(main, win, spaces, rgb)


if __name__ == '__main__':
    from core import config
    from ui.main_window import MainWindow

    scenario = sys.argv[1]
    app = QApplication([])
    cfg = config.default_hotkey_config()
    cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, panelDrag=False, colorSpaceModule='hsv')
    config.save_hotkey_config(cfg)
    with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
            patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
        window = MainWindow()
        window.show()
        _settle()
        try:
            _scenario(window, cfg, scenario)
        finally:
            for timer in window.findChildren(QTimer):
                timer.stop()
            window.hide()
            from tests.qt_cleanup import destroy_window
            destroy_window(window)
