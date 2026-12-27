"""Layout controls and a shared preset library for the current floating window only."""

from __future__ import annotations

from copy import deepcopy
from functools import partial
from html import escape

from PyQt6.QtCore import QIODevice, QSaveFile, QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.panels import layout_codec, registry, store
from ui.panels.edit_controls import module_label
from ui.settings.settings_helpers import _CHECKBOX_CHECK_ICON, NonScrollSpinBox
from ui.theme_contrast import blend_colors
from ui.workspace_theme import (
    section_header_qss,
    vertical_scrollbar_qss,
    workspace_theme,
)
from ui.workspace_theme import tr_bi as _tr

PRESETS_KEY = 'workspaceFloatPresets'
_valid_snapshot = layout_codec.valid_float_snapshot
_valid_name = layout_codec.valid_name
_encode = partial(layout_codec.encode_preset, floating=True)
_decode = partial(layout_codec.decode_preset, floating=True)


def _page_layout(page):
    page.setObjectName('floatPage')
    page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    box = QVBoxLayout(page)
    box.setContentsMargins(0, 3, 0, 0)
    box.setSpacing(3)
    return box


def _style(page, main):
    from ui.dialog_theme import dialog_qss

    c = workspace_theme(main)
    page.setStyleSheet(f'''
        #floatPage {{ background: {c['bg']}; }}
        QLabel, QCheckBox {{ color: {c['text']}; font-size: 11px; }}
        QLabel#hint {{ color: {c['muted']}; font-size: 10px; }}
        {section_header_qss(c)}
        QCheckBox {{ min-height: 18px; spacing: 4px; }}
        QCheckBox::indicator {{ width: 12px; height: 12px; background: {c['card']};
            border: 1px solid {c['groove_border']}; border-radius: 1px; }}
        QCheckBox::indicator:checked {{ background: {blend_colors(c['accent'], '#000000', .25)};
            border-color: {c['accent']}; image: url("{_CHECKBOX_CHECK_ICON}"); }}
        QCheckBox::indicator:hover {{ border-color: {c['accent']}; }}
        QCheckBox::indicator:disabled {{ border-color: {c['groove_border']}; }}
        QCheckBox::indicator:checked:disabled {{ background: {c['groove_border']}; }}
        QPushButton, QSpinBox {{ background: {c['card']}; color: {c['card_text']};
            padding: 0 4px; border: 1px solid transparent; border-radius: 1px; font-size: 11px; }}
        QSpinBox:focus {{ border-color: {c['accent']}; }}
        QListWidget {{ background: {c['bg']}; color: {c['text']}; font-size: 11px;
            border: 1px solid {c['groove_border']}; outline: none; }}
        QListWidget::item {{ padding: 2px 4px; border: 1px solid transparent; }}
        QPushButton:hover, QListWidget::item:hover {{ background: {c['hover']};
            color: {c['hover_text']}; border-color: {c['accent']}; }}
        QPushButton:checked, QPushButton:pressed, QListWidget::item:selected {{ background: {c['selected']};
            color: {c['selected_text']}; border-color: {c['accent']}; }}
        QPushButton:disabled, QSpinBox:disabled, QCheckBox:disabled {{
            background: {c['bg']}; color: {c['disabled']}; }}
        {vertical_scrollbar_qss(c['groove_border'], c['muted'])}
        {dialog_qss(bg=c['bg'], bar_bg=c['bar_bg'], accent=c['accent'], font_size=12)}
    ''')


def _button(row, callback):
    button = QPushButton()
    button.setFixedHeight(20)
    button.setAutoDefault(False)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(callback)
    row.addWidget(button, 1)
    return button


class FloatLayoutPage(QWidget):
    def __init__(self, main):
        super().__init__()
        self._main = main
        box = _page_layout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(5)

        def section():
            title = QLabel()
            title.setObjectName('SectionHeader')
            box.addWidget(title)
            content = QVBoxLayout()
            content.setContentsMargins(6, 0, 6, 4)
            content.setSpacing(5)
            box.addLayout(content)
            return title, content

        self._arrangement, mode_box = section()
        self._hint = QLabel()
        self._hint.setObjectName('hint')
        self._hint.setWordWrap(True)
        modes = QHBoxLayout()
        mode_box.addLayout(modes)
        mode_box.addWidget(self._hint)
        self._modes = QButtonGroup(self)
        self._tile = _button(modes, lambda: main.workspace_float_layout('tabs', False))
        self._stack = _button(modes, lambda: main.workspace_float_layout('tabs', True))
        for button in (self._tile, self._stack):
            button.setCheckable(True)
            self._modes.addButton(button)
        self._gaps, spacing_box = section()
        row = QHBoxLayout()
        spacing_box.addLayout(row)
        self._label = QLabel()
        row.addWidget(self._label, 1)
        self._spacing = NonScrollSpinBox()
        self._spacing.setRange(0, 30)
        self._spacing.setSuffix(' px')
        self._spacing.setMinimumWidth(72)
        self._spacing.setFixedHeight(20)
        self._spacing.valueChanged.connect(lambda n: main.workspace_float_layout('spacing', n))
        row.addWidget(self._spacing)
        self._window, window_box = section()
        self._top = QCheckBox()
        self._top.clicked.connect(lambda checked: main.workspace_float_layout('onTop', checked))
        window_box.addWidget(self._top)
        self._session, actions = section()
        self.btn_reset_layout = _button(actions, self._reset_edits)
        box.addStretch()
        self.refresh()

    def _reset_edits(self):
        reset = getattr(self._main, 'reset_workspace_edits', None)
        if callable(reset):
            reset()

    def refresh(self):
        _style(self, self._main)
        snap = self._main.workspace_float_snapshot()
        with QSignalBlocker(self._spacing):
            self.setEnabled(snap is not None)
            if snap is not None:
                self._spacing.setValue(snap['spacing'])
        self._arrangement.setText(_tr('排布模式', 'Arrangement'))
        self._gaps.setText(_tr('间距', 'Spacing'))
        self._window.setText(_tr('当前浮窗', 'This window'))
        self._session.setText(_tr('本次编辑', 'Current edit'))
        if snap is None:
            self._hint.setText(_tr('当前浮窗不可用。', 'No floating window selected.'))
        elif snap['tabs']:
            self._hint.setText(_tr('用标签切换模块，节省画布空间。', 'Switch modules with tabs to save canvas space.'))
        else:
            self._hint.setText(_tr('同时显示多个模块，拖动抓手调整位置。', 'Show modules together. Drag their grips to arrange them.'))
        self._tile.setText(_tr('平铺', 'Tile'))
        self._stack.setText(_tr('堆叠', 'Stack in tabs'))
        self._label.setText(_tr('面板间距', 'Panel spacing'))
        self._spacing.setAccessibleName(self._label.text())
        self._top.setText(_tr('始终置顶', 'Always on top'))
        self.btn_reset_layout.setText(_tr('复位到编辑前', 'Reset to before edit'))
        self.btn_reset_layout.setToolTip(_tr(
            '恢复到进入编辑浮窗之前的布局与设置（保留编辑模式，可撤销）',
            'Restore the layout and settings from before entering edit mode (stays in edit mode, undoable)'))
        can_reset = getattr(self._main, 'can_reset_workspace_edits', None)
        self.btn_reset_layout.setEnabled(
            snap is not None and (bool(can_reset()) if callable(can_reset) else False))
        if snap is not None:
            (self._stack if snap['tabs'] else self._tile).setChecked(True)
            self._top.setChecked(snap['onTop'])


class FloatPresetsPage(QWidget):
    def __init__(self, main):
        super().__init__()
        self._main = main
        box = _page_layout(self)
        row = QHBoxLayout()
        box.addLayout(row)
        self._save_button = _button(row, self._save)
        self._import_button = _button(row, self._import)
        row.setStretch(0, 2)
        self._hint = QLabel()
        self._hint.setObjectName('hint')
        self._hint.setWordWrap(True)
        box.addWidget(self._hint)
        self._list = QListWidget()
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._list.currentRowChanged.connect(self._selection)
        self._list.itemActivated.connect(self._apply)
        box.addWidget(self._list, 1)
        self._details = QLabel()
        self._details.setWordWrap(True)
        self._details.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._details.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self._details)
        row = QHBoxLayout()
        box.addLayout(row)
        self._apply_button = _button(row, self._apply)
        self._export_button = _button(row, self._export)
        self._delete_button = _button(row, self._delete)
        self.refresh()

    def _library(self):
        entries = self._main.cfg.get(PRESETS_KEY)
        return entries if isinstance(entries, dict) else {}

    def refresh(self):
        _style(self, self._main)
        self._save_button.setText(_tr('保存当前浮窗', 'Save current window'))
        self._import_button.setText(_tr('导入', 'Import'))
        self._apply_button.setText(_tr('应用', 'Apply'))
        self._export_button.setText(_tr('导出', 'Export'))
        self._delete_button.setText(_tr('删除', 'Delete'))
        self._hint.setText(_tr('所有浮窗共享预设，应用时只改变当前浮窗。',
                               'Presets are shared. Applying one changes only this window.'))
        self._list.setAccessibleName(_tr('浮窗预设', 'Floating window presets'))
        self._save_button.setEnabled(_valid_snapshot(self._main.workspace_float_snapshot()))
        current = self._list.currentItem()
        names = [name for name, snap in reversed(self._library().items())
                 if _valid_name(name) and _valid_snapshot(snap)]
        row = names.index(current.text()) if current and current.text() in names else 0
        with QSignalBlocker(self._list):
            self._list.clear()
            self._list.addItems(names)
            for index, name in enumerate(names):
                self._list.item(index).setToolTip(f'<p>{escape(name)}</p>')
            self._list.setCurrentRow(row)
        self._list.setVisible(bool(names))
        self.layout().setStretchFactor(self._details, 0 if names else 1)
        self._selection()

    def _selected(self):
        item = self._list.currentItem()
        name = item.text() if item else None
        snap = self._library().get(name)
        return name, snap if _valid_name(name) and _valid_snapshot(snap) else None

    def _selection(self):
        _, snap = self._selected()
        self._apply_button.setEnabled(snap is not None and self._main.workspace_float_snapshot() is not None)
        self._export_button.setEnabled(snap is not None)
        self._delete_button.setEnabled(snap is not None)
        if snap is None:
            self._details.setText(_tr('暂无预设，请保存当前浮窗或导入预设。',
                                      'No presets yet. Save this window or import a preset.'))
            return
        ids = store.parse_tree(snap['tree'], floating=True, strict=True).panels()
        labels = ' · '.join(module_label(pid, registry.panel(pid).title) for pid in ids)
        mode = _tr('堆叠', 'Tabs') if snap['tabs'] else _tr('平铺', 'Tile')
        count = len(snap['groups'])
        faces = _tr(f'翻面组 {count}', f'Face groups: {count}')
        pin = _tr(' · 置顶', ' · On top') if snap['onTop'] else ''
        self._details.setText(f"{labels}\n{mode} · {snap['spacing']} px · {faces}{pin}")

    def _warning(self, message):
        QMessageBox.warning(self, _tr('浮窗预设', 'Floating window presets'), message)

    def _persist(self, entries):
        self._main.cfg[PRESETS_KEY] = entries
        self._main._workspace_changed()
        self.refresh()

    def _add(self, name, snap):
        entries = self._library()
        if not _valid_name(name) or name in entries:
            self._warning(_tr('请输入未使用的名称（1–48 个字符）。', 'Enter an unused name (1–48 characters).'))
        elif not _valid_snapshot(snap):
            self._warning(_tr('无法保存当前浮窗。', 'Cannot save this floating window.'))
        else:
            self._persist({**entries, name: deepcopy(snap)})
            self._list.setCurrentRow(0)

    def _save(self):
        name, ok = QInputDialog.getText(self, _tr('保存浮窗预设', 'Save floating window preset'), _tr('名称', 'Name'))
        if ok:
            self._add(name.strip(), self._main.workspace_float_snapshot())

    def _apply(self):
        _, snap = self._selected()
        if snap is None or self._main.workspace_float_snapshot() is None:
            self.refresh()
            return
        if not self._main.workspace_float_apply(deepcopy(snap)):
            self._warning(_tr('应用失败。模块可能已在主窗口启用或被其他浮窗占用。',
                              'Cannot apply. A module may be active in the main window or another floating window.'))
        self.refresh()

    def _delete(self):
        name, snap = self._selected()
        if snap is None:
            return
        cfg = self._main.cfg
        label = escape(name)
        text = _tr(f'删除浮窗预设“{label}”？', f'Delete floating window preset “{label}”?')
        result = QMessageBox.question(self, _tr('删除浮窗预设', 'Delete preset'), f'<p>{text}</p>',
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if result == QMessageBox.StandardButton.Yes and self._main.cfg is cfg and self._library().get(name) is snap:
            entries = self._library().copy()
            del entries[name]
            self._persist(entries)

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, _tr('导入浮窗预设', 'Import preset'), '', 'JSON (*.json)')
        if not path:
            return
        try:
            with open(path, 'rb') as f:
                name, snap = _decode(f.read(layout_codec.MAX_BYTES + 1))
        except (OSError, ValueError):
            self._warning(_tr('无法导入，请检查文件格式和权限。', 'Cannot import. Check the file format and permissions.'))
            return
        self._add(name, snap)

    def _export(self):
        name, snap = self._selected()
        if snap is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, _tr('导出浮窗预设', 'Export preset'),
                                              'float-workspace.json', 'JSON (*.json)')
        if not path:
            return
        try:
            data = _encode(name, snap)
            out = QSaveFile(path)
            if out.open(QIODevice.OpenModeFlag.WriteOnly) and out.write(data) == len(data) and out.commit():
                return
        except ValueError:
            pass
        self._warning(_tr('无法导出，请检查文件权限。', 'Cannot export. Check file permissions.'))
