"""Pen-tip non-activating Inspection Quick Picker popup.

Lets artists jump straight to any of the 10 DComp inspection filters grouped by
purpose (value, color, composition) for either fullscreen or region scope
without stealing focus from the drawing application.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import sys

from PyQt6.QtCore import QEvent, QPoint, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from core.dcomp_grayscale import INSPECTION_MODE_GROUPS

_WM_MOUSEACTIVATE = 0x0021
_MA_NOACTIVATE = 3
_WDA_EXCLUDEFROMCAPTURE = 0x00000011


class _ModePillButton(QPushButton):
    """Non-focus pill button that handles right-click as default-mode assignment."""

    rightClicked = pyqtSignal(str)

    def __init__(self, mode_key: str, text: str, parent=None) -> None:
        super().__init__(text, parent)
        self.mode_key = mode_key
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.rightClicked.emit(self.mode_key)
            event.accept()
            return
        super().mousePressEvent(event)


class InspectionQuickPicker(QWidget):
    """Compact, non-activating grouped popup for direct inspection filter selection."""

    modeActivated = pyqtSignal(str, str)        # (mode_key, scope)
    defaultModeRequested = pyqtSignal(str, str)  # (mode_key, scope)
    turnOffRequested = pyqtSignal()
    dismissed = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._scope: str = "fullscreen"
        self._backend: str = "dcomp"
        self._fs_mode: str = "oklch"
        self._rg_mode: str = "oklch"
        self._fs_active: bool = False
        self._rg_active: bool = False
        self._dark: bool = True

        self._group_labels: list[tuple[QLabel, str]] = []
        self._mode_buttons: dict[str, _ModePillButton] = {}
        self._short_labels: dict[str, str] = {}

        self._build_ui()
        self._apply_styles()
        self.adjustSize()

    @property
    def scope(self) -> str:
        return self._scope

    @property
    def mode_buttons(self) -> dict[str, QPushButton]:
        return dict(self._mode_buttons)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 9, 10, 9)
        root.setSpacing(7)

        # Header: scope toggle + turn off button
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(4)

        self.btn_scope_fs = QPushButton(i18n.tr("全屏"))
        self.btn_scope_rg = QPushButton(i18n.tr("区域"))
        for btn, scope in ((self.btn_scope_fs, "fullscreen"), (self.btn_scope_rg, "region")):
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, s=scope: self.set_scope(s))
            header.addWidget(btn)

        header.addStretch(1)

        self.btn_turn_off = QPushButton(i18n.tr("关闭滤镜"))
        self.btn_turn_off.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_turn_off.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_turn_off.clicked.connect(self.turnOffRequested.emit)
        header.addWidget(self.btn_turn_off)
        root.addLayout(header)

        # 3 grouped rows
        for group_zh, items in INSPECTION_MODE_GROUPS:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)

            lbl = QLabel(i18n.tr(group_zh))
            lbl.setFixedWidth(56)
            self._group_labels.append((lbl, group_zh))
            row.addWidget(lbl, 0, Qt.AlignmentFlag.AlignVCenter)

            pills_wrap = QHBoxLayout()
            pills_wrap.setContentsMargins(0, 0, 0, 0)
            pills_wrap.setSpacing(4)
            for key, short_zh in items:
                btn = _ModePillButton(key, i18n.tr(short_zh))
                btn.clicked.connect(lambda _=False, k=key: self.modeActivated.emit(k, self._scope))
                btn.rightClicked.connect(lambda k: self._on_default_requested(k))
                self._mode_buttons[key] = btn
                self._short_labels[key] = short_zh
                pills_wrap.addWidget(btn)
            pills_wrap.addStretch(1)
            row.addLayout(pills_wrap, 1)
            root.addLayout(row)

        self._lbl_hint = QLabel(i18n.tr("右键可设为当前范围默认模式"))
        root.addWidget(self._lbl_hint)

    def _on_default_requested(self, mode_key: str) -> None:
        if self._backend == "mag" and mode_key not in ("oklch", "luma"):
            return
        if self._scope == "region":
            self._rg_mode = mode_key
        else:
            self._fs_mode = mode_key
        self._apply_styles()
        self.defaultModeRequested.emit(mode_key, self._scope)

    def set_scope(self, scope: str) -> None:
        self._scope = "region" if scope == "region" else "fullscreen"
        self._apply_styles()

    def sync_state(
        self,
        *,
        backend: str,
        fs_mode: str,
        rg_mode: str,
        fs_active: bool,
        rg_active: bool,
        dark: bool = True,
        auto_scope: bool = False,
    ) -> None:
        self._backend = "mag" if backend == "mag" else "dcomp"
        self._fs_mode = fs_mode
        self._rg_mode = rg_mode
        self._fs_active = bool(fs_active)
        self._rg_active = bool(rg_active)
        self._dark = bool(dark)
        if auto_scope:
            self._scope = "region" if self._rg_active else "fullscreen"
        self._apply_styles()
        self.update()

    def position_near_cursor(self, cursor_pos: QPoint) -> QPoint:
        self.adjustSize()
        size = self.sizeHint()
        w, h = max(size.width(), self.width()), max(size.height(), self.height())
        screen = QApplication.screenAt(cursor_pos) or QApplication.primaryScreen()
        if screen is not None:
            geom = screen.availableGeometry()
            x = cursor_pos.x() + 12
            y = cursor_pos.y() + 12
            if x + w > geom.right() + 1:
                x = cursor_pos.x() - w - 12
            if y + h > geom.bottom() + 1:
                y = cursor_pos.y() - h - 12
            x = max(geom.x(), min(x, max(geom.x(), geom.right() + 1 - w)))
            y = max(geom.y(), min(y, max(geom.y(), geom.bottom() + 1 - h)))
        else:
            x, y = cursor_pos.x() + 12, cursor_pos.y() + 12
        pos = QPoint(int(x), int(y))
        self.move(pos)
        return pos

    def _apply_styles(self) -> None:
        dark = self._dark
        fg = "#e6e8ec" if dark else "#1f2328"
        muted = "#949ba6" if dark else "#656d76"
        pill_bg = "rgba(255,255,255,0.07)" if dark else "rgba(0,0,0,0.05)"
        pill_hover = "rgba(255,255,255,0.14)" if dark else "rgba(0,0,0,0.10)"
        pill_border = "rgba(255,255,255,0.12)" if dark else "rgba(0,0,0,0.12)"
        accent = "#5a94e2"
        danger_bg = "rgba(220,76,76,0.16)" if dark else "rgba(220,76,76,0.12)"
        danger_fg = "#ff9090" if dark else "#b42318"
        disabled_fg = "rgba(230,232,236,0.32)" if dark else "rgba(31,35,40,0.32)"

        for lbl, _ in self._group_labels:
            lbl.setStyleSheet(f"QLabel {{ color: {muted}; font-size: 11px; background: transparent; }}")
        self._lbl_hint.setStyleSheet(f"QLabel {{ color: {muted}; font-size: 10px; background: transparent; }}")

        def _scope_css(selected: bool) -> str:
            if selected:
                return (
                    f"QPushButton {{ background: {accent}; color: #ffffff; border: 1px solid {accent}; "
                    f"border-radius: 5px; padding: 3px 10px; font-size: 11px; font-weight: 600; }}"
                )
            return (
                f"QPushButton {{ background: {pill_bg}; color: {fg}; border: 1px solid {pill_border}; "
                f"border-radius: 5px; padding: 3px 10px; font-size: 11px; }}"
                f"QPushButton:hover {{ background: {pill_hover}; }}"
            )

        self.btn_scope_fs.setStyleSheet(_scope_css(self._scope == "fullscreen"))
        self.btn_scope_rg.setStyleSheet(_scope_css(self._scope == "region"))

        any_active = self._fs_active or self._rg_active
        self.btn_turn_off.setEnabled(any_active)
        if any_active:
            self.btn_turn_off.setStyleSheet(
                f"QPushButton {{ background: {danger_bg}; color: {danger_fg}; "
                f"border: 1px solid rgba(220,76,76,0.35); border-radius: 5px; "
                f"padding: 3px 8px; font-size: 11px; }}"
                f"QPushButton:hover {{ background: rgba(220,76,76,0.28); }}"
            )
        else:
            self.btn_turn_off.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {disabled_fg}; "
                f"border: 1px solid {pill_border}; border-radius: 5px; "
                f"padding: 3px 8px; font-size: 11px; }}"
            )

        scope_active = self._rg_active if self._scope == "region" else self._fs_active
        default_mode = self._rg_mode if self._scope == "region" else self._fs_mode
        active_mode = default_mode if scope_active else None
        is_mag = self._backend == "mag"

        for key, btn in self._mode_buttons.items():
            allowed = (not is_mag) or key in ("oklch", "luma")
            btn.setEnabled(allowed)
            if not allowed:
                btn.setToolTip(i18n.tr("仅 DComp 显存直通支持"))
                btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: {disabled_fg}; "
                    f"border: 1px solid {pill_border}; border-radius: 5px; "
                    f"padding: 4px 8px; font-size: 11px; }}"
                )
            elif key == active_mode:
                btn.setToolTip(i18n.tr("右键可设为当前范围默认模式"))
                btn.setStyleSheet(
                    f"QPushButton {{ background: {accent}; color: #ffffff; "
                    f"border: 1px solid {accent}; border-radius: 5px; "
                    f"padding: 4px 8px; font-size: 11px; font-weight: 600; }}"
                )
            elif key == default_mode:
                btn.setToolTip(i18n.tr("右键可设为当前范围默认模式"))
                btn.setStyleSheet(
                    f"QPushButton {{ background: {pill_bg}; color: {fg}; "
                    f"border: 1.5px solid {accent}; border-radius: 5px; "
                    f"padding: 4px 8px; font-size: 11px; }}"
                    f"QPushButton:hover {{ background: {pill_hover}; }}"
                )
            else:
                btn.setToolTip(i18n.tr("右键可设为当前范围默认模式"))
                btn.setStyleSheet(
                    f"QPushButton {{ background: {pill_bg}; color: {fg}; "
                    f"border: 1px solid {pill_border}; border-radius: 5px; "
                    f"padding: 4px 8px; font-size: 11px; }}"
                    f"QPushButton:hover {{ background: {pill_hover}; }}"
                )

    def retranslate(self) -> None:
        self.btn_scope_fs.setText(i18n.tr("全屏"))
        self.btn_scope_rg.setText(i18n.tr("区域"))
        self.btn_turn_off.setText(i18n.tr("关闭滤镜"))
        for lbl, group_zh in self._group_labels:
            lbl.setText(i18n.tr(group_zh))
        for key, btn in self._mode_buttons.items():
            btn.setText(i18n.tr(self._short_labels[key]))
        self._lbl_hint.setText(i18n.tr("右键可设为当前范围默认模式"))
        self._apply_styles()
        self.adjustSize()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            path = QPainterPath()
            path.addRoundedRect(rect, 8.0, 8.0)
            bg = QColor(34, 37, 43, 245) if self._dark else QColor(249, 250, 252, 248)
            border = QColor(255, 255, 255, 34) if self._dark else QColor(0, 0, 0, 28)
            painter.fillPath(path, bg)
            painter.setPen(QPen(border, 1.0))
            painter.drawPath(path)
        finally:
            painter.end()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        try:
            from ui.panels.floating import apply_no_activate

            apply_no_activate(self, True)
        except Exception:
            pass
        if sys.platform == "win32":
            app = QApplication.instance()
            if app is None or app.platformName().lower() != "offscreen":
                try:
                    hwnd = int(self.winId())
                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    fn = user32.SetWindowDisplayAffinity
                    fn.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.DWORD]
                    fn.restype = ctypes.wintypes.BOOL
                    fn(ctypes.wintypes.HWND(hwnd), ctypes.wintypes.DWORD(_WDA_EXCLUDEFROMCAPTURE))
                except Exception:
                    pass

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.dismissed.emit()

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32" and eventType == b"windows_generic_MSG":
            try:
                addr = int(message)
                if addr:
                    msg = ctypes.wintypes.MSG.from_address(addr)
                    if msg.message == _WM_MOUSEACTIVATE:
                        return True, _MA_NOACTIVATE
            except Exception:
                pass
        return False, 0

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate()
        super().changeEvent(event)
