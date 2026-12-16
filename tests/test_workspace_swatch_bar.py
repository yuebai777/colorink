"""The bar preview changes appearance only, never the actual colour or active slot."""

from tests.test_workspace_drop import _run


def test_edit_bar_elements_in_place_without_changing_the_picker(tmp_path):
    _run(tmp_path, r'''
    from itertools import combinations
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QCheckBox, QComboBox
    from PyQt6.QtGui import QColor
    w.workspace_toggle(registry.SWATCH_BAR)
    w.workspace_customize(registry.SWATCH_BAR)
    w.resize(430, w.height())
    settle()
    page = editor.pages.currentWidget()
    assert not page.findChildren((QCheckBox, QComboBox))
    preview = page.bar_preview
    bar = w.swatch_bar
    strip = bar._strip
    original = w.current_rgb, w.active_slot, w.sv_lock.enabled
    def click(key):
        btn = preview.spots[key]
        assert btn.isVisible() and btn.isEnabled()
        assert preview.childAt(btn.geometry().center()) is btn
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        settle()
    click('swatchBarWideForeground')
    for a, b in combinations([*preview.spots.values(), *preview.spaces.values()], 2):
        assert not a.geometry().intersects(b.geometry())
        assert preview.rect().contains(a.geometry())
    assert preview.spots['swatchBarWideForeground'].width() > preview.spots['showBackground'].width()
    compare = preview.spots['showColorCompare']
    assert compare.height() == compare.width() == preview.spots['showBackground'].width()
    assert compare.y() == preview.spots['swatchBarWideForeground'].y()
    assert preview._old is None
    previous = QColor('#aadddd')
    for key in ('showBackground', 'showTransparent', 'showColorValueReadout', 'showSvLockButton', 'showColorCompare'):
        click(key)
        assert not preview.spots[key].isChecked() and preview.spots[key].isVisible()
        assert not config.load_hotkey_config()['swatchBarElements'][key]
    fg, bg, tile = strip._swatch_rects()
    assert fg.width() == fg.height() * 2 and bg.isEmpty() and tile.isEmpty()
    assert strip._trans_tile.isHidden() and bar.readout.isHidden() and bar.btn_sv_lock.isHidden()
    bar.set_compare_state(previous, True, animate=False)
    assert not strip._compare.active
    assert w.btn_sv_lock.isVisible() and w.preview_box._compare_enabled
    assert original == (w.current_rgb, w.active_slot, w.sv_lock.enabled)
    editor.undo.click()
    settle()
    bar.set_compare_state(previous, True, animate=False)
    assert strip._compare.active and preview.spots['showColorCompare'].isChecked()
    click('showTransparent')
    assert strip._trans_tile.isVisible() and strip._swatch_rects()[1].isEmpty()
    assert strip._swatch_rects()[2].left() > strip._swatch_rects()[0].right()
    click('showBackground')
    click('showColorValueReadout')
    click('showSvLockButton')
    assert bar.readout.isVisible() and bar.btn_sv_lock.isVisible()
    assert original == (w.current_rgb, w.active_slot, w.sv_lock.enabled)
    editor.cancel.click()
    settle()
    assert not w.cfg.get('swatchBarElements') and not w.cfg['swatchBarWideForeground']
''')


def test_floating_bar_appearance_undo_stays_with_its_window(tmp_path):
    _run(tmp_path, r'''
    pid = registry.SWATCH_BAR
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    local.library._cards[pid].edit.click()
    settle()
    bar = local.pages.currentWidget().bar_preview
    bar.spaces['hsv'].click()
    settle()
    assert w.cfg['svLockSpace'] == 'hsv'
    local.undo.click()
    settle()
    assert w.cfg['svLockSpace'] == 'oklch'
    bar.spots['showSvLockButton'].click()
    bar.spots['swatchBarWideForeground'].click()
    settle()
    assert w.swatch_bar.btn_sv_lock.isHidden() and w.cfg['swatchBarWideForeground']
    local.undo.click()
    settle()
    assert not w.cfg['swatchBarWideForeground'] and w.swatch_bar.btn_sv_lock.isHidden()
    local.undo.click()
    settle()
    assert not w.swatch_bar.btn_sv_lock.isHidden()
    assert not w.cfg.get('swatchBarElements')
''')


def test_bar_preview_survives_language_switch_and_preserves_the_edit(tmp_path):
    _run(tmp_path, r'''
    from core import i18n
    i18n.set_language('zh')
    w.workspace_customize(registry.SWATCH_BAR)
    settle()
    page = editor.pages.currentWidget()
    page.bar_preview.spots['showBackground'].click()
    settle()
    for language, expected in [('en', 'BG'), ('zh', '\u80cc\u666f')]:
        i18n.set_language(language)
        w.retranslate()
        settle()
        bg = page.bar_preview.spots['showBackground']
        assert bg.isVisible() and not bg.isChecked()
        assert bg.accessibleName() == expected
        mode = page.bar_preview.spaces['oklch']
        tip = w.btn_sv_lock.toolTip()
        assert tip == w.swatch_bar.btn_sv_lock.toolTip()
        assert 'OKLCh' in tip and '\n' in tip
        if language == 'en':
            assert 'Sun lock' in tip and 'chroma' in tip
            assert 'Sun lock' in mode.accessibleName() and 'chroma' in mode.toolTip()
            assert 'hue' in page.bar_preview.lock_help.text()
        else:
            assert '\u592a\u9633\u9501' in tip and '\u8272\u5ea6' in tip
            assert '\u592a\u9633\u9501' in mode.accessibleName() and '\u8272\u5ea6' in mode.toolTip()
            assert '\u8272\u76f8' in page.bar_preview.lock_help.text()
        assert page.horizontalScrollBar().maximum() == 0
    editor.undo.click()
    settle()
    assert page.bar_preview.spots['showBackground'].isChecked()
''')
