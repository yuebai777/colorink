"""Offscreen interaction tests for the workspace picker preview."""

import os
from itertools import combinations
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QAbstractButton, QApplication, QLabel, QWidget

from core import i18n
from ui.color_model import Color
from ui.color_wheel import ColorWheel
from ui.lab_visualizer import LabSquare
from ui.panels import flip, registry, wheel_elements
from ui.workspace_elements import ElementsEditor

from ._workspace_hover import enter_at_center, show_workspace_page

SHARED = {'showColorValueReadout', 'showColorCompare', 'showPickerSwatches',
          'showModuleSwitchButton', 'showLabToggleButton'}
PICKER = SHARED | {'showSvLockButton'}
WHEEL = {'showPickerSwatches', 'showColorCompare', 'showSvLockButton', 'showColorValueReadout'}
LAB = SHARED | {'showLabShapeButton', 'showLabHarmonyButton',
                'showLabLightnessSlider', 'showLabCheckerboard'}


@pytest.fixture(scope='session')
def app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


@pytest.fixture
def editor(app, monkeypatch):
    monkeypatch.setattr(i18n, '_current_language', i18n.LANG_ZH)
    theme = SimpleNamespace(bg='#27282b', bar_bg='#1c1d20', text='#ededed')
    host = SimpleNamespace(cfg={}, calls=[], effective_appearance=lambda: theme,
                           color_state=SimpleNamespace(current=Color.from_rgb(53, 129, 232)))

    def change(key, value):
        host.calls.append((key, value))
        host.cfg[key] = value
        page.refresh()  # the host can synchronously refresh during clicked()

    def change_wheel(pid, key, value):
        host.calls.append((pid, key, value))
        wheel_elements.set_option(host.cfg, pid, key, value)
        page.refresh()

    host.workspace_set_option = change
    host.workspace_set_wheel_option = change_wheel
    page = ElementsEditor(host)
    page.resize(340, page.sizeHint().height())
    show_workspace_page(page)
    yield page, host
    page.close()
    page.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def button(page, name):
    return page.findChild(QAbstractButton, name)


def click(page, key):
    target = button(page, key)
    assert target.isVisible() and target.isEnabled()
    QTest.mouseClick(target, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


@pytest.mark.parametrize('pid, keys', [
    (registry.PICKER, PICKER), (registry.LAB_FLOAT_ID, LAB), (registry.OKLAB_FLOAT_ID, LAB),
    ('wheel.hsv', WHEEL), ('wheel.rgb', WHEEL),
])
def test_toggle_in_place_and_restore_hidden_elements(editor, pid, keys):
    page, main = editor
    page.set_panel(pid)
    page.refresh()
    assert main.calls == [] and main.cfg == {}
    assert {b.objectName() for b in page.findChildren(QAbstractButton) if b.isVisible()} == keys
    target_id = (pid,) if registry.is_wheel_panel(pid) else ()
    for key in sorted(keys):
        target = button(page, key)
        default = key != 'showLabLightnessSlider'
        assert target.isChecked() == default
        main.calls.clear()
        click(page, key)
        assert main.calls == [(*target_id, key, not default)]
        assert target.isChecked() != default
        click(page, key)
        assert main.calls[-1] == (*target_id, key, default)
        assert len(main.calls) == 2


def test_refresh_is_read_only_and_renders_current_modules(editor):
    page, main = editor
    main.cfg.update(colorSpaceModule='hls', wheelModuleTabs=['hls', 'rgb'],
                    colorValueReadoutMode='hex', showSvLockButton=False,
                    showLabVisualizer=False, labViewShape='disc', visualizerMode='oklab',
                    labHarmonyMode='triadic', showLabCheckerboard=False)
    page.refresh()
    wheel = page.findChild(ColorWheel)
    assert wheel.isVisible() and wheel.wheel_mode == 'hls-triangle'
    assert wheel.get_color() == (53, 129, 232)
    assert not button(page, 'showSvLockButton').isChecked()
    assert not button(page, 'showLabToggleButton').isEnabled()
    page.set_panel(registry.LAB_FLOAT_ID)
    plane = page.findChild(LabSquare)
    assert plane.isVisible() and not wheel.isVisible()
    assert (plane.shape, plane.render_mode) == ('disc', 'lab')
    assert main.cfg['visualizerMode'] == 'oklab'
    page.set_panel(registry.OKLAB_FLOAT_ID)
    main.cfg.update(visualizerMode='lab', labVisualizerOrder=['oklab', 'lab'])
    page.refresh()
    assert (plane.shape, plane.render_mode) == ('disc', 'oklab')
    assert page._active == 'oklab' and page._tabs == ['oklab', 'lab']
    for key in ('showLabToggleButton', 'showLabShapeButton', 'showLabLightnessSlider'):
        assert 'OKLab' in button(page, key).accessibleName()
    assert main.cfg['visualizerMode'] == 'lab'
    assert not button(page, 'showLabCheckerboard').isChecked()
    main.cfg.update(showLabVisualizer=True, showLabToggleButton=False)
    page.refresh()
    assert button(page, 'showLabToggleButton').isEnabled()
    assert not button(page, 'showLabToggleButton').isChecked()
    assert main.calls == []


@pytest.mark.parametrize('pid, keys', [
    (registry.PICKER, PICKER), (registry.LAB_FLOAT_ID, LAB), (registry.OKLAB_FLOAT_ID, LAB),
    ('wheel.hls', WHEEL),
])
def test_unobstructed_targets_follow_ringless_geometry(editor, pid, keys):
    page, main = editor
    page.set_panel(pid)
    for width in (280, 350):
        page.resize(width, page.height())
        for ringless, side, position in [(False, 'left', 'bottom'), (True, 'left', 'top'),
                                          (True, 'right', 'bottom')]:
            main.cfg.update(hideHueRing=ringless, ringlessControlsSide=side,
                            ringlessControlBarPosition=position, previewBoxPosition='bottom-left')
            page.refresh()
            QApplication.processEvents()
            assert page.width() == width
            targets = [button(page, k) for k in keys]
            for target in targets:
                center = target.mapTo(page, target.rect().center())
                assert page.childAt(center) is target
                assert min(target.width(), target.height()) >= 22
            for a, b in combinations(targets, 2):
                assert not a.geometry().intersects(b.geometry())
            swatches = button(page, 'showPickerSwatches')
            values = button(page, 'showColorValueReadout')
            assert (swatches.x() < values.x()) == (side == 'left')
            assert (swatches.y() < page.height() / 2) == (position == 'top')
    assert not main.calls


def test_wheel_changes_are_sparse_and_follow_only_the_selected_card(editor):
    page, main = editor
    main.cfg.update(showSvLockButton=False, colorSpaceModule='hsv',
                    wheelElements={'wheel.rgb': {'showPickerSwatches': False}})
    page.set_panel('wheel.rgb')
    assert not button(page, 'showPickerSwatches').isChecked()
    assert not button(page, 'showSvLockButton').isChecked()
    assert button(page, 'showColorCompare').isChecked()
    assert all(button(page, key) is None for key in ('elements_main', 'elements_float',
                                                     'floatingWheelShowSwatches', 'floatingWheelShowButtons'))
    click(page, 'showSvLockButton')
    click(page, 'showColorCompare')
    assert main.calls == [('wheel.rgb', 'showSvLockButton', True), ('wheel.rgb', 'showColorCompare', False)]
    assert main.cfg['wheelElements'] == {'wheel.rgb': {'showPickerSwatches': False,
                                                      'showSvLockButton': True, 'showColorCompare': False}}
    assert main.cfg['showSvLockButton'] is False and main.cfg['colorSpaceModule'] == 'hsv'
    page.set_panel('wheel.hsv')
    assert button(page, 'showPickerSwatches').isChecked()
    assert not button(page, 'showSvLockButton').isChecked()
    assert button(page, 'showColorCompare').isChecked()
    page.set_panel('wheel.rgb')
    assert button(page, 'showSvLockButton').isChecked()
    assert not button(page, 'showColorCompare').isChecked()


@pytest.mark.parametrize('pid', [registry.PICKER, registry.OKLAB_FLOAT_ID])
def test_main_lab_switch_belongs_to_ungrouped_picker_only(editor, pid):
    page, main = editor
    main.cfg.update(colorSpaceModule='hls', visualizerMode='oklab')
    page.set_panel(pid)
    switch = button(page, 'showLabToggleButton')
    for member, visible in [('wheel.hls', False), (registry.OKLAB_FLOAT_ID, False),
                            (registry.PICKER, False), ('wheel.rgb', True), (registry.LAB_FLOAT_ID, True)]:
        main.cfg[flip.KEY] = [{'name': 'Group', 'front': [member], 'back': ['history'], 'flipped': False}]
        page.refresh()
        assert switch.isVisible() == visible, member
    main.cfg[flip.KEY] = []
    page.refresh()
    click(page, 'showLabToggleButton')
    assert main.calls == [('showLabToggleButton', False)]
    assert not switch.isChecked()


def test_nonactivating_bilingual_help_and_theme_refresh(editor):
    page, main = editor
    assert all(w.focusPolicy() == Qt.FocusPolicy.NoFocus for w in [page, *page.findChildren(QWidget)])
    assert all(b.toolTip() and b.accessibleName() for b in page.findChildren(QAbstractButton) if b.isVisible())
    target = button(page, 'showColorCompare')
    assert '对比' in target.accessibleName()
    before = page.grab().toImage()
    main.effective_appearance().bar_bg = '#eeeeee'
    main.effective_appearance().bg = '#ffffff'
    main.effective_appearance().text = '#202020'
    i18n.set_language(i18n.LANG_EN)
    assert 'compar' in target.accessibleName().lower()
    assert before != page.grab().toImage()
    assert not any(target.accessibleName() in label.text() for label in page.findChildren(QLabel))
    enter_at_center(target)
    QApplication.processEvents()
    assert any(target.accessibleName() in label.text() for label in page.findChildren(QLabel))
    assert not main.calls


def test_preview_shows_actual_values_and_only_docked_tabs(editor):
    from ui.widgets.color_value_readout import ColorValueReadout

    page, main = editor
    main._wheel_visible_keys = lambda: ['rgb', 'hls']
    main.cfg.update(colorSpaceModule='rgb', colorValueReadoutMode='hex')
    page.refresh()
    tabs = button(page, 'showModuleSwitchButton')
    assert 'RGB' in tabs.toolTip() and 'HSV' not in tabs.toolTip()
    readout = page.findChild(ColorValueReadout)
    assert readout.spec.copy_text == '#3581E8'
    page.set_panel('wheel.rgb')
    assert not tabs.isVisible()
    assert readout.spec.copy_text in button(page, 'showColorValueReadout').toolTip()
    assert not main.calls


def test_main_controls_do_not_cover_the_hue_ring(editor):
    page, main = editor
    page.set_panel('wheel.hsv')
    wheel = page.findChild(ColorWheel)
    for position in ('top-left', 'bottom-left'):
        main.cfg['previewBoxPosition'] = position
        page.refresh()
        cx, cy, _, radius, *_ = wheel.get_wheel_geometry()
        for key in WHEEL:
            rect = button(page, key).geometry().translated(-wheel.pos())
            dx = max(0, rect.left() - cx, cx - rect.right())
            dy = max(0, rect.top() - cy, cy - rect.bottom())
            assert (dx * dx + dy * dy) ** .5 >= radius, key


def test_scroll_area_keeps_theme_and_rejected_clicks_leave_no_local_state(editor):
    from PyQt6.QtWidgets import QScrollArea

    page, main = editor
    area = QScrollArea()
    area.resize(350, 315)
    area.setWidgetResizable(True)
    area.setWidget(page)
    area.show()
    try:
        QApplication.processEvents()
        assert area.horizontalScrollBar().maximum() == 0
        assert area.verticalScrollBar().maximum() > 0
        assert page.grab().toImage().pixelColor(2, 31).name() == main.effective_appearance().bg
        page.set_panel('wheel.hls')
        main.workspace_set_wheel_option = lambda *args: main.calls.append(args)
        click(page, 'showColorCompare')
        assert main.calls == [('wheel.hls', 'showColorCompare', False)]
        assert button(page, 'showColorCompare').isChecked()
        assert main.cfg == {}
    finally:
        area.takeWidget()
        area.close()


def test_graphics_use_the_extra_height_in_a_full_sidebar(editor):
    page, _ = editor
    page.resize(350, 478)
    QApplication.processEvents()
    assert page.findChild(ColorWheel).height() >= 275
    assert button(page, 'showColorValueReadout').y() >= 370
    page.set_panel(registry.LAB_FLOAT_ID)
    assert page.findChild(LabSquare).height() >= 260


def test_lightness_hotspot_renders_a_ramp_even_when_fully_opaque(editor):
    page, main = editor
    main.cfg.update(showLabLightnessSlider=True, labViewShape='disc')
    page.set_panel(registry.LAB_FLOAT_ID)
    bar = button(page, 'showLabLightnessSlider').geometry()
    image = page.grab().toImage()
    scale = image.devicePixelRatio()
    x = round(bar.center().x() * scale)
    white = image.pixelColor(x, round((bar.top() + 10) * scale))
    black = image.pixelColor(x, round((bar.bottom() - 10) * scale))
    assert white.lightness() - black.lightness() > 190


@pytest.mark.parametrize('language, suffix', [(i18n.LANG_ZH, '视图'), (i18n.LANG_EN, 'View')])
def test_lab_edit_labels_distinguish_views_from_sliders(monkeypatch, language, suffix):
    from ui.panels.edit_controls import module_label

    monkeypatch.setattr(i18n, '_current_language', language)
    for pid, title in ((registry.LAB_FLOAT_ID, 'LAB'), (registry.OKLAB_FLOAT_ID, 'OKLab')):
        label = module_label(pid, title)
        assert label == f'{title} {suffix}'
        assert label != module_label(registry.slider_panel_id(title), title)


def test_lab_cards_share_options_but_return_to_the_selected_preview(tmp_path):
    from tests.test_workspace_drop import _run

    _run(tmp_path, r'''
    shared = None
    for pid, mode, title in ((registry.OKLAB_FLOAT_ID, 'oklab', 'OKLab'),
                             (registry.LAB_FLOAT_ID, 'lab', 'LAB')):
        editor.library._cards[pid].edit.click()
        settle()
        assert title in editor.caption.text()
        assert editor.switch.isVisible() and editor.pages.currentWidget() is editor._preview
        assert editor._elements._plane.render_mode == mode
        editor.switch.click()
        options = editor.pages.currentWidget()
        assert options.pid == registry.LAB_FLOAT_ID
        assert options.combo_viz_mode.currentData() == w.cfg['visualizerMode']
        if shared is not None:
            assert options is shared
        shared = options
        editor.switch.click()
        assert editor._elements._plane.render_mode == mode
        editor.back.click()
''')


def test_float_lab_cards_open_their_own_properties(tmp_path):
    from tests.test_workspace_drop import _run

    _run(tmp_path, r'''
    from PyQt6.QtWidgets import QCheckBox
    window = w.create_floating_workspace()
    local = w.editor_for(window)
    for pid in (registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID):
        local.library._cards[pid].edit.click()
        settle()
        assert local.pages.currentWidget() is local._float_picker and local.switch.isHidden()
        assert local._float_picker._page() is window.panel(pid)
        assert window.panel(pid).lab_square.render_mode == registry.lab_panel_mode(pid)
        local.back.click()
    lab, ok = window.panel(registry.LAB_FLOAT_ID), window.panel(registry.OKLAB_FLOAT_ID)
    local.library._cards[registry.OKLAB_FLOAT_ID].edit.click()
    local._float_picker.findChild(QCheckBox, 'show_swatches').click()
    assert lab.show_swatches and not ok.show_swatches
''')


def test_docked_wheel_preview_does_not_switch_primary_tab(editor):
    page, main = editor
    main.cfg.update(colorSpaceModule='hsv', wheelModuleTabs=['hsv', 'hls'])
    page.set_panel('wheel.rgb')
    wheel = page.findChild(ColorWheel)
    assert wheel.wheel_mode == 'rgb-slice'
    page.refresh()
    assert wheel.wheel_mode == 'rgb-slice' and main.calls == []
    page.set_panel(registry.PICKER)
    assert wheel.wheel_mode == 'hsv-square'


def test_lab_preview_lists_only_enabled_tabs(editor):
    page, main = editor
    lab, ok = registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID
    main.cfg.update(showLabVisualizer=True, visualizerMode='oklab',
                    labVisualizerOrder=['lab', 'oklab'], labVisualizerTabs=['oklab'])
    page.set_panel(lab)
    page.refresh()
    assert page._active == 'lab' and page._tabs == ['lab']
    assert 'OKLab' not in button(page, 'showModuleSwitchButton').toolTip()
    page.set_panel(ok)
    page.refresh()
    assert page._active == 'oklab' and page._tabs == ['oklab']
    assert 'OKLab' in button(page, 'showModuleSwitchButton').toolTip()
    main.cfg.update(labVisualizerTabs=['lab', 'oklab'])
    page.set_panel(lab)
    page.refresh()
    assert page._tabs == ['lab', 'oklab']

    dock_host = SimpleNamespace(layout_ids=lambda: (lab,))
    main.picker_drop = SimpleNamespace(all_docked_hosts=lambda: (dock_host,))
    try:
        page.set_panel(lab)
        page.refresh()
        assert page._tabs == []
        assert not button(page, 'showModuleSwitchButton').isVisible()
    finally:
        main.__dict__.pop('picker_drop', None)
