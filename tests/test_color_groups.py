"""Tests for named color groups model, persistence, widget UX and preset compat."""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QMenu, QWidget

from core import color_groups as cg
from core import config
from ui.color_context_menu import populate_add_to_group_menu
from ui.color_groups import ColorGroupsWidget, _NamePopup, entry_to_color
from ui.color_model import Color
from ui.panels import layout_codec, placement, registry, slider_layout, tree


_APP = None


def _app():
    global _APP
    _APP = QApplication.instance() or _APP or QApplication([])
    return _APP


# ───────────────────────── pure model & persistence ─────────────────────────


def test_group_lifecycle_and_naming():
    groups: list[dict] = []
    groups, g1 = cg.create_group(groups)
    assert g1 is not None and g1["name"] == "颜色组 1"
    groups, g2 = cg.create_group(groups)
    assert g2 is not None and g2["name"] == "颜色组 2"

    groups = cg.rename_group(groups, g1["id"], "  角色肤色  ")
    assert cg.find_group(groups, g1["id"])["name"] == "角色肤色"
    # Blank rename preserves existing name.
    groups = cg.rename_group(groups, g1["id"], "   ")
    assert cg.find_group(groups, g1["id"])["name"] == "角色肤色"

    # Lowest unused default name is reused after rename.
    assert cg.next_default_name(groups) == "颜色组 1"

    groups, dup = cg.duplicate_group(groups, g1["id"])
    assert dup is not None and dup["id"] != g1["id"] and "副本" in dup["name"]

    groups, next_active = cg.delete_group(groups, g2["id"], g2["id"])
    assert cg.find_group(groups, g2["id"]) is None
    assert next_active in {g["id"] for g in groups}


def test_color_operations_and_source_precision():
    groups, g1 = cg.create_group([], "肤色")
    groups, g2 = cg.create_group(groups, "发色")

    entry = {"rgb": [243, 210, 193], "name": "亮面", "s": "oklch", "v": [0.878, 0.044, 52.1]}
    groups, idx, added = cg.add_color(groups, g1["id"], entry)
    assert added and idx == 0

    # Duplicate rejected by default, returning existing index for flash feedback.
    groups, dup_idx, dup_added = cg.add_color(groups, g1["id"], {"rgb": [243, 210, 193]})
    assert not dup_added and dup_idx == 0

    # Duplicate allowed when enabled.
    groups, dup_idx2, dup_added2 = cg.add_color(
        groups, g1["id"], {"rgb": [243, 210, 193]}, allow_duplicates=True
    )
    assert dup_added2 and dup_idx2 == 1

    # Replace preserves existing color label when replacement omits name.
    groups = cg.replace_color(groups, g1["id"], 0, {"rgb": [200, 150, 120], "s": "lab", "v": [65.0, 18.0, 22.0]})
    assert cg.find_group(groups, g1["id"])["colors"][0]["name"] == "亮面"
    assert cg.find_group(groups, g1["id"])["colors"][0]["s"] == "lab"

    # Reorder and cross-group move.
    groups = cg.move_color(groups, g1["id"], 0, 1)
    assert cg.find_group(groups, g1["id"])["colors"][1]["rgb"] == [200, 150, 120]

    groups, dst_idx, moved = cg.move_color_to_group(groups, g1["id"], 1, g2["id"])
    assert moved and dst_idx == 0
    assert len(cg.find_group(groups, g1["id"])["colors"]) == 1
    assert cg.find_group(groups, g2["id"])["colors"][0]["rgb"] == [200, 150, 120]

    # High-precision reconstruction survives round-trip.
    prec = entry_to_color(entry)
    assert prec is not None
    assert prec.source_space == "oklch"
    assert abs(prec.source_values[0] - 0.878) < 1e-6


def test_parse_hex_and_sanitize_corrupt_inputs():
    parsed = cg.parse_hex_colors("#fff, 5a94e2\n#123456 bogus #1234567")
    assert [e["rgb"] for e in parsed] == [[255, 255, 255], [90, 148, 226], [18, 52, 86]]

    groups, active = cg.sanitize_color_groups(
        [
            "bad-item",
            {"id": "", "name": "", "colors": [None, [300, -5, 10], {"hex": "#0f0"}]},
            {"id": "grp_1", "name": "重复ID", "colors": []},
        ],
        active_id="missing",
    )
    assert len(groups) == 2
    assert groups[0]["id"] != groups[1]["id"]
    assert groups[0]["name"] == "颜色组 1"
    assert groups[0]["colors"][0]["rgb"] == [255, 0, 10]
    assert groups[0]["colors"][1]["rgb"] == [0, 255, 0]
    assert active == groups[0]["id"]


def test_standalone_file_and_store_undo(tmp_path):
    path = str(tmp_path / "color_groups.json")
    store = cg.ColorGroupsStore(path=path)
    events = []
    store.subscribe(lambda groups, active: events.append((len(groups), active)))

    g = store.create_group("环境光")
    assert g is not None
    store.add_color(g["id"], {"rgb": [10, 20, 30]})
    assert store.delete_group(g["id"])
    assert store.groups == []
    assert store.undo_last()
    assert len(store.groups) == 1
    assert store.groups[0]["name"] == "环境光"
    assert store.groups[0]["colors"][0]["rgb"] == [10, 20, 30]

    reloaded = cg.ColorGroupsStore(path=path)
    assert reloaded.active_id == g["id"]
    assert reloaded.groups[0]["name"] == "环境光"
    assert events


# ───────────────────────── config & preset compat ─────────────────────────


def test_config_keeps_palette_data_out_of_main_cfg():
    defaults = config.default_hotkey_config()
    assert "ColorGroups" not in config.SLIDER_GROUPS
    assert "colorGroups" not in defaults
    assert "colorGroupsActiveId" not in defaults

    cfg = config._sanitize_types({
        "colorGroupsCols": 99,
        "colorGroupsRows": 0,
        "colorGroupsStyle": "invalid",
    })
    assert cfg["colorGroupsCols"] == cg.MAX_COLS == 24
    assert cfg["colorGroupsRows"] == cg.MIN_ROWS
    assert cg.MAX_ROWS == 48
    assert cg.MAX_COLORS_PER_GROUP == 1152
    assert cfg["colorGroupsStyle"] == cg.DEFAULT_STYLE


def test_legacy_v1_workspace_preset_without_color_groups_stays_valid():
    snap = layout_codec.capture(config.default_hotkey_config())
    assert layout_codec.valid_snapshot(snap)

    legacy = dict(snap)
    legacy.pop("showSlidersColorGroups", None)
    legacy.pop("orderSlidersColorGroups", None)
    assert layout_codec.valid_snapshot(legacy)

    # Rendering preset thumbnails & summaries must also tolerate legacy presets.
    _app()
    from ui import workspace_presets
    theme = {"bg": "#2d2d2d", "text": "#eeeeee", "accent": "#5a94e2"}
    assert not workspace_presets._thumbnail(legacy, theme).isNull()
    assert "旧版" in workspace_presets._summary("旧版", legacy)

    bad = dict(snap)
    bad["orderSlidersColorGroups"] = 999
    assert not layout_codec.valid_snapshot(bad)


def test_registry_tree_and_default_visibility():
    registry.register_color_groups([
        {"id": "grp_1", "name": "肤色", "visible": True},
        {"id": "grp_2", "name": "发色", "visible": False},
    ])
    try:
        pid1 = registry.color_group_panel_id("grp_1")
        pid2 = registry.color_group_panel_id("grp_2")
        assert pid1 in registry.all_library_ids()
        assert pid2 in registry.all_library_ids()
        # Static catalog stays unchanged for existing invariants.
        assert pid1 not in registry.library_ids()
        assert registry.panel(pid1).title == "肤色"
        assert registry.module_title(pid1) == "肤色"

        layout = placement.WorkspaceLayout.resolve({}, active="hsv", tabs=("hsv",))
        assert pid1 in layout.main
        assert pid2 not in layout.main
        assert layout.accepts_main_drop((pid1,))

        # Dynamic color-group panels can be assigned to flip groups.
        from ui.panels import flip
        assert flip.valid_groups([{"name": "G", "front": [pid1], "back": [pid2], "flipped": False}])
    finally:
        registry.register_color_groups([])


def test_dynamic_single_group_panel_and_library_cards():
    app = _app()
    from PyQt6.QtCore import QEvent
    from ui.color_group_panel import ColorGroupPanel
    from ui.workspace_library import ModuleLibrary

    store = cg.ColorGroupsStore()
    g1 = store.create_group("角色肤色")
    g2 = store.create_group("冷光环境")
    store.add_color(g1["id"], {"rgb": [243, 210, 193], "s": "oklch", "v": [0.878, 0.044, 52.1]})
    store.set_group_option(g1["id"], cols=10, rows=3, showTitle=False)
    registry.register_color_groups(store.groups)
    p1 = p2 = lib = None
    try:
        p1 = ColorGroupPanel(store, g1["id"])
        p2 = ColorGroupPanel(store, g2["id"])
        assert p1.effective_cols() == 10
        assert p1.effective_rows() == 3
        assert p1.effective_show_title() is False
        assert p2.effective_show_title() is True
        p1.apply_theme("#2c2c2c", "#555555", "#eeeeee", accent="#e07a5f", chrome_style="csp", group_frame="box")
        assert p1._chrome_style == "csp"
        assert p1._group_frame == "box"

        # Module library spawns live cards + 2 action cards (+ New / Import).
        fake_main = SimpleNamespace(
            cfg={"ui-theme": "gray"},
            color_groups_store=store,
            workspace_visible=lambda pid: pid == registry.color_group_panel_id(g1["id"]),
            workspace_floating=lambda pid: False,
            module_locked=lambda pid: False,
        )
        lib = ModuleLibrary(fake_main)
        pid1 = registry.color_group_panel_id(g1["id"])
        pid2 = registry.color_group_panel_id(g2["id"])
        assert pid1 in lib._cards and pid2 in lib._cards
        assert lib._cards[pid1].text() == "角色肤色"
        assert lib._cards[pid1].isChecked() is True
        assert lib._cards[pid2].isChecked() is False
        assert len(lib._cg_actions) == 2

        # Deleting a group removes its card cleanly on live refresh.
        store.delete_group(g2["id"])
        assert pid2 not in lib._cards
        assert pid1 in lib._cards
    finally:
        for widget in (lib, p1, p2):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        registry.register_color_groups([])


def test_foreign_color_group_in_saved_layout_is_safely_pruned():
    from ui.panels import store as panel_store, tree

    raw = {
        "version": 1,
        "seed": "stack",
        "root": {
            "kind": "split",
            "orientation": "vertical",
            "children": [
                {"kind": "leaf", "panel": "history"},
                {"kind": "leaf", "panel": "color_group.missing_from_other_pc"},
            ],
            "sizes": [],
            "resizable": False,
        },
    }
    registry.register_color_groups([])
    parsed = panel_store.parse_optional(raw, "stack", strict=False)
    assert parsed is not None
    assert parsed.panels() == ("history",)
    assert isinstance(parsed, tree.Leaf)


# ───────────────────────── widget UX & focus safety ─────────────────────────


def test_widget_inline_create_rename_fixed_height_and_undo():
    _app()
    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
    store = cg.ColorGroupsStore()
    widget = ColorGroupsWidget(store, host)
    widget.resize(240, 120)
    widget.configure(cols=6, rows=2, style="dropdown", allow_duplicates=False)
    widget.apply_theme("#2d2d2d", "#555555", "#eeeeee", scale=1.0)
    widget.show()

    # Fixed height stays identical when switching between tiny and large groups.
    h_empty = widget.height()
    g_small = store.create_group("少色")
    store.add_color(g_small["id"], {"rgb": [255, 0, 0]})
    h_small = widget.height()

    g_big = store.create_group("多色")
    for i in range(20):
        store.add_color(g_big["id"], {"rgb": [i * 10, 80, 160]})
    h_big = widget.height()
    assert h_empty == h_small == h_big

    # Host window's WS_EX_NOACTIVATE / WA_ShowWithoutActivating stays untouched
    # and creating a group does NOT force-open a blocking rename popup.
    created = widget.create_group_interactive(anchor=QPoint(100, 100))
    assert created is not None
    assert widget._popup is None
    assert host.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is True

    # Double-click rename opens _NamePopup with explicit ✓/✕ buttons and
    # closes cleanly on commit (Enter / ✓ / outside click) or cancel (Esc / ✕).
    widget._open_rename_group_popup(created["id"], anchor=QPoint(100, 100))
    assert isinstance(widget._popup, _NamePopup)
    popup = widget._popup
    assert popup._btn_ok.isVisible() or popup._btn_ok.text() == "✓"
    popup._edit.setText("皮肤阴影")
    popup._btn_ok.click()
    assert popup._done is True
    assert cg.find_group(store.groups, created["id"])["name"] == "皮肤阴影"

    # Picking emits high-precision source entry.
    picked = []
    widget.color_picked.connect(picked.append)
    store.add_color(created["id"], {"rgb": [12, 34, 56], "s": "oklch", "v": [0.22, 0.08, 250.0]})
    store.set_active_group(created["id"])
    widget._on_swatch_clicked(created["id"], 0)
    assert picked and picked[0]["s"] == "oklch"

    # Deleting a non-empty group shows inline undo bar and restores cleanly.
    widget._delete_group_with_undo(created["id"])
    assert cg.find_group(store.groups, created["id"]) is None
    assert widget._undo_bar.isHidden() is False
    widget._on_undo_clicked()
    assert cg.find_group(store.groups, created["id"])["name"] == "皮肤阴影"
    assert widget._undo_bar.isHidden() is True

    # Tabs mode switching and translucent theme paint cleanly.
    widget.configure(style="tabs")
    widget.apply_theme(QColor(45, 45, 45, 0), "#555555", "#eeeeee", scale=1.0)
    widget.repaint()
    host.close()


def test_context_menu_writes_store_even_when_panel_hidden():
    _app()
    store = cg.ColorGroupsStore()
    existing = store.create_group("角色A")
    fake_host = SimpleNamespace(
        color_groups_store=store,
        cfg={"colorGroupsAllowDuplicates": False},
        _color_source_store={},
    )
    menu = QMenu()
    prec = Color.from_space("oklch", (0.75, 0.12, 40.0))
    populate_add_to_group_menu(menu, fake_host, QColor(220, 140, 110), precise_color=prec)

    sub = menu.actions()[-1].menu()
    assert sub is not None
    # Trigger adding to the existing group.
    sub.actions()[0].trigger()
    saved = cg.find_group(store.groups, existing["id"])["colors"][0]
    assert saved["rgb"] == [220, 140, 110]
    assert saved["s"] == "oklch"

    # Trigger "New group & add…".
    sub.actions()[-1].trigger()
    assert len(store.groups) == 2
    assert store.groups[1]["colors"][0]["rgb"] == [220, 140, 110]


def test_empty_spacers_allowed_ignored_on_click_and_replaceable():
    _app()
    store = cg.ColorGroupsStore()
    grp = store.create_group("带分隔线")
    store.add_color(grp["id"], {"rgb": [255, 0, 0]})
    pos1 = store.insert_spacer(grp["id"])
    pos2 = store.insert_spacer(grp["id"])
    assert pos1 == 1 and pos2 == 2
    assert len(store.groups[0]["colors"]) == 3

    widget = ColorGroupsWidget(store)
    picked = []
    widget.color_picked.connect(picked.append)
    # Clicking a spacer never picks black or changes active brush color.
    widget._on_swatch_clicked(grp["id"], 1)
    assert picked == []
    assert cg.format_entry_hex({"empty": True}) == ""

    # Replacing a spacer turns it into a real color.
    store.replace_color(grp["id"], 1, {"rgb": [0, 128, 255]})
    widget._on_swatch_clicked(grp["id"], 1)
    assert picked == [{"rgb": [0, 128, 255]}]


def test_stacked_mode_shows_all_groups_and_manager_reorders_and_renames():
    _app()
    from ui.workspace_color_groups import ColorGroupsManagerWidget

    store = cg.ColorGroupsStore()
    g1 = store.create_group("肤色")
    g2 = store.create_group("发色")
    store.add_color(g1["id"], {"rgb": [243, 210, 193]})
    store.add_color(g2["id"], {"rgb": [42, 68, 120]})

    widget = ColorGroupsWidget(store)
    widget.resize(260, 160)
    widget.configure(cols=6, rows=4, style="stack")
    widget.show()
    # Both group headers are visible simultaneously in stacked mode.
    visible_hdrs = [h for h in widget._grid._headers if h.isVisible()]
    assert len(visible_hdrs) == 2
    assert [h._name for h in visible_hdrs] == ["肤色", "发色"]

    # Theme accent and border radius propagate cleanly (no hardcoded blue).
    widget.apply_theme("#23252a", "#4a4e57", "#e8eaed", scale=1.0, accent="#e07a5f", radius=3)
    assert widget._accent.name() == "#e07a5f"
    assert widget._radius == 3

    # Move group via store (same action triggered by ↑ / ↓ in Edit Workspace).
    assert store.move_group(g2["id"], -1) is True
    visible_hdrs = [h for h in widget._grid._headers if h.isVisible()]
    assert [h._name for h in visible_hdrs] == ["发色", "肤色"]

    # Manager widget builds visual cards with live swatch strips and supports inline rename.
    fake_sidebar = SimpleNamespace(_parent=SimpleNamespace(color_groups_store=store, cfg={"ui-theme": "gray"}))
    mgr = ColorGroupsManagerWidget(fake_sidebar)
    assert len(mgr._cards) == 2
    card = mgr._cards[0]
    card.start_rename()
    card._edit.setText("冷调发色")
    card._commit_rename()
    assert store.groups[0]["name"] == "冷调发色"


def test_history_lazy_row_pool_and_high_row_count():
    _app()
    from ui.color_history import MAX_COLS, MAX_ROWS, ColorHistoryWidget

    hist = ColorHistoryWidget()
    assert len(hist._cells) == 2 * MAX_COLS  # default 2 rows only
    hist.configure(24, MAX_ROWS)
    assert len(hist._cells) == MAX_ROWS * MAX_COLS
    assert hist._rows == 48 and hist._cols == 24


def test_group_header_hit_zones_for_rename_and_collapse():
    _app()
    from PyQt6.QtCore import QEvent, QPointF
    from PyQt6.QtGui import QMouseEvent
    from ui.color_groups import _GroupHeaderLabel

    hdr = _GroupHeaderLabel()
    hdr.resize(220, 20)
    hdr.configure(
        "grp_1",
        "肤色",
        5,
        collapsed=False,
        text=QColor("#222222"),
        border=QColor("#888888"),
        accent=QColor("#5a94e2"),
        header_bg=QColor("#f0f0f0"),
        scale=1.0,
    )
    _, _, _, hit = hdr._compute_text_layout()
    assert hit.left() == 15.0 and hit.width() > 0

    toggled: list[str] = []
    renamed: list[str] = []
    hdr.toggle_collapse.connect(toggled.append)
    hdr.rename_requested.connect(lambda gid, _pos: renamed.append(gid))

    def _send(kind: QEvent.Type, x: float, y: float = 10.0) -> None:
        ev = QMouseEvent(
            kind,
            QPointF(x, y),
            QPointF(x, y),
            Qt.MouseButton.LeftButton if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        if kind == QEvent.Type.MouseMove:
            hdr.mouseMoveEvent(ev)
        elif kind == QEvent.Type.MouseButtonPress:
            hdr.mousePressEvent(ev)
        elif kind == QEvent.Type.MouseButtonDblClick:
            hdr.mouseDoubleClickEvent(ev)

    text_mid_x = hit.left() + hit.width() / 2.0
    blank_x = hit.right() + 20.0
    arrow_x = 8.0

    # Cursor feedback matches hit zones.
    _send(QEvent.Type.MouseMove, arrow_x)
    assert hdr.cursor().shape() == Qt.CursorShape.PointingHandCursor
    _send(QEvent.Type.MouseMove, text_mid_x)
    assert hdr.cursor().shape() == Qt.CursorShape.IBeamCursor
    _send(QEvent.Type.MouseMove, blank_x)
    assert hdr.cursor().shape() == Qt.CursorShape.PointingHandCursor

    # Click & double-click on arrow -> collapse toggle only, never rename.
    _send(QEvent.Type.MouseButtonPress, arrow_x)
    _send(QEvent.Type.MouseButtonDblClick, arrow_x)
    assert toggled == ["grp_1", "grp_1"]
    assert renamed == []

    # Click & double-click on blank space after text -> collapse toggle only, never rename.
    toggled.clear()
    _send(QEvent.Type.MouseButtonPress, blank_x)
    _send(QEvent.Type.MouseButtonDblClick, blank_x)
    assert toggled == ["grp_1", "grp_1"]
    assert renamed == []

    # Click on text does NOT collapse; double-click on text triggers rename only.
    toggled.clear()
    _send(QEvent.Type.MouseButtonPress, text_mid_x)
    assert toggled == []
    _send(QEvent.Type.MouseButtonDblClick, text_mid_x)
    assert toggled == []
    assert renamed == ["grp_1"]


def test_color_group_panel_emits_height_changed_on_expand_and_collapse():
    _app()
    from ui.color_group_panel import ColorGroupPanel

    store = cg.ColorGroupsStore()
    grp = store.create_group("折叠测试")
    store.set_group_option(grp["id"], cols=10, rows=2)
    panel = ColorGroupPanel(store, grp["id"])
    panel.resize(240, 80)

    seen: list[int] = []
    panel.height_changed.connect(seen.append)

    store.toggle_collapsed(grp["id"])
    assert len(seen) == 1
    collapsed_h = seen[-1]

    store.toggle_collapsed(grp["id"])
    assert len(seen) == 2
    assert seen[-1] > collapsed_h

    # Row change also emits the new height.
    store.set_group_option(grp["id"], rows=4)
    assert len(seen) == 3
    assert seen[-1] > seen[1]


def test_workspace_color_group_previews_paint_all_border_styles(monkeypatch):
    import sys

    _app()
    from ui.workspace_color_groups import (
        ColorGroupsLayoutPreview,
        _MiniSwatchStrip,
        _SingleGroupPreview,
    )
    from ui.workspace_theme import workspace_theme

    caught: list[BaseException] = []
    orig_hook = sys.excepthook

    def _capture(exc_type, exc_value, exc_tb):
        caught.append(exc_value)
        orig_hook(exc_type, exc_value, exc_tb)

    monkeypatch.setattr(sys, "excepthook", _capture)

    store = cg.ColorGroupsStore()
    grp = store.create_group("主题预览")
    store.add_color(grp["id"], {"rgb": [255, 80, 40]})
    store.add_color(grp["id"], {"rgb": [40, 140, 255]})
    store.insert_spacer(grp["id"], 1)
    store.set_group_option(grp["id"], showTitle=True)

    class _StubSidebar:
        _parent = None

    sidebar = _StubSidebar()
    base_pal = workspace_theme(None)
    entries = list(store.get_group(grp["id"])["colors"])

    for style in ("default", "ps", "sai", "csp"):
        strip = _MiniSwatchStrip(entries, dict(base_pal, border_style=style))
        strip.resize(160, 14)
        strip.grab()
        strip.deleteLater()

        layout_prev = ColorGroupsLayoutPreview(sidebar, store)
        layout_prev._palette = dict(layout_prev._palette, border_style=style)
        layout_prev.resize(260, 140)
        layout_prev.grab()
        layout_prev.deleteLater()

        single_prev = _SingleGroupPreview(sidebar, store, grp["id"])
        single_prev._palette = dict(single_prev._palette, border_style=style)
        single_prev.resize(260, 140)
        single_prev.grab()
        single_prev.deleteLater()

    assert caught == []


def test_swatch_context_menu_builds_rename_action_without_name_error(monkeypatch):
    _app()
    from PyQt6.QtCore import QPoint
    from PyQt6.QtWidgets import QMenu

    from core import i18n
    from ui.color_groups import ColorGroupsWidget

    store = cg.ColorGroupsStore()
    grp = store.create_group("右键测试")
    store.add_color(grp["id"], {"rgb": [255, 80, 40]})
    widget = ColorGroupsWidget(store)

    calls: list[tuple[str, int, QPoint]] = []
    monkeypatch.setattr(
        widget,
        "_open_rename_color_popup",
        lambda gid, idx, pos: calls.append((gid, idx, pos)),
    )

    target_text = i18n.tr("编辑名称")

    def _fake_exec(self, *_args, **_kwargs):
        for act in self.actions():
            if act.text() == target_text:
                act.trigger()
                break
        return None

    monkeypatch.setattr(QMenu, "exec", _fake_exec)

    widget._on_swatch_context_menu(grp["id"], 0, QPoint(10, 20))
    assert calls == [(grp["id"], 0, QPoint(10, 20))]
    widget.deleteLater()


_UNMOUNTED_COLOR_GROUP_SCENARIO = r'''
import os
import tempfile
from unittest.mock import patch

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from core import config
from core.color_groups import ColorGroupsStore
from ui.main_window import MainWindow
from ui.panels import flip, registry


def assert_no_stray_sliders_children(w, label):
    strays = []
    for child in w.sliders_container.children():
        if hasattr(child, "isVisible") and child is not w.panel_host:
            if child.isVisible() or not child.isHidden():
                strays.append((type(child).__name__, child.objectName(), child.isVisible(), child.isHidden(), child.geometry()))
    assert not strays, f"{label}: stray sliders_container children: {strays}"


def run_case(fn):
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["APPDATA"] = tmp
        fn()


def teardown(app, w):
    for t in w.findChildren(QTimer):
        t.stop()
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)


app = QApplication([])
patches = (
    patch("core.memory_sync.MemorySyncThread.start"),
    patch("core.global_hotkeys.bind_hotkey"),
    patch("core.global_hotkeys.bind_mouse_hotkey"),
    patch("core.global_hotkeys.unbind_all"),
)


def case_hidden_and_wheel_switch():
    cfg = config.default_hotkey_config()
    cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, showSlidersHistory=True)
    config.save_hotkey_config(cfg)
    store = ColorGroupsStore(path=config.get_color_groups_path())
    grp = store.create_group_with_colors("Hidden", [{"rgb": [25, 165, 25]}])
    gid = grp["id"]
    pid = registry.color_group_panel_id(gid)
    store.set_group_option(gid, visible=False)
    with patches[0], patches[1], patches[2], patches[3]:
        w = MainWindow()
        w.show()
        app.processEvents()
        cg = w.color_group_panels[gid]
        assert cg.isVisible() is False and cg.isHidden() is True
        assert_no_stray_sliders_children(w, "hidden startup")

        ed = w.open_workspace()
        app.processEvents()
        assert w.workspace_hide("wheel.hsv")
        assert w.workspace_toggle("wheel.vhsv")
        app.processEvents()
        assert cg.isVisible() is False and cg.isHidden() is True
        assert_no_stray_sliders_children(w, "hidden after wheel switch")
        ed.done.click()
        app.processEvents()
        assert cg.isVisible() is False and cg.isHidden() is True
        assert_no_stray_sliders_children(w, "hidden after done")

        assert w.workspace_toggle(pid)
        app.processEvents()
        assert w.panel_host.widget_for(pid) is cg
        assert cg.isVisible() is True

        assert w.workspace_hide(pid)
        app.processEvents()
        assert cg.isVisible() is False and cg.isHidden() is True
        assert_no_stray_sliders_children(w, "hidden after toggle off")
        teardown(app, w)


def case_flip_masked_startup():
    cfg = config.default_hotkey_config()
    cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, showSlidersHistory=True)
    store = ColorGroupsStore(path=config.get_color_groups_path())
    grp = store.create_group_with_colors("Flip", [{"rgb": [25, 165, 25]}])
    gid = grp["id"]
    pid = registry.color_group_panel_id(gid)
    registry.register_color_groups(store.groups)
    fg = [{"name": "G1", "front": ["history"], "back": [pid], "flipped": False}]
    assert flip.valid_groups(fg)
    cfg[flip.KEY] = fg
    config.save_hotkey_config(cfg)
    with patches[0], patches[1], patches[2], patches[3]:
        w = MainWindow()
        w.show()
        app.processEvents()
        cg = w.color_group_panels[gid]
        assert cg.isVisible() is False and cg.isHidden() is True
        assert_no_stray_sliders_children(w, "flip-masked startup")

        w.workspace_flip(0)
        app.processEvents()
        assert w.panel_host.widget_for(pid) is cg
        assert cg.isVisible() is True

        w.workspace_flip(0)
        app.processEvents()
        assert cg.isVisible() is False and cg.isHidden() is True
        assert_no_stray_sliders_children(w, "flip-masked back")
        teardown(app, w)


def case_visible_startup():
    cfg = config.default_hotkey_config()
    cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, showSlidersHistory=True)
    config.save_hotkey_config(cfg)
    store = ColorGroupsStore(path=config.get_color_groups_path())
    grp = store.create_group_with_colors("Visible", [{"rgb": [25, 165, 25]}])
    gid = grp["id"]
    pid = registry.color_group_panel_id(gid)
    with patches[0], patches[1], patches[2], patches[3]:
        w = MainWindow()
        w.show()
        app.processEvents()
        cg = w.color_group_panels[gid]
        assert w.panel_host.widget_for(pid) is cg
        assert cg.isVisible() is True
        assert_no_stray_sliders_children(w, "visible startup")
        teardown(app, w)


def case_floating_startup():
    cfg = config.default_hotkey_config()
    cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, showSlidersHistory=True)
    store = ColorGroupsStore(path=config.get_color_groups_path())
    grp = store.create_group_with_colors("Float", [{"rgb": [25, 165, 25]}])
    gid = grp["id"]
    pid = registry.color_group_panel_id(gid)
    cfg["floatingPanels"] = {pid: [50, 50, 220, 120]}
    config.save_hotkey_config(cfg)
    with patches[0], patches[1], patches[2], patches[3]:
        w = MainWindow()
        w.show()
        app.processEvents()
        cg = w.color_group_panels[gid]
        win = w.floating_windows().get(pid)
        assert win is not None
        assert win.isVisible() is True
        assert win.panel_host.widget_for(pid) is cg
        assert cg.isVisible() is True
        assert cg.parentWidget() is not w.sliders_container
        assert_no_stray_sliders_children(w, "floating startup")
        win.hide()
        teardown(app, w)


for case in (
    case_hidden_and_wheel_switch,
    case_flip_masked_startup,
    case_visible_startup,
    case_floating_startup,
):
    run_case(case)
'''


def test_unmounted_color_group_panel_never_peeks_under_history(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    result = subprocess.run(
        [sys.executable, "-B", "-c", _UNMOUNTED_COLOR_GROUP_SCENARIO],
        cwd=Path(__file__).resolve().parents[1],
        env=dict(
            os.environ,
            QT_QPA_PLATFORM="offscreen",
            APPDATA=str(tmp_path),
            PYTHONIOENCODING="utf-8",
        ),
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-3000:]
