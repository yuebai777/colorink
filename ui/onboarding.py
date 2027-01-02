"""First-run guide shared by startup and Settings → System."""
from functools import partial

from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtGui import QColor, QCursor, QPainter
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core import drawing_startup, i18n, onboarding
from ui.onboarding_hotkeys import GuideHotkeys
from ui.onboarding_preview import DemoPreview
from ui.settings.drawing_picker import STARTUP_ERRORS, DrawingPicker
from ui.theme_resolver import resolve_effective_appearance

_OPTIONS = (
    ("startup", "drawingStartupPaths", "打开所选绘画软件时自动启动 Colorink"),
    ("foreground", "onlyShowInCsp", "切到浏览器等其他软件时隐藏面板"),
    ("focus", "noFocusMode", "调色后，快捷键仍由绘画软件响应"),
    ("menu", "hideOnPopupMenu", "打开菜单时隐藏，关闭后恢复"),
    ("follow", "followMouseEnabled", "隐藏后再呼出，面板出现在鼠标或笔尖附近"),
)
_PLACES = (
    ("workspace", "主窗口左上角，紧挨着菜单的双框图标"),
    ("settings", "点击主窗口左上角的菜单按钮"),
    ("tray", "在 Windows 任务栏右侧找到 Colorink 图标"),
)
_DEMOS = {
    "startup": ("随绘画软件启动", "登录 Windows 或退出 Colorink 后，助手会在后台等待。下次打开所选软件时，Colorink 会一起启动。"),
    "foreground": ("仅在绘画软件前台时显示", "切回支持的绘画软件时，面板会自动出现。暂时找不到面板时，可从系统托盘打开设置。"),
    "focus": ("取色时保持绘画软件激活", "例如，在 Colorink 中调色后，按 B 仍能切换到 Photoshop 的画笔工具。"),
    "menu": ("自动避让绘画软件菜单", "展开绘画软件的下拉菜单或右键菜单时，面板会暂时隐藏，方便你选择菜单项。"),
    "follow": ("重新显示时移到鼠标位置", "用快捷键隐藏面板，再次呼出时它会移到笔尖附近。继续移动笔尖，面板会留在原地。"),
    "pick": ("屏幕取色", "按下快捷键，移动放大镜查看细节，点击屏幕上的颜色即可取样。"),
    "move": ("移到鼠标或笔尖位置", "面板显示时也能直接移到笔尖附近，同时开启「重新显示时移到鼠标位置」。"),
    "hide": ("显示 / 隐藏面板", "按一次收起面板，给画布腾出空间。再按一次，面板重新出现。"),
    "grayscale": ("全屏黑白滤镜", "按一次用黑白画面检查明暗关系，再按一次恢复彩色。画作本身的颜色不会改变。"),
    "region": ("区域灰度滤镜", "在「设置 → 灰度滤镜」中框选一个或多个区域。开启区域灰度后，框内变成黑白，框外保留彩色。"),
    "popup": ("笔尖临时弹出面板", "绑定后按一下，在笔尖旁临时调色。再按一次或点击面板外，面板就会回到原位或重新隐藏。"),
    "workspace": ("编辑工作区", "点击双框图标进入「编辑工作区」，可以添加模块、创建浮窗或拖动模块调整布局。"),
    "settings": ("打开设置", "点击左上角的菜单按钮打开设置。在「系统」中可以重新打开新手引导。"),
    "tray": ("系统托盘", "右键点击托盘图标，可以显示面板、编辑工作区或打开设置。图标也可能收在向上的小箭头里。"),
}
_PAGES = (
    ("使用习惯", "欢迎使用 Colorink", "选择画画时的面板行为。移到选项上可查看演示。", "startup"),
    ("常用快捷键", "常用快捷键", "移到任意一行查看演示。点击按键框可录制键盘、鼠标侧键或数位笔按键，按 Esc 取消。", "pick"),
    ("认识工作区", "记住这三个入口", "随时可以调整布局和偏好设置。", "workspace"),
)


def _label(text="", name="Hint"):
    label = QLabel(i18n.tr(text))
    label.setObjectName(name)
    label.setWordWrap(True)
    return label


def _button(text, slot, name=""):
    button = QPushButton(i18n.tr(text))
    button.setAutoDefault(False)
    button.setObjectName(name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(slot)
    return button


class _GuideRow(QAbstractButton):
    """A full-row target with a switch for settings and a chevron for tours."""

    def __init__(self, key, hint, *, toggle):
        super().__init__()
        self.key = key
        self.setObjectName("GuideRow")
        self.setCheckable(toggle)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(i18n.tr(_DEMOS[key][0]))
        self.setAccessibleDescription(i18n.tr(hint))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(13, 8, 13, 8)
        labels = QVBoxLayout()
        labels.setSpacing(3)
        labels.addWidget(_label(_DEMOS[key][0], "RowName"))
        self.hint = _label(hint)
        labels.addWidget(self.hint)
        layout.addLayout(labels, 1)
        layout.setAlignment(labels, Qt.AlignmentFlag.AlignVCenter)
        if toggle:
            layout.addSpacing(40)
        else:
            layout.addWidget(_label("›", "Arrow"))
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def sizeHint(self):
        return QSize(300, 72)

    def minimumSizeHint(self):
        return QSize(280, 68 if self.isCheckable() else 76)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QColor("#5396f5") if self.hasFocus() else Qt.PenStyle.NoPen)
            painter.setBrush(QColor(68, 140, 250, 32 if self.isDown() else 22)
                             if self.property("active") or self.hasFocus() else Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 10, 10)
            if self.isCheckable():
                x, y = self.width() - 51, (self.height() - 21) // 2
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setOpacity(1 if self.isEnabled() else .5)
                painter.setBrush(QColor("#2875df" if self.isChecked() else "#96a4b6"))
                painter.drawRoundedRect(x, y, 38, 21, 10.5, 10.5)
                painter.setBrush(QColor("white"))
                painter.drawEllipse(x + (20 if self.isChecked() else 3), y + 3, 15, 15)


class OnboardingDialog(QDialog):
    def __init__(self, cfg, parent=None, *, first_run=False):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.first_run = first_run
        self.initial = cfg
        self.draft = dict(cfg)
        self.rows = {}
        self.setWindowTitle("Colorink · " + i18n.tr("新手引导"))
        self.setObjectName("Onboarding")
        dark = QColor(resolve_effective_appearance(cfg).bg).lightness() < 128
        self.setStyleSheet(_style(dark))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        surface = QFrame()
        surface.setObjectName("GuideSurface")
        outer.addWidget(surface)
        root = QVBoxLayout(surface)
        root.setContentsMargins(23, 13, 23, 15)
        root.setSpacing(12)
        header = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(30, 30))
        header.addWidget(logo)
        header.addWidget(_label("Colorink", "Brand"))
        header.addStretch()
        self.steps = []
        for index, (name, *_) in enumerate(_PAGES):
            step = _button(f"{index + 1}   {i18n.tr(name)}", lambda _, i=index: self._page(i), "Step")
            step.setCheckable(True)
            step.setAutoExclusive(True)
            header.addWidget(step)
            self.steps.append(step)
        header.addStretch()
        self.cancel = _button("跳过引导" if first_run else "取消", self.reject, "Link")
        self.cancel.setToolTip(i18n.tr("未保存的更改将被放弃。"))
        header.addWidget(self.cancel)
        root.addLayout(header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("Body")
        body = QHBoxLayout(content)
        body.setContentsMargins(0, 2, 0, 2)
        body.setSpacing(22)
        left = QVBoxLayout()
        left.setSpacing(10)
        self.title = _label("", "Title")
        self.subtitle = _label()
        left.addWidget(self.title)
        left.addWidget(self.subtitle)
        self.pages = QStackedWidget()
        self.pages.setMinimumWidth(382)
        self.pages.addWidget(self._preferences())
        self.hotkeys = GuideHotkeys(self.draft)
        self.hotkeys.previewRequested.connect(self.preview_demo)
        self.pages.addWidget(self.hotkeys)
        self.pages.addWidget(self._tour())
        left.addWidget(self.pages, 1)
        body.addLayout(left, 11)

        card = QFrame()
        card.setObjectName("Card")
        card.setMinimumWidth(290)
        right = QVBoxLayout(card)
        right.setContentsMargins(15, 15, 15, 12)
        right.setSpacing(9)
        self.preview = DemoPreview()
        self.preview.set_dark(dark)
        self.preview.setMinimumHeight(220)
        right.addWidget(self.preview, 1)
        self.caption = _label("", "Caption")
        self.description = _label("", "Description")
        self.description.setMinimumHeight(66)
        self.description.setAlignment(Qt.AlignmentFlag.AlignTop)
        right.addWidget(self.caption)
        right.addWidget(self.description)
        credit = _label("", "Credit")
        link = "#a9bdd9" if dark else "#536781"
        credit.setText(
            f'<a style="color:{link}" href="https://commons.wikimedia.org/wiki/File:Fronalpstock_big.jpg">'
            f'© Hannes Röst</a> · <a style="color:{link}" href="https://creativecommons.org/licenses/by-sa/3.0/">'
            'CC BY-SA 3.0</a>')
        credit.setOpenExternalLinks(True)
        credit.setToolTip(i18n.tr("已裁切、缩放和调色。改编照片沿用原授权。"))
        right.addWidget(credit)
        body.addWidget(card, 10)
        self.scroll.setWidget(content)
        root.addWidget(self.scroll, 1)
        footer = QHBoxLayout()
        footer.addWidget(_label("完成后可在「设置 → 系统」重新打开引导。"), 1)
        self.back = _button("上一步", self._back)
        self.next = _button("下一步", self._next, "Primary")
        footer.addWidget(self.back)
        footer.addWidget(self.next)
        root.addLayout(footer)
        self._page(0)
        self._center_on_open()

    def _center_on_open(self):
        # Use Settings only to choose the display, even when it is docked at an edge.
        owner = self.parentWidget()
        if owner is not None:
            screen = QApplication.screenAt(owner.window().frameGeometry().center()) or owner.screen()
        else:
            screen = QApplication.screenAt(QCursor.pos()) or self.screen()
        self.setScreen(screen)
        bounds = screen.availableGeometry()
        self.resize(min(910, bounds.width() - 16), min(594, bounds.height() - 48))
        self.move(bounds.x() + (bounds.width() - self.width()) // 2,
                  bounds.y() + (bounds.height() - self.height()) // 2)

    def mousePressEvent(self, event):
        # Keep dragging on the brand and header gaps, away from the navigation.
        if (event.button() == Qt.MouseButton.LeftButton
                and event.position().y() < self.scroll.y()
                and not isinstance(self.childAt(event.position().toPoint()), QAbstractButton)
                and self.windowHandle() and self.windowHandle().startSystemMove()):
            event.accept()
            return
        super().mousePressEvent(event)

    def _row(self, key, hint, *, toggle=False):
        row = _GuideRow(key, hint, toggle=toggle)
        self.rows[key] = row
        row.installEventFilter(self)
        return row

    def _preferences(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        for key, field, hint in _OPTIONS:
            row = self._row(key, hint, toggle=True)
            layout.addWidget(row, 1)
            if key == "startup":
                self.unsupported = drawing_startup.support_error()
                self.manage = _button("", self._choose_apps, "Link")
                row.layout().insertWidget(1, self.manage)
                row.clicked.connect(self._toggle_startup)
                self._refresh_startup()
            else:
                row.setChecked(self.draft[field])
                row.clicked.connect(partial(self._toggle, key, field))
        return page

    def _toggle(self, key, field, checked):
        self.draft[field] = checked
        self.preview_demo(key)

    def _refresh_startup(self):
        paths = self.draft["drawingStartupPaths"]
        row = self.rows["startup"]
        row.setChecked(bool(paths))
        row.setEnabled(not self.unsupported or (bool(paths) and self.unsupported != "unsupported"))
        if self.unsupported:
            row.hint.setText(i18n.tr(STARTUP_ERRORS[self.unsupported]))
        self.manage.setVisible(bool(paths) and not self.unsupported)
        self.manage.setText(i18n.tr("管理软件 ({n})", n=len(paths)))

    def _toggle_startup(self, checked):
        self.preview_demo("startup")
        if checked:
            self._choose_apps()
        else:
            self.draft["drawingStartupPaths"] = []
            self._refresh_startup()

    def _choose_apps(self):
        picker = DrawingPicker(self, self.draft["drawingStartupPaths"],
                               login=self.initial["openAtLogin"], onefile=drawing_startup.is_onefile())
        if picker.exec() == QDialog.DialogCode.Accepted:
            self.draft["drawingStartupPaths"] = picker.selected_paths()
        picker.deleteLater()
        self._refresh_startup()

    def _tour(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        for key, hint in _PLACES:
            row = self._row(key, hint)
            row.clicked.connect(lambda _, k=key: self.preview_demo(k))
            layout.addWidget(row, 1)
        layout.addStretch(1)
        return page

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Enter, QEvent.Type.FocusIn) and isinstance(watched, _GuideRow):
            self.preview_demo(watched.key)
        return super().eventFilter(watched, event)

    def preview_demo(self, key):
        self.preview.set_demo(key)
        title, text = _DEMOS[key]
        self.caption.setText(i18n.tr(title))
        self.description.setText(i18n.tr(text))
        self.hotkeys.highlight_preview(key)
        for name, row in self.rows.items():
            row.setProperty("active", name == key)
            row.update()

    def _page(self, index):
        self.hotkeys.stop_recording()
        _, title, hint, demo = _PAGES[index]
        self.title.setText(i18n.tr(title))
        self.subtitle.setText(i18n.tr(hint))
        self.pages.setCurrentIndex(index)
        self.steps[index].setChecked(True)
        if self.focusWidget() in self.steps:
            self.steps[index].setFocus(Qt.FocusReason.OtherFocusReason)
        self.back.setVisible(index > 0)
        finish = "保存并开始" if self.first_run else "保存更改"
        self.next.setText(i18n.tr(finish if index == len(_PAGES) - 1 else "下一步"))
        self.scroll.verticalScrollBar().setValue(0)
        self.preview_demo(demo)

    def _back(self):
        self._page(self.pages.currentIndex() - 1)

    def _next(self):
        index = self.pages.currentIndex()
        self.hotkeys.stop_recording()
        if index == 1 and not self.hotkeys.validate():
            self.scroll.ensureWidgetVisible(self.hotkeys)
            return
        if index < len(_PAGES) - 1:
            self._page(index + 1)
        else:
            self.accept()

    def accept(self):
        self.hotkeys.stop_recording()
        if not self.hotkeys.validate():
            self._page(1)
            return
        try:
            self.initial.update(onboarding.save(self.initial, self.draft))
        except drawing_startup.StartupError as exc:
            message = ("未能完整还原启动设置。请在「设置 → 系统」检查启动项。"
                       if exc.code == "rollback" else STARTUP_ERRORS.get(exc.code, STARTUP_ERRORS["save"]))
            QMessageBox.warning(self, self.windowTitle(), i18n.tr(message))
            if exc.code != "save":
                self._page(0)
            return
        super().accept()

    def reject(self):
        self.hotkeys.stop_recording()
        if self.first_run:
            try:
                onboarding.skip()
            except OSError:
                QMessageBox.warning(self, self.windowTitle(), i18n.tr(STARTUP_ERRORS["save"]))
        super().reject()


def _style(dark):
    from ui.dialog_theme import dialog_qss

    bg, card, ink, hint, border, tint, link = (
        ("#191e28", "#242d3a", "#f3f6fa", "#abb9cd", "#414e62", "#213857", "#95bffa")
        if dark else ("#ffffff", "#f2f6fc", "#19283e", "#53657d", "#d6e0ec", "#eaf2ff", "#185db8")
    )
    dialogs = dialog_qss(bg=bg, bar_bg=card, accent="#2169ce", font_size=13)
    return f"""
        QFrame#GuideSurface {{background:{bg}; border-radius:18px; border:1px solid {border};}}
        QWidget#Body, QDialog#DrawingPicker, QScrollArea,
        QDialog#DrawingPicker QScrollArea QWidget {{background:{bg};}}
        QWidget {{color:{ink}; font:14px "Microsoft YaHei UI", "Segoe UI";}}
        QFrame#Card {{background:{card}; border-radius:16px;}}
        QLabel#Brand, QLabel#Caption {{font-size:17px; font-weight:600;}}
        QLabel#Title {{font-size:25px; font-weight:700;}}
        QLabel#RowName {{font-size:15px; font-weight:600;}}
        QLabel#Hint, QLabel#StatusHint, QLabel#Description {{font-size:13px; color:{hint};}}
        QLabel#Credit {{font-size:11px; color:{hint};}}
        QLabel#Arrow {{font-size:24px; color:{link};}}
        QPushButton#Step {{padding:5px 10px; font-size:13px; font-weight:600; color:{hint}; background:transparent;
                           border:1px solid transparent; border-radius:12px;}}
        QPushButton#Step:hover, QPushButton#Step:checked {{color:{link}; background:{tint};}}
        QPushButton#Step:focus:!checked {{border-color:#5396f5;}}
        QPushButton {{padding:7px 14px; border:1px solid {border}; border-radius:7px; background:{bg};}}
        QPushButton#Link {{color:{link}; border-color:transparent; padding:6px; background:transparent;}}
        QPushButton:hover, QPushButton#Link:hover {{background:{tint};}}
        QLabel#ShortcutName[active="true"] {{color:{link};}}
        QPushButton:focus, QPushButton#Link:focus {{border-color:#4385ed;}}
        QPushButton#Primary {{background:#2169ce; color:white; border-color:#2169ce; padding:8px 25px;}}
        QPushButton#Primary:hover {{background:#1859b5;}}
        QPushButton#Primary:focus {{border-color:{ink};}}
        QPushButton#HotkeyCapture, QPushButton#HotkeyNoneButton {{padding:4px 5px;}}
        QPushButton:disabled {{color:{hint};}}
        QLabel#StatusDanger, QLabel#StatusWarning {{color:{"#ff9999" if dark else "#ae2b35"};}}
        QPushButton[hotkeyConflict="true"] {{border-color:#de5252;}}
        {dialogs}
    """
