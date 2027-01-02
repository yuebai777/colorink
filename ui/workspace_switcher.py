"""An always-visible software strip and a compact, expandable preset gallery."""
from functools import partial

from PyQt6.QtCore import QEvent, QPoint, QSize, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QPolygon,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ui.panels.drag import is_panel_drag_active
from ui.workspace_drafts import APP_NAMES, WorkspaceDrafts
from ui.workspace_presets import _catalog, _preview_snapshot, _thumbnail
from ui.workspace_theme import tr_bi as _tr


def _app_icon(app, dirty=False):
    """Small local badges, including for apps that aren't currently running."""
    bg, fg, glyph = {
        None: ('#596674', '#ffffff', ''),
        'ps': ('#001e36', '#39adff', 'Ps'), 'csp': ('#424441', '#ffffff', ''),
        'sai': ('#c6ebba', '#306a49', ''), 'udm': ('#7652a7', '#ffffff', '优'),
        'photocraft': ('#215e86', '#ffffff', 'Pc'),
    }[app]
    image = QPixmap(44, 44)
    image.setDevicePixelRatio(2)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(bg))
        p.drawRoundedRect(0, 0, 22, 22, 5, 5)
        if app is None:
            p.setBrush(QColor(fg))
            p.drawPolygon(QPolygon([QPoint(3, 10), QPoint(11, 3), QPoint(19, 10),
                                    QPoint(17, 10), QPoint(17, 18), QPoint(13, 18),
                                    QPoint(13, 13), QPoint(9, 13), QPoint(9, 18),
                                    QPoint(5, 18), QPoint(5, 10)]))
        elif app == 'csp':
            p.translate(11, 11)
            p.rotate(38)
            p.setBrush(QColor(fg))
            p.drawPolygon(QPolygon([QPoint(0, -10), QPoint(5, 1), QPoint(5, 7),
                                    QPoint(-5, 7), QPoint(-5, 1)]))
            p.setBrush(QColor(bg))
            p.drawEllipse(-1, -2, 3, 3)
            p.setPen(QColor(bg))
            p.drawLine(0, -10, 0, -1)
        elif app == 'sai':
            p.setBrush(QColor('#fffce9'))
            p.drawEllipse(2, 4, 17, 15)
            for x, y, color in ((5, 10, '#4075cc'), (8, 6, '#e06e64'), (14, 12, '#71b345')):
                p.setBrush(QColor(color))
                p.drawEllipse(x, y, 3, 3)
            p.setPen(QPen(QColor('#356b85'), 3, cap=Qt.PenCapStyle.RoundCap))
            p.drawLine(8, 16, 18, 3)
            p.setPen(QPen(QColor('#ffa453'), 2, cap=Qt.PenCapStyle.RoundCap))
            p.drawLine(10, 13, 18, 3)
        else:
            font = QFont('Microsoft YaHei UI' if app == 'udm' else 'Segoe UI')
            font.setPixelSize(13)
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor(fg))
            p.drawText(0, 0, 22, 22, Qt.AlignmentFlag.AlignCenter, glyph)
        if dirty:
            p.resetTransform()
            p.setPen(QPen(QColor('white'), 1))
            p.setBrush(QColor('#f57c00'))
            p.drawEllipse(15, 0, 7, 7)
    return QIcon(image)


def _arrow(color, down):
    pixmap = QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(color), 1.6, cap=Qt.PenCapStyle.RoundCap))
        edge, center = (6, 10) if down else (10, 6)
        painter.drawLine(3, edge, 8, center)
        painter.drawLine(8, center, 13, edge)
    return QIcon(pixmap)


class _AppStrip(QScrollArea):
    """Keep the strip one button high. Wheels browse without selecting."""
    ICON_BUTTON = 28

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(32)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        self.setWidget(QWidget())
        self.widget().setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)
        self.row = QHBoxLayout(self.widget())
        self.row.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(2)
        self._fraction = 0.0
        self._selection = None

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and isinstance(obj, QPushButton):
            self.wheelEvent(event)
            return True
        return super().eventFilter(obj, event)

    def wheelEvent(self, event):
        pixels = event.pixelDelta()
        delta = pixels if not pixels.isNull() else event.angleDelta()
        distance = delta.x() if abs(delta.x()) > abs(delta.y()) else delta.y()
        if pixels.isNull():
            distance *= (self.ICON_BUTTON + self.row.spacing()) / 120
        self._fraction += distance
        step = int(self._fraction)
        self._fraction -= step
        scroll = self.horizontalScrollBar()
        scroll.setValue(scroll.value() - step)
        event.accept()

    def reveal(self, button, arrow):
        self._selection = button, arrow
        self.row.activate()
        scroll = self.horizontalScrollBar()
        left = button.x()
        right = arrow.x() + arrow.width()
        if left < scroll.value():
            scroll.setValue(left)
        elif right > scroll.value() + self.viewport().width():
            scroll.setValue(right - self.viewport().width())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._selection:
            self.reveal(*self._selection)


class WorkspaceSwitcher(QFrame):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.session = None
        self.setObjectName('workspaceSwitcher')
        box = QVBoxLayout(self)
        box.setContentsMargins(4, 5, 4, 4)
        box.setSpacing(5)
        controls = QHBoxLayout()
        controls.setSpacing(5)
        box.addLayout(controls)
        self.strip = _AppStrip()
        controls.addWidget(self.strip, 1)
        self.buttons = {}
        for app in (None, *APP_NAMES):
            button = self._button(partial(self.switch, app))
            button.setCheckable(True)
            button.setIcon(_app_icon(app))
            button.installEventFilter(self.strip)
            if self.buttons:
                self.strip.row.addStretch()
            self.strip.row.addWidget(button)
            self.buttons[app] = button
        self.general = self.buttons[None]
        self.expand = self._button(self.toggle)
        self.expand.setCheckable(True)
        self.expand.setFixedWidth(23)
        self.expand.installEventFilter(self.strip)
        self.more = self._button(self.menu)
        self.more.setFixedWidth(30)
        self.more.setText('•••')
        controls.addWidget(self.more)
        self.drawer = QWidget()
        self.drawer.hide()
        box.addWidget(self.drawer)
        layout = QVBoxLayout(self.drawer)
        layout.setContentsMargins(1, 0, 1, 1)
        layout.setSpacing(5)
        top = QHBoxLayout()
        self.title = QLabel()
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(self.title, 1)
        self.all = self._button(self.library, 23)
        top.addWidget(self.all)
        layout.addLayout(top)
        self.tiles = []
        cards = QHBoxLayout()
        cards.setSpacing(5)
        for _ in range(3):
            tile = QToolButton()
            tile.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            tile.setIconSize(QSize(88, 63))
            tile.setFixedHeight(88)
            tile.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            tile.setCursor(Qt.CursorShape.PointingHandCursor)
            tile.setCheckable(True)
            tile.clicked.connect(partial(self.choose, tile))
            cards.addWidget(tile, 1)
            self.tiles.append(tile)
        layout.addLayout(cards)
        actions = QHBoxLayout()
        self.save = self._button(self.commit, 26)
        self.save.setObjectName('saveWorkspace')
        self.save_as = self._button(self.duplicate, 26)
        for button in (self.save, self.save_as):
            actions.addWidget(button, 1)
        layout.addLayout(actions)
        QShortcut(QKeySequence.StandardKey.Save, editor, activated=self.commit)

    def _button(self, callback, height=32):
        button = QPushButton(self)
        button.setFixedHeight(height)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(callback)
        return button

    def begin(self):
        self._row_ready = False
        self.session = WorkspaceDrafts(self.editor)
        self.refresh()

    def end(self):
        self.drawer.hide()
        self.session = None

    def apply_theme(self, c):
        self.arrows = {down: _arrow(c['selected_text'], down) for down in (False, True)}
        self.setStyleSheet(f"""
            #workspaceSwitcher {{background:{c['bg']}; border-top:1px solid {c['groove_border']};}}
            QLabel {{color:{c['text']};font-weight:bold;}}
            QPushButton,QToolButton {{background:{c['card']};color:{c['card_text']};
                padding:0 2px;border:1px solid transparent;border-radius:4px;}}
            QPushButton:hover,QToolButton:hover {{background:{c['hover']};color:{c['hover_text']};}}
            QPushButton:checked,QToolButton:checked,#saveWorkspace {{background:{c['selected']};
                color:{c['selected_text']};border-color:{c['accent']};font-weight:bold;}}
        """)
        self.all.setText(_tr('全部预设  ›', 'All presets  ›'))
        self.save.setText(_tr('保存修改', 'Save changes'))
        self.save.setToolTip(_tr('保存当前布局 (Ctrl+S)', 'Save this layout (Ctrl+S)'))
        self.save_as.setText(_tr('＋ 另存为新预设', '＋ Save as new'))
        for button, text in ((self.more, _tr('更多软件', 'More apps')),
                             (self.expand, _tr('展开或收起预设', 'Show or hide presets'))):
            button.setToolTip(text)
            button.setAccessibleName(text)
        if self.session is not None:
            self.refresh()

    def toggle(self):
        self.drawer.setVisible(self.drawer.isHidden())
        self.refresh()
        self.editor.fit_switcher()

    def library(self):
        self.toggle()
        self.editor.select(2)

    def menu(self):
        menu = QMenu(self)
        for app, button in self.buttons.items():
            action = menu.addAction(button.icon(), button.accessibleName(), partial(self.switch, app))
            action.setCheckable(True)
            action.setChecked(app == self.session.app)
        menu.addSeparator()
        menu.addAction(self.all.text(), lambda: self.editor.select(2))
        menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        menu.deleteLater()

    def switch(self, app):
        if self.session and not is_panel_drag_active():
            if self.session.app == app:
                self.toggle()
            else:
                self.session.switch(app)

    def choose(self, tile):
        self.select_preset(tile.property('presetId'))

    def select_preset(self, key):
        if self.session and not is_panel_drag_active():
            self.session.switch(self.session.app, key, choose=True)

    def commit(self):
        if self.session and not is_panel_drag_active():
            self.session.save()

    def duplicate(self):
        session = self.session
        name = self.editor.presets.new_name()
        if name and session and self.session is session:
            session.save(name)

    def refresh(self):
        session = self.session
        if not session:
            return
        active = session.app
        active_button = self.buttons[active]
        active_label = APP_NAMES.get(active, _tr('通用', 'General'))
        font = QFont(active_button.font())
        font.setBold(True)
        active_width = QFontMetrics(font).horizontalAdvance(active_label) + self.strip.height() + 6
        changed = not self._row_ready or self._row_app != active or active_button.width() != active_width
        for app, button in self.buttons.items():
            button.setChecked(app == active)
            button.setText(active_label if app == active else '')
            if changed:
                if app == active:
                    button.setFixedSize(active_width, self.strip.height())
                    button.setIconSize(QSize(22, 22))
                else:
                    button.setFixedSize(self.strip.ICON_BUTTON, self.strip.ICON_BUTTON)
                    button.setIconSize(QSize(20, 20))
            name = APP_NAMES.get(app, _tr('通用工作区', 'General workspace'))
            button.setAccessibleName(name)
            dirty = any(a == app and d.dirty for (a, _), d in session.drafts.items())
            if bool(button.property('draft')) != dirty:
                button.setProperty('draft', dirty)
                button.setIcon(_app_icon(app, dirty))
            button.setToolTip(name + (_tr(' · 已暂存', ' · Draft') if dirty else ''))
        if changed:
            self._row_ready = True
            self._row_app = active
            row = self.strip.row
            row.removeWidget(self.expand)
            row.insertWidget(row.indexOf(active_button) + 1, self.expand)
            self.strip.reveal(active_button, self.expand)
        self.expand.setChecked(True)
        self.expand.setIcon(self.arrows[self.drawer.isHidden()])
        if not self.drawer.isHidden():
            self._gallery()

    def _gallery(self):
        session = self.session
        app = session.app
        name = APP_NAMES.get(app, _tr('通用工作区', 'General'))
        self.title.setText(_tr(f'{name} 的预设', f'{name} presets'))
        entries = {key: (label, snap) for key, label, snap in _catalog(self.editor.main.cfg)}
        custom = [key for key in entries if key.startswith('custom:')]
        original = session.drafts.get((app, None))
        if original and (original.dirty or session.key is None):
            entries[None] = (_tr('当前布局', 'Current') if session.key is None else
                             _tr('未命名草稿', 'Untitled draft'), original.snapshot)
        recent = [key for a, key in session.drafts if a == app and key in entries]
        saved = [key for key in session.recent(app) if key in entries]
        keys = list(dict.fromkeys([session.key, *reversed(recent), *saved, *reversed(custom), *entries]))
        if None in entries and None not in keys[:3]:
            keys[2] = None  # An unnamed draft is not available in the full library.
        if session.key not in entries:
            entries[session.key] = (_tr('当前布局', 'Current'), session.current.snapshot)
        for i, tile in enumerate(self.tiles):
            tile.setVisible(i < len(keys))
            if i >= len(keys):
                continue
            key = keys[i]
            label, snap = entries[key]
            draft = session.drafts.get((app, key))
            if draft:
                snap = draft.snapshot
            tile.setProperty('presetId', key)
            tile.setChecked(key == session.key)
            tile.setAccessibleName(label)
            tile.setToolTip(label)
            tile.setText(tile.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, 84).replace('&', '&&'))
            icon = _thumbnail(_preview_snapshot(snap), self.editor._theme)
            if tile.isChecked():
                image = icon.pixmap(QSize(120, 80), 2.0)
                with QPainter(image) as p:
                    p.setRenderHint(QPainter.RenderHint.Antialiasing)
                    p.setBrush(QColor('#2566ef'))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawEllipse(96, 3, 19, 19)
                    p.setPen(QPen(QColor('white'), 2))
                    p.drawLine(101, 12, 104, 15)
                    p.drawLine(104, 15, 110, 9)
                icon = QIcon(image)
            tile.setIcon(icon)
