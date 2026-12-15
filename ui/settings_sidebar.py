import json
from copy import deepcopy
from typing import TYPE_CHECKING, cast

from PyQt6 import sip
from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core import autostart, config, i18n
from ui.chrome_opacity import (
    CHROME_OPACITY_KEY,
    clamp_chrome_opacity,
    resolve_chrome_opacity,
)
from ui.hotkey_button import display_hotkey, is_mouse_hotkey
from ui.panels import flip, registry, store
from ui.settings.appearance_panel import AppearancePanelMixin
from ui.settings.group_hotkeys import GroupHotkeysMixin, GroupNameLabel
from ui.settings.settings_helpers import SettingsHelpersMixin
from ui.settings.sync_panel import SyncPanelMixin
from ui.settings.tooltips import apply_settings_tooltips
from ui.settings.update_panel import UpdatePanelMixin
from ui.settings.workspace_properties import WorkspaceProperties
from ui.window.hotkey_mixin import FLOAT_TAB_HOTKEY_PREFIX
from ui.window.lab_pages import offers_picker_tabs
from ui.window.module_defs import normalize_lab_visualizer_tabs, normalize_wheel_module_tabs

if TYPE_CHECKING:
    from ui.main_window import MainWindow


# UI name → (stored key, default, action, scope). Keep the existing config keys
# even though a local flip now works on groups of arbitrary modules.
_HOTKEYS = {
    'hide': ('hideWindowKey', 'Ctrl+Alt+Y', '显示 / 隐藏窗口', ''),
    'follow': ('followMouseKey', 'Ctrl+Alt+J', '移到鼠标位置', ''),
    'title_bar': ('toggleTitleBarKey', 'Ctrl+Alt+K', '标题栏显示/隐藏', ''),
    'lab_local': ('toggleLabLocalKey', '', '翻转当前组', '指针处'),
    'lab_toggle': ('toggleLabKey', 'Space', '切换标签页', '指针处'),
    'lab_global': ('toggleLabGlobalKey', 'Ctrl+Alt+L', '主取色区翻面', '全局'),
    'wheel_tab_global': ('toggleWheelTabGlobalKey', '', '切换色轮标签', '全局'),
    'slider_tab_global': ('toggleSliderTabGlobalKey', '', '切换滑条标签', '全局'),
    'pick': ('pickKey', 'Ctrl+Alt+Q', '全局取色', ''),
    'grayscale': ('grayscaleFilterKey', 'Ctrl+Alt+D', '全屏灰度滤镜', ''),
    'region_grayscale': ('regionGrayscaleKey', 'Ctrl+Alt+G', '区域灰度滤镜', ''),
    'popup_main': ('popupMainWindowKey', '', '主窗口', ''),
}


class SettingsSidebar(UpdatePanelMixin, SyncPanelMixin, AppearancePanelMixin,
                      GroupHotkeysMixin, SettingsHelpersMixin, QWidget):
    settingChanged = pyqtSignal()
    pickingThemePoint = pyqtSignal(bool)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self._parent = cast("MainWindow", parent)
        self._workspace_pages: dict[tuple[int, str], WorkspaceProperties] = {}
        self._load_config()
        self._last_persisted = ""
        self._last_settings_tab = 0
        self.init_ui()
        self.refresh_ui()

    def retranslate(self):
        """Rebuild the sidebar UI to reflect the newly active language."""
        row = self.nav.currentRow() if hasattr(self, "nav") else 0
        target_app = (self._current_appearance_target()
                      if hasattr(self, "cb_per_app_appearance") else None)
        self.init_ui()
        for key, page in list(self._workspace_pages.items()):
            if sip.isdeleted(page):
                if self._workspace_pages.get(key) is page:
                    self._workspace_pages.pop(key, None)
                continue
            page.rebuild()
        self.refresh_ui()
        if target_app is not None:
            # The rebuild creates a fresh target combo at "全局默认"; restore
            # the app the user was editing so the preview and the combos match.
            idx = self.combo_appearance_target.findData(target_app)
            if idx >= 0:
                self.combo_appearance_target.blockSignals(True)
                try:
                    self.combo_appearance_target.setCurrentIndex(idx)
                finally:
                    self.combo_appearance_target.blockSignals(False)
                self._rebuild_appearance_combos_for_target(target_app)
                self._set_parent_appearance_preview(target_app)
                self._refresh_theme_status()
        if 0 <= row < self.nav.count():
            self.nav.setCurrentRow(row)

    def init_ui(self):
        # Rebuildable: clear any previous content so retranslate() can re-run
        # this method without stacking a second layout on the widget.
        if hasattr(self, "_layout") and self._layout is not None:
            self._clear_layout(self._layout)
        else:
            self._layout = QVBoxLayout(self)
            self._layout.setContentsMargins(8, 8, 8, 8)
            self._layout.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)

        # ── Left rail: category navigation (like CSP 環境設定) ──
        self.nav = QListWidget()
        self.nav.setObjectName("NavRail")
        self.nav.setFixedWidth(108)
        self.nav.setIconSize(QSize(18, 18))
        self.nav.setUniformItemSizes(True)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setFrameShape(QFrame.Shape.NoFrame)
        for text, kind in [
            ("快捷键", "hotkeys"),
            ("界面", "interface"),
            ("窗口", "window"),
            ("屏幕取色", "eyedropper"),
            ("灰度滤镜", "filter"),
            ("同步", "software"),
            ("系统", "about"),
        ]:
            item = QListWidgetItem(i18n.tr(text))
            item.setData(Qt.ItemDataRole.UserRole, kind)
            item.setSizeHint(QSize(0, 30))
            self.nav.addItem(item)
        self.nav.currentRowChanged.connect(self._on_nav_changed)
        body.addWidget(self.nav)

        # ── Right: stacked pages ──
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self._layout.addLayout(body)
        self.stack.currentChanged.connect(self._on_page_changed)

        self._page_layouts = {}

        page_hotkeys    = self._make_page("快捷键")
        page_interface  = self._make_page("界面")
        page_window     = self._make_page("窗口")
        page_eyedropper = self._make_page("屏幕取色")
        page_filter     = self._make_page("灰度滤镜")
        page_sync       = self._make_page("同步")
        page_about      = self._make_page("系统")

        # ═══════════════════ Page 1: 快捷键 ═══════════════════
        self._build_hotkeys_page(page_hotkeys)

        # ═══════════════════ Page 2: 界面 ═══════════════════
        self._build_interface_page(page_interface)

        # ═══════════════════ Page 3: 窗口 ═══════════════════
        self._build_window_page(page_window)

        # ═══════════════════ Page 4: 屏幕取色 ═══════════════════
        self._build_eyedropper_page(page_eyedropper)

        # ═══════════════════ Page 5: 灰度滤镜 ═══════════════════
        self._build_filter_page(page_filter)

        # ═══════════════════ Page 6: 同步 ═══════════════════
        self._build_sync_page(page_sync)

        # ═══════════════════ Page 7: 系统 ═══════════════════
        self._build_about_page(page_about)
        # Keep section cards at their natural size, top-aligned: one trailing
        # stretch absorbs the fixed window's leftover height on short pages.
        for page_layout in self._page_layouts.values():
            page_layout.addStretch(1)

        # Re-apply the static hover-tooltip catalog after every (re)build so
        # language changes / retranslate() keep the Chinese/English tips in sync.
        apply_settings_tooltips(self)

    @staticmethod
    def _hotkey_line(label, controls, button, clear, scope='', detail='', elide_title=False):
        """Use the same action, scope and key columns in every section."""
        line = QWidget()
        layout = QHBoxLayout(line)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        caption = QHBoxLayout()
        if elide_title:
            title = GroupNameLabel(label)
        else:
            title = QLabel(label)
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setWordWrap(True)
            title.setBuddy(button)
        caption.addWidget(title, 1)
        if scope:
            tag = QLabel(i18n.tr(scope))
            tag.setObjectName('HotkeyScope')
            caption.addWidget(tag)
        if detail:
            labels = QVBoxLayout()
            labels.setSpacing(0)
            labels.addLayout(caption)
            subtitle = QLabel(detail)
            subtitle.setTextFormat(Qt.TextFormat.PlainText)
            subtitle.setObjectName('HotkeyScope')
            subtitle.setWordWrap(True)
            labels.addWidget(subtitle)
            caption = labels
        button.setAccessibleName(f'{label} · {i18n.tr(scope)}' if scope else label)
        clear.setToolTip(i18n.tr('清除「{action}」快捷键', action=button.accessibleName()))
        clear.setAccessibleName(clear.toolTip())
        layout.addLayout(caption, 43)
        layout.addWidget(controls, 57)
        return line

    def _build_hotkeys_page(self, page_hotkeys):
        self._conflict_banner = QFrame()
        self._conflict_banner.setObjectName("HotkeyConflictBanner")
        cb_layout = QVBoxLayout(self._conflict_banner)
        cb_layout.setContentsMargins(10, 8, 10, 8)
        cb_layout.setSpacing(2)
        self._lbl_hotkey_conflict = QLabel()
        self._lbl_hotkey_conflict.setTextFormat(Qt.TextFormat.PlainText)
        self._lbl_hotkey_conflict.setWordWrap(True)
        self._set_label_state(self._lbl_hotkey_conflict, "danger")
        cb_layout.addWidget(self._lbl_hotkey_conflict)
        self._conflict_banner.setVisible(False)
        page_hotkeys.addWidget(self._conflict_banner)

        def section(title, toggle=None):
            card, layout = self._begin_card(page_hotkeys, i18n.tr(title))
            if toggle is not None:
                heading = QHBoxLayout()
                heading.addWidget(layout.takeAt(0).widget(), 1)
                heading.addWidget(toggle)
                layout.addLayout(heading)
            layout.setSpacing(5)
            layout.setContentsMargins(10, 6, 10, 8)
            page_hotkeys.addWidget(card)
            return layout

        def action(layout, name, detail=''):
            key, default, label, scope = _HOTKEYS[name]
            row, button, clear = self._make_hotkey_row(
                key, self.cfg.get(key, default), self.save_hotkeys, allow_mouse=True)
            setattr(self, f'btn_{name}', button)
            setattr(self, f'btn_{name}_none', clear)
            line = self._hotkey_line(i18n.tr(label), row, button, clear, scope, detail)
            layout.addWidget(line)
            return line

        window = section('窗口控制')
        action(window, 'hide')
        self.cb_follow_mouse = QCheckBox(i18n.tr('重新显示时移到鼠标位置'))
        self.cb_follow_mouse.stateChanged.connect(self.save_settings)
        window.addWidget(self.cb_follow_mouse)
        self._visibility_hint = QLabel()
        self._visibility_hint.setWordWrap(True)
        self._visibility_hint.setTextFormat(Qt.TextFormat.PlainText)
        window.addWidget(self._visibility_hint)
        action(window, 'follow', detail=i18n.tr('不隐藏窗口，直接移到光标处'))
        action(window, 'title_bar')

        self._build_group_hotkeys_card(page_hotkeys)

        views = section('翻面与标签页')
        for name in ('lab_local', 'lab_toggle', 'lab_global', 'wheel_tab_global', 'slider_tab_global'):
            action(views, name)

        picking = section('取色与灰度')
        for name in ('pick', 'grayscale', 'region_grayscale'):
            action(picking, name)

        self._floating_hotkey_entries = {}
        self.card_floating_hotkeys, cl_float_hk = self._begin_card(
            page_hotkeys, i18n.tr("浮窗快捷键"))
        lbl_float_hk_hint = QLabel(i18n.tr(
            "浮窗可跟随全局标签切换快捷键，也可单独设键。"))
        lbl_float_hk_hint.setObjectName("StatusHint")
        lbl_float_hk_hint.setWordWrap(True)
        cl_float_hk.addWidget(lbl_float_hk_hint)
        self._floating_hotkeys_rows = QVBoxLayout()
        self._floating_hotkeys_rows.setContentsMargins(0, 0, 0, 0)
        self._floating_hotkeys_rows.setSpacing(10)
        cl_float_hk.addLayout(self._floating_hotkeys_rows)
        self.card_floating_hotkeys.setVisible(False)
        page_hotkeys.addWidget(self.card_floating_hotkeys)

        # ── Card: 笔尖弹出面板 (CSP 模式) ──
        self._popup_hotkey_entries = {}
        self.card_popup_hotkeys, cl_popup_hk = self._begin_card(
            page_hotkeys, i18n.tr("笔尖弹出面板 (CSP 模式)"))
        lbl_popup_hint = QLabel(i18n.tr(
            "按快捷键将面板移到笔尖，再按一次或点击外部即可返回。"))
        lbl_popup_hint.setObjectName("StatusHint")
        lbl_popup_hint.setWordWrap(True)
        cl_popup_hk.addWidget(lbl_popup_hint)

        self.cb_popup_block_click = QCheckBox(i18n.tr("弹回时拦截外部点击（防止误画）"))
        self.cb_popup_block_click.toggled.connect(self.save_hotkeys)
        cl_popup_hk.addWidget(self.cb_popup_block_click)

        action(cl_popup_hk, 'popup_main')

        self._popup_hotkeys_rows = QVBoxLayout()
        self._popup_hotkeys_rows.setContentsMargins(0, 0, 0, 0)
        self._popup_hotkeys_rows.setSpacing(6)
        cl_popup_hk.addLayout(self._popup_hotkeys_rows)

        self._lbl_popup_empty_hint = QLabel(i18n.tr(
            "在模块库中新建浮窗后，可在这里设置它的弹出快捷键。"))
        self._lbl_popup_empty_hint.setObjectName("StatusHint")
        self._lbl_popup_empty_hint.setWordWrap(True)
        cl_popup_hk.addWidget(self._lbl_popup_empty_hint)
        page_hotkeys.addWidget(self.card_popup_hotkeys)

        options = section('快捷键选项')
        self.cb_zone_filter = QCheckBox(i18n.tr('排除任务栏与托盘区域'))
        self.cb_zone_filter.stateChanged.connect(self.save_settings)
        options.addWidget(self.cb_zone_filter)
        for text in ('鼠标按键在任务栏、托盘和系统菜单上不触发快捷键。',
                     '随时打开设置：Ctrl+Alt+Shift+,（不可更改）'):
            hint = QLabel(i18n.tr(text))
            hint.setObjectName('StatusHint')
            hint.setWordWrap(True)
            options.addWidget(hint)

    # ── Rail / page navigation ───────────────────────────────────────────

    def _on_nav_changed(self, row):
        """Rail selection → switch the stacked page."""
        self._last_settings_tab = row
        if 0 <= row < self.stack.count() and self.stack.currentIndex() != row:
            self.stack.setCurrentIndex(row)
        self._refresh_nav_icons()

    def _on_page_changed(self, index):
        """Programmatic page switch (e.g. restoring last page on open)."""
        self._last_settings_tab = index
        if 0 <= index < self.nav.count() and self.nav.currentRow() != index:
            self.nav.setCurrentRow(index)

    def refresh_ui(self):
        self._load_config()
        self._refresh_workspace_pages()
        
        # 1. Hotkeys
        for name, (key, default, _, _) in _HOTKEYS.items():
            button = getattr(self, f'btn_{name}')
            self._set_key(button, self.cfg.get(key, default))
        self.cb_follow_mouse.blockSignals(True)
        self.cb_follow_mouse.setChecked(self.cfg.get("followMouseEnabled", False))
        self.cb_follow_mouse.blockSignals(False)
        self.cb_popup_block_click.blockSignals(True)
        self.cb_popup_block_click.setChecked(self.cfg.get("popupBlockOutsideClick", False))
        self.cb_popup_block_click.blockSignals(False)

        self._sync_hotkey_none_buttons()
        self.refresh_floating_hotkeys_ui()
        
        self.combo_grayscale_mode.blockSignals(True)
        backend = self.cfg.get("grayscaleFilterBackend", "dcomp")
        if backend not in ("dcomp", "mag"):
            backend = "dcomp"
        self._update_grayscale_screen_options(backend)
        self._update_grayscale_mode_options(backend)
        self.combo_grayscale_mode.blockSignals(False)

        self.combo_grayscale_backend.blockSignals(True)
        _idx = self.combo_grayscale_backend.findData(backend)
        self.combo_grayscale_backend.setCurrentIndex(_idx if _idx >= 0 else 0)
        self.combo_grayscale_backend.blockSignals(False)
        self._refresh_grayscale_region_ui()
        self._refresh_grayscale_status_ui()
        self._update_grayscale_backend_note()

        self.cb_zone_filter.blockSignals(True)
        self.cb_zone_filter.setChecked(self.cfg.get("mouseHotkeyZoneFilter", True))
        self.cb_zone_filter.blockSignals(False)
        
        # 2. Interface — per-app appearance controls first, then the three
        # combos rebuilt for the current target (global or one app).
        self.cb_per_app_appearance.blockSignals(True)
        self.cb_per_app_appearance.setChecked(
            bool(self.cfg.get("perAppAppearanceEnabled", False)))
        self.cb_per_app_appearance.blockSignals(False)
        self.row_app_appearance_scope.setVisible(
            self.cb_per_app_appearance.isChecked())
        self._refresh_appearance_target_items()
        self._rebuild_appearance_combos_for_target(
            self._current_appearance_target())

        _lang_idx = self.cmb_language.findData(self.cfg.get("language", "auto"))
        self.cmb_language.blockSignals(True)
        self.cmb_language.setCurrentIndex(_lang_idx if _lang_idx >= 0 else 0)
        self.cmb_language.blockSignals(False)

        self._refresh_theme_status()
        
        font_val = self.cfg.get("fontSize", 100)
        self.lbl_font_size.setText(f"{font_val}%")
        
        zoom_val = self.cfg.get("pickerZoom", 6)
        self.lbl_picker_zoom.setText(f"{zoom_val}×")

        if hasattr(self, "combo_picker_sample_size"):
            _sample_idx = self.combo_picker_sample_size.findData(
                int(self.cfg.get("pickerSampleSize", 1))
            )
            self.combo_picker_sample_size.blockSignals(True)
            self.combo_picker_sample_size.setCurrentIndex(
                _sample_idx if _sample_idx >= 0 else 0
            )
            self.combo_picker_sample_size.blockSignals(False)

        if hasattr(self, "cb_picker_shortcuts_hint"):
            self.cb_picker_shortcuts_hint.blockSignals(True)
            self.cb_picker_shortcuts_hint.setChecked(
                bool(self.cfg.get("pickerShowShortcutsHint", True))
            )
            self.cb_picker_shortcuts_hint.blockSignals(False)
        
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(self.cfg.get("uiScale", 100))
        self.zoom_slider.blockSignals(False)
        self.lbl_zoom.setText(f"{self.zoom_slider.value()}%")

        opacity_val = resolve_chrome_opacity(self.cfg)
        self.opacity_slider.blockSignals(True)
        self.opacity_slider.setValue(opacity_val)
        self.opacity_slider.blockSignals(False)
        self.lbl_opacity.setText(f"{opacity_val}%")
        
        # Checkboxes
        for cb, key, default in [
            (self.cb_taskbar_icon, "showTaskbarIcon", False),
            (self.cb_lock_size, "lockWindowSize", False),
            (self.cb_lock_position, "lockWindowPosition", False),
            (self.cb_autostart, "openAtLogin", False),
            (self.cb_only_drawing, "onlyShowInCsp", True),
            (self.cb_hide_on_menu, "hideOnPopupMenu", False),
            (self.cb_no_focus, "noFocusMode", True)
        ]:
            cb.blockSignals(True)
            cb.setChecked(self.cfg.get(key, default))
            cb.blockSignals(False)

        self.cb_show_title_bar.blockSignals(True)
        self.cb_show_title_bar.setChecked(self.cfg.get("showTitleBar", True))
        self.cb_show_title_bar.blockSignals(False)

        self.cb_show_window_border.blockSignals(True)
        self.cb_show_window_border.setChecked(self.cfg.get("showWindowBorder", True))
        self.cb_show_window_border.blockSignals(False)
            
        # 3. Software Version
        _idx = self.combo_software.findData(self.cfg.get("syncSoftware", "auto"))
        self.combo_software.blockSignals(True)
        self.combo_software.setCurrentIndex(_idx if _idx >= 0 else 0)
        self.combo_software.blockSignals(False)
        
        # Migrate legacy CSP version keys to simplified 4.x / 5.x scheme;
        # csp5.1 memory sync was removed → force back to auto.
        _csp_migration = {"csp4.0": "csp4.x", "csp4.2.7-ex": "csp4.x",
                          "csp5.0": "csp5.x", "csp5.0-ex": "csp5.x",
                          "csp5.1": "auto"}
        raw_csp = str(self.cfg.get("cspVersion", "auto") or "auto")
        raw_csp = _csp_migration.get(raw_csp, raw_csp)
        _idx = self.combo_csp.findData(raw_csp)
        self.combo_csp.blockSignals(True)
        self.combo_csp.setCurrentIndex(_idx if _idx >= 0 else 0)
        self.combo_csp.blockSignals(False)
        self._refresh_csp_version_hint()
        
        self.combo_sai.blockSignals(True)
        self.combo_sai.setCurrentText(self.cfg.get("sai2Version", "auto"))
        self.combo_sai.blockSignals(False)
        self.combo_sai_panel.blockSignals(True)
        self.combo_sai_panel.setCurrentText(self.cfg.get("sai2PanelMode", "auto"))
        self.combo_sai_panel.blockSignals(False)

        udm_display_map = {"auto": "auto", "udm4.0": "udm4.0pro", "udm4.0-ex": "udm4.0ex"}
        self.combo_udm.blockSignals(True)
        self.combo_udm.setCurrentText(udm_display_map.get(self.cfg.get("udmVersion", "auto"), "auto"))
        self.combo_udm.blockSignals(False)
        
        self._refresh_ps_instances()
        self.combo_ps.blockSignals(True)
        self.combo_ps.setCurrentText(self.cfg.get("psVersion", "auto"))
        self.combo_ps.blockSignals(False)
        
        self.update_version_visibility()
        self.apply_theme()
        self._refresh_autostart_status()

    def _sync_hotkey_none_buttons(self):
        """Only show a clear action for a bound key, without shifting columns."""
        for name in _HOTKEYS:
            button = getattr(self, f"btn_{name}", None)
            none_btn = getattr(self, f"btn_{name}_none", None)
            if button is None or none_btn is None:
                continue
            bound = bool(button.val)
            none_btn.setEnabled(bound)
            none_btn.setVisible(bound)
        self._refresh_hotkey_conflict_ui()

    def _collect_hotkey_slots(self) -> list[tuple[str, str, object]]:
        slots: list[tuple[str, str, object]] = []
        group_keys = {btn.val for btn in self._group_hotkey_buttons}
        for name, (_, _, label, _) in _HOTKEYS.items():
            btn = getattr(self, f'btn_{name}')
            val = btn.val or ''
            if name in ('lab_local', 'lab_toggle') and is_mouse_hotkey(val):
                # A hover action can double-flip a dedicated group on the same click.
                # Otherwise keep local mouse actions outside the global key registry.
                if val not in group_keys:
                    val = ''
            title = i18n.tr('主窗口笔尖弹出' if name == 'popup_main' else label)
            slots.append((title, val, btn))
        for wid, refs in (getattr(self, "_floating_hotkey_entries", None) or {}).items():
            btn = refs["btn_tab"]
            slots.append((f"{wid} · {i18n.tr('标签切换')}", btn.val or "", btn))
        for wid, refs in (getattr(self, "_popup_hotkey_entries", None) or {}).items():
            btn = refs.get("btn_popup") if isinstance(refs, dict) else None
            val = getattr(btn, "val", "") or ""
            slots.append((f"{wid} · {i18n.tr('笔尖弹出')}", val, btn))
        slots.extend((btn.accessibleName(), btn.val, btn) for btn in self._group_hotkey_buttons)
        return slots

    @staticmethod
    def _set_key(button, value):
        button.val = value
        button.setText(i18n.tr(display_hotkey(value)) if value else i18n.tr('未绑定'))

    def _update_visibility_hint(self, conflict):
        locked = self.cfg.get('lockWindowPosition', False)
        follow_on = self.cb_follow_mouse.isChecked()
        hide_key = self.btn_hide.val.strip() if self.btn_hide.val else ''
        key = i18n.tr(display_hotkey(hide_key)) if hide_key else ''
        self.cb_follow_mouse.setEnabled(not locked)
        if locked:
            hint = i18n.tr('窗口位置已锁定，只能在原位显示。可在「窗口」中解除锁定。')
        elif follow_on:
            hint = (
                i18n.tr('按 {key} 隐藏，再按一次在鼠标处显示。', key=key)
                if key else i18n.tr('重新显示窗口时会自动移到鼠标位置。')
            )
        else:
            hint = (
                i18n.tr('未勾选时原位显隐；勾选后按 {key} 在鼠标处显隐。', key=key)
                if key else i18n.tr('未勾选时原位显隐；勾选后重新显示时移到鼠标处。')
            )
        self._visibility_hint.setText(hint)
        self._set_label_state(self._visibility_hint, 'linked' if follow_on and not locked else 'muted')
        self._visibility_hint.setVisible(bool(hint) and not conflict)

    def _refresh_hotkey_conflict_ui(self) -> None:
        lbl = getattr(self, "_lbl_hotkey_conflict", None)
        banner = getattr(self, "_conflict_banner", None)
        if lbl is None:
            return
        slots = self._collect_hotkey_slots()

        by_key: dict[str, tuple[str, list[tuple[str, object]]]] = {}
        for name, raw, btn in slots:
            norm = raw.lower().strip()
            if not norm:
                continue
            if norm not in by_key:
                by_key[norm] = (display_hotkey(raw), [(name, btn)])
            else:
                by_key[norm][1].append((name, btn))

        conflicting_btns: set[int] = set()
        conflicts: list[str] = []
        for disp, entries in by_key.values():
            if len(entries) > 1:
                names = [n for n, _b in entries]
                for _n, b in entries:
                    if b is not None:
                        conflicting_btns.add(id(b))
                conflicts.append(
                    i18n.tr(
                        "快捷键冲突：{key} 已用于 {slots}。请清除或更换重复的按键。",
                        key=i18n.tr(disp),
                        slots=" / ".join(names),
                    )
                )

        self._update_visibility_hint(id(self.btn_hide) in conflicting_btns
                                     or id(self.btn_follow) in conflicting_btns)
        for _name, _raw, btn in slots:
            if btn is None:
                continue
            is_conf = id(btn) in conflicting_btns
            if bool(btn.property("hotkeyConflict")) != is_conf:
                btn.setProperty("hotkeyConflict", is_conf)
                st = btn.style()
                st.unpolish(btn)
                st.polish(btn)

        if conflicts:
            lbl.setText("\n".join(conflicts))
            lbl.setVisible(True)
            if banner is not None:
                banner.setVisible(True)
        else:
            lbl.setText("")
            lbl.setVisible(False)
            if banner is not None:
                banner.setVisible(False)

    def _prompt_hotkey_conflict(self, active_btn, new_val: str) -> None:
        if (
            not new_val
            or active_btn is None
            or not self.isVisible()
            or getattr(self, "_suppress_conflict_prompt", False)
        ):
            return
        norm = new_val.lower().strip()
        if not norm:
            return
        slots = self._collect_hotkey_slots()
        current_label = ""
        colliding: list[tuple[str, object]] = []
        for label, raw, btn in slots:
            if btn is active_btn:
                current_label = label
                continue
            if raw.lower().strip() == norm and btn is not None:
                colliding.append((label, btn))
        if not colliding:
            return
        from PyQt6.QtWidgets import QMessageBox

        owners = " / ".join(lbl for lbl, _b in colliding)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle(i18n.tr("快捷键冲突"))
        box.setText(
            i18n.tr(
                "快捷键「{key}」已被「{owner}」占用。\n\n是否解绑「{owner}」并将此快捷键改绑到「{current}」？",
                key=i18n.tr(display_hotkey(new_val)),
                owner=owners,
                current=current_label or i18n.tr("当前功能"),
            )
        )
        btn_replace = box.addButton(i18n.tr("替换绑定"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(i18n.tr("保留冲突"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is btn_replace:
            self._suppress_conflict_prompt = True
            try:
                for _lbl, other_btn in colliding:
                    other_btn.unbind()
            finally:
                self._suppress_conflict_prompt = False

    def _clear_floating_hotkeys_rows(self) -> None:
        self._floating_hotkey_entries = {}
        while self._floating_hotkeys_rows.count():
            item = self._floating_hotkeys_rows.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._popup_hotkey_entries = {}
        if hasattr(self, "_popup_hotkeys_rows"):
            while self._popup_hotkeys_rows.count():
                item = self._popup_hotkeys_rows.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.hide()
                    widget.deleteLater()

    def _open_floating_windows_for_hotkeys(self) -> list:
        mv = getattr(self, "_parent", None)
        if mv is None:
            return []
        unique_fn = getattr(mv, "_unique_floating_windows", None)
        if callable(unique_fn):
            try:
                windows = list(unique_fn())
            except RuntimeError:
                return []
        else:
            fw_fn = getattr(mv, "floating_windows", None)
            if not callable(fw_fn):
                return []
            windows = []
            seen = set()
            for win in fw_fn().values():
                if win is not None and id(win) not in seen:
                    seen.add(id(win))
                    windows.append(win)
        return windows

    @staticmethod
    def _floating_window_display_title(win, pids: list[str], win_id: str) -> str:
        titles: list[str] = []
        for pid in (pids or ([win_id] if win_id else [])):
            if pid in registry.WORKSPACE_MODULES:
                titles.append(registry.module_title(pid, english=i18n.get_language() == i18n.LANG_EN, qualified=True))
            else:
                titles.append(pid)
        if titles:
            return " / ".join(titles)
        return (win.windowTitle() if hasattr(win, "windowTitle") else "") or win_id

    def _set_floating_hotkey_pref(self, window_id: str, field: str, value,
                                  none_btn=None) -> None:
        config.set_floating_window_hotkey_field(self.cfg, window_id, field, value)
        mv = getattr(self, "_parent", None)
        if mv is not None and isinstance(getattr(mv, "cfg", None), dict):
            config.set_floating_window_hotkey_field(mv.cfg, window_id, field, value)
        if none_btn is not None:
            bound = bool(value)
            none_btn.setEnabled(bound)
            none_btn.setVisible(bound)
        if isinstance(value, str) and value:
            self._prompt_hotkey_conflict(self.sender(), value)
        self._refresh_hotkey_conflict_ui()
        self._persist_and_emit()

    def _build_floating_hotkey_section(
        self, win_id: str, title: str, pages: list, slider_pids: list, planes=(),
    ) -> tuple[QWidget, dict]:
        hk = config.get_floating_window_hotkeys(self.cfg, win_id)
        box_widget = QWidget()
        layout = QVBoxLayout(box_widget)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(6)

        lbl_title = QLabel(title)
        lbl_title.setWordWrap(True)
        title_font = lbl_title.font()
        title_font.setBold(True)
        lbl_title.setFont(title_font)
        layout.addWidget(lbl_title)

        refs: dict[str, object] = {}
        has_picker_tabs = offers_picker_tabs(pages, planes, slider_pids)
        has_slider = bool(slider_pids)

        if has_picker_tabs:
            cb_wheel_tab = QCheckBox(i18n.tr("跟随全局色轮标签快捷键"))
            cb_wheel_tab.setChecked(bool(hk["follow_global_wheel_tab"]))
            cb_wheel_tab.toggled.connect(
                lambda checked, wid=win_id: self._set_floating_hotkey_pref(
                    wid, "follow_global_wheel_tab", bool(checked)))
            layout.addWidget(cb_wheel_tab)
            refs["cb_follow_wheel_tab"] = cb_wheel_tab

        if has_slider:
            cb_slider_tab = QCheckBox(i18n.tr("跟随全局滑条标签快捷键"))
            cb_slider_tab.setChecked(bool(hk["follow_global_slider_tab"]))
            cb_slider_tab.toggled.connect(
                lambda checked, wid=win_id: self._set_floating_hotkey_pref(
                    wid, "follow_global_slider_tab", bool(checked)))
            layout.addWidget(cb_slider_tab)
            refs["cb_follow_slider_tab"] = cb_slider_tab

        def save_tab_key(value):
            self._set_floating_hotkey_pref(win_id, "tab_key", value, none_btn=clear)

        row, button, clear = self._make_hotkey_row(
            f"{FLOAT_TAB_HOTKEY_PREFIX}{win_id}", hk["tab_key"], save_tab_key, allow_mouse=True)
        layout.addWidget(self._hotkey_line(i18n.tr("本浮窗标签切换"), row, button, clear))
        refs["btn_tab"] = button
        refs["btn_tab_none"] = clear
        return box_widget, refs

    def _build_popup_hotkey_row(self, win_id: str, title: str) -> tuple[QWidget, dict]:
        hk = config.get_floating_window_hotkeys(self.cfg, win_id)
        init_val = hk["popup_key"]
        none_ref: list = []
        row_w, btn, none_btn = self._make_hotkey_row(
            f"__float_popup__:{win_id}", init_val,
            lambda val, wid=win_id, nr=none_ref:
            self._set_floating_hotkey_pref(
                wid, "popup_key", val, none_btn=nr[0] if nr else None),
            allow_mouse=True,
        )
        none_ref.append(none_btn)
        row_container = self._hotkey_line(i18n.tr('浮窗 · {title}', title=title), row_w, btn, none_btn)
        return row_container, {"btn_popup": btn, "btn_popup_none": none_btn}

    def refresh_floating_hotkeys_ui(self) -> None:
        """Rebuild the dynamic floating-window hotkey card from open floats."""
        if not hasattr(self, "card_floating_hotkeys"):
            return
        mv = getattr(self, "_parent", None)
        if mv is not None and isinstance(getattr(mv, "cfg", None), dict):
            parent_fh = mv.cfg.get("floatingWindowHotkeys")
            if isinstance(parent_fh, dict):
                self.cfg["floatingWindowHotkeys"] = {
                    k: dict(v) if isinstance(v, dict) else v
                    for k, v in parent_fh.items()
                }
            elif "floatingWindowHotkeys" in self.cfg:
                self.cfg["floatingWindowHotkeys"] = {}
        self._clear_floating_hotkeys_rows()
        windows = self._open_floating_windows_for_hotkeys()
        # Group shortcuts stay bound for live windows, even if the current
        # face has no visible panels. Popup/tab controls require visible content.
        self._refresh_group_hotkeys(windows)
        has_content = getattr(mv, "_floating_window_has_visible_content", None)
        if callable(has_content):
            windows = [w for w in windows if has_content(w)]
        classify_fn = getattr(mv, "_classify_floating_window", None) if mv is not None else None

        rendered = 0
        popup_rendered = 0
        for win in windows:
            win_id = getattr(win, "panel_id", "") or ""
            if not win_id:
                continue
            pids = list(getattr(win, "panel_ids", ()) or ())
            if callable(classify_fn):
                pages, planes, slider_pids = classify_fn(win)
            else:
                pages, planes, slider_pids = [], [], (pids or [win_id])
            title = self._floating_window_display_title(win, pids, win_id)

            if hasattr(self, "_popup_hotkeys_rows"):
                popup_row, popup_refs = self._build_popup_hotkey_row(win_id, title)
                self._popup_hotkeys_rows.addWidget(popup_row)
                self._popup_hotkey_entries[win_id] = popup_refs
                popup_rendered += 1

            if not slider_pids and not offers_picker_tabs(pages, planes, slider_pids):
                continue
            section, refs = self._build_floating_hotkey_section(
                win_id, title, pages, slider_pids, planes)
            self._floating_hotkeys_rows.addWidget(section)
            self._floating_hotkey_entries[win_id] = refs
            rendered += 1

        self.card_floating_hotkeys.setVisible(rendered > 0)
        if hasattr(self, "_lbl_popup_empty_hint"):
            self._lbl_popup_empty_hint.setVisible(popup_rendered == 0)
        self._refresh_hotkey_conflict_ui()

    def save_hotkeys(self, new_val=None):
        active = self.sender()
        for name, (key, _, _, _) in _HOTKEYS.items():
            self.cfg[key] = getattr(self, f'btn_{name}').val
        self.cfg['popupBlockOutsideClick'] = self.cb_popup_block_click.isChecked()
        self._sync_hotkey_none_buttons()
        if isinstance(new_val, str) and new_val:
            self._prompt_hotkey_conflict(active, new_val)
        self._refresh_grayscale_status_ui()
        self._persist_and_emit()

    def _grayscale_filter_config(self) -> dict:
        """Map the grayscale controls to persisted config values."""
        screen_text = self.combo_grayscale_screen.currentText()
        backend = self.combo_grayscale_backend.currentData() or "dcomp"
        mode = self.combo_grayscale_mode.currentData() or "oklch"
        use_mag = backend == "mag"
        return {
            "grayscaleFilterScreen": (
                "all"
                if use_mag
                else (screen_text.split(":")[0].strip()
                      if ":" in screen_text else screen_text)
            ),
            "grayscaleFilterMode": "luma" if (mode == "luma" or use_mag) else "oklch",
            "grayscaleFilterBackend": backend,
        }

    def save_settings(self):
        target_app = self._current_appearance_target()
        self.cfg["perAppAppearanceEnabled"] = bool(
            self.cb_per_app_appearance.isChecked())

        theme_key = self.combo_theme.currentData() or "auto"

        # Slider visual theme (key stored as combo item data)
        slider_key = self.combo_slider_style.currentData()
        slider_key = slider_key if slider_key else "default"

        # Border visual theme ("auto" = follow the slider theme's pairing)
        border_key = self.combo_border_style.currentData()
        border_key = border_key if border_key else "auto"

        if target_app is not None:
            # Per-app editing: "inherit" removes just that field so the app
            # follows the global value for it (partial overrides stay partial).
            config.set_app_appearance_field(
                self.cfg, target_app, "ui-theme", theme_key)
            config.set_app_appearance_field(
                self.cfg, target_app, "sliderStyle", slider_key)
            config.set_app_appearance_field(
                self.cfg, target_app, "borderStyle", border_key)
        else:
            self.cfg["ui-theme"] = theme_key
            self.cfg["sliderStyle"] = slider_key
            self.cfg["borderStyle"] = border_key

        
        refresh_visibility = False
        if self.cfg.get("followMouseEnabled", False) != self.cb_follow_mouse.isChecked():
            self.cfg["followMouseEnabled"] = self.cb_follow_mouse.isChecked()
            refresh_visibility = True
        else:
            self.cfg["followMouseEnabled"] = self.cb_follow_mouse.isChecked()
        # settingChanged → on_settings_saved → update_hotkey_bindings 会把
        # 该开关写进 global_hotkeys 的模块级闸门，改动即时生效、无需重启。
        self.cfg["mouseHotkeyZoneFilter"] = self.cb_zone_filter.isChecked()
        self.cfg["lockWindowSize"] = self.cb_lock_size.isChecked()
        if self.cfg.get("lockWindowPosition", False) != self.cb_lock_position.isChecked():
            self.cfg["lockWindowPosition"] = self.cb_lock_position.isChecked()
            refresh_visibility = True
        if refresh_visibility:
            self._refresh_hotkey_conflict_ui()
        
        old_autostart = self.cfg.get("openAtLogin", False)
        new_autostart = self.cb_autostart.isChecked()
        if old_autostart != new_autostart:
            ok = autostart.apply_autostart(new_autostart)
            if not ok:
                # 注册表写入失败（windowed 下 print 不可见）：回滚配置与勾选
                self.cfg["openAtLogin"] = old_autostart
                self.cb_autostart.blockSignals(True)
                try:
                    self.cb_autostart.setChecked(old_autostart)
                finally:
                    self.cb_autostart.blockSignals(False)
            else:
                # 注册表写入成功后才把新状态落进配置；否则下次 refresh_ui()
                # 会重新加载旧值，勾选看起来"保存不生效"，也无法通过再勾一次
                # 触发注册表同步。
                self.cfg["openAtLogin"] = new_autostart
        else:
            # 配置与勾选本来一致：保持 cfg 同步（幂等，避免脏值残留）。
            self.cfg["openAtLogin"] = new_autostart
            
        self.cfg["onlyShowInCsp"] = self.cb_only_drawing.isChecked()
        self.cfg["hideOnPopupMenu"] = self.cb_hide_on_menu.isChecked()
        self.cfg["showTaskbarIcon"] = self.cb_taskbar_icon.isChecked()
        self.cfg["showTitleBar"] = self.cb_show_title_bar.isChecked()
        self.cfg["showWindowBorder"] = self.cb_show_window_border.isChecked()
        self.cfg["noFocusMode"] = self.cb_no_focus.isChecked()
        
        self.cfg["syncSoftware"] = self.combo_software.currentData() or "auto"
        
        self.cfg["cspVersion"] = self.combo_csp.currentData() or "auto"
        self.cfg["sai2Version"] = self.combo_sai.currentText()
        self.cfg["sai2PanelMode"] = self.combo_sai_panel.currentText()

        udm_val_map = {"auto": "auto", "udm4.0pro": "udm4.0", "udm4.0ex": "udm4.0-ex"}
        self.cfg["udmVersion"] = udm_val_map.get(self.combo_udm.currentText(), "auto")
        self.cfg["psVersion"] = self.combo_ps.currentText()
        
        self.cfg["uiScale"] = self.zoom_slider.value()
        self.cfg[CHROME_OPACITY_KEY] = clamp_chrome_opacity(self.opacity_slider.value())
        if hasattr(self, "combo_picker_sample_size"):
            _sample_data = self.combo_picker_sample_size.currentData()
            self.cfg["pickerSampleSize"] = int(_sample_data) if _sample_data in (1, 3, 5) else 1
        if hasattr(self, "cb_picker_shortcuts_hint"):
            self.cfg["pickerShowShortcutsHint"] = self.cb_picker_shortcuts_hint.isChecked()
        
        self.cfg.update(self._grayscale_filter_config())

        self._persist_and_emit()
        self.update_version_visibility()
        # Mark apps that have overrides, keep the edited target selected, and
        # rebuild the combos against the values just saved (an app entry may
        # have been pruned by "inherit").
        target_app = self._current_appearance_target()
        self._refresh_appearance_target_items()
        self._rebuild_appearance_combos_for_target(target_app)
        self._refresh_theme_status()
        self.apply_theme()
        self._refresh_autostart_status()

    def _workspace_config(self):
        # Dragging and docking can update the live model before it is flushed.
        if getattr(self._parent, "_workspace_active", False):
            return self._parent.cfg
        return self.cfg

    def workspace_properties(self, pid: str, parent: QWidget) -> QWidget:
        """Return the editor's scrollable property page, one live widget per panel."""
        cache_key = (id(parent), pid)
        page = self._workspace_pages.get(cache_key)
        if page is not None and sip.isdeleted(page):
            if self._workspace_pages.get(cache_key) is page:
                self._workspace_pages.pop(cache_key, None)
            page = None
        if page is None:
            page = WorkspaceProperties(self, pid, parent)
            self._workspace_pages[cache_key] = page

            def forget(cache_key=cache_key, current=page):
                if self._workspace_pages.get(cache_key) is current:
                    self._workspace_pages.pop(cache_key, None)

            page.destroyed.connect(forget)
        page.apply_theme()
        page.refresh(self._workspace_config())
        return page

    def _refresh_workspace_pages(self):
        for key, page in list(self._workspace_pages.items()):
            if sip.isdeleted(page):
                if self._workspace_pages.get(key) is page:
                    self._workspace_pages.pop(key, None)
                continue
            page.refresh(self._workspace_config())

    def notify_module_changed(self):
        """Synchronize editor controls without rebuilding the preferences form."""
        self._load_config()
        self._refresh_workspace_pages()

    def notify_lab_settings_changed(self):
        self.notify_module_changed()

    def _load_config(self):
        self.cfg = config.load_hotkey_config()
        self._loaded_cfg = deepcopy(self.cfg)

    def _write_config(self, cfg):
        config.save_hotkey_config(cfg)
        self.cfg = cfg
        self._loaded_cfg = deepcopy(cfg)
        self._last_persisted = json.dumps(cfg, sort_keys=True, ensure_ascii=False, indent=2)

    def _persist_config(self):
        """Patch only edits since refresh onto the current on-disk configuration.

        The preferences window is modeless. A list of protected workspace keys
        would miss new panels, extension data and keys removed by a layout reset.
        """
        changes = {k: v for k, v in self.cfg.items()
                   if k not in self._loaded_cfg or self._loaded_cfg[k] != v}
        removed = self._loaded_cfg.keys() - self.cfg.keys()
        if changes or removed:
            latest = config.load_hotkey_config()
            latest.update(changes)
            for key in removed:
                latest.pop(key, None)
            self._write_config(latest)

    def _persist_and_emit(self):
        self._persist_config()
        self.settingChanged.emit()

    def _save_workspace(self, *, reset_layout=False, **changes):
        """Apply one local edit, including any dependent wheel changes, atomically."""
        window = self._parent
        editing = getattr(window, "_workspace_active", False)
        if editing:
            before = window._is_wheel_enabled(), window._is_lab_enabled()
            latest = window.cfg
        else:
            latest = config.load_hotkey_config()
        if reset_layout:
            store.clear(latest)
            latest.pop("pickerDocks", None)
        if "slidersTabs" in changes:
            from ui.window.panels_mixin import set_slider_tabs
            set_slider_tabs(latest, changes.pop("slidersTabs"))
        latest.update(changes)
        if "wheelModuleTabs" in changes or "colorSpaceModule" in changes:
            active = latest["colorSpaceModule"]
            tabs = normalize_wheel_module_tabs(
                latest["wheelModuleTabs"], latest["wheelModuleOrder"], active)
            if "colorSpaceModule" in changes and active not in tabs:
                tabs = normalize_wheel_module_tabs(tabs + [active], latest["wheelModuleOrder"])
            latest["wheelModuleTabs"] = tabs
            latest["colorSpaceModule"] = active if active in tabs else tabs[0]
        if "labVisualizerTabs" in changes or "visualizerMode" in changes:
            active = latest.get("visualizerMode", "oklab")
            tabs = normalize_lab_visualizer_tabs(
                latest.get("labVisualizerTabs"), latest.get("labVisualizerOrder"), active)
            if "visualizerMode" in changes and active not in tabs:
                tabs = normalize_lab_visualizer_tabs(
                    tabs + [active], latest.get("labVisualizerOrder"))
            latest["labVisualizerTabs"] = tabs
            latest["visualizerMode"] = active if active in tabs else tabs[0]

        # A concrete picker selected in Properties can live on the other
        # face. Reveal it in the same undo step as the mode change. Do not
        # treat a legacy shared slot as an individual mode assignment.
        groups = flip.groups(latest)
        if groups and registry.PICKER not in flip.members(groups):
            if "colorSpaceModule" in changes:
                latest[flip.KEY] = flip.revealed(groups, registry.wheel_panel_id(latest["colorSpaceModule"]))
            elif "visualizerMode" in changes:
                latest[flip.KEY] = flip.revealed(groups, registry.lab_panel_id(latest["visualizerMode"]))

        picker_drop = getattr(window, "picker_drop", None) if reset_layout else None
        begin = getattr(picker_drop, "begin_workspace_replace", None)
        restore = getattr(picker_drop, "restore_from_config", None)
        if editing:
            # The editor owns undo and live state. Persist before the wheels
            # reload their renderer config; never rebind global shortcuts here.
            config.save_hotkey_config(latest)
            if callable(begin):
                begin()
            try:
                window._apply_workspace_settings(*before)
            finally:
                if callable(restore):
                    restore()
            window._workspace_changed()
        else:
            self._write_config(latest)
            self._refresh_workspace_pages()
            if callable(begin):
                begin()
            try:
                self.settingChanged.emit()
            finally:
                if callable(restore):
                    restore()

    def reset_panel_arrangement(self):
        parent = self._parent
        if getattr(parent, "_main_workspace_open", False):
            reset = getattr(parent, "reset_workspace_edits", None)
            if callable(reset):
                reset()
                return
        self._save_workspace(reset_layout=True)

    def refresh_floating_panel_list(self):
        for key, page in list(self._workspace_pages.items()):
            if key[1] != "layout":
                continue
            if sip.isdeleted(page):
                if self._workspace_pages.get(key) is page:
                    self._workspace_pages.pop(key, None)
                continue
            page.refresh(self._workspace_config())

    def dock_all_floating_panels(self):
        parent = self._parent
        dock_all = getattr(parent, "dock_all_floating_panels", None)
        if callable(dock_all):
            dock_all()
        else:
            editors = getattr(parent, "_float_editors", None)
            if editors:
                finish = getattr(parent, "finish_workspace", None)
                if callable(finish):
                    for window in tuple(editors):
                        if getattr(window, "panel_ids", ()):
                            finish(window)
            dock = getattr(parent, "dock_panel", None)
            if callable(dock):
                for pid in list(store.load_floating_from(parent.cfg)):
                    dock(pid)
            if getattr(parent, "_workspace_active", False) or hasattr(parent, "_workspace_changed"):
                changed = getattr(parent, "_workspace_changed", None)
                if callable(changed):
                    changed()
        self.notify_module_changed()

    def on_no_focus_clicked(self, checked):
        self.save_settings()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_floating_hotkeys_ui()
        self._refresh_grayscale_region_ui()
        self._refresh_grayscale_status_ui()
        # Settings are open.  The main window deliberately keeps its no-focus
        # extension styles while this sidebar is up (the sidebar lives in its
        # own top-level SettingsWindow, so the main window never needs to
        # accept focus on its behalf).  Re-apply them anyway so every
        # show/hide path (close button, hamburger, eyedropper theme-pick
        # re-show) leaves the picker window in a consistent state.
        mv = self._parent
        if mv is None:
            return
        try:
            if callable(getattr(mv, "update_window_flags", None)):
                mv.update_window_flags()
                mv.update_no_focus_policies()
        except RuntimeError:
            # The main window was already torn down (app quit / a drag-drop
            # race deleted it) while this hide/show event was delivered.
            # Nothing to sync to.
            pass

    def hideEvent(self, event):
        super().hideEvent(event)
        # Settings are closed: re-apply the no-focus window state if enabled.
        mv = self._parent
        if mv is None:
            return
        try:
            if callable(getattr(mv, "update_window_flags", None)):
                mv.update_window_flags()
                mv.update_no_focus_policies()
        except RuntimeError:
            # See showEvent: teardown ordering can destroy the main window
            # before the settings window closes.
            pass
