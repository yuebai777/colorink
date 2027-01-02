"""Real wheel pages must survive workspace changes without acquiring a second owner."""
import pytest

from tests.test_workspace_drop import _run

_MAIN_WHEELS = r'''
    # Exercise identity and ownership of all five views, including initially lazy pages.
    pages = {key: w.ensure_wheel(key) for key in ('hsv', 'vhsv', 'hls', 'lch', 'rgb')}
    bar = w.picker_tab_bar
    docks = w.picker_drop

    def place_column_and_side():
        drag('wheel.rgb', host, above(host, hsv))
        tile_wheel('wheel.hls')
        settle()
        side = docks.host_owning('wheel.hls')
        assert side in (docks.left_host, docks.right_host)
        return dict(rgb=host, hls=side)

    def check_wheels(primary, *, floating=(), **placed):
        settle()
        visible = {key for key, page in pages.items() if page.isVisible()}
        expected = set(placed)
        if primary is not None:
            expected.add(primary)
            assert bar.current_key() == primary and w.wheel_stack.currentWidget() is pages[primary]
        all_visible = expected.union(floating)
        assert visible == all_visible, ('visible wheels', visible, 'expected', all_visible)
        for key in expected:
            page = pages[key]
            pid = 'wheel.' + key
            assert page.window() is w and page.wheel.isVisible(), key
            owners = [h for h in docks.all_docked_hosts() if pid in h.tree().panels()]
            mounts = [h for h in docks.all_docked_hosts() if h.widget_for(pid) is not None]
            assert mounts == owners, (pid, mounts, owners)
            if key == primary:
                assert not owners and w.wheel_stack.isAncestorOf(page), key
            else:
                assert owners == [placed[key]] and placed[key].widget_for(pid) is page, key
                assert placed[key].isAncestorOf(page), key
                assert w.wheel_stack.indexOf(page) == -1 and key not in bar.tab_keys(), key
'''


def test_three_wheels_keep_their_slots_and_width_across_picker_flip(tmp_path):
    _run(tmp_path, _MAIN_WHEELS + r'''
    tile_wheel('wheel.rgb')
    drag('wheel.hls', w.stack, QPoint(1, w.stack.height() // 2))
    settle()
    sides = {key: docks.host_owning('wheel.' + key) for key in ('rgb', 'hls')}
    assert set(sides.values()) == {docks.left_host, docks.right_host}
    check_wheels('hsv', **sides)
    bar.setCurrentIndex(bar.tab_keys().index('lch'))
    editor.select(3)
    editor.flips.put(0, 'front', 'sliders.hsv')  # Commit the suggested wheel/LAB pair.
    editor.done.click()
    check_wheels('lch', **sides)
    before = w.width()

    w.toggle_picker_mode()
    check_wheels(None)
    assert w.pane_lab.isVisible()
    for key, side in sides.items():
        assert 'wheel.' + key in side.tree().panels(), key
    w.toggle_picker_mode()
    check_wheels('lch', **sides)
    # Restoring the two side docks must not widen the centre by another column.
    assert abs(w.width() - before) <= 1, ('width after wheel/LAB/wheel', before, w.width())
''')


def test_hidden_primary_preset_restores_column_and_edge_before_new_primary(tmp_path):
    _run(tmp_path, _MAIN_WHEELS + r'''
    from PyQt6.QtWidgets import QToolButton

    placed = place_column_and_side()
    check_wheels('hsv', **placed)
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'rgb'])  # RGB is in the column, not a second tab.
    editor.library._cards['wheel.hsv'].click()
    check_wheels(None, **placed)
    assert w.pane_lab.isVisible()

    editor.select(2)
    with patch('ui.workspace_presets.QInputDialog.getText', return_value=('Proofing', True)):
        editor.presets._save_button.click()
    editor.presets.findChild(QToolButton, 'builtin:classic').click()
    check_wheels('hsv')
    editor.presets.findChild(QToolButton, 'custom:Proofing').click()
    check_wheels(None, **placed)
    assert w.pane_lab.isVisible() and not w.workspace_visible('wheel.hsv')
    editor.select(0)
    editor.library._cards['wheel.lch'].click()
    check_wheels('lch', **placed)
''')


def test_float_wheel_reservation_survives_interleaved_undo_and_cancel(tmp_path):
    _run(tmp_path, r'''
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    pid = 'wheel.rgb'
    page = w.panel_widget(pid)
    bar = w.picker_tab_bar
    for member in ('wheel.hls', pid):
        local.library._cards[member].click()
        settle()
    local.done.click()
    settle()
    local = w.open_workspace(win)  # Cancel now has a real two-wheel layout to restore.

    def check_reserved(mounted):
        settle()
        assert 'rgb' not in bar.tab_keys() and w.wheel_stack.indexOf(page) == -1
        assert w.picker_drop.host_owning(pid) is None
        assert w.floating_windows()['wheel.hls'] is win and w.panel_widget('wheel.hls').isVisible()
        if mounted:
            assert w.floating_windows()[pid] is win and page.window() is win and page.isVisible()
        else:
            assert pid not in w.floating_windows() and not page.isVisible()

    check_reserved(True)
    tile_wheel('wheel.lch')
    local.library._cards[pid].click()
    check_reserved(False)
    assert not editor.library._cards[pid].isEnabled()
    bar.setCurrentIndex(bar.tab_keys().index('vhsv'))
    editor.changed()  # Record the tab switch without waiting for the idle timer.
    assert bar.current_key() == 'vhsv' and editor.undo.isEnabled()
    editor.undo.click()
    check_reserved(False)
    assert bar.current_key() == 'hsv' and w.panel_widget('wheel.lch').isVisible()
    assert not editor.library._cards[pid].isEnabled()
    local.undo.click()
    check_reserved(True)

    local.library._cards[pid].click()
    check_reserved(False)
    editor.cancel.click()
    check_reserved(False)
    assert w.editor_for(win) is local and not w.picker_drop.owns_panel('wheel.lch')
    local.cancel.click()
    check_reserved(True)
    assert set(config.load_hotkey_config()['floatingPanels']) == {'wheel.hls', pid}
''')


def test_main_preset_undo_reunites_two_wheels_in_one_float(tmp_path):
    _run(tmp_path, _MAIN_WHEELS + r'''
    from ui.workspace_presets import capture

    placed = place_column_and_side()
    bar.setCurrentIndex(bar.tab_keys().index('lch'))
    editor.done.click()
    check_wheels('lch', **placed)
    proofing = capture(config.load_hotkey_config())

    # Release both wheels before placing them together in a separate window.
    editor = w.open_workspace()
    bar.setCurrentIndex(bar.tab_keys().index('hsv'))
    editor.library._cards['wheel.rgb'].click()
    editor.done.click()
    settle()
    editor = w.open_workspace()
    local = w.editor_for(w.create_floating_workspace())
    for key in ('rgb', 'lch'):
        local.library._cards['wheel.' + key].click()
        settle()
    local.done.click()

    def check_float():
        check_wheels('hsv', floating=('rgb', 'lch'), hls=placed['hls'])
        windows = w.floating_windows()
        assert windows['wheel.rgb'] is windows['wheel.lch']
        for key in ('rgb', 'lch'):
            page = pages[key]
            assert page.wheel.isVisible() and page.window() is windows['wheel.rgb'], key
            assert w.wheel_stack.indexOf(page) == -1 and key not in bar.tab_keys(), key
            assert docks.host_owning('wheel.' + key) is None, key

    check_float()
    w.workspace_apply(proofing)
    check_wheels('lch', **placed)
    assert not w.floating_windows()
    assert editor.undo.isEnabled()
    editor.undo.click()
    check_float()
''')


@pytest.mark.parametrize('manual', [False, True])
def test_five_wheels_keep_their_width_on_restart(tmp_path, manual):
    _run(tmp_path, f'    manual = {manual}\n' + r'''
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QMouseEvent
    for i, key in enumerate(('rgb', 'lch', 'hls', 'vhsv')):
        tile_wheel('wheel.' + key, left=i % 2 == 1)
    editor.done.click()
    settle()
    if manual:
        w.resize(w.width() + 80, w.height())
        w.resizing, w.resize_dir = True, 'right'
        release = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(1, 1),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                              Qt.KeyboardModifier.NoModifier)
        app.sendEvent(w, release)
        settle()
        resize_record = config.load_window_config()['width']
    width, centre = w.width(), w.stack.width()
    w.save_window_geometry()
    if manual:
        assert config.load_window_config()['width'] == resize_record
    w.hide()
    restored = MainWindow()
    restored.show()
    settle()
    assert restored.width() == width, ('outer', width, restored.width())
    assert restored.stack.width() == centre, ('picker', centre, restored.stack.width())
    assert restored._user_logical_width == width, 'cross-screen DPI must use the total width'
    areas = []
    for pid in registry.WHEEL_PANELS:
        page = restored.panel_widget(pid)
        area = page.rect().translated(page.mapTo(restored, QPoint()))
        assert page.window() is restored and page.wheel.isVisible(), pid
        assert min(area.width(), area.height()) >= 100 and not any(area.intersects(a) for a in areas)
        areas.append(area)
    app.removeEventFilter(restored)
    for timer in restored.findChildren(QTimer):
        timer.stop()
    restored.hide()
    restored.deleteLater()
''')


def test_ui_scale_resizes_the_centre_without_subtracting_the_sides_twice(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtGui import QWheelEvent
    tile_wheel('wheel.rgb')
    drag('wheel.hls', w.stack, QPoint(1, w.stack.height() // 2))
    editor.done.click()
    settle()

    def check_width(centre):
        settle()
        w.save_window_geometry()
        assert config.load_window_config()['width'] == centre
        assert w.width() == w._user_logical_width == centre + w.picker_drop.extra_side_width()
        for key in ('rgb', 'hls'):
            assert w.wheel_panels[key].width() == w.stack.width()

    for scale in (1.25, 1.0):
        w.zoom_ui(scale)
        check_width(int(320 * scale))

    event = QWheelEvent(QPointF(), QPointF(), QPoint(), QPoint(0, 120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                        Qt.ScrollPhase.ScrollUpdate, False)
    app.sendEvent(w, event)
    check_width(352)
''')


def test_empty_draft_with_claimed_members_is_closed_on_workspace_replace(tmp_path):
    _run(tmp_path, r'''
    from ui.workspace_presets import capture
    draft = w.create_floating_workspace()
    local = w.editor_for(draft)
    assert not draft.panel_ids
    local.session.claimed.add(registry.HISTORY)
    snap = capture(w.cfg)
    snap['floatingPanels'] = {'history': {'rect': [20, 20, 240, 120]}}
    w.workspace_apply(snap)
    settle()
    assert w.editor_for(draft) is None
    assert draft not in w._float_editors
    ''')


def test_floating_window_close_event_routes_through_close_requested(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtCore import QPoint
    assert w.float_panel('history', position=QPoint(100, 80))
    settle()
    win = w.floating_windows()['history']
    win.close()
    settle()
    assert not w.floating_windows()
    assert 'history' in w.panel_host.visible_panels()
    ''')


def test_english_multi_panel_float_editor_title_has_no_chinese(tmp_path):
    _run(tmp_path, r'''
    from core import i18n
    i18n.set_language(i18n.LANG_EN)
    settle()
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    local.library._cards['mixer'].click()
    local.library._cards['sliders.rgb'].click()
    settle()
    assert len(win.panel_ids) == 2
    local.resize(440, local.height())
    settle()
    def has_cjk(text):
        return any(ord(ch) >= 0x2e80 for ch in text)
    assert 'Mixer' in local.title.text(), local.title.text()
    assert 'Float' in local.title.toolTip() and 'Mixer' in local.title.toolTip(), local.title.toolTip()
    assert not has_cjk(local.title.text()), local.title.text()
    assert not has_cjk(local.title.toolTip()), local.title.toolTip()
    w.finish_workspace(win, cancel=True)
    settle()
    ''')


def test_main_face_buttons_skip_groups_with_disabled_members(tmp_path):
    _run(tmp_path, r'''
    w.workspace_set_option('showSlidersMixer', True)
    w.workspace_set_faces([{'name': 'Tools', 'front': ['history'],
                            'back': ['mixer'], 'flipped': False}])
    settle()
    strip = w.title_bar.face_buttons
    assert strip.isVisible() and len(strip.buttons) == 1
    w.workspace_flip(0)
    settle()
    assert strip.isVisible() and len(strip.buttons) == 1
    w.workspace_set_option('showSlidersMixer', False)
    settle()
    assert not strip.isVisible()
    w.workspace_set_option('showSlidersMixer', True)
    w.workspace_set_option('showColorWheel', False)
    w.workspace_set_faces([{'name': 'Color', 'front': ['wheel.hsv'],
                            'back': ['sliders.hsv'], 'flipped': False}])
    settle()
    assert not strip.isVisible()
    ''')
