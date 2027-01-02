"""Main-window title bar (drag handle + window controls + quick toggles)."""

from ui.lazy_views import mounted
from typing import TYPE_CHECKING, cast

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QWidget,
)

from core import config, i18n
from ui.widgets.face_buttons import FaceButtons

if TYPE_CHECKING:
    from ui.main_window import MainWindow


def _visible_title_bar_height(title_bar) -> int:
    """Title-bar height used for content sizing; 0 while the bar is hidden."""
    if not title_bar.isVisible():
        return 0
    height = title_bar.height()
    if isinstance(height, int):
        return height
    try:
        return int(title_bar.sizeHint().height())
    except (TypeError, ValueError):
        return 0


def _title_bar_content_offset(title_bar, main_layout) -> int:
    """Top offset below the title bar, including the window's top border.

    A flush title bar leaves the layout's top margin at 0, so this matches the
    old behaviour there. Border themes that inset the title bar (the frame
    wraps above it) keep a top margin, and content must clear both bands.
    """
    top_margin = 0
    if main_layout is not None:
        try:
            top_margin = int(main_layout.contentsMargins().top())
        except (AttributeError, TypeError, ValueError):
            top_margin = 0
    if not title_bar.isVisible():
        return top_margin
    return top_margin + _visible_title_bar_height(title_bar)


class PanelGripsButton(QPushButton):
    """Workspace entry shared by the main and floating title bars."""

    BASE_SIZE = 18

    def __init__(self, parent=None):
        super().__init__("", parent)
        self._fg_color: QColor | None = None
        self._active_color: QColor | None = None
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_workspace_style()

    def set_workspace_style(self, fg=None, accent="#3b82f6",
                            accent_bg="rgba(59,130,246,0.20)",
                            hover_bg="rgba(127,127,127,0.25)") -> None:
        css = (
            "QPushButton { background: transparent; border: none; border-radius: 2px; } "
            f"QPushButton:hover {{ background-color: {hover_bg}; }} "
            f"QPushButton:checked, QPushButton:checked:hover {{ background-color: {accent_bg}; }}"
        )
        if self.styleSheet() != css:
            self.setStyleSheet(css)
        self.set_icon_colors(fg or QColor(), accent)

    def set_icon_colors(
        self, fg: str | QColor, active_fg: str | QColor | None = None
    ) -> None:
        c = QColor(fg)
        self._fg_color = c if c.isValid() else None
        if active_fg is not None:
            ac = QColor(active_fg)
            self._active_color = ac if ac.isValid() else None
        else:
            self._active_color = None
        self.update()

    def _resolve_fg(self, opt: QStyleOptionButton) -> QColor:
        if self.isChecked() and self._active_color is not None and self._active_color.isValid():
            return QColor(self._active_color)
        if self._fg_color is not None and self._fg_color.isValid():
            return QColor(self._fg_color)
        fg = QColor(opt.palette.buttonText().color())
        if not fg.isValid() or fg.alpha() == 0:
            return QColor(45, 45, 45)
        return fg

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        try:
            opt = QStyleOptionButton()
            self.initStyleOption(opt)
            fg = self._resolve_fg(opt)

            opt.text = ""
            opt.icon = QIcon()
            style = self.style()
            if style is not None:
                style.drawControl(
                    QStyle.ControlElement.CE_PushButton, opt, painter, self
                )

            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect())
            # The floating hit box clears the top resize strip. Align the ink
            # to the title instead, without clipping the 74% glyph or its pen.
            bar = self.parentWidget()
            if bar is not None:
                shift = round((bar.height() - self.height()) / 2) - self.y()
                padding = max(1, int(min(self.width(), self.height()) * 0.12))
                rect.translate(0, max(-padding, min(padding, shift)))
            self._draw_popout_icon(painter, rect, fg, self.isChecked())
        finally:
            painter.end()

    @staticmethod
    def _draw_popout_icon(
        p: QPainter, rect: QRectF, fg: QColor, checked: bool
    ) -> None:
        side = min(rect.width(), rect.height())
        if side <= 2.5:
            return

        # Even the minimum 8px target needs one pixel of optical adjustment.
        icon_size = min(side * 0.74, side - 2.5)
        u = icon_size / 12.0
        ox = rect.center().x() - icon_size / 2.0
        oy = rect.center().y() - icon_size / 2.0
        # Scales cleanly on HiDPI where title_btn_size is divided by DPR.
        sw = max(0.55, icon_size * 0.095)
        cr = u * 1.15

        back_rect = QRectF(ox + 0.3 * u, oy + 3.4 * u, 8.1 * u, 8.1 * u)
        front_rect = QRectF(ox + 3.6 * u, oy + 0.5 * u, 8.1 * u, 7.7 * u)
        header_y = front_rect.top() + 2.35 * u

        front_path = QPainterPath()
        front_path.addRoundedRect(front_rect, cr, cr)

        # Back (docked) window: clip out front window so overlap stays transparent.
        p.save()
        full_clip = QPainterPath()
        full_clip.addRect(rect)
        p.setClipPath(full_clip.subtracted(front_path))
        back_color = QColor(fg)
        back_color.setAlpha(int(fg.alpha() * (0.85 if checked else 0.72)))
        p.setPen(
            QPen(
                back_color,
                sw,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(back_rect, cr, cr)
        p.restore()

        # Front (popped-out) window: subtle tint + highlighted title strip when active.
        if checked:
            p.save()
            p.setClipPath(front_path)
            body_fill = QColor(fg)
            body_fill.setAlpha(46)
            p.fillRect(front_rect, body_fill)
            header_fill = QColor(fg)
            header_fill.setAlpha(115)
            p.fillRect(
                QRectF(
                    front_rect.left(),
                    front_rect.top(),
                    front_rect.width(),
                    header_y - front_rect.top(),
                ),
                header_fill,
            )
            p.restore()

        p.setPen(
            QPen(
                fg,
                sw,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(front_rect, cr, cr)

        # Titlebar divider line inside the popped-out window.
        p.setPen(
            QPen(
                fg,
                max(0.5, sw * 0.90),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.FlatCap,
            )
        )
        p.drawLine(
            QPointF(front_rect.left() + sw * 0.4, header_y),
            QPointF(front_rect.right() - sw * 0.4, header_y),
        )


def _native_start_move(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    """Invoke ReleaseCapture + SendMessageW with 64-bit-safe ctypes prototypes."""
    import ctypes
    import ctypes.wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    release_capture = user32.ReleaseCapture
    release_capture.argtypes = ()
    release_capture.restype = wt.BOOL

    send_message = user32.SendMessageW
    send_message.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    send_message.restype = ctypes.c_ssize_t

    release_capture()
    return int(send_message(int(hwnd), int(msg), int(wparam), int(lparam)))


class TitleBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._parent = cast("MainWindow", parent)
        self.drag_position = None
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.init_ui()

    def _show_context_menu(self, pos):
        """Quick toggles for the most-used settings."""
        p = self._parent
        menu = QMenu(self)

        act_follow = menu.addAction(i18n.tr("跟随鼠标"))
        if act_follow is not None:
            act_follow.setCheckable(True)
            act_follow.setChecked(cast(bool, p.cfg.get("followMouseEnabled", False)))
            act_follow.triggered.connect(lambda checked: self._toggle_follow_mouse(checked))

        act_no_focus = menu.addAction(i18n.tr("取色时保持绘画软件激活"))
        if act_no_focus is not None:
            act_no_focus.setCheckable(True)
            act_no_focus.setChecked(cast(bool, p.cfg.get("noFocusMode", True)))
            act_no_focus.triggered.connect(lambda checked: self._toggle_no_focus(checked))

        menu.addSeparator()
        add_faces = getattr(p, 'workspace_face_menu', None)
        if callable(add_faces):
            add_faces(menu)
        create_float = getattr(p, 'create_floating_workspace', None)
        if callable(create_float):
            menu.addAction(i18n.tr('新建浮窗')).triggered.connect(create_float)
        act_settings = menu.addAction(i18n.tr("打开设置"))
        if act_settings is not None:
            act_settings.triggered.connect(p.toggle_settings_sidebar)
        menu.exec(self.mapToGlobal(pos))

    def _toggle_follow_mouse(self, checked):
        p = self._parent
        p.follow_mouse_active = checked
        p.cfg["followMouseEnabled"] = checked
        config.save_hotkey_config(p.cfg)
        if checked and p.isVisible():
            p.show_window_at_cursor()
        sidebar = mounted(p, 'settings_sidebar')
        if sidebar is not None and sidebar.isVisible():
            sidebar.cfg["followMouseEnabled"] = checked
            sidebar.cb_follow_mouse.blockSignals(True)
            sidebar.cb_follow_mouse.setChecked(checked)
            sidebar.cb_follow_mouse.blockSignals(False)
            refresh = getattr(sidebar, "_refresh_hotkey_conflict_ui", None)
            if callable(refresh):
                refresh()
            sidebar._persist_config()

    def _toggle_no_focus(self, checked):
        p = self._parent
        p.cfg["noFocusMode"] = checked
        config.save_hotkey_config(p.cfg)
        p.update_window_flags()
        p.update_no_focus_policies()
        p.refresh_foreground_tracker()
        sidebar = mounted(p, 'settings_sidebar')
        if sidebar is not None and sidebar.isVisible():
            sidebar.cfg["noFocusMode"] = checked
            sidebar.cb_no_focus.blockSignals(True)
            sidebar.cb_no_focus.setChecked(checked)
            sidebar.cb_no_focus.blockSignals(False)
            sidebar._persist_config()

    def init_ui(self):
        self.setFixedHeight(28)
        self.setMouseTracking(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(4)

        # Settings Button (Hamburger)
        from ui.widgets.picker_icon_button import PickerIconButton
        self.btn_settings = PickerIconButton(icon_kind="menu")
        self.btn_settings.setAccessibleName(i18n.tr("打开设置"))
        self.btn_settings.setFixedSize(9, 9)
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        # Never keep keyboard focus — otherwise Space (the default LAB-toggle
        # hotkey) would re-click the focused button and toggle the settings.
        self.btn_settings.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_settings.setStyleSheet("""
            QPushButton {
                background: transparent;
                border: none;
                font-size: 7px;
            }
            QPushButton:hover {
                background-color: rgba(255,255,255,0.12);
                border-radius: 2px;
            }
        """)

        # Panel grips toggle — the entry point to the whole panel system.
        # Next to the hamburger on purpose: arranging panels is something you
        # reach for while looking at the window, not while reading settings.
        self.btn_panels = PanelGripsButton()
        self.btn_panels.setFixedSize(PanelGripsButton.BASE_SIZE, PanelGripsButton.BASE_SIZE)
        self.retranslate_workspace()
        self.btn_panels.clicked.connect(lambda: self._parent.toggle_workspace())

        # Title
        self.title_label = QLabel("Colorink")
        self.title_label.setStyleSheet("font-weight: bold; font-size: 7px;")

        # Minimize Button
        self.btn_min = QPushButton("—")
        self.btn_min.setFixedSize(9, 9)
        self.btn_min.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_min.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_min.setStyleSheet("""
            QPushButton {
                background: transparent;
                border: none;
                font-size: 6px;
            }
            QPushButton:hover {
                background-color: rgba(255,255,255,0.12);
                border-radius: 2px;
            }
        """)
        self.btn_min.clicked.connect(self._parent.showMinimized)

        # Close Button
        self.btn_close = QPushButton("×")
        self.btn_close.setFixedSize(9, 9)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_close.setStyleSheet("""
            QPushButton {
                background: transparent;
                border: none;
                font-size: 8px;
            }
            QPushButton:hover {
                background-color: #ff5050;
                color: white;
                border-radius: 2px;
            }
        """)

        layout.addWidget(self.btn_settings)
        layout.addWidget(self.btn_panels)
        self.face_buttons = FaceButtons(self)
        self.face_buttons.requested.connect(
            lambda target: self._parent.workspace_flip_target(None, target, from_button=True))
        layout.addWidget(self.face_buttons)
        layout.addStretch()
        layout.addWidget(self.title_label)
        layout.addStretch()
        layout.addWidget(self.btn_min)
        layout.addWidget(self.btn_close)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.position_face_buttons()

    def position_face_buttons(self):
        strip = self.face_buttons
        strip.setMaximumWidth(max(0, self.width() // 2))
        strip.setFixedHeight(self.btn_panels.height())
        strip.updateGeometry()
        strip.arrange()

    def retranslate_workspace(self):
        label = i18n.tr("编辑工作区")
        self.btn_panels.setAccessibleName(label)
        self.btn_panels.setToolTip(i18n.tr("编辑工作区：添加模块、拖动布局或切换预设"))

    def sync_panel_grips(self, enabled: bool) -> None:
        """Reflect the current setting (the settings page can change it too)."""
        self.btn_panels.blockSignals(True)
        self.btn_panels.setChecked(bool(enabled))
        self.btn_panels.blockSignals(False)

    def start_native_drag(self) -> bool:
        """Share the Windows move loop and geometry save with titleless Alt-drag."""
        import sys
        if self._parent.cfg.get("lockWindowPosition", False):
            return False
        if sys.platform == "win32":
            try:
                hwnd = int(self._parent.winId())
            except Exception:
                return False
            if not hwnd:
                return False
            self._parent._in_native_move = True
            try:
                _native_start_move(hwnd, 0x0112, 0xF012, 0)  # WM_SYSCOMMAND, SC_MOVE + HTCAPTION
            except Exception:
                return False
            finally:
                self._parent._in_native_move = False
            home_pos_fn = getattr(self._parent, "_popup_home_pos_for", None)
            home_pos = home_pos_fn(self._parent) if callable(home_pos_fn) else None
            pos_x = home_pos.x() if home_pos is not None else self._parent.x()
            pos_y = home_pos.y() if home_pos is not None else self._parent.y()
            if home_pos is None:
                guard = getattr(self._parent, "_display_guard", None)
                if guard is not None:
                    guard.commit_window("__main__", self._parent, reason="user_drag")
            cfg = config.load_window_config()
            cfg["x"] = pos_x
            cfg["y"] = pos_y
            config.save_window_config(cfg)
            if (getattr(self._parent, "_main_workspace_open", False)
                    and getattr(self._parent, "workspace_editor", None) is not None):
                self._parent.workspace_editor.changed()
            schedule_settle = getattr(self._parent, "_schedule_settle", None)
            if callable(schedule_settle):
                schedule_settle(width_changed=False)
            return True
        return False

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._parent.cfg.get("lockWindowPosition", False):
                if self.start_native_drag():
                    event.accept()
                    return
                self.drag_position = event.globalPosition().toPoint() - self._parent.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and self.drag_position is not None:
            if not self._parent.cfg.get("lockWindowPosition", False):
                self._parent.move(event.globalPosition().toPoint() - self.drag_position)
            event.accept()

    def mouseReleaseEvent(self, event):
        if self.drag_position is not None:
            home_pos_fn = getattr(self._parent, "_popup_home_pos_for", None)
            home_pos = home_pos_fn(self._parent) if callable(home_pos_fn) else None
            pos_x = home_pos.x() if home_pos is not None else self._parent.x()
            pos_y = home_pos.y() if home_pos is not None else self._parent.y()
            if home_pos is None:
                guard = getattr(self._parent, "_display_guard", None)
                if guard is not None:
                    guard.commit_window("__main__", self._parent, reason="user_drag")
            cfg = config.load_window_config()
            cfg["x"] = pos_x
            cfg["y"] = pos_y
            config.save_window_config(cfg)
            if (getattr(self._parent, "_main_workspace_open", False)
                    and getattr(self._parent, "workspace_editor", None) is not None):
                self._parent.workspace_editor.changed()
        self.drag_position = None
        event.accept()

