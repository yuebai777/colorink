"""Real window controls: a flip is a window action, never a property of a wheel."""
from tests.test_workspace_drop import _run


def test_one_fixed_button_for_six_panels_and_none_for_an_empty_side(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    a = w.create_floating_workspace()
    e = w.editor_for(a)
    e.select(3)
    f = e.flips
    f.add_group()
    wheels = ('wheel.rgb', 'wheel.hls', 'wheel.lch')
    sliders = ('sliders.rgb', 'sliders.hsl', 'sliders.vhsv')
    for pid in wheels:
        f.put(0, 'front', pid)
    settle()
    strip = a.title_bar.face_buttons
    assert not strip.isVisible()
    for pid in sliders:
        f.put(0, 'back', pid)
    e.done.click()
    settle()
    assert tuple(a.panel_host.visible_panels()) == wheels, a.panel_ids
    assert strip.isVisible() and len(strip.buttons) == 1
    assert not w.title_bar.face_buttons.isVisible()
    button = strip.buttons[0]
    pos = button.mapTo(a, QPoint())
    assert pos.x() >= a.title_bar.btn_panels.geometry().right()
    assert not strip.geometry().intersects(a.title_bar.title_rect())
    assert not hasattr(a.panel(wheels[0]), 'toggle_view')
    for expected in [sliders, wheels]:
        button.click()
        settle()
        assert tuple(a.panel_host.visible_panels()) == expected, a.panel_host.visible_panels()
        assert button.isVisible() and button.mapTo(a, QPoint()) == pos
        assert a.title_bar.title == ' / '.join(registry.panel(pid).title for pid in expected)
        assert set(a.panel_ids) == set(wheels + sliders)
    assert not flip.groups(w.cfg)
''')


def test_group_buttons_are_scoped_stable_and_do_not_flip_neighbours(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    def group(name, a, b):
        return dict(name=name, front=[a], back=[b], flipped=False)
    w.workspace_set_option('labVisualizerTabs', ['lab', 'oklab'])
    w.workspace_set_faces([group('Colors', 'wheel.hsv', 'lab.visualizer'),
                           group('Tools', 'history', 'sliders.hsv')])
    a = w.create_floating_workspace()
    e = w.editor_for(a)
    e.select(3)
    for i, pair in enumerate([('wheel.rgb', 'sliders.rgb'), ('sliders.hsl', 'sliders.vhsv')]):
        e.flips.add_group()
        for side, pid in zip(flip.SIDES, pair):
            e.flips.put(i, side, pid)
    e.done.click()
    settle()
    main, local = w.title_bar.face_buttons, a.title_bar.face_buttons
    assert len(main.buttons) == len(local.buttons) == 2
    assert w.btn_mode_wheel.isHidden(), 'no duplicate LAB toggle on a grouped wheel'
    def sides(win):
        return [g['flipped'] for g in w._window_faces(win)]
    local.buttons[1].click()
    main.buttons[0].click()
    settle()
    assert sides(None) == [True, False] and sides(a) == [False, True]
    assert w.stack.currentIndex() == 1 and w.btn_mode_lab.isHidden()
    main.buttons[0].click()
    groups = [dict(g) for g in w._window_faces(None)]
    groups[0]['showButton'] = False
    w.workspace_set_faces(groups)
    settle()
    assert len(main.buttons) == 1 and len(local.buttons) == 2
    main.buttons[0].click()
    assert sides(None) == [False, True] and sides(a) == [False, True]
    assert 'Tools' in main.buttons[0].toolTip()
    w.workspace_set_faces([])
    settle()
    assert not main.isVisible() and local.isVisible()
''')


def test_per_wheel_visibility_survives_tab_change_parallel_undo_and_presets(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import layout_codec
    a = w.create_floating_workspace()
    e = w.editor_for(a)
    for pid in ('wheel.hls', 'wheel.lch'):
        e.library._cards[pid].click()
    settle()
    p, q = a.panel('wheel.hls'), a.panel('wheel.lch')
    assert p.sv_lock_btn.isVisible() and q.sv_lock_btn.isVisible()
    e.session.workspace_set_wheel_option('wheel.hls', 'showSvLockButton', False)
    settle()
    assert p.sv_lock_btn.isHidden() and q.sv_lock_btn.isVisible() and w.btn_sv_lock.isVisible()
    assert p.preview.isVisible() and not w.sv_lock.enabled
    e.undo.click(); settle()
    assert p.sv_lock_btn.isVisible()
    e.redo.click(); settle()
    assert p.sv_lock_btn.isHidden()
    saved = e.session.workspace_float_snapshot()
    assert layout_codec.valid_float_snapshot(saved)
    e.session.workspace_set_wheel_option('wheel.lch', 'showColorValueReadout', False)
    assert q.readout.isHidden()
    assert e.session.workspace_float_apply(saved)
    assert q.readout.isVisible(), 'a preset without manual overrides restores inherited values'
    e.session.workspace_set_wheel_option('wheel.hls', 'showSvLockButton', True)
    assert p.sv_lock_btn.isVisible()
    assert e.session.workspace_float_apply(saved)
    assert p.sv_lock_btn.isHidden()
    w.workspace_set_wheel_option('wheel.hsv', 'showPickerSwatches', False)
    w.workspace_set_wheel_option('wheel.hsv', 'showSvLockButton', False)
    w.workspace_set_wheel_option('wheel.hsv', 'showColorValueReadout', False)
    settle()
    assert w.preview_box.isHidden() and w.btn_sv_lock.isHidden() and w.readout_wheel.isHidden()
    w._apply_module('rgb'); settle()
    assert w.preview_box.isVisible() and w.btn_sv_lock.isVisible() and w.readout_wheel.isVisible()
    w._apply_module('hsv'); w.apply_theme(); settle()
    assert w.preview_box.isHidden() and w.btn_sv_lock.isHidden() and w.readout_wheel.isHidden()
    assert p.sv_lock_btn.isHidden() and p.preview.isVisible() and q.sv_lock_btn.isVisible()
    e.done.click(); editor.cancel.click(); settle()
    assert w.floating_windows()['wheel.hls'] is a and p.sv_lock_btn.isHidden()
    assert w.preview_box.isVisible() and w.btn_sv_lock.isVisible()
    assert config.load_hotkey_config()['wheelElements'] == {'wheel.hls': {'showSvLockButton': False}}
    e = w.open_workspace(a)
    e.session.workspace_set_wheel_option('wheel.hls', 'showSvLockButton', True)
    e.cancel.click(); settle()
    assert p.sv_lock_btn.isHidden() and q.sv_lock_btn.isVisible()
''')


def test_narrow_window_keeps_drag_area_and_routes_overflow_by_identity(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    from PyQt6.QtWidgets import QMenu
    a = w.create_floating_workspace()
    e = w.editor_for(a); e.select(3)
    for i, pair in enumerate([('wheel.rgb', 'sliders.rgb'), ('sliders.hsl', 'sliders.vhsv'),
                              ('wheel.lch', 'wheel.hls')]):
        e.flips.add_group()
        for side, pid in zip(flip.SIDES, pair):
            e.flips.put(i, side, pid)
    e.done.click(); settle()
    bar = a.title_bar
    strip = bar.face_buttons
    a.resize(125, a.height()); settle()
    assert strip.more.isVisible() and bar.title_rect().width() >= 20
    assert not strip.geometry().intersects(bar.pin_rect())
    assert not strip.geometry().intersects(bar.title_rect())
    assert not strip.geometry().intersects(bar.btn_panels.geometry())
    hidden = [b for b in strip.buttons if b.isHidden()]
    assert hidden
    strip.more.click(); settle()
    popup = strip.findChild(QMenu)
    actions = popup.actions()
    assert len(actions) == len(hidden)
    last = hidden[-1].target
    groups = w._window_faces(a)
    groups.reverse()
    actions[-1].trigger(); popup.close(); settle()
    assert [flip.face_identity(g) for g in w._window_faces(a) if g['flipped']] == [last]
    a.resize(400, a.height()); settle()
    assert all(b.isVisible() for b in strip.buttons) and strip.more.isHidden()
''')


def test_shared_hide_must_not_strand_an_independent_group_on_a_blank_face(tmp_path):
    _run(tmp_path, r'''
    a = w.create_floating_workspace()
    e = w.editor_for(a); e.select(3)
    e.flips.add_group()
    e.flips.put(0,'front','sliders.rgb')
    e.flips.put(0,'back','wheel.rgb')
    e.done.click(); settle()
    assert a.title_bar.face_buttons.isVisible()
    w.workspace_set_option('hideWheelAffectsFloating', True)
    w.workspace_set_option('showColorWheel', False)
    settle()
    assert not a.title_bar.face_buttons.isVisible()
    w.workspace_flip_at(a, 0); settle()
    assert a.isVisible() and a.panel('sliders.rgb').isVisible() and not w._window_faces(a)[0]['flipped']
    w.workspace_set_option('showColorWheel', True); settle()
    assert a.title_bar.face_buttons.isVisible()
    a.title_bar.face_buttons.buttons[0].click(); settle()
    assert a.panel('wheel.rgb').isVisible()
''')


def test_detached_dock_consumes_per_wheel_controls_and_slot_broadcasts(tmp_path):
    _run(tmp_path, r'''
    w.resize(490, w.height())  # Enough bar width to show both lock and values.
    w.workspace_set_option('hideHueRing', True)
    drag('wheel.rgb', w.stack, w.stack.rect().center())
    editor.library._cards['wheel.rgb'].edit.click(); settle()
    rgb, = w._iter_docked_wheel_elements()
    assert editor._elements._pid == 'wheel.rgb'
    assert not editor._elements._ring.enabled and not rgb.panel.wheel._is_ringless()
    editor._elements._spots['showSvLockButton'].click()
    settle()
    assert rgb.sv_lock_btn.isHidden() and w.btn_sv_lock.isVisible()
    w.toggle_sv_lock(); settle()
    assert rgb.sv_lock_btn.isChecked() and w.btn_sv_lock.isChecked()
    w._project_color(w.color_state.set_from('rgb', (56, 201, 125)), source='picker')
    settle()
    assert rgb.preview.fg_color.getRgb()[:3] == (56, 201, 125)
    assert rgb.readout.spec.copy_text == 'rgb(56, 201, 125)'
    editor.undo.click(); settle()
    rgb, = w._iter_docked_wheel_elements()
    assert rgb.sv_lock_btn.isVisible()
    w._on_readout_mode_changed('hsv')
    assert rgb.readout.mode == 'hsv'
''')


def test_unrelated_pair_never_hijacks_a_different_active_picker(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import flip
    w.workspace_set_option('labVisualizerTabs', ['lab', 'oklab'])
    w.workspace_set_option('visualizerMode', 'lab')
    w.workspace_set_faces([dict(name='Other', front=['wheel.rgb'], back=['oklab.visualizer'], flipped=False)])
    w._apply_module('hsv'); settle()
    assert w.color_wheel is w.wheel_panels['hsv'].wheel
    assert w.btn_mode_wheel.isVisible()
    w.btn_mode_wheel.click(); settle()
    assert not flip.groups(w.cfg)[0]['flipped'] and w.stack.currentIndex() == 1
    assert w.lab_square.render_mode == 'lab'
    w.btn_mode_lab.click(); settle()
    assert w.stack.currentIndex() == 0 and w._current_module == 'hsv'
''')


def test_main_three_wheels_to_sliders_never_autoselect_an_unassigned_lab(tmp_path):
    _run(tmp_path, r'''
    wheels = ['wheel.hsv', 'wheel.rgb', 'wheel.hls']
    sliders = ['sliders.hsv', 'sliders.rgb', 'sliders.hsl']
    drag('wheel.rgb', w.stack, w.stack.rect().center())
    drag('wheel.hls', w.stack, QPoint(1, w.stack.height() // 2))
    for pid in sliders[1:]:
        if not w.workspace_visible(pid):
            w.workspace_toggle(pid)
    w.workspace_set_faces([dict(name='Controls', front=wheels, back=sliders, flipped=False)])
    editor.done.click(); settle()
    assert w.cfg['showLabVisualizer'] and all(w.panel_widget(p).isVisible() for p in wheels)
    button, = w.title_bar.face_buttons.buttons
    button.click(); settle()
    assert all(w.panel_widget(p).isVisible() for p in sliders)
    assert not any(w.panel_widget(p).isVisible() for p in wheels)
    assert not w.pane_lab.isVisible() and not w.stack.isVisible()
    button.click(); settle()
    assert all(w.panel_widget(p).isVisible() for p in wheels)
    assert not any(w.panel_widget(p).isVisible() for p in sliders)
''')


def test_group_shortcuts_and_language_refresh_live_without_rebuilding_the_window(tmp_path):
    _run(tmp_path, r'''
    from core import i18n
    from ui.panels import flip
    from PyQt6.QtWidgets import QMenu
    w.workspace_set_faces([dict(name='Colors', front=['wheel.hsv'], back=['lab.visualizer'], flipped=False),
                           dict(name='Tools', front=['history'], back=['sliders.hsv'], flipped=False, showButton=False)])
    editor.done.click(); settle()
    a = w.create_floating_workspace()
    e = w.editor_for(a); e.select(3)
    e.flips.add_group()
    e.flips.put(0, 'front', 'wheel.hls')
    e.flips.put(0, 'back', 'sliders.hsl')
    e.done.click(); settle()
    for win, bar, key in ((None, w.title_bar, 'F7'), (a, a.title_bar, 'F8')):
        button, = bar.face_buttons.buttons
        assert w.set_workspace_flip_hotkey(win, 0, key)
        assert key in button.toolTip(), button.toolTip()
        i18n.set_language(i18n.LANG_EN); settle()
        assert 'Back' in button.accessibleName() and key in button.toolTip()
        i18n.set_language(i18n.LANG_ZH); settle()
        assert '背面' in button.accessibleName()
        assert w.set_workspace_flip_hotkey(win, 0, '')
        assert key not in button.toolTip()
    menu = QMenu()
    w.workspace_face_menu(menu)
    groups = flip.groups(w.cfg)
    groups.reverse()
    menu.actions()[1].trigger(); settle()
    assert [g['name'] for g in flip.groups(w.cfg) if g['flipped']] == ['Tools']
''')


def test_comparison_in_lab_and_swatch_bar_does_not_follow_one_wheel(tmp_path):
    _run(tmp_path, r'''
    a = w.create_floating_workspace()
    e = w.editor_for(a)
    e.library._cards['oklab.visualizer'].click()
    e.done.click(); settle()
    page = a.panel('oklab.visualizer')
    w._project_color(w.color_state.set_from('rgb', (35, 166, 204)), source='picker')
    w._project_color(w.color_state.set_from('rgb', (83, 27, 160)), source='history')
    assert page.preview._compare.active and w.preview_box._compare.active
    assert w.workspace_set_wheel_option('wheel.hsv', 'showColorCompare', False)
    w._sync_floating_wheel_chrome(); settle()
    assert not w.preview_box._compare.active
    assert page.preview._compare.active and w.swatch_bar._strip._compare.active
    editor.undo.click(); settle()
    assert w.preview_box._compare.active
    # A single wheel can opt into comparison while the global default remains off.
    assert w.workspace_set_wheel_option('wheel.hsv', 'showColorCompare', True)
    w.workspace_set_option('showColorCompare', False); settle()
    w._project_color(w.color_state.set_from('rgb', (23, 33, 16)), source='history')
    assert w.preview_box._compare.active
    assert not page.preview._compare.active and not w.swatch_bar._strip._compare.active
''')
