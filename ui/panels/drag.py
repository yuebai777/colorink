"""Drag handles: the grip strip above a panel, and the drop hint.

Only built when the user turns rearranging on — with it off the window is
byte-for-byte the classic layout, which is the whole reason the panel host
mounts bare widgets by default.

The widgets here are deliberately dumb: the grip knows which panel it
carries and how to start a drag, the frame keeps a panel and its grip
together, and *where a drop would land* is decided by ui/panels/rearrange
(pure data). Nothing here computes an arrangement.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING
import weakref

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QMimeData,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QDrag,
    QFont,
    QPainter,
    QPainterPath,
    QPalette,
    QPixmap,
)
from PyQt6.QtWidgets import QApplication, QStackedWidget, QVBoxLayout, QWidget

from core import i18n
from ui.panels.edit_controls import EditButton, module_label, on_language_change
from ui.theme_contrast import derive_chrome_palette
from ui.widgets.face_buttons import FaceButtons
from ui.widgets.title_bar import PanelGripsButton

if TYPE_CHECKING:
    from ui.panels.host import PanelHost

#: Payload of a panel drag: the panel id, UTF-8.
PANEL_MIME = "application/x-colorink-panel"

# Refcounted active-drag tracker so external observers (e.g. stroke-committed
# color history) never mistake a grip reorder or floating-window move for
# a brush stroke when released over the drawing canvas.
_ACTIVE_PANEL_DRAG_COUNT = 0
_ACTIVE_PANEL_QDRAG_STACK: list[str] = []
_DRAG_CHANGE_LISTENERS: list[weakref.ref] = []


def on_panel_drag_change(callback) -> None:
    """Subscribe to panel QDrag start/end transitions (weakly held, auto-pruned)."""
    ref = (
        weakref.WeakMethod(callback)
        if getattr(callback, "__self__", None) is not None
        else weakref.ref(callback)
    )
    _DRAG_CHANGE_LISTENERS.append(ref)


def active_panel_qdrag() -> str | None:
    """Panel id currently carried by a native panel/library QDrag, or None."""
    return _ACTIVE_PANEL_QDRAG_STACK[-1] if _ACTIVE_PANEL_QDRAG_STACK else None


def _notify_panel_drag_change(active: bool) -> None:
    alive: list[weakref.ref] = []
    for ref in list(_DRAG_CHANGE_LISTENERS):
        cb = ref()
        if cb is None:
            continue
        alive.append(ref)
        try:
            cb(active)
        except RuntimeError:
            pass
    _DRAG_CHANGE_LISTENERS[:] = alive


def _begin_panel_drag(panel_id: str | None = None) -> None:
    global _ACTIVE_PANEL_DRAG_COUNT
    _ACTIVE_PANEL_DRAG_COUNT += 1
    if panel_id:
        _ACTIVE_PANEL_QDRAG_STACK.append(str(panel_id))
        _notify_panel_drag_change(True)


def _end_panel_drag(panel_id: str | None = None) -> None:
    global _ACTIVE_PANEL_DRAG_COUNT
    _ACTIVE_PANEL_DRAG_COUNT = max(0, _ACTIVE_PANEL_DRAG_COUNT - 1)
    if panel_id:
        pid = str(panel_id)
        for i in range(len(_ACTIVE_PANEL_QDRAG_STACK) - 1, -1, -1):
            if _ACTIVE_PANEL_QDRAG_STACK[i] == pid:
                _ACTIVE_PANEL_QDRAG_STACK.pop(i)
                break
        _notify_panel_drag_change(bool(_ACTIVE_PANEL_QDRAG_STACK))
    elif _ACTIVE_PANEL_DRAG_COUNT == 0:
        _ACTIVE_PANEL_QDRAG_STACK.clear()
        _notify_panel_drag_change(False)


def is_panel_drag_active() -> bool:
    """Return True while any panel grip reorder or floating-window move is active."""
    return _ACTIVE_PANEL_DRAG_COUNT > 0


@dataclass
class LibraryDrag:
    """The native drop records a destination; the source commits after exec()."""

    panel_id: str
    hosts: tuple[PanelHost, ...]
    host_drop: tuple[PanelHost, str, str] | None = None
    picker_zone: str | None = None
    member_source: QWidget | None = None  # a local face row, never a floating transfer


_library_drag: LibraryDrag | None = None


def active_library_drag() -> LibraryDrag | None:
    return _library_drag


@contextmanager
def library_drag(panel_id: str, hosts: tuple[PanelHost, ...]):
    # Only a local library gesture may introduce an unmounted panel. An
    # ordinary panel MIME payload alone must not bypass host ownership.
    global _library_drag
    previous = _library_drag
    _library_drag = LibraryDrag(panel_id, hosts)
    _begin_panel_drag(panel_id=panel_id)
    try:
        yield _library_drag
    finally:
        _library_drag = previous
        _end_panel_drag(panel_id=panel_id)
        for host in hosts:
            host.clear_drop_hint()


# The ToParent variants are needed for Qt bookkeeping (a panel that is
# shown while its window is still hidden reports ShowToParent, not Show),
# but they must not blindly re-show the holder: when an ancestor hides, the
# panel's own isHidden() is still False, and mirroring that would pop an
# owned, already-hidden Tool window straight back onto the screen.
_VISIBILITY_EVENTS = (
    QEvent.Type.Show, QEvent.Type.Hide,
    QEvent.Type.ShowToParent, QEvent.Type.HideToParent,
)


class PanelTitleBar(QWidget):
    """The strip you grab to move a panel.

    Deliberately thin: it is chrome the classic layout never had, so every
    pixel it takes is a pixel the sliders lose.

    Module grips reorder through QDrag. Only a drop target can change the
    layout; dropping outside or pressing Escape leaves the module in place.
    A floating window's outer title moves the existing window instead.
    """

    HEIGHT = 16
    EDGE_SLACK = 4  # Keep the top resize strip free even over the button.
    FLOATING_HEIGHT = PanelGripsButton.BASE_SIZE + EDGE_SLACK
    _BUTTON_WIDTH = 16
    _MIN_TITLE_WIDTH = 35  # OKLCh at the standard 11px title font, plus room to drag.

    #: Legacy signal; grip gestures no longer request a new window.
    float_requested = pyqtSignal(str)
    #: Floating: the × was pressed.
    close_requested = pyqtSignal(str)
    #: Floating: the pin was flipped — (panel id, stay on top).
    pin_toggled = pyqtSignal(str, bool)
    #: Floating: a window move finished at this global position.
    dropped_at = pyqtSignal(object)
    #: Floating: the window is being dragged past this global position.
    moving_at = pyqtSignal(object)
    #: Double-click on a floating title requests docking.
    toggled = pyqtSignal(str)
    #: Right click — (panel id, global position) for the panel menu.
    menu_requested = pyqtSignal(str, object)
    #: Floating title-bar left icon — (panel id, global position) for options.
    dropdown_requested = pyqtSignal(str, object)

    def __init__(self, panel_id: str, title: str, parent=None, *,
                 closable: bool = False, moves_window: bool = False,
                 pinnable: bool = False, height: int | None = None):
        super().__init__(parent)
        self.panel_id = panel_id
        self.title = title
        self.closable = closable
        self.pinnable = pinnable
        self.moves_window = moves_window
        self.pinned = True
        self.setFixedHeight(int(height or self.HEIGHT))
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._edit_buttons = ()
        self._editing = False
        if self.moves_window:
            self.btn_panels = PanelGripsButton(self)
            self._workspace_size = PanelGripsButton.BASE_SIZE
            self.face_buttons = FaceButtons(self)
        on_language_change(self._retranslate)
        self._retranslate()
        self._press = None
        self._window_offset = None
        self._window_move_tracked = False
        self._base_height = int(height or self.HEIGHT)
        self._chrome = None
        # The bar's background carries opacity; it can only show through if
        # this widget is translucent itself, otherwise it composites over a
        # black base and "opacity down" turns into "black bar".
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)

    def workspace_panel_id(self) -> str:
        return self.panel_id

    def set_title(self, title: str) -> None:
        self.title = title
        self._retranslate()

    def _retranslate(self) -> None:
        name = module_label(self.panel_id, self.title) if self._editing else self.title
        self.setAccessibleName(name)
        en = i18n.get_language() == i18n.LANG_EN
        if self.moves_window:
            self.btn_panels.setAccessibleName(i18n.tr("编辑工作区"))
            self.btn_panels.setToolTip(i18n.tr("编辑工作区：添加模块、拖动布局或切换预设"))
            hint = ("Menu at left; drag to move, pin toggles always-on-top, double-click to dock" if en
                    else "左上角菜单；拖动移动窗口，图钉仅切换置顶，双击收回")
        else:
            hint = ("Drag to reorder, right-click for options" if en
                    else "拖动可重新排列，右键有更多操作")
        self.setToolTip(f"{name} — {hint}")
        for button in self._edit_buttons:
            button.retranslate(name)
        self.update()

    def set_edit_controls(self, enabled: bool) -> None:
        if self._editing == enabled:
            return
        self._editing = enabled
        if enabled and not self._edit_buttons:
            self._edit_buttons = (EditButton(self, hide=False), EditButton(self, hide=True))
        self._position_buttons()
        for button in self._edit_buttons:
            button.setVisible(enabled)
        self._retranslate()

    @classmethod
    def workspace_button_size(cls, scale, ratio, base=PanelGripsButton.BASE_SIZE) -> int:
        # Leave the floating resize strip intact even at small UI scales.
        available = round(cls.FLOATING_HEIGHT * scale) - cls.EDGE_SLACK
        return max(8, min(round(base * scale / ratio), available))

    def _position_buttons(self) -> None:
        top = self.EDGE_SLACK if self.moves_window else 0
        height = self.height() - top
        right = self.width() - self.pin_rect().width() - self.close_rect().width() - 2
        width = max(self._BUTTON_WIDTH, min(24, height + 2, self.width() // 8))
        if self.moves_window:
            # Fit all three actions even at 120px without shrinking the pin,
            # close or menu targets, or shifting the entry when grips toggle.
            left = self.dropdown_rect().width()
            space = max(12, (right - left - self._MIN_TITLE_WIDTH) // 3)
            width = min(width, space)
            side = min(height, self._workspace_size)
            y = max(top, (self.height() - side) // 2)
            self.btn_panels.setGeometry(left, y, min(space, side), side)
            self.position_face_buttons()
        if not self._editing:
            return
        for button in reversed(self._edit_buttons):
            right -= width
            button.setGeometry(right, top, width, height)

    def position_face_buttons(self):
        strip = self.face_buttons
        entry = self.btn_panels.geometry()
        left = entry.right() + 3
        right = self.width() - self.pin_rect().width() - self.close_rect().width()
        free = right - left - (2 * self._BUTTON_WIDTH if self._editing else 0)
        keep = min(self._MIN_TITLE_WIDTH, max(0, free - entry.height() - 2))
        width = max(0, min(free - keep, strip.sizeHint().width()))
        strip.setGeometry(left, entry.top(), width, entry.height())
        strip.ink = self.grip_ink()
        strip.arrange()
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_buttons()

    def _grip_label(self, metrics, width: int) -> str:
        name = self.accessibleName()
        # Drop a descriptive suffix before losing the color space itself.
        if name.startswith(self.title + " ") and metrics.horizontalAdvance(name) > width:
            name = self.title
        if metrics.horizontalAdvance(name) <= width:
            return name
        return metrics.elidedText(name, Qt.TextElideMode.ElideRight, max(0, width))

    def grip_ink(self) -> QColor:
        if self._chrome and self._chrome.bar_text:
            return QColor(self._chrome.bar_text)
        return self.palette().color(QPalette.ColorRole.WindowText)

    def apply_chrome(self, chrome) -> None:
        """Wear the window theme: title band, text colour, divider, scale, gap.

        Without this a grip paints a guess from the palette, which is how it
        ends up being the only thing in the window that did not change when
        the user switched themes.
        """
        self._chrome = chrome
        frame = self.parentWidget()
        if chrome is not None and frame is not None and frame.layout() is not None:
            # The grip must not sit on top of the sliders it labels.
            frame.layout().setSpacing(int(chrome.grip_gap))
        if chrome is not None and chrome.scale:
            self.setFixedHeight(max(12, int(round(self._base_height
                                                  * chrome.scale))))
        if self.moves_window:
            owner_bar = getattr(self.window().parentWidget(), "title_bar", None)
            entry = getattr(owner_bar, "btn_panels", None)
            scale = chrome.scale if chrome else 1.0
            self._workspace_size = (entry.width() if isinstance(entry, PanelGripsButton)
                                    else self.workspace_button_size(scale, self.devicePixelRatioF()))
            self._position_buttons()
            if chrome and chrome.bar_bg:
                palette = derive_chrome_palette(chrome.bar_bg, chrome.bar_bg, chrome.border_color)
                self.btn_panels.set_workspace_style(self.grip_ink(), palette["bar_accent"],
                                                    palette["bar_accent_bg"], palette["bar_hover_bg"])
            else:
                self.btn_panels.set_workspace_style(self.grip_ink())
        for button in self._edit_buttons:
            button.update()
        self.update()

    def dropdown_rect(self) -> QRect:
        """The clickable left icon on a floating title bar."""
        if not self.moves_window:
            return QRect()
        return QRect(0, 0, 15, self.height())

    def title_rect(self) -> QRect:
        """Leave the title and its drag area between the live controls."""
        left = self.btn_panels.geometry().right() + 1 if self.moves_window else 14
        if self.moves_window and not self.face_buttons.isHidden():
            left = self.face_buttons.geometry().right() + 1
        right = self.width() - (self.pin_rect().width() + self.close_rect().width() or 4)
        if self._editing:
            right = self._edit_buttons[0].x()
        if self.moves_window:
            gap = max(0, min(2, (right - left - self._MIN_TITLE_WIDTH) // 2))
            left += gap
            right -= gap
        elif self._editing:
            right -= 2
        return QRect(left, 0, max(0, right - left), self.height())

    def close_rect(self) -> QRect:
        """Where the × is, or an empty rect when there is none."""
        if not self.closable:
            return QRect()
        return QRect(max(0, self.width() - self._BUTTON_WIDTH), 0,
                     self._BUTTON_WIDTH, self.height())

    def pin_rect(self) -> QRect:
        """Where the pin is, or an empty rect when there is none."""
        if not self.pinnable:
            return QRect()
        offset = self._BUTTON_WIDTH * 2 if self.closable else self._BUTTON_WIDTH
        return QRect(max(0, self.width() - offset), 0,
                     self._BUTTON_WIDTH, self.height())

    def set_pinned(self, pinned: bool) -> None:
        self.pinned = bool(pinned)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(0, self.HEIGHT)

    def mime_data(self) -> QMimeData:
        """What a drag from this grip carries."""
        data = QMimeData()
        data.setData(PANEL_MIME, self.panel_id.encode("utf-8"))
        return data

    # ── dragging ─────────────────────────────────────────────────────────

    def _on_window_edge(self, point) -> bool:
        """True when this press is really aimed at the window's border.

        The strip runs edge to edge so it lines up with the frame; that puts
        it on top of the resize border, so the outermost pixels have to go
        back to the window or a flush title bar could never be resized.
        """
        if not self.moves_window:
            return False
        return (point.x() < self.EDGE_SLACK
                or point.x() >= self.width() - self.EDGE_SLACK
                or point.y() < self.EDGE_SLACK)

    def mousePressEvent(self, event):
        parent = self.parentWidget()
        if (isinstance(parent, PanelHolder) and parent.panel() is None
                and not (self.moves_window and getattr(parent, '_draft_hint', None))):
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position().toPoint()
        if self._on_window_edge(point):
            event.ignore()
            return
        if self.dropdown_rect().contains(point):
            self._press = None
            self.dropdown_requested.emit(
                self.panel_id, self.mapToGlobal(point))
            return
        if self.close_rect().contains(point):
            self._press = None
            self.close_requested.emit(self.panel_id)
            return
        if self.pin_rect().contains(point):
            self._press = None
            self.set_pinned(not self.pinned)
            self.pin_toggled.emit(self.panel_id, self.pinned)
            return
        self._press = point
        if self.moves_window:
            window = self.window()
            self._window_offset = (event.globalPosition().toPoint()
                                   - window.frameGeometry().topLeft())
            if not self._window_move_tracked:
                self._window_move_tracked = True
                _begin_panel_drag()

    def mouseMoveEvent(self, event):
        parent = self.parentWidget()
        if (isinstance(parent, PanelHolder) and parent.panel() is None
                and not (self.moves_window and getattr(parent, '_draft_hint', None))):
            self._press = None
            return
        if self._press is None:
            return
        if self.moves_window:
            if self._window_offset is not None:
                point = event.globalPosition().toPoint()
                self.window().move(point - self._window_offset)
                self.moving_at.emit(point)
            return
        moved = (event.position().toPoint() - self._press).manhattanLength()
        if moved < QApplication.startDragDistance():
            return
        grab = self._press
        self._press = None
        drag = QDrag(self)
        drag.setMimeData(self.mime_data())
        self._dress_drag(drag, grab)

        # The target owns the move. It can also retire the source grip during
        # exec(), so don't address the grip or schedule a callback afterwards.
        drag_pid = self.panel_id
        _begin_panel_drag(panel_id=drag_pid)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            _end_panel_drag(panel_id=drag_pid)

    def _dress_drag(self, drag, grab: QPoint) -> None:
        """Suppress Qt's opaque drag box; hosts show the drop indicators."""
        _ = grab
        try:
            pixmap = QPixmap(1, 1)
            pixmap.fill(Qt.GlobalColor.transparent)
            drag.setPixmap(pixmap)
            drag.setHotSpot(QPoint(0, 0))
        except (RuntimeError, AttributeError, ValueError):
            return

    def mouseReleaseEvent(self, event):
        was_moving = self._press is not None and self.moves_window
        self._press = None
        self._window_offset = None
        if self._window_move_tracked:
            self._window_move_tracked = False
            _end_panel_drag()
        if was_moving:
            self.dropped_at.emit(event.globalPosition().toPoint())

    def cancel_drag(self) -> None:
        """Abort any in-progress title-bar drag without emitting drop signals."""
        self._press = None
        self._window_offset = None
        if self._window_move_tracked:
            self._window_move_tracked = False
            _end_panel_drag()

    def hideEvent(self, event):
        self.cancel_drag()
        super().hideEvent(event)

    def contextMenuEvent(self, event):
        self.menu_requested.emit(self.panel_id, event.globalPos())

    def mouseDoubleClickEvent(self, event):
        """Only an existing window's title can be double-clicked to dock."""
        if not self.moves_window or event.button() != Qt.MouseButton.LeftButton:
            return
        parent = self.parentWidget()
        if (isinstance(parent, PanelHolder) and parent.panel() is None
                and not (self.moves_window and getattr(parent, '_draft_hint', None))):
            return
        point = event.position().toPoint()
        if self.title_rect().contains(point) and not self._on_window_edge(point):
            self.toggled.emit(self.panel_id)

    def _finish_reorder_drag(self, action) -> None:
        """Compatibility hook for old drag probes; no source-side fallback."""

    def paintEvent(self, event):
        painter = QPainter(self)
        chrome = self._chrome
        ink = self.grip_ink()
        if chrome and chrome.bar_bg:
            bar = QColor(chrome.bar_bg)
            if chrome.opacity < 1.0:
                bar.setAlphaF(max(0.0, chrome.opacity))
            painter.fillRect(self.rect(), bar)
        else:
            painter.fillRect(self.rect(),
                             QColor(ink.red(), ink.green(), ink.blue(), 18))
        if chrome and chrome.divider_width > 0 and chrome.divider_color:
            div = QColor(chrome.divider_color)
            if chrome.opacity < 1.0:
                div.setAlphaF(max(0.0, chrome.opacity))
            painter.fillRect(0, self.height() - chrome.divider_width,
                             self.width(), chrome.divider_width, div)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ink.red(), ink.green(), ink.blue(), 110))
        if self.moves_window:
            # Floating window: the left icon is the options dropdown.
            cx = 7
            cy = self.height() // 2
            painter.setPen(QColor(ink.red(), ink.green(), ink.blue(), 170))
            painter.drawLine(cx - 3, cy - 1, cx, cy + 2)
            painter.drawLine(cx, cy + 2, cx + 3, cy - 1)
        else:
            top = self.height() // 2 - 4
            for row in range(3):
                for col in range(2):
                    painter.drawRect(4 + col * 3, top + row * 3, 2, 2)
        painter.setPen(QColor(ink.red(), ink.green(), ink.blue(), 220)
                       if chrome and chrome.bar_text
                       else QColor(ink.red(), ink.green(), ink.blue(), 165))
        font = painter.font()
        if chrome and chrome.font_size:
            font.setPixelSize(max(6, int(chrome.font_size)))
        else:
            font.setPointSizeF(max(6.0, font.pointSizeF() - 1.5))
        painter.setFont(font)
        title = self.title_rect()
        text = self._grip_label(painter.fontMetrics(), title.width())
        painter.drawText(title,
                         int(Qt.AlignmentFlag.AlignVCenter
                             | Qt.AlignmentFlag.AlignLeft),
                         text)
        pin = self.pin_rect()
        if not pin.isEmpty():
            # Filled when it stays on top, hollow when it may go behind.
            alpha = 200 if self.pinned else 90
            painter.setPen(QColor(ink.red(), ink.green(), ink.blue(), alpha))
            painter.setBrush(QColor(ink.red(), ink.green(), ink.blue(),
                                    alpha if self.pinned else 0))
            head = pin.adjusted(5, 4, -5, -7)
            painter.drawRect(head)
            middle = head.center().x()
            painter.drawLine(middle, head.bottom(), middle, pin.bottom() - 3)
        close = self.close_rect()
        if not close.isEmpty():
            painter.setPen(QColor(ink.red(), ink.green(), ink.blue(), 190))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            box = close.adjusted(5, 6, -5, -6)
            painter.drawLine(box.topLeft(), box.bottomRight())
            painter.drawLine(box.topRight(), box.bottomLeft())
        painter.end()


class PanelHolder:
    """Shared "this widget carries one panel" behaviour.

    Both the docked frame and the floating window hold a panel and have to
    follow it when it is shown or hidden. Sharing one implementation is not
    just tidiness — the two hand panels back and forth, and a holder that
    trusts identity alone would refuse to re-adopt a panel it still lists as
    its own but no longer parents. The panel then sits parentless and
    hidden, and nothing in the UI can bring it back.
    """

    def panel(self):
        return getattr(self, "_panel", None)

    @property
    def fill_holder(self) -> bool:
        panel = getattr(self, "_panel", None)
        return bool(panel is not None and getattr(panel, "fill_holder", False))

    def set_panel(self, widget) -> None:
        """Adopt *widget* and mirror its visibility from now on.

        Exactly one holder owns a panel at a time. A holder that keeps
        mirroring a panel it no longer parents follows it into visibility —
        and since being detached made it a top-level widget, that shows up
        as a stray empty window next to the real one.
        """
        previous = widget.parent()
        if isinstance(previous, PanelHolder) and previous is not self:
            previous.take_panel()
        current = getattr(self, "_panel", None)
        if current is not None and current is not widget:
            self.take_panel()
        if widget.parent() is not self._panel_layout().parentWidget():
            widget.removeEventFilter(self)
            widget.installEventFilter(self)
            self._panel_layout().addWidget(widget)
        self._panel = widget
        self._ensure_bottom_stretch()
        # Read the flag only after re-parenting: setParent(None) marks a
        # widget hidden in passing, and adopting it clears that again.
        # Never show an unparented non-window holder (or one whose PanelHost
        # is still assembling the layout): showing a parentless PanelFrame
        # allocates an OS top-level window at top-left; PanelHost settles
        # frame visibility right after layout attachment.
        if widget.isHidden():
            self.setVisible(False)
        elif not getattr(self, "_suppress_auto_show", False) and (
            self.isWindow()
            or (self.parentWidget() is not None and not self._host_is_mounting())
        ):
            self.setVisible(True)

    def _ensure_bottom_stretch(self) -> None:
        """Park leftover holder height below the panel, not in the middle.

        A tab page is sized as tall as the *tallest* page; a page holding one
        short panel would otherwise centre it in all that spare room. One
        bottom stretch keeps it glued to the tab strip / title bar.
        """
        box = self._panel_layout()
        if box is None:
            return
        # A wheel/LAB page opts into filling its holder. Everywhere else the
        # content is content-sized and must stay top-anchored.
        panel = getattr(self, "_panel", None)
        if panel is not None and getattr(panel, "fill_holder", False):
            box.setAlignment(Qt.AlignmentFlag(0))
            for i in reversed(range(box.count())):
                item = box.itemAt(i)
                if item is not None and item.spacerItem() is not None:
                    box.takeAt(i)
            box.setStretchFactor(panel, 1)
            return
        # Alignment keeps the content top-anchored even if the stretch below it
        # is ever removed by another pass.
        box.setAlignment(Qt.AlignmentFlag.AlignTop)
        if panel is not None:
            box.setStretchFactor(panel, 0)
        if box.count() and box.itemAt(box.count() - 1).spacerItem() is not None:
            return
        box.addStretch(1)

    def _panel_layout(self):
        """Where the panel goes. Holders with chrome of their own override it."""
        return self.layout()

    def take_panel(self):
        """Hand the panel back, leaving this holder empty."""
        widget = getattr(self, "_panel", None)
        if widget is not None:
            widget.removeEventFilter(self)
            widget.hide()
            self._panel_layout().removeWidget(widget)
            widget.setParent(None)
            self._panel = None
        self.setVisible(False)
        return widget

    def _tab_page_widget(self):
        """The QStackedWidget page this holder sits in, or None."""
        node = self
        while node is not None and node.parentWidget() is not None:
            parent = node.parentWidget()
            if isinstance(parent, QStackedWidget):
                return node
            node = parent
        return None

    def _in_non_current_tab_page(self) -> bool:
        """True when this holder sits inside a tab page that is not shown.

        On every refresh the visibility loop re-shows each slider container
        (`setVisible(True)`) even when its page is not the current one; the
        panel then gets a ShowToParent while the holder is still explicitly
        hidden by the stack. Mirroring that back would light every page up at
        once — the one-frame overlap right after a drop. The stack itself
        shows the page when it becomes current; keep the holder parked.
        """
        page = self._tab_page_widget()
        if page is None:
            return False
        stack = page.parentWidget()
        return stack.currentWidget() is not page

    def _host_is_mounting(self) -> bool:
        """True while the PanelHost this holder belongs to is re-mounting.

        A re-mount detaches every panel and adopts it again, so the panel
        emits Hide and Show in passing. Mirroring those onto the holder hides
        a floating window for a state the host is about to settle itself —
        and because the panel's own flag was never touched, no later Show
        brings the window back: it stays off screen until the palette is
        hidden and shown again (the reported "抓手开关一按，浮窗就没了").
        The host re-applies every holder's visibility when the mount ends.
        """
        node = getattr(self, "panel_host", None)
        if node is None:
            node = self.parentWidget()
        while node is not None:
            if getattr(node, "_mounting", False):
                return True
            node = node.parentWidget()
        return False

    def eventFilter(self, obj, event):
        """A hidden panel must not leave its chrome behind."""
        if obj is getattr(self, "_panel", None) and event.type() in _VISIBILITY_EVENTS:
            if self._host_is_mounting():
                return super().eventFilter(obj, event)
            # A floating window parked by the foreground tracker ("仅在软件
            # 前台显示") stays parked no matter what the panel does on its
            # own (module switch, ancestor show) — otherwise a hidden palette
            # would leave an orphan window over the drawing app.
            if getattr(self, "_foreground_hidden", False):
                self.setVisible(False)
                return super().eventFilter(obj, event)
            # HideToParent means an ancestor hid (the main window, a tab
            # page). The holder itself is being hidden with it; do NOT
            # re-show it just because the panel's own isHidden() is still
            # False — that is exactly how a hidden owned window comes back.
            if event.type() == QEvent.Type.HideToParent:
                return super().eventFilter(obj, event)
            # QStackedWidget turns a single page's "page" into a plain Hide
            # event on the page's children — the panel inside the page gets
            # Hide while its own isHidden() is still False. Mirroring that
            # back pops every non-current tab page visible, so a drop aimed
            # at the visible page gets claimed by a page the user cannot
            # even see. Only the panel's own explicit hide (isHidden() True)
            # is the signal to park the holder.
            if event.type() == QEvent.Type.Hide and not obj.isHidden():
                return super().eventFilter(obj, event)
            # Show/ShowToParent while the holder is an explicit non-current
            # tab page is the refresh loop re-showing the panel — not the
            # stack asking for the page. Keep the page parked; it is shown
            # when the tab becomes current.
            if (event.type() in (QEvent.Type.Show, QEvent.Type.ShowToParent)
                    and self.isHidden()
                    and self._in_non_current_tab_page()):
                return super().eventFilter(obj, event)
            if getattr(self, "_suppress_auto_show", False):
                return super().eventFilter(obj, event)
            show = not obj.isHidden()
            if show and not self.isWindow() and self.parentWidget() is None:
                return super().eventFilter(obj, event)
            self.setVisible(show)
        return super().eventFilter(obj, event)


class PanelFrame(PanelHolder, QWidget):
    """A panel plus its grip, so the host can mount the pair as one item."""

    def __init__(self, panel_id: str, title: str, parent=None):
        super().__init__(parent)
        self.panel_id = panel_id
        self._panel: QWidget | None = None
        self.title_bar = PanelTitleBar(panel_id, title, self)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        box.addWidget(self.title_bar)

    def follow_content_visibility(self) -> None:
        """Collapse with the panel: a grip with nothing under it is a ghost.

        The host keeps hidden groups mounted (the user can switch them back
        on), and the refresh loop re-shows the *panel* — but a frame that was
        left visible while its content is hidden paints a bare 16px strip
        that looks like an empty slot under the picker.
        """
        panel = self._panel
        if panel is None:
            return
        show = not panel.isHidden()
        if show and not self.isWindow() and self.parentWidget() is None:
            return
        self.setVisible(show)

    def sizeHint(self) -> QSize:
        """The panel's own hint plus the grip — no layout pass required.

        QLayout.sizeHint reads a phantom ~16px before the first polish, and
        the window height policy runs exactly then (see PanelHost.column_hint).
        """
        if self._panel is None:
            return QSize(0, self.title_bar.height())
        hint = self._panel.sizeHint()
        if self.title_bar.isHidden():
            return hint
        return QSize(hint.width(),
                     hint.height() + self.title_bar.height()
                     + self.layout().spacing())

    def minimumSizeHint(self) -> QSize:
        if self._panel is None:
            return QSize(0, self.title_bar.height())
        hint = self._panel.minimumSizeHint()
        if self.title_bar.isHidden():
            return hint
        return QSize(hint.width(), hint.height() + self.title_bar.height()
                     + self.layout().spacing())


class DropIndicator(QWidget):
    """Where the dragged panel would land, with smooth zone interpolation."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._zone: str = ""
        self._label: str = ""
        self._target_rect: QRect = QRect()
        self._rect_anim: QVariantAnimation | None = None
        self.hide()

    def target_rect(self) -> QRect:
        """Return the logical target rectangle (snapped final target)."""
        return QRect(self._target_rect) if self._target_rect.isValid() else QRect(self.geometry())

    def show_drop(self, rect: QRect, zone: str = "", label: str | None = None) -> None:
        """Show or smoothly glide the preview overlay toward *rect*."""
        from ui.panels.transitions import animations_enabled, scaled_duration_ms, zone_label

        target = QRect(rect)
        new_zone = str(zone or "")
        new_label = zone_label(new_zone) if label is None else str(label)
        was_visible = self.isVisible() and not self.isHidden() and self.geometry().isValid()
        if (
            was_visible
            and target == self._target_rect
            and new_zone == self._zone
            and new_label == self._label
            and (self._rect_anim is not None or self.geometry() == target)
        ):
            return
        self._zone = new_zone
        self._label = new_label
        start_rect = QRect(self.geometry()) if was_visible else QRect(target)
        self._target_rect = QRect(target)

        if self._rect_anim is not None:
            self._rect_anim.stop()
            self._rect_anim.deleteLater()
            self._rect_anim = None

        dur_ms = scaled_duration_ms(85)
        if not was_visible or dur_ms <= 0 or start_rect == target:
            self.setGeometry(target)
            self.show()
            self.raise_()
            self.update()
            return

        self.show()
        self.raise_()
        anim = QVariantAnimation(self)
        anim.setDuration(dur_ms)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _lerp(a: int, b: int, t: float) -> int:
            return int(round(a + (b - a) * t))

        def _step(val) -> None:
            t = float(val)
            self.setGeometry(QRect(
                _lerp(start_rect.x(), target.x(), t),
                _lerp(start_rect.y(), target.y(), t),
                _lerp(start_rect.width(), target.width(), t),
                _lerp(start_rect.height(), target.height(), t),
            ))
            self.update()

        def _done() -> None:
            if self._rect_anim is anim:
                self._rect_anim = None
            anim.deleteLater()

        anim.valueChanged.connect(_step)
        anim.finished.connect(_done)
        self._rect_anim = anim
        anim.start()

    def hideEvent(self, event) -> None:
        if self._rect_anim is not None:
            self._rect_anim.stop()
            self._rect_anim.deleteLater()
            self._rect_anim = None
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = self.palette().color(QPalette.ColorRole.Highlight)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = min(8.0, outer.width() * 0.15, outer.height() * 0.15)
        path = QPainterPath()
        path.addRoundedRect(outer, radius, radius)
        painter.fillPath(path, QColor(accent.red(), accent.green(), accent.blue(), 68))
        pen_color = QColor(accent.red(), accent.green(), accent.blue(), 215)
        painter.setPen(pen_color)
        painter.drawPath(path)

        if self._label and self.width() >= 84 and self.height() >= 38:
            font = QFont(self.font())
            font.setPointSizeF(max(8.5, min(11.0, font.pointSizeF() if font.pointSizeF() > 0 else 9.5)))
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            fm = painter.fontMetrics()
            text_w = fm.horizontalAdvance(self._label)
            text_h = fm.height()
            pill_w = min(self.width() - 12, text_w + 18)
            pill_h = min(self.height() - 8, text_h + 8)
            if pill_w >= text_w + 8 and pill_h >= text_h + 4:
                pill = QRectF(
                    (self.width() - pill_w) / 2.0,
                    (self.height() - pill_h) / 2.0,
                    pill_w,
                    pill_h,
                )
                pill_path = QPainterPath()
                pill_path.addRoundedRect(pill, pill_h / 2.0, pill_h / 2.0)
                painter.fillPath(
                    pill_path,
                    QColor(accent.darker(135).red(), accent.darker(135).green(),
                           accent.darker(135).blue(), 220),
                )
                painter.setPen(QColor(255, 255, 255, 245))
                painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, self._label)
        painter.end()
