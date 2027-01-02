"""Independent workspace faces, including the original two picker pages."""
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_faces_are_disjoint_and_import_safe():
    from ui.panels.flip import assign, hidden, valid_groups
    group = {'name': 'A', 'front': ['picker', 'history'], 'back': ['lab.visualizer'], 'flipped': False}
    assert valid_groups([group])
    assert not valid_groups([group, group])
    for bad in (None, [{}], [dict(group, front=['other'])], [dict(group, back=['history'])],
                [dict(group, back=[{}])], [dict(group, flipped='yes')]):
        assert not valid_groups(bad)
    assert hidden({'workspaceFlips': [group]}) == {'lab.visualizer'}
    moved = assign([group], 0, 'back', 'history')
    assert moved[0]['front'] == ['picker'] and moved[0]['back'] == ['lab.visualizer', 'history']
    assert 'history' in group['front']


def test_group_button_preference_is_strict_and_sparse():
    from ui.panels import flip
    from ui.workspace_presets import capture

    group = {'name': 'Tools', 'front': ['history'], 'back': ['mixer'], 'flipped': False, 'hotkey': 'F7'}
    enabled = dict(group, showButton=True)
    disabled = dict(group, showButton=False)
    for floating in (False, True):
        for record in (group, enabled, disabled):
            assert flip.valid_groups([record], floating=floating)
            assert flip.hotkey_target(record) == flip.hotkey_target(group)
            assert flip.hidden({flip.KEY: [record]}, floating=floating) == {'mixer'}
        for bad in (0, 1, None, 'false', [], {}):
            assert not flip.valid_groups([dict(group, showButton=bad)], floating=floating)
        assert flip.normalize([enabled], floating=floating) == [group]
        assert flip.normalize([disabled], floating=floating) == [disabled]

    snapshot = capture({flip.KEY: [enabled], flip.FLOATS: {'history': {'groups': [disabled]}}})
    assert snapshot[flip.KEY] == [group]
    assert snapshot[flip.FLOATS]['history']['groups'] == [disabled]
    assert enabled['showButton'] is True


def test_first_check_creates_suggested_pair_without_switching_views(tmp_path):
    from tests.test_workspace_drop import _run

    _run(tmp_path, r'''
    from PyQt6.QtTest import QTest
    from ui.panels import flip
    editor.cancel.click()
    strip = w.title_bar.face_buttons
    changes = []
    w.stack.currentChanged.connect(changes.append)
    for current in (0, 1):
        if w.stack.currentIndex() != current:
            w.toggle_picker_mode()
        settle()
        assert w.stack.currentIndex() == current
        changes.clear()
        w.open_workspace()
        editor.select(3)
        settle()
        switch = editor.flips.board.cards[0].show_button
        assert not changes and not flip.groups(w.cfg) and not editor.undo.isEnabled()
        assert not switch.isChecked() and not strip.isVisible()
        QTest.mouseClick(switch, Qt.MouseButton.LeftButton)
        settle()
        group, = flip.groups(w.cfg)
        assert group['front'] == ['wheel.hsv'] and group['back'] == ['oklab.visualizer']
        assert group['flipped'] == bool(current) and 'showButton' not in group
        assert not changes and w.stack.currentIndex() == current
        assert switch.isChecked() and strip.isVisible() and len(strip.buttons) == 1
        editor.undo.click()
        settle()
        assert not switch.isChecked() and not flip.groups(w.cfg) and not strip.isVisible()
        editor.cancel.click()
        settle()
''')


def test_flip_restores_each_slider_stack(tmp_path):
    from tests.test_workspace_drop import _run

    _run(tmp_path, r'''
    w.workspace_set_option('slidersTabs', True)
    w.workspace_set_option('showSlidersRGB', True)
    w.workspace_set_option('showSlidersMixer', True)
    w.save_panel_layout(tree.Tabs((hsv, history, rgb, 'mixer')))
    w.refresh_slider_visibility_and_order()
    settle()
    w.workspace_set_faces([dict(name='Tools', front=[hsv, history], back=[rgb, 'mixer'], flipped=False)])
    settle()
    for pid in (history, 'mixer'):
        host.select_drop_page(pid)
        settle()
        assert host.current_panel_id() == pid, host.tree()
        w.workspace_flip(0)
        settle()
    assert host.current_panel_id() == history, host.tree()
    w.workspace_flip(0)
    settle()
    assert host.current_panel_id() == 'mixer', host.tree()
''')


def test_faces_in_real_window(tmp_path):
    result = subprocess.run([sys.executable, '-c', _SCENARIO], capture_output=True, check=False,
                            text=True, encoding='utf-8', errors='replace', timeout=90,
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path),
                                     PYTHONIOENCODING='utf-8'), cwd=Path(__file__).resolve().parents[1])
    assert result.returncode == 0, result.stdout + result.stderr[-2200:]


def test_removing_last_active_member_flips_to_the_filled_face():
    from ui.panels import flip

    group = {"name": "Tools", "front": ["sliders.rgb"],
             "back": ["sliders.hsv"], "flipped": False}
    removed = flip.remove_module([group], "sliders.rgb")
    assert removed[0]["front"] == []
    assert removed[0]["back"] == ["sliders.hsv"]
    assert removed[0]["flipped"] is True

    detached = flip.assign([group], None, None, "sliders.rgb")
    assert detached[0]["front"] == []
    assert detached[0]["flipped"] is True

    floating = flip.remove_module([group], "sliders.rgb", floating=True)
    assert floating[0]["flipped"] is True


def test_keep_members_flips_a_group_when_its_active_face_is_emptied():
    from ui.window.float_workspace import _keep_members

    groups = [
        {"name": "A", "front": ["history"], "back": ["mixer"], "flipped": False},
        {"name": "B", "front": ["sliders.rgb"], "back": ["sliders.hsv"], "flipped": False},
    ]
    kept = _keep_members(groups, ("mixer",))
    assert kept[0]["front"] == [] and kept[0]["back"] == ["mixer"]
    assert kept[0]["flipped"] is True
    assert kept[1]["front"] == [] and kept[1]["back"] == []


def _flip_editor_main(groups):
    from copy import deepcopy
    from types import SimpleNamespace
    from ui.panels import flip

    main = SimpleNamespace(cfg={flip.KEY: deepcopy(groups)}, edits=[], floating_scope=False)

    def commit(result, enable=None):
        main.edits.append(result)
        main.cfg[flip.KEY] = result

    main.workspace_set_faces = commit
    main.workspace_display_faces = lambda value: flip.expand_picker(
        value, ["wheel.hsv"], flip.LAB
    )
    return main


def test_flip_editor_edits_preserve_a_saved_legacy_picker_slot(app, monkeypatch):
    from copy import deepcopy
    from PyQt6.QtWidgets import QInputDialog
    from ui.workspace_flips import FlipEditor

    picker = {
        "name": "Picker", "front": ["picker", "sliders.rgb"],
        "back": ["lab.visualizer"], "flipped": False, "hotkey": "F7",
    }
    tools = {"name": "Tools", "front": ["history"], "back": ["mixer"], "flipped": False}
    for action in ("activate", "add_group", "dissolve", "rename"):
        main = _flip_editor_main([deepcopy(picker), deepcopy(tools)])
        editor = FlipEditor(main)
        assert editor._groups()[0]["front"][0] == "wheel.hsv"
        if action == "activate":
            editor.activate(0, "back")
        elif action == "add_group":
            editor.add_group()
            app.processEvents()
        elif action == "dissolve":
            editor.dissolve(1)
        else:
            monkeypatch.setattr(
                QInputDialog, "getText",
                lambda *a, **k: ("Renamed", True),
            )
            editor.rename(0)
        saved = main.cfg["workspaceFlips"][0]
        assert saved["front"][0] == "picker"
        assert saved.get("hotkey") == "F7"
        if action == "activate":
            assert saved["flipped"] is True
        elif action == "rename":
            assert saved["name"] == "Renamed"
        editor.deleteLater()
        app.processEvents()


def test_flip_editor_rename_cleans_input_and_abandons_concurrent_changes(app, monkeypatch):
    from copy import deepcopy
    from PyQt6.QtWidgets import QInputDialog
    from ui.workspace_flips import FlipEditor

    original = [{"name": "Old", "front": ["history"],
                 "back": ["mixer"], "flipped": False}]
    main = _flip_editor_main(original)
    editor = FlipEditor(main)
    monkeypatch.setattr(
        QInputDialog, "getText",
        lambda *a, **k: ("  A\tB\nC  ", True),
    )
    editor.rename(0)
    assert main.cfg["workspaceFlips"][0]["name"] == "A B C"

    before = deepcopy(main.cfg["workspaceFlips"])
    main.edits.clear()

    def concurrent(*_args, **_kwargs):
        main.cfg["workspaceFlips"] = [{
            "name": "Other", "front": ["history"], "back": ["mixer"], "flipped": False,
        }]
        return ("ShouldNotApply", True)

    monkeypatch.setattr(QInputDialog, "getText", concurrent)
    editor.rename(0)
    assert main.cfg["workspaceFlips"][0]["name"] == "Other"
    assert main.edits == []

    editor.activate(5, "back")
    editor.set_show_button(5, False)
    editor.dissolve(5)
    editor.rename(5)
    assert main.cfg["workspaceFlips"][0]["name"] == "Other"
    editor.deleteLater()
    app.processEvents()


_SCENARIO = r'''
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication, QPushButton, QMenu
from PyQt6.QtCore import QTimer, QPoint
from core import config
from ui.main_window import MainWindow
from ui.workspace_presets import capture, _encode, _decode
app = QApplication([])
cfg = config.default_hotkey_config()
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, panelDrag=False, language='zh',
           showSlidersRGB=False, showSlidersHistory=True, showSlidersMixer=True)
config.save_hotkey_config(cfg)
with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
    w = MainWindow()
    w.show()
    app.processEvents()
    w.open_workspace()
    e = w.workspace_editor
    e.select(3)
    app.processEvents()
    f = e.flips
    assert f.isVisible()
    assert not e.undo.isEnabled() and not w.cfg.get('workspaceFlips')
    from ui.workspace_flips import _Face, _Member
    def face(i, side):
        return next(x for x in f.scroll.widget().findChildren(_Face) if x.index == i and x.side == side)
    def select_rgb(menu, *args):
        return next(a for a in menu.actions() if a.data() == 'sliders.rgb')
    with patch.object(QMenu, 'exec', select_rgb):
        face(0, 'front').findChild(QPushButton, 'addMember').click()
    rgb = next(m for m in face(0,'front').findChildren(_Member) if m.pid == 'sliders.rgb')
    rgb.click()
    assert w.cfg['workspaceFlips'][0]['back'] == ['oklab.visualizer', 'sliders.rgb']
    e.undo.click()
    assert w.cfg['workspaceFlips'][0]['front'] == ['wheel.hsv', 'sliders.rgb']
    f.put(0, 'back', 'sliders.hsv')
    f.create.click()
    f.put(1, 'front', 'history')
    f.put(1, 'back', 'mixer')
    app.processEvents()
    visible = lambda: set(w.panel_host.visible_panels())
    assert w.stack.currentIndex() == 0 and {'sliders.rgb', 'history'} <= visible()
    assert not {'sliders.hsv', 'mixer'} & visible()
    assert not hasattr(w, 'flip_bar')
    assert w.panel_host.visible_panels().index('sliders.rgb') < w.panel_host.visible_panels().index('history')
    assert w.workspace_visible('mixer') and w.workspace_visible('sliders.hsv')
    assert any(word in e.library._cards['mixer'].toolTip() for word in ('背面', 'Back'))
    # Dragging an already added module on its inactive side must reveal it
    # only after the gesture succeeds; an aborted drag stays on the same side.
    with patch.object(w, '_drag_from_library', return_value=False):
        w.workspace_drag('mixer', QPoint(20, 30))
    assert 'history' in visible() and 'mixer' not in visible()
    with patch.object(w, '_drag_from_library', return_value=True):
        w.workspace_drag('mixer', QPoint(20, 30))
    app.processEvents()
    assert 'mixer' in visible() and 'history' not in visible()
    e.undo.click()
    assert 'history' in visible() and 'mixer' not in visible()
    face(0,'back').findChild(QPushButton, 'faceTitle').click()
    assert w.stack.currentIndex() == 1 and 'sliders.hsv' in visible()
    w.toggle_picker_mode()
    assert w.stack.currentIndex() == 0
    w.toggle_picker_mode()
    assert w.stack.currentIndex() == 1 and {'sliders.hsv', 'history'} <= visible()
    assert not {'sliders.rgb', 'mixer'} & visible()
    w.workspace_flip(1)
    assert w.stack.currentIndex() == 1 and {'sliders.hsv', 'mixer'} <= visible()
    assert not {'sliders.rgb', 'history'} & visible()
    e.undo.click()
    assert w.stack.currentIndex() == 1 and 'history' in visible() and 'mixer' not in visible()
    f.board.cards[1].show_button.click()
    e.done.click()
    saved = config.load_hotkey_config()
    assert saved['workspaceFlips'][0]['flipped']
    assert saved['workspaceFlips'][1]['showButton'] is False
    snapshot = capture(saved)
    assert _decode(_encode('Saved',snapshot))[1]['workspaceFlips'] == saved['workspaceFlips']
    w.workspace_flip(0)
    assert w.stack.currentIndex() == 0 and 'sliders.rgb' in visible()
    assert w.float_panel('history', position=QPoint(100, 150))
    app.processEvents()
    win = w.floating_windows()['history']
    w.workspace_flip(1)
    app.processEvents()
    assert not win.isVisible() and 'mixer' in visible()
    w.workspace_flip(1)
    app.processEvents()
    assert win.isVisible() and 'mixer' not in visible()
    w.workspace_apply(snapshot)
    assert w.stack.currentIndex() == 1 and 'sliders.hsv' in visible()
    w.open_workspace()
    e.select(3)
    assert not f.board.cards[1].show_button.isChecked()
    f.board.cards[1].show_button.click()
    assert 'showButton' not in w.cfg['workspaceFlips'][1]
    f.dissolve(1)
    assert {'history','mixer'} <= visible()
    e.cancel.click()
    assert w.cfg['workspaceFlips'][1]['showButton'] is False
    assert 'history' in visible() and 'mixer' not in visible()
    w.workspace_apply(capture(cfg))
    assert not hasattr(w,'flip_bar') and not w.cfg.get('workspaceFlips')
    for timer in w.findChildren(QTimer): timer.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
'''


def test_deleting_or_missing_color_group_prunes_without_wiping_other_flip_groups():
    from ui.panels import flip, registry

    try:
        registry.register_color_groups([
            {'id': 'grp_1', 'name': '组一', 'visible': True},
            {'id': 'grp_2', 'name': '组二', 'visible': True},
            {'id': 'grp_3', 'name': '组三', 'visible': True},
        ])
        cfg = {
            flip.KEY: [
                {'name': '取色', 'front': ['color_group.grp_1', 'history'], 'back': ['mixer'], 'flipped': False},
                {'name': '仅色组', 'front': ['color_group.grp_2'], 'back': ['color_group.grp_3'], 'flipped': False},
            ]
        }
        assert len(flip.groups(cfg)) == 2

        # Unregister grp_1 and grp_2 (leaving only grp_3).
        registry.register_color_groups([{'id': 'grp_3', 'name': '组三', 'visible': True}])
        pruned = flip.groups(cfg)
        assert len(pruned) == 2
        assert pruned[0]['front'] == ['history']
        assert pruned[0]['back'] == ['mixer']
        assert pruned[1]['front'] == []
        assert pruned[1]['back'] == ['color_group.grp_3']
        assert pruned[1]['flipped'] is True
    finally:
        registry.register_color_groups([])
