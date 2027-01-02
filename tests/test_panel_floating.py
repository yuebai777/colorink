"""浮出面板（B-5）：把一块拆成独立窗口，再收回来。

浮出**不进停靠树** —— 树仍然记着这块面板的家在哪，宿主只是暂时不挂它。
这样收回来的时候不用猜位置，也不用在树里表达"不在任何容器里"。
"""

import pytest
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QLabel

from ui.panels import registry, store
from ui.panels import tree as dock
from ui.panels.host import PanelHost

from .test_ringless_preview_support import qapp  # noqa: F401

RGB = registry.slider_panel_id("RGB")
HSV = registry.slider_panel_id("HSV")
HSL = registry.slider_panel_id("HSL")


def column(*panel_ids):
    return dock.Split(dock.VERTICAL, tuple(dock.Leaf(p) for p in panel_ids),
                      (), False)


# ── 存档 ─────────────────────────────────────────────────────────────────

def test_floating_geometry_round_trips():
    cfg = {}
    store.save_floating_into(cfg, {RGB: store.FloatingState((10, 20, 200, 120))})
    assert store.load_floating_from(cfg)[RGB].rect == (10, 20, 200, 120)
    assert store.load_floating_from(cfg)[RGB].on_top is True, "默认置顶"


def test_no_record_means_nothing_is_floating():
    assert store.load_floating_from({}) == {}
    assert store.load_floating_from(None) == {}
    assert store.load_floating_from({store.FLOATING_KEY: "垃圾"}) == {}


def test_a_panel_this_build_dropped_is_forgotten():
    cfg = {store.FLOATING_KEY: {"no-such-panel": [0, 0, 100, 100]}}
    assert store.load_floating_from(cfg) == {}


@pytest.mark.parametrize("broken", [
    [0, 0, 100], [0, 0, 100, 0], [0, 0, -5, 100], "nope", {"x": 1},
    [0, 0, "100", 100],
])
def test_broken_geometry_is_dropped(broken):
    cfg = {store.FLOATING_KEY: {RGB: broken}}
    assert store.load_floating_from(cfg) == {}


def test_clearing_floating_removes_the_key():
    cfg = {}
    store.save_floating_into(cfg, {RGB: store.FloatingState((1, 2, 3, 4))})
    store.save_floating_into(cfg, {})
    assert store.FLOATING_KEY not in cfg


# ── 宿主 ─────────────────────────────────────────────────────────────────

@pytest.fixture
def host(qapp):
    made = {}
    asked = []

    def provider(panel_id):
        asked.append(panel_id)
        made.setdefault(panel_id, QLabel(panel_id))
        return made[panel_id]

    host = PanelHost(provider)
    host.set_tree(column(RGB, HSV, HSL))
    host._asked = asked
    return host


def test_a_floating_panel_is_not_mounted(host):
    host.set_floating_panels({HSV})
    assert host.mounted_panels() == (RGB, HSL)
    assert host.widget_for(HSV) is None


def test_the_provider_is_not_even_asked_for_a_floating_panel(host):
    host.set_floating_panels({HSV})
    host._asked.clear()
    host.set_tree(column(RGB, HSV, HSL))
    assert HSV not in host._asked, "浮出的面板归浮窗管，宿主不该去要它"


def test_docking_back_puts_it_where_the_tree_says(host):
    host.set_floating_panels({HSV})
    host.set_floating_panels(set())
    assert host.mounted_panels() == (RGB, HSV, HSL)


def test_the_tree_still_remembers_a_floating_panel(host):
    """树是"家"的记录，浮出只是暂时不在家。"""
    host.set_floating_panels({HSV})
    assert HSV in host.tree().panels()


def test_setting_the_same_floating_set_twice_does_not_remount(host):
    host.set_floating_panels({HSV})
    widget = host.widget_for(RGB)
    host._asked.clear()
    host.set_floating_panels({HSV})
    assert host._asked == []
    assert host.widget_for(RGB) is widget


def test_floating_every_panel_leaves_an_empty_host(host):
    host.set_floating_panels({RGB, HSV, HSL})
    assert host.mounted_panels() == ()
    host.set_floating_panels(set())
    assert host.mounted_panels() == (RGB, HSV, HSL)

# ── 抓手：只排序，拖到窗口外取消 ──────────────────────────────────────────

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PyQt6.QtGui import QMouseEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from ui.panels.drag import PanelTitleBar  # noqa: E402
from ui.panels.floating import FloatingPanelWindow  # noqa: E402


def _press(widget, local, button=Qt.MouseButton.LeftButton):
    event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(local),
                        QPointF(widget.mapToGlobal(local)), button, button,
                        Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)
    return event


def _drag_outside(bar):
    _press(bar, QPoint(18, 8))
    outside = QPointF(-100, -100)
    bar.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, outside, outside,
                                  Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                                  Qt.KeyboardModifier.NoModifier))


def test_a_drop_nobody_accepted_does_not_float(qapp):
    bar = PanelTitleBar(RGB, "RGB")
    seen = []
    bar.float_requested.connect(seen.append)
    bar._finish_reorder_drag(Qt.DropAction.IgnoreAction)
    assert seen == []


def test_a_drop_the_host_took_does_not_float(qapp):
    bar = PanelTitleBar(RGB, "RGB")
    seen = []
    bar.float_requested.connect(seen.append)
    bar._finish_reorder_drag(Qt.DropAction.MoveAction)
    assert seen == []


def test_the_close_button_only_exists_where_it_makes_sense(qapp):
    assert PanelTitleBar(RGB, "RGB").close_rect().isEmpty()
    assert not PanelTitleBar(RGB, "RGB", closable=True).close_rect().isEmpty()


def test_clicking_the_close_button_asks_to_dock_back(qapp):
    bar = PanelTitleBar(RGB, "RGB", closable=True)
    bar.resize(120, PanelTitleBar.HEIGHT)
    seen = []
    bar.close_requested.connect(seen.append)
    _press(bar, bar.close_rect().center())
    assert seen == [RGB]


def test_pressing_beside_the_close_button_does_not_close(qapp):
    bar = PanelTitleBar(RGB, "RGB", closable=True)
    bar.resize(120, PanelTitleBar.HEIGHT)
    seen = []
    bar.close_requested.connect(seen.append)
    _press(bar, QPoint(4, 4))
    assert seen == []


# ── 浮窗 ─────────────────────────────────────────────────────────────────

@pytest.fixture
def floater(qapp):
    panel = QLabel("RGB 滑块")
    window = FloatingPanelWindow(RGB, "RGB")
    window.set_panel(panel)
    window.setGeometry(120, 60, 240, 90)
    return window, panel


def test_the_floating_window_carries_the_panel(floater):
    window, panel = floater
    assert window.panel() is panel
    assert panel.window() is window


def test_it_floats_above_and_frames_itself(floater):
    window, _ = floater
    flags = window.windowFlags()
    assert flags & Qt.WindowType.WindowStaysOnTopHint
    assert flags & Qt.WindowType.FramelessWindowHint
    assert flags & Qt.WindowType.Tool


def test_no_focus_mode_is_inherited_when_asked(qapp):
    window = FloatingPanelWindow(RGB, "RGB", no_focus=True)
    assert window.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert window.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


def test_closing_asks_to_dock_back(floater):
    window, _ = floater
    seen = []
    window.dock_requested.connect(seen.append)
    window.title_bar.close_requested.emit(RGB)
    assert seen == [RGB]


def test_handing_the_panel_back_leaves_the_window_empty(floater):
    window, panel = floater
    assert window.take_panel() is panel
    assert window.panel() is None
    assert window.take_panel() is None


def test_the_geometry_is_recordable(floater):
    window, _ = floater
    assert window.geometry_record() == (120, 60, 240, 90)


def test_a_hidden_panel_hides_its_window(floater):
    """模块切换把这组滑块藏起来时，不能留一个空浮窗挂在屏幕上。"""
    window, panel = floater
    panel.setVisible(False)
    assert window.isHidden() is True
    panel.setVisible(True)
    assert window.isHidden() is False

# ── 主窗口这边：浮出 / 收回 / 重启还原 ───────────────────────────────────

from PyQt6.QtCore import QRect  # noqa: E402
from PyQt6.QtWidgets import QWidget  # noqa: E402

from core import config as core_config  # noqa: E402
from ui.window.floating_mixin import MIN_FLOATING_SIZE, FloatingPanelsMixin  # noqa: E402
from ui.window.panels_mixin import PanelProviderMixin  # noqa: E402


class _Window(PanelProviderMixin, FloatingPanelsMixin, QWidget):
    """够用的主窗口替身：有 cfg、有面板控件、有一个宿主。"""

    def __init__(self, cfg=None):
        super().__init__()
        self.cfg = cfg if cfg is not None else {}
        self.stack = QWidget(self)
        self.lab_slider_column = QWidget(self)
        self.preview_box = QWidget(self)
        self.color_history = QWidget(self)
        from core import config as _config
        self.slider_containers = {group: QLabel(group, self)
                                  for group in _config.SLIDER_GROUPS}
        self.panel_host = PanelHost(self.panel_provider(), self)
        self.panel_host.set_tree(column(RGB, HSV, HSL))
        self.panel_host.float_requested.connect(self.float_panel)

    def refresh_slider_visibility_and_order(self, defer: bool = False):
        """真窗口那次全量重排的最小替身。

        float/dock 路径把"重挂整列"交给这个方法（真实实现里它还会重排、
        重算高度、落盘）；替身只要重挂，才能验出"浮出的面板从页签标题里
        被剪掉""收回来又挂回去"这些行为。
        """
        host = self.panel_host
        host.set_floating_panels(set(self.floating_windows()), remount=False)
        host.set_tree(host._tree)


def _lay_out(widget):
    """逐层激活布局：离屏时 setGeometry 只是 post 一个 resize 事件。"""
    for _ in range(3):
        layout = widget.layout()
        if layout is not None:
            layout.activate()
        for child in widget.findChildren(QWidget):
            inner = child.layout()
            if inner is not None:
                inner.activate()


@pytest.fixture
def window(qapp, monkeypatch):
    saved = []
    monkeypatch.setattr(core_config, "save_hotkey_config", saved.append)
    win = _Window()
    win._saves = saved
    yield win
    for panel_id in list(win.floating_windows()):
        win.dock_panel(panel_id)


def test_floating_takes_the_panel_out_of_the_host(window):
    assert window.float_panel(HSV) is True
    assert window.panel_host.mounted_panels() == (RGB, HSL)
    assert window.floating_windows()[HSV].panel() is window.panel_widget(HSV)


def test_floating_context_menu_keeps_window_actions_without_hiding_modules(window):
    from ui.panels import menu

    assert window.float_panel(HSV)
    actions = dict(window.panel_menu_for(HSV))
    assert menu.DOCK in actions
    assert menu.HIDE not in actions
    assert "reset" not in actions


def test_floating_opens_exactly_one_window(window):
    """浮出只该多一个窗口。

    踩过：面板被浮窗端走后，原来的停靠框仍然订阅着它的显隐，于是控件一
    显示，那个**已经没有父控件**的框就把自己也显示出来 —— 屏幕上凭空多出
    一两个空窗口。
    """
    window.panel_host.set_drag_enabled(True)
    # Keep the wrappers alive: Qt-owned windows can acquire a different Python
    # id between topLevelWidgets() calls without any new native window.
    before = {w for w in QApplication.topLevelWidgets() if not w.isHidden()}

    window.float_panel(HSV)

    fresh = [w for w in QApplication.topLevelWidgets()
             if not w.isHidden() and w not in before]
    assert [type(w).__name__ for w in fresh] == ["FloatingPanelWindow"]


def test_the_old_holder_lets_go_when_another_one_adopts(window):
    window.panel_host.set_drag_enabled(True)
    frame = window.panel_host.frame_for(HSV)
    window.float_panel(HSV)
    assert frame.panel() is None, "被端走之后就不该再声称自己端着它"


def test_the_panel_widget_is_not_rebuilt_on_the_way_out(window):
    widget = window.panel_widget(HSV)
    window.float_panel(HSV)
    assert window.floating_windows()[HSV].panel() is widget
    window.dock_panel(HSV)
    assert window.panel_widget(HSV) is widget


def test_docking_puts_it_back_where_it_lived(window):
    """收回来要回到原来的位置，不是排到队尾。"""
    window.float_panel(HSV)
    window.dock_panel(HSV)
    assert window.panel_host.mounted_panels() == (RGB, HSV, HSL)


def test_docking_back_really_puts_the_widget_on_screen(window):
    """回来的不能只是记录——控件得真的挂回去、真的看得见。

    抓手开着时，面板是被 PanelFrame 端着的；浮出会把控件从框里抽走，但框
    还记着它。收回来时若只按"还是同一个控件"短路，就会既不重新挂载也不显
    示：面板从此消失，用户再也调不出来。
    """
    window.panel_host.set_drag_enabled(True)
    widget = window.panel_widget(HSV)

    window.float_panel(HSV)
    window.dock_panel(HSV)

    assert window.panel_host.widget_for(HSV) is widget
    assert widget.parent() is not None, "控件没被挂回去"
    assert widget.isHidden() is False, "挂回去了但还是隐藏的"
    assert window.panel_host.frame_for(HSV).isHidden() is False


def test_the_grip_round_trip_survives_twice(window):
    """连着浮出/收回两轮也不能把面板弄丢。"""
    window.panel_host.set_drag_enabled(True)
    widget = window.panel_widget(HSV)
    for _ in range(2):
        window.float_panel(HSV)
        window.dock_panel(HSV)
    assert widget.parent() is not None
    assert widget.isHidden() is False


def test_floating_is_written_down(window):
    window.float_panel(HSV)
    window.floating_windows()[HSV].setGeometry(30, 40, 220, 100)
    window._save_floating_state()
    assert store.load_floating_from(window.cfg)[HSV].rect == (30, 40, 220, 100)
    window.dock_panel(HSV)
    assert store.load_floating_from(window.cfg) == {}


def test_restore_reopens_the_windows_where_they_were(qapp, monkeypatch):
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    cfg = {}
    store.save_floating_into(cfg, {HSV: store.FloatingState((55, 66, 210, 90))})
    win = _Window(cfg)
    win.restore_floating_panels()
    assert list(win.floating_windows()) == [HSV]
    assert win.floating_windows()[HSV].geometry_record() == (55, 66, 210, 90)
    assert win.panel_host.mounted_panels() == (RGB, HSL)
    win.dock_panel(HSV)


def test_restore_keeps_group_panels_parented_in_their_window(qapp, monkeypatch):
    """恢复多面板浮窗时，控件必须真的住进浮窗，不能被主宿主拆走。

    踩过（tools/diag_drag_crash.py 场景 B 实测复现）：恢复先让浮窗收养
    控件，之后 host.set_floating_panels 的重建才把仍记在主宿主 _mounted
    里的控件 setParent(None) 撕走 —— 三个容器全部变成 parentless 的"游魂"
    窗口，浮窗端着的却是空框；账目（_mounted / frame._panel）与真实控件
    树从此对不上，每次重启都进入损坏态，拖拽几何遍历开始踩崩溃的雷。
    """
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    tree = dock.Split(dock.VERTICAL, (dock.Leaf(RGB), dock.Leaf(HSV),
                                      dock.Leaf(HSL)), (), False)
    cfg = {}
    store.save_floating_into(cfg, {
        RGB: store.FloatingState((10, 20, 200, 320), tree=tree),
        HSV: store.FloatingState((10, 20, 200, 320), group_id=RGB),
        HSL: store.FloatingState((10, 20, 200, 320), group_id=RGB),
    })
    win = _Window(cfg)
    win.panel_host.set_drag_enabled(True)
    win.restore_floating_panels()

    windows = win.floating_windows()
    assert sorted(windows) == sorted((RGB, HSV, HSL))
    fl = windows[RGB]
    for pid in (RGB, HSV, HSL):
        widget = win.panel_widget(pid)
        assert widget.parent() is not None, "恢复后控件被拆成 parentless"
        assert fl.panel_host.widget_for(pid) is widget
        assert win.panel_host.widget_for(pid) is None
        node = widget
        in_floater = False
        while node is not None:
            if node is fl:
                in_floater = True
                break
            node = node.parentWidget()
        assert in_floater, "控件不在浮窗的控件树里"
        frame = fl.panel_host.frame_for(pid)
        assert frame is None or frame.panel() is widget, "空框声称端着控件"
    win.dock_panel(RGB)
    win.dock_panel(HSV)
    win.dock_panel(HSL)


def test_dragging_a_floating_window_over_the_host_shows_where_it_would_land(window):
    """拖回来的时候要看得见落点，否则只能盲猜它会去哪。"""
    window.panel_host.setGeometry(0, 0, 200, 300)
    window.panel_host.set_drag_enabled(True)
    window.float_panel(HSV)
    _lay_out(window.panel_host)
    # 从真实几何取点：宿主现在是内容定高的，写死坐标会落到它外面
    box = window.panel_host.frame_for(RGB) or window.panel_host.widget_for(RGB)
    inside = box.mapToGlobal(QPoint(box.width() // 2, 2))
    window.floating_windows()[HSV].moving_at.emit(HSV, inside)
    assert window.panel_host.drop_hint_rect() is not None
    window.floating_windows()[HSV].moving_at.emit(HSV, QPoint(5000, 5000))
    assert window.panel_host.drop_hint_rect() is None


def test_dropping_it_on_a_neighbour_docks_it_there(window):
    """落在谁头上就插到谁前面 —— 和窗口内拖拽是同一套规则。"""
    window.panel_host.setGeometry(0, 0, 200, 300)
    window.float_panel(HSL)
    _lay_out(window.panel_host)
    rgb_box = window.panel_host.widget_for(RGB)
    on_rgb = rgb_box.mapToGlobal(QPoint(rgb_box.width() // 2, 1))
    window.floating_windows()[HSL].dropped_at.emit(HSL, on_rgb)
    assert HSL not in window.floating_windows()
    assert window.panel_host.tree().panels()[0] == HSL
    assert window.panel_widget(HSL).parent() is not None


def test_dropping_the_window_back_over_the_host_docks_it(window):
    window.panel_host.setGeometry(0, 0, 200, 300)
    window.float_panel(HSV)
    inside = window.panel_host.mapToGlobal(QRect(0, 0, 200, 300).center())
    window.floating_windows()[HSV].dropped_at.emit(HSV, inside)
    assert HSV not in window.floating_windows()
    assert window.panel_host.mounted_panels() == (RGB, HSV, HSL)


def test_dropping_it_somewhere_else_just_records_the_place(window):
    window.panel_host.setGeometry(0, 0, 200, 300)
    window.float_panel(HSV)
    window.floating_windows()[HSV].setGeometry(900, 900, 200, 80)
    window.floating_windows()[HSV].dropped_at.emit(HSV, QPoint(4000, 4000))
    assert HSV in window.floating_windows()
    assert store.load_floating_from(window.cfg)[HSV].rect == (900, 900, 200, 80)


def test_floating_the_same_panel_twice_changes_nothing(window):
    window.float_panel(HSV)
    first = window.floating_windows()[HSV]
    assert window.float_panel(HSV) is False
    assert window.floating_windows()[HSV] is first


def test_refusing_what_cannot_float(window):
    assert window.float_panel("no-such-panel") is False
    assert window.dock_panel(HSV) is False, "本来就没浮出，收什么"


def test_the_no_focus_setting_reaches_the_floating_window(window):
    window.cfg["noFocusMode"] = True
    window.float_panel(HSV)
    flags = window.floating_windows()[HSV].windowFlags()
    assert flags & Qt.WindowType.WindowDoesNotAcceptFocus


def test_toggling_no_focus_reaches_windows_that_are_already_out(window):
    window.float_panel(HSV)
    window.cfg["noFocusMode"] = True
    window.refresh_floating_focus()
    assert (window.floating_windows()[HSV].windowFlags()
            & Qt.WindowType.WindowDoesNotAcceptFocus)


def test_double_clicking_a_grip_never_floats_it(window):
    window.panel_host.set_drag_enabled(True)
    bar = window.panel_host.frame_for(HSV).title_bar
    QTest.mouseDClick(bar, Qt.MouseButton.LeftButton, pos=QPoint(18, 8))
    assert not window.floating_windows()
    assert window.panel_host.widget_for(HSV) is window.panel_widget(HSV)


def test_double_clicking_a_floating_title_docks_it(window):
    window.float_panel(HSV)
    bar = window.floating_windows()[HSV].title_bar
    QTest.mouseDClick(bar, Qt.MouseButton.LeftButton, pos=bar.title_rect().center())
    assert HSV not in window.floating_windows()
    assert window.panel_widget(HSV).parent() is not None


@pytest.mark.parametrize("kind", ["docked", "group", "wheel", "lab"])
def test_dragging_grips_outside_cancels_without_preview_or_handoff(window, kind, monkeypatch):
    from unittest.mock import Mock

    from PyQt6.QtGui import QDrag

    from ui.panels import transitions
    from ui.panels.drag import PANEL_MIME, is_panel_drag_active
    from ui.wheel_grip import WheelGripBar

    window.panel_host.set_drag_enabled(True)
    if kind == "group":
        window.float_panel(RGB)
        win = window.floating_windows()[RGB]
        win.set_drag_enabled(True)
        window.floating_windows()[HSV] = win
        window.panel_host.set_floating_panels({RGB, HSV})
        win.add_panel(HSV, window.panel_widget(HSV))
        bar = win.panel_host.frame_for(HSV).title_bar
    elif kind in ("wheel", "lab"):
        pid = registry.LAB_FLOAT_ID if kind == "lab" else registry.wheel_panel_id("hsv")
        bar = WheelGripBar(pid, kind, window)
    else:
        bar = window.panel_host.frame_for(HSV).title_bar
    before = window.floating_windows().copy()
    signals = []
    bar.float_requested.connect(signals.append)
    bar.toggled.connect(signals.append)
    preview = Mock()
    monkeypatch.setattr(transitions, "start_drag_tear_preview", preview)
    drags = []

    def cancel(drag, action):
        drags.append((bytes(drag.mimeData().data(PANEL_MIME)), action, is_panel_drag_active()))
        return Qt.DropAction.IgnoreAction

    monkeypatch.setattr(QDrag, "exec", cancel)
    QTest.mouseDClick(bar, Qt.MouseButton.LeftButton, pos=QPoint(18, 8))
    _drag_outside(bar)
    pump_events()
    assert drags == [(bar.panel_id.encode(), Qt.DropAction.MoveAction, True)]
    assert not is_panel_drag_active()
    preview.assert_not_called()
    assert not transitions.has_pending_drag_handoff(bar.panel_id)
    assert not signals and window.floating_windows() == before
    if kind == "group":
        assert win.panel_ids == (RGB, HSV)

# ── 浮窗要能调大小 ───────────────────────────────────────────────────────

from ui.panels.floating import (  # noqa: E402
    BORDER,
    resize_edge_at,
)


@pytest.mark.parametrize("point,expected", [
    ((2, 40), "left"),
    ((198, 40), "right"),
    ((100, 1), "top"),
    ((100, 99), "bottom"),
    ((1, 1), "topleft"),
    ((199, 1), "topright"),
    ((1, 99), "bottomleft"),
    ((199, 99), "bottomright"),
    ((100, 50), ""),
])
def test_the_border_says_which_way_it_resizes(point, expected):
    assert resize_edge_at(200, 100, *point) == expected


def test_a_point_outside_the_window_is_not_a_resize():
    assert resize_edge_at(200, 100, -3, 50) == ""
    assert resize_edge_at(200, 100, 250, 50) == ""


def test_dragging_the_right_border_widens_the_window(floater):
    window, _ = floater
    window.begin_resize("right", QPoint(360, 105))
    window.resize_to(QPoint(420, 105))
    assert window.geometry_record() == (120, 60, 300, 90)


def test_dragging_the_top_border_moves_the_top_edge_only(floater):
    window, _ = floater
    window.begin_resize("top", QPoint(240, 60))
    window.resize_to(QPoint(240, 40))
    assert window.geometry_record() == (120, 40, 240, 110)


def test_a_window_cannot_be_dragged_smaller_than_it_is_usable(floater):
    window, _ = floater
    window.begin_resize("bottomright", QPoint(360, 150))
    window.resize_to(QPoint(0, 0))
    _, _, width, height = window.geometry_record()
    assert (width, height) >= MIN_FLOATING_SIZE


def test_finishing_a_resize_is_worth_writing_down(floater):
    window, _ = floater
    seen = []
    window.geometry_changed.connect(seen.append)
    window.begin_resize("right", QPoint(360, 105))
    window.resize_to(QPoint(420, 105))
    window.end_resize()
    assert seen == [RGB]


# ── 置顶开关 ─────────────────────────────────────────────────────────────

def test_a_floating_window_starts_on_top(floater):
    window, _ = floater
    assert window.always_on_top() is True


def test_the_pin_button_toggles_the_layer(floater):
    window, _ = floater
    window.title_bar.pin_toggled.emit(RGB, False)
    assert window.always_on_top() is False
    assert not (window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
    window.title_bar.pin_toggled.emit(RGB, True)
    assert window.always_on_top() is True
    assert window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint


def test_the_pin_button_sits_beside_the_close_button(qapp):
    bar = PanelTitleBar(RGB, "RGB", closable=True, pinnable=True)
    bar.resize(140, bar.height())
    assert not bar.pin_rect().isEmpty()
    assert not bar.pin_rect().intersects(bar.close_rect())


def test_clicking_the_pin_flips_it(qapp):
    bar = PanelTitleBar(RGB, "RGB", closable=True, pinnable=True)
    bar.resize(140, bar.height())
    seen = []
    bar.pin_toggled.connect(lambda pid, on: seen.append(on))
    _press(bar, bar.pin_rect().center())
    _press(bar, bar.pin_rect().center())
    assert seen == [False, True]


# ── 层级/几何都要活过重启 ────────────────────────────────────────────────

def test_the_pin_state_is_remembered(window):
    window.float_panel(HSV)
    window.floating_windows()[HSV].set_always_on_top(False)
    window._save_floating_state()
    assert store.load_floating_from(window.cfg)[HSV].on_top is False


def test_restoring_brings_back_the_pin_state(qapp, monkeypatch):
    """还原时"取消置顶"这一下不能反过来把存档覆盖掉。

    踩过：set_always_on_top 会发 geometry_changed，而它在窗口摆好之前就被
    接上了保存 —— 于是半成品的几何写回存档，重启后窗口缩成最小尺寸。
    """
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    cfg = {}
    store.save_floating_into(cfg, {HSV: store.FloatingState((10, 10, 260, 140), False)})
    win = _Window(cfg)
    win.restore_floating_panels()
    assert win.floating_windows()[HSV].always_on_top() is False
    assert win.floating_windows()[HSV].geometry_record() == (10, 10, 260, 140)
    assert store.load_floating_from(win.cfg)[HSV].rect == (10, 10, 260, 140)
    win.dock_panel(HSV)


def test_floating_panel_pruned_from_tab_titles(window):
    """浮出的面板不应残留在宿主标签页的标题里，收回后又能正常还原。"""
    tree = dock.Tabs(pages=((RGB, HSV), (HSL,)))
    window.panel_host.set_drag_enabled(True)
    window.panel_host.set_tree(tree)

    # 初始状态：Tab 0 为 RGB/HSV, Tab 1 为 HSL
    assert window.panel_host._tabs[0][0].tabText(0) == "RGB/HSV"
    assert window.panel_host._tabs[0][0].tabText(1) == "HSL"

    # 浮出 HSV
    window.float_panel(HSV)
    assert HSV in window.floating_windows()
    # 宿主标签页重新挂载后，Tab 0 应当只显示 RGB，不应显示 RGB/HSV
    assert window.panel_host._tabs[0][0].tabText(0) == "RGB"
    assert window.panel_host._tabs[0][0].tabText(1) == "HSL"

    # 收回 HSV
    window.dock_panel(HSV)
    assert HSV not in window.floating_windows()
    assert window.panel_host._tabs[0][0].tabText(0) == "RGB/HSV"


def test_empty_frame_cannot_be_dragged_or_clicked(window):
    """被抽走组件的空 Frame 自动隐藏，且禁止点击、双击与拖拽。"""
    from ui.panels.drag import PanelFrame
    frame = PanelFrame(RGB, "RGB", window)
    label = QLabel("RGB", frame)
    frame.set_panel(label)
    frame.show()
    assert frame.isHidden() is False

    # 抽走组件
    taken = frame.take_panel()
    assert taken is label
    assert frame.panel() is None
    assert frame.isHidden() is True, "抽走组件后 frame 应当自动隐藏"

    # 测试点击
    toggled = []
    frame.title_bar.toggled.connect(lambda pid: toggled.append(pid))
    floated = []
    frame.title_bar.float_requested.connect(lambda pid: floated.append(pid))

    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtCore import QPointF
    ev = QMouseEvent(QMouseEvent.Type.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
                     Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    frame.title_bar.mousePressEvent(ev)
    assert frame.title_bar._press is None, "空 frame 标题栏不应记录按下状态"

    # 测试双击
    dbev = QMouseEvent(QMouseEvent.Type.MouseButtonDblClick, QPointF(5, 5), QPointF(5, 5),
                       Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    frame.title_bar.mouseDoubleClickEvent(dbev)
    assert not toggled, "空 frame 双击不应触发 toggled 信号"

    # 测试 finish drag
    frame.title_bar._finish_reorder_drag(Qt.DropAction.IgnoreAction)
    assert not floated, "空 frame 结束拖拽不应触发 float_requested 信号"


def test_floating_all_panels_in_tab_page_cleanly(window):
    """当某一标签页下的所有面板全部浮出时，宿主干净切退，不留幽灵空白页，也不崩溃。"""
    tree = dock.Tabs(pages=((RGB, HSV), (HSL,)))
    window.panel_host.set_drag_enabled(True)
    window.panel_host.set_tree(tree)

    window.float_panel(RGB)
    window.float_panel(HSV)
    assert RGB in window.floating_windows()
    assert HSV in window.floating_windows()

    # 第一页全部浮出后，宿主中应该只剩单页 HSL，退化为单页控件并不崩溃
    assert window.panel_host.mounted_panels() == (HSL,)

    # 收回后全量恢复
    window.dock_panel(RGB)
    window.dock_panel(HSV)
    assert window.panel_host.mounted_panels() == (RGB, HSV, HSL)


def test_drop_target_can_retire_the_grip_during_drag(qapp, monkeypatch):
    """落点在拖拽结束前拆掉原抓手，源端不能再访问它或排队创建浮窗。"""
    from PyQt6 import sip
    from PyQt6.QtGui import QDrag

    from ui.panels.drag import PanelFrame, is_panel_drag_active

    frame = PanelFrame(RGB, "RGB")
    frame.set_panel(QLabel("RGB"))
    frame.show()

    def accept(drag, action):
        sip.delete(frame)
        return Qt.DropAction.MoveAction

    monkeypatch.setattr(QDrag, "exec", accept)
    _drag_outside(frame.title_bar)
    pump_events()
    assert sip.isdeleted(frame) and not is_panel_drag_active()


# ── 本轮修掉的四个缺陷（每个都对应探针里的一条失败） ─────────────────────

def pump_events(times=4):
    from PyQt6.QtWidgets import QApplication
    for _ in range(times):
        QApplication.processEvents()


def test_a_panel_torn_out_of_a_group_leaves_the_group_visible(qapp, monkeypatch):
    """从多面板浮窗里拖出一块，剩下的那块必须还看得见。

    踩过（tools/probe_panel_matrix.py 场景 E）：浮窗的显隐镜像读的是
    ``_panels`` 字典，而拖出路径是"先把控件抽出来、延时再清账"，于是那一
    瞬间字典看起来空了，窗口把自己 setVisible(False) —— 用户看到的是一
    整个浮窗凭空消失，剩下的面板再也找不回来。
    """
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    win = _Window()
    win.panel_host.set_drag_enabled(True)
    win.float_panel(RGB)
    win.float_panel(HSV, position=QPoint(400, 300))
    pump_events()
    target = win.floating_windows()[RGB]
    # 把 HSV 合进 RGB 的窗口，形成一个两面板浮窗
    target.add_panel(HSV, win.panel_widget(HSV), target_panel_id=RGB,
                     zone="bottom")
    win.floating_windows()[HSV] = target
    pump_events()
    assert len(target.panel_ids) == 2

    # 直接请求分离，验证保留的底层接口；抓手本身不再发出这个请求。
    target.panel_host.float_requested.emit(HSV)
    pump_events()

    assert win.floating_windows()[HSV] is not target
    assert target.panel_ids == (RGB,)
    assert not target.isHidden(), "剩下的面板还在里面，窗口却藏了"
    win.dock_panel(RGB)
    win.dock_panel(HSV)


def test_a_torn_out_panel_keeps_its_width(qapp, monkeypatch):
    """刚被拖进浮窗的面板立刻再拖出来，宽度不能被 Qt 的默认 100px 决定。

    踩过：面板刚 mount 进另一个窗口、布局还没跑，size() 报的是 Qt 默认
    100x30；浮出时照抄这个宽度，用户拿到的是一条 100px 宽的窄条。
    """
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    win = _Window()
    win.panel_host.set_drag_enabled(True)
    win.panel_host.setGeometry(0, 0, 360, 300)
    win.float_panel(RGB)
    pump_events()
    target = win.floating_windows()[RGB]
    target.setGeometry(0, 0, 360, 200)
    target.add_panel(HSV, win.panel_widget(HSV), target_panel_id=RGB,
                     zone="bottom")
    win.floating_windows()[HSV] = target
    pump_events()

    target.panel_host.float_requested.emit(HSV)
    pump_events()

    widget = win.panel_widget(HSV)
    assert widget.width() > 200, f"宽度被压成 {widget.width()}"
    win.dock_panel(RGB)
    win.dock_panel(HSV)


def test_floating_a_squashed_column_panel_does_not_squash_the_window(
        qapp, monkeypatch):
    """逐块浮出时，最后几块不能因为列被压扁而变成几像素高。

    踩过：set_floating_panels 会整列重挂，重挂之后控件报的高度是压缩态；
    浮出窗口照它定高，于是"全部浮出"得到一串 7~22px 高的窗口。
    """
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    win = _Window()
    win.panel_host.set_drag_enabled(True)
    win.panel_host.setGeometry(0, 0, 360, 120)  # 故意挤：列装不下三块
    pump_events()
    for pid in (RGB, HSV, HSL):
        win.float_panel(pid)
        pump_events()
    for pid in (RGB, HSV, HSL):
        widget = win.panel_widget(pid)
        assert widget.height() >= 12, f"{pid} 被压成 {widget.height()}px"
        assert win.floating_windows()[pid].height() >= 24
        win.dock_panel(pid)


def test_the_host_can_unmount_a_floating_panel_without_remounting(host):
    """set_floating_panels(remount=False) 也要把面板从挂载账目里摘干净。

    否则下一次重挂的 _detach_mounted 会对一个已经住进浮窗的控件再调
    setParent(None)，把它从浮窗里撕出来 —— 浮窗于是空着，控件变成游魂。
    """
    widget = host.widget_for(RGB)
    host.set_floating_panels({RGB}, remount=False)
    assert RGB not in host.mounted_panels()
    assert host.widget_for(RGB) is None
    assert widget.parent() is None or widget.parent() is not host


def test_a_batch_of_refreshes_is_coalesced(qapp):
    """一次手势里连着要求重排，只该真的重排一次。

    踩过：整窗丢回主窗时每收一块就全量重排一次，一次拖放重挂了 8 次列、
    写了 6 次配置 —— 这就是"卡卡的"。
    """
    from PyQt6.QtWidgets import QWidget
    from ui.window.picker_actions import PickerActionsMixin

    class _Owner(PickerActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.calls = 0
            self.sliders_layout = QWidget(self).layout()
            self.cfg = {}

        def _run_panel_refresh(self):
            self.calls += 1

    owner = _Owner()
    owner.refresh_slider_visibility_and_order(defer=True)
    owner.refresh_slider_visibility_and_order(defer=True)
    owner.refresh_slider_visibility_and_order(defer=True)
    assert owner.calls == 0, "延后请求不该立刻执行"
    pump_events()
    assert owner.calls == 1, f"实际重排了 {owner.calls} 次"


def test_the_drag_carries_a_cursor_pixmap(qapp):
    """起拖时要给 QDrag 一张拖拽图与热点。

    没有 pixmap 时 Qt 用默认拖拽图并把热点钉在它自己的左上角，鼠标一
    起拖就像跳开了 —— 用户说的"拖出来卡卡的、不跟手"。
    """
    from PyQt6.QtCore import QPoint
    from PyQt6.QtGui import QDrag
    from ui.panels.drag import PanelTitleBar

    bar = PanelTitleBar(RGB, "RGB")
    bar.resize(200, PanelTitleBar.HEIGHT)
    bar.show()
    drag = QDrag(bar)
    bar._dress_drag(drag, QPoint(60, 4))
    pixmap = drag.pixmap()
    assert not pixmap.isNull(), "没有拖拽图"
    assert pixmap.width() > 0 and pixmap.height() > 0
    hotspot = drag.hotSpot()
    assert 0 <= hotspot.x() < pixmap.width()
    assert 0 <= hotspot.y() < pixmap.height()


def test_a_floating_group_is_never_also_mounted_in_the_column(
        qapp, monkeypatch):
    """每块面板只有一个家：浮窗端着的，主窗账目里就不能还挂着。

    用户截图报告的重复（浮窗标题写着 历史颜色/OKLab/HSV，主窗底下还留着
    历史颜色的抓手）就是这条不变式被破坏的样子。这里盯的是账目 + 控件树
    的一致性，任何一条浮出/收回路径都不许留下"两边都有"的面板。
    """
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    win = _Window()
    win.panel_host.set_drag_enabled(True)
    win.panel_host.set_tree(column(RGB, HSV, HSL))
    pump_events()

    def assert_single_home(label):
        host = win.panel_host
        for pid, floater in win.floating_windows().items():
            assert pid not in host.mounted_panels(), (
                f"{label}: {pid} 既在浮窗又挂在主窗")
            frame = host.frame_for(pid)
            assert frame is None or frame.panel() is None, (
                f"{label}: {pid} 的旧抓手还端着它")
            widget = win.panel_widget(pid)
            node, inside = widget, False
            while node is not None:
                if node is floater:
                    inside = True
                    break
                node = node.parentWidget()
            assert inside, f"{label}: {pid} 不在浮窗里"
        for pid in host.mounted_panels():
            if pid in win.floating_windows():
                continue
            assert host.widget_for(pid) is not None, f"{label}: {pid} 挂空了"

    win.float_panel(RGB)
    pump_events()
    assert_single_home("浮出后")
    win.float_panel(HSV)
    pump_events()
    assert_single_home("两块都浮出后")
    win.dock_panel(RGB)
    pump_events()
    assert_single_home("收回一块后")
    win.dock_panel(HSV)
    pump_events()
    assert_single_home("全收回后")
    assert set(win.panel_host.mounted_panels()) == {RGB, HSV, HSL}


def test_an_empty_column_asks_for_no_height(qapp):
    """所有面板都浮出/关掉后，宿主不能再向窗口要高度。

    踩过（用户报告：最后一块拖出去后主窗留一条空白占位）：QWidget 默认的
    sizeHint 会把隐藏的子控件也算进去，于是空列仍报出整列高度，窗口的
    内容高度策略就照着它把窗口撑高 —— 屏幕上留下一条谁也没有的空白带。
    """
    host = PanelHost(lambda pid: None)
    host.set_drag_enabled(True)
    assert host.sizeHint().height() == 0, "空列不该有高度"
    assert host.minimumSizeHint().height() == 0


def test_the_column_collapses_when_only_hidden_groups_are_left(
        qapp, monkeypatch):
    """把看得见的面板都拖出去后，主窗不能还剩一条空灰带（用户截图报告）。

    踩过：面板只是"被关掉"（showSlidersX=False）时仍然挂在宿主里，而
    column_hint 会把它们的高度算进去 —— 于是所有可见组都浮出后，列还给
    那几个隐藏组留着 92~104px 的空白，看起来就是取色区下面一条空灰带。
    现在高度只算"用户看得见的"面板，列空了就整列让位。
    """
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    win = _Window()
    win.panel_host.set_drag_enabled(True)
    win.panel_host.set_tree(column(RGB, HSV, HSL))
    pump_events()
    # HSV/HSL are switched off (showSlidersX=False); only RGB is on screen.
    win.panel_widget(HSV).setVisible(False)
    win.panel_widget(HSL).setVisible(False)
    pump_events()
    assert win.panel_host.visible_panels() == (RGB,)
    assert win.panel_host.column_hint() > 0

    win.float_panel(RGB)
    pump_events()
    assert win.panel_host.mounted_panels() == (HSV, HSL)
    # The refresh re-shows every mounted panel, so re-apply the setting the
    # way refresh_slider_visibility_and_order does in the real window.
    win.panel_widget(HSV).setVisible(False)
    win.panel_widget(HSL).setVisible(False)
    pump_events()
    assert win.panel_host.visible_panels() == (), "隐藏组不该算作可见"
    assert win.panel_host.column_hint() == 0, "只剩被关掉的组，列还占着高度"
    win.dock_panel(RGB)
    pump_events()


def test_a_grip_with_hidden_content_collapses(qapp):
    """抓手条不能在自己下面没有内容时还占一行（空槽位的来源）。"""
    from ui.panels.drag import PanelFrame

    frame = PanelFrame(RGB, "RGB")
    inner = QLabel("RGB", frame)
    frame.set_panel(inner)
    frame.show()
    pump_events()
    inner.setVisible(False)
    pump_events()
    frame.follow_content_visibility()
    assert frame.isHidden(), "内容藏了，抓手还留着"
    inner.setVisible(True)
    pump_events()
    frame.follow_content_visibility()
    assert not frame.isHidden(), "内容回来了，抓手没跟着回来"
    """起拖时要给 QDrag 一张拖拽图与热点。

    没有 pixmap 时 Qt 用默认拖拽图并把热点钉在它自己的左上角，鼠标一
    起拖就像跳开了 —— 用户说的"拖出来卡卡的、不跟手"。
    """
    from PyQt6.QtCore import QPoint
    from PyQt6.QtGui import QDrag
    from ui.panels.drag import PanelTitleBar

    bar = PanelTitleBar(RGB, "RGB")
    bar.resize(200, PanelTitleBar.HEIGHT)
    bar.show()
    drag = QDrag(bar)
    bar._dress_drag(drag, QPoint(60, 4))
    pixmap = drag.pixmap()
    assert not pixmap.isNull(), "没有拖拽图"
    assert pixmap.width() > 0 and pixmap.height() > 0
    hotspot = drag.hotSpot()
    assert 0 <= hotspot.x() < pixmap.width()
    assert 0 <= hotspot.y() < pixmap.height()


def test_a_hand_sized_window_keeps_its_size_across_a_restart(
        qapp, monkeypatch):
    """用户手动拉大过的浮窗，重启后不能被"贴合内容"缩回去。

    踩过（tools/preview_panel_drag.py 实测）：拉高 40px 后重启，窗口回到
    内容高度（178 → 154）—— 用户的手动尺寸只活在本次会话里。现在"手动
    拉过"会随记录一起落盘，内容pass 只许把它撑大。
    """
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    cfg = {}
    store.save_floating_into(cfg, {
        HSV: store.FloatingState((30, 40, 220, 300), user_resized=True)})
    win = _Window(cfg)
    win.restore_floating_panels()
    pump_events()
    window = win.floating_windows()[HSV]
    assert window.geometry_record() == (30, 40, 220, 300)
    assert window._user_resized is True
    win.dock_panel(HSV)


def test_a_hand_sized_flag_round_trips_through_the_config():
    cfg = {}
    store.save_floating_into(cfg, {
        RGB: store.FloatingState((1, 2, 300, 200), user_resized=True),
        HSV: store.FloatingState((3, 4, 310, 210))})
    loaded = store.load_floating_from(cfg)
    assert loaded[RGB].user_resized is True
    assert loaded[HSV].user_resized is False


def test_restore_ignores_the_transient_height_of_an_unmounted_slider(qapp, monkeypatch):
    monkeypatch.setattr(core_config, "save_hotkey_config", lambda cfg: None)
    rect = (30, 40, 348, 160)
    cfg = {}
    store.save_floating_into(cfg, {HSV: store.FloatingState(rect, user_resized=True)})
    win = _Window(cfg)
    widget = win.panel_widget(HSV)
    # A detached local slider can still have the default top-level height.
    win.panel_host.set_floating_panels({HSV})
    widget.resize(640, 480)
    try:
        win.restore_floating_panels()
        pump_events()
        floating = win.floating_windows()[HSV]
        assert floating.panel() is widget
        assert floating.geometry_record() == rect
        assert floating.minimumHeight() <= rect[3]
    finally:
        win.dock_panel(HSV)
        win.deleteLater()
