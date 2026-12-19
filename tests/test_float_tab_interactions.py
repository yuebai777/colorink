"""A floating wheel stack keeps its own selection across edits and remounts."""
from tests.test_workspace_drop import _run

_STACK = r"""
    from PyQt6.QtWidgets import QTabBar
    from tests.test_multi_wheel_float import _click as click, _visible

    click(editor.create_float)
    win, = w._float_editors
    local = w.editor_for(win)
    pair = ('wheel.hls', 'wheel.vhsv')
    for pid in pair:
        click(local.library._cards[pid])
    click(local.nav_buttons[1])
    click(local._float_layout._stack)

    def select(index):
        bar, = (b for b in win.findChildren(QTabBar) if b.isVisible())
        click(bar, bar.tabRect(index).center())

    def check_stack(index):
        assert win.tree() == tree.Tabs(pair, index), win.tree()
        assert tuple(_visible(win)) == (registry.wheel_panel_key(pair[index]),)
        assert w.picker_tab_bar.current_key() == 'hsv' and w.color_wheel.isVisible()

    check_stack(0)
    local._settle.setInterval(60_000)  # Make interactions before the next idle tick deterministic.
    select(1)
    check_stack(1)
"""


def test_float_flip_returns_to_each_faces_selected_tab(tmp_path):
    _run(tmp_path, r'''
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    ids = ['wheel.hls', 'wheel.rgb', 'wheel.vhsv', 'wheel.lch']
    for pid in ids:
        local.library._cards[pid].click()
        settle()
    local.session.workspace_float_layout('tabs', True)
    local.flips.main.workspace_set_faces([dict(name='Wheels', front=ids[:2], back=ids[2:], flipped=False)])
    settle()
    for pid in (ids[1], ids[3]):
        win.panel_host.select_drop_page(pid)
        settle()
        assert win.panel_host.current_panel_id() == pid
        w.workspace_flip_at(win, 0)
        settle()
    assert win.panel_host.current_panel_id() == ids[1], win.tree()
    local.flips.activate(0, 'back')
    settle()
    assert win.panel_host.current_panel_id() == ids[3], win.tree()
''')


def test_click_adds_after_current_float_tab(tmp_path):
    _run(tmp_path, _STACK + r"""
    select(0)
    click(local.nav_buttons[0])
    click(local.library._cards['wheel.rgb'])
    assert win.tree() == tree.Tabs((pair[0], 'wheel.rgb', pair[1]), 1), win.tree()
    assert tuple(_visible(win)) == ('rgb',)
""")


def test_float_tab_undo_reaches_the_layout_before_the_switch(tmp_path):
    _run(tmp_path, _STACK + r"""
    local.changed()  # Flush the idle timer before stepping back through both edits.
    click(local.undo)
    check_stack(0)
    click(local.undo)
    assert set(_visible(win)) == {'hls', 'vhsv'}
    click(local.redo)
    check_stack(0)
    click(local.redo)
    check_stack(1)
    assert not editor.undo.isEnabled()
""")


def test_undo_immediate_grip_removal_returns_to_the_removed_page(tmp_path):
    _run(tmp_path, _STACK + r"""
    grip = win.panel_host.frame_for('wheel.vhsv').title_bar
    click(next(b for b in grip._edit_buttons if b._hide))
    assert win.panel_ids == ('wheel.hls',) and tuple(_visible(win)) == ('hls',)
    assert not editor.library._cards['wheel.vhsv'].isEnabled()
    click(local.undo)
    check_stack(1)
    click(local.redo)
    assert win.panel_ids == ('wheel.hls',)
    click(local.cancel)
    assert not w.floating_windows() and not config.load_hotkey_config()['floatingPanels']
    assert editor.library._cards['wheel.vhsv'].isEnabled()
""")


def test_done_keeps_selected_float_page_across_main_cancel(tmp_path):
    _run(tmp_path, _STACK + r"""
    click(local.done)
    check_stack(1)
    click(win.title_bar.btn_panels)
    check_stack(1)
    # Adding grips must not save the transient page exposed while remounting.
    assert config.load_hotkey_config()['floatingPanels']['wheel.hls']['tree'] == win.tree().to_json()
    select(0)
    click(w.editor_for(win).cancel)
    check_stack(1)
    click(editor.cancel)
    check_stack(1)
    saved = config.load_hotkey_config()['floatingPanels']
    assert saved['wheel.hls']['tree'] == win.tree().to_json()
    assert saved['wheel.vhsv']['group'] == 'wheel.hls'
""")
