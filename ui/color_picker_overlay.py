"""Global color picker — C DLL hook swallows clicks, zero GIL cost.

WH_MOUSE_LL hook runs entirely in native C (picker_hook.dll), setting
atomic flags that Python polls at 60 fps.  No Python callback in the
hook thread → no GIL contention → smooth + click interception.
"""

import ctypes
import ctypes.wintypes
import math
import os
import sys
import time
import weakref
from typing import Any, cast

import win32api
import win32con
from PyQt6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import QApplication, QWidget

from core import i18n
from core.foreground import focus_guard
from core.logging_utils import get_logger
from ui.chrome_opacity import CHROME_ALPHA_FLOOR
from ui.screen_capture import ScreenQueue
from ui.surface_policy import SurfacePolicy

_logger = get_logger("picker_overlay")

_ZOOM=6; _RADIUS=7; _PREVIEW=32; _PAD=6; _BR=8
_SAMPLE_SIZES = (1, 3, 5)
_SLOW_MODE_SCALE = 0.25
_LIVE_IDLE_INTERVAL = 0.033
_FREEZE_FADE_IN_SEC = 0.14
_FREEZE_FADE_OUT_SEC = 0.11
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_LWA_ALPHA = 0x00000002
_CONT_STRIP_H = 18
_CONT_MAX_DOTS = 6
# Fixed magnifier display area in px (at default zoom × radius)
_GRID_PX = (2*_RADIUS+1) * _ZOOM  # 90
_PANEL_W = _GRID_PX + _PAD * 2
_PANEL_H = _PAD + _GRID_PX + _PAD + _PREVIEW + _PAD + 10 + 11 + _PAD

def _nearest_odd(v):
    v = max(3, int(v)); return v if v%2 else v+1


def _zoom_geometry(zoom):
    """Resolve the magnifier geometry for *zoom*.

    Returns ``(cap_size, radius, grid_disp, panel_w, panel_h)``. The zoom
    level is injected by the owner (MainWindow) rather than re-read from the
    settings file on every pick; see :meth:`ColorPickerOverlay.set_zoom`.
    """
    zoom = max(1, int(zoom))
    cap_size = _nearest_odd(_GRID_PX / zoom)
    if cap_size * zoom < _GRID_PX:
        cap_size += 2
    radius = (cap_size - 1) // 2
    grid_disp = cap_size * zoom
    panel_w = _PANEL_W
    panel_h = _PANEL_H
    return cap_size, radius, grid_disp, panel_w, panel_h

# Load native mouse & keyboard hook DLL
_hook_dll = None
_hook_has_drain = False
_hook_has_keyboard = False
try:
    _hook_path = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                              "core", "picker_hook.dll")
    _hook_dll = ctypes.CDLL(_hook_path)
    _hook_dll.install.restype = ctypes.c_int
    _hook_dll.left_clicked.restype = ctypes.c_int
    _hook_dll.right_clicked.restype = ctypes.c_int
    _hook_dll.get_wheel_delta.restype = ctypes.c_int
    # Symmetric-swallow drain API (Wintab first-stroke fix).  Probed in its
    # own try so an older picker_hook.dll still loads and works — it just
    # keeps the historical "swallow DOWN, let UP through" behaviour.
    try:
        _hook_dll.pending.restype = ctypes.c_int
        _hook_dll.maintenance.restype = ctypes.c_int
        _hook_dll.uninstall_force.restype = None
        _hook_has_drain = True
    except AttributeError:
        _hook_has_drain = False
    # Global keyboard-swallow API (prevents Space/C/X/F/Alt/etc. leaking to
    # foreground apps or triggering other Colorink hotkeys while picking).
    try:
        _hook_dll.is_key_down.argtypes = [ctypes.c_int]
        _hook_dll.is_key_down.restype = ctypes.c_int
        _hook_dll.consume_key_pressed.argtypes = [ctypes.c_int]
        _hook_dll.consume_key_pressed.restype = ctypes.c_int
        _hook_dll.keyboard_hook_active.restype = ctypes.c_int
        _hook_has_keyboard = True
    except AttributeError:
        _hook_has_keyboard = False
except Exception:
    pass  # DLL missing — clicks won't be intercepted but picker still works


def _qround(v: float) -> int:
    """Match Qt's C++ qRound() for non-negative DPI coordinate scaling."""
    return int(math.floor(v + 0.5))


_user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == 'win32' else None


def _apply_win_exclude_from_capture(widget: QWidget) -> bool:
    """Hide *widget* from Windows screen capture (WDA_EXCLUDEFROMCAPTURE) so
    live pixel sampling & on-demand screen freeze never self-capture picker UI."""
    if sys.platform != "win32":
        return False
    app = QApplication.instance()
    if app is None or app.platformName().lower() == "offscreen":
        return False
    try:
        hwnd = int(widget.winId())
        fn = _user32.SetWindowDisplayAffinity
        fn.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.DWORD]
        fn.restype = ctypes.wintypes.BOOL
        return bool(
            fn(
                ctypes.wintypes.HWND(hwnd),
                ctypes.wintypes.DWORD(_WDA_EXCLUDEFROMCAPTURE),
            )
        )
    except Exception:
        return False


def _set_win_layered_alpha(widget: QWidget, opacity: float) -> bool:
    """Update DWM layered alpha in place without stripping WS_EX_LAYERED.

    Calling Qt's ``setWindowOpacity(1.0)`` removes ``WS_EX_LAYERED``, forcing
    Windows DWM to tear down and recreate the window surface (a full-screen
    blink/flash).  Updating ``LWA_ALPHA`` directly keeps ``WS_EX_LAYERED`` and
    ``WDA_EXCLUDEFROMCAPTURE`` intact for zero-flicker transitions.
    """
    if sys.platform != "win32" or not widget.isVisible():
        return False
    app = QApplication.instance()
    if app is None or app.platformName().lower() == "offscreen":
        return False
    try:
        hwnd = int(widget.winId())
        alpha = max(1, min(255, round(opacity * 255)))
        fn = _user32.SetLayeredWindowAttributes
        fn.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.COLORREF,
            ctypes.c_ubyte,
            ctypes.wintypes.DWORD,
        ]
        fn.restype = ctypes.wintypes.BOOL
        return bool(
            fn(
                ctypes.wintypes.HWND(hwnd),
                ctypes.wintypes.COLORREF(0),
                ctypes.c_ubyte(alpha),
                ctypes.wintypes.DWORD(_LWA_ALPHA),
            )
        )
    except Exception:
        return False


def _apply_win_noactivate(widget: QWidget) -> None:
    """Ensure a picker overlay window never activates/steals foreground focus."""
    try:
        import win32con
        import win32gui
        hwnd = int(widget.winId())
        ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        if not (ex_style & win32con.WS_EX_NOACTIVATE):
            win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, ex_style | win32con.WS_EX_NOACTIVATE)
            win32gui.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
                | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE
                | win32con.SWP_FRAMECHANGED,
            )
    except Exception:
        pass


def _handle_win_mouseactivate(eventType, message) -> tuple[bool, int]:
    """Return (True, MA_NOACTIVATE) for WM_MOUSEACTIVATE on Windows."""
    if sys.platform == "win32" and eventType == b"windows_generic_MSG":
        try:
            import ctypes.wintypes
            msg = ctypes.wintypes.MSG.from_address(int(message))
            if msg.message == 0x0021:  # WM_MOUSEACTIVATE
                return True, 3  # MA_NOACTIVATE
        except Exception:
            pass
    return False, 0


class _PickerSurface(QWidget):
    """Per-screen blank-cursor hit target; also renders the frozen screen frame."""

    def __init__(self, picker):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Alpha floor keeps WS_EX_LAYERED permanently armed while letting the
        # live desktop show through.  Freezing paints the snapshot first, then
        # smoothly ramps LWA_ALPHA to 255 without ever toggling WS_EX_LAYERED.
        self._surface_opacity: float = CHROME_ALPHA_FLOOR
        self.setWindowOpacity(CHROME_ALPHA_FLOOR)
        self.setCursor(Qt.CursorShape.BlankCursor)
        self._picker = weakref.proxy(picker)
        self._frozen_pixmap: QPixmap | None = None

    def _apply_surface_opacity(self, opacity: float) -> None:
        clamped = max(CHROME_ALPHA_FLOOR, min(1.0, float(opacity)))
        self._surface_opacity = clamped
        if not _set_win_layered_alpha(self, clamped):
            self.setWindowOpacity(clamped)

    def prepare_frozen_pixmap(self, pixmap: QPixmap | None) -> None:
        """Store and synchronously paint *pixmap* before raising surface opacity."""
        self._frozen_pixmap = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        if self._frozen_pixmap is not None:
            self.setUpdatesEnabled(True)
            self.repaint()

    def clear_frozen_immediate(self) -> None:
        """Immediately hide frozen surface (used on stop/exit) without blank flash."""
        self._apply_surface_opacity(CHROME_ALPHA_FLOOR)
        self._frozen_pixmap = None

    def paintEvent(self, event):
        if self._frozen_pixmap is not None and not self._frozen_pixmap.isNull():
            p = QPainter(self)
            try:
                p.drawPixmap(self.rect(), self._frozen_pixmap)
                # Subtle ice-blue screen-edge border fades in gently with the frame
                p.setPen(QPen(QColor(100, 200, 255, 175), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(self.rect().adjusted(1, 1, -1, -1))
            finally:
                p.end()

    def nativeEvent(self, eventType, message):
        return _handle_win_mouseactivate(eventType, message)

    # Fallback for drivers that deliver Qt events without a low-level click.
    def mousePressEvent(self, event):
        if self._picker.is_active:
            self._picker.mousePressEvent(event)

    def wheelEvent(self, event):
        if self._picker.is_active:
            self._picker.wheelEvent(event)


class CursorDot(QWidget):
    """Tiny grey crosshair pinned to the cursor — visible even when
    drawing software overrides the cursor with a brush style.

    The widget is intentionally larger than the cross itself: the wider pen
    (3px) is centred on its endpoints, so a line that starts/ends at the
    widget edge spills ~half a pen-width outside.  At DPR=1 that half pixel
    is invisibly clipped; at DPR=1.5/2.0 it is scaled up and the cross looks
    "cut off" — exactly the symptom seen on the higher-DPI main screen.  A
    margin around the cross lets the pen overflow safely inside the widget on
    every screen.
    """
    def __init__(self):
        super().__init__(None)
        self.setFixedSize(16,16)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint|Qt.WindowType.WindowStaysOnTopHint|Qt.WindowType.Tool|Qt.WindowType.WindowTransparentForInput|Qt.WindowType.WindowDoesNotAcceptFocus)
        SurfacePolicy.apply(self, holes=True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
    def _apply_noactivate(self):
        """Ensure the crosshair dot never activates/steals foreground focus."""
        _apply_win_noactivate(self)
    def paintEvent(self,ev):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing,False)
        c=8; L=5  # centre & half length — cross spans c-L..c+L inside 16px widget
        p.setPen(QPen(QColor(0,0,0,100),3))
        p.drawLine(c,c-L,c,c+L); p.drawLine(c-L,c,c+L,c)
        p.setPen(QPen(QColor(200,200,200,180),1))
        p.drawLine(c,c-L,c,c+L); p.drawLine(c-L,c,c+L,c)
        p.end()
    def follow(self,x,y): self.move(x-8,y-8)

    def nativeEvent(self, eventType, message):
        return _handle_win_mouseactivate(eventType, message)


def _compute_panel_pos(
    cursor_pos: QPoint,
    panel_size: QSize,
    screen_rect: QRect,
    offset: int = 8,
) -> QPoint:
    """Place the magnifier near *cursor_pos*, flipping away from screen edges."""
    pw = max(1, panel_size.width())
    ph = max(1, panel_size.height())
    x = cursor_pos.x() + offset
    y = cursor_pos.y() + offset
    if x + pw > screen_rect.right() + 1:
        x = cursor_pos.x() - offset - pw
    if y + ph > screen_rect.bottom() + 1:
        y = cursor_pos.y() - offset - ph
    max_x = max(screen_rect.left(), screen_rect.right() - pw + 1)
    max_y = max(screen_rect.top(), screen_rect.bottom() - ph + 1)
    x = max(screen_rect.left(), min(max_x, x))
    y = max(screen_rect.top(), min(max_y, y))
    return QPoint(x, y)


def _extract_magnifier_image(img: QImage, lx: int, ly: int, half: int) -> QImage:
    """Extract a ``(2*half+1)`` square crop centered at ``(lx, ly)`` in C++."""
    side = half * 2 + 1
    x0 = lx - half
    y0 = ly - half
    iw = img.width()
    ih = img.height()
    if x0 >= 0 and y0 >= 0 and x0 + side <= iw and y0 + side <= ih:
        crop = img.copy(x0, y0, side, side)
        crop.setDevicePixelRatio(1.0)
        return crop
    out = QImage(side, side, QImage.Format.Format_RGB32)
    out.fill(Qt.GlobalColor.black)
    src = QRect(x0, y0, side, side).intersected(QRect(0, 0, iw, ih))
    if not src.isEmpty():
        painter = QPainter(out)
        try:
            painter.drawImage(src.translated(-x0, -y0), img, src)
        finally:
            painter.end()
    return out


def _shortcut_hint_rows() -> list[tuple[list[tuple[str, bool]], str]]:
    """Build translated shortcut hint rows for the active UI language."""
    return [
        ([(i18n.tr("滚轮"), True)], i18n.tr("调节放大倍率 (2×–20×)")),
        ([("1", True), ("2", True), ("3", True)], i18n.tr("采样半径 1×1 / 3×3 / 5×5")),
        ([("R", True)], i18n.tr("循环切换采样半径")),
        ([("Ctrl", True), ("+", False), (i18n.tr("左键"), True)], i18n.tr("连取颜色（松开 Ctrl 退出）")),
        ([("Alt", True)], i18n.tr("按住慢速精细移动")),
        ([("F", True)], i18n.tr("冻结 / 解冻屏幕画面")),
        ([("Shift", True)], i18n.tr("按住锁定水平 / 垂直")),
        ([(i18n.tr("方向键"), True)], i18n.tr("微移采样位置 (1px)")),
        ([("C", True)], i18n.tr("复制当前 HEX 色值")),
        ([("X", True)], i18n.tr("切换取入前景 / 背景槽")),
        ([("Space", True)], i18n.tr("按住隐藏准星")),
        ([("H", True)], i18n.tr("显示 / 隐藏此提示")),
        ([(i18n.tr("右键"), True), ("/", False), ("Esc", True)], i18n.tr("退出取色")),
    ]


class ShortcutHintOverlay(QWidget):
    """Bottom-left translucent keycap hint HUD shown while the picker is active."""

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        SurfacePolicy.apply(self, holes=True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._pad_x = 12
        self._pad_y = 10
        self._row_h = 24
        self._col_gap = 10
        self._key_pad_x = 6
        self._key_h = 18
        self._key_gap = 4

        key_font = self.font()
        key_font.setPointSize(8)
        key_font.setBold(True)
        desc_font = self.font()
        desc_font.setPointSize(9)
        desc_font.setBold(False)
        self._key_font = key_font
        self._desc_font = desc_font
        self._rows: list[tuple[list[tuple[str, bool]], str]] = []
        self._key_col_w = 0
        self.retranslate()

    def retranslate(self) -> None:
        """Rebuild hint rows and resize to match the active UI language."""
        from PyQt6.QtGui import QFontMetrics

        rows = _shortcut_hint_rows()
        self._rows = rows
        kfm = QFontMetrics(self._key_font)
        dfm = QFontMetrics(self._desc_font)

        max_key_col_w = 0
        max_desc_w = 0
        for tokens, desc in rows:
            row_w = 0
            for idx, (text, is_key) in enumerate(tokens):
                if idx > 0:
                    row_w += self._key_gap
                if is_key:
                    row_w += kfm.horizontalAdvance(text) + self._key_pad_x * 2
                else:
                    row_w += kfm.horizontalAdvance(text) + 2
            max_key_col_w = max(max_key_col_w, row_w)
            max_desc_w = max(max_desc_w, dfm.horizontalAdvance(desc))

        self._key_col_w = max_key_col_w
        total_w = self._pad_x * 2 + max_key_col_w + self._col_gap + max_desc_w + 4
        total_h = self._pad_y * 2 + len(rows) * self._row_h
        self.setFixedSize(total_w, total_h)
        self.update()

    def _apply_noactivate(self):
        _apply_win_noactivate(self)

    def position_on_screen(self, cursor_pos: QPoint) -> None:
        """Place the hint HUD at the bottom-left of the cursor's current screen."""
        sc = QApplication.screenAt(cursor_pos) or QApplication.primaryScreen()
        if sc is None:
            return
        avail = sc.availableGeometry()
        if avail.isNull():
            avail = sc.geometry()
        margin = 16
        x = avail.left() + margin
        y = avail.bottom() - self.height() - margin
        self.move(x, y)

    def nativeEvent(self, eventType, message):
        return _handle_win_mouseactivate(eventType, message)

    def paintEvent(self, ev):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
            p.setPen(QPen(QColor(135, 170, 215, 140), 1.0))
            p.setBrush(QBrush(QColor(22, 24, 29, 195)))
            p.drawRoundedRect(rect, 4.0, 4.0)

            key_col_right = self._pad_x + self._key_col_w
            desc_x = key_col_right + self._col_gap

            from PyQt6.QtGui import QFontMetrics
            kfm = QFontMetrics(self._key_font)

            for i, (tokens, desc) in enumerate(self._rows):
                row_top = self._pad_y + i * self._row_h
                # Measure row token width to right-align keycaps cleanly
                tok_widths = []
                total_tok_w = 0
                for idx, (text, is_key) in enumerate(tokens):
                    w = (kfm.horizontalAdvance(text) + self._key_pad_x * 2) if is_key else (kfm.horizontalAdvance(text) + 2)
                    tok_widths.append(w)
                    total_tok_w += w + (self._key_gap if idx > 0 else 0)

                cx = key_col_right - total_tok_w
                key_top = row_top + (self._row_h - self._key_h) / 2.0

                p.setFont(self._key_font)
                for idx, ((text, is_key), tw) in enumerate(zip(tokens, tok_widths)):
                    if idx > 0:
                        cx += self._key_gap
                    kr = QRectF(cx + 0.5, key_top + 0.5, tw - 1.0, self._key_h - 1.0)
                    if is_key:
                        p.setPen(QPen(QColor(175, 200, 232, 200), 1.0))
                        p.setBrush(QBrush(QColor(38, 42, 50, 215)))
                        p.drawRoundedRect(kr, 2.5, 2.5)
                        p.setPen(QPen(QColor(242, 245, 250)))
                        p.drawText(kr, Qt.AlignmentFlag.AlignCenter, text)
                    else:
                        p.setPen(QPen(QColor(185, 195, 210)))
                        p.drawText(kr, Qt.AlignmentFlag.AlignCenter, text)
                    cx += tw

                p.setFont(self._desc_font)
                p.setPen(QPen(QColor(232, 236, 242)))
                dr = QRectF(desc_x, row_top, self.width() - desc_x - self._pad_x, self._row_h)
                p.drawText(dr, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, desc)
        finally:
            p.end()


class ColorPickerOverlay(QWidget):
    colorPicked = pyqtSignal(int, int, int)
    colorPickedForSlot = pyqtSignal(int, int, int, str)
    zoomChanged = pyqtSignal(int)
    sampleSizeChanged = pyqtSignal(int)
    shortcutsHintVisibleChanged = pyqtSignal(bool)
    # Emitted when the picker becomes active / inactive so the owner can
    # pause background work (e.g. the sync thread) — its GIL traffic and
    # UI-repaint signals make the picker's 16 ms tick drop frames while
    # the user sweeps the mouse, which shifts the picked position.
    activated = pyqtSignal()
    deactivated = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = False
        self._center_color = (128, 128, 128)
        self._ref_color: tuple[int, int, int] | None = None
        self._pixel_grid = None
        self._magnifier_img: QImage | None = None
        self._last_tick_key = None
        self._target_slot: str = "fg"
        self._copied_flash_until: float = 0.0
        self._cursor_pos = QPoint(0, 0)
        self._dot = CursorDot()
        self._hint_hud = ShortcutHintOverlay()
        self._show_shortcuts_hint = True
        self._zoom = _ZOOM
        self._sample_size = 1
        self._cap_size = 2 * _RADIUS + 1
        self._radius = _RADIUS
        self._cursor_surfaces: list[_PickerSurface] = []
        self._captures = ScreenQueue(self, self._capture_screen)
        self._starting_capture = False
        self._initial_patch = None
        self._shots = []  # list of (QScreen, QImage, QRect geometry, float dpr) snapshots
        self._shot_pixmaps: list[tuple[Any, QPixmap, QRect]] = []
        self._live_capture_ok = False
        self._last_live_capture_mono = 0.0
        self._frozen = False
        self._slow_mode = False
        self._slow_anchor_cursor: QPoint | None = None
        self._slow_anchor_sample: QPoint | None = None
        self._ignore_initial_alt = False
        self._shift_origin = None
        self._shift_axis = None
        self._hide_reticle = False
        self._ctrl_down = False
        self._continuous_active = False
        self._continuous_colors: list[tuple[int, int, int]] = []
        self._prev_key_down: dict[str, bool] = {}
        self._active_sample_pos = None
        self._panel_w = _PANEL_W
        self._panel_h = _PANEL_H
        self._wheel_accumulator = 0
        self.setFixedSize(self._panel_w, self._panel_h)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        SurfacePolicy.apply(self, holes=True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.CursorShape.BlankCursor)
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        # Hard watchdog: while the picker is active its hook DLL swallows
        # every click system-wide (picker_hook.c returns 1). If the pick flow
        # is ever interrupted without stop(), that would permanently eat all
        # clicks — force-stop after 30 s no matter what.
        self._watchdog = QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.setInterval(30000)
        self._watchdog.timeout.connect(self._watchdog_stop)
        # Button-up drain.  picker_hook.c swallows the DOWN that confirms a
        # pick, so it must also swallow the matching UP (an orphan UP desyncs
        # Photoshop's stylus state machine → next stroke loses pressure).  The
        # DLL keeps the hook installed until that UP is eaten; this polls
        # ``maintenance()`` until it has unhooked so no global hook lingers.
        self._drain_timer = QTimer(self)
        self._drain_timer.setInterval(16)
        self._drain_timer.timeout.connect(self._drain_hook)
        self._drain_deadline = 0.0
        # 焦点交还延迟到"确认取色的那下鼠标键物理抬起"之后
        # （见 _schedule_focus_restore 的注释）。
        self._focus_restore_timer = QTimer(self)
        self._focus_restore_timer.setInterval(16)
        self._focus_restore_timer.timeout.connect(self._poll_focus_restore)
        self._focus_restore_deadline = 0.0
        # Smooth buffered fade for F-key screen-frame freeze / unfreeze.
        self._freeze_fade_timer = QTimer(self)
        self._freeze_fade_timer.setInterval(16)
        self._freeze_fade_timer.timeout.connect(self._step_freeze_fade)
        self._freeze_fade_start_mono = 0.0
        self._freeze_fade_duration = _FREEZE_FADE_IN_SEC
        self._freeze_fade_from = CHROME_ALPHA_FLOOR
        self._freeze_fade_to = CHROME_ALPHA_FLOOR

    def _capture_screen(self, index, screen):
        try:
            geo = QRect(screen.geometry())
            pix = screen.grabWindow(cast(Any, 0))
            if pix is None or pix.isNull():
                return
            image = pix.toImage()
            if image.isNull():
                return
            dpr = screen.devicePixelRatio()
            self._shots.append((screen, image, geo, dpr if dpr >= 0.1 else 1.0))
            self._shot_pixmaps.append((screen, pix, geo))
        except Exception:
            _logger.exception("Screen disappeared or capture failed")

    def _capture_all_screens(self):
        """Freeze is atomic; initial live capture is completed after Paint."""
        self._initial_patch = None
        self._shots.clear()
        self._shot_pixmaps.clear()
        pos = QCursor.pos()
        self._captures.begin(pos)
        if not self._starting_capture:
            self._finish_pending_captures()
            return
        # Live mode needs only the cursor-local patch. Grab it before any
        # picker HWND is shown; full snapshots follow Paint if WDA is usable.
        patch = self._resolve_live_at(pos, self._radius)
        if patch is not None:
            self._initial_patch = (pos, self._radius, patch)
        else:
            # A locked/private desktop may have no valid cursor screen.
            self._captures.take()
            if not self._shots:
                raise RuntimeError('No initial picker snapshot')

    def _apply_frozen_surfaces(self) -> None:
        """Synchronously paint the frozen frame on every surface, then smoothly fade in."""
        if not self._cursor_surfaces:
            return
        for surface in self._cursor_surfaces:
            pix: QPixmap | None = None
            surf_screen = surface.screen()
            surf_geo = surface.geometry()
            for sc, candidate_pix, geo in self._shot_pixmaps:
                if (sc is not None and sc is surf_screen) or geo == surf_geo:
                    pix = candidate_pix
                    break
            if pix is None:
                for sc, img, geo, dpr in self._shots:
                    if (sc is not None and sc is surf_screen) or geo == surf_geo:
                        pix = QPixmap.fromImage(img)
                        if dpr > 0.1:
                            pix.setDevicePixelRatio(dpr)
                        break
            surface.prepare_frozen_pixmap(pix)
        self._start_freeze_fade(target=1.0, duration=_FREEZE_FADE_IN_SEC)

    def _begin_unfreeze_surfaces(self) -> None:
        """Smoothly fade frozen surfaces back to transparent before clearing pixmaps."""
        if not self._cursor_surfaces:
            return
        self._start_freeze_fade(target=CHROME_ALPHA_FLOOR, duration=_FREEZE_FADE_OUT_SEC)

    def _start_freeze_fade(self, *, target: float, duration: float) -> None:
        cur_alpha = (
            self._cursor_surfaces[0]._surface_opacity
            if self._cursor_surfaces
            else CHROME_ALPHA_FLOOR
        )
        self._freeze_fade_from = cur_alpha
        self._freeze_fade_to = target
        self._freeze_fade_duration = max(0.016, float(duration))
        self._freeze_fade_start_mono = time.monotonic()
        if not self._freeze_fade_timer.isActive():
            self._freeze_fade_timer.start()

    def _step_freeze_fade(self) -> None:
        if not self._cursor_surfaces:
            self._freeze_fade_timer.stop()
            return
        elapsed = time.monotonic() - self._freeze_fade_start_mono
        t = min(1.0, max(0.0, elapsed / self._freeze_fade_duration))
        eased = 1.0 - (1.0 - t) ** 3  # smooth ease-out cubic
        val = self._freeze_fade_from + (self._freeze_fade_to - self._freeze_fade_from) * eased
        for surface in self._cursor_surfaces:
            surface._apply_surface_opacity(val)
        if t >= 1.0:
            self._freeze_fade_timer.stop()
            if not self._frozen:
                for surface in self._cursor_surfaces:
                    surface._frozen_pixmap = None

    def _clear_frozen_surfaces(self) -> None:
        self._freeze_fade_timer.stop()
        for surface in self._cursor_surfaces:
            surface.clear_frozen_immediate()

    def _hide_cursor(self):
        # Never change Windows' shared cursor table, even on abnormal exit.
        # Reuse the backing windows and refresh geometry for mixed-DPI setups.
        screens = QApplication.screens()
        while len(self._cursor_surfaces) > len(screens):
            surface = self._cursor_surfaces.pop()
            surface.hide()
            surface.deleteLater()
        for i, screen in enumerate(screens):
            if i == len(self._cursor_surfaces):
                self._cursor_surfaces.append(_PickerSurface(self))
            surface = self._cursor_surfaces[i]
            # In live mode this is an input-only HWND, not an image. Avoid
            # uploading an empty full-resolution backing store on every show.
            surface.setUpdatesEnabled(False)
            surface.setScreen(screen)
            surface.setGeometry(screen.geometry())
            _apply_win_noactivate(surface)
            surface.show()
            _apply_win_noactivate(surface)

    def _show_cursor(self):
        self._clear_frozen_surfaces()
        if not any(surface.isVisible() for surface in self._cursor_surfaces):
            return
        for surface in self._cursor_surfaces:
            surface.hide()
        # NOTE: 这里以前会再调 SetCursorPos(pos+1) / SetCursorPos(pos) 去"催"
        # 前台画图软件重画笔刷光标。那两次调用是**注入合成鼠标移动**，而且正好
        # 发生在"取色确认、笔尖开始往画布移动"的同一瞬间 —— WinTab 应用
        # （Photoshop）靠"最近的输入是笔还是鼠标"做仲裁，一次合成移动就足以让它
        # 把接下来的一笔当鼠标处理：满压感粗斑，第二笔恢复。
        # 笔本来就往前走，真实的移动事件会让画图软件重画光标，不需要我们注入。
        # 要复现旧行为（排查用）：COLORINK_PICKER_CURSOR_NUDGE=1
        if os.environ.get("COLORINK_PICKER_CURSOR_NUDGE"):
            try:
                pos = win32api.GetCursorPos()
                if pos:
                    win32api.SetCursorPos((pos[0] + 1, pos[1]))
                    win32api.SetCursorPos(pos)
            except Exception:
                pass

    @property
    def is_active(self):
        return self._active

    def set_zoom(self, zoom):
        """Inject the magnifier zoom level; used on the next ``start()``.

        MainWindow owns the live ``pickerZoom`` setting and pushes it here at
        construction and on settings save, so a pick never re-reads the whole
        settings file just to resolve one key.
        """
        self._zoom = max(1, int(zoom))

    def _sync_panel_size(self):
        target_h = self._panel_h + (_CONT_STRIP_H if self._continuous_colors else 0)
        if self.size().width() != self._panel_w or self.size().height() != target_h:
            self.setFixedSize(self._panel_w, target_h)

    def set_reference_color(self, r: int, g: int, b: int) -> None:
        """Set the pre-pick comparison color shown in the left half of the preview circle."""
        self._ref_color = (
            max(0, min(255, int(r))),
            max(0, min(255, int(g))),
            max(0, min(255, int(b))),
        )
        self._last_tick_key = None

    @property
    def target_slot(self) -> str:
        """Return the color slot ('fg' or 'bg') targeted by the next pick."""
        return self._target_slot

    def set_target_slot(self, slot: str) -> None:
        self._target_slot = "bg" if slot == "bg" else "fg"
        self._last_tick_key = None

    def toggle_target_slot(self) -> str:
        """Toggle the pick destination between foreground ('fg') and background ('bg')."""
        self._target_slot = "bg" if self._target_slot == "fg" else "fg"
        self._last_tick_key = None
        if self._active:
            self.update()
        return self._target_slot

    def copy_current_hex(self) -> str:
        """Copy the current sampled color as #RRGGBB without activating focus."""
        r_, g_, b_ = self._center_color
        hex_text = f"#{r_:02X}{g_:02X}{b_:02X}"
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(hex_text)
        self._copied_flash_until = time.monotonic() + 0.7
        self._last_tick_key = None
        if self._active:
            self.update()
        return hex_text

    def toggle_freeze(self) -> bool:
        """Toggle freezing the screen frame visually while cursor remains free to move."""
        if self._frozen:
            self._frozen = False
            self._begin_unfreeze_surfaces()
        else:
            if self._live_capture_ok or not self._shots:
                self._capture_all_screens()
            else:
                self._finish_pending_captures()
            self._frozen = True
            self._apply_frozen_surfaces()
        self._last_tick_key = None
        self._last_live_capture_mono = 0.0
        if self._active:
            self.update()
        return self._frozen

    def nudge_sample(self, dx: int, dy: int) -> None:
        """Move the sampling point by (dx, dy) physical/logical pixels."""
        if self._slow_mode and self._slow_anchor_sample is not None:
            self._slow_anchor_sample = QPoint(
                self._slow_anchor_sample.x() + dx,
                self._slow_anchor_sample.y() + dy,
            )
        else:
            cur = QCursor.pos()
            target = QPoint(cur.x() + dx, cur.y() + dy)
            QCursor.setPos(target)
            if self._shift_origin is not None:
                if self._shift_axis == "X":
                    self._shift_origin = QPoint(self._shift_origin.x(), self._shift_origin.y() + dy)
                elif self._shift_axis == "Y":
                    self._shift_origin = QPoint(self._shift_origin.x() + dx, self._shift_origin.y())
        self._last_tick_key = None

    def set_sample_size(self, size: int) -> None:
        """Inject the sampling box size (1, 3, or 5)."""
        try:
            s = int(size)
        except (TypeError, ValueError):
            s = 1
        self._sample_size = s if s in _SAMPLE_SIZES else 1

    def select_sample_size(self, size: int) -> int:
        """Change the sampling box size (1, 3, 5), refresh preview, and emit."""
        s = int(size) if int(size) in _SAMPLE_SIZES else 1
        if s != self._sample_size:
            self._sample_size = s
            self._last_tick_key = None
            if self._active:
                if self._active_sample_pos is not None:
                    avg = self._sample_pos(self._active_sample_pos)
                    if avg is not None:
                        self._center_color = avg
                elif self._magnifier_img is not None:
                    mid = self._magnifier_img.width() // 2
                    avg = self._average_from_image(self._magnifier_img, mid, mid, s)
                    if avg is not None:
                        self._center_color = avg
                elif self._pixel_grid is not None:
                    self._center_color = self._average_grid_center(self._pixel_grid, s)
                self.update()
            self.sampleSizeChanged.emit(s)
        return self._sample_size

    def cycle_sample_size(self) -> int:
        """Cycle sampling box size: 1×1 -> 3×3 -> 5×5 -> 1×1."""
        idx = _SAMPLE_SIZES.index(self._sample_size) if self._sample_size in _SAMPLE_SIZES else 0
        return self.select_sample_size(_SAMPLE_SIZES[(idx + 1) % len(_SAMPLE_SIZES)])

    def set_shortcuts_hint_visible(self, visible: bool) -> None:
        """Set whether the bottom-left shortcut hint HUD is displayed."""
        self._show_shortcuts_hint = bool(visible)
        if self._active:
            if self._show_shortcuts_hint:
                self._hint_hud.position_on_screen(self._cursor_pos or QCursor.pos())
                self._hint_hud._apply_noactivate()
                self._hint_hud.show()
                self._hint_hud.raise_()
                self._hint_hud._apply_noactivate()
                _apply_win_exclude_from_capture(self._hint_hud)
            else:
                self._hint_hud.hide()

    def toggle_shortcuts_hint(self) -> bool:
        """Toggle the bottom-left shortcut hint HUD and emit persistence signal."""
        new_vis = not self._show_shortcuts_hint
        self.set_shortcuts_hint_visible(new_vis)
        self.shortcutsHintVisibleChanged.emit(new_vis)
        return new_vis

    def adjust_zoom(self, step: int) -> int:
        """Dynamically increment or decrement zoom (clamped between 2 and 20)."""
        new_zoom = max(2, min(20, self._zoom + step))
        if new_zoom != self._zoom:
            self.set_zoom(new_zoom)
            (self._cap_size, self._radius, _grid_disp,
             self._panel_w, self._panel_h) = _zoom_geometry(self._zoom)
            self._last_tick_key = None
            self._sync_panel_size()
            if self._active:
                self.update()
            self.zoomChanged.emit(new_zoom)
        return self._zoom

    def _apply_noactivate(self):
        """Ensure the picker overlay never activates/steals foreground focus."""
        _apply_win_noactivate(self)

    def nativeEvent(self, eventType, message):
        return _handle_win_mouseactivate(eventType, message)

    def start(self):
        # 记住取色前谁拥有前台/焦点，stop() 时还回去。取色浮层是
        # WS_EX_NOACTIVATE，理论上抢不到激活；但驱动侧"活动窗口"判断一旦
        # 被我们扰动，PS 的 WinTab 上下文就会挂起 → 首笔丢压感。
        # 前台已经是我们时（用户刚用鼠标点过我们的窗口）capture 抓不到
        # 该还回去的目标，退而用 Z 序最顶的画图软件窗口兜底，stop() 才有
        # 东西可还。
        if not focus_guard.capture():
            focus_guard.capture_drawing_app_fallback()
        self._focus_restore_timer.stop()
        self._focus_restore_deadline = 0.0
        self._active = True
        self._wheel_accumulator = 0
        self._frozen = False
        self._live_capture_ok = False
        self._last_live_capture_mono = 0.0
        self._slow_mode = False
        self._slow_anchor_cursor = None
        self._slow_anchor_sample = None
        self._ignore_initial_alt = self._is_vk_down(win32con.VK_MENU)
        self._shift_origin = None
        self._shift_axis = None
        self._hide_reticle = False
        self._ctrl_down = False
        self._continuous_active = False
        self._continuous_colors = []
        self._magnifier_img = None
        self._last_tick_key = None
        self._copied_flash_until = 0.0
        self._seed_key_edges()
        self._active_sample_pos = None
        # Recalc source region + panel from the injected zoom level. The
        # panel is recomputed to exactly fit the grid (avoids asymmetric
        # margins) without any config I/O on the hot path.
        (self._cap_size, self._radius, grid_disp,
         self._panel_w, self._panel_h) = _zoom_geometry(self._zoom)
        self._sync_panel_size()
        try:
            self._starting_capture = True
            try:
                self._capture_all_screens()
            finally:
                self._starting_capture = False
            self._show_picker_windows()
        except Exception:
            # An unplugged display can invalidate geometry/handles between
            # capture and show. Never leave a hook or hit surface behind.
            self.stop()
            _logger.exception("Could not show picker windows")
            return
        self._timer.start()
        self._watchdog.start()
        self.activated.emit()
        # A click can already be waiting after show(). The first tick may
        # stop the picker, so it must be able to undo activation completely.
        self._tick()

    def _show_picker_windows(self):
        if _hook_dll:
            _hook_dll.install()
        # Re-arming the hook makes a previous drain moot (install() reuses the
        # live hook and keeps any owed UP counted).
        self._drain_timer.stop()
        self._hide_cursor()
        # Apply no-activate before show() so the native windows are created
        # with WS_EX_NOACTIVATE and Qt cannot activate them while showing;
        # re-apply after show() in case show recreated the native handle.
        if self._show_shortcuts_hint:
            self._hint_hud.retranslate()
            self._hint_hud.position_on_screen(QCursor.pos())
            self._hint_hud._apply_noactivate()
            self._hint_hud.show()
            self._hint_hud.raise_()
            self._hint_hud._apply_noactivate()
        self._dot._apply_noactivate()
        self._dot.show()
        self._dot.raise_()
        self._dot._apply_noactivate()
        self._apply_noactivate()
        self.show()
        self.raise_()
        self._apply_noactivate()
        # Exclude every picker window from Windows screen capture so live
        # sampling (unfrozen) and on-demand screen freeze (F) never self-capture.
        # Only arm live screen grabbing when initial screen capture succeeded.
        wda_targets: list[QWidget] = [*self._cursor_surfaces, self._dot, self]
        if self._show_shortcuts_hint:
            wda_targets.append(self._hint_hud)
        captured = self._initial_patch is not None or bool(self._shots)
        self._live_capture_ok = captured and bool(wda_targets) and all(
            _apply_win_exclude_from_capture(w) for w in wda_targets
        )

        if not self._live_capture_ok and self._captures.pending:
            self._initial_patch = None
            # A transparent hit surface still affects a desktop readback on
            # systems without WDA. Hide our windows until the snapshot is safe.
            for widget in wda_targets:
                widget.hide()
            self._finish_pending_captures()
            if not self._shots:
                raise RuntimeError('No picker snapshot without capture exclusion')
            for widget in wda_targets:
                widget.show()
                _apply_win_noactivate(widget)

    def _finish_pending_captures(self):
        while self._captures.pending and self._captures.take():
            pass

    def _watchdog_stop(self):
        if self._active:
            _logger.warning("Watchdog timeout (30s) — force-stopping picker")
            self.stop()

    # Hook teardown ---------------------------------------------------------
    # The picker's native hook swallows the mouse DOWN that confirms a pick.
    # Releasing it immediately would let the paired UP through as an orphan,
    # which desyncs Photoshop's mouse/stylus state machine and (in Wintab
    # mode) makes the following stroke start without pressure.  So the hook is
    # released in two phases: mark it inactive now, then keep it installed
    # (swallowing only the owed UP) until the DLL reports it has unhooked.

    def _release_hook(self):
        """Stop intercepting clicks, draining any owed button-up first."""
        if not _hook_dll:
            return
        try:
            _hook_dll.uninstall()
        except Exception:
            pass
        if not _hook_has_drain:
            return
        try:
            owed = _hook_dll.pending()
        except Exception:
            return
        if not owed:
            return
        if os.environ.get("COLORINK_DEBUG_PEN"):
            _logger.debug("hook kept installed: still owes %s button-up(s)", owed)
        self._drain_deadline = time.monotonic() + 0.3
        if not self._drain_timer.isActive():
            self._drain_timer.start()

    def _drain_hook(self):
        if not _hook_dll or not _hook_has_drain:
            self._drain_timer.stop()
            return
        if self._active:
            # A new pick re-armed the very same hook; its own stop() will
            # drain again.  Never force-unhook a live pick.
            self._drain_timer.stop()
            return
        try:
            still_hooked = _hook_dll.maintenance()
        except Exception:
            still_hooked = 0
        if not still_hooked:
            self._drain_timer.stop()
            return
        if time.monotonic() > self._drain_deadline:
            # The paired UP never arrived (dropped/never delivered).  Give up
            # on it so the hook can never linger and eat a later click.
            if os.environ.get("COLORINK_DEBUG_PEN"):
                _logger.debug("hook drain deadline hit — owed button-up never arrived, force-unhooking")
            try:
                _hook_dll.uninstall_force()
            except Exception:
                pass
            self._drain_timer.stop()

    # Focus restore -----------------------------------------------------
    # Restoring the drawing app's foreground/focus while the pick-confirming
    # mouse button is still physically held desyncs the app's mouse state
    # machine: it reads "button down" the moment it gets focus, and the paired
    # UP is then swallowed by the picker's hook — so the *next* click's DOWN is
    # treated as a duplicate press ("first click after a pick does nothing,
    # second one paints").  Wait until the button is really up before handing
    # input back.

    def _mouse_buttons_released(self) -> bool:
        """Both pick-confirming buttons physically up?

        ``GetAsyncKeyState`` reflects the *physical* state (hook-swallowed
        messages still move it), and its semantics are identical on Windows 10
        and 11.  Tablet drivers that never set ``VK_LBUTTON`` satisfy this
        immediately, so the pen path stays zero-latency.
        """
        try:
            if win32api.GetAsyncKeyState(win32con.VK_LBUTTON) & 0x8000:
                return False
            if win32api.GetAsyncKeyState(win32con.VK_RBUTTON) & 0x8000:
                return False
        except Exception:
            pass
        return True

    def _schedule_focus_restore(self):
        """Hand activation/focus back — after the confirming button is released.

        A pick confirms on button-DOWN (``_tick`` polls ``left_clicked`` every
        16 ms), but a human click spans ~60–120 ms, so ``stop()`` almost always
        runs while the button is still held.  Restoring focus in that window
        lets the drawing app observe "button down" right as it regains focus,
        and the paired UP is then swallowed by the hook — wedging its mouse
        state machine.  Deferring the restore until the physical release keeps
        the button state consistent at the moment input comes back.

        Device- and app-agnostic: pens whose drivers don't set ``VK_LBUTTON``
        restore immediately (no added latency); pens that do are restored on
        lift, while the user is still moving back to the canvas.  A 500 ms
        deadline bounds the wait for an unusually long press.
        """
        if self._mouse_buttons_released():
            focus_guard.restore()
            return
        self._focus_restore_deadline = time.monotonic() + 0.5
        if not self._focus_restore_timer.isActive():
            self._focus_restore_timer.start()

    def _poll_focus_restore(self):
        if self._mouse_buttons_released() or time.monotonic() > self._focus_restore_deadline:
            self._focus_restore_timer.stop()
            self._focus_restore_deadline = 0.0
            focus_guard.restore()

    def stop(self):
        self._captures.clear()
        self._initial_patch = None
        self._active = False
        self._wheel_accumulator = 0
        self._timer.stop()
        self._watchdog.stop()
        self._release_hook()
        self._clear_frozen_surfaces()
        self._show_cursor()
        self._dot.hide()
        self._hint_hud.hide()
        self.hide()
        # 在笔回到画布前交还焦点。确认键仍按下时，等它松开再还。
        self._schedule_focus_restore()
        self._shots = []  # free the snapshots
        self._shot_pixmaps = []
        self._live_capture_ok = False
        self._last_live_capture_mono = 0.0
        self._frozen = False
        self._slow_mode = False
        self._slow_anchor_cursor = None
        self._slow_anchor_sample = None
        self._ignore_initial_alt = False
        self._shift_origin = None
        self._shift_axis = None
        self._hide_reticle = False
        self._ctrl_down = False
        self._continuous_active = False
        self._continuous_colors = []
        self._magnifier_img = None
        self._last_tick_key = None
        self._copied_flash_until = 0.0
        self._prev_key_down = {}
        self._active_sample_pos = None
        self._sync_panel_size()
        self.deactivated.emit()

    def closeEvent(self, ev):
        self._captures.clear()
        self._initial_patch = None
        self._active = False
        self._wheel_accumulator = 0
        self._timer.stop()
        self._watchdog.stop()
        self._drain_timer.stop()
        self._focus_restore_timer.stop()
        self._focus_restore_deadline = 0.0
        self._freeze_fade_timer.stop()
        self._dot.close()
        self._hint_hud.close()
        self._show_cursor()
        for surface in self._cursor_surfaces:
            surface.close()
        if _hook_dll:
            # Force-free: the widget is going away, so the drain timer can no
            # longer run to completion.  Close/shutdown is not the moment the
            # next stroke starts, so risking one orphan UP here is acceptable.
            try:
                if _hook_has_drain:
                    _hook_dll.uninstall_force()
                else:
                    _hook_dll.uninstall()
            except Exception:
                pass
        self._frozen = False
        self._freeze_pos = None
        self._shift_origin = None
        self._shift_axis = None
        self._hide_reticle = False
        self._ctrl_down = False
        self._continuous_active = False
        self._continuous_colors = []
        self._prev_key_down = {}
        self._active_sample_pos = None
        self.deactivated.emit()       # never leave the sync thread paused
        super().closeEvent(ev)

    @staticmethod
    def _average_from_image(
        img: QImage, lx: int, ly: int, sample_size: int
    ) -> tuple[int, int, int] | None:
        """Sample a single pixel (1×1) or in-bounds box average (3×3 / 5×5)."""
        iw, ih = img.width(), img.height()
        if sample_size <= 1:
            if 0 <= lx < iw and 0 <= ly < ih:
                rgb = img.pixel(lx, ly)
                return ((rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF)
            return None
        half = sample_size // 2
        bounds = QRect(lx - half, ly - half, 2 * half + 1, 2 * half + 1).intersected(img.rect())
        if bounds.isEmpty():
            return None
        patch = img.copy(bounds).convertToFormat(QImage.Format.Format_RGBA8888)
        pixels = patch.constBits().asstring(patch.sizeInBytes())
        count = len(pixels) // 4
        return tuple(round(sum(pixels[channel::4]) / count) for channel in range(3))

    @staticmethod
    def _average_grid_center(
        grid: list[list[tuple[int, int, int]]], sample_size: int
    ) -> tuple[int, int, int]:
        """Average the central ``sample_size × sample_size`` cells of a pixel grid."""
        if not grid:
            return (128, 128, 128)
        mid = len(grid) // 2
        if sample_size <= 1:
            return grid[mid][mid]
        half = min(mid, sample_size // 2)
        sr = sg = sb = cnt = 0
        for row in grid[mid - half : mid + half + 1]:
            for r_, g_, b_ in row[mid - half : mid + half + 1]:
                sr += r_
                sg += g_
                sb += b_
                cnt += 1
        return (round(sr / cnt), round(sg / cnt), round(sb / cnt)) if cnt else grid[mid][mid]

    def _resolve_shot_at(self, pos: QPoint):
        """Return ``(img, lx, ly)`` in physical snapshot pixels for *pos*, or None."""
        sc = QApplication.screenAt(pos)
        if sc is None:
            return None
        if self._captures.pending:
            self._captures.take(pos)
        shot = None
        for s, img, geo, dpr in self._shots:
            if s is sc or geo.contains(pos):
                shot = (img, geo, dpr)
                break
        if shot is None:
            return None
        img, geo, dpr = shot
        if dpr < 0.1:
            dpr = 1.0
        lx = max(0, min(img.width() - 1, _qround((pos.x() - geo.x()) * dpr)))
        ly = max(0, min(img.height() - 1, _qround((pos.y() - geo.y()) * dpr)))
        return img, lx, ly

    def _resolve_live_at(self, pos: QPoint, half: int):
        """Capture a small live patch around *pos* directly from its QScreen."""
        sc = QApplication.screenAt(pos)
        if sc is None:
            return None
        geo = sc.geometry()
        dpr = sc.devicePixelRatio()
        if dpr < 0.1:
            dpr = 1.0
        lx_log = pos.x() - geo.x()
        ly_log = pos.y() - geo.y()
        lx_phys = _qround(lx_log * dpr)
        ly_phys = _qround(ly_log * dpr)
        pad_log = int(math.ceil((max(half, self._sample_size // 2) + 2) / dpr)) + 1
        rx = max(0, lx_log - pad_log)
        ry = max(0, ly_log - pad_log)
        rw = min(geo.width() - rx, (lx_log + pad_log + 1) - rx)
        rh = min(geo.height() - ry, (ly_log + pad_log + 1) - ry)
        if rw <= 0 or rh <= 0:
            return None
        try:
            pix = sc.grabWindow(cast(Any, 0), rx, ry, rw, rh)
            if pix is None or pix.isNull():
                return None
            img = pix.toImage().convertToFormat(QImage.Format.Format_RGB32)
            if img.isNull():
                return None
        except Exception:
            return None
        ox = max(0, min(img.width() - 1, lx_phys - _qround(rx * dpr)))
        oy = max(0, min(img.height() - 1, ly_phys - _qround(ry * dpr)))
        return img, ox, oy

    def _resolve_frame_at(self, pos: QPoint, half: int):
        """Sample frozen snapshot when frozen, live screen when unfrozen & supported."""
        if not self._frozen and self._live_capture_ok:
            initial, self._initial_patch = self._initial_patch, None
            if initial is not None and initial[0] == pos and initial[1] == half:
                return initial[2]
            live = self._resolve_live_at(pos, half)
            if live is not None:
                return live
        return self._resolve_shot_at(pos)

    def _sample_pos(self, pos: QPoint) -> tuple[int, int, int] | None:
        """Sample RGB (1×1 or averaged 3×3 / 5×5) at *pos* from live or frozen frame."""
        resolved = self._resolve_frame_at(pos, self._sample_size // 2)
        if resolved is None:
            return None
        img, lx, ly = resolved
        return self._average_from_image(img, lx, ly, self._sample_size)

    _POLL_KEYS: tuple[tuple[str, tuple[int, ...]], ...] = (
        ("1", (0x31, 0x61)),  # '1' / Numpad 1
        ("2", (0x32, 0x62)),  # '2' / Numpad 2
        ("3", (0x33, 0x63)),  # '3' / Numpad 3
        ("R", (0x52,)),       # 'R'
        ("H", (0x48,)),       # 'H'
        ("F", (0x46,)),       # 'F' toggle freeze / unfreeze
        ("C", (0x43,)),       # 'C' copy HEX
        ("X", (0x58,)),       # 'X' toggle FG / BG target slot
        ("LEFT", (0x25,)),
        ("UP", (0x26,)),
        ("RIGHT", (0x27,)),
        ("DOWN", (0x28,)),
    )

    @staticmethod
    def _use_hook_keyboard() -> bool:
        if not (_hook_dll and _hook_has_keyboard):
            return False
        fn = getattr(_hook_dll, "keyboard_hook_active", None)
        if not callable(fn):
            return False
        try:
            return bool(fn())
        except Exception:
            return False

    @classmethod
    def _is_vk_down(cls, vk: int) -> bool:
        if cls._use_hook_keyboard():
            try:
                return bool(_hook_dll.is_key_down(int(vk)))
            except Exception:
                pass
        try:
            return bool(win32api.GetAsyncKeyState(vk) & 0x8000)
        except Exception:
            return False

    @classmethod
    def _any_vk_down(cls, vks: tuple[int, ...]) -> bool:
        return any(cls._is_vk_down(vk) for vk in vks)

    @classmethod
    def _consume_hook_pressed(cls, vks: tuple[int, ...]) -> bool:
        if not cls._use_hook_keyboard():
            return False
        fired = False
        for vk in vks:
            try:
                if _hook_dll.consume_key_pressed(int(vk)):
                    fired = True
            except Exception:
                pass
        return fired

    def _seed_key_edges(self) -> None:
        """Record initial key state at start() so held keys don't misfire."""
        self._prev_key_down = {
            name: self._any_vk_down(vks) for name, vks in self._POLL_KEYS
        }

    def _consume_key_edges(self) -> None:
        """Poll radius, freeze, hint, copy, slot-toggle & nudge shortcuts."""
        use_hook = self._use_hook_keyboard()
        for name, vks in self._POLL_KEYS:
            if use_hook:
                triggered = self._consume_hook_pressed(vks)
                self._prev_key_down[name] = self._any_vk_down(vks)
            else:
                down = self._any_vk_down(vks)
                was_down = self._prev_key_down.get(name, False)
                self._prev_key_down[name] = down
                triggered = down and not was_down
            if triggered:
                if name == "1":
                    self.select_sample_size(1)
                elif name == "2":
                    self.select_sample_size(3)
                elif name == "3":
                    self.select_sample_size(5)
                elif name == "R":
                    self.cycle_sample_size()
                elif name == "H":
                    self.toggle_shortcuts_hint()
                elif name == "F":
                    self.toggle_freeze()
                elif name == "C":
                    self.copy_current_hex()
                elif name == "X":
                    self.toggle_target_slot()
                elif name == "LEFT":
                    self.nudge_sample(-1, 0)
                elif name == "RIGHT":
                    self.nudge_sample(1, 0)
                elif name == "UP":
                    self.nudge_sample(0, -1)
                elif name == "DOWN":
                    self.nudge_sample(0, 1)

    def _handle_left_pick(self, sample_pos: QPoint, ctrl_down: bool) -> bool:
        """Emit picked color; stay active in continuous mode when Ctrl is held.

        Returns ``True`` when the picker should exit immediately.
        """
        exact = self._sample_pos(sample_pos)
        r, g, b = exact if exact is not None else self._center_color
        target_slot = self._target_slot
        if not ctrl_down:
            # Qt delivers colorPicked synchronously. Remove the input surfaces
            # and reticle before rebuilding gradients or dispatching the write.
            self.stop()
        else:
            self._continuous_active = True
        self.colorPickedForSlot.emit(r, g, b, target_slot)
        self.colorPicked.emit(r, g, b)
        if ctrl_down:
            self._continuous_colors.append((r, g, b))
            self._last_tick_key = None
            self._sync_panel_size()
            self._watchdog.start()  # extend timeout across multi-pick sessions
            self.update()
            return False
        return True

    def _clamp_to_shots(self, pt: QPoint) -> QPoint:
        """Clamp *pt* inside the nearest captured screen when snapshots exist."""
        if self._captures.pending:
            self._captures.take(pt)
        if not self._shots:
            return pt
        for _s, _img, geo, _dpr in self._shots:
            if geo.contains(pt):
                return pt
        best_pt = pt
        best_dist2 = None
        for _s, _img, geo, _dpr in self._shots:
            cx = max(geo.left(), min(geo.right(), pt.x()))
            cy = max(geo.top(), min(geo.bottom(), pt.y()))
            d2 = (pt.x() - cx) ** 2 + (pt.y() - cy) ** 2
            if best_dist2 is None or d2 < best_dist2:
                best_dist2 = d2
                best_pt = QPoint(cx, cy)
        return best_pt

    def _slow_adjusted_point(self, raw_cursor: QPoint) -> QPoint:
        """Scale cursor delta by _SLOW_MODE_SCALE while Alt slow mode is held."""
        if (
            not self._slow_mode
            or self._slow_anchor_cursor is None
            or self._slow_anchor_sample is None
        ):
            return raw_cursor
        dx = raw_cursor.x() - self._slow_anchor_cursor.x()
        dy = raw_cursor.y() - self._slow_anchor_cursor.y()
        pt = QPoint(
            self._slow_anchor_sample.x() + round(dx * _SLOW_MODE_SCALE),
            self._slow_anchor_sample.y() + round(dy * _SLOW_MODE_SCALE),
        )
        return self._clamp_to_shots(pt)

    def _sampling_point(self, pos: QPoint) -> QPoint:
        base = self._slow_adjusted_point(pos)
        if self._shift_origin is not None:
            if self._shift_axis == 'X':
                return QPoint(base.x(), self._shift_origin.y())
            if self._shift_axis == 'Y':
                return QPoint(self._shift_origin.x(), base.y())
            return self._shift_origin
        return base

    def _tick(self):
        if not self._active:
            return

        # 1. Process mouse wheel delta from native hook
        if _hook_dll:
            try:
                wheel_raw = _hook_dll.get_wheel_delta()
                if wheel_raw != 0:
                    self._wheel_accumulator += wheel_raw
                    steps = int(self._wheel_accumulator / 120)
                    if steps != 0:
                        self._wheel_accumulator -= steps * 120
                        self.adjust_zoom(steps)
            except Exception:
                pass

        # 1b. Poll radius (1/2/3/R), freeze (F), hint (H), copy (C), slot (X) & nudge
        self._consume_key_edges()

        # 2. Check Space key: hold to hide reticle and cursor dot
        space_down = self._is_vk_down(win32con.VK_SPACE)
        if space_down != self._hide_reticle:
            self._hide_reticle = space_down
            if self._hide_reticle:
                self._dot.hide()
            else:
                self._dot.show()

        # 3. Check Alt key: hold for slow precision mouse movement (0.25x)
        raw_cursor = QCursor.pos()
        alt_down = self._is_vk_down(win32con.VK_MENU)
        if self._ignore_initial_alt:
            if not alt_down:
                self._ignore_initial_alt = False
            else:
                alt_down = False

        if alt_down:
            if not self._slow_mode:
                self._slow_mode = True
                self._slow_anchor_cursor = QPoint(raw_cursor)
                self._slow_anchor_sample = QPoint(self._active_sample_pos or raw_cursor)
        else:
            self._slow_mode = False
            self._slow_anchor_cursor = None
            self._slow_anchor_sample = None

        # 4. Check Shift key: hold to lock sampling axis (X or Y)
        shift_down = self._is_vk_down(win32con.VK_SHIFT)
        motion_pos = self._slow_adjusted_point(raw_cursor)
        if shift_down:
            if self._shift_origin is None:
                self._shift_origin = QPoint(motion_pos)
                self._shift_axis = None
            if self._shift_axis is None:
                dx = abs(motion_pos.x() - self._shift_origin.x())
                dy = abs(motion_pos.y() - self._shift_origin.y())
                if dx >= 3 or dy >= 3:
                    self._shift_axis = 'X' if dx >= dy else 'Y'
        else:
            self._shift_origin = None
            self._shift_axis = None

        # 4b. Check Ctrl key: hold for continuous multi-pick; release after >=1 pick to exit
        ctrl_down = self._is_vk_down(win32con.VK_CONTROL)
        self._ctrl_down = ctrl_down
        if self._continuous_active and not ctrl_down:
            self.stop()
            return

        # 5. Resolve sampling position
        sample_pos = self._sampling_point(raw_cursor)
        self._active_sample_pos = sample_pos
        self._cursor_pos = raw_cursor

        # 6. Check clicks & Escape (only Esc and Right-click cancel/exit)
        if _hook_dll and _hook_dll.left_clicked():
            if self._handle_left_pick(sample_pos, ctrl_down):
                return

        if _hook_dll and _hook_dll.right_clicked():
            self.stop()
            return

        if (
            self._consume_hook_pressed((win32con.VK_ESCAPE,))
            or self._is_vk_down(win32con.VK_ESCAPE)
        ):
            self.stop()
            return

        # 7. Sample pixels (live screen when unfrozen, frozen snapshot when frozen)
        try:
            now_mono = time.monotonic()
            copied_active = now_mono < self._copied_flash_until
            tick_key = (
                sample_pos.x(),
                sample_pos.y(),
                self._zoom,
                self._sample_size,
                self._frozen,
                self._slow_mode,
                self._shift_axis,
                self._hide_reticle,
                self._ctrl_down,
                len(self._continuous_colors),
                self._target_slot,
                copied_active,
            )
            live_refresh_due = (
                not self._frozen
                and self._live_capture_ok
                and (now_mono - self._last_live_capture_mono) >= _LIVE_IDLE_INTERVAL
            )
            if (
                tick_key == self._last_tick_key
                and self._magnifier_img is not None
                and not live_refresh_due
            ):
                return
            x, y = sample_pos.x(), sample_pos.y()
            half = self._radius
            resolved = self._resolve_frame_at(sample_pos, half)
            if resolved is None:
                return
            img, lx, ly = resolved
            if not self._frozen and self._live_capture_ok:
                self._last_live_capture_mono = now_mono
            self._magnifier_img = _extract_magnifier_image(img, lx, ly, half)
            self._pixel_grid = None
            avg = self._average_from_image(img, lx, ly, self._sample_size)
            self._center_color = avg if avg is not None else (0, 0, 0)
            self._last_tick_key = tick_key

            sc = QApplication.screenAt(sample_pos) or QApplication.primaryScreen()
            if sc is not None:
                pos = _compute_panel_pos(sample_pos, self.size(), sc.geometry(), offset=8)
            else:
                pos = QPoint(sample_pos.x() + 8, sample_pos.y() + 8)
            self.move(pos)
            if not self._hide_reticle:
                self._dot.follow(x, y)
            self.update()
        except Exception:
            pass

    def paintEvent(self, ev):
        self._captures.painted()
        if self._magnifier_img is None and self._pixel_grid is None:
            return
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w, h = self.width(), self.height()
            panel_rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
            p.setPen(QPen(QColor(90, 90, 90, 60), 1.0))
            p.setBrush(QBrush(QColor(40, 40, 40, 240)))
            p.drawRoundedRect(panel_rect, _BR, _BR)

            # Viewport for the magnified grid is fixed to _GRID_PX × _GRID_PX
            cell = self._zoom
            mr = QRect(_PAD, _PAD, _GRID_PX, _GRID_PX)
            cx_ = mr.x() + _GRID_PX // 2
            cy_ = mr.y() + _GRID_PX // 2

            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            p.setClipRect(mr)
            p.setPen(Qt.PenStyle.NoPen)
            center_left = cx_ - cell // 2
            center_top = cy_ - cell // 2
            if self._magnifier_img is not None:
                side = self._magnifier_img.width()
                half = side // 2
                target_rect = QRect(
                    center_left - half * cell,
                    center_top - half * cell,
                    side * cell,
                    side * cell,
                )
                p.drawImage(target_rect, self._magnifier_img)
            else:
                half = len(self._pixel_grid) // 2
                for ri, row in enumerate(self._pixel_grid):
                    dy = ri - half
                    for ci, (r_, g_, b_) in enumerate(row):
                        dx = ci - half
                        p.setBrush(QBrush(QColor(r_, g_, b_)))
                        p.drawRect(center_left + dx * cell, center_top + dy * cell, cell, cell)

            # Dashed sampling box when averaging 3×3 or 5×5
            if self._sample_size > 1 and not self._hide_reticle:
                box_half = self._sample_size // 2
                bx = center_left - box_half * cell
                by = center_top - box_half * cell
                bw = self._sample_size * cell - 1
                bh = self._sample_size * cell - 1
                p.setBrush(Qt.BrushStyle.NoBrush)
                outer_pen = QPen(QColor(0, 0, 0, 180), 1)
                outer_pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(outer_pen)
                p.drawRect(bx - 1, by - 1, bw + 2, bh + 2)
                inner_pen = QPen(QColor(255, 255, 255, 235), 1)
                inner_pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(inner_pen)
                p.drawRect(bx, by, bw, bh)
            p.restore()

            # Viewport subtle inner border
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setPen(QPen(QColor(90, 90, 90, 60), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(mr.adjusted(0, 0, -1, -1))
            p.restore()

            # Crosshair (hidden if Space is held) — perfectly stable at center (cx_, cy_)
            if not self._hide_reticle:
                cl = 4 if self._sample_size > 1 else 6
                for co, pw in [(QColor(0, 0, 0, 140), 3), (QColor(255, 255, 255, 220), 1)]:
                    p.setPen(QPen(co, pw))
                    p.drawLine(cx_, cy_ - cl, cx_, cy_ + cl)
                    p.drawLine(cx_ - cl, cy_, cx_ + cl, cy_)

            r_, g_, b_ = self._center_color
            pry = _PAD + mr.height() + _PAD
            pr = QRectF(_PAD + 0.5, pry + 0.5, _PREVIEW - 1.0, _PREVIEW - 1.0)
            if self._ref_color is not None:
                circle_path = QPainterPath()
                circle_path.addEllipse(pr)
                p.save()
                p.setClipPath(circle_path)
                p.setPen(Qt.PenStyle.NoPen)
                mid_x = pr.center().x()
                p.setBrush(QBrush(QColor(*self._ref_color)))
                p.drawRect(QRectF(pr.left(), pr.top(), pr.width() / 2.0, pr.height()))
                p.setBrush(QBrush(QColor(r_, g_, b_)))
                p.drawRect(QRectF(mid_x, pr.top(), pr.width() / 2.0 + 1.0, pr.height()))
                p.setPen(QPen(QColor(0, 0, 0, 90), 1.0))
                p.drawLine(QPoint(round(mid_x), round(pr.top())), QPoint(round(mid_x), round(pr.bottom())))
                p.restore()
                p.setPen(QPen(QColor(80, 80, 80), 1.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(pr)
            else:
                p.setPen(QPen(QColor(80, 80, 80), 1.0))
                p.setBrush(QBrush(QColor(r_, g_, b_)))
                p.drawEllipse(pr)

            # Zoom + sampling size text next to preview circle
            f = p.font()
            f.setPointSize(7)
            f.setBold(True)
            p.setFont(f)
            p.setPen(QPen(QColor(180, 180, 180)))
            zoom_text = f"{self._zoom}×"
            p.drawText(_PAD + _PREVIEW + 8, pry + 12, zoom_text)
            zoom_w = p.fontMetrics().horizontalAdvance(zoom_text)

            f_rad = p.font()
            f_rad.setPointSize(6)
            f_rad.setBold(self._sample_size > 1)
            p.setFont(f_rad)
            p.setPen(QPen(QColor(130, 210, 255) if self._sample_size > 1 else QColor(145, 145, 145)))
            p.drawText(
                _PAD + _PREVIEW + 8 + zoom_w + 4,
                pry + 12,
                f"{self._sample_size}×{self._sample_size}",
            )

            # Interactive state indicator badge (all localized)
            f_status = p.font()
            f_status.setPointSize(6)
            f_status.setBold(False)
            p.setFont(f_status)
            if time.monotonic() < self._copied_flash_until:
                p.setPen(QPen(QColor(95, 220, 165)))
                p.drawText(_PAD + _PREVIEW + 8, pry + 25, i18n.tr("已复制"))
            elif self._slow_mode:
                p.setPen(QPen(QColor(180, 165, 255)))
                p.drawText(_PAD + _PREVIEW + 8, pry + 25, i18n.tr("精细模式"))
            elif self._shift_axis == 'X':
                p.setPen(QPen(QColor(130, 220, 130)))
                p.drawText(_PAD + _PREVIEW + 8, pry + 25, i18n.tr("水平锁定"))
            elif self._shift_axis == 'Y':
                p.setPen(QPen(QColor(130, 220, 130)))
                p.drawText(_PAD + _PREVIEW + 8, pry + 25, i18n.tr("垂直锁定"))
            elif self._hide_reticle:
                p.setPen(QPen(QColor(255, 215, 100)))
                p.drawText(_PAD + _PREVIEW + 8, pry + 25, i18n.tr("隐藏准星"))
            elif self._frozen:
                p.setPen(QPen(QColor(100, 200, 255)))
                p.drawText(_PAD + _PREVIEW + 8, pry + 25, i18n.tr("画面冻结"))
            elif self._continuous_active or self._ctrl_down:
                p.setPen(QPen(QColor(255, 175, 110)))
                p.drawText(_PAD + _PREVIEW + 8, pry + 25, i18n.tr("连取中"))
            elif self._target_slot == "bg":
                p.setPen(QPen(QColor(255, 195, 110)))
                p.drawText(_PAD + _PREVIEW + 8, pry + 25, "BG")

            # Hex and RGB values
            f_val = p.font()
            f_val.setPointSize(6)
            f_val.setBold(False)
            p.setFont(f_val)
            tx, ty = _PAD, pry + _PREVIEW + 4
            p.setPen(QPen(QColor(220, 220, 220)))
            p.drawText(tx, ty + 8, f"#{r_:02X}{g_:02X}{b_:02X}")
            p.setPen(QPen(QColor(160, 160, 160)))
            p.drawText(tx, ty + 18, f"{r_}, {g_}, {b_}")
            if self._target_slot == "bg":
                f_slot = p.font()
                f_slot.setPointSize(6)
                f_slot.setBold(True)
                p.setFont(f_slot)
                p.setPen(QPen(QColor(255, 195, 110)))
                p.drawText(
                    QRectF(_PAD, ty, w - _PAD * 2, 18),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    "BG",
                )

            # Continuous pick swatch strip at bottom
            if self._continuous_colors:
                strip_y = self._panel_h - 1
                p.setPen(QPen(QColor(90, 90, 90, 120), 1.0))
                p.drawLine(_PAD, strip_y, w - _PAD, strip_y)
                recent = self._continuous_colors[-_CONT_MAX_DOTS:]
                dot_sz = 9
                dot_y = strip_y + 4
                for idx, (cr, cg, cb) in enumerate(recent):
                    dx = _PAD + idx * (dot_sz + 3)
                    p.setPen(QPen(QColor(200, 200, 200, 140), 1.0))
                    p.setBrush(QBrush(QColor(cr, cg, cb)))
                    p.drawRoundedRect(QRectF(dx + 0.5, dot_y + 0.5, dot_sz - 1.0, dot_sz - 1.0), 2.0, 2.0)
                cnt_text = f"×{len(self._continuous_colors)}"
                p.setPen(QPen(QColor(200, 200, 200)))
                p.drawText(
                    QRectF(_PAD, strip_y + 2, w - _PAD * 2, _CONT_STRIP_H - 3),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    cnt_text,
                )
        finally:
            p.end()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            pos = self._sampling_point(ev.globalPosition().toPoint())
            ctrl_down = bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier) or self._ctrl_down
            self._handle_left_pick(pos, ctrl_down)
        elif ev.button() == Qt.MouseButton.RightButton:
            self.stop()
        ev.accept()

    def wheelEvent(self, ev):
        delta = ev.angleDelta().y()
        if delta != 0:
            self._wheel_accumulator += delta
            steps = int(self._wheel_accumulator / 120)
            if steps != 0:
                self._wheel_accumulator -= steps * 120
                self.adjust_zoom(steps)
        ev.accept()

    def keyPressEvent(self, ev):
        key = ev.key()
        if key == Qt.Key.Key_Escape:
            self.stop()
        elif key == Qt.Key.Key_1:
            self.select_sample_size(1)
        elif key == Qt.Key.Key_2:
            self.select_sample_size(3)
        elif key == Qt.Key.Key_3:
            self.select_sample_size(5)
        elif key == Qt.Key.Key_R:
            self.cycle_sample_size()
        elif key == Qt.Key.Key_H:
            self.toggle_shortcuts_hint()
        elif key == Qt.Key.Key_F:
            self.toggle_freeze()
        elif key == Qt.Key.Key_C:
            self.copy_current_hex()
        elif key == Qt.Key.Key_X:
            self.toggle_target_slot()
        elif key == Qt.Key.Key_Left:
            self.nudge_sample(-1, 0)
        elif key == Qt.Key.Key_Right:
            self.nudge_sample(1, 0)
        elif key == Qt.Key.Key_Up:
            self.nudge_sample(0, -1)
        elif key == Qt.Key.Key_Down:
            self.nudge_sample(0, 1)
        ev.accept()
