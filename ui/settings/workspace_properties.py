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
from core.color_modules import picker_changes, picker_config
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
from ui.window.picker_elements import docked_planes, docked_wheels, switch_state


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
            QPushButton#LayoutAction {{ background: {palette['card']}; color: {palette['card_text']};
                padding: 2px 7px; border: 1px solid {palette['subtle_border']}; }}
            QPushButton#LayoutAction:hover {{ border-color: {palette['accent']}; }}
            QPushButton#LayoutAction:disabled {{ color: {palette['disabled']}; background: {bg}; }}
        """
        if self.styleSheet() != style:
            self.setStyleSheet(style)
        if self.pid == registry.SWATCH_BAR:
            self.bar_preview.apply_theme()
        elif self.pid == registry.COLOR_GROUPS:
            self.color_groups_manager.apply_theme()
            self.color_groups_preview.apply_theme()
        elif registry.is_color_group_panel(self.pid) and hasattr(self, "cg_prop_widget"):
            self.cg_prop_widget.apply_theme()
        elif self.pid.startswith(registry.SLIDER_PREFIX) and hasattr(self, "slider_preview"):
            self.slider_preview.apply_theme()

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
        self._spins = {}
        self._mixer_pairs = {}
        builders = {
            registry.HISTORY: self._history,
            registry.MIXER: self._mixer,
            registry.SHADING_RAMP: self._shading_ramp,
            registry.MIXING_PAD: self._mixing_pad,
            registry.COLOR_GROUPS: self._color_groups,
            registry.SWATCH_BAR: self._swatch_bar,
            "layout": self._layout_properties,
        }
        if self.pid == registry.PICKER or registry.is_wheel_panel(self.pid) or registry.is_lab_panel(self.pid):
            self._picker()
        elif registry.is_color_group_panel(self.pid):
            self._single_color_group(registry.color_group_id(self.pid))
        elif self.pid.startswith(registry.SLIDER_PREFIX):
            self._slider_group()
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
            lambda: self._save(**{key: combo.currentData()}))
        self._combos[key] = combo
        if key in ("labHarmonyMode", "previewBoxPosition"):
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
        check.toggled.connect(lambda on: self._save(**{key: on}))
        self._checks[key] = check
        section.addWidget(self._make_setting_row(i18n.tr(title), i18n.tr(subtitle), check))
        return check

    def _save(self, **changes):
        if not changes:
            return
        if registry.is_wheel_panel(self.pid) or registry.is_lab_panel(self.pid):
            changes = picker_changes(self.sidebar._workspace_config(), self.pid, **changes)
        self.sidebar._save_workspace(**changes)

    def _picker(self):
        basic = self._card("当前模块")
        self.cb_lab_switch = self._check(basic, "显示色轮 / LAB 切换键", "", "showLabToggleButton")
        self.cb_picker_tabs = self._check(basic, "显示模块标签栏", "", "showModuleSwitchButton")
        self.combo_pos = self._combo(basic, "前景/背景色位置", "previewBoxPosition",
                                     [("左上角", "top-left"), ("左下角", "bottom-left")])
        if registry.is_lab_panel(self.pid):
            self._lab()
        else:
            self.cb_flip_wheel = self._check(basic, "水平翻转色环", "", "flipColorWheelHorizontally")
            self.ringless_settings = RinglessSettingsWidget()
            self.ringless_settings.changed.connect(self._save_ringless)
            basic.addWidget(self.ringless_settings)

    def _save_ringless(self):
        rc = self.ringless_settings.config()
        values = dict(hideHueRing=rc.enabled, ringlessControlsSide=rc.controls_side,
                      ringlessControlBarPosition=rc.control_bar_position)
        cfg = picker_config(self.sidebar._workspace_config(), self.pid)
        self._save(**{k: v for k, v in values.items() if cfg.get(k) != v})

    def _swatch_bar(self):
        from ui.workspace_swatch_bar import SwatchBarEditor
        self.bar_preview = SwatchBarEditor(self.sidebar)
        self._card("外观").addWidget(self.bar_preview)

    def _slider_group(self):
        from ui.workspace_sliders import SliderChannelsEditor
        card = self._card("色彩滑块")
        self.slider_preview = SliderChannelsEditor(self.sidebar, self.pid, self)
        card.addWidget(self.slider_preview)
        if self.pid == registry.slider_panel_id("OKLCh"):
            self.cb_oklch_chroma_clip = self._check(
                card,
                "裁剪色度条超色域区",
                "开启时铺满当前可用色域；关闭时显示完整绝对范围与不可选灰区",
                "oklchChromaClipGamut",
            )
        self._step(card, "滑块滚轮步长", "scroll", "scroll_step",
                   "sliderScrollStep", 1, 10)

    def _lock_space(self):
        from ui.sv_lock import sun_lock_hint
        from ui.workspace_elements import LOCK_SPACES
        card = self._card("取色辅助")
        self.combo_sv_lock_space = self._combo(card, "太阳锁模式", "svLockSpace", LOCK_SPACES)
        for i, (_, space) in enumerate(LOCK_SPACES):
            self.combo_sv_lock_space.setItemData(i, sun_lock_hint(space), Qt.ItemDataRole.ToolTipRole)
        hint = QLabel(i18n.tr(_WORKSPACE_TOOLTIPS["combo_sv_lock_space"]))
        hint.setObjectName("RowSubtitle")
        card.addWidget(hint)
        self.cb_oklch_fixed_chroma = self._check(
            card,
            "OKLCh 色图按实际色度显示 X 轴",
            "开启后所有色相共用统一色度比例（有环与无环均生效）；关闭时按当前色相自动撑满",
            "oklchFixedChromaScale",
        )

    def _lab(self):
        lab = self._card("LAB 视图与调和")
        self.combo_lab_shape = self._combo(lab, "LAB 视图形状", "labViewShape",
                                          [("方形", "square"), ("圆形", "disc")])
        self.combo_lab_harmony = self._combo(lab, "LAB 调和模式", "labHarmonyMode",
                                            [(v, k) for k, v in HARMONY_MODE_NAMES.items()])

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

    def _single_color_group(self, gid: str):
        from ui.workspace_color_groups import ColorGroupPropertiesWidget

        card = self._card("颜色组")
        self.cg_prop_widget = ColorGroupPropertiesWidget(self.sidebar, gid, self)
        self.cg_prop_widget.deleted.connect(self._on_single_color_group_deleted)
        card.addWidget(self.cg_prop_widget)

    def _on_single_color_group_deleted(self):
        parent = self.window()
        if hasattr(parent, "detail") and hasattr(parent, "select"):
            parent.detail.hide()
            parent.select(0)

    def _color_groups(self):
        from core.color_groups import MAX_COLS, MAX_ROWS, MIN_COLS, MIN_ROWS
        from ui.workspace_color_groups import ColorGroupsLayoutPreview, ColorGroupsManagerWidget

        manage = self._card("颜色组管理")
        self.color_groups_manager = ColorGroupsManagerWidget(self.sidebar, self)
        manage.addWidget(self.color_groups_manager)

        groups = self._card("显示与排列")
        self.color_groups_preview = ColorGroupsLayoutPreview(
            self.sidebar, self.color_groups_manager.store, self
        )
        groups.addWidget(self.color_groups_preview)
        self.combo_color_groups_cols = self._combo(
            groups, "每行列数", "colorGroupsCols", [(str(n), n) for n in range(MIN_COLS, MAX_COLS + 1)])
        spin_rows = NonScrollSpinBox()
        spin_rows.setRange(MIN_ROWS, MAX_ROWS)
        spin_rows.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        spin_rows.valueChanged.connect(lambda v: self._save(colorGroupsRows=int(v)))
        self._spins["colorGroupsRows"] = spin_rows
        self.spin_color_groups_rows = spin_rows
        groups.addWidget(self._make_setting_row(i18n.tr("可见行数"), "", spin_rows))
        self.cb_color_groups_allow_duplicates = self._check(
            groups, "允许重复颜色", "关闭时重复添加会自动高亮已有色块；组内固定高度滚动避免面板跳动",
            "colorGroupsAllowDuplicates")

    def _mixer_pair(self, section, title, key, low, high):
        row = QHBoxLayout()
        label = QLabel(i18n.tr(title))
        row.addWidget(label, 1)
        slider = NonScrollSlider(Qt.Orientation.Horizontal)
        # The native Windows height hint can be smaller than the styled handle.
        slider.setMinimumHeight(18)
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
            [
                ("sRGB", "srgb"),
                ("OKLab", "oklab"),
                ("LAB", "lab"),
                ("OKLCh", "oklch"),
                ("颜料混色 (Pigment)", "pigment"),
            ])
        self.cb_mixer_stepped = self._check(
            mix, "阶梯分段", "关闭时为连续平滑渐变；开启后按下方阶梯数等距分段", "mixerStepped")
        self.slider_mixer_steps, self.spin_mixer_steps = self._mixer_pair(
            mix, "渐变阶梯数", "mixerSteps", 2, 32)

    def _shading_ramp(self):
        ramp = self._card("明暗色阶")
        self.combo_shading_preset = self._combo(
            ramp, "色相偏移预设", "shadingRampPreset",
            [
                ("暖光冷影", "warm_light"),
                ("冷光暖影", "cool_light"),
                ("纯明暗（无色相偏移）", "neutral"),
                ("自定义角度", "custom"),
            ])
        self.combo_shading_steps = self._combo(
            ramp, "色阶数量", "shadingRampSteps",
            [("5", 5), ("7", 7), ("9", 9)])
        self.spin_shading_hue_shift = NonScrollSpinBox()
        self.spin_shading_hue_shift.setRange(-90, 90)
        self.spin_shading_hue_shift.valueChanged.connect(
            lambda v: self._save(shadingRampHueShift=int(v)))
        self._spins["shadingRampHueShift"] = self.spin_shading_hue_shift
        ramp.addWidget(self._make_setting_row(
            i18n.tr("色相偏移角度"), "", self.spin_shading_hue_shift))

    def _mixing_pad(self):
        pad = self._card("调色盘")
        self.combo_pad_space = self._combo(
            pad, "混色色彩空间", "mixingPadColorSpace",
            [
                ("颜料混色 (Pigment)", "pigment"),
                ("OKLab", "oklab"),
                ("sRGB", "srgb"),
            ])
        self.cb_pad_stepped = self._check(
            pad, "阶梯网格模式", "关闭时为连续平滑混色；开启后按网格阶梯分段", "mixingPadStepped")
        self.combo_pad_grid = self._combo(
            pad, "网格阶梯数", "mixingPadGridSize",
            [("3×3", 3), ("5×5", 5), ("7×7", 7), ("9×9", 9)])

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

        self._lock_space()
        cl_float = self._card("浮窗与停靠面板")
        self.cb_hide_wheel_affects_floating = self._check(
            cl_float, "随主取色器一起隐藏", "关闭主窗口的色轮或 LAB 时，同时隐藏对应的浮窗和停靠面板。重新开启后恢复原位。",
            "hideWheelAffectsFloating")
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
        cfg = picker_config(cfg, self.pid)
        if self.pid == registry.SWATCH_BAR:
            self.bar_preview.refresh(cfg)
        elif self.pid == registry.COLOR_GROUPS:
            self.color_groups_preview.set_grid(
                cfg.get("colorGroupsCols", 8), cfg.get("colorGroupsRows", 4)
            )
            self.color_groups_preview.apply_theme()
            self.color_groups_manager.apply_theme()
        elif registry.is_color_group_panel(self.pid) and hasattr(self, "cg_prop_widget"):
            self.cg_prop_widget.refresh()
        elif self.pid.startswith(registry.SLIDER_PREFIX) and hasattr(self, "slider_preview"):
            self.slider_preview.refresh(cfg)
        for key, combo in self._combos.items():
            with QSignalBlocker(combo):
                combo.setCurrentIndex(max(0, combo.findData(cfg.get(key))))
        for key, check in self._checks.items():
            with QSignalBlocker(check):
                default = True if key == "oklchChromaClipGamut" else False
                check.setChecked(bool(cfg.get(key, default)))
        for key, spin in self._spins.items():
            with QSignalBlocker(spin):
                spin.setValue(max(spin.minimum(), min(spin.maximum(), int(cfg.get(key, spin.value())))))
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
        if "showLabToggleButton" in self._checks:
            owner = self.sidebar._parent
            lab = registry.is_lab_panel(self.pid)
            visible, enabled = switch_state(owner, cfg, self.pid)
            separate = (self.pid in docked_planes(owner) if lab else
                        any(page.panel_id == self.pid for page in docked_wheels(owner)))
            self.cb_lab_switch.parentWidget().setVisible(not separate and visible)
            self.cb_lab_switch.setEnabled(enabled)
            self.cb_picker_tabs.parentWidget().setVisible(not separate)
            if not lab:
                self.ringless_settings.setVisible(not separate)
                self.ringless_settings.set_config(RinglessConfig.from_values(
                    cfg.get("hideHueRing"), cfg.get("ringlessControlsSide"),
                    cfg.get("ringlessControlBarPosition")))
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
