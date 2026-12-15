"""Workspace actions on the real host, floating title and active picker grip."""

# ruff: noqa: F811  -- parameters request shared pytest fixtures by name.
import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QLabel, QStackedWidget, QToolButton, QWidget

from core import i18n
from ui.panels import registry
from ui.panels.drag import PANEL_MIME, is_panel_drag_active
from ui.panels.floating import FloatingPanelWindow, PanelChrome
from ui.panels.host import PanelHost
from ui.panels.tree import Leaf
from ui.wheel_grip import WheelGripBar
from ui.window.picker_actions import PickerActionsMixin

from .test_ringless_preview_support import qapp  # noqa: F401

RGB = registry.slider_panel_id("RGB")
WHEEL = registry.wheel_panel_id("hsv")
LEFT = Qt.MouseButton.LeftButton


class _Main(QWidget):
    def __init__(self):
        super().__init__()
        self.cfg = {"panelDrag": False}
        self.calls = []

    def workspace_customize(self, pid):
        self.calls.append(("customize", pid))

    def workspace_hide(self, pid):
        self.calls.append(("hide", pid))

    def _wheel_visible_keys(self):
        return ["hsv", "rgb"]


@pytest.fixture
def main(qapp):
    previous = i18n.get_language()
    i18n.set_language("zh")
    owner = _Main()
    owner.resize(280, 240)
    owner.show()
    yield owner
    for win in owner.findChildren(FloatingPanelWindow):
        win.hide()
    owner.hide()
    owner.deleteLater()
    i18n.set_language(previous)


def _buttons(bar):
    return [b for b in bar.findChildren(QToolButton) if b.isVisible()]


def _exercise(main, bar, pid):
    buttons = sorted(_buttons(bar), key=lambda b: b.x())
    assert len(buttons) == 2
    assert not buttons[0].geometry().intersects(buttons[1].geometry())
    main.calls.clear()
    for button in buttons:
        assert bar.childAt(button.geometry().center()) is button
        assert button.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert button.accessibleName() and button.toolTip()
        QTest.mousePress(button, LEFT)
        assert not is_panel_drag_active() and bar._press is None
        QTest.mouseRelease(button, LEFT)
    assert main.calls == [("customize", pid), ("hide", pid)]


@pytest.mark.parametrize("pid", [RGB, registry.HISTORY, registry.MIXER,
                                 registry.SWATCH_BAR, WHEEL])
def test_docked_controls_leave_drag_alone_and_double_click_does_not_float(main, pid):
    content = QLabel(pid, main)
    host = PanelHost(lambda _: content, main)
    host.resize(210, 100)
    host.show()
    host.set_tree(Leaf(pid))
    assert not host.frame_for(pid)
    host.set_drag_enabled(True)
    bar = host.frame_for(pid).title_bar
    floated = []
    host.float_requested.connect(floated.append)
    _exercise(main, bar, pid)
    assert not floated
    assert bytes(bar.mime_data().data(PANEL_MIME)) == pid.encode()
    QTest.mousePress(bar, LEFT, pos=QPoint(18, 8))
    assert bar._press == QPoint(18, 8)
    QTest.mouseRelease(bar, LEFT, pos=QPoint(18, 8))
    QTest.mouseDClick(bar, LEFT, pos=QPoint(18, 8))
    assert not floated
    host.set_drag_enabled(False)
    assert host.frame_for(pid) is None and not _buttons(bar)
    assert host.widget_for(pid) is content


def test_live_language_switch_and_small_themed_grip(main):
    panel = QLabel("history", main)
    host = PanelHost(lambda _: panel, main)
    host.resize(120, 100)
    host.show()
    host.set_drag_enabled(True)
    host.set_tree(Leaf(registry.HISTORY))
    bar = host.frame_for(registry.HISTORY).title_bar
    assert "历史" in bar.accessibleName()
    assert {b.accessibleName() for b in _buttons(bar)} == {"属性", "隐藏"}
    i18n.set_language("en")
    assert "History" in bar.accessibleName()
    assert {b.accessibleName() for b in _buttons(bar)} == {"Properties", "Hide"}
    assert "History" in bar.toolTip()
    for scale in (0.75, 1.5):
        host.apply_chrome(PanelChrome(bar_bg="#293849", bar_text="#efffff", scale=scale))
        bar.grab()
        assert bar.height() == round(16 * scale)
        _exercise(main, bar, registry.HISTORY)


def test_main_picker_grip_edits_hides_and_drags_the_active_page(main):
    main.stack = QStackedWidget(main)
    main.stack.addWidget(QWidget())
    main.pane_lab = QWidget()
    main.stack.addWidget(main.pane_lab)
    main.stack.show()
    bar = main.wheel_grip_bar = WheelGripBar(WHEEL, "HSV", main)
    bar.resize(200, 16)
    PickerActionsMixin._sync_wheel_grip(main)
    assert bar.isHidden() and not _buttons(bar)
    main.cfg.update(panelDrag=True, visualizerMode="oklab")
    for page, key, pid, name in (
        (0, "hsv", WHEEL, "HSV"),
        (1, "hsv", registry.OKLAB_FLOAT_ID, "OKLab"),
        (0, "rgb", "wheel.rgb", "RGB"),
    ):
        main.stack.setCurrentIndex(page)
        main._current_module = key
        PickerActionsMixin._sync_wheel_grip(main)
        assert name in bar.accessibleName()
        assert bytes(bar.mime_data().data(PANEL_MIME)) == pid.encode()
        _exercise(main, bar, pid)
    main.cfg["panelDrag"] = False
    PickerActionsMixin._sync_wheel_grip(main)
    assert bar.isHidden() and not _buttons(bar)


def test_single_float_and_group_use_only_the_grips_for_individual_modules(main):
    win = FloatingPanelWindow(RGB, "RGB", main, no_focus=True)
    win.set_panel(QLabel("rgb"))
    win.resize(160, 130)
    win.show()
    bar = win.title_bar
    docked, dropped = [], []
    win.dock_requested.connect(docked.append)
    bar.dropped_at.connect(dropped.append)
    assert not _buttons(bar)
    before = bar.pin_rect(), bar.close_rect(), bar.dropdown_rect()
    win.set_drag_enabled(True)
    _exercise(main, bar, RGB)
    assert before == (bar.pin_rect(), bar.close_rect(), bar.dropdown_rect())
    QTest.mouseDClick(_buttons(bar)[0], LEFT)
    QTest.mouseRelease(_buttons(bar)[0], LEFT)
    assert not docked and not dropped
    for button in _buttons(bar):
        assert button.y() >= bar.EDGE_SLACK
        assert all(not rect.intersects(button.geometry()) for rect in before)
    win.add_panel(WHEEL, QLabel("wheel"))
    assert not _buttons(bar)
    for pid in (RGB, WHEEL):
        _exercise(main, win.panel_host.frame_for(pid).title_bar, pid)
    win.take_panel(RGB)
    assert win.panel_ids == (WHEEL,)
    _exercise(main, bar, WHEEL)
    before = bar.pin_rect(), bar.close_rect(), bar.dropdown_rect()
    win.set_drag_enabled(False)
    assert not _buttons(bar)
    assert before == (bar.pin_rect(), bar.close_rect(), bar.dropdown_rect())
    QTest.mouseDClick(bar, LEFT, pos=bar.title_rect().center())
    assert docked == [WHEEL]


def test_lab_float_and_tear_preview(main):
    pid = registry.LAB_FLOAT_ID
    main.cfg["panelDrag"] = True
    for preview in (True, False):
        win = FloatingPanelWindow(pid, "OKLab", main, preview_only=preview)
        win._title_override = "OKLab"
        win.set_panel(QLabel("lab"))
        win.show()
        if preview:
            assert not _buttons(win.title_bar)
        else:
            assert "OKLab" in win.title_bar.accessibleName()
            _exercise(main, win.title_bar, pid)
        win.hide()


def test_narrow_float_keeps_the_color_space_instead_of_truncating_it(main):
    pid = registry.slider_panel_id("OKLCh")
    win = FloatingPanelWindow(pid, "OKLCh", main)
    win.set_panel(QLabel("slider"))
    win.set_drag_enabled(True)
    win.show()
    bar = win.title_bar
    i18n.set_language("en")
    metrics = bar.fontMetrics()
    bar.resize(120, bar.height())
    # Leave 35 px for the module name at the minimum float width (11 px UI font).
    assert min(b.x() for b in _buttons(bar)) - 17 - 2 >= 35
    assert bar.accessibleName() == "OKLCh Sliders"
    assert bar._grip_label(metrics, metrics.horizontalAdvance("OKLCh")) == "OKLCh"
    assert bar._grip_label(metrics, 220) == "OKLCh Sliders"
    assert "OKLCh Sliders" in bar.toolTip()
