"""Shared widget/UI helpers for the settings sidebar.

Extracted from ``ui.settings_sidebar``: small non-scrolling controls, common
layout/card builders, rail-icon drawing and the CSP version option tables.
"""

import math
import os

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStyle,
    QStyleOptionFrame,
    QVBoxLayout,
    QWidget,
)

from core import i18n

# Resolve resource paths relative to the repo root so packaged builds
# (PyInstaller) work regardless of the current working directory.
_ICONS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "icons")
_CHECKBOX_CHECK_ICON = os.path.join(_ICONS_DIR, "checkbox_check.png").replace("\\", "/")
_ARROW_DOWN_DARK = os.path.join(_ICONS_DIR, "arrow_down_dark.png").replace("\\", "/")
_ARROW_DOWN_LIGHT = os.path.join(_ICONS_DIR, "arrow_down_light.png").replace("\\", "/")

# CSP 内存模式版本选项：显示文本 ↔ 配置存储值。CSP 5.1 内存同步已移除，
# 内存模式仅支持 csp4.x / csp5.x 主色同步；前景/背景与透明同步请用手机
# （Companion）模式。
_CSP_VERSION_ITEMS: list[tuple[str, str]] = [
    ("auto", "auto（自动检测）"),
    ("csp4.x", "CSP 4.x（仅主色）"),
    ("csp5.x", "CSP 5.0（仅主色）"),
]
# 每项的悬停说明
_CSP_VERSION_TIPS: dict[str, str] = {
    "auto": "自动检测 CSP 主版本；内存模式仅 4.x/5.0 支持主色同步。"
            "检测为 CSP 5.1 时不再内存同步，请改用手机（Companion）模式。",
    "csp4.x": "CSP 4.x 内存模式仅支持主色同步（依赖内存扫描，可能随 CSP 更新失效）。",
    "csp5.x": "CSP 5.0 内存模式仅支持主色同步（依赖内存扫描，可能随 CSP 更新失效）。",
}
# NOTE: SAI UI refresh has no options any more — it is a single always-on
# full mode (swatch repaint + verified stroke-preview click), so there is no
# item table here. Keep the SAI2 version row above user-visible.


def _step_value_label(text=""):
    label = QLabel(text)
    label.setObjectName("StepValueLabel")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return label


class NonScrollComboBox(QComboBox):
    def wheelEvent(self, event):
        event.ignore()


class NonScrollSlider(QSlider):
    def wheelEvent(self, event):
        event.ignore()

    def mousePressEvent(self, event):
        from ui.widgets.gradient_slider import handle_slider_jump_press
        if handle_slider_jump_press(self, event):
            return
        super().mousePressEvent(event)

    def tabletEvent(self, event):
        from ui.widgets.gradient_slider import handle_slider_tablet_event
        if handle_slider_tablet_event(self, event):
            return
        super().tabletEvent(event)


class NonScrollSpinBox(QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setKeyboardTracking(False)
        # Qt's styled spin box reserves one column even when Windows 11
        # places the two arrows side by side.
        self.setStyleSheet("""
            QSpinBox::up-button { subcontrol-position: top right; }
            QSpinBox::down-button { subcontrol-position: bottom right; }
        """)

    def sizeHint(self):
        # The spin box measures the value and suffix, but not the native
        # line edit's internal padding (8 px on each side on Windows 11).
        size = super().sizeHint()
        edit = self.lineEdit()
        option = QStyleOptionFrame()
        edit.initStyleOption(option)
        contents = edit.style().subElementRect(QStyle.SubElement.SE_LineEditContents, option, edit)
        size.setWidth(size.width() + option.rect.width() - contents.width())
        return size

    def wheelEvent(self, event):
        event.ignore()


class _ClickableRow(QWidget):
    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and isinstance(self.control, QCheckBox):
            self.control.click()
        super().mouseReleaseEvent(event)


class SettingsHelpersMixin:
    @staticmethod
    def _clear_layout(layout):
        """Recursively detach and schedule deletion of a layout's contents."""
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            else:
                sub = item.layout()
                if sub is not None:
                    SettingsHelpersMixin._clear_layout(sub)

    @staticmethod
    def _make_step_button(text, tooltip="", width=28, height=26):
        """Compact step/arrow button (-, +, ▲, ▼) with a comfortable hit area."""
        btn = QPushButton(text)
        btn.setObjectName("StepButton")
        btn.setFixedSize(width, height)
        if tooltip:
            btn.setToolTip(tooltip)
        return btn

    def _make_hotkey_row(self, hotkey_type, initial_val, changed,
                         allow_mouse=False):
        """Keep capture and clear columns aligned even for unbound keys."""
        from ui.hotkey_button import HotkeyButton

        button = HotkeyButton(hotkey_type, initial_val, allow_mouse=allow_mouse)
        button.setObjectName("HotkeyCapture")
        button.hotkeyChanged.connect(changed)

        none_btn = QPushButton(i18n.tr("清除"))
        none_btn.setObjectName("HotkeyNoneButton")
        policy = none_btn.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        none_btn.setSizePolicy(policy)
        none_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        none_btn.setEnabled(bool(initial_val))
        none_btn.clicked.connect(button.unbind)

        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)
        row_layout.addWidget(button, 1)
        row_layout.addWidget(none_btn, 0)
        none_btn.setVisible(bool(initial_val))
        return row, button, none_btn

    @staticmethod
    def _set_label_state(lbl, state):
        """Theme-aware status coloring via objectName, repolished immediately.

        ``state`` is one of: None (default text color), "muted", "success",
        "warning", "danger" — the colors are defined in ``apply_theme``.
        """
        name = f"Status{state.capitalize()}" if state else ''
        if lbl.objectName() == name:
            return
        lbl.setObjectName(name)
        style = lbl.style()
        style.unpolish(lbl)
        style.polish(lbl)

    def _make_page(self, title):
        """Create a tab page with a QScrollArea and return its QVBoxLayout."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setSpacing(10)
        page_layout.setContentsMargins(2, 2, 4, 4)

        scroll.setWidget(page)
        self.stack.addWidget(scroll)

        self._page_layouts[title] = page_layout
        return page_layout

    def _begin_card(self, page_layout, header_text):
        """Create a rounded card settings section with header, return (card, content_layout)."""
        card = QFrame()
        card.setObjectName("SettingsCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(10, 8, 10, 10)
        card_layout.setSpacing(8)
        card_layout.addWidget(self.create_header(header_text))
        return card, card_layout

    def _make_setting_row(self, title_text: str, subtitle_text: str = "", control_widget: QWidget | None = None) -> QWidget:
        """Create a standardized settings row with left title+subtitle and right control."""
        row_widget = _ClickableRow()
        row_widget.control = control_widget
        row_widget.setObjectName("SettingRow")
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(2, 3, 2, 3)
        row_layout.setSpacing(8)

        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)

        title_lbl = QLabel(title_text)
        title_lbl.setObjectName("RowTitle")
        text_layout.addWidget(title_lbl)

        if subtitle_text:
            sub_lbl = QLabel(subtitle_text)
            sub_lbl.setObjectName("RowSubtitle")
            sub_lbl.setWordWrap(True)
            text_layout.addWidget(sub_lbl)

        row_layout.addLayout(text_layout, 1)

        if control_widget is not None:
            if isinstance(control_widget, QCheckBox):
                control_widget.setText("")  # Crucial: eliminate duplicate text on the right
            row_layout.addWidget(control_widget, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        return row_widget

    def create_header(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("SectionHeader")
        return lbl

    # ── Rail icons ────────────────────────────────────────────────────────

    @staticmethod
    def _nav_icon(kind: str, color: str, dpr=2.0) -> QIcon:
        """Draw a crisp monochrome rail glyph with QPainter.

        ``kind`` is one of: hotkeys, interface, picker, panels, filter, software,
        about.
        The canvas is 36×36 logical units on a 72×72 device pixmap
        (devicePixelRatio 2.0), so the painter coordinates below match
        the drawing code exactly while the glyph stays sharp on HiDPI.
        """
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        icons = vars(app).setdefault('_colorink_nav_icons', {})
        key = (kind, color, dpr)
        if key in icons:
            return icons[key]
        side = round(36 * dpr)
        pm = QPixmap(side, side)
        pm.setDevicePixelRatio(dpr)  # logical 36×36 canvas → painter coords = drawing units
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(color)
        pen = QPen(c)
        pen.setWidthF(2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        cx, cy = 18.0, 18.0

        if kind == "hotkeys":
            # Keyboard
            p.drawRoundedRect(4, 8, 28, 16, 3, 3)
            p.setBrush(c)
            for row_y in (12.0, 19.0):
                for x in (8.0, 12.0, 16.0, 20.0, 24.0):
                    p.drawEllipse(QPointF(x, row_y), 1.2, 1.2)
        elif kind == "interface":
            # Monitor / theme
            p.drawRoundedRect(4, 5, 28, 17, 2, 2)
            p.drawLine(QPointF(18, 22), QPointF(18, 27))
            p.drawLine(QPointF(11, 30), QPointF(25, 30))
        elif kind == "window":
            # Window frame with title bar
            p.drawRoundedRect(4, 6, 28, 24, 3, 3)
            p.drawLine(QPointF(4, 13), QPointF(32, 13))
            p.setBrush(c)
            p.drawEllipse(QPointF(9, 9.5), 1.1, 1.1)
            p.drawEllipse(QPointF(13.5, 9.5), 1.1, 1.1)
        elif kind == "picker":
            # Color wheel (ring + inner ring + hue dot)
            p.drawEllipse(QPointF(cx, cy), 16, 16)
            p.drawEllipse(QPointF(cx, cy), 6, 6)
            p.setBrush(c)
            p.drawEllipse(QPointF(cx - 11, cy), 2.1, 2.1)
        elif kind == "lab":
            # LAB plane + harmony circle
            p.drawRoundedRect(5, 5, 26, 26, 3, 3)
            p.drawEllipse(QPointF(cx, cy), 8, 8)
            p.setBrush(c)
            p.drawEllipse(QPointF(cx + 8, cy), 2.0, 2.0)
            p.drawEllipse(QPointF(cx - 4, cy - 6.9), 2.0, 2.0)
            p.drawEllipse(QPointF(cx - 4, cy + 6.9), 2.0, 2.0)
        elif kind == "sliders":
            # Three horizontal slider tracks with knobs
            p.drawLine(QPointF(6, 10), QPointF(30, 10))
            p.drawLine(QPointF(6, 18), QPointF(30, 18))
            p.drawLine(QPointF(6, 26), QPointF(30, 26))
            p.setBrush(c)
            p.drawEllipse(QPointF(12, 10), 2.2, 2.2)
            p.drawEllipse(QPointF(24, 18), 2.2, 2.2)
            p.drawEllipse(QPointF(18, 26), 2.2, 2.2)
        elif kind == "panels":
            # Panels: one wide block over two side-by-side ones
            p.drawRoundedRect(4, 5, 28, 10, 2, 2)
            p.drawRoundedRect(4, 19, 12, 12, 2, 2)
            p.drawRoundedRect(20, 19, 12, 12, 2, 2)
        elif kind == "eyedropper":
            # Diagonal eyedropper / pipette pointing bottom-left
            p.drawPolygon(QPolygonF([
                QPointF(19.0, 13.0),
                QPointF(9.5, 22.5),
                QPointF(7.5, 28.5),
                QPointF(13.5, 26.5),
                QPointF(23.0, 17.0),
            ]))
            p.drawLine(QPointF(17.5, 11.5), QPointF(24.5, 18.5))
            bulb_pen = QPen(c)
            bulb_pen.setWidthF(5.6)
            bulb_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(bulb_pen)
            p.drawLine(QPointF(23.0, 13.0), QPointF(26.5, 9.5))
            p.setPen(pen)
        elif kind == "filter":
            # Grayscale contrast circle (half-shaded)
            p.drawEllipse(QPointF(cx, cy), 14, 14)
            p.setBrush(c)
            p.drawChord(int(cx - 14), int(cy - 14), 28, 28, -90 * 16, 180 * 16)
        elif kind == "software":
            # Circular sync arrows
            r = 11.0
            p.drawArc(int(cx - r), int(cy - r), int(2 * r), int(2 * r), 225 * 16, -200 * 16)
            p.drawArc(int(cx - r), int(cy - r), int(2 * r), int(2 * r), 45 * 16, 200 * 16)
            p.setBrush(c)
            for start, sweep in ((225, -200), (45, 200)):
                end = math.radians(start + sweep)
                ex, ey = cx + r * math.cos(end), cy + r * math.sin(end)
                t = math.radians(start + sweep - 90)  # travel direction
                dx, dy = math.cos(t), math.sin(t)
                tip = QPointF(ex + dx * 6.0, ey + dy * 6.0)
                b1 = QPointF(ex - dy * 3.0, ey + dx * 3.0)
                b2 = QPointF(ex + dy * 3.0, ey - dx * 3.0)
                p.drawPolygon(QPolygonF([tip, b1, b2]))
        elif kind == "about":
            # Info circle
            p.drawEllipse(QPointF(cx, cy), 15, 15)
            p.setBrush(c)
            p.drawEllipse(QPointF(cx, cy - 7), 1.8, 1.8)
            p.drawLine(QPointF(cx, cy - 2), QPointF(cx, cy + 9))
        p.end()
        icons[key] = QIcon(pm)
        return icons[key]

    def _refresh_nav_icons(self):
        """Re-render rail glyphs in the current theme (white when selected)."""
        if not hasattr(self, "nav"):
            return
        colors = self.theme_colors()
        # The rail is painted with the panel colour, so its glyphs take the
        # panel ink — the body ink can be the wrong end of the scale.
        text = colors.get("bar_text") or colors["text"]
        selected = self.nav.currentRow()
        dpr = self.nav.devicePixelRatioF()
        previous = getattr(self, '_nav_state', None)
        self._nav_state = (text, dpr, selected)
        indices = (range(self.nav.count()) if previous is None or previous[:2] != (text, dpr)
                   else {previous[2], selected})
        for i in indices:
            item = self.nav.item(i)
            if item is None:
                continue
            kind = item.data(Qt.ItemDataRole.UserRole) or "about"
            item.setIcon(self._nav_icon(kind, "#ffffff" if i == selected else text, dpr))
