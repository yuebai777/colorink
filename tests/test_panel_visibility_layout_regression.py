"""End-to-end regression: panel visibility toggles must never rewrite the
user's arrangement.

Four real ``MainWindow`` scenarios (offscreen subprocess, real config JSON in a
temporary directory, real modeless ``SettingsSidebar``):

1. The exact user repro: Figure 1 vertical stack under ``slidersTabs=True`` ->
   turn off 显示中间色 -> turn it back on. The column must stay a vertical
   stack (never snap back to the Figure 2 tab grouping) and the window must
   shrink/regrow with it.
2. A modeless Settings window that was loaded *before* the user dragged the
   panels must not write its stale snapshot over the newer layout / colour
   history when one setting is changed.
3. A custom two-tab arrangement survives right-click hiding, re-enabling and
   adding a brand-new slider group without reverting to default grouping.
4. A disabled panel inside the ``pickerDocks`` top edge host leaves no ghost
   tab strip and restores its two tabs cleanly.
"""

import os
import subprocess
import sys

_SUBPROCESS_SCRIPT = r'''
import os
import shutil
import sys
import tempfile

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, r'ROOT_PLACEHOLDER')

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QTabWidget
from unittest.mock import patch

from core import config
from ui.panels import menu, store
from ui.panels import tree as dock
import ui.main_window as main_window

app = QApplication(sys.argv)


def write_config(**overrides):
    """Write a complete, isolated disk config for one scenario."""
    cfg = dict(config.default_hotkey_config())
    cfg.update({
        'slidersTabs': True,
        'panelDrag': True,
        'onlyShowInCsp': False,
        'hideOnPopupMenu': False,
        'showSlidersRGB': False,
        'showSlidersHSV': True,
        'showSlidersVHSV': False,
        'showSlidersHSL': False,
        'showSlidersLAB': False,
        'showSlidersOKLab': True,
        'showSlidersOKLCh': True,
        'showSlidersHistory': True,
        'showSlidersMixer': True,
        'colorSpaceModule': 'hsv',
        'floatingPanels': {},
        'historyColors': [],
    })
    cfg.pop('panelLayout', None)
    cfg.pop('pickerDocks', None)
    cfg.update(overrides)
    config.save_hotkey_config(cfg)
    return cfg


def retire(win):
    """Stop every child timer before the next scenario rewrites the config."""
    for timer in win.findChildren(QTimer):
        try:
            timer.stop()
        except RuntimeError:
            pass
    win.hide()
    win.deleteLater()
    app.processEvents()


def figure_one():
    return dock.Split(dock.VERTICAL, (
        dock.Leaf('history'),
        dock.Leaf('sliders.hsv'),
        dock.Leaf('sliders.oklab'),
        dock.Leaf('sliders.oklch'),
        dock.Leaf('mixer'),
    ), (), False)


FIG1 = (
    'history', 'sliders.hsv', 'sliders.oklab', 'sliders.oklch', 'mixer',
)
FIG1_NO_MIXER = ('history', 'sliders.hsv', 'sliders.oklab', 'sliders.oklch')

tmp_dir = tempfile.mkdtemp()
success = False
try:
    with patch('core.config.get_user_data_dir', return_value=tmp_dir), \
         patch('core.memory_sync.MemorySyncThread.start'), \
         patch('core.global_hotkeys.bind_hotkey'), \
         patch('core.global_hotkeys.bind_mouse_hotkey'), \
         patch('core.global_hotkeys.unbind_all'):

        # ── Scenario 1: exact Figure 1 -> mixer off -> mixer on repro ────
        fig1 = figure_one()
        write_config(panelLayout=store.dump(fig1, 'tabs'))

        win = main_window.MainWindow()
        win.show()
        app.processEvents()

        assert win.panel_host.findChildren(QTabWidget) == [], (
            'Figure 1 must start as a vertical stack, not tabs')
        assert win.panel_host.mounted_panels() == FIG1, (
            f'mounted={win.panel_host.mounted_panels()!r}')
        assert win.panel_host.visible_panels() == FIG1, (
            f'visible={win.panel_host.visible_panels()!r}')
        height_with_mixer = win.height()

        win.settings_sidebar.refresh_ui()
        win.settings_sidebar.cb_mixer.setChecked(False)
        app.processEvents()

        assert win.panel_host.findChildren(QTabWidget) == [], (
            'Turning off 显示中间色 must not revert Figure 1 to Figure 2 tabs')
        assert win.panel_host.mounted_panels() == FIG1_NO_MIXER, (
            f'mounted after disable={win.panel_host.mounted_panels()!r}')
        assert win.slider_containers['Mixer'].isHidden() is True, (
            'Mixer container must be hidden after disabling it')
        assert win.height() < height_with_mixer, (
            f'window did not shrink: {win.height()} >= {height_with_mixer}')

        win.settings_sidebar.cb_mixer.setChecked(True)
        app.processEvents()

        assert win.panel_host.findChildren(QTabWidget) == [], (
            'Re-enabling 显示中间色 must keep the vertical stack')
        assert win.panel_host.mounted_panels() == FIG1, (
            'Mixer must return to its original Figure 1 slot, '
            f'got {win.panel_host.mounted_panels()!r}')
        retire(win)

        # ── Scenario 2: modeless Settings loaded before the user drags ───
        fig2 = dock.Tabs((), 0, (
            ('sliders.hsv', 'sliders.oklab'),
            ('sliders.oklch', 'history'),
            ('mixer',),
        ))
        write_config(panelLayout=store.dump(fig2, 'tabs'))

        win = main_window.MainWindow()
        win.show()
        app.processEvents()
        # NOTE: no settings_sidebar.refresh_ui() from here on — the window
        # stays open holding the T0 (Figure 2) snapshot.
        assert win.settings_sidebar.cb_mixer.isChecked() is True

        win._panel_rearranged(figure_one())
        app.processEvents()
        assert store.load_optional_from(
            config.load_hotkey_config(), 'tabs') == figure_one(), (
                'dragging the panels must persist Figure 1')

        saved_history = [[12, 34, 56], [200, 100, 50]]
        win.cfg['historyColors'] = saved_history
        config.save_hotkey_config(win.cfg)

        win.settings_sidebar.cb_mixer.setChecked(False)
        app.processEvents()

        assert win.panel_host.findChildren(QTabWidget) == [], (
            'stale Settings snapshot must not revert Figure 1 to Figure 2')
        assert win.panel_host.mounted_panels() == FIG1_NO_MIXER, (
            f'mounted={win.panel_host.mounted_panels()!r}')

        reloaded = config.load_hotkey_config()
        assert store.load_optional_from(reloaded, 'tabs') == figure_one(), (
            'the open Settings window overwrote the newer panelLayout')
        assert reloaded['historyColors'] == saved_history, (
            f"historyColors overwritten: {reloaded['historyColors']!r}")
        retire(win)

        # ── Scenario 3: custom tabs + right-click hide + new panel ───────
        write_config(panelLayout=store.dump(figure_one(), 'tabs'))

        win = main_window.MainWindow()
        win.show()
        app.processEvents()

        user_tabs = dock.Tabs((), 0, (
            ('history', 'mixer'),
            ('sliders.hsv', 'sliders.oklab', 'sliders.oklch'),
        ))
        win._panel_rearranged(user_tabs)
        app.processEvents()

        tab_widgets = win.panel_host.findChildren(QTabWidget)
        assert len(tab_widgets) == 1, f'expected one tab strip, got {tab_widgets}'
        tabs = tab_widgets[0]
        assert tabs.count() == 2, f'expected 2 tabs, got {tabs.count()}'
        assert tabs.tabText(0) == '历史颜色/中间色', tabs.tabText(0)
        assert tabs.tabText(1) == 'HSV/OKLab/OKLCh', tabs.tabText(1)

        assert win.run_panel_action('mixer', menu.HIDE) is True
        app.processEvents()

        tab_widgets = win.panel_host.findChildren(QTabWidget)
        assert len(tab_widgets) == 1, 'hiding Mixer must keep both user tabs'
        tabs = tab_widgets[0]
        assert tabs.count() == 2, f'expected 2 tabs, got {tabs.count()}'
        assert tabs.tabText(0) == '历史颜色', (
            f"stale tab title: {tabs.tabText(0)!r}")
        assert tabs.tabText(1) == 'HSV/OKLab/OKLCh', tabs.tabText(1)
        assert win.slider_containers['Mixer'].isHidden() is True

        win.settings_sidebar.refresh_ui()
        win.settings_sidebar.cb_mixer.setChecked(True)
        app.processEvents()

        tabs = win.panel_host.findChildren(QTabWidget)[0]
        assert tabs.count() == 2, f'expected 2 tabs, got {tabs.count()}'
        assert tabs.tabText(0) == '历史颜色/中间色', tabs.tabText(0)

        win.settings_sidebar.slider_rows['RGB'][0].setChecked(True)
        app.processEvents()

        tabs = win.panel_host.findChildren(QTabWidget)[0]
        assert tabs.count() == 3, f'expected 3 tabs, got {tabs.count()}'
        assert tabs.tabText(0) == '历史颜色/中间色', tabs.tabText(0)
        assert tabs.tabText(1) == 'HSV/OKLab/OKLCh', tabs.tabText(1)
        assert tabs.tabText(2) == 'RGB', tabs.tabText(2)
        retire(win)

        # ── Scenario 4: disabled panel in the pickerDocks top host ───────
        main_tree = dock.Split(dock.VERTICAL, (
            dock.Leaf('sliders.hsv'),
            dock.Leaf('sliders.oklab'),
            dock.Leaf('sliders.oklch'),
        ), (), False)
        top_tree = dock.Tabs((), 0, (('history',), ('mixer',)))
        write_config(
            panelLayout=store.dump(main_tree, 'tabs'),
            pickerDocks={'top': store.dump(top_tree)},
        )

        win = main_window.MainWindow()
        win.show()
        app.processEvents()

        win.picker_drop.top_host.set_tree(
            dock.Tabs((), 0, (('history',), ('mixer',))))
        win.picker_drop.sync_docks(remount=True)
        app.processEvents()

        tab_widgets = win.picker_drop.top_host.findChildren(QTabWidget)
        assert len(tab_widgets) == 1, (
            f'expected one top-dock tab strip, got {tab_widgets}')
        tabs = tab_widgets[0]
        assert tabs.count() == 2, f'expected 2 top-dock tabs, got {tabs.count()}'
        assert tabs.tabText(0) == '历史颜色', tabs.tabText(0)
        assert tabs.tabText(1) == '中间色', tabs.tabText(1)

        win.settings_sidebar.refresh_ui()
        win.settings_sidebar.cb_mixer.setChecked(False)
        app.processEvents()

        assert win.picker_drop.top_host.findChildren(QTabWidget) == [], (
            'the collapsed top dock must not keep a ghost tab strip')
        assert win.picker_drop.top_host.visible_panels() == ('history',), (
            f'visible={win.picker_drop.top_host.visible_panels()!r}')

        win.settings_sidebar.cb_mixer.setChecked(True)
        app.processEvents()

        tab_widgets = win.picker_drop.top_host.findChildren(QTabWidget)
        assert len(tab_widgets) == 1, (
            're-enabling Mixer must restore the top-dock tab strip')
        tabs = tab_widgets[0]
        assert tabs.count() == 2, f'expected 2 top-dock tabs, got {tabs.count()}'
        assert tabs.tabText(0) == '历史颜色', tabs.tabText(0)
        assert tabs.tabText(1) == '中间色', tabs.tabText(1)
        retire(win)

        print('ALL VISIBILITY-LAYOUT REGRESSIONS PASSED')
        sys.stdout.flush()
        success = True
finally:
    shutil.rmtree(tmp_dir, ignore_errors=True)

if success:
    os._exit(0)
'''


def test_panel_visibility_and_layout_preservation_regressions():
    root = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..")).replace("\\", "/")
    script = _SUBPROCESS_SCRIPT.replace("ROOT_PLACEHOLDER", root)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, (
        f"Regression test failed with exit code {result.returncode}:\n"
        f"STDOUT:\n{result.stdout}\n"
        f"STDERR:\n{result.stderr}"
    )
    assert "ALL VISIBILITY-LAYOUT REGRESSIONS PASSED" in result.stdout
