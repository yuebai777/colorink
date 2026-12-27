"""Two-sided workspace board. Its host owns visibility and persists edits."""

from PyQt6 import sip
from PyQt6.QtCore import QMimeData, QPoint, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QDrag, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from ui.panels import flip, registry
from ui.panels.drag import _begin_panel_drag, _end_panel_drag
from ui.settings.settings_helpers import _CHECKBOX_CHECK_ICON
from ui.theme_contrast import blend_colors
from ui.workspace_library import _preview
from ui.workspace_theme import tr_bi as _tr, vertical_scrollbar_qss, workspace_theme

_MIME = 'application/x-colorink-face-board'
_CONTROL = 20
_ROW = 22
_GAP = 2
_GROUP_GAP = 4


def face_module_label(pid, *, qualified=False):
    return registry.module_title(pid, english=i18n.get_language() == i18n.LANG_EN, qualified=qualified)


def _side_label(side):
    return _tr('正面', 'Front') if side == 'front' else _tr('背面', 'Back')


def _locked_reason():
    return _tr('其他窗口占用', 'In use elsewhere')


def _move_label(index, name, side):
    origin = f'{index + 1} · {name} · {_side_label(side)}'
    return _tr(f'从 {origin} 移入', f'Move from {origin}')


def _ungrouped_label():
    return _tr('已添加 · 未分组', 'Added · Ungrouped')


def _button(text, callback):
    button = QPushButton(text)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(lambda _=False: callback())
    button.setFixedHeight(_CONTROL)
    return button


class _DragButton(QPushButton):
    """Keep clicks (including keyboard activation) distinct from native drags."""
    def __init__(self, board):
        super().__init__()
        self.board = board
        self.origin = None
        self.pinned = False
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.origin = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            if self.origin is None:
                return
            if (event.position().toPoint() - self.origin).manhattanLength() < QApplication.startDragDistance():
                return
            origin, self.origin = self.origin, None
            self.setDown(False)
            self.board.drag(self, origin)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.origin is None:
            return  # release following a drag, never turn cancellation into a click
        self.origin = None
        super().mouseReleaseEvent(event)


class _GroupTitle(_DragButton):
    def initStyleOption(self, option):
        super().initStyleOption(option)
        option.text = self.fontMetrics().elidedText(
            option.text, Qt.TextElideMode.ElideRight, max(0, self.width() - 18))

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.pinned:
            return
        # Match the main panel's two-by-three drag grip.
        ink = self.palette().buttonText().color()
        ink.setAlpha(110)
        with QPainter(self) as painter:
            for y in range(3):
                for x in range(2):
                    painter.fillRect(4 + x * 3, self.height() // 2 - 4 + y * 3, 2, 2, ink)


class _Member(_DragButton):
    def __init__(self, board, pid):
        super().__init__(board)
        self.pid = pid
        self.setIconSize(QSize(32, 18))
        self.setFixedHeight(_ROW)
        self.clicked.connect(self.swap)

    def swap(self):
        self.board.editor.put(self.index, 'back' if self.side == 'front' else 'front', self.pid)


class _MemberRow(QWidget):
    def __init__(self, board, pid):
        super().__init__()
        self.button = _Member(board, pid)
        self.remove = _button('×', lambda: board.editor.put(None, None, pid))
        self.remove.setFixedWidth(18)
        self.remove.setObjectName('removeMember')
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(self.button, 1)
        box.addWidget(self.remove)
        self.setFixedHeight(_ROW)

    def sync(self, face):
        button = self.button
        button.index, button.side = face.index, face.side
        label = face_module_label(button.pid, qualified=True)
        locked = button.pid in face.editor.locked
        button.setText(label)
        button.setEnabled(not locked)
        self.remove.setEnabled(not locked)
        button.setIcon(face.editor.icon(button.pid))
        if locked:
            hint = label + ' · ' + _locked_reason()
            button.setToolTip(hint)
            self.remove.setToolTip(hint)
            return
        tip = _tr(' · 点击换面，拖动排序', ' · Click to swap sides or drag to reorder')
        if not face.editor.floating:
            tip += _tr('；拖到主窗口可调整位置，不换组', '; drag to the main window to place without regrouping')
        button.setToolTip(label + tip)
        self.remove.setToolTip(_tr('移出翻面组，保留模块', 'Ungroup without hiding') + ' · ' + label)


def _discard(widget):
    widget.setParent(None)
    widget.deleteLater()


class _Face(QFrame):
    def __init__(self, editor, index, side):
        super().__init__()
        self.editor, self.index, self.side = editor, index, side
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.title = _button('', lambda: editor.activate(index, side))
        self.title.setObjectName('faceTitle')
        self.add = _button('', lambda: editor.choose(index, side, self.add))
        self.add.setObjectName('addMember')
        self.blanks = []
        box = QVBoxLayout(self)
        box.setContentsMargins(1, 1, 1, 1)
        box.setSpacing(_GAP)
        for button in (self.title, self.add):
            box.addWidget(button)

    def sync(self, group, count, members):
        active = group['flipped'] == (self.side == 'back')
        name = 'activeFace' if active else 'otherFace'
        if self.objectName() != name:
            self.setObjectName(name)
            for widget in (self, self.title):
                widget.style().unpolish(widget)
                widget.style().polish(widget)
                widget.update()
        label = _side_label(self.side)
        self.title.setText(label)
        self.title.setAccessibleDescription(_tr('当前显示', 'Current face') if active else '')
        self.title.setToolTip(_tr('显示这一面', 'Show this face'))
        self.add.setText(_tr('＋ 添加模块', '+ Add module'))
        self.add.setAccessibleName(f"{group['name']} · {label} · {self.add.text()}")
        self.pids = group[self.side]
        self.rows = [members[pid] for pid in self.pids]
        for row in self.rows:
            row.sync(self)
        needed = count - len(self.rows)
        while len(self.blanks) > needed:
            _discard(self.blanks.pop())
        while len(self.blanks) < needed:
            blank = QLabel('—')
            blank.setObjectName('emptySlot')
            blank.setAlignment(Qt.AlignmentFlag.AlignCenter)
            blank.setFixedHeight(_ROW)
            self.blanks.append(blank)
        # Insert only displaced rows; Qt transfers the existing widget between layouts.
        for i, row in enumerate(self.rows + self.blanks, 1):
            if self.layout().indexOf(row) != i:
                self.layout().insertWidget(i, row)
                row.show()

    def slot(self, y, pid):
        position = sum(y > row.geometry().center().y() for row in self.rows)
        if not self.editor.floating:
            pinned = sum(map(flip.pinned_member, self.pids))
            position = min(position, pinned) if flip.pinned_member(pid) else max(position, pinned)
        above = self.rows[position - 1] if position else self.title
        return position, above.geometry().bottom() + 1 + _GAP // 2


class _Group(QWidget):
    def __init__(self, board, index):
        super().__init__()
        self.editor = board.editor
        self.title = _GroupTitle(board)
        self.title.index = index
        self.title.setObjectName('groupName')
        self.title.setFixedHeight(_CONTROL)
        self.title.clicked.connect(lambda: self.editor.rename(index))
        self.show_button = QCheckBox()
        self.show_button.setObjectName('showButton')
        self.show_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_button.clicked.connect(lambda checked: self.editor.set_show_button(index, checked))
        self.rename = _button('', lambda: self.editor.rename(index))
        self.dissolve = _button('', lambda: self.editor.dissolve(index))
        self.default = QLabel()
        header = QFrame()
        header.setObjectName('groupGrip')
        header.setFixedHeight(_CONTROL)
        head = QHBoxLayout(header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(0)
        head.addWidget(self.title, 1)
        for widget in (self.show_button, self.rename, self.dissolve, self.default):
            head.addWidget(widget)
        self.faces = [_Face(self.editor, index, s) for s in flip.SIDES]
        self.numbers = QVBoxLayout()
        self.numbers.setSpacing(_GAP)
        self.numbers.addStretch()
        self.numbers.addStretch()
        faces = QHBoxLayout()
        faces.setSpacing(0)
        faces.addWidget(self.faces[0], 1)
        faces.addLayout(self.numbers)
        faces.addWidget(self.faces[1], 1)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(_GAP)
        box.addWidget(header)
        box.addLayout(faces)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _fit_header(self):
        # Reserve a draggable title. Shorten the checkbox first; the title
        # itself can also rename the group if the duplicate action won't fit.
        tail = self.default if self.dissolve.isHidden() else self.dissolve
        available = self.width() - 96 - tail.sizeHint().width() - self.rename.sizeHint().width()
        self.show_button.setText(_tr('显示按钮', 'Show button'))
        if self.show_button.sizeHint().width() > available:
            self.show_button.setText(_tr('按钮', 'Button'))
        self.rename.setVisible(self.show_button.sizeHint().width() <= available)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_header()

    def sync(self, group, saved, members):
        pinned = flip.pinned(group, floating=self.editor.floating)
        self.title.pinned = pinned
        self.title.setCursor(Qt.CursorShape.PointingHandCursor if pinned else Qt.CursorShape.OpenHandCursor)
        hint = _tr('固定在顶部', 'Pinned to top') if pinned else _tr('拖动排序', 'Drag to reorder')
        self.title.setToolTip(group['name'] + ' · ' + hint + _tr(' · 点击重命名', ' · Click to rename'))
        prefix = _tr('固定  ', 'Top  ') if pinned else ''
        self.title.setText(f"{prefix}{self.title.index + 1}  {group['name']}".replace('&', '&&'))
        self.show_button.setAccessibleName(group['name'] + _tr(' · 显示按钮', ' · Show button'))
        self.show_button.setToolTip(_tr(
            '在窗口左上角显示本组的翻面按钮。\n可以提前设置，正反两面都有模块时才显示。',
            'Show this group’s flip button in the top-left corner of the window.\n'
            'You can set this in advance. The button appears only when both faces have modules.'))
        # The suggested pair has no button until the user creates the group.
        self.show_button.setChecked(saved and group.get('showButton', True))
        self.rename.setText(_tr('重命名', 'Rename'))
        self.dissolve.setText(_tr('解散', 'Dissolve'))
        self.dissolve.setVisible(saved)
        self.default.setText(_tr('默认组合', 'Default'))
        self.default.setVisible(not saved)
        self._fit_header()
        count = max(1, len(group['front']), len(group['back']))
        while self.numbers.count() - 2 > count:
            _discard(self.numbers.takeAt(count + 1).widget())
        while self.numbers.count() - 2 < count:
            i = self.numbers.count() - 1
            label = QLabel(str(i))
            label.setObjectName('rowNumber')
            label.setFixedSize(16, _ROW)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.numbers.insertWidget(i, label)
            label.show()
        for face in self.faces:
            face.sync(group, count, members)


class _Board(QWidget):
    """One drop surface: a stationary pointer can traverse faces while scrolling."""
    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.setAcceptDrops(True)
        self.cards = []
        self.members = {}
        self.empty = QLabel()
        self.empty.setWordWrap(True)
        box = QVBoxLayout(self)
        # Leave room for a two-line hint above three groups in the compact editor.
        box.setContentsMargins(0, _GAP, 0, _GAP)
        box.setSpacing(_GROUP_GAP)
        box.addWidget(self.empty)
        box.addStretch()
        self.line = QFrame(self)
        self.line.setObjectName('insertLine')
        self.line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.line.hide()
        self.source = None
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._scroll_tick)

    def sync(self, groups, saved):
        self.empty.setText(_tr('新建一组，把要一起显示的模块放在同一面。',
                               'Create a group, then place related modules on the same face.'))
        self.empty.setVisible(not groups)
        pids = {p for g in groups for s in flip.SIDES for p in g[s]}
        for pid in self.members.keys() - pids:
            _discard(self.members.pop(pid))
        for pid in pids - self.members.keys():
            self.members[pid] = _MemberRow(self, pid)
        for i, group in enumerate(groups):
            if i == len(self.cards):
                card = _Group(self, i)
                self.cards.append(card)
                self.layout().insertWidget(i + 1, card)
            self.cards[i].sync(group, saved, self.members)
            self.cards[i].show()
        while len(self.cards) > len(groups):
            _discard(self.cards.pop())
        # Moving a row can invalidate a face already visited above. Settle the
        # final heights bottom-up before the scroll area paints the next frame.
        if self.isVisible():
            for card in self.cards:
                for face in card.faces:
                    face.layout().activate()
                card.layout().activate()

    def drag(self, source, origin):
        if self.source is not None or source.pinned or not source.isEnabled():
            return
        group_drag = not isinstance(source, _Member)
        before = self.editor._editable_groups() if group_drag else self.editor._groups()
        bar = self.editor.scroll.verticalScrollBar()
        offset = bar.value()
        drag = QDrag(source)
        mime = QMimeData()
        mime.setData(_MIME, b'move')
        drag.setMimeData(mime)
        drag.setPixmap(source.grab())
        drag.setHotSpot(origin)
        self.source, self.mime = source, mime
        self.pending = None
        self.refresh_pending = False
        _begin_panel_drag()
        try:
            place = getattr(self.editor.main, 'workspace_member_drag', None)
            if isinstance(source, _Member) and not self.editor.floating and callable(place):
                action = place(source.pid, drag)
            else:
                action = drag.exec(Qt.DropAction.MoveAction)
        finally:
            _end_panel_drag()
            # The nested drag loop can close the floating editor and destroy
            # its child timer, indicator and drag source before exec returns.
            self.source = self.mime = None
            if not sip.isdeleted(drag):
                drag.deleteLater()
            if not sip.isdeleted(self):
                self._clear()
                if self.refresh_pending and self.isVisible():
                    self.editor.refresh()
        if sip.isdeleted(self) or not self.isVisible() or sip.isdeleted(source):
            return
        # dropEvent runs inside exec(). Never mutate the live workspace there,
        # even via singleShot: a nested event loop can dispatch it too early.
        current = self.editor._editable_groups() if group_drag else self.editor._groups()
        if action != Qt.DropAction.MoveAction or self.pending is None or before != current:
            bar.setValue(offset)
            return
        if isinstance(source, _Member):
            index, side, position = self.pending
            self.editor.put(index, side, source.pid, position)
        else:
            groups = flip.move_group(before, source.index, self.pending, floating=self.editor.floating)
            if groups != before:
                self.editor.main.workspace_set_faces(groups)

    def _target(self, point):
        if not self.rect().contains(point) or not self.cards:
            self.line.hide()
            return None
        if isinstance(self.source, _Member):
            for card in self.cards:
                if not card.geometry().contains(point):
                    continue
                for face in card.faces:
                    local = face.mapFrom(self, point)
                    if face.rect().contains(local):
                        slot, y = face.slot(local.y(), self.source.pid)
                        start = face.mapTo(self, QPoint(2, y))
                        self.line.setGeometry(start.x(), start.y() - 1, face.width() - 4, _GAP)
                        self.line.show()
                        return face.index, face.side, slot
            self.line.hide()
            return None
        slot = sum(c.title.pinned or point.y() > c.geometry().center().y() for c in self.cards)
        y = (self.cards[slot].y() - _GROUP_GAP // 2 if slot < len(self.cards)
             else self.cards[-1].geometry().bottom() + 1 + _GROUP_GAP // 2)
        self.line.setGeometry(0, y - 1, self.width(), 2)
        self.line.show()
        return slot

    def _clear(self):
        self.timer.stop()
        self.line.hide()

    def dragEnterEvent(self, event):
        if (self.source is not None and event.mimeData().hasFormat(_MIME)
                and (event.source() is self.source or event.mimeData() is self.mime)):
            self.line.raise_()
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if self.source is None:
            return
        point = event.position().toPoint()
        viewport = self.editor.scroll.viewport()
        self.pointer = self.mapTo(viewport, point)
        edge = min(40, viewport.height() // 3)
        y = self.pointer.y()
        self.speed = (max(0, y + edge - viewport.height()) - max(0, edge - y)) // 3
        if self.speed and not self.timer.isActive():
            self.timer.start()
        elif not self.speed:
            self.timer.stop()
        if self._target(point) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def _scroll_tick(self):
        scroll = self.editor.scroll
        bar = scroll.verticalScrollBar()
        old = bar.value()
        bar.setValue(old + self.speed)
        if old == bar.value():
            self.timer.stop()
        else:
            self._target(self.mapFrom(scroll.viewport(), self.pointer))

    def dragLeaveEvent(self, event):
        self._clear()

    def dropEvent(self, event):
        if self.source is not None:
            self.pending = self._target(event.position().toPoint())
            if self.pending is not None:
                event.acceptProposedAction()
        self._clear()


class FlipEditor(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setObjectName('flipEditor')
        self.colors = None
        self.icons = {}
        self._signature = None
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.tip = QLabel()
        self.tip.setWordWrap(True)
        row.addWidget(self.tip, 1)
        self.create = _button('', self.add_group)
        self.create.setObjectName('addGroup')
        row.addWidget(self.create)
        box.addLayout(row)
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self.board = _Board(self)
        self.scroll.setWidget(self.board)
        self.board.setAutoFillBackground(False)
        box.addWidget(self.scroll)

    @property
    def floating(self):
        return getattr(self.main, 'floating_scope', False)

    def _saved(self):
        return flip.groups(self.main.cfg, floating=self.floating)

    def _modules(self, groups):
        offered = getattr(self.main, 'face_modules', registry.all_face_ids(floating=self.floating))
        assigned = (p for g in groups for s in flip.SIDES for p in g[s])
        return tuple(dict.fromkeys((*offered, *assigned)))

    def _locked(self, modules):
        locked = getattr(self.main, 'face_locked', ())
        return frozenset(filter(locked, modules) if callable(locked) else locked)

    def _render_icon(self, pid, c):
        preview = QPixmap(128, 72)
        preview.fill(Qt.GlobalColor.transparent)
        with QPainter(preview) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            _preview(p, pid, QColor(c['text']), QColor(c['border']))
        return QIcon(preview)

    def icon(self, pid):
        icon = self.icons.get(pid)
        if icon is None:
            c = self.colors or workspace_theme(self.main)
            icon = self._render_icon(pid, c)
            self.icons[pid] = icon
        return icon

    def _groups(self, saved=None):
        if saved is None:
            saved = self._saved()
        groups = flip.normalize(saved, floating=self.floating)
        display = getattr(self.main, 'workspace_display_faces', None)
        if not groups and not self.floating:
            # The suggested pair uses the same legacy slots as a saved pair.
            # Resolve both through the host without persisting a page visit.
            if callable(display):
                visible = self.main.workspace_visible
                paired = visible(flip.WHEEL) and any(visible(p) for p in registry.LAB_PANELS)
            else:
                offered = self._modules([])
                paired = all(p in offered and self.main.workspace_visible(p) for p in registry.PICKER_KEYS)
            if paired:
                groups = [{'name': _tr('取色', 'Picker'), 'front': [flip.WHEEL], 'back': [flip.LAB],
                           'flipped': self.main.stack.currentIndex() == 1}]
        return display(groups) if callable(display) else groups

    def _editable_groups(self):
        return flip.normalize(self._saved(), floating=self.floating) or self._groups()

    def put(self, index, side, pid, position=None):
        groups = self._groups()
        if pid not in self._modules(groups) or pid in self._locked((pid,)):
            return
        if index is not None and (not 0 <= index < len(groups) or side not in flip.SIDES
                                  or (position is None and pid in groups[index][side])):
            return
        result = flip.assign(groups, index, side, pid, position, floating=self.floating)
        if result != groups:
            self.main.workspace_set_faces(result, enable=pid)

    def activate(self, index, side):
        groups = self._editable_groups()
        if not 0 <= index < len(groups):
            return
        if groups[index]['flipped'] != (side == 'back'):
            groups[index]['flipped'] = side == 'back'
            self.main.workspace_set_faces(groups)

    def set_show_button(self, index, checked):
        # Keep saved shared picker IDs (and their hotkey targets) intact. Only
        # the implicit pair needs to be materialized from the displayed faces.
        groups = self._editable_groups()
        if not 0 <= index < len(groups):
            return
        if checked:
            groups[index].pop('showButton', None)
        else:
            groups[index]['showButton'] = False
        self.main.workspace_set_faces(groups)

    def add_group(self):
        groups = self._editable_groups()
        names = {g['name'] for g in groups}
        number = 1
        while (name := _tr(f'组合 {number}', f'Group {number}')) in names:
            number += 1
        groups.append({'name': name, 'front': [], 'back': [], 'flipped': False})
        self.main.workspace_set_faces(groups)
        QTimer.singleShot(0, self._scroll_to_new_group)

    def _scroll_to_new_group(self):
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def dissolve(self, index):
        groups = self._editable_groups()
        if not 0 <= index < len(groups):
            return
        groups.pop(index)
        self.main.workspace_set_faces(groups)

    def rename(self, index):
        before = self._editable_groups()
        if not 0 <= index < len(before):
            return
        name, ok = QInputDialog.getText(self, _tr('重命名', 'Rename'), _tr('组名', 'Group name'),
                                        text=before[index]['name'])
        if not ok:
            return
        groups = self._editable_groups()
        if groups != before or not 0 <= index < len(before):
            return
        cleaned = ' '.join(name.split())[:24]
        if not cleaned or not cleaned.isprintable():
            return
        groups[index]['name'] = cleaned
        self.main.workspace_set_faces(groups)

    def choose(self, index, side, button):
        groups = self._groups()
        if not 0 <= index < len(groups) or side not in flip.SIDES:
            return
        # Keep one level in library order. Scroll on short screens instead of
        # letting Qt split the list into multiple wide columns.
        modules = [p for p in self._modules(groups) if p != flip.WHEEL]
        if not modules:
            return
        menu = QMenu(self)
        c = self.colors
        menu.setToolTipsVisible(True)
        menu.setStyleSheet(f'''
            QMenu {{background:{c['bg']};color:{c['text']};border:1px solid {c['border']};menu-scrollable:1;}}
            QMenu::item {{padding:2px 12px 2px 24px;}}
            QMenu::item:selected {{background:{c['selected']};color:{c['selected_text']};}}
            QMenu::item:disabled {{background:{c['bg']};color:{c['disabled']};}}
            QMenu::separator {{height:1px;background:{c['border']};margin:3px 6px;}}
        ''')
        menu.ensurePolished()
        owners = {p: (i, s) for i, g in enumerate(groups) for s in flip.SIDES for p in g[s]}
        locked = self._locked(modules)
        state = self.main.library_state() if hasattr(self.main, 'library_state') else self.main
        added = getattr(state, 'workspace_visible', None)
        previous = None
        for pid in modules:
            category = registry.module_category(pid)
            if previous and previous != category:
                menu.addSeparator()
            previous = category
            label = face_module_label(pid, qualified=True)
            owner = owners.get(pid)
            reason = hint = tip = ''
            if pid in locked:
                reason = _locked_reason()
            elif owner == (index, side):
                reason = _tr('已在本面', 'Already on this face')
            elif owner:
                source, face = owner
                name = groups[source]['name']
                short = menu.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 112)
                hint = _move_label(source, short, face)
                tip = _move_label(source, name, face)
            elif callable(added) and added(pid):
                hint = tip = _ungrouped_label()
            text = label + ('\t' + (reason or hint) if reason or hint else '')
            action = menu.addAction(self.icon(pid), text.replace('&', '&&'))
            action.setData(pid)
            action.setEnabled(not reason)
            if tip:
                action.setToolTip(label + ' · ' + tip)
        try:
            action = menu.exec(button.mapToGlobal(button.rect().bottomLeft()))
            # The nested menu loop can refresh, reorder or remove the target.
            if action and action.isEnabled() and action.data() in modules and groups == self._groups():
                self.put(index, side, action.data())
        finally:
            menu.deleteLater()

    def _theme(self, c):
        from ui.dialog_theme import dialog_qss

        self.colors = c
        self.setStyleSheet(f'''
            #flipEditor, QScrollArea {{background: {c['bg']};}}
            QLabel, QPushButton {{color:{c['text']}; background:transparent; border:none;}}
            QPushButton {{border-radius:1px; padding:0 2px;}}
            QPushButton#addGroup, QPushButton#addMember {{background:{c['card']};color:{c['card_text']};padding:0 4px;}}
            QFrame#groupGrip {{background:{c['bar_bg']};border:none;}}
            #groupGrip QPushButton, #groupGrip QLabel {{color:{c['bar_text']};padding:0 4px;}}
            #groupGrip QCheckBox {{color:{c['bar_text']};background:transparent;spacing:3px;padding:0 4px;}}
            #groupGrip QCheckBox::indicator {{width:12px;height:12px;border:1px solid {c['bar_text']};border-radius:1px;}}
            #groupGrip QCheckBox::indicator:checked {{background:{blend_colors(c['bar_accent'], '#000000', .35)};
                border-color:{c['bar_accent']};image:url("{_CHECKBOX_CHECK_ICON}");}}
            #groupGrip QPushButton#groupName {{text-align:left;padding-left:14px;}}
            #groupGrip QPushButton:hover, #groupGrip QCheckBox:hover {{background:{c['bar_hover_bg']};color:{c['bar_text']};}}
            QLabel#rowNumber, QPushButton#removeMember {{color:{c['muted']};}}
            QPushButton:disabled {{color:{c['disabled']};}}
            QLabel#emptySlot {{color:{c['muted']};border:1px dashed {c['border']};border-radius:1px;}}
            QFrame#insertLine {{background:{c['accent']};border:none;border-radius:1px;}}
            QFrame#activeFace, QFrame#otherFace {{border:1px solid {c['border']};border-radius:1px;}}
            QFrame#activeFace {{border-color:{c['accent']};}}
            QPushButton#faceTitle {{color:{c['muted']};}}
            #activeFace QPushButton#faceTitle {{background:{c['selected']};color:{c['selected_text']};}}
            QPushButton:hover, #addGroup:hover, #addMember:hover {{background:{c['hover']};color:{c['hover_text']};}}
            {vertical_scrollbar_qss(c['muted'], c['muted'])}
            {dialog_qss(bg=c['bg'], bar_bg=c['bar_bg'], accent=c['accent'], font_size=12)}
        ''')
        self.icons.clear()
        for pid in registry.all_face_ids():
            self.icons[pid] = self._render_icon(pid, c)

    def refresh(self):
        if self.board.source is not None:
            # A scope update must not delete the native drag's owner mid-gesture.
            self.board.refresh_pending = True
            return
        saved = self._saved()
        groups = self._groups(saved)
        c = workspace_theme(self.main)
        self.locked = self._locked(p for g in groups for s in flip.SIDES for p in g[s])
        english = i18n.get_language() == i18n.LANG_EN
        dynamic = tuple((pid, registry.module_title(pid, english=english))
                        for pid in registry.dynamic_color_group_ids())
        signature = (groups, bool(saved), self.floating, self.locked, i18n.get_language(), c, dynamic)
        if self._signature == signature:
            return
        self._signature = signature
        if c != self.colors:
            self._theme(c)
        self.tip.setText(_tr('拖动组名或模块排序，点正反面预览。',
                             'Drag to sort. Click to preview.'))
        self.create.setText(_tr('＋ 新建组', '+ New group'))
        self.create.setEnabled(len(groups) < len(registry.all_face_ids(floating=self.floating)))
        self.board.sync(groups, bool(saved))
