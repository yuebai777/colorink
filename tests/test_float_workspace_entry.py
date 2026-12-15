"""The workspace entry targets a window; the grip actions also target a module."""

from unittest.mock import Mock, call

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QEnterEvent,
    QImage,
    QMouseEvent,
)
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

from core import config, i18n
from ui.panels import registry, store, tree
from ui.panels.drag import is_panel_drag_active
from ui.panels.floating import FloatingPanelWindow, PanelChrome
from ui.widgets.title_bar import PanelGripsButton, TitleBar
from ui.window.floating_mixin import FloatingPanelsMixin

from .test_border_themes import _make_theme_host
from .test_ringless_preview_support import qapp  # noqa: F401

RGB = registry.slider_panel_id("RGB")
LAB = registry.LAB_FLOAT_ID
LEFT = Qt.MouseButton.LeftButton


@pytest.fixture
def owner(qapp):  # noqa: F811
    previous = i18n.get_language()
    main = QWidget()
    main.actions = Mock()
    for name in ("toggle_floating_workspace", "workspace_float_customize", "workspace_float_hide",
                 "workspace_customize", "workspace_hide", "dock_panel"):
        setattr(main, name, getattr(main.actions, name))
    main.show()
    yield main
    for win in main.findChildren(FloatingPanelWindow):
        win.hide()
    main.hide()
    main.deleteLater()
    qapp.sendPostedEvents(main, QEvent.Type.DeferredDelete)
    i18n.set_language(previous)


def _float(owner, pid):
    window = FloatingPanelWindow(pid, pid, owner, no_focus=True)
    window.set_panel(QLabel(pid))
    window.resize(240, 150)
    window.show()
    return window


@pytest.fixture
def paired_windows(qapp):  # noqa: F811
    main = _make_theme_host(qapp, {"borderStyle": "default"})
    stub = main.title_bar
    main.title_bar = TitleBar(main)
    main.main_layout.replaceWidget(stub, main.title_bar)
    stub.hide()
    main.title_bar.show()
    main.toggle_workspace = Mock()
    main.toggle_floating_workspace = Mock()
    win = _float(main, RGB)
    win.set_drag_enabled(False)
    main.floating_windows = lambda: {RGB: win}
    yield main, win
    win.hide()
    main.hide()
    main.deleteLater()
    qapp.sendPostedEvents(main, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("ratio", [1.0, 1.5, 2.0])
def test_workspace_buttons_scale_and_align_together(paired_windows, ratio):
    main, win = paired_windows
    main.devicePixelRatio = win.devicePixelRatio = lambda: ratio
    sizes = []
    for scale in (0.5, 0.75, 1.0, 1.75, 2.0):
        main.apply_theme(scale, is_resize_event=True)
        main.title_bar.layout().activate()
        a, b = main.title_bar.btn_panels, win.title_bar.btn_panels
        assert a.size() == b.size()
        assert a.width() == a.height()
        if scale == 1.0:
            assert a.size() == main.title_bar.btn_settings.size()
        sizes.append(a.width())
        for bar in (main.title_bar, win.title_bar):
            rect = bar.btn_panels.geometry()
            # The hit box may move down to clear the top resize strip, but
            # the ink should still line up with the title and other controls.
            button = bar.btn_panels
            image = _pixels(button)
            rows = [y for y in range(image.height())
                    if any(image.pixelColor(x, y).alpha() > 20 for x in range(image.width()))]
            assert abs(2 * rect.y() + min(rows) + max(rows) + 1 - bar.height()) <= 2
            assert bar.childAt(rect.topLeft()) is bar.btn_panels
            assert bar.childAt(rect.bottomRight()) is bar.btn_panels
        assert b.y() >= win.title_bar.EDGE_SLACK
        before = b.geometry()
        win.set_drag_enabled(True)
        assert b.geometry() == before
        win.set_drag_enabled(False)
    assert sizes[0] <= sizes[1] < sizes[2] < sizes[3] <= sizes[4]


def _pixels(button, hovered=False):
    # Send local events: the offscreen desktop may be smaller than both windows.
    if hovered:
        pos = QPointF(button.rect().center())
        glob = button.mapToGlobal(pos)
        QApplication.sendEvent(button, QEnterEvent(pos, button.mapTo(button.window(), pos), glob))
        QApplication.sendEvent(button, QMouseEvent(QEvent.Type.MouseMove, pos, glob,
                              Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                              Qt.KeyboardModifier.NoModifier))
    else:
        QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
    image = QImage(button.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    button.render(image, flags=QWidget.RenderFlag.DrawChildren)
    return image


@pytest.mark.parametrize("theme", ["white", "black"])
def test_workspace_button_pixels_and_click_targets(paired_windows, theme):
    main, win = paired_windows
    main.cfg["ui-theme"] = theme
    main.devicePixelRatio = lambda: 1.0
    main.apply_theme(1.0, is_resize_event=True)
    main.title_bar.layout().activate()
    a, b = main.title_bar.btn_panels, win.title_bar.btn_panels

    def icon(bar, hovered):
        # Sample the full 14px glyph around the title center, not the center
        # of a hit box that must leave the floating resize edge accessible.
        button = bar.btn_panels
        top = bar.height() // 2 - button.y() - 7
        return _pixels(button, hovered).copy(button.width() // 2 - 7, top, 14, 14)

    states = {}
    for hovered in (False, True):
        for checked in (False, True):
            main.title_bar.sync_panel_grips(checked)
            win.set_drag_enabled(checked)
            states[hovered, checked] = icon(main.title_bar, hovered)
            assert states[hovered, checked] == icon(win.title_bar, hovered)
    assert states[False, False] != states[False, True]
    assert states[False, False] != states[True, False]
    assert states[False, True] == states[True, True]

    for button in (a, b):
        QTest.mouseClick(button, LEFT, pos=button.rect().bottomRight())
        assert not is_panel_drag_active()
    main.toggle_workspace.assert_called_once_with()
    main.toggle_floating_workspace.assert_called_once_with(win)


def test_workspace_entry_stays_local_across_grip_and_group_changes(owner):
    win = _float(owner, RGB)
    lab = _float(owner, registry.LAB_FLOAT_ID)
    for window in (win, lab):
        bar = window.title_bar
        button = bar.btn_panels
        assert isinstance(button, PanelGripsButton)
        assert button.focusPolicy() == Qt.FocusPolicy.NoFocus
        for enabled in (False, True, False):
            window.set_drag_enabled(enabled)
            assert button.isVisible() and button.isChecked() == enabled
            assert bar.childAt(button.geometry().center()) is button
            QTest.mousePress(button, LEFT)
            assert bar._press is None and not is_panel_drag_active()
            QTest.mouseRelease(button, LEFT)
            assert owner.actions.mock_calls == [call.toggle_floating_workspace(window)]
            owner.actions.reset_mock()
    win.set_drag_enabled(True)
    win.add_panel(registry.HISTORY, QLabel("history"))
    assert win.title_bar.btn_panels.isVisible()
    win.title_bar.btn_panels.click()
    assert owner.actions.mock_calls == [call.toggle_floating_workspace(win)]


def test_grip_actions_use_current_window_and_module_including_lab(owner):
    win = _float(owner, RGB)
    win.set_drag_enabled(True)

    def exercise(window, bar, pid):
        owner.actions.reset_mock()
        for button in bar._edit_buttons:
            QTest.mouseClick(button, LEFT)
        assert owner.actions.mock_calls == [call.workspace_float_customize(window, pid),
                                            call.workspace_float_hide(window, pid)]

    exercise(win, win.title_bar, RGB)
    win.add_panel(registry.HISTORY, QLabel("history"))
    for pid in (RGB, registry.HISTORY):
        exercise(win, win.panel_host.frame_for(pid).title_bar, pid)
    win.take_panel(RGB)
    exercise(win, win.title_bar, registry.HISTORY)
    lab = _float(owner, registry.LAB_FLOAT_ID)
    lab.set_drag_enabled(True)
    exercise(lab, lab.title_bar, registry.LAB_FLOAT_ID)


def test_entry_tracks_language_chrome_and_leaves_title_and_controls_free(owner):
    win = _float(owner, RGB)
    bar = win.title_bar
    button = bar.btn_panels
    for lang, label in (("zh", "编辑工作区"), ("en", "Edit workspace")):
        i18n.set_language(lang)
        assert button.accessibleName() == label and label in button.toolTip()

    heights = []
    for scale, color in ((0.75, "#ffffff"), (1.0, "#123456"), (1.75, "#abcdef")):
        win.apply_chrome(PanelChrome(background="#333333", scale=scale, bar_text=color))
        assert button._fg_color == QColor(color)
        heights.append(button.height())
        for enabled in (True, False):
            win.set_drag_enabled(enabled)
            bar.resize(120, bar.height())
            rect = button.geometry()
            assert rect.top() >= bar.EDGE_SLACK and rect.left() >= bar.EDGE_SLACK
            assert bar.rect().contains(rect) and rect.right() < bar.width() // 3
            title = bar.title_rect()
            # Preserve the existing 35px OKLCh label / drag area even at 120px.
            assert title.width() >= 35 and bar.childAt(title.center()) is None
            assert not rect.intersects(title)
            controls = [bar.dropdown_rect(), bar.pin_rect(), bar.close_rect()]
            controls.extend(b.geometry() for b in bar._edit_buttons if b.isVisible())
            for control in controls:
                assert not control.intersects(rect) and not control.intersects(title)
    assert heights[0] < heights[1] < heights[2]

    options, dropped = [], []
    win.options_requested.connect(options.append)
    bar.dropped_at.connect(dropped.append)
    QTest.mouseClick(bar, LEFT, pos=bar.dropdown_rect().center())
    assert len(options) == 1
    start = bar.title_rect().center()
    old_pos = win.pos()
    QTest.mousePress(bar, LEFT, pos=start)
    assert is_panel_drag_active()
    step = QPoint(30, 10)
    bar.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, QPointF(start + step),
                                   QPointF(bar.mapToGlobal(start + step)), Qt.MouseButton.NoButton,
                                   LEFT, Qt.KeyboardModifier.NoModifier))
    assert win.pos() == old_pos + step
    QTest.mouseRelease(bar, LEFT, pos=start)
    assert len(dropped) == 1 and not is_panel_drag_active() and not owner.actions.mock_calls


def test_panel_ids_keep_the_hidden_face_and_canonical_order(owner):
    win = FloatingPanelWindow(RGB, "RGB", owner)
    assert win.panel_ids == (RGB,)
    win.set_panel(QLabel("rgb"))
    win.add_panel(registry.HISTORY, QLabel("history"))
    for hidden in (RGB, registry.HISTORY):
        win.panel_host.set_hidden_panels({hidden})
        assert hidden not in win.panel_host.mounted_panels()
        assert win.panel_ids == win.tree().panels() == (RGB, registry.HISTORY)


def test_lab_drag_only_reorders_its_own_floating_copy(owner):
    win = _float(owner, RGB)
    win.set_drag_enabled(True)
    win.add_panel(LAB, QLabel("lab"))
    host = win.panel_host
    host.layout().activate()
    bar = host.frame_for(LAB).title_bar
    mime = bar.mime_data()
    pos = host.frame_for(RGB).mapTo(host, QPoint(40, 1))
    args = Qt.DropAction.MoveAction, mime, LEFT, Qt.KeyboardModifier.NoModifier
    external = QDragEnterEvent(pos, *args)
    external.source = lambda: owner
    host.dragEnterEvent(external)
    assert not external.isAccepted()
    for event, handler in ((QDragEnterEvent(pos, *args), host.dragEnterEvent),
                           (QDragMoveEvent(pos, *args), host.dragMoveEvent),
                           (QDropEvent(QPointF(pos), *args), host.dropEvent)):
        event.source = lambda: bar
        handler(event)
        assert event.isAccepted()
    assert win.panel_ids == (LAB, RGB)


class _LabOwner(FloatingPanelsMixin, QWidget):
    def __init__(self):
        super().__init__()
        self.cfg = {"visualizerMode": "oklab", "panelDrag": True}
        self.rgb = QLabel("rgb", self)

    def panel_widget(self, pid):
        return self.rgb if pid == RGB else None


@pytest.fixture
def lab_owner(qapp, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "save_hotkey_config", Mock())
    main = _LabOwner()
    main.show()
    yield main
    for win in main.findChildren(FloatingPanelWindow):
        win.hide()
    main.hide()
    main.deleteLater()
    qapp.sendPostedEvents(main, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("members", [(LAB, RGB), (RGB, LAB)])
def test_restore_mixed_lab_and_close_only_the_copy(lab_owner, members):
    main = lab_owner
    rect = (80, 90, 420, 500)
    leader, other = members
    store.save_floating_into(main.cfg, {
        leader: store.FloatingState(rect, False, tree=tree.Tabs(members), user_resized=True),
        other: store.FloatingState(rect, False, group_id=leader),
    })
    main.restore_floating_panels()
    win = main.floating_windows()[LAB]
    assert win is main.floating_windows()[RGB]
    assert win.panel_ids == members and isinstance(win.tree(), tree.Tabs)
    assert not win.always_on_top() and win._user_resized
    page = main._floating_lab_page
    assert win.panel(LAB) is page and page.is_floating_lab_page
    assert main._floating_preview_boxes == [page.preview]
    win.panel_host.set_hidden_panels({LAB})
    main._save_floating_state()
    assert store.load_floating_from(main.cfg)[leader].tree.panels() == members
    assert main.dock_panel(LAB)
    assert main._floating_lab_page is None and not main._floating_preview_boxes
    assert main.floating_windows() == {RGB: win} and win.panel_ids == (RGB,)
    assert win.isVisible() and win.panel(RGB) is main.rgb and main.rgb.window() is win
    assert set(store.load_floating_from(main.cfg)) == {RGB}


def test_standalone_lab_uses_common_wiring_and_can_grow_into_group(lab_owner):
    main = lab_owner
    main._wire_floating_window = Mock(wraps=main._wire_floating_window)
    store.save_floating_into(main.cfg, {LAB: store.FloatingState((80, 90, 400, 400))})
    main.restore_floating_panels()
    win = main.floating_windows()[LAB]
    main._wire_floating_window.assert_called_once_with(win)
    assert win.windowTitle() == "OKLab"
    win.add_panel(RGB, main.rgb)
    main.floating_windows()[RGB] = win
    assert "RGB" in win.windowTitle() and "OKLab" in win.windowTitle()
    assert main.dock_panel(LAB)
    assert win.windowTitle() == "RGB" and win.isVisible()
