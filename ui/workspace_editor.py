"""A transient sidecar for the real palette; no second copy of the layout."""
from ui.lazy_views import notify_settings
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QMimeData, QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QDrag, QKeySequence, QPainter, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core import config, i18n
from ui.panels import registry
from ui.panels.drag import DropIndicator, is_panel_drag_active, library_drag, on_panel_drag_change
from ui.panels.edit_controls import module_label, on_language_change
from ui.panels.edit_history import EditHistory
from ui.settings.settings_helpers import NonScrollComboBox
from ui.theme_contrast import blend_colors
from ui.workspace_library import ModuleLibrary
from ui.workspace_presets import PresetsPage, preset_names, sync_preset_settings
from ui.workspace_switcher import WorkspaceSwitcher
from ui.workspace_theme import tr_bi as _tr
from ui.workspace_theme import workspace_theme

_FLOAT_MIME = 'application/x-colorink-local-module'


def _fit_editor(widget, screen):
    area = screen.availableGeometry().adjusted(6, 6, -6, -6)
    height = 552
    if widget.switcher:
        height += widget.switcher.sizeHint().height() + widget.layout().spacing()
    widget.resize(min(330, area.width()), min(height, area.height()))
    return area


def free_position(main, widget, anchor, screen, x, y):
    """Prefer the adjacent edge; avoid covering editors on a crowded screen."""
    width, height = widget.width(), widget.height()
    tools = [main.editor_for(), *main._float_editors.values()]
    windows = {main, *main.floating_windows().values(), *main._float_editors}
    occupied = [(w.frameGeometry(), 4 if w in tools else 2 if w is anchor else 1)
                for w in [*tools, *windows] if w and w is not widget and w.isVisible()]
    xs, ys = [x, screen.left(), screen.right()-width+1], [y, screen.top(), screen.bottom()-height+1]
    for box, _ in occupied:
        xs.extend((box.left()-width-6, box.right()+7))
        ys.extend((box.top()-height-6, box.bottom()+7))

    def score(point):
        box = QRect(point, widget.size())
        overlap = 0
        for other, weight in occupied:
            common = other.intersected(box)
            overlap += weight * common.width() * common.height()
        return overlap, (point - QPoint(x, y)).manhattanLength()

    lefts = {max(screen.left(), min(i, screen.right()-width+1)) for i in xs}
    tops = {max(screen.top(), min(j, screen.bottom()-height+1)) for j in ys}
    return min((QPoint(i, j) for i in sorted(lefts) for j in sorted(tops)), key=score)


class WorkspaceEditor(QWidget):
    def __init__(self, main, session=None):
        super().__init__(main, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint)
        self.main = main
        self.setObjectName('workspaceEditor')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.session = session or main
        self._target = session._workspace_window if session else None
        self._drag_pid = None
        self._edit_history = EditHistory()
        self._elements = None
        self._manual_position = False
        self._drag_origin = None
        box = QVBoxLayout(self)
        box.setContentsMargins(4, 1, 4, 4)
        box.setSpacing(3)
        header = QHBoxLayout()
        header.setSpacing(1)
        box.addLayout(header)
        self.title = QLabel()
        self.title.setObjectName('editorTitle')
        # Long window names must yield to the actions, not widen the library.
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title.setMinimumWidth(72)
        self.title.setCursor(Qt.CursorShape.SizeAllCursor)
        self.title.installEventFilter(self)
        header.addWidget(self.title, 1)
        self.undo = self._button(header, self._undo)
        self.redo = self._button(header, self._redo)
        self.cancel = self._button(header, lambda: main.finish_workspace(self._target, cancel=True))
        self.done = self._button(header, lambda: main.finish_workspace(self._target))
        for button in (self.undo, self.redo, self.cancel, self.done):
            button.setProperty('titleAction', True)
        self.done.setObjectName('finishWorkspace')
        self.nav = QHBoxLayout()
        self.nav.setSpacing(1)
        box.addLayout(self.nav)
        self.tabs = QButtonGroup(self)
        self.nav_buttons = []
        for i in range(4):
            b = self._button(self.nav, lambda _, idx=i: self.select(idx), stretch=1)
            b.setCheckable(True)
            self.tabs.addButton(b, i)
            self.nav_buttons.append(b)
        # Preserve existing page ids while keeping the visual editing tools together.
        self.nav.insertWidget(1, self.nav_buttons[3], 1)
        self.flips = None
        self._presets = None
        self._active = False
        self.detail = QWidget()
        row = QHBoxLayout(self.detail)
        row.setContentsMargins(0, 0, 0, 0)
        self.back = self._button(row, lambda: self.select(0))
        self.caption = QLabel()
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.caption, 1)
        box.addWidget(self.detail)
        self.pages = QStackedWidget()
        box.addWidget(self.pages, 1)
        if session:
            self._init_float_pages()
        else:
            self.library = ModuleLibrary(main, initial_refresh=False)
            self.pages.addWidget(self.library)
            self.library.toggled.connect(main.workspace_toggle)
            self.library.customize.connect(main.workspace_customize)
            self.library.hovered.connect(main.workspace_highlight)
            self.library.dragStarted.connect(main.workspace_drag)
        create = QHBoxLayout()
        self.create_float = self._button(create, main.create_floating_workspace, 1)
        box.addLayout(create)
        self.binding = QWidget()
        row = QHBoxLayout(self.binding)
        row.setContentsMargins(4, 0, 4, 0)
        self.app = NonScrollComboBox()
        self.assignment = NonScrollComboBox()
        for key, label in [('csp', 'CSP'), ('ps', 'Photoshop'), ('sai', 'SAI 2'),
                           ('udm', '优动漫 PAINT'), ('photocraft', 'PhotoCraft')]:
            self.app.addItem(label, key)
        for c in (self.app, self.assignment):
            c.setObjectName('workspaceBinding')
            c.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            row.addWidget(c, 1)
        self.app.currentIndexChanged.connect(self._refresh_binding)
        self.assignment.activated.connect(self._bind)
        box.addWidget(self.binding)
        self.hint = QLabel()
        self.hint.setObjectName('workspaceHint')
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setWordWrap(True)
        box.addWidget(self.hint)
        self.switcher = None
        if not session:
            self.nav_buttons[2].hide()
            self.switcher = WorkspaceSwitcher(self)
            box.addWidget(self.switcher)
        QShortcut(QKeySequence.StandardKey.Undo, self, activated=self._undo)
        QShortcut(QKeySequence.StandardKey.Redo, self, activated=self._redo)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self._escape)
        # A single queued signal per committed action; never poll the UI.
        self._awaiting_drop = False
        on_panel_drag_change(self._drag_changed)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self._record_if_idle)
        on_language_change(self._on_language_changed)
        main.installEventFilter(self)

    def _button(self, row, callback, stretch=0):
        button = QPushButton()
        button.setProperty('workspaceAction', True)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedHeight(20)
        button.clicked.connect(callback)
        row.addWidget(button, stretch)
        return button

    def paintEvent(self, event):
        # Paint behind the whole header layout, including margins and gaps.
        if hasattr(self, '_theme'):
            with QPainter(self) as painter:
                bottom = self.title.geometry().bottom() + self.layout().spacing() // 2
                painter.fillRect(0, 0, self.width(), bottom + 1, QColor(self._chrome.bar_bg))

    def _current_slider_style(self):
        eff_fn = getattr(self.main, 'effective_appearance', None)
        eff = eff_fn() if callable(eff_fn) else None
        return getattr(eff, 'slider_style', None)

    def _sync_theme(self):
        if not self._active:
            return
        c = workspace_theme(self.main)
        slider_style = self._current_slider_style()
        if (c == self._theme and self._chrome == self.main._floating_chrome
                and slider_style == getattr(self, '_slider_style', None)):
            return
        self._slider_style = slider_style
        self._style(c)
        # Hidden pages refresh on selection. Don't reselect the active page
        # or route appearance changes through workspace undo history.
        page = self.pages.currentWidget()
        if page is getattr(self, '_preview', None):
            page = self._elements
        if hasattr(page, 'apply_theme'):
            page.apply_theme()
        elif hasattr(page, 'refresh'):
            page.refresh()

    def _style(self, theme=None):
        c = theme or workspace_theme(self.main)
        self._theme = c
        self._language = i18n.get_language()
        self._slider_style = self._current_slider_style()
        if getattr(self._target, '_workspace_draft', False):
            self._target.apply_chrome(self.main._floating_chrome)
            self._target._draft_hint.setStyleSheet(f"color: {c['muted']}; font-size: 11px;")
        bg, ink = c['bg'], c['text']
        chrome = self._chrome = self.main._floating_chrome
        bar, title = chrome.bar_bg, chrome.bar_text
        title_size = max(9, min(chrome.font_size, 13))
        body_size = min(12, title_size + 1)
        edge = max(0, chrome.border_width)
        self.layout().setContentsMargins(edge + 1, 0, edge + 1, edge + 1)
        self.setStyleSheet(f'''
            #workspaceEditor {{ background: {bg}; border: {edge}px solid {chrome.border_color}; }}
            #workspaceEditor QWidget {{ font-size: {body_size}px; }}
            #workspaceEditor #groupGrip QWidget {{ font-size: {title_size}px; }}
            #editorTitle {{ color: {title}; font-size: {title_size}px; font-weight: bold; padding-left: 3px; }}
            #workspaceHint {{ color: {c['muted']}; font-size: 10px; padding: 1px; }}
            QPushButton[workspaceAction=true], QComboBox#workspaceBinding {{
                background: {c['card']}; color: {c['card_text']}; border: none;
                border-radius: 1px; padding: 0 5px; font-size: {body_size}px; min-height: 18px; }}
            QComboBox#workspaceBinding QAbstractItemView {{ background: {bg}; color: {ink};
                border: 1px solid {c['border']}; selection-background-color: {c['selected']};
                selection-color: {c['selected_text']}; }}
            QPushButton[workspaceAction=true]:hover {{ background: {c['hover']}; color: {c['hover_text']}; }}
            QPushButton[workspaceAction=true][checkable=true] {{ padding: 0 2px; }}
            QPushButton[workspaceAction=true]:checked {{ background: {c['selected']};
                color: {c['selected_text']}; font-weight: bold; }}
            QPushButton[workspaceAction=true]:disabled {{ color: {blend_colors(c['card'], c['card_text'], .45)}; }}
            QPushButton[titleAction=true] {{ background: {bar}; color: {title};
                min-width: 32px; padding: 0 2px; font-size: {title_size}px; }}
            QPushButton[titleAction=true]:hover {{ background: {blend_colors(bar, title, .18)}; color: {title}; }}
            QPushButton[titleAction=true]:disabled {{ background: {bar}; color: {blend_colors(bar, title, .42)}; }}
            QPushButton#finishWorkspace {{ color: {c['bar_accent']}; font-weight: bold; }}
        ''')
        self.caption.setStyleSheet(f'color: {ink}; font-weight: bold;')
        if self.switcher:
            self.switcher.apply_theme(c)
        self._update_target()
        self.create_float.setText(_tr('＋ 新建浮窗', '＋ New floating window'))
        for button, label, key in ((self.undo, _tr('撤销', 'Undo'), QKeySequence.StandardKey.Undo),
                                   (self.redo, _tr('重做', 'Redo'), QKeySequence.StandardKey.Redo)):
            button.setText(label)
            button.setAccessibleName(label)
            shortcut = QKeySequence(key).toString(QKeySequence.SequenceFormat.NativeText)
            button.setToolTip(f'{label} ({shortcut})')
        self.cancel.setText(_tr('取消', 'Cancel'))
        self.cancel.setToolTip(_tr('放弃本次修改并退出 (Esc)', 'Discard these edits and exit (Esc)'))
        self.done.setText(_tr('完成', 'Done'))
        self.done.setToolTip(_tr('保留修改并退出', 'Keep changes and exit'))
        self.title.setAccessibleDescription(_tr(
            '拖动标题移动编辑器，双击回到窗口旁。',
            'Drag to move the editor. Double-click to return it to its window.'))
        self.back.setText(_tr('‹ 模块库', '‹ Modules'))
        for b, name in zip(self.nav_buttons, [_tr('模块库', 'Modules'), _tr('布局', 'Layout'),
                                              _tr('预设', 'Presets'), _tr('翻面组', 'Faces')]):
            b.setText(name)

    def _on_language_changed(self):
        if not self._active:
            return
        self._style()
        self._sync_page_labels()
        page = self.pages.currentWidget()
        if page is getattr(self, "_preview", None):
            page = self._elements
        if getattr(page, "pid", None) is not None:
            page.apply_theme()
            page.refresh(self.main.settings_sidebar._workspace_config())
        elif hasattr(page, "apply_theme"):
            page.apply_theme()
        elif hasattr(page, "refresh"):
            page.refresh()
        if self._target is None:
            self._refresh_binding()

    def _update_target(self):
        name = i18n.tr('编辑工作区')
        if self._target is not None:
            label = self._target.windowTitle()
            name = _tr('编辑浮窗 · ', 'Float · ') + label
        text = name
        if self._target is not None:
            ids = self._target.panel_ids
            if not ids:
                text = _tr('新建浮窗', 'New window')
            elif len(ids) > 1:
                first = registry.panel(ids[0])
                first_label = (registry.module_title(
                    ids[0], english=i18n.get_language() == i18n.LANG_EN)
                    if first else ids[0])
                text = _tr('浮窗 · ', 'Float · ') + first_label + f' +{len(ids)-1}'
        width = self.title.contentsRect().width()
        self.title.setText(self.title.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, width))
        self.title.setToolTip(name)
        self.setWindowTitle(name)

    @property
    def presets(self):
        if self._presets is None:
            if self._target is None:
                page = PresetsPage(self.main, save_as=lambda: self.switcher.duplicate())
                page.presetsChanged.connect(self._refresh_binding)
                page.presetsChanged.connect(self.changed)
                page.selected.connect(self.switcher.select_preset)
                page.presetsChanged.connect(self.switcher.refresh)
            else:
                from ui.workspace_float_pages import FloatPresetsPage
                page = FloatPresetsPage(self.session)
            self._presets = page
            self.pages.addWidget(page)
        return self._presets

    def _init_float_pages(self):
        from ui.window.float_workspace import FloatScope
        from ui.workspace_flips import FlipEditor
        from ui.workspace_float_pages import FloatLayoutPage
        from ui.workspace_float_picker import (
            FloatPickerProperties,
            FloatSliderProperties,
        )
        scope = FloatScope(self.session)
        library = ModuleLibrary(scope, initial_refresh=False)
        library.toggled.connect(scope.toggle)
        library.customize.connect(scope.customize)
        library.hovered.connect(lambda pid: self.main.workspace_highlight(pid, self._target))
        library.dragStarted.connect(self._drag_float)
        self._float_layout = FloatLayoutPage(self.session)
        self._float_picker = FloatPickerProperties(self.session)
        self._float_slider = FloatSliderProperties(self.session)
        self.library, self.flips = library, FlipEditor(scope)
        for page in (self.library, self.flips, self._float_layout, self._float_picker, self._float_slider):
            self.pages.addWidget(page)

    def begin(self):
        if self._target is not None:
            self._target.installEventFilter(self)
        self.create_float.setVisible(self._target is None)
        if getattr(self, '_language', None) != i18n.get_language():
            self._style()
        else:
            self._active = True
            self._sync_theme()
            self._active = False
            self._update_target()
        self.select(0)
        self._edit_history.reset(self.session._workspace_state())
        if self.switcher:
            self.switcher.begin()
        self._reattach()
        self._sync_history_buttons()
        self._active = True

    def end(self):
        self._active = False
        self._settle.stop()
        self._awaiting_drop = False
        if self.switcher:
            self.switcher.end()
        self._drag_origin = None
        if self._target is not None:
            self._target.removeEventFilter(self)
        self.main.workspace_highlight('')
        self.hide()
        self._edit_history.reset()
        self._sync_history_buttons()

    @property
    def _history(self):
        """Legacy undo depth and indexing; excludes the redo branch."""
        return self._edit_history.past

    def history_states(self):
        """Rebase both branches in place. The current snapshot is always last."""
        return self._edit_history.states()

    def _reattach(self):
        self._drag_origin = None
        self._manual_position = False
        self._anchor_position = None
        self._position()

    def fit_switcher(self):
        """Grow below the current page, moving up only at the screen edge."""
        self.layout().activate()
        area = _fit_editor(self, self.screen())
        self.move(self.x(), max(area.top(), min(self.y(), area.bottom() + 1 - self.height())))

    def _position(self):
        if self._manual_position:
            return
        g = (self._target or self.main).frameGeometry()
        screen = QApplication.screenAt(g.center()) or self.main.screen()
        # Changing rows can resize a palette on every slider tick. Keep the
        # editor still while its anchor's top/right edges haven't moved.
        anchor = (g.topLeft(), g.width(), screen.availableGeometry())
        if anchor == self._anchor_position:
            return
        self._anchor_position = anchor
        r = _fit_editor(self, screen)
        self.move(free_position(self.main, self, self._target or self.main, r, g.right()+7, g.top()))

    def _drag_float(self, pid, point):
        window = self._target
        if window is None or self.session._workspace_dragging:
            return
        self.main.workspace_highlight('')
        self._drag_pid, self._landing = pid, None
        if not window.panel_ids:
            self._empty_drop = DropIndicator(window.body)
        else:
            self._empty_drop = None
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(_FLOAT_MIME, pid.encode())
        drag.setMimeData(mime)
        image = self.library.drag_preview(pid)
        drag.setPixmap(image)
        drag.setHotSpot(QPoint(round(image.deviceIndependentSize().width() / 2), 10))
        self.session._workspace_dragging = True
        try:
            with library_drag(pid, (window.panel_host,)):
                action = drag.exec(Qt.DropAction.MoveAction)
        finally:
            self.session._workspace_dragging = False
            self._drag_pid = None
            if self._empty_drop is not None and not sip.isdeleted(self._empty_drop):
                self._empty_drop.hide()
                self._empty_drop.deleteLater()
            self._empty_drop = None
            if not sip.isdeleted(window):
                window.clear_drop_hint()
            if not sip.isdeleted(drag):
                drag.deleteLater()
            if not self._active and not sip.isdeleted(self):
                self.deleteLater()
        # The nested drag loop can close and reopen an editor on the same window.
        if (action == Qt.DropAction.MoveAction and self._landing and window is self._target
                and not sip.isdeleted(window) and self.main.editor_for(window) is self):
            snap = self.session.workspace_float_snapshot()
            if snap is not None:
                self.main._place_float_module(snap, pid, self._landing)
                for g in snap['groups']:
                    if pid in g['front' if g['flipped'] else 'back']:
                        g['flipped'] = not g['flipped']
                if self.session.workspace_float_apply(snap, select=pid):
                    window.panel_host.trigger_landing_animation(pid)

    def eventFilter(self, obj, event):
        typ = event.type()
        if self._target is not None and obj is self._target and self._drag_pid:
            if typ == QEvent.Type.DragLeave:
                if self._empty_drop is not None:
                    self._empty_drop.hide()
                obj.clear_drop_hint()
                return True
            if typ in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop):
                if not event.mimeData().hasFormat(_FLOAT_MIME):
                    return False
                point = event.position().toPoint()
                if typ == QEvent.Type.Drop:
                    self._landing = obj.drop_target_at(point) if obj.panel_ids else ('', '')
                    obj.clear_drop_hint()
                elif obj.panel_ids:
                    obj.show_drop_hint(point)
                elif self._empty_drop is not None:
                    self._empty_drop.show_drop(obj.body.rect().adjusted(4, 4, -4, -4), label=_tr('放到这里', 'Drop here'))
                event.acceptProposedAction()
                return True
        if obj is self.title:
            if typ == QEvent.Type.Resize:
                self._update_target()
            elif typ == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
                self._reattach()
            elif typ == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_origin = event.globalPosition().toPoint() - self.pos()
            elif (typ == QEvent.Type.MouseMove and self._drag_origin is not None
                  and event.buttons() & Qt.MouseButton.LeftButton):
                self._manual_position = True
                self.move(event.globalPosition().toPoint() - self._drag_origin)
            elif typ == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                # Let the pen cross display boundaries freely during the drag.
                # Fit to the destination only after release, including short displays.
                if self._drag_origin is not None and self._manual_position:
                    screen = QApplication.screenAt(event.globalPosition().toPoint()) or self.screen()
                    _fit_editor(self, screen)
                    # A manually parked editor may sit flush against an edge.
                    area = screen.availableGeometry()
                    self.move(max(area.left(), min(self.x(), area.right() + 1 - self.width())),
                              max(area.top(), min(self.y(), area.bottom() + 1 - self.height())))
                self._drag_origin = None
        elif (obj is self.main or obj is self._target) and self.main._workspace_active and self._active:
            if typ == QEvent.Type.StyleChange and obj is self.main:
                QTimer.singleShot(0, self._sync_theme)
            if obj is not (self._target or self.main):
                return False
            if typ in (QEvent.Type.Move, QEvent.Type.Resize) and not self.session._workspace_dragging:
                self._position()
            elif typ == QEvent.Type.Hide:
                self.hide()
            elif typ == QEvent.Type.Show:
                self.show()
        return super().eventFilter(obj, event)

    def closeEvent(self, event):
        self.main.finish_workspace(self._target)
        event.setAccepted(not self._active)

    def _escape(self):
        if self.switcher and not self.switcher.drawer.isHidden():
            self.switcher.toggle()
        else:
            self.cancel.click()

    def select(self, index):
        self.nav_buttons[index].setChecked(True)
        self.detail.hide()
        local = self._target is not None
        self.binding.setVisible(index == 2 and not local)
        self.create_float.setVisible(index == 0 and not local)
        if index == 0:
            self.library.refresh()
            self.pages.setCurrentWidget(self.library)
        elif index == 3:
            if self.flips is None:
                from ui.workspace_flips import FlipEditor
                self.flips = FlipEditor(self.main)
                self.pages.addWidget(self.flips)
            self.pages.setCurrentWidget(self.flips)
            self.flips.refresh()
        elif local:
            page = self._float_layout if index == 1 else self.presets
            page.refresh()
            self.pages.setCurrentWidget(page)
        elif index == 1:
            self._properties('layout')
        else:
            if not self.switcher.drawer.isHidden():
                self.switcher.toggle()
            if self.switcher.session and self.switcher.session.app:
                self.app.setCurrentIndex(self.app.findData(self.switcher.session.app))
            self.presets.refresh()
            self.pages.setCurrentWidget(self.presets)
            self._refresh_binding()
        self._sync_page_labels()

    def _sync_page_labels(self):
        """Translate the current location without navigating or changing the selection."""
        if not self.detail.isHidden():
            pid = self._pid
            spec = registry.panel(pid)
            caption = module_label(pid, spec.title if spec else pid)
            self.caption.setText(caption)
            return
        local = self._target is not None
        index = self.tabs.checkedId()
        hint = ''
        if index == 0:
            hint = (_tr('拖到模块中央堆叠，边缘平铺。带锁的模块已被其他窗口占用。',
                        'Drop in the center to stack or at an edge to tile. Locked modules are in use elsewhere.') if local else
                    _tr('点击添加或移除。拖到模块中央堆叠，边缘平铺。',
                        'Click to add or remove. Drop in the center to stack or at an edge to tile.'))
        elif index == 3:
            hint = _tr('点模块换面，拖动换组。点 × 移出组，保留模块。',
                       'Click to swap sides, drag between groups, × to ungroup.')
        elif not local and index == 1:
            hint = _tr('拖动主窗口里的面板抓手可调整位置。', 'Drag panel grips in the main window to rearrange.')
        elif not local and index == 2:
            hint = _tr('切换到左侧绘画软件时，自动使用右侧预设。',
                       'Switch to this preset when the selected app is active.')
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))

    def _properties(self, pid):
        self.main.settings_sidebar.notify_module_changed()
        prop = self.main.settings_sidebar.workspace_properties(pid, self.pages)
        if self.pages.indexOf(prop) < 0:
            self.pages.addWidget(prop)
        self.pages.setCurrentWidget(prop)

    def customize(self, pid):
        if pid == 'layout':
            self.select(1)
            return
        self.nav_buttons[0].setChecked(True)
        self.binding.hide()
        self.create_float.hide()
        self.detail.show()
        self.hint.hide()
        if pid == registry.PICKER:
            pid = registry.wheel_panel_id(self.main.cfg.get("colorSpaceModule", "hsv"))
        self._pid = pid
        local = self._target is not None
        picker = registry.is_wheel_panel(pid) or registry.is_lab_panel(pid) or pid == registry.PICKER
        if local and pid.startswith(registry.SLIDER_PREFIX):
            self._float_slider.set_panel(pid)
            self.pages.setCurrentWidget(self._float_slider)
        elif local and registry.is_lab_panel(pid):
            self._float_picker.set_panel(pid)
            self.pages.setCurrentWidget(self._float_picker)
        elif picker:
            self._show_elements()
        else:
            self._properties(pid)
        self._sync_page_labels()

    def _show_elements(self):
        from ui.workspace_elements import ElementsEditor

        if self._elements is None:
            self._elements = ElementsEditor(self.session, pid=self._pid)
            self._preview = QScrollArea()
            self._preview.setFrameShape(QFrame.Shape.NoFrame)
            self._preview.setWidgetResizable(True)
            self._preview.setWidget(self._elements)
            self._preview.viewport().setAutoFillBackground(False)
            self.pages.addWidget(self._preview)
        else:
            self._elements.set_panel(self._pid)
        self.pages.setCurrentWidget(self._preview)
        self._preview.verticalScrollBar().setValue(0)

    def _refresh_binding(self):
        self.assignment.clear()
        self.assignment.addItem(_tr('不自动切换', 'No auto-switch'), '')
        for key, label in preset_names(self.main.cfg).items():
            self.assignment.addItem(label, key)
        settings = self.main.cfg.get('workspaceByApp')
        value = settings.get(self.app.currentData()) if isinstance(settings, dict) else None
        if self.switcher and self.switcher.session:
            value = self.switcher.session.choices.get(self.app.currentData(), value)
        self.assignment.setCurrentIndex(max(0, self.assignment.findData(value)))

    def _bind(self, index):
        bindings = self.main.cfg.get('workspaceByApp')
        bindings = dict(bindings) if isinstance(bindings, dict) else {}
        app = self.app.currentData()
        if index > 0:
            bindings[app] = self.assignment.itemData(index)
        else:
            bindings.pop(app, None)
        self.main.cfg['workspaceByApp'] = bindings
        sync_preset_settings(self.main)
        if self.switcher and self.switcher.session:
            self.switcher.session.choices.pop(app, None)
        self.main._workspace_pending_app = None
        config.save_hotkey_config(self.main.cfg)
        self.changed()

    def request_commit(self):
        if not self._history_active():
            return
        if is_panel_drag_active():
            self._awaiting_drop = True
        elif not self._settle.isActive():
            self._settle.start()

    def _drag_changed(self, active):
        if not active and self._awaiting_drop and not is_panel_drag_active():
            self._awaiting_drop = False
            self.request_commit()

    def _record_if_idle(self):
        self.changed()

    def _history_active(self):
        return (self._active and not self._edit_history.replaying
                and not (self.switcher and self.switcher.session and self.switcher.session.switching)
                and not self.session._workspace_restoring and not self.session._workspace_dragging)

    def _sync_history_buttons(self):
        self.undo.setEnabled(self._edit_history.can_undo)
        self.redo.setEnabled(self._edit_history.can_redo)

    def changed(self):
        if not self._history_active():
            return
        if is_panel_drag_active():
            self._awaiting_drop = True
            return
        self._settle.stop()
        state = self.session._workspace_state()
        previous = self._edit_history.current
        recorded = self._edit_history.record(state)
        self._sync_history_buttons()
        if not recorded:
            if previous is not None and previous[2] != state[2]:
                self._refresh_switcher()
                page = self.pages.currentWidget()
                if self.flips is not None and page is self.flips:
                    self.flips.refresh()
                elif self._target is None and page is self._presets:
                    self.presets.refresh_active()
            return
        self._refresh_after_change()

    def refresh_placements(self):
        """Update both views of ownership, even when a neighbour only released a reservation."""
        self.library.refresh()
        page = self.pages.currentWidget()
        if self._target is None and page is self._presets:
            self.presets.refresh_active()
        if self._elements is not None and page is self._preview:
            self._elements.refresh()

    def _refresh_after_change(self, *, captured=False):
        if captured:
            self.switcher.refresh()
        else:
            self._refresh_switcher()
        page = self.pages.currentWidget()
        if self._target is not None:
            self._update_target()
            if page in (self._float_layout, self._float_picker, self._float_slider):
                page.refresh()
        self.refresh_placements()
        if self.flips is not None and page == self.flips:
            self.flips.refresh()
        if self.binding.isVisible():
            self._refresh_binding()
        notify_settings(self.main, 'refresh_floating_panel_list')

    def _refresh_switcher(self):
        if self.switcher and self.switcher.session:
            self.switcher.session.capture()
            self.switcher.refresh()

    def _undo(self):
        self._replay(self._edit_history.undo)

    def _redo(self):
        self._replay(self._edit_history.redo)

    def _restore(self, state):
        self.session._restore_workspace_state(state)
        return self.session._workspace_state()

    def _replay(self, step):
        if not self._history_active() or is_panel_drag_active():
            return
        # Flush changes made since the last idle tick, including a new branch.
        self.changed()
        if step(self._restore):
            self._sync_history_buttons()
            self._refresh_after_change()
            if self.pages.currentWidget() == self._presets:
                self.presets.refresh()


from core import perf_trace as _perf
if _perf.ENABLED:
    _perf.instrument(WorkspaceEditor, "__init__ begin paintEvent")
