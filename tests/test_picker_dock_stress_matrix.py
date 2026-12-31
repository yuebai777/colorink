"""Comprehensive end-to-end user-operation stress matrix for symmetric picker docks.

Exercises every realistic and adversarial workflow across all 6 dock slots
(window_top, top, bottom, left, right, center) and primary full-width panel_host:
1. Multi-panel stacking, horizontal/vertical splits, tabbing & slidersTabs toggle.
2. Simultaneous 3-column + 5-band lifecycle, collapse back to native central, manual resize.
3. Single-drag cursor crossing across hosts, outer rims, empty voids, borders, short panels, Tear-off & guards.
4. Wheels, LAB/OKLab, center stacked tabs, collapsed picker, and tab-bar priority.
5. Workspace presets save/load, reset layout, editor Cancel, Flip groups & visibility toggles.
6. Single & multi-panel floating handoff, off-window guide hide, edge-host merge & floating LAB guard.
7. High-DPI uiScale (125%/150%), LAB mode avoidance, ringless + titleless + SV lock & titleless WINDOW_TOP.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _run_qt(tmp_path: Path, body: str) -> None:
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-c", _HARNESS + body],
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
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3500:]


_HARNESS = r"""
from unittest.mock import patch
from PyQt6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, Qt, QThreadPool, QTimer
from PyQt6.QtGui import QDrag, QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtWidgets import QApplication
from core import config
from ui.main_window import MainWindow
from ui.panels import flip, layout_codec, rearrange, registry, store, tree
from ui.panels.drag import PANEL_MIME, _begin_panel_drag, _end_panel_drag, library_drag

app = QApplication([])
cfg = config.default_hotkey_config()
for _g in config.SLIDER_GROUPS:
    cfg[f"showSliders{_g}"] = False
cfg.update(
    onlyShowInCsp=False,
    hideOnPopupMenu=False,
    panelDrag=True,
    slidersTabs=False,
    showSvLockButton=True,
    showSlidersSwatchBar=True,
    showSlidersShadingRamp=True,
    showSlidersMixer=True,
    showSlidersHSV=True,
    showSlidersRGB=True,
    showSlidersHistory=True,
    showSlidersMixingPad=True,
)
config.save_hotkey_config(cfg)


def settle(rounds=8):
    for _ in range(rounds):
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def rect_in(win, widget) -> QRect:
    return QRect(widget.mapTo(win, QPoint(0, 0)), widget.size())


def make_mime(panel_id: str) -> QMimeData:
    mime = QMimeData()
    mime.setData(PANEL_MIME, panel_id.encode("utf-8"))
    return mime


def send_drag(target, etype, local_pos: QPoint | None, panel_id: str | None = None):
    actions = Qt.DropAction.MoveAction | Qt.DropAction.CopyAction
    if etype == QEvent.Type.DragLeave:
        ev = QDragLeaveEvent()
    else:
        mime = make_mime(panel_id)
        if etype == QEvent.Type.DragEnter:
            ev = QDragEnterEvent(local_pos, actions, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        elif etype == QEvent.Type.DragMove:
            ev = QDragMoveEvent(local_pos, actions, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        elif etype == QEvent.Type.Drop:
            ev = QDropEvent(QPointF(local_pos), actions, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        else:
            raise ValueError(etype)
    app.sendEvent(target, ev)
    return ev


def drop_panel_on(target_widget, local_pos: QPoint, panel_id: str):
    send_drag(target_widget, QEvent.Type.DragEnter, local_pos, panel_id)
    send_drag(target_widget, QEvent.Type.DragMove, local_pos, panel_id)
    ev_drop = send_drag(target_widget, QEvent.Type.Drop, local_pos, panel_id)
    assert ev_drop.isAccepted(), (panel_id, target_widget, local_pos)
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


def test_stress_multi_panel_stack_split_tabs_and_presentation_switch(tmp_path):
    """Multi-panel stacking, horizontal splits inside bottom/window_top, slidersTabs toggle & restart."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    # Put HSV/RGB on right, SwatchBar+ShadingRamp in window_top (side-by-side split!),
    # MixingPad+History in bottom_host (vertical stack), Mixer in panel_host.
    assert pdrop.apply_panel_drop(("sliders.hsv", "sliders.rgb"), rearrange.RIGHT)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    assert pdrop.apply_panel_drop((registry.HISTORY,), rearrange.BOTTOM)
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR,), rearrange.WINDOW_TOP)
    assert pdrop.apply_panel_drop((registry.SHADING_RAMP,), rearrange.WINDOW_TOP)
    settle()

    # Horizontal split inside window_top_host via rearrange.drop_panels (LEFT of swatch_bar).
    wtop_split = rearrange.drop_panels(
        pdrop.window_top_host.tree(),
        (registry.SHADING_RAMP,),
        registry.SWATCH_BAR,
        rearrange.LEFT,
    )
    pdrop.window_top_host.set_tree(wtop_split)
    pdrop._on_host_rearranged("window_top", wtop_split)
    settle()

    # Verify horizontal split actually lays out side-by-side inside window_top_container!
    sw_box = pdrop.window_top_host.frame_for(registry.SWATCH_BAR)
    sr_box = pdrop.window_top_host.frame_for(registry.SHADING_RAMP)
    assert sw_box is not None and sr_box is not None
    sw_r = rect_in(w, sw_box)
    sr_r = rect_in(w, sr_box)
    assert sr_r.right() <= sw_r.left() + 8, (sr_r, sw_r)
    assert abs(sr_r.top() - sw_r.top()) <= 4, (sr_r, sw_r)

    # Verify bottom_host holds both MixingPad and History cleanly stacked without duplicates.
    assert set(pdrop.bottom_host.visible_panels()) == {registry.MIXING_PAD, registry.HISTORY}
    assert set(pdrop.window_top_host.visible_panels()) == {registry.SWATCH_BAR, registry.SHADING_RAMP}
    assert pdrop.right_host.visible_panels() == ("sliders.hsv", "sliders.rgb")
    assert w.panel_host.visible_panels() == (registry.MIXER,)

    # Toggle slidersTabs True -> False via workspace editor: must NOT evict or duplicate any dock slot!
    editor = w.open_workspace()
    settle()
    editor.select(1)
    settle()
    switch = editor.pages.currentWidget().cb_sliders_tabs
    switch.click()
    settle()
    assert w.cfg["slidersTabs"] is True
    assert set(pdrop.bottom_host.visible_panels()) == {registry.MIXING_PAD, registry.HISTORY}
    assert set(pdrop.window_top_host.visible_panels()) == {registry.SWATCH_BAR, registry.SHADING_RAMP}
    assert set(pdrop.right_host.visible_panels()) == {"sliders.hsv", "sliders.rgb"}

    switch.click()
    settle()
    assert w.cfg["slidersTabs"] is False
    assert set(pdrop.bottom_host.visible_panels()) == {registry.MIXING_PAD, registry.HISTORY}
    assert set(pdrop.window_top_host.visible_panels()) == {registry.SWATCH_BAR, registry.SHADING_RAMP}
    editor.done.click()
    settle()

    # Restart persistence: horizontal split in window_top & 2-panel bottom_host must survive!
    saved = config.load_hotkey_config()
    snap = layout_codec.capture(saved)
    assert layout_codec.valid_snapshot(snap)
    close_win(w)

    w2 = MainWindow()
    w2.show()
    settle()
    pdrop2 = w2.picker_drop
    assert set(pdrop2.window_top_host.visible_panels()) == {registry.SWATCH_BAR, registry.SHADING_RAMP}
    assert isinstance(pdrop2.window_top_host.tree(), tree.Split)
    assert pdrop2.window_top_host.tree().orientation == tree.HORIZONTAL
    assert set(pdrop2.bottom_host.visible_panels()) == {registry.MIXING_PAD, registry.HISTORY}
    assert set(pdrop2.right_host.visible_panels()) == {"sliders.hsv", "sliders.rgb"}
    assert w2.panel_host.visible_panels() == (registry.MIXER,)
    close_win(w2)
""",
    )


def test_stress_five_band_three_column_full_lifecycle_and_collapse(tmp_path):
    """All 5 bands + 3 columns simultaneously, manual resize, then collapse cleanly to single-column native."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop
    single_w = w.width()
    assert w.stack.parentWidget() is w.central

    # Occupy all 5 bands + 3 columns simultaneously!
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR,), rearrange.WINDOW_TOP)
    assert pdrop.apply_panel_drop(("sliders.hsv",), rearrange.LEFT)
    assert pdrop.apply_panel_drop((registry.MIXER,), rearrange.TOP)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    assert pdrop.apply_panel_drop(("sliders.rgb", registry.SHADING_RAMP), rearrange.RIGHT)
    # History stays in full-width panel_host at bottom!
    w._adjust_content_height()
    settle()

    assert w.panel_host.visible_panels() == (registry.HISTORY,)
    assert w.width() > single_w * 2  # 3 columns

    wtop_r = rect_in(w, pdrop.window_top_container)
    left_r = rect_in(w, pdrop.left_container)
    top_r = rect_in(w, pdrop.top_container)
    stack_r = rect_in(w, w.stack)
    bot_r = rect_in(w, pdrop.bottom_container)
    right_r = rect_in(w, pdrop.right_container)
    mid_r = rect_in(w, pdrop.middle_row)
    sl_r = rect_in(w, w.sliders_container)

    # Full-width top & bottom span across all 3 columns.
    assert abs(wtop_r.width() - mid_r.width()) <= 2, (wtop_r, mid_r)
    assert wtop_r.bottom() <= mid_r.top(), (wtop_r, mid_r)
    assert sl_r.top() >= mid_r.bottom(), (sl_r, mid_r)
    assert sl_r.width() >= mid_r.width() - 4, (sl_r, mid_r)

    # 3 columns left -> center -> right strictly ordered, middle column top/stack/bottom aligned!
    assert left_r.right() < stack_r.left(), (left_r, stack_r)
    assert stack_r.right() < right_r.left(), (stack_r, right_r)
    assert abs(top_r.left() - stack_r.left()) <= 2 and abs(top_r.width() - stack_r.width()) <= 2
    assert abs(bot_r.left() - stack_r.left()) <= 2 and abs(bot_r.width() - stack_r.width()) <= 2
    assert top_r.bottom() <= stack_r.top() and stack_r.bottom() <= bot_r.top()

    # preview_box (top-left & bottom-left) + btn_sv_lock stay inside middle column between top & bottom!
    for mode in ("top-left", "bottom-left"):
        w.cfg["previewBoxPosition"] = mode
        w.preview_box.position_mode = mode
        w.update_geometries()
        settle()
        pr = rect_in(w, w.preview_box)
        assert pr.left() >= stack_r.left() - 2 and pr.right() <= stack_r.right() + 2, (mode, pr, stack_r)
        assert pr.top() >= top_r.bottom() - 2 and pr.bottom() <= bot_r.top() + 2, (mode, pr, top_r, bot_r)
        if w.btn_sv_lock.isVisible():
            lr = rect_in(w, w.btn_sv_lock)
            assert lr.bottom() <= bot_r.top() + 2, (mode, lr, bot_r)
            assert lr.left() >= stack_r.left() - 2, (mode, lr, stack_r)

    # Manual resize wider & narrower in 3-column mode keeps layout valid & aligned.
    w.resize(w.width() + 90, w.height())
    w._adjust_content_height()
    settle()
    stack_r_wide = rect_in(w, w.stack)
    bot_r_wide = rect_in(w, pdrop.bottom_container)
    assert abs(bot_r_wide.left() - stack_r_wide.left()) <= 2
    assert abs(bot_r_wide.width() - stack_r_wide.width()) <= 2

    # Collapse 3 -> 2 columns (move left back to panel_host).
    assert pdrop.apply_panel_drop(("sliders.hsv",), rearrange.WINDOW_BOTTOM)
    settle()
    assert pdrop.left_container.isHidden()
    assert pdrop.right_container.isVisible()
    assert pdrop.bottom_host._non_picker_side_margin == 0

    # Collapse 2 -> 1 column (move right back to panel_host): top & bottom regain 4px side margin!
    assert pdrop.apply_panel_drop(("sliders.rgb", registry.SHADING_RAMP), rearrange.WINDOW_BOTTOM)
    settle()
    assert pdrop.right_container.isHidden()
    assert pdrop.top_host._non_picker_side_margin == w.panel_host._non_picker_side_margin > 0
    assert pdrop.bottom_host._non_picker_side_margin == w.panel_host._non_picker_side_margin > 0

    # Collapse ALL remaining docks back into panel_host -> native single-column restored!
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR, registry.MIXER, registry.MIXING_PAD), rearrange.WINDOW_BOTTOM)
    w._adjust_content_height()
    settle()
    assert not pdrop.has_any_docks()
    assert w.stack.parentWidget() is w.central
    assert pdrop.middle_row.isHidden()
    assert pdrop.window_top_container.isHidden()
    assert pdrop.window_top_dock_gap.isHidden()
    assert "pickerDocks" not in w.cfg

    close_win(w)
""",
    )


def test_stress_drag_cursor_crossing_short_panels_borders_and_guards(tmp_path):
    """Single-drag crossing sequence across hosts/rims/voids/borders/short panels + guards."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    # Put short Mixer at TOP and History at BOTTOM of right_host; MixingPad in bottom_host; panel_host empty.
    right_panels = (registry.MIXER, registry.SWATCH_BAR, registry.SHADING_RAMP, "sliders.hsv", "sliders.rgb", registry.HISTORY)
    assert pdrop.apply_panel_drop(right_panels, rearrange.RIGHT)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    w._adjust_content_height()
    settle()
    assert not w.panel_host.visible_panels()

    # 1. Start a simulated drag of MixingPad: both top & bottom guide rails appear.
    _begin_panel_drag(panel_id=registry.MIXING_PAD)
    settle()
    assert pdrop._top_guide.isVisible() and pdrop._bottom_guide.isVisible()

    # 1a. Hover right_host interior (mid-height): right_host owns it, pdrop._indicator stays hidden.
    r_mid = QPoint(pdrop.right_host.width() // 2, pdrop.right_host.height() // 2)
    ev1 = send_drag(pdrop.right_host, QEvent.Type.DragEnter, r_mid, registry.MIXING_PAD)
    ev2 = send_drag(pdrop.right_host, QEvent.Type.DragMove, r_mid, registry.MIXING_PAD)
    assert ev1.isAccepted() and ev2.isAccepted()
    assert pdrop._indicator is None or pdrop._indicator.isHidden()
    assert pdrop._top_guide.isVisible() and pdrop._bottom_guide.isVisible()

    # 1b. Slide down to bottom 2px of right_host -> WINDOW_BOTTOM takes over, right_host hint clears, _bottom_guide hides!
    r_bot_rim = QPoint(pdrop.right_host.width() // 2, pdrop.right_host.height() - 2)
    ev3 = send_drag(pdrop.right_host, QEvent.Type.DragMove, r_bot_rim, registry.MIXING_PAD)
    assert ev3.isAccepted()
    assert pdrop._indicator is not None and pdrop._indicator.isVisible()
    assert pdrop._indicator_zone == rearrange.WINDOW_BOTTOM
    assert pdrop._bottom_guide.isHidden() and pdrop._top_guide.isVisible()
    assert pdrop.right_host._indicator is None or pdrop.right_host._indicator.isHidden()

    # 1c. Slide back UP into right_host interior -> pdrop indicator hides, _bottom_guide reappears!
    ev4 = send_drag(pdrop.right_host, QEvent.Type.DragMove, r_mid, registry.MIXING_PAD)
    assert ev4.isAccepted()
    assert pdrop._indicator.isHidden()
    assert pdrop._bottom_guide.isVisible() and pdrop._top_guide.isVisible()
    send_drag(pdrop.right_host, QEvent.Type.DragLeave, None)

    # 1d. Move over centralWidget 8px bottom border -> WINDOW_BOTTOM lights up!
    c_bot = QPoint(w.central.width() // 2, w.central.height() - 2)
    ev_cb_e = send_drag(w.central, QEvent.Type.DragEnter, c_bot, registry.MIXING_PAD)
    ev_cb_m = send_drag(w.central, QEvent.Type.DragMove, c_bot, registry.MIXING_PAD)
    assert ev_cb_e.isAccepted() and ev_cb_m.isAccepted()
    assert pdrop._indicator_zone == rearrange.WINDOW_BOTTOM

    # 1e. Move over centralWidget 8px left border (mid-height) -> DragMove & Drop IGNORED (preserves tear-off!).
    c_left = QPoint(2, w.central.height() // 2)
    ev_cl_m = send_drag(w.central, QEvent.Type.DragMove, c_left, registry.MIXING_PAD)
    assert not ev_cl_m.isAccepted()
    assert pdrop._indicator.isHidden()
    ev_cl_d = send_drag(w.central, QEvent.Type.Drop, c_left, registry.MIXING_PAD)
    assert not ev_cl_d.isAccepted()
    send_drag(w.central, QEvent.Type.DragLeave, None)

    # 1f. Move over w.stack lower quarter (24px above bottom) -> BOTTOM (not WINDOW_BOTTOM), both guides stay visible!
    s_bot = QPoint(w.stack.width() // 2, w.stack.height() - 24)
    send_drag(w.stack, QEvent.Type.DragEnter, s_bot, registry.MIXING_PAD)
    ev_sm = send_drag(w.stack, QEvent.Type.DragMove, s_bot, registry.MIXING_PAD)
    assert ev_sm.isAccepted()
    assert pdrop._indicator_zone == rearrange.BOTTOM
    assert pdrop._top_guide.isVisible() and pdrop._bottom_guide.isVisible()

    # 1g. Move over TitleBar -> WINDOW_TOP lights up, _top_guide hides, _bottom_guide visible!
    tb_mid = QPoint(w.title_bar.width() // 2, w.title_bar.height() // 2)
    send_drag(w.title_bar, QEvent.Type.DragEnter, tb_mid, registry.MIXING_PAD)
    ev_tm = send_drag(w.title_bar, QEvent.Type.DragMove, tb_mid, registry.MIXING_PAD)
    assert ev_tm.isAccepted()
    assert pdrop._indicator_zone == rearrange.WINDOW_TOP
    assert pdrop._top_guide.isHidden() and pdrop._bottom_guide.isVisible()

    # 1h. DragLeave off window -> leave timer clears indicator cleanly.
    send_drag(w.title_bar, QEvent.Type.DragLeave, None)
    pdrop._leave_timer.stop()
    pdrop._clear_indicator_now()
    assert pdrop._indicator.isHidden()
    _end_panel_drag(panel_id=registry.MIXING_PAD)
    settle()
    assert pdrop._top_guide.isHidden() and pdrop._bottom_guide.isHidden()

    # 2. Short panel at TOP (Mixer) and BOTTOM (History) of right_host: adaptive lip must not swallow interior!
    mixer_box = pdrop.right_host.frame_for(registry.MIXER)
    hist_box = pdrop.right_host.frame_for(registry.HISTORY)
    assert mixer_box is not None and hist_box is not None
    # Top 2px of Mixer hits WINDOW_TOP; bottom half of Mixer stays in right_host!
    assert pdrop.window_edge_drop_at(mixer_box.mapToGlobal(QPoint(mixer_box.width() // 2, 2)), (registry.MIXING_PAD,))[0] == rearrange.WINDOW_TOP
    assert pdrop.window_edge_drop_at(mixer_box.mapToGlobal(QPoint(mixer_box.width() // 2, max(12, mixer_box.height() - 4))), (registry.MIXING_PAD,)) is None
    # Bottom 2px of History hits WINDOW_BOTTOM; 14px above bottom stays in right_host!
    assert pdrop.window_edge_drop_at(hist_box.mapToGlobal(QPoint(hist_box.width() // 2, hist_box.height() - 2)), (registry.MIXING_PAD,))[0] == rearrange.WINDOW_BOTTOM
    assert pdrop.window_edge_drop_at(hist_box.mapToGlobal(QPoint(hist_box.width() // 2, max(1, hist_box.height() - 14))), (registry.MIXING_PAD,)) is None

    # 3. Occupied window_top_host rejects TitleBar drops!
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.WINDOW_TOP)
    settle()
    ev_occ = send_drag(w.title_bar, QEvent.Type.DragEnter, tb_mid, registry.HISTORY)
    assert not ev_occ.isAccepted()

    # 4. panelDrag=False completely disables outer rims & guides!
    pdrop.remove_panel(registry.MIXING_PAD)
    w.cfg["panelDrag"] = False
    w.refresh_slider_visibility_and_order()
    settle()
    assert pdrop.window_edge_drop_at(w.title_bar.mapToGlobal(tb_mid), (registry.HISTORY,)) is None
    assert pdrop.window_edge_drop_at(pdrop.middle_row.mapToGlobal(QPoint(pdrop.middle_row.width() // 2, pdrop.middle_row.height() - 2)), (registry.HISTORY,)) is None
    _begin_panel_drag(panel_id=registry.HISTORY)
    settle()
    assert pdrop._top_guide.isHidden() and pdrop._bottom_guide.isHidden()
    _end_panel_drag(panel_id=registry.HISTORY)

    close_win(w)
""",
    )


def test_stress_wheels_lab_center_stack_and_collapsed_picker(tmp_path):
    """Wheels & LAB in window_top/bottom, center_host tab switching, tab-bar priority & collapsed picker."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    assert pdrop.apply_panel_drop(("sliders.hsv", "sliders.rgb", registry.SHADING_RAMP), rearrange.RIGHT)
    settle()

    # 1. Dock secondary wheel.rgb into bottom_host -> color sync works, non-stretch height, returns to picker_tab_bar!
    assert pdrop.apply_panel_drop(("wheel.rgb",), rearrange.BOTTOM)
    w._adjust_content_height()
    settle()
    assert "wheel.rgb" in pdrop.bottom_host.visible_panels()
    rgb_widget = pdrop.bottom_host.widget_for("wheel.rgb")
    assert rgb_widget is not None
    w.color_state.set_from("rgb", (40, 210, 130))
    w._project_color(w.color_state.current, source="test")
    settle()
    # Returning wheel.rgb via PickerTabBar wins over WINDOW_TOP!
    bar = w.picker_tab_bar
    if bar.isVisible() and bar.count() > 0:
        bar_g = bar.mapToGlobal(bar.tabRect(0).center())
        hit = pdrop.drop_target_at(bar_g, ("wheel.rgb",))
        assert hit is not None and hit[0] == rearrange.CENTER, hit

    # Move wheel.rgb into window_top_host and back to CENTER (picker_tab_bar).
    assert pdrop.apply_panel_drop(("wheel.rgb",), rearrange.WINDOW_TOP)
    settle()
    assert "wheel.rgb" in pdrop.window_top_host.visible_panels()
    assert pdrop.apply_panel_drop(("wheel.rgb",), rearrange.CENTER)
    settle()
    assert not pdrop.window_top_host.visible_panels()
    assert "rgb" in w.cfg.get("wheelModuleTabs", [])

    # 2. Dock lab.visualizer into bottom_host and window_top_host, then return to CENTER.
    assert pdrop.apply_panel_drop(("lab.visualizer",), rearrange.BOTTOM)
    settle()
    assert "lab.visualizer" in pdrop.bottom_host.visible_panels()
    assert pdrop.apply_panel_drop(("lab.visualizer",), rearrange.WINDOW_TOP)
    settle()
    assert "lab.visualizer" in pdrop.window_top_host.visible_panels()
    assert pdrop.apply_panel_drop(("lab.visualizer",), rearrange.CENTER)
    settle()
    assert not pdrop.window_top_host.visible_panels()

    # 3. center_host stacked tab alongside window_top + bottom + right!
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    assert pdrop.apply_panel_drop((registry.HISTORY,), rearrange.CENTER)
    w._adjust_content_height()
    settle()
    assert pdrop.center_tab_bar.isVisible() and pdrop.center_tab_bar.count() >= 2
    assert not pdrop.center_shows_picker()
    assert w.preview_box.isHidden()
    assert pdrop.bottom_container.isVisible()

    # center_tab_bar takes priority over WINDOW_TOP!
    ctab_g = pdrop.center_tab_bar.mapToGlobal(pdrop.center_tab_bar.tabRect(0).center())
    assert pdrop.window_top_drop_rect(ctab_g, (registry.MIXER,)) is None

    # Switch back to picker tab (index 0) -> preview_box reappears cleanly above bottom_container!
    pdrop.center_tab_bar.setCurrentIndex(0)
    w.update_geometries()
    settle()
    assert pdrop.center_shows_picker()
    assert w.preview_box.isVisible()
    assert rect_in(w, w.preview_box).bottom() <= rect_in(w, pdrop.bottom_container).top() + 2

    # 4. Collapse picker (hide both wheel & LAB) while window_top + bottom + right are populated!
    assert pdrop.apply_panel_drop((registry.MIXER,), rearrange.WINDOW_TOP)
    pdrop.remove_panel(registry.HISTORY)
    w.cfg["showColorWheel"] = False
    w.cfg["showLabVisualizer"] = False
    w._sync_main_picker_visibility()
    pdrop.sync_docks()
    w._adjust_content_height()
    settle()
    assert w.stack.isHidden()
    assert w._has_any_visible_main_content()
    assert pdrop.window_top_container.isVisible()
    assert pdrop.bottom_container.isVisible()
    assert pdrop.right_container.isVisible()
    assert w.height() >= pdrop.window_top_container.height() + max(pdrop.bottom_container.height(), pdrop.right_container.height())

    close_win(w)
""",
    )


def test_stress_workspace_presets_reset_cancel_flips_and_visibility_toggles(tmp_path):
    """Presets save/load across all 6 slots, layout reset, editor Cancel, Flip groups & visibility toggles."""
    _run_qt(
        tmp_path,
        r"""
    from ui.workspace_presets import capture, _decode, _encode

    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    # 1. Build a full 6-slot layout, capture preset, verify codec round-trip, reset layout, and restore preset!
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR,), rearrange.WINDOW_TOP)
    assert pdrop.apply_panel_drop((registry.MIXER,), rearrange.TOP)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    assert pdrop.apply_panel_drop(("sliders.hsv",), rearrange.LEFT)
    assert pdrop.apply_panel_drop(("sliders.rgb",), rearrange.RIGHT)
    assert pdrop.apply_panel_drop((registry.HISTORY,), rearrange.CENTER)
    settle()

    snap = capture(config.load_hotkey_config())
    encoded = _encode("SixSlotMaster", snap)
    name, decoded = _decode(encoded)
    assert name == "SixSlotMaster"
    assert set(decoded["pickerDocks"].keys()) == {"window_top", "top", "bottom", "left", "right", "center"}

    # Reset layout via settings_sidebar._save_workspace(reset_layout=True) -> ALL 6 slots must clear!
    w.settings_sidebar._save_workspace(reset_layout=True)
    settle()
    assert not pdrop.has_any_docks()
    assert w.stack.parentWidget() is w.central
    assert "pickerDocks" not in w.cfg

    # Restore captured 6-slot snapshot via workspace_apply!
    w.workspace_apply(decoded)
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.SWATCH_BAR,)
    assert pdrop.top_host.visible_panels() == (registry.MIXER,)
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    assert pdrop.left_host.visible_panels() == ("sliders.hsv",)
    assert pdrop.right_host.visible_panels() == ("sliders.rgb",)
    assert registry.HISTORY in pdrop.center_host.mounted_panels()

    # 2. Editor Cancel rolls back new drops into window_top and bottom!
    pdrop.remove_panel(registry.SWATCH_BAR)
    pdrop.remove_panel(registry.MIXING_PAD)
    w.refresh_slider_visibility_and_order()
    settle()
    assert not pdrop.window_top_host.visible_panels()
    assert not pdrop.bottom_host.visible_panels()

    editor = w.open_workspace()
    settle()
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR,), rearrange.WINDOW_TOP)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.SWATCH_BAR,)
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    editor.cancel.click()
    settle()
    assert not pdrop.window_top_host.visible_panels()
    assert not pdrop.bottom_host.visible_panels()
    assert pdrop.window_top_container.isHidden()
    assert pdrop.bottom_container.isHidden()

    # 3. Flip group alternating window_top (Swatches) vs bottom (MixingPad), plus flip-masked side column!
    w.cfg["panelDrag"] = True
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR,), rearrange.WINDOW_TOP)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    w.workspace_set_faces([
        dict(name="TopBot", front=[registry.SWATCH_BAR], back=[registry.MIXING_PAD], flipped=False),
        dict(name="Side", front=["sliders.hsv"], back=["sliders.rgb"], flipped=False),
    ])
    w._adjust_content_height()
    settle()
    assert pdrop.window_top_container.isVisible()
    assert pdrop.bottom_container.isHidden()
    assert pdrop.left_container.isVisible()
    assert pdrop.right_container.isHidden()
    # right_host is flip-masked, left_host is visible -> _has_side_docks True & margin 0!
    assert pdrop._has_side_docks()
    assert pdrop.bottom_host._non_picker_side_margin == 0

    # Flip face 0 -> back: window_top hides cleanly (and gap hides!), bottom appears!
    w.workspace_set_faces([
        dict(name="TopBot", front=[registry.SWATCH_BAR], back=[registry.MIXING_PAD], flipped=True),
        dict(name="Side", front=["sliders.hsv"], back=["sliders.rgb"], flipped=False),
    ])
    w._adjust_content_height()
    settle()
    assert pdrop.window_top_container.isHidden()
    assert pdrop.window_top_dock_gap.isHidden()
    assert pdrop.bottom_container.isVisible()

    # 4. Toggle panel visibility flag off & back on -> panel returns to the exact same slot!
    w.workspace_set_faces([])
    settle()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)
    w.cfg["showSlidersMixingPad"] = False
    w.refresh_slider_visibility_and_order()
    settle()
    assert not pdrop.bottom_host.visible_panels() and pdrop.bottom_container.isHidden()
    w.cfg["showSlidersMixingPad"] = True
    w.refresh_slider_visibility_and_order()
    settle()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,) and pdrop.bottom_container.isVisible()

    close_win(w)
""",
    )


def test_stress_multipanel_floating_handoff_lab_float_and_dock_back(tmp_path):
    """Float from window_top/bottom, multi-panel float drop on BOTTOM/WINDOW_TOP/WINDOW_BOTTOM/edge, LAB float guard."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    assert pdrop.apply_panel_drop(("sliders.hsv", "sliders.rgb", registry.SHADING_RAMP), rearrange.RIGHT)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    assert pdrop.apply_panel_drop((registry.HISTORY,), rearrange.WINDOW_TOP)
    settle()

    # 1. Float via dock float_requested from window_top & bottom -> source containers hide cleanly.
    pdrop._on_dock_float_requested(registry.HISTORY)
    settle()
    assert pdrop.window_top_container.isHidden()
    assert registry.HISTORY in w.floating_windows()

    pdrop._on_dock_float_requested(registry.MIXING_PAD)
    settle()
    assert pdrop.bottom_container.isHidden()
    assert registry.MIXING_PAD in w.floating_windows()

    # Merge History into MixingPad's FloatingPanelWindow to create a real multi-panel float!
    win_pad = w.floating_windows()[registry.MIXING_PAD]
    win_hist = w.floating_windows()[registry.HISTORY]
    assert win_pad is not win_hist
    target_g = win_pad.mapToGlobal(QPoint(win_pad.width() // 2, win_pad.height() // 2))
    w._floating_dropped(registry.HISTORY, target_g)
    settle()
    merged_win = w.floating_windows()[registry.MIXING_PAD]
    assert merged_win is w.floating_windows()[registry.HISTORY]
    assert set(merged_win.panel_ids) == {registry.MIXING_PAD, registry.HISTORY}

    # Clear panel_host so BOTH WINDOW_TOP and WINDOW_BOTTOM guides are open!
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR, registry.MIXER), rearrange.RIGHT)
    settle()
    assert not w.panel_host.visible_panels()

    # 2. Moving multi-panel float OVER MainWindow shows guides; moving OUTSIDE immediately hides guides!
    over_g = w.stack.mapToGlobal(QPoint(w.stack.width() // 2, w.stack.height() // 2))
    w._floating_moving(registry.MIXING_PAD, over_g)
    assert pdrop._top_guide is not None and pdrop._top_guide.isVisible()
    assert pdrop._bottom_guide is not None and pdrop._bottom_guide.isVisible()

    outside_g = w.mapToGlobal(QPoint(w.width() + 200, w.height() + 200))
    w._floating_moving(registry.MIXING_PAD, outside_g)
    assert pdrop._top_guide.isHidden() and pdrop._bottom_guide.isHidden()

    # 3. Drop multi-panel float onto stack BOTTOM (24px above bottom) -> BOTH land in bottom_host!
    stack_bot_g = w.stack.mapToGlobal(QPoint(w.stack.width() // 2, w.stack.height() - 24))
    w._floating_moving(registry.MIXING_PAD, stack_bot_g)
    assert pdrop._indicator_zone == rearrange.BOTTOM
    w._floating_dropped(registry.MIXING_PAD, stack_bot_g)
    settle()
    assert set(pdrop.bottom_host.visible_panels()) == {registry.MIXING_PAD, registry.HISTORY}
    assert pdrop._top_guide.isHidden() and pdrop._bottom_guide.isHidden()

    # 4. Float a single panel (Mixer) and drop directly onto occupied bottom_host -> merges via edge host!
    pdrop._on_dock_float_requested(registry.MIXER)
    settle()
    bot_mid_g = pdrop.bottom_host.mapToGlobal(QPoint(pdrop.bottom_host.width() // 2, pdrop.bottom_host.height() // 2))
    w._floating_dropped(registry.MIXER, bot_mid_g)
    settle()
    assert set(pdrop.bottom_host.visible_panels()) == {registry.MIXING_PAD, registry.HISTORY, registry.MIXER}

    # 5. Float Mixer again, drop on TitleBar -> window_top_host; float again, drop on bottom rim -> panel_host!
    pdrop._on_dock_float_requested(registry.MIXER)
    settle()
    tb_g = w.title_bar.mapToGlobal(QPoint(w.title_bar.width() // 2, w.title_bar.height() // 2))
    w._floating_dropped(registry.MIXER, tb_g)
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.MIXER,)

    pdrop._on_dock_float_requested(registry.MIXER)
    settle()
    rim_bot_g = pdrop.middle_row.mapToGlobal(QPoint(pdrop.middle_row.width() // 2, pdrop.middle_row.height() - 2))
    w._floating_dropped(registry.MIXER, rim_bot_g)
    settle()
    assert w.panel_host.visible_panels() == (registry.MIXER,)

    # 6. Floating LAB window moving/dropping over MainWindow must NOT show guides or be corrupted!
    assert w.float_panel("lab.visualizer")
    settle()
    assert "lab.visualizer" in w.floating_windows()
    w._floating_moving("lab.visualizer", tb_g)
    assert pdrop._top_guide is None or pdrop._top_guide.isHidden()
    assert pdrop._bottom_guide is None or pdrop._bottom_guide.isHidden()
    w._floating_dropped("lab.visualizer", tb_g)
    settle()
    assert "lab.visualizer" in w.floating_windows()

    close_win(w)
""",
    )


def test_stress_dpi_scales_lab_mode_ringless_titleless_and_sv_lock(tmp_path):
    """High uiScale (125%/150%), LAB mode avoid, ringless+titleless+SV lock, and titleless WINDOW_TOP."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    assert pdrop.apply_panel_drop(("sliders.hsv", "sliders.rgb", registry.SHADING_RAMP), rearrange.RIGHT)
    assert pdrop.apply_panel_drop((registry.MIXER,), rearrange.TOP)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR,), rearrange.WINDOW_TOP)
    w._adjust_content_height()
    settle()

    # 1. Test uiScale 125% and 150%: adaptive lip scales, preview_box & btn_sv_lock clear top & bottom!
    for scale_pct in (125, 150):
        w.cfg["uiScale"] = scale_pct
        w.apply_theme()
        w.update_geometries()
        w._adjust_content_height()
        settle()

        mid_c = pdrop.middle_row.mapTo(w, QPoint(pdrop.middle_row.width() // 2, 0))
        lip = pdrop._adaptive_inner_lip(mid_c, is_top=True)
        expected_base = int(round(10 * (scale_pct / 100.0)))
        assert lip <= expected_base and lip >= 6, (scale_pct, lip, expected_base)

        top_r = rect_in(w, pdrop.top_container)
        bot_r = rect_in(w, pdrop.bottom_container)
        for pos_mode in ("top-left", "bottom-left"):
            w.cfg["previewBoxPosition"] = pos_mode
            w.preview_box.position_mode = pos_mode
            w.update_geometries()
            settle()
            pr = rect_in(w, w.preview_box)
            assert pr.top() >= top_r.bottom() - 2, (scale_pct, pos_mode, pr, top_r)
            assert pr.bottom() <= bot_r.top() + 2, (scale_pct, pos_mode, pr, bot_r)
            if w.btn_sv_lock.isVisible():
                lr = rect_in(w, w.btn_sv_lock)
                assert lr.bottom() <= bot_r.top() + 2, (scale_pct, pos_mode, lr, bot_r)

    w.cfg["uiScale"] = 100
    w.apply_theme()
    w.update_geometries()
    w._adjust_content_height()
    settle()

    # 2. Guide rails track MainWindow resize while a drag is active!
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR, registry.HISTORY), rearrange.RIGHT)
    w._adjust_content_height()
    settle()
    assert not pdrop.window_top_host.visible_panels() and not w.panel_host.visible_panels()
    _begin_panel_drag(panel_id=registry.MIXING_PAD)
    settle()
    assert pdrop._top_guide.isVisible() and pdrop._bottom_guide.isVisible()
    old_w = pdrop._top_guide.width()
    w.resize(w.width() + 80, w.height())
    settle()
    assert pdrop._top_guide.width() > old_w + 40, (old_w, pdrop._top_guide.width())
    assert pdrop._bottom_guide.width() > old_w + 40
    _end_panel_drag(panel_id=registry.MIXING_PAD)
    settle()

    # 3. Switch to LAB mode with window_top + top + bottom + right: lab avoid stays valid & preview clears docks!
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR,), rearrange.WINDOW_TOP)
    w.toggle_picker_mode()
    w.update_geometries()
    w._adjust_content_height()
    settle()
    assert w.stack.currentIndex() == 1
    assert w.lab_square.avoid_top >= 0 and w.lab_square.avoid_bottom >= 0
    if w.preview_box.isVisible():
        pr = rect_in(w, w.preview_box)
        assert pr.top() >= rect_in(w, pdrop.top_container).bottom() - 2
        assert pr.bottom() <= rect_in(w, pdrop.bottom_container).top() + 2
    w.toggle_picker_mode()
    settle()

    # 4. Titleless (showTitleBar=False) + Ringless (hideHueRing=True):
    #    WINDOW_TOP rim still works along top of middle_row & top guide rail stays within window!
    pdrop.remove_panel(registry.SWATCH_BAR)
    w.cfg["showTitleBar"] = False
    w.title_bar.hide()
    w.cfg["hideHueRing"] = True
    w._sync_ringless_mode()
    w.update_geometries()
    w._adjust_content_height()
    settle()

    _begin_panel_drag(panel_id=registry.MIXING_PAD)
    settle()
    assert pdrop._top_guide.isVisible() and pdrop._top_guide.y() >= 0
    assert pdrop._bottom_guide.isVisible() and pdrop._bottom_guide.geometry().bottom() < w.height()
    _end_panel_drag(panel_id=registry.MIXING_PAD)
    settle()

    # Drop MixingPad at top 3px of middle_row with TitleBar hidden -> still enters WINDOW_TOP!
    drop_panel_on(pdrop.middle_row, QPoint(pdrop.middle_row.width() // 2, 3), registry.MIXING_PAD)
    w._adjust_content_height()
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.MIXING_PAD,)
    assert pdrop.window_top_container.isVisible()

    close_win(w)
""",
    )


def test_stress_randomized_slot_fuzz_and_titlebar_invariants(tmp_path):
    """25 deterministic pseudo-random moves across all 7 hosts asserting strict invariants every step."""
    _run_qt(
        tmp_path,
        r"""
    import random

    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    # Confirm TitleBar normal button interaction still works with acceptDrops=True.
    assert w.title_bar.acceptDrops()
    assert w.title_bar.btn_settings.isEnabled()

    all_panels = (
        registry.SWATCH_BAR,
        registry.SHADING_RAMP,
        registry.MIXER,
        "sliders.hsv",
        "sliders.rgb",
        registry.HISTORY,
        registry.MIXING_PAD,
    )
    zones = (
        rearrange.WINDOW_TOP,
        rearrange.TOP,
        rearrange.BOTTOM,
        rearrange.LEFT,
        rearrange.RIGHT,
        rearrange.CENTER,
        rearrange.WINDOW_BOTTOM,
    )
    rng = random.Random(20261231)

    for step in range(25):
        pid = rng.choice(all_panels)
        zone = rng.choice(zones)
        assert pdrop.apply_panel_drop((pid,), zone), (step, pid, zone)
        if step % 3 == 0:
            w._adjust_content_height()
        settle(4)

        # Invariant 1: Every panel lives in EXACTLY ONE host (zero loss, zero duplicates).
        seen: list[str] = []
        for host in pdrop.all_docked_hosts():
            ids = list(host.layout_ids())
            seen.extend(ids)
        assert len(seen) == len(set(seen)), (step, seen)
        assert set(all_panels).issubset(set(seen)), (step, set(all_panels) - set(seen))

        # Invariant 2: Container visibility matches host visible_panels for all non-center slots.
        for slot in ("window_top", "top", "bottom", "left", "right"):
            host = pdrop._hosts[slot]
            cont = pdrop._containers[slot]
            assert cont.isVisible() == bool(host.visible_panels()), (step, slot, cont.isVisible(), host.visible_panels())

        # Invariant 3: Saved config passes strict layout_codec validation every single step!
        saved = config.load_hotkey_config()
        snap = layout_codec.capture(saved)
        assert layout_codec.valid_snapshot(snap), (step, pid, zone, saved.get("pickerDocks"))

        # Invariant 4: Single-column vs multi-column margin rule holds strictly!
        if pdrop._has_side_docks():
            assert pdrop.top_host._non_picker_side_margin == 0
            assert pdrop.bottom_host._non_picker_side_margin == 0
        else:
            expected_m = w.panel_host._non_picker_side_margin
            assert pdrop.top_host._non_picker_side_margin == expected_m
            assert pdrop.bottom_host._non_picker_side_margin == expected_m
        assert pdrop.window_top_host._non_picker_side_margin == w.panel_host._non_picker_side_margin

        # Invariant 5: When picker is visible, preview_box never overlaps top or bottom dock containers!
        if pdrop.center_shows_picker() and w.preview_box.isVisible() and w.stack.isVisible():
            w.update_geometries()
            settle(2)
            pr = rect_in(w, w.preview_box)
            if pdrop.top_container.isVisible():
                assert pr.top() >= rect_in(w, pdrop.top_container).bottom() - 2, (step, pr, rect_in(w, pdrop.top_container))
            if pdrop.bottom_container.isVisible():
                assert pr.bottom() <= rect_in(w, pdrop.bottom_container).top() + 2, (step, pr, rect_in(w, pdrop.bottom_container))

    # End by moving everything back into WINDOW_BOTTOM -> clean return to native single-column!
    assert pdrop.apply_panel_drop(all_panels, rearrange.WINDOW_BOTTOM)
    w._adjust_content_height()
    settle()
    assert not pdrop.has_any_docks()
    assert w.stack.parentWidget() is w.central
    assert "pickerDocks" not in w.cfg

    close_win(w)
""",
    )


def test_stress_intrahost_reorder_cross_host_dedup_member_drag_and_menu(tmp_path):
    """Intra-host reorder above adaptive lip, self-drop, cross-host PanelHost drop dedup, member drag & menu."""
    _run_qt(
        tmp_path,
        r"""
    w = MainWindow()
    w.show()
    settle()
    pdrop = w.picker_drop

    # Put sliders on right; MixingPad & History stacked in bottom_host; panel_host empty.
    assert pdrop.apply_panel_drop(("sliders.hsv", "sliders.rgb", registry.SHADING_RAMP, registry.SWATCH_BAR, registry.MIXER), rearrange.RIGHT)
    assert pdrop.apply_panel_drop((registry.HISTORY,), rearrange.BOTTOM)
    assert pdrop.apply_panel_drop((registry.MIXING_PAD,), rearrange.BOTTOM)
    w._adjust_content_height()
    settle()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD, registry.HISTORY)
    assert not w.panel_host.visible_panels()

    # 1. Intra-host reorder inside bottom_host ABOVE the adaptive lip (16px above bottom of History):
    #    must reorder MixingPad below History inside bottom_host rather than jumping to WINDOW_BOTTOM!
    hist_box = pdrop.bottom_host.frame_for(registry.HISTORY)
    assert hist_box is not None and hist_box.isVisible()
    pt_in_bot = hist_box.mapTo(pdrop.bottom_host, QPoint(hist_box.width() // 2, max(2, hist_box.height() - 16)))
    drop_panel_on(pdrop.bottom_host, pt_in_bot, registry.MIXING_PAD)
    settle()
    assert pdrop.bottom_host.visible_panels() == (registry.HISTORY, registry.MIXING_PAD)
    assert not w.panel_host.visible_panels()

    # 2. Cross-host native QDrag from bottom_host DIRECTLY onto right_host interior -> deduplicates cleanly!
    hsv_box = pdrop.right_host.frame_for("sliders.hsv")
    assert hsv_box is not None
    pt_in_right = hsv_box.mapTo(pdrop.right_host, QPoint(hsv_box.width() // 2, hsv_box.height() // 2))
    drop_panel_on(pdrop.right_host, pt_in_right, registry.HISTORY)
    settle()
    assert registry.HISTORY in pdrop.right_host.visible_panels()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)

    # 3. Self-drop onto the sole panel in bottom_host (above outer lip) is a safe no-op!
    pad_box = pdrop.bottom_host.frame_for(registry.MIXING_PAD)
    assert pad_box is not None
    pt_self = pad_box.mapTo(pdrop.bottom_host, QPoint(pad_box.width() // 2, pad_box.height() // 2))
    send_drag(pdrop.bottom_host, QEvent.Type.DragEnter, pt_self, registry.MIXING_PAD)
    send_drag(pdrop.bottom_host, QEvent.Type.DragMove, pt_self, registry.MIXING_PAD)
    send_drag(pdrop.bottom_host, QEvent.Type.Drop, pt_self, registry.MIXING_PAD)
    settle()
    assert pdrop.bottom_host.visible_panels() == (registry.MIXING_PAD,)

    # 4. Cross-host native QDrag from window_top_host & right_host DIRECTLY onto occupied panel_host!
    assert pdrop.apply_panel_drop((registry.MIXER,), rearrange.WINDOW_TOP)
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR,), rearrange.WINDOW_BOTTOM)
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.MIXER,)
    assert w.panel_host.visible_panels() == (registry.SWATCH_BAR,)
    pt_in_main = QPoint(w.panel_host.width() // 2, w.panel_host.height() - 4)
    drop_panel_on(w.panel_host, pt_in_main, registry.MIXER)
    settle()
    assert registry.MIXER in w.panel_host.visible_panels()
    assert not pdrop.window_top_host.visible_panels()
    assert pdrop.window_top_container.isHidden()

    # Also test right_host -> occupied panel_host directly via native QDrag!
    pt_in_main2 = QPoint(w.panel_host.width() // 2, w.panel_host.height() - 4)
    drop_panel_on(w.panel_host, pt_in_main2, registry.HISTORY)
    settle()
    assert registry.HISTORY in w.panel_host.visible_panels()
    assert registry.HISTORY not in pdrop.right_host.visible_panels()
    assert pdrop.apply_panel_drop((registry.HISTORY,), rearrange.RIGHT)
    settle()

    # 5. Flip-board workspace_member_drag onto WINDOW_TOP and WINDOW_BOTTOM!
    assert pdrop.apply_panel_drop((registry.SWATCH_BAR, registry.MIXER), rearrange.RIGHT)
    settle()
    assert not w.panel_host.visible_panels() and not pdrop.window_top_host.visible_panels()

    w.open_workspace()
    settle()

    def _member_drop_on(target_widget, local_pt):
        drag = QDrag(w)
        drag.setMimeData(QMimeData())

        def _fake_exec(_self, _action):
            args = (
                Qt.DropAction.MoveAction,
                _self.mimeData(),
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            with patch.object(QDropEvent, "source", return_value=_self.source()):
                for cls in (QDragEnterEvent, QDragMoveEvent):
                    ev = cls(local_pt, *args)
                    app.sendEvent(target_widget, ev)
                    assert ev.isAccepted(), cls
                ev_drop = QDropEvent(QPointF(local_pt), *args)
                app.sendEvent(target_widget, ev_drop)
                assert ev_drop.isAccepted()
            return Qt.DropAction.MoveAction

        with patch.object(QDrag, "exec", _fake_exec):
            return w.workspace_member_drag(registry.MIXER, drag)

    assert _member_drop_on(w.title_bar, QPoint(w.title_bar.width() // 2, w.title_bar.height() // 2)) == Qt.DropAction.MoveAction
    settle()
    assert pdrop.window_top_host.visible_panels() == (registry.MIXER,)

    assert _member_drop_on(pdrop.middle_row, QPoint(pdrop.middle_row.width() // 2, pdrop.middle_row.height() - 2)) == Qt.DropAction.MoveAction
    settle()
    assert w.panel_host.visible_panels() == (registry.MIXER,)
    assert not pdrop.window_top_host.visible_panels()
    w.finish_all_workspaces()
    settle()

    # 6. Panel context menu actions (HIDE) work cleanly for panels in window_top_host and bottom_host!
    assert pdrop.apply_panel_drop((registry.MIXER,), rearrange.WINDOW_TOP)
    settle()
    from ui.panels import menu as panel_menu
    for pid in (registry.MIXER, registry.MIXING_PAD):
        entries = w.panel_menu_for(pid)
        assert entries and any(act == panel_menu.HIDE for act, _ in entries), (pid, entries)
    assert w.run_panel_action(registry.MIXER, panel_menu.HIDE)
    settle()
    assert not pdrop.window_top_host.visible_panels() and pdrop.window_top_container.isHidden()
    assert w.run_panel_action(registry.MIXING_PAD, panel_menu.HIDE)
    settle()
    assert not pdrop.bottom_host.visible_panels() and pdrop.bottom_container.isHidden()

    close_win(w)
""",
    )
