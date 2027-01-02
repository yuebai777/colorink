"""Workspace-only snapshots. The main window owns all live layout changes."""

from __future__ import annotations

from ui.lazy_views import mounted
from copy import deepcopy
from functools import partial
from html import escape

from PyQt6.QtCore import QIODevice, QSaveFile, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QConicalGradient,
    QIcon,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core import config, i18n
from core.color_modules import SLIDER_CHANNELS, slider_channel_visibility
from core.color_modules import normalize_lab_visualizer_tabs, picker_config
from ui.panels import flip, layout_codec, registry, store, wheel_elements
from ui.theme_contrast import blend_colors, readable_ink
from ui.workspace_theme import tr_bi as _tr
from ui.workspace_theme import vertical_scrollbar_qss, workspace_theme

# Preserve the entry points used by the editor and undo history.
capture = layout_codec.capture
restore = layout_codec.restore
_valid_snapshot = layout_codec.valid_snapshot

PRESETS_KEY = "workspacePresets"
_HIDDEN_KEY = "workspaceHiddenBuiltins"
_BINDINGS_KEY = "workspaceByApp"
# Session history only. A shared workspace file must never contain the library or app bindings.
PRESET_SETTINGS_KEYS = (PRESETS_KEY, _HIDDEN_KEY, _BINDINGS_KEY)


def _preset(groups, **options):
    # Put visible groups first, keeping hidden groups in canonical relative order.
    order = [*groups, *(g for g in config.SLIDER_GROUPS if g not in groups)]
    for index, group in enumerate(order):
        options[f"showSliders{group}"] = group in groups
        options[config.slider_order_key(group)] = index
    return capture(options)


_BUILTINS = {
    "builtin:minimal": ("极简", "Minimal", _preset(
        (), showLabVisualizer=False, showModuleSwitchButton=False, showColorValueReadout=False,
        showSvLockButton=False, showLabToggleButton=False, panelTopGap=0)),
    "builtin:classic": ("经典", "Classic", _preset(("HSV", "RGB", "History"))),
    "builtin:professional": ("专业", "Professional", _preset(
        ("RGB", "HSV", "LAB", "OKLab", "OKLCh", "HSL", "History", "Mixer"),
        slidersTabs=True, showLabLightnessSlider=True, historyColumns=12,
        labVisualizerTabs=["lab", "oklab"])),
    "builtin:mixing": ("混色", "Mixing", _preset(
        ("SwatchBar", "Mixer", "History"), showPickerSwatches=False, mixerRows=6,
        mixerRowHeight=20, mixerColorSpace="oklab", historyRows=3)),
    "builtin:perceptual": ("感知", "Perceptual", _preset(
        ("OKLCh", "OKLab", "History"), colorSpaceModule="lch", visualizerMode="oklab", workspaceView="lab",
        labVisualizerTabs=["oklab"], showLabLightnessSlider=True, labViewShape="disc",
        colorValueReadoutMode="oklch")),
    "builtin:compact": ("紧凑", "Compact", _preset(
        ("HSV", "History", "RGB", "Mixer"), hideHueRing=True, slidersTabs=True,
        sliderSameSpace=2, sliderDiffSpace=2, panelTopGap=0, historyRows=1, mixerRows=2)),
}
_RESERVED = {label.casefold() for zh, en, _ in _BUILTINS.values() for label in (zh, en)}
_valid_name = partial(layout_codec.valid_name, reserved=_RESERVED)
_encode = partial(layout_codec.encode_preset, reserved=_RESERVED)
_decode = partial(layout_codec.decode_preset, reserved=_RESERVED)


def _snapshot_matches(current: dict, card_snap: dict) -> bool:
    if layout_codec.WINDOW_RECT_KEY in card_snap:
        return current == card_snap
    if layout_codec.WINDOW_RECT_KEY in current:
        return {k: v for k, v in current.items() if k != layout_codec.WINDOW_RECT_KEY} == card_snap
    return current == card_snap


def _custom(cfg):
    entries = cfg.get(PRESETS_KEY)
    return entries if isinstance(entries, dict) else {}


def sync_preset_settings(main):
    """Mirror library edits and undo/cancel into the modeless sidebar's separate config."""
    sidebar_cfg = getattr(mounted(main, 'settings_sidebar'), "cfg", None)
    if not isinstance(sidebar_cfg, dict) or sidebar_cfg is main.cfg:
        return
    for key in (*PRESET_SETTINGS_KEYS, "workspaceRecentPresets"):
        if key in main.cfg:
            sidebar_cfg[key] = deepcopy(main.cfg[key])
        else:
            sidebar_cfg.pop(key, None)


def _hidden_builtins(cfg):
    hidden = cfg.get(_HIDDEN_KEY)
    if not isinstance(hidden, list):
        return set()
    return {key for key in hidden if isinstance(key, str) and key in _BUILTINS}


def _catalog(cfg):
    hidden = _hidden_builtins(cfg)
    for key, (zh, en, snapshot) in _BUILTINS.items():
        if key not in hidden:
            yield key, _tr(zh, en), snapshot
    for name, snapshot in _custom(cfg).items():
        if _valid_name(name) and _valid_snapshot(snapshot):
            yield "custom:" + name, name, snapshot


def available_presets(cfg: dict) -> dict[str, dict]:
    """Display name → complete snapshot, in the current UI language."""
    return {name: deepcopy(s) for _, name, s in _catalog(cfg)}


def preset_names(cfg: dict) -> dict[str, str]:
    """Stable ID → display name for software-binding selectors."""
    return {key: name for key, name, _ in _catalog(cfg)}


def preset_by_id(cfg, key):
    """Resolve just one selection without copying or validating unrelated layouts."""
    if not isinstance(key, str):
        return None
    if key.startswith('custom:'):
        name = key[7:]
        snapshot = _custom(cfg).get(name)
        if _valid_name(name) and isinstance(snapshot, dict) and _valid_snapshot(snapshot):
            return deepcopy(snapshot)
    elif key in _BUILTINS and key not in _hidden_builtins(cfg):
        return deepcopy(_BUILTINS[key][2])
    return None


def presets_by_id(cfg: dict) -> dict[str, dict]:
    """Stable ID → complete snapshot, independent of the display language."""
    return {key: deepcopy(s) for key, _, s in _catalog(cfg)}


def _preview_snapshot(snapshot):
    """Mask the inactive faces for display only; applying/exporting needs both sides."""
    source = flip.groups(snapshot)
    hidden = flip.hidden(snapshot)
    preview = snapshot.copy()
    for key in flip.PICKERS:
        if flip.picker_masked(snapshot, key):
            preview[key] = False
    for pid in hidden:
        if group := registry.group_of(pid):
            preview[f"showSliders{group}"] = False
    if registry.PICKER in hidden:
        hidden.update(registry.WHEEL_PANELS)
    # In a legacy shared-picker workspace one LAB entry masks every LAB pane.
    if registry.PICKER in flip.members(source) and registry.LAB_FLOAT_ID in hidden:
        hidden.update(registry.LAB_PANELS)
    # Draw dock/float markers only if at least one of their panels is visible.
    records = snapshot.get(store.FLOATING_KEY, {})
    options_map = snapshot.get(flip.FLOATS)
    if not isinstance(options_map, dict):
        options_map = {}
    states = store.load_floating_from(snapshot)
    visible_float = False
    for pid in records:
        state = states.get(pid)
        leader = (state.group_id or pid) if state is not None else pid
        options = options_map.get(pid)
        if options is None:
            options = options_map.get(leader)
        if options is None:
            for member, member_state in states.items():
                if (member_state.group_id or member) == leader and member in options_map:
                    options = options_map[member]
                    break
        if isinstance(options, dict):
            own_hidden = flip.hidden({flip.KEY: options.get('groups', [])}, floating=True)
            is_hidden = pid in own_hidden
        else:
            is_hidden = pid in hidden
        if not is_hidden:
            visible_float = True
            break
    if not visible_float:
        preview[store.FLOATING_KEY] = {}
    if not any(set(node.panels()) - hidden for node in store.load_picker_docks_from(snapshot).values()):
        preview.pop("pickerDocks", None)
    return preview


def _thumbnail(s, theme):
    """A small schematic, drawn from layout settings, never from user colors."""
    bg, ink = theme["bg"], theme["text"]
    pixmap = QPixmap(240, 160)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    edge = QColor(blend_colors(bg, ink, .28))
    p.setPen(edge)
    p.setBrush(QColor(bg))
    p.drawRoundedRect(25, 1, 70, 78, 2, 2)
    accent = QColor(theme["accent"])
    groups = [
        g for g in config.sorted_slider_groups(s)
        if s.get(f"showSliders{g}", config.default_group_visible(g))
    ]
    tabs = s["slidersTabs"] and len(groups) > 2
    rows = groups[:2] if tabs else groups[:5]
    has_picker = s["showColorWheel"] or s["showLabVisualizer"]
    y = 5
    if has_picker:
        show_wheel = s["showColorWheel"] and (s["workspaceView"] != "lab" or not s["showLabVisualizer"])
        if show_wheel:
            pid = registry.wheel_panel_id(s["colorSpaceModule"])
            s = picker_config(s, pid) | wheel_elements.resolve(s, pid)
        else:
            s = picker_config(s, registry.lab_panel_id(s["visualizerMode"]))
        size = min(56, 68 - len(rows) * 9 - (5 if tabs else 0))
        p.save()
        p.translate(60, y + size / 2)
        p.scale(size / 60, size / 60)
        hue = QConicalGradient(0, 0, 0)
        for i in range(13):
            hue.setColorAt(i / 12, QColor.fromHsv(i * 30 % 360, 195, 244))
        if s["hideHueRing"] or not show_wheel:
            p.scale(1.6, 1.6)
        else:
            p.setPen(QPen(hue, 7))
            p.drawEllipse(-26, -26, 52, 52)
        gradient = QLinearGradient(-15, -15, 15, 15)
        gradient.setColorAt(0, QColor("#fff8df"))
        gradient.setColorAt(.52, QColor("#e67a55"))
        gradient.setColorAt(1, QColor("#312634"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(gradient)
        circular = s["colorSpaceModule"] == "lch" if show_wheel else s["labViewShape"] == "disc"
        if circular:
            p.drawEllipse(-19, -19, 38, 38)
        else:
            p.drawRect(-15, -15, 30, 30)
        p.restore()
        if s["showPickerSwatches"]:
            sy = y if s["previewBoxPosition"] == "top-left" else y + size - 6
            p.fillRect(33, sy + 2, 5, 5, edge)
            p.fillRect(30, sy, 5, 5, accent)
        if not show_wheel and s["showLabLightnessSlider"]:
            p.fillRect(88, y, 2, size, edge)
        y += size + 3
    if tabs:
        for i in range((len(groups) + 1) // 2):
            p.fillRect(30 + 12 * i, y, 10, 3, edge if i else accent)
        y += 5
    for group in rows:
        if group in ("History", "SwatchBar", "ColorGroups"):
            n = s["historyColumns"] if group == "History" else (6 if group == "ColorGroups" else 2)
            for i in range(n):
                p.fillRect(30 + i * 60 // n, y, 60 // n - 1, 6, QColor.fromHsv((195 + 39 * i) % 360, 126, 220))
        else:
            channels = SLIDER_CHANNELS.get(group, ())
            vis = slider_channel_visibility(s, group) if channels else {}
            for i in range(3):
                chan = channels[i] if i < len(channels) else None
                shown = vis.get(chan, True) if chan is not None else True
                ramp = QLinearGradient(30, 0, 90, 0)
                ramp.setColorAt(0, QColor.fromHsv(205 + i * 40, 140, 218) if group == "Mixer" else edge)
                ramp.setColorAt(1, QColor.fromHsv(i * 105 + 15, 172, 234))
                if shown:
                    p.fillRect(30, y + i * 2, 60, 2, ramp)
                    if group != "Mixer":
                        p.fillRect(47 + (i * 17 + len(group) * 3) % 33, y + i * 2, 3, 2, QColor(ink))
                else:
                    p.save()
                    p.setOpacity(0.26)
                    p.fillRect(30, y + i * 2, 60, 2, ramp)
                    p.restore()
        y += 9
    if s.get("pickerDocks"):
        p.fillRect(18, 7, 5, 55, accent)
    if s.get(store.FLOATING_KEY):
        p.setBrush(QColor(bg))
        p.drawRoundedRect(83, 37, 31, 25, 2, 2)
        for i in range(3):
            p.fillRect(87, 42 + 6 * i, 23, 3, accent if not i else edge)
    p.end()
    return QIcon(pixmap)


def _summary(name, snapshot):
    modules = []
    if snapshot["showColorWheel"]:
        modules.append(registry.wheel_panel_id(snapshot["colorSpaceModule"]))
    if snapshot["showLabVisualizer"]:
        for mode in normalize_lab_visualizer_tabs(
                snapshot.get("labVisualizerTabs"), snapshot.get("labVisualizerOrder"),
                snapshot.get("visualizerMode")):
            modules.append(registry.lab_panel_id(mode))
    # Independent canvases need not be the current mode of the shared slot.
    source, mask = flip.groups(snapshot), flip.hidden(snapshot)
    column = store.load_optional_from(snapshot, 'tabs' if snapshot.get('slidersTabs') else 'stack')
    for node in (column, *store.load_picker_docks_from(snapshot).values()):
        if node is not None:
            modules.extend(pid for pid in node.panels()
                           if (registry.is_lab_panel(pid) or registry.is_wheel_panel(pid))
                           and pid not in modules and flip.member_for(source, pid) not in mask)
    modules.extend(registry.panel_id_for_group(g) for g in config.sorted_slider_groups(snapshot)
                   if snapshot.get(f"showSliders{g}", config.default_group_visible(g)))
    english = i18n.get_language() == i18n.LANG_EN
    parts = [registry.module_title(pid, english=english, qualified=True) for pid in modules]
    return _tr("应用：", "Apply: ") + name + "\n" + " · ".join(parts)


def current_snapshot(main):
    snapshot = layout_codec.normalized_snapshot(main.cfg)
    stack = getattr(main, "stack", None)
    if stack is not None:
        snapshot["workspaceView"] = "lab" if stack.currentIndex() == 1 else "wheel"
    rect_fn = getattr(main, "main_window_rect", None)
    if callable(rect_fn):
        rect = rect_fn()
        if layout_codec.valid_window_rect(rect):
            snapshot[layout_codec.WINDOW_RECT_KEY] = list(rect)
    return snapshot

class PresetsPage(QWidget):
    applied = pyqtSignal(dict)
    selected = pyqtSignal(str)
    presetsChanged = pyqtSignal()

    def __init__(self, main, parent=None, *, save_as=None):
        super().__init__(parent)
        self._main = main
        self._save_as = save_as
        self.setObjectName("workspacePresets")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 0)
        layout.setSpacing(3)
        actions = QHBoxLayout()
        self._save_button = self._action("", self._save)
        self._import_button = self._action("", self._import)
        actions.addWidget(self._save_button, 2)
        actions.addWidget(self._import_button, 1)
        layout.addLayout(actions)
        self._scroll = QScrollArea()
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self._scroll)
        self.refresh()

    def sizeHint(self):
        return QSize(310, 400)

    @staticmethod
    def _action(label, callback, name=""):
        button = QPushButton(label)
        button.setFixedHeight(20)
        button.setAutoDefault(False)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAccessibleName(f"{label} {name}".strip())
        button.setToolTip(button.accessibleName())
        button.clicked.connect(callback)
        return button

    def refresh(self):
        """Read the current main.cfg (which may have been replaced), language and theme."""
        from ui.dialog_theme import dialog_qss

        cfg = self._main.cfg
        theme = workspace_theme(self._main)
        bg = theme["bg"]
        danger = readable_ink(bg, light="#ffb8b8", dark="#851c29")
        self.setStyleSheet(f"""
            #workspacePresets, #presetGrid, QScrollArea {{ background: {bg}; }}
            #presetGrid QLabel {{ color: {theme['muted']}; font-size: 11px; font-weight: bold; }}
            QPushButton, QToolButton {{ color: {theme['card_text']}; background: {theme['card']};
                border: 1px solid transparent; border-radius: 1px; font-size: 11px; padding: 0 5px; }}
            QToolButton {{ padding: 1px; }}
            #presetGrid QPushButton {{ padding: 0 2px; }}
            QPushButton:hover, QToolButton:hover {{ color: {theme['hover_text']}; background: {theme['hover']};
                border-color: {theme['accent']}; }}
            QToolButton[active="true"], QPushButton:pressed {{ background: {theme['selected']};
                color: {theme['selected_text']}; border-color: {theme['accent']}; }}
            #presetGrid QPushButton[builtinRemoval="true"] {{ color: {theme['muted']}; background: transparent;
                border-color: transparent; font-size: 10px; padding: 0 4px; }}
            #presetGrid QPushButton[destructive="true"]:hover {{ color: {danger};
                background: {blend_colors(bg, readable_ink(danger), .35)}; border-color: {danger}; }}
            {vertical_scrollbar_qss(theme['groove_border'], theme['muted'])}
            {dialog_qss(bg=bg, bar_bg=theme['bar_bg'], accent=theme['accent'], font_size=12)}
        """)
        for button, text in ((self._save_button, _tr("保存当前工作区", "Save workspace")),
                             (self._import_button, _tr("导入", "Import"))):
            button.setText(text)
            button.setAccessibleName(text)
            button.setToolTip(text)
        content = QWidget()
        content.setObjectName("presetGrid")
        grid = QGridLayout(content)
        grid.setContentsMargins(0, 0, 2, 0)
        grid.setSpacing(3)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        current = self._current_snapshot()
        self._cards = {}
        entries = list(_catalog(cfg))
        row = 0
        for custom, title in ((True, _tr("我的工作区", "My workspaces")),
                              (False, _tr("内置工作区", "Built-in workspaces"))):
            items = [(key, name, s) for key, name, s in entries if key.startswith("custom:") == custom]
            if custom:
                if not items:
                    continue
                items.reverse()  # Most recent save/import first, without changing the binding selector.
            grid.addWidget(QLabel(title), row, 0, 1, 2)
            row += 1
            if not custom and _hidden_builtins(cfg):
                restore_button = self._action(_tr("恢复内置预设", "Restore built-ins"), self._restore_builtins)
                grid.addWidget(restore_button, row, 0, 1, 2)
                row += 1
            for i, (key, name, snapshot) in enumerate(items):
                card = QToolButton()
                card.setObjectName(key)
                card.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                card.setCursor(Qt.CursorShape.PointingHandCursor)
                card.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
                card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                card.setIconSize(QSize(102, 68))
                preview = _preview_snapshot(snapshot)
                card.setIcon(_thumbnail(preview, theme))
                label = card.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 125)
                card.setText(label.replace("&", "&&"))
                card.setAccessibleName(name)
                card.setToolTip(_summary(name, preview))
                self._cards[card] = layout_codec.normalized_snapshot(snapshot)
                card.setProperty("active", _snapshot_matches(current, self._cards[card]))
                card.clicked.connect(partial(self._apply, key, snapshot))
                box = QVBoxLayout()
                box.setSpacing(1)
                box.addWidget(card)
                label = _tr("删除", "Delete") if custom else _tr("移除", "Remove")
                remove = self._action(label, partial(self._delete, key, name), name)
                remove.setProperty("destructive", True)
                if custom:
                    actions = QHBoxLayout()
                    actions.setSpacing(2)
                    actions.addWidget(self._action(_tr("导出", "Export"), partial(self._export, name, snapshot), name))
                    actions.addWidget(remove)
                    box.addLayout(actions)
                else:
                    remove.setProperty("builtinRemoval", True)
                    box.addWidget(remove, alignment=Qt.AlignmentFlag.AlignHCenter)
                grid.addLayout(box, row + i // 2, i % 2)
            row += (len(items) + 1) // 2
        grid.setRowStretch(row, 1)
        bar = self._scroll.verticalScrollBar()
        offset = bar.value()
        old = self._scroll.takeWidget()
        if old is not None:
            old.hide()
            old.deleteLater()
        self._scroll.setWidget(content)
        bar.setValue(offset)

    def refresh_active(self):
        """Follow edits on the canvas without rebuilding thumbnails or losing scroll position."""
        current = self._current_snapshot()
        for card, snapshot in self._cards.items():
            active = _snapshot_matches(current, snapshot)
            if active != card.property("active"):
                card.setProperty("active", active)
                card.style().unpolish(card)
                card.style().polish(card)
                card.update()

    def _apply(self, key, snapshot):
        self.selected.emit(key)
        self.applied.emit(deepcopy(snapshot))
        # Only the host can confirm a match. Don't mark an unhandled click.
        self.refresh_active()

    def _persist(self):
        sync_preset_settings(self._main)
        config.save_hotkey_config(self._main.cfg)
        self.refresh()
        self.presetsChanged.emit()

    def _add(self, name, snapshot):
        presets = _custom(self._main.cfg)
        if not _valid_name(name) or name in presets:
            QMessageBox.warning(self, _tr("工作区", "Workspace"), _tr(
                "请输入未使用的名称（1–48 个字符）。", "Enter an unused name (1–48 characters)."))
        elif not _valid_snapshot(snapshot):
            self._error()
        else:
            self._main.cfg[PRESETS_KEY] = {**presets, name: snapshot}
            self._scroll.verticalScrollBar().setValue(0)
            self._persist()

    def _current_snapshot(self):
        return current_snapshot(self._main)

    def _save(self):
        if self._save_as is not None:
            self._save_as()
            return
        name = self.new_name()
        if name:
            self._add(name, self._current_snapshot())

    def new_name(self):
        name, ok = QInputDialog.getText(self, _tr("保存工作区", "Save workspace"), _tr("名称", "Name"))
        if not ok:
            return None
        name = name.strip()
        if _valid_name(name) and name not in _custom(self._main.cfg):
            return name
        QMessageBox.warning(self, _tr("工作区", "Workspace"), _tr(
            "请输入未使用的名称（1–48 个字符）。", "Enter an unused name (1–48 characters)."))

    def _delete(self, key, name):
        cfg = self._main.cfg
        builtin = key in _BUILTINS
        bindings = cfg.get(_BINDINGS_KEY)
        bindings = bindings if isinstance(bindings, dict) else {}
        count = sum(value == key for value in bindings.values())
        # QMessageBox auto-detects rich text; imported names must stay literal.
        label = escape(name)
        if builtin:
            title = _tr("移除内置预设", "Remove built-in preset")
            message = _tr(f"移除内置预设“{label}”？可通过“恢复内置预设”找回。",
                          f'Remove “{label}”? Use “Restore built-ins” to bring it back.')
        else:
            title = _tr("删除自定义预设", "Delete custom preset")
            message = _tr(f"删除自定义预设“{label}”？完成编辑后无法撤销。",
                          f'Delete “{label}”? You cannot undo this after finishing the edit.')
        if count:
            message += _tr(f"<br>将同时解除 {count} 个软件的关联。",
                           f"<br>App bindings to remove: {count}.")
        result = QMessageBox.question(self, title, f"<p>{message}</p>",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if result != QMessageBox.StandardButton.Yes or self._main.cfg is not cfg:
            return
        if builtin:
            cfg[_HIDDEN_KEY] = sorted(_hidden_builtins(cfg) | {key})
        else:
            presets = _custom(cfg).copy()
            presets.pop(name, None)
            cfg[PRESETS_KEY] = presets
        # Dialogs run a nested event loop; another edit may have replaced the mapping.
        latest_bindings = cfg.get(_BINDINGS_KEY)
        if isinstance(latest_bindings, dict):
            remaining = {app: value for app, value in latest_bindings.items() if value != key}
            if remaining != latest_bindings:
                cfg[_BINDINGS_KEY] = remaining
        self._persist()

    def _restore_builtins(self):
        self._main.cfg.pop(_HIDDEN_KEY, None)
        self._persist()

    def _error(self):
        QMessageBox.warning(self, _tr("工作区", "Workspace"), _tr(
            "无法读写工作区，请检查文件格式和权限。", "Cannot read or write workspace. Check file format and permissions."))

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, _tr("导入工作区", "Import workspace"), "", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, "rb") as f:
                name, snapshot = _decode(f.read(layout_codec.MAX_BYTES + 1))
        except (OSError, ValueError):
            self._error()
            return
        self._add(name, snapshot)

    def _export(self, name, snapshot):
        path, _ = QFileDialog.getSaveFileName(self, _tr("导出工作区", "Export workspace"),
                                              "workspace.json", "JSON (*.json)")
        if not path:
            return
        try:
            data = _encode(name, snapshot)
            out = QSaveFile(path)
            if not out.open(QIODevice.OpenModeFlag.WriteOnly) or out.write(data) != len(data) or not out.commit():
                self._error()
        except ValueError:
            self._error()
