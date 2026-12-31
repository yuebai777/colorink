"""Regression tests for stacking panels (e.g. MixingPad) vertically in the picker's column."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ui.panels import layout_codec, registry, store, tree


def _run_qt(tmp_path: Path, body: str) -> None:
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-c", _HARNESS + body + _TEARDOWN],
        cwd=Path(__file__).resolve().parents[1],
        env=dict(
            os.environ,
            QT_QPA_PLATFORM="offscreen",
            APPDATA=str(tmp_path),
            PYTHONIOENCODING="utf-8",
        ),
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]


# ── Pure data / codec / store tests ─────────────────────────────────────────


def test_store_and_codec_support_bottom_and_window_top_dock_slots():
    assert "bottom" in store.DOCK_SLOTS
    assert "window_top" in store.DOCK_SLOTS
    right_tree = tree.Split(
        tree.VERTICAL,
        (
            tree.Leaf(registry.SWATCH_BAR),
            tree.Leaf(registry.SHADING_RAMP),
            tree.Leaf(registry.MIXER),
            tree.Leaf("sliders.hsv"),
            tree.Leaf("sliders.rgb"),
            tree.Leaf(registry.HISTORY),
        ),
        (),
        False,
    )
    bottom_tree = tree.Leaf(registry.MIXING_PAD)
    wtop_tree = tree.Leaf("sliders.oklab")
    cfg = {
        "showSlidersMixingPad": True,
        "showSlidersOKLab": True,
        "pickerDocks": {
            "window_top": store.dump(wtop_tree),
            "right": store.dump(right_tree),
            "bottom": store.dump(bottom_tree),
        },
        "panelLayout": store.dump(tree.Split(tree.VERTICAL, ())),
    }

    loaded = store.load_picker_docks_from(cfg, strict=True)
    assert set(loaded.keys()) == {"window_top", "right", "bottom"}
    assert loaded["window_top"].panels() == ("sliders.oklab",)
    assert loaded["bottom"].panels() == (registry.MIXING_PAD,)
    assert {registry.MIXING_PAD, "sliders.oklab"} <= store.dock_claims(cfg)

    snap = layout_codec.capture(cfg)
    assert layout_codec.valid_snapshot(snap)
    raw = layout_codec.encode_preset("PickerColumnMix", snap)
    name, decoded = layout_codec.decode_preset(raw)
    assert name == "PickerColumnMix"
    assert decoded["pickerDocks"]["window_top"] == snap["pickerDocks"]["window_top"]
    assert decoded["pickerDocks"]["bottom"] == snap["pickerDocks"]["bottom"]
    assert layout_codec.layout_signature(decoded) == layout_codec.layout_signature(snap)

    # Strict validation rejects duplicate placement across window_top / bottom / panelLayout / right.
    dup = dict(snap)
    dup["panelLayout"] = store.dump(tree.Leaf(registry.MIXING_PAD))
    assert not layout_codec.valid_snapshot(dup)
    dup_side = dict(snap)
    dup_side["pickerDocks"] = {
        "bottom": store.dump(tree.Leaf(registry.MIXING_PAD)),
        "right": store.dump(tree.Leaf(registry.MIXING_PAD)),
    }
    assert not layout_codec.valid_snapshot(dup_side)
    dup_wtop = dict(snap)
    dup_wtop["pickerDocks"] = {
        "window_top": store.dump(tree.Leaf("sliders.oklab")),
        "top": store.dump(tree.Leaf("sliders.oklab")),
    }
    assert not layout_codec.valid_snapshot(dup_wtop)


# ── Live Qt geometry & interaction regressions ──────────────────────────────


_HARNESS = r"""
from unittest.mock import patch
from PyQt6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, Qt, QThreadPool, QTimer
from PyQt6.QtGui import QDrag, QDragEnterEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtWidgets import QApplication
from core import config
from ui.main_window import MainWindow
from ui.panels import rearrange, registry, store, tree
from ui.panels.drag import PANEL_MIME

app = QApplication([])
cfg = config.default_hotkey_config()
for _g in config.SLIDER_GROUPS:
    cfg[f"showSliders{_g}"] = False
cfg.update(
    onlyShowInCsp=False,
    hideOnPopupMenu=False,
    panelDrag=True,
    slidersTabs=False,
    showSlidersSwatchBar=True,
    showSlidersShadingRamp=True,
    showSlidersMixer=True,
    showSlidersHSV=True,
    showSlidersRGB=True,
    showSlidersHistory=True,
    showSlidersMixingPad=True,
)
config.save_hotkey_config(cfg)


def settle(rounds=6):
    for _ in range(rounds):
        app.processEvents()


def rect_in(win, widget) -> QRect:
    return QRect(widget.mapTo(win, QPoint(0, 0)), widget.size())


def drop_panel_on(target_widget, local_pos: QPoint, panel_id: str):
    mime = QMimeData()
    mime.setData(PANEL_MIME, panel_id.encode("utf-8"))
    actions = Qt.DropAction.MoveAction | Qt.DropAction.CopyAction
    ev_enter = QDragEnterEvent(
        local_pos, actions, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    app.sendEvent(target_widget, ev_enter)
    ev_move = QDragMoveEvent(
        local_pos, actions, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    app.sendEvent(target_widget, ev_move)
    ev_drop = QDropEvent(
        QPointF(local_pos), actions, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    app.sendEvent(target_widget, ev_drop)
    assert ev_drop.isAccepted(), (panel_id, local_pos)
    settle()


def close_win(win):
    if hasattr(win, "finish_all_workspaces"):
        win.finish_all_workspaces()
    app.removeEventFilter(win)
    for timer in win.findChildren(QTimer):
        timer.stop()
    win.hide()
    settle()
    for top in app.topLevelWidgets():
        for pool in top.findChildren(QThreadPool):
            assert pool.waitForDone(10000)
    win.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


with patch("core.memory_sync.MemorySyncThread.start"), \
     patch("core.global_hotkeys.bind_hotkey"), \
     patch("core.global_hotkeys.bind_mouse_hotkey"), \
     patch("core.global_hotkeys.unbind_all"):
"""

_TEARDOWN = r"""
"""


def test_mixing_pad_stacks_above_and_below_picker_on_same_side_with_persistence(tmp_path):
    """Exact reported layout: sliders in right column, MixingPad stacks directly below/above picker."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    # Reproduce the reported starting layout:
    # Right side holds swatches/ramp/mixer/HSV/RGB/history; MixingPad remains in full-width panel_host.
    right_panels = (
        registry.SWATCH_BAR,
        registry.SHADING_RAMP,
        registry.MIXER,
        "sliders.hsv",
        "sliders.rgb",
        registry.HISTORY,
    )
    assert pdrop.apply_panel_drop(right_panels, rearrange.RIGHT)
    settle()
    assert w.panel_host.visible_panels() == (registry.MIXING_PAD,)
    assert pdrop.right_container.isVisible()

    # 1. Drop MixingPad onto BOTTOM edge of the picker -> must stack below picker in the LEFT column!
    drop_panel_on(w.stack, QPoint(w.stack.width() // 2, w.stack.height() - 6), registry.MIXING_PAD)
    w._adjust_content_height()
    settle()

    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    assert not w.panel_host.visible_panels()
    assert w.sliders_container.isHidden()
    assert pdrop.bottom_container.isVisible()

    stack_r = rect_in(w, w.stack)
    pad_r = rect_in(w, pdrop.bottom_container)
    right_r = rect_in(w, pdrop.right_container)
    assert abs(pad_r.left() - stack_r.left()) <= 2, (pad_r, stack_r)
    assert abs(pad_r.width() - stack_r.width()) <= 2, (pad_r, stack_r)
    assert pad_r.top() >= stack_r.bottom(), (pad_r, stack_r)
    assert pad_r.right() < right_r.left(), (pad_r, right_r)
    assert stack_r.height() >= 150 and pad_r.height() >= 100, (stack_r, pad_r)

    # Bottom-left preview box must stay above MixingPad without overlapping it.
    w.cfg["previewBoxPosition"] = "bottom-left"
    w.preview_box.position_mode = "bottom-left"
    w.update_geometries()
    settle()
    if w.preview_box.isVisible():
        prev_r = rect_in(w, w.preview_box)
        assert prev_r.bottom() <= pad_r.top(), (prev_r, pad_r)

    # 2. Persist and restart: MixingPad must remain below picker on the same side.
    saved_cfg = config.load_hotkey_config()
    assert "bottom" in saved_cfg.get("pickerDocks", {})
    close_win(w)

    w2 = MainWindow()
    w2.show()
    settle()
    pdrop2 = w2.picker_drop
    assert pdrop2.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    assert not w2.panel_host.visible_panels()
    stack_r2 = rect_in(w2, w2.stack)
    pad_r2 = rect_in(w2, pdrop2.bottom_container)
    right_r2 = rect_in(w2, pdrop2.right_container)
    assert abs(pad_r2.left() - stack_r2.left()) <= 2, (pad_r2, stack_r2)
    assert abs(pad_r2.width() - stack_r2.width()) <= 2, (pad_r2, stack_r2)
    assert pad_r2.top() >= stack_r2.bottom(), (pad_r2, stack_r2)
    assert pad_r2.right() < right_r2.left(), (pad_r2, right_r2)

    # 3. Drop MixingPad onto TOP edge of the picker -> must stack ABOVE picker in the SAME LEFT column!
    drop_panel_on(w2.stack, QPoint(w2.stack.width() // 2, 6), registry.MIXING_PAD)
    w2._adjust_content_height()
    settle()

    assert pdrop2.top_host.visible_panels() == (registry.MIXING_PAD,)
    assert not pdrop2.bottom_host.visible_panels()
    assert pdrop2.bottom_container.isHidden()
    assert pdrop2.top_container.isVisible()

    stack_r3 = rect_in(w2, w2.stack)
    top_r3 = rect_in(w2, pdrop2.top_container)
    right_r3 = rect_in(w2, pdrop2.right_container)
    assert abs(top_r3.left() - stack_r3.left()) <= 2, (top_r3, stack_r3)
    assert abs(top_r3.width() - stack_r3.width()) <= 2, (top_r3, stack_r3)
    assert top_r3.bottom() <= stack_r3.top(), (top_r3, stack_r3)
    assert top_r3.right() < right_r3.left(), (top_r3, right_r3)

    # 4. Mirror case: sliders on LEFT, picker on RIGHT -> MixingPad stacks on RIGHT side below picker!
    assert pdrop2.apply_panel_drop(right_panels, rearrange.LEFT)
    settle()
    # Bottom-most 4px of stack touches middle_row bottom when panel_host is empty -> WINDOW_BOTTOM rim;
    # 24px above stack bottom stays cleanly in stack's lower quarter -> same-column BOTTOM!
    rim_hit = pdrop2.drop_target_at(
        w2.stack.mapToGlobal(QPoint(w2.stack.width() // 2, w2.stack.height() - 4)),
        (registry.MIXING_PAD,),
    )
    assert rim_hit is not None and rim_hit[0] == rearrange.WINDOW_BOTTOM, rim_hit
    drop_panel_on(w2.stack, QPoint(w2.stack.width() // 2, w2.stack.height() - 24), registry.MIXING_PAD)
    w2._adjust_content_height()
    settle()

    assert pdrop2.left_container.isVisible()
    assert pdrop2.right_container.isHidden()
    assert pdrop2.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    left_r4 = rect_in(w2, pdrop2.left_container)
    stack_r4 = rect_in(w2, w2.stack)
    bot_r4 = rect_in(w2, pdrop2.bottom_container)
    assert bot_r4.left() > left_r4.right(), (bot_r4, left_r4)
    assert abs(bot_r4.left() - stack_r4.left()) <= 2, (bot_r4, stack_r4)
    assert abs(bot_r4.width() - stack_r4.width()) <= 2, (bot_r4, stack_r4)
    assert bot_r4.top() >= stack_r4.bottom(), (bot_r4, stack_r4)

    close_win(w2)
""",
    )


def test_bottom_slot_supports_library_drag_undo_floating_return_and_flip_groups(tmp_path):
    """Library drag, workspace Undo/Redo, floating drop, and flip groups work with bottom_host."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    # Put sliders in right column and start with MixingPad disabled so we can drag it from Library.
    w.cfg["showSlidersMixingPad"] = False
    w.refresh_slider_visibility_and_order()
    assert pdrop.apply_panel_drop(("sliders.hsv", "sliders.rgb", registry.HISTORY), rearrange.RIGHT)
    settle()

    editor = w.open_workspace()
    settle()

    # 1. Drag MixingPad from Module Library onto picker BOTTOM.
    def _exec_drag(drag_obj, action):
        args = (
            Qt.DropAction.MoveAction,
            drag_obj.mimeData(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        pt = QPoint(w.stack.width() // 2, w.stack.height() - 6)
        for cls in (QDragEnterEvent, QDragMoveEvent):
            ev = cls(pt, *args)
            app.sendEvent(w.stack, ev)
            assert ev.isAccepted(), cls
        ev_drop = QDropEvent(QPointF(pt), *args)
        app.sendEvent(w.stack, ev_drop)
        assert ev_drop.isAccepted()
        return Qt.DropAction.MoveAction

    with patch.object(QDrag, "exec", _exec_drag):
        w.workspace_drag(registry.MIXING_PAD, QPoint(8, 8))
    settle()

    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    assert w.workspace_visible(registry.MIXING_PAD)

    # Undo removes MixingPad from bottom_host; Redo restores it.
    editor.undo.click()
    settle()
    assert not pdrop.bottom_host.visible_panels()
    assert pdrop.bottom_container.isHidden()

    editor.redo.click()
    settle()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    assert pdrop.bottom_container.isVisible()

    # 2. Flip group masking hides bottom_container cleanly and flipping back restores it.
    w.workspace_set_faces([
        dict(name="Mix", front=[registry.MIXING_PAD], back=[registry.MIXER], flipped=False),
    ])
    settle()
    assert pdrop.bottom_container.isVisible()
    w.workspace_flip(0)
    settle()
    assert pdrop.bottom_container.isHidden()
    assert not pdrop.bottom_host.visible_panels()
    w.workspace_flip(0)
    settle()
    assert pdrop.bottom_container.isVisible()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)

    editor.done.click()
    settle()

    # 3. Floating MixingPad dropped onto picker BOTTOM lands back in bottom_host.
    w.cfg["panelDrag"] = True
    w.refresh_slider_visibility_and_order()
    settle()
    assert w.float_panel(registry.MIXING_PAD)
    settle()
    assert registry.MIXING_PAD in w.floating_windows()
    assert pdrop.bottom_container.isHidden()

    bot_global = w.stack.mapToGlobal(QPoint(w.stack.width() // 2, w.stack.height() - 6))
    w._floating_moving(registry.MIXING_PAD, bot_global)
    assert pdrop._indicator is not None and pdrop._indicator.isVisible()
    w._floating_dropped(registry.MIXING_PAD, bot_global)
    settle()
    assert registry.MIXING_PAD not in w.floating_windows()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    assert pdrop.bottom_container.isVisible()

    close_win(w)
""",
    )


def test_top_wheel_does_not_stretch_past_hint_flip_masked_side_keeps_bottom_slot_and_grip_overhead(tmp_path):
    """Regression checks for top fill-holder stretch, flip-masked side routing, and edit grip overhead."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.cfg.update(
        showPickerSwatches=True,
        previewBoxPosition="top-left",
        showSlidersHSL=True,
        showSlidersLAB=True,
        showSlidersOKLab=True,
        showSlidersOKLCh=True,
    )
    w.refresh_slider_visibility_and_order()
    w.show()
    settle()
    pdrop = w.picker_drop

    # 1. Docked wheel in top_host alongside a much taller right column must NOT stretch top_container
    #    past its square hint or drift preview_box above the main stack.
    tall_right = (
        registry.SWATCH_BAR,
        registry.SHADING_RAMP,
        registry.MIXER,
        "sliders.hsv",
        "sliders.rgb",
        "sliders.hsl",
        "sliders.lab",
        "sliders.oklab",
        "sliders.oklch",
        registry.HISTORY,
        registry.MIXING_PAD,
    )
    assert pdrop.apply_panel_drop(tall_right, rearrange.RIGHT)
    assert pdrop.apply_panel_drop(("wheel.rgb",), rearrange.TOP)
    w._adjust_content_height()
    settle()
    assert pdrop.top_container.height() <= pdrop.top_host.column_hint() + 4
    stack_y = w.stack.mapTo(w, QPoint(0, 0)).y()
    assert abs(w.preview_box.y() - stack_y) <= 12, (w.preview_box.y(), stack_y)

    # 2. Edit-mode grip overhead accounts for the taller right column, not just picker_column.
    w.cfg["panelDrag"] = False
    w.refresh_slider_visibility_and_order()
    w._adjust_content_height()
    settle()
    h_normal = w.height()
    w.cfg["panelDrag"] = True
    w.refresh_slider_visibility_and_order()
    w._adjust_content_height()
    settle()
    h_edit = w.height()
    assert abs(w._edit_grip_height_overhead() - (h_edit - h_normal)) <= 2, (
        w._edit_grip_height_overhead(), h_edit - h_normal
    )

    # 3. Flip-masked right column still counts as an active side dock.
    pdrop.remove_panel("wheel.rgb")
    for pid in tall_right:
        pdrop.remove_panel(pid)
    assert pdrop.apply_panel_drop(("sliders.hsv",), rearrange.RIGHT)
    w.workspace_set_faces([
        dict(name="Side", front=["sliders.hsv"], back=["sliders.rgb"], flipped=True),
    ])
    settle()
    assert not pdrop.right_host.visible_panels()
    assert pdrop._has_side_docks()
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    settle()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)

    # 4. Disabling picker keeps picker_inner_stack unhidden so re-enabling stack never gets masked.
    w.cfg["showColorWheel"] = False
    w.cfg["showLabVisualizer"] = False
    w._sync_main_picker_visibility()
    settle()
    assert not pdrop.picker_inner_stack.isHidden()
    w.cfg["showColorWheel"] = True
    w._sync_main_picker_visibility()
    settle()
    assert w.stack.isVisible()

    close_win(w)
""",
    )


def test_order_independence_fullwidth_top_and_bottom_rims_guide_rails_and_margins(tmp_path):
    """Order-independent bottom slot, full-width top/bottom rims, guide rails, adaptive lip & margins."""
    _run_qt(
        tmp_path,
        r"""
    from ui.panels.drag import _begin_panel_drag, _end_panel_drag

    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    # 1. Order-independence: in single-column mode, drop MixingPad onto picker BOTTOM FIRST,
    #    confirm single-column margin aligns with panel_host, THEN drag sliders to RIGHT.
    drop_panel_on(w.stack, QPoint(w.stack.width() // 2, w.stack.height() - 12), registry.MIXING_PAD)
    w._adjust_content_height()
    settle()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    assert pdrop.bottom_host._non_picker_side_margin == w.panel_host._non_picker_side_margin > 0

    # Single-column drag must NOT show full-width top/bottom guide rails.
    _begin_panel_drag(panel_id=registry.MIXING_PAD)
    settle()
    assert pdrop._top_guide is None or pdrop._top_guide.isHidden()
    assert pdrop._bottom_guide is None or pdrop._bottom_guide.isHidden()
    _end_panel_drag(panel_id=registry.MIXING_PAD)
    settle()

    right_panels = (
        registry.SWATCH_BAR,
        registry.SHADING_RAMP,
        registry.MIXER,
        "sliders.hsv",
        "sliders.rgb",
        registry.HISTORY,
    )
    assert pdrop.apply_panel_drop(right_panels, rearrange.RIGHT)
    w._adjust_content_height()
    settle()

    # MixingPad stayed automatically below the picker in the LEFT column (zero second drag!).
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    assert not w.panel_host.visible_panels()
    assert w.sliders_container.isHidden()
    assert pdrop.bottom_host._non_picker_side_margin == 0
    stack_r = rect_in(w, w.stack)
    bot_r = rect_in(w, pdrop.bottom_container)
    right_r = rect_in(w, pdrop.right_container)
    assert abs(bot_r.left() - stack_r.left()) <= 2 and abs(bot_r.width() - stack_r.width()) <= 2
    assert bot_r.right() < right_r.left()

    # 2. Non-panel drags (floating window move off-window / flip-group reorder) must NOT show guides.
    _begin_panel_drag()
    settle()
    assert pdrop._top_guide is None or pdrop._top_guide.isHidden()
    assert pdrop._bottom_guide is None or pdrop._bottom_guide.isHidden()
    _end_panel_drag()
    settle()

    # Sole wheel drag must NOT show guides (cannot detach the only visible wheel).
    w.cfg["wheelModuleTabs"] = ["hsv"]
    w._sync_wheel_stack()
    settle()
    _begin_panel_drag(panel_id="wheel.hsv")
    settle()
    assert pdrop._top_guide is None or pdrop._top_guide.isHidden()
    assert pdrop._bottom_guide is None or pdrop._bottom_guide.isHidden()
    _end_panel_drag(panel_id="wheel.hsv")
    settle()
    w.cfg["wheelModuleTabs"] = ["hsv", "rgb"]
    w._sync_wheel_stack()
    settle()

    # Real panel QDrag shows guide rails for BOTH empty full-width top & bottom in multi-column mode,
    # and hides them immediately when drag ends.
    _begin_panel_drag(panel_id=registry.MIXING_PAD)
    settle()
    assert pdrop._top_guide is not None and pdrop._top_guide.isVisible()
    assert pdrop._bottom_guide is not None and pdrop._bottom_guide.isVisible()
    _end_panel_drag(panel_id=registry.MIXING_PAD)
    settle()
    assert pdrop._top_guide.isHidden() and pdrop._bottom_guide.isHidden()

    # 3. Drag MixingPad to bottom outer rim (WINDOW_BOTTOM) -> enters full-width panel_host!
    mid_r = rect_in(w, pdrop.middle_row)
    bot_rim_local = QPoint(pdrop.middle_row.width() // 2, pdrop.middle_row.height() - 3)
    drop_panel_on(pdrop.middle_row, bot_rim_local, registry.MIXING_PAD)
    w._adjust_content_height()
    settle()
    assert w.panel_host.visible_panels() == (registry.MIXING_PAD,)
    assert not pdrop.bottom_host.visible_panels()
    assert w.sliders_container.isVisible()
    full_bot_r = rect_in(w, w.sliders_container)
    assert full_bot_r.width() >= mid_r.width() - 4, (full_bot_r, mid_r)

    # Now panel_host is occupied, so bottom guide rail stays hidden while top guide rail still shows!
    _begin_panel_drag(panel_id=registry.MIXING_PAD)
    settle()
    assert pdrop._top_guide is not None and pdrop._top_guide.isVisible()
    assert pdrop._bottom_guide is None or pdrop._bottom_guide.isHidden()
    _end_panel_drag(panel_id=registry.MIXING_PAD)
    settle()

    # 4. Drag MixingPad to TitleBar (WINDOW_TOP) -> enters full-width window_top_host above middle_row!
    drop_panel_on(w.title_bar, QPoint(w.title_bar.width() // 2, w.title_bar.height() // 2), registry.MIXING_PAD)
    w._adjust_content_height()
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.MIXING_PAD,)
    assert not w.panel_host.visible_panels()
    assert pdrop.window_top_container.isVisible()
    wtop_r = rect_in(w, pdrop.window_top_container)
    mid_r2 = rect_in(w, pdrop.middle_row)
    assert abs(wtop_r.width() - mid_r2.width()) <= 2, (wtop_r, mid_r2)
    assert wtop_r.bottom() <= mid_r2.top(), (wtop_r, mid_r2)
    assert pdrop.window_top_host._non_picker_side_margin == w.panel_host._non_picker_side_margin > 0

    # Edit grip overhead with window_top + tall right column must be exact (<= 2px error).
    w.cfg["panelDrag"] = False
    w.refresh_slider_visibility_and_order()
    w._adjust_content_height()
    settle()
    h_normal = w.height()
    w.cfg["panelDrag"] = True
    w.refresh_slider_visibility_and_order()
    w._adjust_content_height()
    settle()
    h_edit = w.height()
    assert abs(w._edit_grip_height_overhead() - (h_edit - h_normal)) <= 2, (
        w._edit_grip_height_overhead(), h_edit - h_normal
    )

    # 5. Persistence of window_top across restart.
    saved = config.load_hotkey_config()
    assert "window_top" in saved.get("pickerDocks", {})
    close_win(w)

    w2 = MainWindow()
    w2.show()
    settle()
    pdrop2 = w2.picker_drop
    assert pdrop2.window_top_host.visible_panels() == (registry.MIXING_PAD,)
    assert not w2.panel_host.visible_panels()
    assert pdrop2.window_top_container.isVisible()

    # 6. Floating MixingPad dropped on bottom outer rim lands in full-width panel_host;
    #    dropped on TitleBar lands in full-width window_top_host.
    assert w2.float_panel(registry.MIXING_PAD)
    settle()
    assert pdrop2.window_top_container.isHidden()

    bot_rim_g = pdrop2.middle_row.mapToGlobal(QPoint(pdrop2.middle_row.width() // 2, pdrop2.middle_row.height() - 3))
    w2._floating_moving(registry.MIXING_PAD, bot_rim_g)
    assert pdrop2._indicator is not None and pdrop2._indicator.isVisible()
    assert pdrop2._indicator_zone == rearrange.WINDOW_BOTTOM
    w2._floating_dropped(registry.MIXING_PAD, bot_rim_g)
    settle()
    assert w2.panel_host.visible_panels() == (registry.MIXING_PAD,)

    assert w2.float_panel(registry.MIXING_PAD)
    settle()
    top_rim_g = w2.title_bar.mapToGlobal(QPoint(w2.title_bar.width() // 2, w2.title_bar.height() // 2))
    w2._floating_moving(registry.MIXING_PAD, top_rim_g)
    assert pdrop2._indicator is not None and pdrop2._indicator.isVisible()
    assert pdrop2._indicator_zone == rearrange.WINDOW_TOP
    w2._floating_dropped(registry.MIXING_PAD, top_rim_g)
    settle()
    assert pdrop2.window_top_host.visible_panels() == (registry.MIXING_PAD,)

    # 7. Short panel at bottom of right_host (History) still accepts same-column drop above the adaptive lip!
    pdrop2.remove_panel(registry.MIXING_PAD)
    settle()
    hist_box = pdrop2.right_host.frame_for(registry.HISTORY)
    assert hist_box is not None and hist_box.isVisible()
    # Point 14px above bottom of History (above the adaptive outer lip!) must NOT trigger WINDOW_BOTTOM.
    hist_inner_bot_g = hist_box.mapToGlobal(QPoint(hist_box.width() // 2, max(1, hist_box.height() - 14)))
    assert pdrop2.window_edge_drop_at(hist_inner_bot_g, (registry.MIXING_PAD,)) is None

    # 8. PickerTabBar wins over WINDOW_TOP when returning a docked wheel onto the tab bar!
    assert pdrop2.apply_panel_drop(("wheel.rgb",), rearrange.RIGHT)
    settle()
    bar = w2.picker_tab_bar
    if bar.isVisible() and bar.count() > 0:
        bar_g = bar.mapToGlobal(bar.tabRect(0).center())
        assert pdrop2.window_top_drop_rect(bar_g, ("wheel.rgb",)) is None

    close_win(w2)
""",
    )


def test_window_top_edge_cases_ringless_sole_content_library_undo_and_cleanup(tmp_path):
    """Verify window_top+top+bottom stack, ringless/titleless alignment, sole content, library undo, and post-delete safety."""
    _run_qt(
        tmp_path,
        r"""
    from ui.panels.drag import _begin_panel_drag, _end_panel_drag, library_drag

    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    right_panels = (
        registry.SWATCH_BAR,
        registry.SHADING_RAMP,
        "sliders.hsv",
        "sliders.rgb",
    )
    assert pdrop.apply_panel_drop(right_panels, rearrange.RIGHT)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    assert pdrop.apply_panel_drop((registry.HISTORY,), rearrange.TOP)
    assert pdrop.apply_panel_drop((registry.MIXER,), rearrange.WINDOW_TOP)
    w._adjust_content_height()
    settle()

    # 1. All three vertical bands + side column visible simultaneously; preview_box stays cleanly inside picker bounds.
    wtop_r = rect_in(w, pdrop.window_top_container)
    top_r = rect_in(w, pdrop.top_container)
    stack_r = rect_in(w, w.stack)
    bot_r = rect_in(w, pdrop.bottom_container)
    assert wtop_r.bottom() <= top_r.top(), (wtop_r, top_r)
    assert top_r.bottom() <= stack_r.top(), (top_r, stack_r)
    assert stack_r.bottom() <= bot_r.top(), (stack_r, bot_r)

    for pos_mode in ("top-left", "bottom-left"):
        w.cfg["previewBoxPosition"] = pos_mode
        w.preview_box.position_mode = pos_mode
        w.update_geometries()
        settle()
        if w.preview_box.isVisible():
            pr = rect_in(w, w.preview_box)
            assert pr.top() >= top_r.bottom() - 2, (pos_mode, pr, top_r)
            assert pr.bottom() <= bot_r.top() + 2, (pos_mode, pr, bot_r)

    # Titleless + Ringless check: no crash, preview stays between top_r and bot_r.
    w.cfg["showTitleBar"] = False
    w.title_bar.hide()
    w.cfg["hideHueRing"] = True
    w._sync_ringless_mode()
    w.update_geometries()
    w._adjust_content_height()
    settle()
    assert pdrop.window_top_container.isVisible()
    assert pdrop.bottom_container.isVisible()
    w.cfg["hideHueRing"] = False
    w.cfg["showTitleBar"] = True
    w.title_bar.show()
    w._sync_ringless_mode()
    w.update_geometries()
    settle()

    # 2. Library drag onto WINDOW_TOP and WINDOW_BOTTOM + workspace Undo/Redo!
    pdrop.remove_panel(registry.MIXER)
    w.cfg["showSlidersMixer"] = False
    w.refresh_slider_visibility_and_order()
    settle()

    # Floating-editor library_drag (main panel_host not in hosts) must NOT show main guide rails.
    with library_drag(registry.MIXER, ()):
        settle()
        assert pdrop._top_guide is None or pdrop._top_guide.isHidden()

    editor = w.open_workspace()
    settle()

    def _exec_title_drag(drag_obj, action):
        settle()
        assert pdrop._top_guide is not None and pdrop._top_guide.isVisible()
        args = (
            Qt.DropAction.MoveAction,
            drag_obj.mimeData(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        pt = QPoint(w.title_bar.width() // 2, w.title_bar.height() // 2)
        for cls in (QDragEnterEvent, QDragMoveEvent):
            ev = cls(pt, *args)
            app.sendEvent(w.title_bar, ev)
            assert ev.isAccepted(), cls
        ev_drop = QDropEvent(QPointF(pt), *args)
        app.sendEvent(w.title_bar, ev_drop)
        assert ev_drop.isAccepted()
        return Qt.DropAction.MoveAction

    with patch.object(QDrag, "exec", _exec_title_drag):
        w.workspace_drag(registry.MIXER, QPoint(8, 8))
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.MIXER,)
    assert pdrop._top_guide.isHidden()

    editor.undo.click()
    settle()
    assert not pdrop.window_top_host.visible_panels()
    editor.redo.click()
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.MIXER,)
    w.finish_all_workspaces()
    settle()
    w.cfg["panelDrag"] = True
    w.refresh_slider_visibility_and_order()
    settle()

    # 3. window_top_host holding a wheel alongside taller right_host does NOT stretch vertically.
    assert pdrop.apply_panel_drop(("wheel.rgb",), rearrange.WINDOW_TOP)
    w._adjust_content_height()
    settle()
    assert "wheel.rgb" in pdrop.window_top_host.visible_panels()
    wtop_h = pdrop.window_top_container.height()
    assert abs(wtop_h - pdrop.window_top_host.column_hint()) <= 16, (wtop_h, pdrop.window_top_host.column_hint())

    # 4. window_top_host as the SOLE visible content hides window_top_dock_gap (no stray 4px gap).
    for pid in (*right_panels, registry.MIXING_PAD, registry.HISTORY, "wheel.rgb"):
        pdrop.remove_panel(pid)
    w.cfg["showColorWheel"] = False
    w.cfg["showLabVisualizer"] = False
    for k in list(w.cfg):
        if k.startswith("showSliders"):
            w.cfg[k] = False
    w.cfg["showSlidersMixer"] = True
    w.refresh_slider_visibility_and_order()
    w._sync_main_picker_visibility()
    pdrop.sync_docks()
    w._adjust_content_height()
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.MIXER,)
    assert w._has_any_visible_main_content()
    assert pdrop.window_top_dock_gap.isHidden()

    # 5. Drag cleanup across hideEvent and post-delete callback safety.
    close_win(w)
    # Triggering drag notifications after MainWindow deletion must never raise RuntimeError!
    _begin_panel_drag(panel_id=registry.MIXING_PAD)
    _end_panel_drag(panel_id=registry.MIXING_PAD)
""",
    )
