"""Edit introductory shortcuts without touching live bindings."""
from functools import partial

from PyQt6.QtCore import QEvent, Qt, pyqtSignal
from PyQt6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from core import config, i18n
from ui.hotkey_button import (
    HOTKEY_ACTIONS,
    display_hotkey,
    is_mouse_hotkey,
    refresh_hotkey_conflicts,
)
from ui.panels import flip
from ui.settings.settings_helpers import SettingsHelpersMixin

_ROWS = (
    ("pickKey", "屏幕取色", "pick"),
    ("followMouseKey", "移到鼠标或笔尖位置", "move"),
    ("hideWindowKey", "显示 / 隐藏面板", "hide"),
    ("grayscaleFilterKey", "全屏黑白滤镜", "grayscale"),
    ("regionGrayscaleKey", "区域灰度滤镜", "region"),
    ("popupMainWindowKey", "笔尖临时弹出面板", "popup"),
)


def _binding(draft, key):
    return config.normalize_hotkey(draft.get(key, config.DEFAULT_HOTKEYS[key]))


def _group_slots(groups):
    if isinstance(groups, list):
        for group in groups:
            if isinstance(group, dict) and (group.get("front") or group.get("back")):
                yield str(group.get("name") or i18n.tr("指定组翻面")), flip.group_hotkey(group), None


def _other_slots(draft, controls):
    """Reserve configured shortcuts outside the editable rows."""
    groups = list(_group_slots(draft.get(flip.KEY)))
    floats = draft.get(flip.FLOATS)
    if isinstance(floats, dict):
        for window in floats.values():
            if isinstance(window, dict):
                groups.extend(_group_slots(window.get("groups")))
    group_keys = {value for _, value, _ in groups}
    for name, (key, label, _) in HOTKEY_ACTIONS.items():
        if key in controls:
            continue
        value = _binding(draft, key)
        # As in Settings, hover clicks are local unless they also flip a group.
        if name in ("lab_local", "lab_toggle") and is_mouse_hotkey(value) and value not in group_keys:
            continue
        yield i18n.tr(label), value, None

    floating_keys = draft.get("floatingWindowHotkeys")
    if isinstance(floating_keys, dict):
        for wid in floating_keys:
            prefs = config.get_floating_window_hotkeys(draft, wid)
            yield f"{wid} · {i18n.tr('标签切换')}", prefs["tab_key"], None
            yield f"{wid} · {i18n.tr('笔尖弹出')}", prefs["popup_key"], None
    yield from groups


class GuideHotkeys(SettingsHelpersMixin, QWidget):
    previewRequested = pyqtSignal(str)

    def __init__(self, draft: dict, parent=None):
        super().__init__(parent)
        self._draft = draft
        self._controls = {}
        self._previews = {}
        self._labels = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        for key, title, preview in _ROWS:
            row, button, clear = self._make_hotkey_row(
                key, _binding(draft, key), partial(self._changed, key), allow_mouse=True)
            label = QLabel(i18n.tr(title))
            label.setWordWrap(True)
            label.setBuddy(button)
            label.setObjectName("ShortcutName")
            self._labels[preview] = label
            row.layout().insertWidget(0, label, 1)
            row.layout().setSpacing(6)
            row.setMinimumHeight(38)
            button.setFixedWidth(160)
            button.setMinimumHeight(34)
            button.setAccessibleName(label.text())
            button.setAutoDefault(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.recordingStarted.connect(partial(self._recording_started, button, preview))
            clear.setFixedWidth(54)
            clear.setMinimumHeight(34)
            clear.setAutoDefault(False)
            clear.setToolTip(i18n.tr("清除「{action}」快捷键", action=label.text()))
            clear.setAccessibleName(clear.toolTip())
            self._controls[key] = button, clear
            for control in (row, button, clear, label):
                self._previews[control] = preview
                control.installEventFilter(self)
            layout.addWidget(row)

        reset = QPushButton(i18n.tr("恢复默认"))
        reset.setAutoDefault(False)
        reset.setCursor(Qt.CursorShape.PointingHandCursor)
        reset.clicked.connect(self._reset)
        layout.addWidget(reset, 0, Qt.AlignmentFlag.AlignRight)
        self._warning = QLabel()
        self._warning.setObjectName("StatusDanger")
        self._warning.setTextFormat(Qt.TextFormat.PlainText)
        self._warning.setWordWrap(True)
        layout.addWidget(self._warning)
        layout.addStretch()
        self.validate()

    def highlight_preview(self, key):
        for name, label in self._labels.items():
            if bool(label.property("active")) != (name == key):
                label.setProperty("active", name == key)
                label.style().unpolish(label)
                label.style().polish(label)
                label.update()

    def eventFilter(self, watched, event):
        if watched in self._previews and (
            (event.type() == QEvent.Type.Enter and not isinstance(watched, (QPushButton, QLabel)))
            or (event.type() == QEvent.Type.MouseButtonPress and isinstance(watched, QLabel))
            or (event.type() == QEvent.Type.FocusIn and event.reason() in (
                Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason))
        ):
            self.previewRequested.emit(self._previews[watched])
        return super().eventFilter(watched, event)

    def _recording_started(self, button, preview):
        button.setText(i18n.tr("请按键…"))
        self.previewRequested.emit(preview)

    def _changed(self, key, value):
        self._draft[key] = value
        self.validate()

    def _reset(self):
        self.stop_recording()
        self._draft.update((key, config.DEFAULT_HOTKEYS[key]) for key in self._controls)
        self.validate()

    def stop_recording(self):
        for button, _ in self._controls.values():
            if button.waiting_for_key:
                button._cancel_capture()

    def hideEvent(self, event):
        self.stop_recording()
        super().hideEvent(event)

    def validate(self) -> bool:
        slots = []
        for key, (button, clear) in self._controls.items():
            value = _binding(self._draft, key)
            if button.val != value:
                button.val = value
                if not button.waiting_for_key:
                    button.setText(i18n.tr(display_hotkey(value) if value else "未绑定"))
            clear.setEnabled(bool(value))
            clear.setVisible(bool(value))
            slots.append((button.accessibleName(), value, button))
        slots.extend(_other_slots(self._draft, self._controls))
        conflicts = refresh_hotkey_conflicts(slots)
        # Keep the page compact. All editable conflicts are marked, with the
        # next explanation shown as soon as the first one is resolved.
        self._warning.setText(conflicts[0] if conflicts else "")
        self._warning.setVisible(bool(conflicts))
        return not conflicts
