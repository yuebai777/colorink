"""复位面板布局：拖坏了怎么回来。

复位只丢拖出来的排布，不修改面板的显示状态。
"""

import pytest
from PyQt6.QtWidgets import QWidget

from core import config
from ui.panels import registry, store
from ui.panels import tree as dock

from .test_settings_tooltips import qapp, sidebar  # noqa: F401


@pytest.fixture
def layout_page(sidebar):
    parent = QWidget()
    yield sidebar.workspace_properties('layout', parent)
    parent.deleteLater()


def test_the_workspace_button_exists_and_says_what_it_does(layout_page):
    button = layout_page.btn_reset_panel_layout
    assert button.text()
    assert button.toolTip()


def test_the_button_forgets_a_dragged_arrangement(sidebar, layout_page):
    store.save_into(sidebar.cfg, dock.Leaf(registry.HISTORY), "stack")
    config.save_hotkey_config(sidebar.cfg)
    seen = []
    sidebar.settingChanged.connect(lambda: seen.append(1))

    layout_page.btn_reset_panel_layout.click()

    assert store.CONFIG_KEY not in sidebar.cfg
    assert seen == [1], "窗口是靠这个信号重新装配的，不发就等于没复位"


def test_the_button_leaves_the_layout_switches_alone(sidebar, layout_page):
    sidebar.cfg["slidersTabs"] = True
    sidebar.cfg["panelDrag"] = True
    config.save_hotkey_config(sidebar.cfg)

    layout_page.btn_reset_panel_layout.click()

    assert sidebar.cfg["slidersTabs"] is True
    assert sidebar.cfg["panelDrag"] is True


def test_the_button_survives_being_clicked_twice(sidebar, layout_page):
    layout_page.btn_reset_panel_layout.click()
    layout_page.btn_reset_panel_layout.click()
    assert store.CONFIG_KEY not in sidebar.cfg

# ── 面板布局卡：浮出清单 + 全部收回 ─────────────────────────────────────

def test_panel_settings_live_on_their_own_page(sidebar, layout_page):
    page = layout_page
    assert not hasattr(sidebar, "cb_panel_drag")
    for name in ("cb_sliders_tabs",
                 "btn_reset_panel_layout", "btn_dock_all_panels",
                 "lbl_floating_panels", "lbl_same_space", "lbl_diff_space",
                 "lbl_top_gap"):
        assert hasattr(page, name), name
        assert page.isAncestorOf(getattr(page, name)), name
    assert not sidebar.stack.isAncestorOf(page)


def test_the_list_says_nothing_is_out_when_nothing_is(sidebar, layout_page):
    sidebar.refresh_floating_panel_list()
    assert "无" in layout_page.lbl_floating_panels.text()
    assert layout_page.btn_dock_all_panels.isEnabled() is False


def test_the_list_names_what_is_out(sidebar, layout_page):
    store.save_floating_into(sidebar.cfg,
                             {registry.slider_panel_id("RGB"):
                              store.FloatingState((0, 0, 200, 80))})
    sidebar.refresh_floating_panel_list()
    assert "RGB" in layout_page.lbl_floating_panels.text()
    assert layout_page.btn_dock_all_panels.isEnabled() is True


def test_dock_all_asks_the_window_to_take_everything_back(sidebar):
    """拖到屏幕外找不着的兜底：不用找到那个窗口也能收回来。"""
    docked = []

    class _Win:
        cfg = {}

        def dock_panel(self, panel_id):
            docked.append(panel_id)
            return True

    # 保住原来的 Qt 父窗口：_parent 是它唯一的 Python 引用，覆盖掉就会被
    # 回收，C++ 侧连带删掉整个侧栏（交接坑 9 的同一类）。
    keep_alive = sidebar._parent
    assert keep_alive is not None
    window = _Win()
    window.cfg = dict(sidebar.cfg)
    store.save_floating_into(window.cfg,
                             {registry.slider_panel_id("RGB"):
                              store.FloatingState((0, 0, 200, 80)),
                              registry.HISTORY:
                              store.FloatingState((0, 0, 200, 80))})
    sidebar._parent = window

    sidebar.dock_all_floating_panels()

    assert sorted(docked) == sorted([registry.slider_panel_id("RGB"),
                                     registry.HISTORY])
    sidebar._parent = keep_alive


def test_reset_clears_picker_docks_and_keeps_switches_and_floats(sidebar, layout_page):
    sidebar.cfg.update(slidersTabs=True, panelDrag=True)
    store.save_into(sidebar.cfg, dock.Leaf(registry.MIXER), "tabs")
    sidebar.cfg["pickerDocks"] = {
        "left": store.dump(dock.Leaf(registry.HISTORY)),
        "right": store.dump(dock.Leaf(registry.slider_panel_id("RGB"))),
    }
    store.save_floating_into(
        sidebar.cfg,
        {registry.slider_panel_id("RGB"): store.FloatingState((10, 20, 200, 80))},
    )
    config.save_hotkey_config(sidebar.cfg)
    floating = dict(sidebar.cfg["floatingPanels"])

    layout_page.btn_reset_panel_layout.click()

    live = config.load_hotkey_config()
    assert "panelLayout" not in live and "pickerDocks" not in live
    assert live["slidersTabs"] is True and live["panelDrag"] is True
    assert live["floatingPanels"] == floating
