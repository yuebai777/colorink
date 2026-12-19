"""Real main-window tab navigation in an isolated offscreen Qt process."""
from tests.test_workspace_drop import _run

_NAV = r'''
    from PyQt6.QtGui import QCursor
    from PyQt6.QtTest import QTest

    docks = w.picker_drop
    picker = w.picker_tab_bar
    center = docks.center_tab_bar

    def space(widget):
        assert widget.isVisible()
        pos = widget.mapToGlobal(widget.rect().center())
        with patch.object(QCursor, 'pos', return_value=pos):
            QTest.keyClick(w, Qt.Key.Key_Space)
        settle()

    def choose(index):
        QTest.mouseClick(center, Qt.MouseButton.LeftButton, pos=center.tabRect(index).center())
        settle()

    def stack(pid):
        assert picker.isVisible()
        drag(pid, picker, picker.tabRect(0).center())
'''


def test_center_strip_keeps_background_pages_after_drop_and_remount(tmp_path):
    _run(tmp_path, _NAV + r'''
    stack(hsv)
    choose(0)
    stack(rgb)
    assert editor.library._cards[rgb].isChecked()
    assert docks.center_host.layout_ids() == (hsv, rgb)

    def check_pages():
        labels = [center.tabText(i) for i in range(center.count())]
        assert labels == ['色图', 'HSV', 'RGB'], labels
        assert center.currentIndex() == 2 and w.panel_widget(rgb).isVisible()
        for i, widget in enumerate((w.stack, w.panel_widget(hsv), w.panel_widget(rgb))):
            choose(i)
            assert center.currentIndex() == i and widget.isVisible(), i

    check_pages()
    space(w.panel_widget(rgb))
    assert center.currentIndex() == 0 and w.stack.isVisible()
    space(center)
    space(w.panel_widget(hsv))
    assert center.currentIndex() == 2 and w.panel_widget(rgb).isVisible()
    editor.done.click()
    settle()
    check_pages()
''')


def test_flip_restores_outer_center_page_and_inner_wheel(tmp_path):
    _run(tmp_path, _NAV + r'''
    for pid in (hsv, rgb, history):
        stack(pid)
        choose(0)
    w.workspace_set_option('wheelModuleTabs', ['hsv', 'rgb'])
    w.workspace_set_faces([dict(name='Tools', front=['wheel.hsv', 'wheel.rgb'],
                                back=[hsv, rgb], flipped=False)])
    settle()
    picker.setCurrentIndex(picker.tab_keys().index('rgb'))
    settle()
    assert w.wheel_panels['rgb'].isVisible()
    w.workspace_flip(0)
    settle()
    choose(1)
    assert w.panel_widget(hsv).isVisible()
    # History stays on both faces and would inherit the slider's tab index.
    w.workspace_flip(0)
    settle()
    assert center.currentIndex() == 0 and w.wheel_panels['rgb'].isVisible()
    w.workspace_flip(0)
    settle()
    assert w.panel_widget(hsv).isVisible()
''')


def test_space_cycles_center_header_and_body_without_stealing_picker_shortcuts(tmp_path):
    _run(tmp_path, _NAV + r'''
    stack(hsv)
    assert center.currentIndex() == 1
    space(w.panel_widget(hsv))
    assert center.currentIndex() == 0 and w.stack.isVisible()
    space(w.stack)
    assert picker.current_key() == 'vhsv' and center.currentIndex() == 0
    w.toggle_picker_mode()
    settle()
    space(w.pane_lab)
    assert picker.current_key() == 'oklab' and center.currentIndex() == 0
    space(center)
    assert center.currentIndex() == 1 and w.panel_widget(hsv).isVisible()
    assert picker.current_key() == 'oklab'
''')


_SIDE = r'''
    w.workspace_set_option('slidersTabs', True)
    settle()
    for pid in (hsv, rgb):
        drag(pid, w.stack, QPoint(w.stack.width() - 2, w.stack.height() // 2))
    side = docks.right_host
    assert side.layout_ids() == (hsv, rgb)
'''


def test_space_switches_only_the_hovered_side_group(tmp_path):
    _run(tmp_path, _NAV + _SIDE + r'''
    tabs = side._tabs[0][0]
    original = host.current_panel_id()
    assert w.panel_widget(rgb).isVisible()
    space(tabs.tabBar())
    assert w.panel_widget(hsv).isVisible() and not w.panel_widget(rgb).isVisible()
    space(w.panel_widget(hsv))
    assert w.panel_widget(rgb).isVisible() and not w.panel_widget(hsv).isVisible()
    assert picker.current_key() == 'hsv' and host.current_panel_id() == original
''')


def test_global_slider_key_advances_each_group_once_not_the_mirrored_inner_tabs(tmp_path):
    _run(tmp_path, _NAV + _SIDE + r'''
    stack('sliders.hsl')
    choose(0)
    stack('sliders.vhsv')
    from PyQt6.QtTest import QSignalSpy
    main = host._tabs[0][0]
    assert main.count() > 1
    groups = (main, side._tabs[0][0], center, docks.center_host._tabs[0][0], picker)
    changes = [QSignalSpy(group.currentChanged) for group in groups]
    expected = ((hsv, w.stack), (rgb, w.panel_widget('sliders.hsl')), (hsv, w.panel_widget('sliders.vhsv')))
    for index, (side_pid, central) in enumerate(expected):
        previous = main.currentIndex()
        w.on_hotkey_triggered('toggleSliderTabGlobalKey')
        settle()
        assert main.currentIndex() == (previous + 1) % main.count()
        assert w.panel_widget(side_pid).isVisible(), side.current_panel_id()
        assert center.currentIndex() == index and central.isVisible(), index
        assert picker.current_key() == 'hsv'
    # Returning to the picker leaves the mirrored inner selection alone.
    assert [len(events) for events in changes] == [3, 3, 3, 2, 0]
''')
