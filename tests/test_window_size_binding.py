"""窗口尺寸联动：宽度变了要重算高度，色块模块要黏在色轮上。

两个回归点：
* 缩窄窗口后，最小高度还停在旧宽度算出来的值 —— 窗口拖不短，色轮下方
  留一条高空白带（取色区是方的，高度本该跟着宽度走）。
* 前景/背景模块锚在取色区底边上，窗口一拉高就跟着窗口底往下跑，和色轮
  脱开 —— 它的大小已经绑定色轮，位置也应该绑定。
"""

import pytest
from unittest.mock import MagicMock

from PyQt6.QtWidgets import QVBoxLayout, QWidget

from ui.color_preview_box import ColorPreviewBox
from ui.window.layout import LayoutMixin

from .test_ringless_preview_support import qapp  # noqa: F401


# ── 高度跟着宽度走 ────────────────────────────────────────────────────

def test_required_height_shrinks_with_the_window_width():
    """取色区是方的：窗口越窄，需要的内容高度越小。"""
    def required(width):
        visualizer = LayoutMixin._required_visualizer_height(width, 3, 3, 100)
        return LayoutMixin._required_content_height(36, visualizer, 314, 0, 3, 4)

    assert required(500) > required(400) > required(300)


class _TimerHost(LayoutMixin, QWidget):
    def __init__(self):
        super().__init__()
        self.calls = 0

    def _run_deferred_content_height(self):
        self.calls += 1


def test_width_change_arms_a_debounced_settle(qapp):
    """宽度变化后要安排一次（去抖的）落定：内容高度 + 全精度重绘。"""
    host = _TimerHost()
    host._schedule_width_driven_height()
    timer = host._settle_timer
    assert timer.isSingleShot()
    assert timer.isActive()
    assert timer.interval() > 0
    assert host._settle_needs_height is True


def test_scheduling_twice_reuses_one_timer(qapp):
    """连续拖动只保留一个待触发的落定，不堆积。"""
    host = _TimerHost()
    host._schedule_width_driven_height()
    first = host._settle_timer
    host._schedule_width_driven_height()
    assert host._settle_timer is first


def test_settle_without_width_change_skips_the_height_pass(qapp):
    """只拖高度时不许回弹 —— 高度策略只在宽度变了之后才跑。"""
    host = _TimerHost()
    host._schedule_settle()
    host._run_settle()
    assert host.calls == 0


def test_settle_runs_the_height_pass_once(qapp):
    host = _TimerHost()
    host._schedule_settle(width_changed=True)
    host._run_settle()
    assert host.calls == 1
    host._run_settle()          # 已经用掉了，不该再跑
    assert host.calls == 1


def test_settle_defers_while_the_frame_is_being_dragged(qapp):
    """拖动过程中落定要顺延，不能把窗口从光标下抽走。"""
    host = _TimerHost()
    host.resizing = True
    host._schedule_settle(width_changed=True)
    host._run_settle()
    assert host.calls == 0
    assert host._settle_timer.isActive()
    host.resizing = False
    host._run_settle()
    assert host.calls == 1


class _DpiHost(LayoutMixin, QWidget):
    def __init__(self, current_dpr=1.5):
        super().__init__()
        self.calls = 0
        self._last_dpr = 1.0
        self.resizing = False
        self._dpi_settle_suppress = False
        self._mock_dpr = current_dpr
        self.resized_to = None
        self.resize(320, 700)

    def screen(self):
        mock_screen = MagicMock()
        mock_screen.devicePixelRatio.return_value = self._mock_dpr
        return mock_screen

    def resize(self, *args):
        if len(args) == 1:
            self.resized_to = (args[0].width(), args[0].height())
            super().resize(args[0])
        else:
            self.resized_to = (args[0], args[1])
            super().resize(args[0], args[1])

    def update_geometries(self):
        pass

    def _run_deferred_content_height(self):
        self.calls += 1


def test_dpi_change_restores_logical_size_and_suppresses_height_settle(qapp):
    """跨屏 DPI 变化时保持逻辑像素尺寸，不许触发内容高度收缩。"""
    from PyQt6.QtCore import QSize
    from PyQt6.QtGui import QResizeEvent

    host = _DpiHost(current_dpr=1.5)
    host._dpi_transition = True
    event = QResizeEvent(QSize(320, 700), QSize(320, 700))
    host.resizeEvent(event)

    assert host._last_dpr == 1.5
    assert getattr(host, "_settle_needs_height", False) is False
    host._run_settle()
    assert host.calls == 0  # 没有触发高度重置


def test_cross_screen_resize_burst_waits_for_move_end(qapp):
    from PyQt6.QtCore import QSize
    from PyQt6.QtGui import QResizeEvent

    host = _DpiHost()
    host._user_logical_width = 320
    host._manual_height_override = True
    host._user_manual_height = 700
    host._in_native_move = True
    # During a move Qt may report the old physical size at the new scale.
    for dpr, width in [(1.5, 267), (1.25, 384)] * 3:
        host._mock_dpr = dpr
        old = host.size()
        QWidget.resize(host, width, 840)
        host.resized_to = None
        host.resizeEvent(QResizeEvent(QSize(width, 840), old))
        assert host.resized_to is None
    host._run_settle()
    assert host.resized_to is None
    host._in_native_move = False
    host._run_settle()
    assert host.resized_to == (320, 700)
    host.resized_to = None
    host._run_settle()
    assert host.resized_to is None
    assert host.calls == 0


def test_startup_height_waits_for_native_move_exit(qapp):
    host = _DpiHost()
    host.isVisible = lambda: True
    host._in_native_move = True
    host._adjust_content_height()
    host._run_settle()
    assert host.calls == 0
    host._in_native_move = False
    host._run_settle()
    assert host.calls == 1


def _cleanup_window(w, qapp):
    from core import global_hotkeys

    global_hotkeys.unbind_all()
    if hasattr(w, "foreground_timer"):
        w.foreground_timer.stop()
    if hasattr(w, "grayscale_overlay"):
        w.grayscale_overlay.set_active(False)
        close_fn = getattr(w.grayscale_overlay, "close", None)
        if callable(close_fn):
            close_fn()
    if hasattr(w, "region_grayscale_overlay"):
        w.region_grayscale_overlay.set_active(False)
        close_fn = getattr(w.region_grayscale_overlay, "close", None)
        if callable(close_fn):
            close_fn()
    if hasattr(w, "tray_icon"):
        w.tray_icon.hide()
    w.sync_thread.stop()
    w.sync_thread.wait(500)
    w.close()
    w.deleteLater()
    qapp.processEvents()


def test_native_event_adapts_dpi_changed_rect(qapp):
    """Windows WM_DPICHANGED 消息到达时，根据用户设定的逻辑尺寸计算物理尺寸并改写建议矩形。"""
    import sys
    if sys.platform != "win32":
        return
    import ctypes
    import ctypes.wintypes
    from ui.main_window import MainWindow

    w = MainWindow()
    try:
        w.sync_thread.sync_enabled = False
        w._user_logical_width = 320
        w._user_manual_height = 700
        w._manual_height_override = True

        rect = ctypes.wintypes.RECT(100, 100, 100 + 480, 100 + 1050)
        wparam = (120 << 16) | 120  # 120 DPI = 1.25x DPR
        msg = ctypes.wintypes.MSG()
        msg.message = 0x0231  # WM_ENTERSIZEMOVE
        w.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))
        assert w._in_native_move
        msg.message = 0x02E0
        msg.wParam = wparam
        msg.lParam = ctypes.addressof(rect)

        handled, result = w.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))
        assert handled is False  # 允许 Qt 继续处理更新后的 suggested rect
        assert w._dpi_transition is True
        # 物理尺寸应被重写为 320 * 1.25 = 400, 700 * 1.25 = 875
        assert rect.right - rect.left == 400
        assert rect.bottom - rect.top == 875
        # A matching logical size produces no Qt resize event at all.
        assert w._settle_timer.isActive()
        w._settle_timer.stop()
        w._run_settle()
        assert w._dpi_transition
        msg.message = 0x0232  # WM_EXITSIZEMOVE
        w.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))
        assert not w._in_native_move
        assert w._settle_timer.isActive()
        w._run_settle()
        assert not w._dpi_transition
    finally:
        _cleanup_window(w, qapp)



# ── 模块锚定在色轮圆上 ─────────────────────────────────────────────────

def _preview(mode):
    box = ColorPreviewBox()
    box.position_mode = mode
    box.resize_and_position(304, 30, 700, 250, "fg")
    return box


def test_bottom_anchor_rides_the_circle_bottom(qapp):
    """左下角：盒底贴着色轮圆的下沿，而不是取色区底边。"""
    box = _preview("bottom-left")
    circle = (200.0, 220.0, 150.0)          # 圆底 = 370
    LayoutMixin._anchor_preview_to_circle(box, circle, (0, 0, 400, 900))
    assert box.y() + box.height() == pytest.approx(370, abs=1)


def test_top_anchor_rides_the_circle_top(qapp):
    """左上角：盒顶贴着色轮圆的上沿。"""
    box = _preview("top-left")
    circle = (200.0, 220.0, 150.0)          # 圆顶 = 70
    LayoutMixin._anchor_preview_to_circle(box, circle, (0, 0, 400, 900))
    assert box.y() == pytest.approx(70, abs=1)


def test_anchor_ignores_a_taller_window(qapp):
    """窗口再高，只要色轮没动，模块就不动 —— 这正是"绑定色轮"的意思。"""
    box = _preview("bottom-left")
    circle = (200.0, 220.0, 150.0)
    LayoutMixin._anchor_preview_to_circle(box, circle, (0, 0, 400, 900))
    settled = box.y()
    # 取色区长高 400px，圆不变
    LayoutMixin._anchor_preview_to_circle(box, circle, (0, 0, 400, 1300))
    assert box.y() == settled


def test_anchor_clamps_into_bounds(qapp):
    """圆心贴边时也不能把模块推出取色区。"""
    box = _preview("top-left")
    circle = (200.0, 0.0, 150.0)            # 圆顶 = -150
    LayoutMixin._anchor_preview_to_circle(box, circle, (0, 40, 400, 900))
    assert box.y() >= 40
    box2 = _preview("bottom-left")
    LayoutMixin._anchor_preview_to_circle(box2, (200.0, 2000.0, 150.0), (0, 40, 400, 500))
    assert box2.y() + box2.height() <= 500

# ── 缩放时的几何单调性 ────────────────────────────────────────────────────

def test_picker_stays_square_while_dragging():
    """取色区高度 = 宽度（内容高度策略是去抖的，中途不能让它长成细高条）。"""
    assert LayoutMixin._picker_square_height(350, 3, 3, 100) == 344
    assert LayoutMixin._picker_square_height(500, 3, 3, 100) == 494
    # 但不能低于自身最小高度
    assert LayoutMixin._picker_square_height(80, 3, 3, 120) == 120


def test_picker_square_height_is_monotonic():
    """宽度单调增，取色区高度也必须单调增 —— 不许来回跳。"""
    heights = [LayoutMixin._picker_square_height(w, 3, 3, 100)
               for w in range(200, 600)]
    assert all(b >= a for a, b in zip(heights, heights[1:]))


class _TrimHost(LayoutMixin, QWidget):
    pass


def test_trim_factor_is_one_when_nothing_is_in_the_way(qapp):
    host = _TrimHost()
    box = _preview("bottom-left")
    far = [(box.x() + 10_000.0, box.y() + 10_000.0, 50.0)]
    assert host._preview_trim_factor(box, far, (0, 0, 400, 900)) == 1.0


def test_trim_factor_shrinks_monotonically_with_the_circle(qapp):
    """圆越大，需要的缩放越小，而且必须连续 —— 阶梯式取值会让色块抽搐。"""
    host = _TrimHost()
    box = _preview("bottom-left")
    bounds = (0, 0, 400, 900)
    factors = []
    for radius in range(120, 220, 2):
        circles = [(box.x() + 260.0, box.y() - 40.0, float(radius))]
        factors.append(host._preview_trim_factor(box, circles, bounds))
    assert all(b <= a + 1e-9 for a, b in zip(factors, factors[1:])), factors
    assert min(factors) >= host._PREVIEW_FIT_MIN
    assert max(factors) <= 1.0
    # 连续：相邻半径之间不能出现大台阶
    steps = [abs(b - a) for a, b in zip(factors, factors[1:])]
    assert max(steps) < 0.05, steps

# ── 高度策略：增长不收缩 ─────────────────────────────────────────────────

class _HeightMixin(LayoutMixin, QWidget):
    """把 adjust 需要的属性和策略接起来测。"""

    def __init__(self, hint=346, visible=True):
        super().__init__()
        self.cfg = {"uiScale": 100}
        self._manual_height_override = False
        self._last_auto_height = None
        self._adjusting_content_height = False
        self._content_height_adjust_pending = False
        self.title_bar = QWidget()
        self.main_layout = QVBoxLayout(self)
        self.sliders_container = QWidget()
        self.sliders_layout = QVBoxLayout(self.sliders_container)
        self.stack = MagicMock(minimumSizeHint=MagicMock(return_value=120),
                               minimumHeight=MagicMock(return_value=120))
        self.panel_host = None
        self.resize(456, 600)

    def _visible_title_bar_height(self, tb):
        return 36

    def sizeHint(self):
        s = super().sizeHint()
        return s


def test_adjust_never_shrinks(qapp):
    """内容变小不许把窗口拽矮 —— 切换滑块组时窗口尺寸保持稳定。"""
    host = _HeightMixin()
    host._manual_height_override = True
    host._adjust_content_height()
    height_after_max = host.height()
    assert host.height() >= host.minimumHeight() - 1
    # 旧逻辑在内容高度下降后会缩小窗口，新逻辑只收紧最小高度
    host._manual_height_override = False
    host._adjust_content_height()
    assert host.height() == height_after_max


def test_adjust_grows_when_the_content_needs_it(qapp):
    """窗口比内容矮时仍要长 —— 这个方向不能禁。"""
    host = _HeightMixin()
    host._manual_height_override = False
    first = host.height()
    host._adjust_content_height()
    assert host.height() >= first
    assert host.height() >= host.minimumHeight()


def test_wm_getdpiscaledsize_native_event(qapp):
    """Windows Per-Monitor v2 WM_GETDPISCALEDSIZE 必须返回目标 DPI 的准确物理尺寸。"""
    import sys
    if sys.platform != "win32":
        return
    import ctypes
    import ctypes.wintypes
    from ui.main_window import MainWindow

    class SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    w = MainWindow()
    try:
        w.sync_thread.sync_enabled = False
        w._user_logical_width = 320
        w._user_manual_height = 800
        w._manual_height_override = True

        size = SIZE(0, 0)
        msg = ctypes.wintypes.MSG()
        msg.message = 0x02E4  # WM_GETDPISCALEDSIZE
        msg.wParam = 120      # 120 DPI = 1.25x DPR
        msg.lParam = ctypes.addressof(size)

        handled, result = w.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))
        assert handled is True
        assert result == 1
        assert size.cx == int(round(320 * 1.25))  # 400
        assert size.cy == int(round(800 * 1.25))  # 1000

        # 再测试切回 144 DPI (150%)
        msg.wParam = 144
        handled, result = w.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))
        assert handled is True
        assert result == 1
        assert size.cx == int(round(320 * 1.5))   # 480
        assert size.cy == int(round(800 * 1.5))   # 1200
    finally:
        _cleanup_window(w, qapp)


def test_multi_cycle_dpi_invariance(qapp):
    """跨屏幕来回切换 DPI 时，逻辑尺寸必须始终锁定为 320，不可等比例缩放或缩小。"""
    import sys
    if sys.platform != "win32":
        return
    import ctypes
    import ctypes.wintypes
    from ui.main_window import MainWindow

    w = MainWindow()
    try:
        w.sync_thread.sync_enabled = False
        w.show()
        qapp.processEvents()

        initial_user_w = w._user_logical_width or 320
        dpis = [120, 144, 120, 144, 120, 144]  # 连续 6 次跨屏

        rect = ctypes.wintypes.RECT(100, 100, 100 + 480, 100 + 1000)
        msg = ctypes.wintypes.MSG()
        msg.message = 0x02E0

        for dpi in dpis:
            msg.wParam = (dpi << 16) | dpi
            msg.lParam = ctypes.addressof(rect)
            w.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))
            expected_target_w = int(round(initial_user_w * (dpi / 96.0)))
            assert rect.right - rect.left == expected_target_w
            # 内部保存的逻辑宽度必须零漂移
            assert w._user_logical_width == initial_user_w
    finally:
        _cleanup_window(w, qapp)
