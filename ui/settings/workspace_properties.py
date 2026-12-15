"""Per-panel property page for the workspace editor."""

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from ui.lab_harmony import HARMONY_MODE_NAMES
from ui.panels import registry, store
from ui.ringless_mode import RinglessConfig
from ui.ringless_settings import RinglessSettingsWidget
from ui.settings.settings_helpers import (
    NonScrollComboBox,
    NonScrollSlider,
    NonScrollSpinBox,
    SettingsHelpersMixin,
    _step_value_label,
)
from ui.settings.tooltips import _WORKSPACE_TOOLTIPS, apply_settings_tooltips
from ui.window.module_defs import (
    _LAB_VIZ_NAMES,
    _LAB_VIZ_ORDER,
    normalize_lab_visualizer_tabs,
    normalize_wheel_module_tabs,
)


class WorkspaceProperties(SettingsHelpersMixin, QScrollArea):
    """An editor-owned page. Only the controls for the requested panel exist."""

    def __init__(self, sidebar, pid: str, parent: QWidget):
        super().__init__(parent)
        self.sidebar = sidebar
        self.pid = pid
        self.setObjectName("WorkspaceProperties")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.rebuild()

    def apply_theme(self):
        # The editor is not a descendant of the preferences window, so it
        # needs both the control stylesheet and its own matching surface.
        from ui.workspace_theme import section_header_qss, workspace_theme
        palette = workspace_theme(self.sidebar._parent or self.sidebar)
        colors = self.sidebar.theme_colors()
        # The property page lives in the workspace body, not in the title strip.
        bg = palette['bg']
        colors.update(bg=bg, text=palette['text'], accent=palette['accent'],
                      bar_bg=bg, bar_text=palette['text'], bar_muted=palette['muted'])
        style = self.sidebar._settings_stylesheet(colors) + f"""
            QScrollArea#WorkspaceProperties {{ background: {bg}; }}
            QWidget#WorkspaceContent {{ background: {bg}; }}
            QFrame#SettingsCard {{ background: {bg}; border: none; border-radius: 0; }}
            {section_header_qss(palette)}
            QLabel, QLabel#RowTitle, QComboBox, QSpinBox, QPushButton {{ font-size: 11px; }}
            QLabel#RowSubtitle {{ font-size: 10px; }}
            QComboBox, QPushButton, QSpinBox {{ min-height: 18px; padding: 0 4px; border-radius: 1px; }}
            QPushButton#StepButton {{ min-width: 20px; max-width: 20px; min-height: 18px;
                max-height: 18px; font-size: 12px; border-radius: 1px; padding: 0; }}
            QLabel#StepValueLabel {{ min-height: 18px; min-width: 32px; font-size: 11px; border-radius: 1px; }}
            QPushButton#WheelTabChoice {{ padding: 0 1px; min-width: 0px; }}
            QPushButton#WheelTabChoice:checked {{ border: 1px solid {colors['accent']};
                background: {palette['selected']}; color: {palette['selected_text']}; font-weight: bold; }}
            QPushButton#WheelTabChoice:disabled {{ color: {palette['disabled']};
                background: {bg}; border: 1px dashed {palette['subtle_border']}; }}
            QPushButton#LayoutAction {{ background: {palette['card']}; color: {palette['card_text']};
                padding: 2px 7px; border: 1px solid {palette['subtle_border']}; }}
            QPushButton#LayoutAction:hover {{ border-color: {palette['accent']}; }}
            QPushButton#LayoutAction:disabled {{ color: {palette['disabled']}; background: {bg}; }}
        """
        if self.styleSheet() != style:
            self.setStyleSheet(style)

    def rebuild(self):
        """Replace the translated content, preserving the editor's page handle."""
        self._language = i18n.get_language()
        body = QWidget()
        body.setObjectName("WorkspaceContent")
        self._body = QVBoxLayout(body)
        self._body.setContentsMargins(0, 0, 0, 3)
        self._body.setSpacing(5)
        self._combos = {}
        self._checks = {}
        self._steps = {}
        self._mixer_pairs = {}
        builders = {
            registry.PICKER: self._wheel,
            registry.LAB_FLOAT_ID: self._lab,
            registry.HISTORY: self._history,
            registry.MIXER: self._mixer,
            registry.SWATCH_BAR: self._lock_space,
            "layout": self._layout_properties,
        }
        if self.pid.startswith(registry.SLIDER_PREFIX):
            self._step(self._card("色彩滑块"), "滑块滚轮步长", "scroll", "scroll_step",
                       "sliderScrollStep", 1, 10)
        elif self.pid in builders:
            builders[self.pid]()
        self._body.addStretch(1)
        for label in body.findChildren(QLabel):
            if label.objectName() != "StepValueLabel":
                label.setWordWrap(True)
        self.setWidget(body)
        apply_settings_tooltips(self, _WORKSPACE_TOOLTIPS)

    def _card(self, title):
        card, section = self._begin_card(self._body, i18n.tr(title))
        section.setContentsMargins(0, 0, 0, 0)
        section.setSpacing(0)
        content = QVBoxLayout()
        content.setContentsMargins(6, 5, 6, 4)
        content.setSpacing(5)
        section.addLayout(content)
        self._body.addWidget(card)
        return content

    def _combo(self, section, title, key, items):
        combo = NonScrollComboBox()
        for text, data in items:
            combo.addItem(i18n.tr(text), data)
        combo.currentIndexChanged.connect(
            lambda: self.sidebar._save_workspace(**{key: combo.currentData()}))
        self._combos[key] = combo
        if key in ("visualizerMode", "labHarmonyMode", "previewBoxPosition"):
            # Long translated option names should not push the label outside
            # the editor at large font sizes. Let the popup use the full list.
            combo.setSizeAdjustPolicy(combo.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            section.addWidget(QLabel(i18n.tr(title)))
            section.addWidget(combo)
        else:
            section.addWidget(self._make_setting_row(i18n.tr(title), "", combo))
        return combo

    def _check(self, section, title, subtitle, key):
        check = QCheckBox()
        check.toggled.connect(lambda on: self.sidebar._save_workspace(**{key: on}))
        self._checks[key] = check
        section.addWidget(self._make_setting_row(i18n.tr(title), i18n.tr(subtitle), check))
        return check

    def _wheel(self):
        basic = self._card("基础与布局")
        self.combo_module = self._combo(basic, "色环模块", "colorSpaceModule",
                                        [(k.upper(), k) for k in registry.WHEEL_MODULES])
        self.combo_pos = self._combo(basic, "前景/背景色位置", "previewBoxPosition",
                                    [("左上角", "top-left"), ("左下角", "bottom-left")])
        self.cb_flip_wheel = self._check(basic, "水平翻转色环", "水平镜像色环（颜色排列左右翻转）",
                                         "flipColorWheelHorizontally")
        self.ringless_settings = RinglessSettingsWidget()
        self.ringless_settings.changed.connect(self._save_ringless)
        basic.addWidget(self.ringless_settings)

        tabs = self._card("标签栏显示的模块")
        hint = QLabel(i18n.tr("点击选择顶部标签栏中的模块，至少保留一个。"))
        hint.setObjectName("RowSubtitle")
        tabs.addWidget(hint)
        grid = QHBoxLayout()
        grid.setSpacing(4)
        self.wheel_tab_checks = {}
        for key in registry.WHEEL_MODULES:
            cb = QPushButton(key.upper())
            cb.setObjectName("WheelTabChoice")
            cb.setCheckable(True)
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            cb.toggled.connect(self._save_tabs)
            grid.addWidget(cb, 1)
            self.wheel_tab_checks[key] = cb
        tabs.addLayout(grid)
        self._lock_space()
        self._floating_scope()

    def _save_ringless(self):
        rc = self.ringless_settings.config()
        values = dict(hideHueRing=rc.enabled, ringlessControlsSide=rc.controls_side,
                      ringlessControlBarPosition=rc.control_bar_position)
        cfg = self.sidebar._workspace_config()
        self.sidebar._save_workspace(**{k: v for k, v in values.items() if cfg.get(k) != v})

    def _save_tabs(self):
        wheel = self.pid == registry.PICKER
        buttons = self.wheel_tab_checks if wheel else self.lab_tab_checks
        enabled = [k for k, cb in buttons.items() if cb.isChecked() and cb.isEnabled()]
        if not enabled:
            check = self.sender()
            with QSignalBlocker(check):
                check.setChecked(True)
            return
        # Preserve borrowed pages' return slots, but never count one as the
        # final usable page or switch the picker to it.
        field = "wheelModuleTabs" if wheel else "labVisualizerTabs"
        self.sidebar._save_workspace(**{field: enabled + self._return_tabs})

    def _sync_tabs(self, buttons, combo, panel_id, enabled):
        state = getattr(self.sidebar._parent, "library_state", None)
        blocked = state().layout.unavailable_tabs if callable(state) else ()
        self._return_tabs = []
        for key, button in buttons.items():
            available = panel_id(key) not in blocked
            if not available and key in enabled:
                self._return_tabs.append(key)
            tip = "" if available else i18n.tr("已单独放置，移回主取色区后可选。")
            with QSignalBlocker(button):
                button.setEnabled(available)
                button.setChecked(available and key in enabled)
                button.setToolTip(tip)
            item = combo.model().item(combo.findData(key))
            item.setEnabled(available)
            item.setToolTip(tip)
        combo.setEnabled(any(b.isEnabled() for b in buttons.values()))

    def _floating_scope(self):
        self.cb_hide_wheel_affects_floating = self._check(
            self._card("独立窗口"), "隐藏时同步作用于浮出/停靠面板",
            "关闭色轮或 LAB 时一并隐藏已浮出或停靠的对应面板（保留窗口位置与快捷键，重开后原位恢复）",
            "hideWheelAffectsFloating")

    def _lock_space(self):
        self.combo_sv_lock_space = self._combo(
            self._card("取色辅助"), "锁定色彩空间", "svLockSpace",
            [("OKLCh", "oklch"), ("CIE LCh", "lch"), ("HSV", "hsv"),
             ("VHSV", "vhsv"), ("HSL", "hls")])

    def _lab(self):
        lab = self._card("LAB 视图与调和")
        self.combo_viz_mode = self._combo(lab, "LAB 视图模式", "visualizerMode",
                                         [("LAB 色彩空间", "lab"), ("OKLab 色彩空间", "oklab")])
        self.combo_lab_shape = self._combo(lab, "LAB 视图形状", "labViewShape",
                                          [("方形", "square"), ("圆形", "disc")])
        self.combo_lab_harmony = self._combo(lab, "LAB 调和模式", "labHarmonyMode",
                                            [(v, k) for k, v in HARMONY_MODE_NAMES.items()])
        tabs = self._card("标签栏显示的模块")
        hint = QLabel(i18n.tr("点击选择顶部标签栏中的 LAB 模块，至少保留一个。"))
        hint.setObjectName("RowSubtitle")
        tabs.addWidget(hint)
        grid = QHBoxLayout()
        grid.setSpacing(4)
        self.lab_tab_checks = {}
        for key in _LAB_VIZ_ORDER:
            cb = QPushButton(_LAB_VIZ_NAMES[key])
            cb.setObjectName("WheelTabChoice")
            cb.setCheckable(True)
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            cb.toggled.connect(self._save_tabs)
            grid.addWidget(cb, 1)
            self.lab_tab_checks[key] = cb
        tabs.addLayout(grid)
        self._floating_scope()

    def _history(self):
        from ui.color_history import MAX_COLS, MAX_ROWS

        history = self._card("颜色历史")
        self.cb_history_record_on_stroke = self._check(
            history, "画下一笔后记录", "像 SAI2 一样，选色后直到在画布落笔绘制才加入历史记录",
            "historyRecordOnStroke")
        self.combo_history_cols = self._combo(
            history, "历史列数", "historyColumns", [(str(n), n) for n in range(3, MAX_COLS + 1)])
        self.combo_history_rows = self._combo(
            history, "历史行数", "historyRows", [(str(n), n) for n in range(1, MAX_ROWS + 1)])

    def _mixer_pair(self, section, title, key, low, high):
        row = QHBoxLayout()
        label = QLabel(i18n.tr(title))
        row.addWidget(label, 1)
        slider = NonScrollSlider(Qt.Orientation.Horizontal)
        spin = NonScrollSpinBox()
        spin.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        for control in (slider, spin):
            control.setRange(low, high)
            control.valueChanged.connect(lambda v: self.sidebar._save_workspace(**{key: v}))
        row.addWidget(slider, 1)
        row.addWidget(spin)
        section.addLayout(row)
        self._mixer_pairs[key] = (slider, spin)
        return slider, spin

    def _mixer(self):
        mix = self._card("中间色")
        self.slider_mixer_rows, self.spin_mixer_rows = self._mixer_pair(
            mix, "中间色行数", "mixerRows", 1, 20)
        self.slider_mixer_height, self.spin_mixer_height = self._mixer_pair(
            mix, "混色条粗细", "mixerRowHeight", 12, 28)
        self.slider_mixer_spacing, self.spin_mixer_spacing = self._mixer_pair(
            mix, "混色条间距", "mixerRowSpacing", 0, 16)
        self.combo_mixer_space = self._combo(
            mix, "混色色彩空间", "mixerColorSpace",
            [("sRGB", "srgb"), ("OKLab", "oklab"), ("LAB", "lab"), ("OKLCh", "oklch")])
        self.cb_mixer_stepped = self._check(
            mix, "阶梯分段", "关闭时为连续平滑渐变；开启后按下方阶梯数等距分段", "mixerStepped")
        self.slider_mixer_steps, self.spin_mixer_steps = self._mixer_pair(
            mix, "渐变阶梯数", "mixerSteps", 2, 32)

    def _step(self, section, title, name, value_name, key, low, high):
        row = QHBoxLayout()
        row.setSpacing(4)
        caption = QLabel(i18n.tr(title))
        row.addWidget(caption, 1)
        dec = self._make_step_button("-", width=22, height=20)
        inc = self._make_step_button("+", width=22, height=20)
        value = _step_value_label()
        dec.clicked.connect(lambda: self.sidebar._save_workspace(**{key: max(low, int(value.text()) - 1)}))
        inc.clicked.connect(lambda: self.sidebar._save_workspace(**{key: min(high, int(value.text()) + 1)}))
        for widget in (dec, value, inc):
            row.addWidget(widget)
        if key != "sliderScrollStep":
            unit = QLabel("px")
            unit.setObjectName("RowSubtitle")
            row.addWidget(unit)
        section.addLayout(row)
        setattr(self, f"btn_{name}_dec", dec)
        setattr(self, f"btn_{name}_inc", inc)
        setattr(self, f"lbl_{value_name}", value)
        self._steps[key] = (value, low, high)

    def _layout_properties(self):
        self.cb_sliders_tabs = self._check(
            self._card("排布模式"), "用标签切换滑块组",
            "每次只显示一组滑块，节省垂直空间。", "slidersTabs")
        self.cb_sliders_tabs.setToolTip(i18n.tr("将多个色彩空间的滑块组转为 Tab 标签页叠放显示，节省垂直空间"))
        gaps = self._card("间距")
        self._step(gaps, "同组滑块间距", "same", "same_space", "sliderSameSpace", 2, 20)
        self._step(gaps, "面板间距", "diff", "diff_space", "sliderDiffSpace", 2, 30)
        self._step(gaps, "上下边距", "top_gap", "top_gap", "panelTopGap", 0, 30)

        cl_float = self._card("独立窗口")
        row = QHBoxLayout()
        cl_float.addLayout(row)
        self.lbl_floating_panels = QLabel(i18n.tr("浮出的面板：无"))
        row.addWidget(self.lbl_floating_panels, 1)
        self.btn_dock_all_panels = QPushButton(i18n.tr("全部收回"))
        self.btn_dock_all_panels.setObjectName("LayoutAction")
        self.btn_dock_all_panels.setToolTip(
            i18n.tr("把所有浮出的面板收回主窗口 —— 拖到屏幕外找不着时用这个"))
        self.btn_dock_all_panels.clicked.connect(self.sidebar.dock_all_floating_panels)
        row.addWidget(self.btn_dock_all_panels)

        cl_edit = self._card("本次编辑")
        self.btn_reset_panel_layout = QPushButton(i18n.tr("复位到编辑前"))
        self.btn_reset_panel_layout.setObjectName("LayoutAction")
        self.btn_reset_panel_layout.setToolTip(
            i18n.tr("恢复到进入编辑工作区之前的布局与设置（保留编辑模式，可撤销）"))
        self.btn_reset_panel_layout.clicked.connect(self.sidebar.reset_panel_arrangement)
        cl_edit.addWidget(self.btn_reset_panel_layout)

    def refresh(self, cfg):
        """Apply the model silently, including settings shared by multiple panels."""
        if self._language != i18n.get_language():
            self.rebuild()
        for key, combo in self._combos.items():
            with QSignalBlocker(combo):
                combo.setCurrentIndex(max(0, combo.findData(cfg.get(key))))
        for key, check in self._checks.items():
            with QSignalBlocker(check):
                check.setChecked(bool(cfg.get(key)))
        for key, (label, low, high) in self._steps.items():
            label.setText(str(max(low, min(high, cfg[key]))))
        for key, pair in self._mixer_pairs.items():
            value = cfg[key]
            if key == "mixerSteps" and value <= 1:
                value = 5
            for control in pair:
                with QSignalBlocker(control):
                    control.setValue(value)
                if key == "mixerSteps":
                    control.setEnabled(self.cb_mixer_stepped.isChecked())
        if self.pid == registry.PICKER:
            self.ringless_settings.set_config(RinglessConfig.from_values(
                cfg.get("hideHueRing"), cfg.get("ringlessControlsSide"),
                cfg.get("ringlessControlBarPosition")))
            enabled = normalize_wheel_module_tabs(
                cfg.get("wheelModuleTabs"), cfg.get("wheelModuleOrder"), cfg.get("colorSpaceModule"))
            self._sync_tabs(self.wheel_tab_checks, self.combo_module, registry.wheel_panel_id, enabled)
        elif self.pid == registry.LAB_FLOAT_ID:
            enabled = normalize_lab_visualizer_tabs(
                cfg.get("labVisualizerTabs"), cfg.get("labVisualizerOrder"),
                cfg.get("visualizerMode"))
            self._sync_tabs(self.lab_tab_checks, self.combo_viz_mode, registry.lab_panel_id, enabled)
        elif self.pid == "layout":
            floating = store.load_floating_from(cfg)
            english = i18n.get_language() == i18n.LANG_EN
            names = [registry.module_title(pid, english=english, qualified=True) for pid in floating]
            self.lbl_floating_panels.setText(i18n.tr("浮出的面板：无") if not names
                                             else i18n.tr("浮出的面板：") + (", " if english else "、").join(names))
            self.btn_dock_all_panels.setEnabled(bool(names))
            parent = self.sidebar._parent
            can_reset = getattr(parent, "can_reset_workspace_edits", None)
            if getattr(parent, "_main_workspace_open", False) and callable(can_reset):
                self.btn_reset_panel_layout.setEnabled(bool(can_reset()))
            else:
                self.btn_reset_panel_layout.setEnabled(True)
