"""Regression coverage for modular LAB/OKLab primary tabs."""

import json
import os
import subprocess
import sys
from pathlib import Path

from core import config
from ui.panels import layout_codec, registry

from tests.test_workspace_drop import _run


def test_fresh_default_is_single_oklab_tab(tmp_path):
    assert config.default_hotkey_config()["visualizerMode"] == "oklab"
    assert config.default_hotkey_config()["labVisualizerTabs"] == ["oklab"]
    assert config.default_hotkey_config()["labVisualizerOrder"] == ["lab", "oklab"]
    assert config.merge_imported_config({})["visualizerMode"] == "oklab"
    assert config.merge_imported_config({})["labVisualizerTabs"] == ["oklab"]
    _run(tmp_path, r"""
    lab, ok = registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID
    assert w.cfg["visualizerMode"] == "oklab"
    assert w.cfg["labVisualizerTabs"] == ["oklab"]
    cards = editor.library._cards
    assert not cards[lab].isChecked() and cards[ok].isChecked()
    w.toggle_picker_mode()
    settle()
    assert w.stack.currentIndex() == 1 and not w.stack.isHidden()
    assert w.picker_tab_bar.tab_keys() == ["oklab"]
    assert w.picker_tab_bar.current_key() == "oklab"
    assert w.lab_square.render_mode == "oklab" and w.pane_lab.isVisible()
""")


def test_legacy_config_and_legacy_preset_migration(tmp_path):
    legacy = config.merge_imported_config({
        "schemaVersion": 9, "visualizerMode": "lab",
        "labVisualizerOrder": ["oklab", "lab"],
    })
    assert legacy["visualizerMode"] == "lab"
    assert legacy["labVisualizerTabs"] == ["oklab", "lab"]
    other = config.merge_imported_config({"schemaVersion": 9, "visualizerMode": "oklab"})
    assert other["visualizerMode"] == "oklab"
    assert other["labVisualizerTabs"] == ["lab", "oklab"]

    snapshot = layout_codec.capture(config.default_hotkey_config())
    snapshot["visualizerMode"] = "lab"
    snapshot["labVisualizerOrder"] = ["oklab", "lab"]
    snapshot.pop("labVisualizerTabs")
    assert layout_codec.valid_snapshot(snapshot)
    raw = layout_codec.encode_preset("Legacy", snapshot)
    assert layout_codec.decode_preset(raw) == ("Legacy", snapshot)
    restored = {"visualizerMode": "oklab", "labVisualizerOrder": ["lab", "oklab"]}
    layout_codec.restore(restored, snapshot)
    assert restored["visualizerMode"] == "lab"
    assert restored["labVisualizerTabs"] == ["oklab", "lab"]
    layout_codec.restore(restored, layout_codec.capture({}))
    assert restored["visualizerMode"] == "oklab"
    assert restored["labVisualizerTabs"] == ["oklab"]
    for bad in ([], ["lab", "bogus"], ["lab", "lab"], "lab", None):
        rejected = layout_codec.capture(config.default_hotkey_config())
        rejected["labVisualizerTabs"] = bad
        assert not layout_codec.valid_snapshot(rejected), bad

    root = Path(__file__).resolve().parents[1]
    appdata = tmp_path
    folder = appdata / "Colorink"
    folder.mkdir()
    (folder / config.HOTKEY_CFG_NAME).write_text(json.dumps({
        "schemaVersion": 9, "visualizerMode": "lab",
        "labVisualizerOrder": ["oklab", "lab"],
        "onlyShowInCsp": False, "hideOnPopupMenu": False,
    }), encoding="utf-8")
    script = r"""
import os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, r"ROOT")
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from core import config
from ui.main_window import MainWindow
app = QApplication([])
migrated = config.load_hotkey_config()
assert migrated["visualizerMode"] == "lab"
assert migrated["labVisualizerTabs"] == ["oklab", "lab"]
with patch("core.memory_sync.MemorySyncThread.start"), \
     patch("core.global_hotkeys.bind_hotkey"), \
     patch("core.global_hotkeys.bind_mouse_hotkey"), \
     patch("core.global_hotkeys.unbind_all"):
    w = MainWindow()
    w.show()
    app.processEvents()
    assert w.cfg["visualizerMode"] == "lab"
    assert w.cfg["labVisualizerTabs"] == ["oklab", "lab"]
    if w.stack.currentIndex() != 1:
        w.toggle_picker_mode()
        app.processEvents()
    assert w.picker_tab_bar.tab_keys() == ["oklab", "lab"]
    assert w.picker_tab_bar.current_key() == "lab"
    assert w.lab_square.render_mode == "lab"
print("LEGACY CONFIG OK")
sys.stdout.flush()
os._exit(0)
"""
    result = subprocess.run(
        [sys.executable, "-c", script.replace("ROOT", str(root).replace("\\", "/"))],
        cwd=root, env=dict(os.environ, QT_QPA_PLATFORM="offscreen",
                           APPDATA=str(appdata), PYTHONIOENCODING="utf-8"),
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]
    assert "LEGACY CONFIG OK" in result.stdout


def test_module_library_toggle_add_remove_and_reopen_without_ghosts(tmp_path):
    _run(tmp_path, r"""
    bar = w.picker_tab_bar
    lab, ok = registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID
    cards = editor.library._cards
    assert not cards[lab].isChecked() and cards[ok].isChecked()
    cards[lab].click()
    settle()
    assert cards[lab].isChecked() and cards[ok].isChecked()
    assert bar.tab_keys() == ["lab", "oklab"]
    assert bar.current_key() == w.cfg["visualizerMode"] == w.lab_square.render_mode == "lab"
    cards[lab].click()
    settle()
    assert not cards[lab].isChecked() and cards[ok].isChecked()
    assert bar.tab_keys() == ["oklab"] and bar.current_key() == "oklab"
    assert w.cfg["showLabVisualizer"] and w.lab_square.render_mode == "oklab"
    cards[ok].click()
    settle()
    assert not cards[ok].isChecked() and not w.cfg["showLabVisualizer"]
    assert w.cfg["labVisualizerTabs"] == ["oklab"]
    assert not w.pane_lab.isVisible() and w.stack.currentIndex() == 0
    cards[lab].click()
    settle()
    assert cards[lab].isChecked() and not cards[ok].isChecked()
    assert w.cfg["showLabVisualizer"] and w.cfg["labVisualizerTabs"] == ["lab"]
    assert w.cfg["visualizerMode"] == "lab" and w.stack.currentIndex() == 1
    assert bar.tab_keys() == ["lab"] and w.lab_square.render_mode == "lab"
    cards[ok].click()
    settle()
    assert cards[lab].isChecked() and cards[ok].isChecked()
    assert bar.tab_keys() == ["lab", "oklab"] and not w.pane_lab.isHidden()
""")


_GRIP = r"""
    def below(pid):
        frame = host.frame_for(pid)
        return frame.mapTo(host, QPoint(frame.width() // 2, frame.height() - 2))
    def grip_move(grip, target, point):
        assert grip.isVisible() and target.isVisible()
        args = move, grip.mime_data(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        for cls in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
            class GripEvent(cls):
                def source(self):
                    return grip
            event = GripEvent(QPointF(point) if cls is QDropEvent else point, *args)
            app.sendEvent(target, event)
            assert event.isAccepted(), (grip.panel_id, cls)
        settle()
        editor.changed()
        settle()
"""


def test_sole_lab_docked_collapses_primary_and_returns_via_strip(tmp_path):
    _run(tmp_path, _GRIP + r"""
    from ui.panels import rearrange
    ok = registry.OKLAB_FLOAT_ID
    w.workspace_set_option("showColorWheel", False)
    settle()
    bar = w.picker_tab_bar
    assert w.stack.currentIndex() == 1 and bar.tab_keys() == ["oklab"]
    assert w.wheel_grip_bar.panel_id == ok
    grip_move(w.wheel_grip_bar, host, below(history))
    assert host.widget_for(ok).isVisible()
    assert w.stack.isHidden()
    assert bar.count() == 0 and bar.isVisible() and bar.height() >= 20
    assert w._picker_tab_source == "return" and not w.picker_tab_container.isHidden()
    assert w.cfg["labVisualizerTabs"] == ["oklab"]
    assert not w.workspace_visible(registry.LAB_FLOAT_ID)
    assert w.workspace_visible(ok)
    grip_move(host.frame_for(ok).title_bar, bar, bar.rect().center())
    assert not w.stack.isHidden() and w.stack.currentIndex() == 1
    assert bar.tab_keys() == ["oklab"] and bar.current_key() == "oklab"
    assert w.lab_square.render_mode == "oklab" and w.pane_lab.isVisible()
    assert w.picker_drop.host_owning(ok) is None
    assert w.cfg["labVisualizerTabs"] == ["oklab"]
""")


def test_docking_one_of_two_lab_tabs_and_hiding_without_ghost_resurrection(tmp_path):
    _run(tmp_path, _GRIP + r"""
    lab, ok = registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID
    w.workspace_set_option("labVisualizerTabs", ["lab", "oklab"])
    w.workspace_set_option("visualizerMode", "lab")
    w.toggle_picker_mode()
    settle()
    bar = w.picker_tab_bar
    assert w.stack.currentIndex() == 1 and bar.tab_keys() == ["lab", "oklab"]
    assert bar.current_key() == "lab"
    grip_move(w.wheel_grip_bar, host, below(history))
    assert host.widget_for(lab).isVisible()
    assert w.cfg["labVisualizerTabs"] == ["oklab"]
    assert w.cfg["visualizerMode"] == "oklab"
    assert bar.tab_keys() == ["oklab"] and w.pane_lab.isVisible()
    assert w.workspace_hide(lab)
    settle()
    assert not w.picker_drop.host_owning(lab)
    assert not w.workspace_visible(lab)
    assert w.cfg["showLabVisualizer"] and w.cfg["labVisualizerTabs"] == ["oklab"]
    assert bar.tab_keys() == ["oklab"] and bar.current_key() == "oklab"
    assert w.pane_lab.isVisible() and w.lab_square.render_mode == "oklab"
    w._sync_picker_tab_bar()
    assert bar.tab_keys() == ["oklab"]
    grip_move(w.wheel_grip_bar, host, below(history))
    assert host.widget_for(ok).isVisible()
    assert w.workspace_hide(ok)
    settle()
    assert not w.picker_drop.host_owning(ok)
    assert not w.workspace_visible(ok) and not w.workspace_visible(lab)
    assert not w.cfg["showLabVisualizer"]
    assert w.cfg["labVisualizerTabs"] == ["oklab"]
""")


def test_floating_lab_window_coexists_with_main_lab_tabs(tmp_path):
    _run(tmp_path, r"""
    from ui.window.placements import workspace_layout
    ok = registry.OKLAB_FLOAT_ID
    w.toggle_picker_mode()
    settle()
    assert w.stack.currentIndex() == 1 and w.picker_tab_bar.tab_keys() == ["oklab"]
    assert w.float_lab_view(pid=ok, position=QPoint(100, 150))
    settle()
    layout = workspace_layout(w)
    assert layout.lab_tabs == ("oklab",)
    assert w.workspace_visible(ok) and w.workspace_floating(ok)
    assert w.picker_tab_bar.tab_keys() == ["oklab"]
    assert w.stack.currentIndex() == 1 and w.pane_lab.isVisible()
    assert w.lab_square.render_mode == "oklab"
    floating = w.floating_windows()[ok]
    page = floating.panel(ok)
    assert page.lab_square is not w.lab_square
    assert page.lab_square.render_mode == "oklab"
    w.workspace_hide(ok)
    settle()
    assert w.floating_windows()[ok] is floating
    assert w.workspace_floating(ok) and not w.workspace_visible(ok)
    assert not w.cfg["showLabVisualizer"]
    assert w.cfg["labVisualizerTabs"] == ["oklab"]
""")
