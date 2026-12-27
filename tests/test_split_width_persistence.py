"""Regression tests for left-right split column width persistence (Issue 2)."""

from __future__ import annotations

import pytest
from PyQt6.QtWidgets import QApplication, QLabel, QSplitter, QStackedWidget, QVBoxLayout, QWidget

from core import config
from ui.panels import registry, store
from ui.panels import tree as dock
from ui.panels.floating import FloatingPanelWindow
from ui.panels.host import PanelHost
from ui.window.picker_drop import SLOT_TOP, PickerDropController

from .test_ringless_preview_support import qapp  # noqa: F401


@pytest.fixture
def wide_panels(qapp):  # noqa: F811
    del qapp
    made: dict[str, QLabel] = {}

    def provider(panel_id: str):
        if panel_id not in made:
            lbl = QLabel(panel_id)
            lbl.setMinimumWidth(120)
            made[panel_id] = lbl
        return made[panel_id]

    return provider, made


def test_splitter_drag_updates_tree_and_emits_split_resized(wide_panels):
    provider, _ = wide_panels
    host = PanelHost(provider)
    host.resize(500, 120)
    initial = dock.Split(
        dock.HORIZONTAL,
        (dock.Leaf("sliders.hsv"), dock.Leaf("sliders.oklch")),
        (0.5, 0.5),
    )
    host.set_tree(initial)
    host.show()
    QApplication.processEvents()

    emitted: list[dock.Node] = []
    assert hasattr(host, "split_resized"), "PanelHost must expose split_resized signal"
    host.split_resized.connect(emitted.append)

    splitter = host.findChildren(QSplitter)[0]
    splitter.setSizes([350, 150])
    splitter.splitterMoved.emit(350, 1)
    QApplication.processEvents()

    assert len(emitted) == 1
    assert isinstance(emitted[0], dock.Split)
    assert emitted[0].sizes == pytest.approx((0.7, 0.3), abs=0.02)
    assert host._tree.sizes == pytest.approx((0.7, 0.3), abs=0.02)
    assert host.tree().sizes == pytest.approx((0.7, 0.3), abs=0.02)

    # Rebuilding via side-margin / hidden / floating setters must keep the dragged ratio.
    host.set_non_picker_side_margin(4)
    QApplication.processEvents()
    assert host.tree().sizes == pytest.approx((0.7, 0.3), abs=0.02)
    host.hide()


def test_hidden_narrow_and_child_hidden_reads_preserve_saved_split_sizes(wide_panels):
    provider, made = wide_panels
    host = PanelHost(provider)
    saved = dock.Split(
        dock.HORIZONTAL,
        (dock.Leaf("sliders.hsv"), dock.Leaf("sliders.oklch")),
        (0.7, 0.3),
    )

    # 1) Calling set_tree() + tree() while hidden (default 100px unshown QSplitter)
    #    must NOT clamp (0.7, 0.3) back to (0.5, 0.5).
    host.set_tree(saved)
    assert host.tree().sizes == pytest.approx((0.7, 0.3), abs=1e-3)

    # Remounting from host.tree() while still hidden must keep (0.7, 0.3) on show().
    host.set_tree(host.tree())
    host.resize(500, 120)
    host.show()
    QApplication.processEvents()
    splitter = host.findChildren(QSplitter)[0]
    live = splitter.sizes()
    assert live[0] > live[1] * 1.8, f"Expected ~70/30 split after show, got {live}"

    # 2) Temporarily narrowing below combined minimumWidth (240px) clamps live pixels
    #    to ~50/50, but must NOT overwrite the user's intended (0.7, 0.3) ratio.
    host.resize(240, 120)
    QApplication.processEvents()
    assert host.tree().sizes == pytest.approx((0.7, 0.3), abs=1e-3)

    # Widening back and rebuilding restores ~70/30.
    host.resize(500, 120)
    host.set_tree(host.tree())
    QApplication.processEvents()
    live_after = host.findChildren(QSplitter)[0].sizes()
    assert live_after[0] > live_after[1] * 1.8, f"Expected ~70/30 after widening, got {live_after}"

    # 3) Temporarily hiding a child widget must NOT record (1.0, 0.0).
    made["sliders.oklch"].hide()
    QApplication.processEvents()
    assert host.tree().sizes == pytest.approx((0.7, 0.3), abs=1e-3)
    host.hide()


def test_nested_splitters_preserve_both_inner_and_outer_resizes(wide_panels):
    provider, _ = wide_panels
    host = PanelHost(provider)
    host.resize(500, 300)
    inner = dock.Split(
        dock.HORIZONTAL,
        (dock.Leaf("sliders.hsv"), dock.Leaf("sliders.oklch")),
        (0.5, 0.5),
    )
    root = dock.Split(dock.VERTICAL, (inner, dock.Leaf("history")), (0.5, 0.5))
    host.set_tree(root)
    host.show()
    QApplication.processEvents()

    from PyQt6.QtCore import Qt

    splitters = host.findChildren(QSplitter)
    outer_sp = next(s for s in splitters if s.orientation() == Qt.Orientation.Vertical)
    inner_sp = next(s for s in splitters if s.orientation() == Qt.Orientation.Horizontal)

    inner_sp.setSizes([350, 150])
    inner_sp.splitterMoved.emit(350, 1)
    outer_sp.setSizes([210, 90])
    outer_sp.splitterMoved.emit(210, 1)
    QApplication.processEvents()

    # Rebuild (like a UI scale/margin update) must keep BOTH inner and outer dragged ratios.
    host.set_non_picker_side_margin(4)
    QApplication.processEvents()
    tree_out = host.tree()
    assert isinstance(tree_out, dock.Split)
    assert tree_out.sizes == pytest.approx((0.7, 0.3), abs=0.03)
    assert isinstance(tree_out.children[0], dock.Split)
    assert tree_out.children[0].sizes == pytest.approx((0.7, 0.3), abs=0.03)
    host.hide()


def test_three_child_split_with_hidden_child_preserves_ratios(wide_panels):
    provider, _ = wide_panels
    host = PanelHost(provider)
    host.resize(600, 120)
    node = dock.Split(
        dock.HORIZONTAL,
        (dock.Leaf("a"), dock.Leaf("b"), dock.Leaf("c")),
        (0.2, 0.3, 0.5),
    )
    host.set_hidden_panels({"b"}, remount=False)
    host.set_tree(node)
    host.show()
    QApplication.processEvents()

    # Visible children a & c should keep 0.2 : 0.5 ratio (~28.6% : 71.4%), not 50/50.
    sp = host.findChildren(QSplitter)[0]
    live = sp.sizes()
    assert live[1] > live[0] * 1.8, f"Expected a:c ~= 2:5, got {live}"

    # Dragging a & c while b is hidden keeps b's 0.3 share intact.
    sp.setSizes([420, 180])
    sp.splitterMoved.emit(420, 1)
    QApplication.processEvents()
    assert host.tree().sizes == pytest.approx((0.49, 0.3, 0.21), abs=0.02)
    host.hide()


def test_floating_panel_split_drag_persists_sizes(wide_panels):
    provider, made = wide_panels
    a = provider("sliders.hsv")
    b = provider("sliders.oklch")
    fwin = FloatingPanelWindow("sliders.hsv", "Test", None, no_focus=True)
    fwin._panels["sliders.hsv"] = a
    fwin._panels["sliders.oklch"] = b
    tree = dock.Split(
        dock.HORIZONTAL,
        (dock.Leaf("sliders.hsv"), dock.Leaf("sliders.oklch")),
        (0.5, 0.5),
    )
    fwin.resize(500, 160)
    fwin.set_tree(tree)
    fwin.show()
    QApplication.processEvents()

    changed: list[str] = []
    fwin.geometry_changed.connect(changed.append)

    sp = fwin.panel_host.findChildren(QSplitter)[0]
    sp.setSizes([350, 150])
    sp.splitterMoved.emit(350, 1)
    QApplication.processEvents()

    assert len(changed) == 1
    assert fwin.tree().sizes == pytest.approx((0.7, 0.3), abs=0.02)
    fwin.hide()
    fwin.deleteLater()


def test_picker_drop_restore_while_hidden_and_drag_persists_ratio(wide_panels, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    provider, _ = wide_panels

    saved_tree = dock.Split(
        dock.HORIZONTAL,
        (dock.Leaf("sliders.hsv"), dock.Leaf("sliders.oklch")),
        (0.7, 0.3),
    )

    class _Owner(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = {"pickerDocks": {SLOT_TOP: store.dump(saved_tree)}}
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            self._central = QWidget(self)
            outer.addWidget(self._central)
            self.main_layout = QVBoxLayout(self._central)
            self.top_bar_layout = QVBoxLayout()
            self.picker_tab_container = QWidget(self._central)
            self.stack = QWidget(self._central)
            self.main_layout.addWidget(self.picker_tab_container)
            self.main_layout.addWidget(self.stack)

        def centralWidget(self):
            return self._central

        def panel_provider(self):
            return provider

        def panel_widget(self, pid):
            return provider(pid)

        def floating_windows(self):
            return {}

        def show_panel_menu(self, *_args):
            pass

    owner = _Owner()
    ctrl = PickerDropController(owner)
    # Restore while hidden (exactly like MainWindow.__init__ at startup).
    ctrl.restore_from_config()
    ctrl.sync_docks(remount=True)

    restored = store.parse(owner.cfg["pickerDocks"][SLOT_TOP])
    assert isinstance(restored, dock.Split)
    assert restored.sizes == pytest.approx((0.7, 0.3), abs=1e-3)

    # Now show, drag splitter to 30/70, and confirm cfg["pickerDocks"] & disk update.
    owner.resize(500, 260)
    owner.show()
    QApplication.processEvents()
    sp = ctrl.top_host.findChildren(QSplitter)[0]
    sp.setSizes([150, 350])
    sp.splitterMoved.emit(150, 1)
    QApplication.processEvents()

    updated = store.parse(owner.cfg["pickerDocks"][SLOT_TOP])
    assert isinstance(updated, dock.Split)
    assert updated.sizes == pytest.approx((0.3, 0.7), abs=0.03)
    owner.hide()
    owner.deleteLater()


def test_main_column_split_drag_survives_refresh_and_reload(wide_panels, tmp_path, monkeypatch):
    """Dragging a horizontal split in the main column persists into cfg and survives refresh."""
    from ui.window.panels_mixin import PanelProviderMixin
    from ui.window.picker_actions import PickerActionsMixin

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    provider, made = wide_panels

    class _MainHost(PanelProviderMixin, PickerActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = config.load_hotkey_config()
            self._current_module = "hsv"
            self.stack = QStackedWidget(self)
            self.stack.addWidget(QWidget())
            self.stack.addWidget(QWidget())
            self.lab_slider_column = QWidget(self)
            self.preview_box = QWidget(self)
            self.color_history = made.setdefault(registry.HISTORY, QLabel(registry.HISTORY))
            self.slider_containers = {}
            for g in config.SLIDER_GROUPS:
                lbl = QLabel(g)
                lbl.setMinimumWidth(120)
                self.slider_containers[g] = lbl
            self.sliders_container = QWidget(self)
            self.sliders_layout = QVBoxLayout(self.sliders_container)
            self.sliders_layout.setContentsMargins(0, 0, 0, 0)
            self.panel_host = PanelHost(self.panel_provider(), self.sliders_container)
            self.panel_host.split_resized.connect(self._on_panel_split_resized)
            self.sliders_layout.addWidget(self.panel_host)
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.addWidget(self.sliders_container)

        def _on_panel_split_resized(self, tree):
            self.save_panel_layout(tree)
            config.save_hotkey_config(self.cfg)

        def update_geometries(self):
            pass

        def _adjust_content_height(self):
            pass

    win = _MainHost()
    win.cfg["showSlidersHSV"] = True
    win.cfg["showSlidersRGB"] = True
    row = dock.Split(
        dock.HORIZONTAL,
        (
            dock.Leaf(registry.panel_id_for_group("HSV")),
            dock.Leaf(registry.panel_id_for_group("RGB")),
        ),
        (0.5, 0.5),
    )
    win.save_panel_layout(row)
    win.resize(500, 200)
    win.show()
    win.refresh_slider_visibility_and_order()
    QApplication.processEvents()

    sp = win.panel_host.findChildren(QSplitter)[0]
    sp.setSizes([350, 150])
    sp.splitterMoved.emit(350, 1)
    QApplication.processEvents()

    # Triggering a full layout refresh (like saving an unrelated setting or switching module)
    # must preserve the dragged 70/30 ratio instead of snapping back to 50/50.
    win.refresh_slider_visibility_and_order()
    QApplication.processEvents()
    reloaded = store.load_from(config.load_hotkey_config())
    assert isinstance(reloaded, dock.Split)
    horiz = next(
        n for n in [reloaded, *getattr(reloaded, "children", ())]
        if isinstance(n, dock.Split) and n.orientation == dock.HORIZONTAL
    )
    assert horiz.sizes == pytest.approx((0.7, 0.3), abs=0.03)
    win.hide()
    win.deleteLater()

