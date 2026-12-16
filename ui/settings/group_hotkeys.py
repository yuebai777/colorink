"""Dedicated shortcuts for the live main and floating face groups."""
from copy import deepcopy
from functools import partial
from html import escape

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout

from core import i18n
from ui.panels import flip


class GroupNameLabel(QLabel):
    """Keep long, unbroken user names from pushing the key column off-screen."""

    def __init__(self, name):
        super().__init__(name)
        self._name = name
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        text = self.fontMetrics().elidedText(self._name, Qt.TextElideMode.ElideRight, self.width())
        self.setText(text)
        self.setToolTip(f'<span>{escape(self._name)}</span>' if text != self._name else '')


class GroupHotkeysMixin:
    def _build_group_hotkeys_card(self, page):
        card, layout = self._begin_card(page, i18n.tr('指定组翻面'))
        layout.setSpacing(5)
        layout.setContentsMargins(10, 6, 10, 8)
        self._group_hint = QLabel()
        self._group_hint.setObjectName('StatusHint')
        self._group_hint.setWordWrap(True)
        layout.addWidget(self._group_hint)
        self._group_hotkey_rows = QVBoxLayout()
        self._group_hotkey_rows.setSpacing(6)
        layout.addLayout(self._group_hotkey_rows)
        self._group_hotkey_buttons = []
        page.addWidget(card)

    def _refresh_group_hotkeys(self, windows):
        for button in self._group_hotkey_buttons:
            if button.waiting_for_key:
                button._cancel_capture()
        self._clear_layout(self._group_hotkey_rows)
        self._group_hotkey_buttons = []
        owner = self._parent
        faces = getattr(owner, '_window_faces', None)
        display = getattr(owner, 'workspace_display_faces', None)
        if callable(faces):
            for number, window in enumerate([None, *windows]):
                scope = i18n.tr('浮窗 {number}', number=number) if window else i18n.tr('主窗口')
                groups = faces(window)
                # Resolve the main window's legacy slots for the caption only.
                # Bind to the original members, even if the active tab changes.
                shown = display(groups) if window is None and callable(display) else groups
                for group, caption in zip(groups, shown, strict=True):
                    if group['front'] or group['back']:
                        self._add_group_hotkey(window, scope, group, caption)
        self._group_hint.setText(i18n.tr(
            '无需悬停，只翻转对应的组。' if self._group_hotkey_buttons else
            '在「编辑工作区 → 翻面组」中添加模块后，即可为每组单独设键。'))

    def _add_group_hotkey(self, window, scope, group, caption):
        from ui.workspace_flips import face_module_label

        def face(side):
            return ' + '.join(face_module_label(p, qualified=True) for p in caption[side]) or '—'

        detail = f"{face('front')} ⇄ {face('back')}"
        action = f"{scope} · {group['name']} · {detail}"
        row, button, clear = self._make_hotkey_row(
            f'__group__:{len(self._group_hotkey_buttons)}', flip.group_hotkey(group),
            partial(self._save_group_hotkey, window, flip.face_identity(group)), allow_mouse=True)
        line = self._hotkey_line(group['name'], row, button, clear, scope, detail, elide_title=True)
        button.setAccessibleName(action)
        button.setToolTip(f'<span>{escape(action)}</span>')
        tip = i18n.tr('清除「{action}」快捷键', action=action)
        clear.setToolTip(tip)
        clear.setAccessibleName(tip)
        button.hotkeyChanged.connect(lambda value: clear.setVisible(bool(value)))
        button.hotkeyChanged.connect(lambda value: clear.setEnabled(bool(value)))
        self._group_hotkey_buttons.append(button)
        self._group_hotkey_rows.addWidget(line)

    def _save_group_hotkey(self, window, identity, value):
        owner = self._parent
        active = self.sender()
        # A preset or a native drag can change order while Settings is open.
        if active not in self._group_hotkey_buttons:
            return
        if window is not None and window not in self._open_floating_windows_for_hotkeys():
            self.refresh_floating_hotkeys_ui()
            return
        groups = owner._window_faces(window)
        index = next((i for i, group in enumerate(groups) if flip.face_identity(group) == identity), None)
        if index is None or not owner.set_workspace_flip_hotkey(window, index, value):
            self.refresh_floating_hotkeys_ui()
            return
        # Export uses the sidebar snapshot. Refresh just the persisted section;
        # a conflict replacement may still be saving another action.
        key = flip.FLOATS if window is not None else flip.KEY
        self.cfg[key] = deepcopy(owner.cfg[key])
        self._loaded_cfg[key] = deepcopy(self.cfg[key])
        if value:
            self._prompt_hotkey_conflict(active, value)
        self._refresh_hotkey_conflict_ui()
        owner.update_hotkey_bindings()
