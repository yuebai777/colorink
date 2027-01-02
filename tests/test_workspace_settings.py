"""Workspace property pages live in the editor, never the preferences stack."""

# ruff: noqa: F811  -- parameters request shared pytest fixtures by name.
import pytest
from PyQt6 import sip
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStyle,
    QStyleFactory,
    QStyleOptionFrame,
    QStyleOptionSlider,
    QStyleOptionSpinBox,
    QWidget,
)

from core import config, i18n
from ui.panels import registry, store, tree
from ui.workspace_float_pages import FloatLayoutPage

from .test_settings_window import qapp, sidebar, stub_main_window  # noqa: F401


@pytest.fixture
def host(qapp):
    return QWidget()


def test_global_saves_preserve_live_workspace_even_before_refresh(sidebar):
    live = config.load_hotkey_config()
    live.update(showSlidersMixer=False, showSlidersHSV=False, panelDrag=True,
                slidersTabs=True, showColorWheel=False, showLabCheckerboard=False,
                showColorCompare=False, showPickerSwatches=False, hideHueRing=True,
                wheelModuleTabs=['rgb'], colorSpaceModule='rgb', labViewShape='disc',
                sliderSameSpace=12, mixerRows=9, historyColumns=14,
                floatingWheelPageOptions={'rgb': {'buttons': False}},
                historyColors=[[1, 2, 3]], workspaceExtra={'order': ['rgb']})
    store.save_into(live, tree.Leaf(registry.HISTORY), 'stack')
    config.save_hotkey_config(live)
    sidebar.cb_hide_on_menu.click()
    sidebar.cb_popup_block_click.click()
    saved = config.load_hotkey_config()
    assert saved == dict(live, hideOnPopupMenu=True, popupBlockOutsideClick=True)


def test_workspace_is_not_built_in_preferences(sidebar):
    assert set(sidebar._page_layouts) == {'快捷键', '界面', '窗口', '屏幕取色', '灰度滤镜', '同步', '系统'}
    assert not hasattr(sidebar, 'slider_rows')
    assert not sidebar._workspace_pages


@pytest.mark.parametrize('pid,control', [
    (registry.PICKER, 'combo_pos'), (registry.LAB_FLOAT_ID, 'combo_lab_shape'),
    (registry.MIXER, 'spin_mixer_steps'), (registry.HISTORY, 'combo_history_cols'),
    (registry.SWATCH_BAR, 'bar_preview'), ('layout', 'btn_reset_panel_layout'),
    *[(registry.slider_panel_id(group), 'btn_scroll_inc') for group in registry.SLIDER_GROUPS],
])
def test_embedded_pages_fit_and_have_no_visibility_switches(sidebar, host, qapp, pid, control):
    page = sidebar.workspace_properties(pid, host)
    assert page.parentWidget() is host and not sidebar.isAncestorOf(page)
    assert isinstance(page, QScrollArea) and page.widgetResizable()
    assert page.isAncestorOf(getattr(page, control))
    assert page.styleSheet() and page.findChildren(QFrame, 'SettingsCard')
    page.resize(350, 100)
    host.show()
    qapp.processEvents()
    assert page.widget().width() <= page.viewport().width()
    assert page.horizontalScrollBar().maximum() == 0
    if pid == registry.PICKER:
        assert page.verticalScrollBar().maximum() > 0
    allowed = {getattr(page, name, None) for name in (
        'cb_history_record_on_stroke', 'cb_mixer_stepped', 'cb_sliders_tabs',
        'cb_flip_wheel', 'cb_hide_wheel_affects_floating', 'cb_lab_switch', 'cb_picker_tabs',
        'cb_oklch_fixed_chroma', 'cb_oklch_chroma_clip')}
    if pid == registry.PICKER:
        assert not page.findChildren(QPushButton, 'WheelTabChoice')
        allowed.add(page.ringless_settings.enabled_checkbox)
    assert set(page.findChildren(QCheckBox)) <= allowed


def test_wheel_appearance_is_local_and_lock_space_is_shared_with_bar(sidebar, host):
    wheel = sidebar.workspace_properties('wheel.hsv', host)
    rgb = sidebar.workspace_properties('wheel.rgb', host)
    layout = sidebar.workspace_properties('layout', host)
    bar = sidebar.workspace_properties(registry.SWATCH_BAR, host)
    wheel.ringless_settings.enabled_checkbox.click()
    wheel.ringless_settings.side_combo.setCurrentIndex(0)
    wheel.ringless_settings.control_bar_position_combo.setCurrentIndex(1)
    layout.cb_hide_wheel_affects_floating.click()
    bar.bar_preview.spaces['lch'].click()
    assert layout.combo_sv_lock_space.currentData() == 'lch'
    cfg = config.load_hotkey_config()
    assert not cfg['hideHueRing'] and cfg['hideWheelAffectsFloating']
    assert cfg['pickerOptions']['wheel.hsv'] == {
        'hideHueRing': True, 'ringlessControlsSide': 'left', 'ringlessControlBarPosition': 'bottom'}
    assert not rgb.ringless_settings.enabled_checkbox.isChecked()


def test_local_save_is_a_patch_and_refresh_is_silent(sidebar, host, monkeypatch):
    mixer = sidebar.workspace_properties(registry.MIXER, host)
    history = sidebar.workspace_properties(registry.HISTORY, host)
    live = config.load_hotkey_config()
    live.update(mixerRows=17, showColorValueReadout=False, historyRows=8,
                popupBlockOutsideClick=True, showSlidersMixer=False)
    config.save_hotkey_config(live)
    seen = []
    sidebar.settingChanged.connect(lambda: seen.append(1))
    mixer.slider_mixer_height.setValue(23)
    assert mixer.spin_mixer_height.value() == 23 and seen == [1]
    assert config.load_hotkey_config() == dict(live, mixerRowHeight=23)
    mixer.cb_mixer_stepped.click()
    assert mixer.slider_mixer_steps.isEnabled()
    mixer.spin_mixer_steps.setValue(19)
    history.cb_history_record_on_stroke.click()
    history.combo_history_cols.setCurrentText('16')
    live = config.load_hotkey_config()
    assert live['mixerSteps'] == 19 and live['historyColumns'] == 16 and live['historyRecordOnStroke']
    live.update(historyRows=4, mixerRows=11)
    config.save_hotkey_config(live)
    monkeypatch.setattr(config, 'save_hotkey_config', lambda cfg: pytest.fail('refresh wrote config'))
    sidebar.reload_external_settings()
    assert history.combo_history_rows.currentText() == '4'
    assert mixer.slider_mixer_rows.value() == 11 and len(seen) == 5


def test_layout_actions_and_shared_slider_step(sidebar, host):
    layout = sidebar.workspace_properties('layout', host)
    hsv = sidebar.workspace_properties('sliders.hsv', host)
    rgb = sidebar.workspace_properties('sliders.rgb', host)
    hsv.btn_scroll_inc.click()
    assert rgb.lbl_scroll_step.text() == '2'
    layout.btn_top_gap_inc.click()
    layout.cb_sliders_tabs.click()
    live = config.load_hotkey_config()
    assert live['panelTopGap'] == 7 and live['slidersTabs']
    store.save_into(live, tree.Leaf(registry.MIXER), 'tabs')
    store.save_floating_into(live, {registry.HISTORY: store.FloatingState((0, 0, 200, 80))})
    config.save_hotkey_config(live)
    sidebar.reload_external_settings()
    assert layout.btn_dock_all_panels.isEnabled()
    layout.btn_reset_panel_layout.click()
    store.clear(live)
    assert config.load_hotkey_config() == live
    sidebar._parent.cfg = live
    docked = []
    sidebar._parent.dock_panel = docked.append
    layout.btn_dock_all_panels.click()
    assert docked == [registry.HISTORY]


def test_retranslate_rethemes_and_handles_editor_recreation(sidebar, host):
    page = sidebar.workspace_properties(registry.PICKER, host)
    tip, css = page.combo_pos.toolTip(), page.styleSheet()
    try:
        i18n.set_language(i18n.LANG_EN)
        sidebar._parent.cfg['ui-theme'] = 'white'
        sidebar.retranslate()
        assert page.combo_pos.toolTip() != tip and page.styleSheet() != css
        assert page is sidebar.workspace_properties(registry.PICKER, host)
        sip.delete(host)
        sidebar.refresh_ui()
        new_host = QWidget()
        assert sidebar.workspace_properties(registry.PICKER, new_host).parentWidget() is new_host
    finally:
        i18n.set_language(i18n.LANG_ZH)


def test_live_edit_uses_current_workspace_without_reloading_global_settings(sidebar, host):
    window = sidebar._parent
    window._workspace_active = True
    window.cfg['historyColors'] = [[42, 17, 80]]  # not yet flushed to disk
    window._is_wheel_enabled = lambda: True
    window._is_lab_enabled = lambda: True
    saved = []
    applied = []
    window._apply_workspace_settings = lambda *args: applied.append(window.cfg['mixerRows'])

    def changed():
        config.save_hotkey_config(window.cfg)
        sidebar.notify_module_changed()
        saved.append(window.cfg['mixerRows'])

    window._workspace_changed = changed
    global_edits = []
    sidebar.settingChanged.connect(lambda: global_edits.append(1))
    page = sidebar.workspace_properties(registry.MIXER, host)
    page.spin_mixer_rows.setValue(12)
    assert saved == applied == [12]
    assert global_edits == []
    assert page.slider_mixer_rows.value() == 12
    assert config.load_hotkey_config()['historyColors'] == [[42, 17, 80]]


@pytest.mark.parametrize('pid', [registry.LAB_FLOAT_ID, registry.PICKER])
def test_english_properties_fit_at_large_font(sidebar, host, qapp, pid):
    config.save_hotkey_config(dict(sidebar.cfg, hideHueRing=True, fontSize=150))
    try:
        i18n.set_language(i18n.LANG_EN)
        sidebar.retranslate()
        page = sidebar.workspace_properties(pid, host)
        page.resize(340, 280)
        host.show()
        qapp.processEvents()
        assert page.horizontalScrollBar().maximum() == 0
    finally:
        i18n.set_language(i18n.LANG_ZH)


def test_layout_list_tracks_native_floats_before_preferences_reload(sidebar, host):
    page = sidebar.workspace_properties('layout', host)
    window = sidebar._parent
    window._workspace_active = True
    store.save_floating_into(window.cfg, {registry.MIXER: store.FloatingState((0, 0, 200, 80))})
    sidebar.refresh_floating_panel_list()
    assert page.btn_dock_all_panels.isEnabled()
    assert registry.panel(registry.MIXER).title in page.lbl_floating_panels.text()


def test_mixer_slider_handles_fit_in_the_row(sidebar, host, qapp):
    style = QStyleFactory.create('windows11')
    if style is None:
        pytest.skip('windows11 unavailable')
    page = sidebar.workspace_properties(registry.MIXER, host)
    style.setParent(page)
    sliders = page.findChildren(QSlider)
    assert sliders
    for slider in sliders:
        slider.setStyle(style)
    page.resize(320, 300)
    host.show()
    qapp.processEvents()
    for slider in sliders:
        option = QStyleOptionSlider()
        slider.initStyleOption(option)
        handle = slider.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderHandle, slider)
        assert slider.rect().contains(handle)


@pytest.mark.parametrize('style_name', ['windows11', 'Fusion'])
@pytest.mark.parametrize('panel', ['mixer', 'float_layout'])
def test_workspace_spin_values_fit_beside_buttons(sidebar, host, qapp, style_name, panel):
    style = QStyleFactory.create(style_name)
    if style is None:
        pytest.skip(f'{style_name} unavailable')
    if panel == 'mixer':
        page = sidebar.workspace_properties(registry.MIXER, host)
    else:
        sidebar._parent.workspace_float_snapshot = lambda: {'spacing': 30, 'tabs': False, 'onTop': True}
        page = FloatLayoutPage(sidebar._parent)
        page.setParent(host)
    style.setParent(page)
    spins = page.findChildren(QSpinBox)
    assert spins
    for spin in spins:
        spin.setStyle(style)
        spin.lineEdit().setStyle(style)
    page.resize(320, 300)
    host.show()
    qapp.processEvents()

    for spin in spins:
        edit = spin.lineEdit()
        frame = QStyleOptionFrame()
        edit.initStyleOption(frame)
        text = edit.style().subElementRect(QStyle.SubElement.SE_LineEditContents, frame, edit)
        text.translate(edit.pos())
        value = str(spin.maximum()) + spin.suffix()
        # QLineEdit keeps a two-pixel margin on either side of the text.
        assert text.width() >= edit.fontMetrics().horizontalAdvance(value) + 4
        option = QStyleOptionSpinBox()
        spin.initStyleOption(option)
        for button in (QStyle.SubControl.SC_SpinBoxUp, QStyle.SubControl.SC_SpinBoxDown):
            rect = spin.style().subControlRect(QStyle.ComplexControl.CC_SpinBox, option, button, spin)
            assert not rect.intersects(text)


def test_history_displays_intermediate_preset_sizes(sidebar, host):
    page = sidebar.workspace_properties(registry.HISTORY, host)
    sidebar.cfg.update(historyColumns=11, historyRows=7)
    config.save_hotkey_config(sidebar.cfg)
    sidebar.notify_module_changed()
    assert page.combo_history_cols.currentData() == 11
    assert page.combo_history_rows.currentData() == 7


def test_existing_property_pages_never_restore_an_external_reset(sidebar, host):
    live = config.load_hotkey_config()
    store.save_into(live, tree.Leaf(registry.MIXER), 'stack')
    config.save_hotkey_config(live)
    sidebar.reload_external_settings()
    for pid in (registry.PICKER, registry.LAB_FLOAT_ID, 'layout', registry.MIXER):
        sidebar.workspace_properties(pid, host)
    store.clear(live)
    live.update(panelDrag=True, sliderDiffSpace=15, labHarmonyMode='triadic', mixerRows=9,
                wheelModuleTabs=['lch'], colorSpaceModule='lch', showModuleSwitchButton=False)
    config.save_hotkey_config(live)
    sidebar.cb_hide_on_menu.click()
    assert config.load_hotkey_config() == dict(live, hideOnPopupMenu=True)


def test_workspace_properties_are_isolated_per_parent_and_survive_sibling_destruction(
    sidebar, qapp
):
    main_parent = QWidget()
    float_parent = QWidget()
    first = sidebar.workspace_properties(registry.HISTORY, main_parent)
    second = sidebar.workspace_properties(registry.HISTORY, float_parent)

    assert first is not second
    assert first.parentWidget() is main_parent
    assert second.parentWidget() is float_parent
    assert sidebar.workspace_properties(registry.HISTORY, main_parent) is first
    assert sidebar.workspace_properties(registry.HISTORY, float_parent) is second

    sip.delete(main_parent)
    assert not sip.isdeleted(second)
    assert sidebar.workspace_properties(registry.HISTORY, float_parent) is second
    sidebar._refresh_workspace_pages()
    assert not sip.isdeleted(second)
    float_parent.deleteLater()
    qapp.processEvents()


def test_refresh_floating_panel_list_updates_every_live_layout_page(sidebar, qapp):
    first_parent = QWidget()
    second_parent = QWidget()
    first = sidebar.workspace_properties("layout", first_parent)
    second = sidebar.workspace_properties("layout", second_parent)
    assert first is not second

    rgb = registry.slider_panel_id("RGB")
    store.save_floating_into(
        sidebar.cfg, {rgb: store.FloatingState((0, 0, 200, 80))}
    )
    sidebar.refresh_floating_panel_list()

    for page in (first, second):
        assert page.btn_dock_all_panels.isEnabled()
        assert registry.panel(rgb).title in page.lbl_floating_panels.text()
    first_parent.deleteLater()
    second_parent.deleteLater()
    qapp.processEvents()


def test_editing_save_persists_then_applies_then_marks_changed(sidebar, host):
    window = sidebar._parent
    window._workspace_active = True
    window._is_wheel_enabled = lambda: True
    window._is_lab_enabled = lambda: True
    events = []

    def apply_settings(*_args):
        events.append(("apply", config.load_hotkey_config().get("mixerRows")))

    def changed():
        events.append(("changed", config.load_hotkey_config().get("mixerRows")))

    window._apply_workspace_settings = apply_settings
    window._workspace_changed = changed
    page = sidebar.workspace_properties(registry.MIXER, host)
    page.spin_mixer_rows.setValue(14)

    assert events == [("apply", 14), ("changed", 14)]


def test_lab_options_leave_tab_membership_unchanged(sidebar, host):
    page = sidebar.workspace_properties(registry.LAB_FLOAT_ID, host)
    other = sidebar.workspace_properties(registry.OKLAB_FLOAT_ID, host)
    assert not page.findChildren(QPushButton, 'WheelTabChoice')
    before = config.load_hotkey_config()
    page.combo_lab_shape.setCurrentIndex(1)
    saved = config.load_hotkey_config()
    assert saved['visualizerMode'] == before['visualizerMode']
    assert saved['labVisualizerTabs'] == before['labVisualizerTabs']
    assert other.combo_lab_shape.currentData() == 'square'
    assert saved['pickerOptions'][registry.LAB_FLOAT_ID]['labViewShape'] == 'disc'
