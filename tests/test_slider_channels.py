"""Per-channel slider visibility: config/codec, layout alignment, color sync, and editor UI."""

import os
from copy import deepcopy

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication, QSplitter, QTabWidget, QVBoxLayout, QWidget

from core import config
from core.color_modules import (
    SLIDER_CHANNELS,
    SLIDER_CHANNELS_KEY,
    clean_slider_channels,
    restore_slider_channels,
    set_slider_channel_visible,
    slider_channel_visibility,
    snapshot_slider_channels,
)
from tests.test_workspace_drop import _run
from ui.panels import layout_codec, registry, tree
from ui.panels.host import PanelHost
from ui.workspace_library import _preview


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


# ── 1. Config & Codec Compatibility ───────────────────────────────────────


def test_clean_and_toggle_slider_channels_enforce_at_least_one_visible():
    cfg = {}
    assert slider_channel_visibility(cfg, "HSV") == {
        "H_hsv": True, "S_hsv": True, "V_hsv": True,
    }
    assert set_slider_channel_visible(cfg, "sliders.hsv", "H_hsv", False)
    assert set_slider_channel_visible(cfg, "HSV", "S_hsv", False)
    assert cfg == {SLIDER_CHANNELS_KEY: {"sliders.hsv": {"H_hsv": False, "S_hsv": False}}}
    # Refuses to hide the last visible channel.
    assert not set_slider_channel_visible(cfg, "sliders.hsv", "V_hsv", False)
    assert slider_channel_visibility(cfg, "sliders.hsv") == {
        "H_hsv": False, "S_hsv": False, "V_hsv": True,
    }
    # Re-showing all channels removes the sparse key completely.
    assert set_slider_channel_visible(cfg, "sliders.hsv", "H_hsv", True)
    assert set_slider_channel_visible(cfg, "sliders.hsv", "S_hsv", True)
    assert SLIDER_CHANNELS_KEY not in cfg


def test_clean_slider_channels_drops_invalid_and_all_hidden_entries():
    raw = {
        "sliders.rgb": {"R": False, "G": False, "B": False},  # invalid: 0 visible
        "sliders.hsv": {"H_hsv": False, "S_hsv": True, "bogus": False, "V_hsv": "no"},
        "sliders.unknown": {"R": False},
        "sliders.oklch": {"C_oklch": False},
    }
    assert clean_slider_channels(raw) == {
        "sliders.hsv": {"H_hsv": False},
        "sliders.oklch": {"C_oklch": False},
    }


def test_config_sanitize_and_import_export_preserve_slider_channels():
    cfg = config.default_hotkey_config()
    cfg[SLIDER_CHANNELS_KEY] = {
        "sliders.hsv": {"H_hsv": False, "S_hsv": True},
        "sliders.rgb": {"R": False, "G": False, "B": False},
    }
    exported = config.export_settings(cfg)
    imported = config.import_settings(exported)
    assert imported[SLIDER_CHANNELS_KEY] == {"sliders.hsv": {"H_hsv": False}}


def test_layout_codec_round_trips_and_validates_slider_channels():
    base_cfg = config.default_hotkey_config()
    legacy_snap = layout_codec.capture(base_cfg)
    assert SLIDER_CHANNELS_KEY not in legacy_snap
    assert layout_codec.valid_snapshot(legacy_snap)

    cfg = deepcopy(base_cfg)
    assert set_slider_channel_visible(cfg, "sliders.hsv", "H_hsv", False)
    assert set_slider_channel_visible(cfg, "sliders.hsl", "L_hsl", False)
    snap = layout_codec.capture(cfg)
    assert snap[SLIDER_CHANNELS_KEY] == {
        "sliders.hsv": {"H_hsv": False},
        "sliders.hsl": {"L_hsl": False},
    }
    assert layout_codec.valid_snapshot(snap)
    assert layout_codec.layout_signature(snap) != layout_codec.layout_signature(legacy_snap)

    encoded = layout_codec.encode_preset("Compact Sliders", snap)
    name, decoded = layout_codec.decode_preset(encoded)
    assert name == "Compact Sliders" and decoded == snap

    # Restoring a legacy preset clears sliderChannels back to all-visible.
    restored_cfg = deepcopy(cfg)
    layout_codec.restore(restored_cfg, legacy_snap)
    assert SLIDER_CHANNELS_KEY not in restored_cfg

    # Strict rejection of all-3-hidden or bogus channels.
    bad_all_hidden = deepcopy(snap)
    bad_all_hidden[SLIDER_CHANNELS_KEY] = {
        "sliders.hsv": {"H_hsv": False, "S_hsv": False, "V_hsv": False},
    }
    assert not layout_codec.valid_snapshot(bad_all_hidden)

    bad_channel = deepcopy(snap)
    bad_channel[SLIDER_CHANNELS_KEY] = {"sliders.hsv": {"R": False}}
    assert not layout_codec.valid_snapshot(bad_channel)

    # Non-canonical sparse forms (empty dict, empty group, explicit True) must be rejected.
    for non_canonical in (
        {},
        {"sliders.hsv": {}},
        {"sliders.hsv": {"H_hsv": True}},
        {"sliders.hsv": {"H_hsv": False, "S_hsv": True}},
    ):
        bad_snap = deepcopy(snap)
        bad_snap[SLIDER_CHANNELS_KEY] = non_canonical
        assert not layout_codec.valid_snapshot(bad_snap)

    # Float snapshot validation requires channel keys to belong to members and be canonical.
    float_snap = {
        "tree": tree.Leaf("sliders.hsv").to_json(),
        "tabs": False,
        "spacing": 8,
        "groups": [],
        "onTop": True,
        SLIDER_CHANNELS_KEY: {"sliders.hsv": {"H_hsv": False}},
    }
    assert layout_codec.valid_float_snapshot(float_snap)
    bad_float = deepcopy(float_snap)
    bad_float[SLIDER_CHANNELS_KEY] = {"sliders.rgb": {"R": False}}
    assert not layout_codec.valid_float_snapshot(bad_float)
    bad_float_true = deepcopy(float_snap)
    bad_float_true[SLIDER_CHANNELS_KEY] = {"sliders.hsv": {"H_hsv": True}}
    assert not layout_codec.valid_float_snapshot(bad_float_true)


def test_snapshot_and_restore_slider_channels_scope():
    cfg = {}
    set_slider_channel_visible(cfg, "sliders.hsv", "H_hsv", False)
    set_slider_channel_visible(cfg, "sliders.oklch", "C_oklch", False)
    snap = snapshot_slider_channels(cfg, ["sliders.hsv", "sliders.rgb"])
    assert snap == {"sliders.hsv": {"H_hsv": False}, "sliders.rgb": {}}

    set_slider_channel_visible(cfg, "sliders.hsv", "H_hsv", True)
    set_slider_channel_visible(cfg, "sliders.rgb", "R", False)
    changed = restore_slider_channels(cfg, snap)
    assert changed == {"sliders.hsv", "sliders.rgb"}
    # Unclaimed sliders.oklch remains untouched.
    assert cfg[SLIDER_CHANNELS_KEY] == {
        "sliders.hsv": {"H_hsv": False},
        "sliders.oklch": {"C_oklch": False},
    }


# ── 2. Library Card Preview Reflects Hidden Channels ──────────────────────


def test_library_preview_reflects_hidden_slider_channels(qapp):
    def render(cfg):
        img = QImage(128, 72, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        _preview(p, "sliders.hsv", QColor("white"), QColor("gray"), cfg=cfg)
        p.end()
        return img

    full = render({})
    hidden_cfg = {SLIDER_CHANNELS_KEY: {"sliders.hsv": {"H_hsv": False, "S_hsv": False}}}
    trimmed = render(hidden_cfg)
    assert full != trimmed
    # Row 0 (y=16, H_hsv) was dimmed; row 2 (y=56, V_hsv) stayed vivid.
    assert full.pixelColor(64, 16).alpha() > trimmed.pixelColor(64, 16).alpha()
    assert full.pixelColor(64, 56) == trimmed.pixelColor(64, 56)


# ── 3. Tight-Wrap Top Alignment in PanelHost (Split & Tabs) ───────────────


def test_panel_host_top_aligns_short_panel_in_horizontal_split_and_tabs(qapp):
    def make_panel(height):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        child = QWidget(w)
        child.setFixedHeight(height)
        lay.addWidget(child)
        return w

    # (a) Horizontal QSplitter (side-by-side): 1-row slider next to 3-row slider
    short_a, tall_a = make_panel(24), make_panel(96)
    panels_a = {"sliders.hsv": short_a, "sliders.oklch": tall_a}
    host_a = PanelHost(panels_a.get)
    host_a.resize(360, 140)
    host_a.set_tree(tree.Split(
        tree.HORIZONTAL,
        (tree.Leaf("sliders.hsv"), tree.Leaf("sliders.oklch")),
        (0.5, 0.5),
        resizable=True,
    ))
    host_a.show()
    qapp.processEvents()
    assert host_a.findChildren(QSplitter)
    assert short_a.height() <= 30 < tall_a.height()
    assert short_a.geometry().y() == 0
    host_a.close()

    # (b) Horizontal non-resizable stack (equal-width slider row)
    short_b, tall_b = make_panel(24), make_panel(96)
    panels_b = {"sliders.hsv": short_b, "sliders.oklch": tall_b}
    host_b = PanelHost(panels_b.get)
    host_b.resize(360, 140)
    host_b.set_tree(tree.Split(
        tree.HORIZONTAL,
        (tree.Leaf("sliders.hsv"), tree.Leaf("sliders.oklch")),
        (),
        resizable=False,
    ))
    host_b.show()
    qapp.processEvents()
    assert short_b.height() <= 30 < tall_b.height()
    assert short_b.geometry().y() == 0
    host_b.close()

    # (c) Tabs: 1-row slider page alongside 3-row slider page
    short_c, tall_c = make_panel(24), make_panel(96)
    panels_c = {"sliders.hsv": short_c, "sliders.oklch": tall_c}
    host_c = PanelHost(panels_c.get)
    host_c.resize(260, 160)
    host_c.set_tree(tree.Tabs((), 0, (("sliders.hsv",), ("sliders.oklch",))))
    host_c.show()
    qapp.processEvents()
    tabs = host_c.findChildren(QTabWidget)[0]
    assert tabs.currentIndex() == 0
    assert short_c.height() <= 30
    assert short_c.geometry().y() == 0
    host_c.close()


# ── 4. End-to-End Main & Float Editor, PS Style, Color Sync & Presets ─────


def test_main_workspace_slider_channel_preview_height_ps_and_undo(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtTest import QTest
    from core import i18n
    from core.color_modules import SLIDER_CHANNELS_KEY

    w.workspace_customize('sliders.hsv')
    settle()
    page = editor.pages.currentWidget()
    preview = page.slider_preview
    assert tuple(preview.spots) == ('H_hsv', 'S_hsv', 'V_hsv')
    assert page.horizontalScrollBar().maximum() == 0

    h_full = w.slider_containers['HSV'].sizeHint().height()
    win_h_full = w.height()

    # Hide H and S via clickable preview hotspots.
    QTest.mouseClick(preview.spots['H_hsv'], Qt.MouseButton.LeftButton)
    settle()
    h_two = w.slider_containers['HSV'].sizeHint().height()
    assert w.slider_widgets['H_hsv'][0].isHidden()
    assert w.slider_labels['H_hsv'].isHidden()
    assert not w.slider_widgets['S_hsv'][0].isHidden()
    assert not preview.spots['H_hsv'].isChecked()
    assert h_two < h_full

    QTest.mouseClick(preview.spots['S_hsv'], Qt.MouseButton.LeftButton)
    settle()
    h_one = w.slider_containers['HSV'].sizeHint().height()
    assert w.slider_widgets['S_hsv'][0].isHidden()
    assert h_one < h_two
    assert w.height() < win_h_full

    # Last visible channel (V_hsv) cannot be hidden.
    QTest.mouseClick(preview.spots['V_hsv'], Qt.MouseButton.LeftButton)
    settle()
    assert not w.slider_widgets['V_hsv'][0].isHidden()
    assert preview.spots['V_hsv'].isChecked()
    assert preview._locked_channel == 'V_hsv'

    # PS slider style must not resurrect hidden channels' unit_label or inflate height.
    w.cfg['sliderStyle'] = 'ps'
    w.apply_theme()
    settle()
    assert w.slider_widgets['H_hsv'][1].unit_label.isHidden()
    assert w.slider_widgets['S_hsv'][1].unit_label.isHidden()
    assert not w.slider_widgets['V_hsv'][1].unit_label.isHidden()
    assert preview._channel_letter('V_hsv') == 'B'
    h_one_ps = w.slider_containers['HSV'].sizeHint().height()

    # Re-showing S_hsv under PS style immediately shows its unit_label too.
    QTest.mouseClick(preview.spots['S_hsv'], Qt.MouseButton.LeftButton)
    settle()
    assert not w.slider_widgets['S_hsv'][0].isHidden()
    assert not w.slider_widgets['S_hsv'][1].unit_label.isHidden()
    assert w.slider_containers['HSV'].sizeHint().height() > h_one_ps

    # Language toggle updates tooltips/labels cleanly without horizontal overflow.
    for lang in ('en', 'zh'):
        i18n.set_language(lang)
        w.retranslate()
        settle()
        assert page.horizontalScrollBar().maximum() == 0

    # Undo & Redo & Cancel restore exact visibility and config.
    editor.undo.click()
    settle()
    assert w.slider_widgets['S_hsv'][0].isHidden()
    editor.redo.click()
    settle()
    assert not w.slider_widgets['S_hsv'][0].isHidden()
    editor.cancel.click()
    settle()
    assert SLIDER_CHANNELS_KEY not in w.cfg
    assert all(not w.slider_widgets[c][0].isHidden() for c in ('H_hsv', 'S_hsv', 'V_hsv'))
''')


def test_hidden_channel_preserves_color_math_and_flushes_gradients_on_reshow(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtGui import QColor

    # Enable RGB and set a known color.
    w.workspace_toggle('sliders.rgb')
    settle()
    c0 = w.color_state.set_from('rgb', (120, 80, 200))
    w._project_color(c0, source='test')
    settle()

    # Hide R and G, leaving only B visible.
    assert w.workspace_set_slider_channel('sliders.rgb', 'R', False)
    assert w.workspace_set_slider_channel('sliders.rgb', 'G', False)
    settle()
    r_grad_before = list(w.slider_widgets['R'][0]._cached_colors)

    # Drag B from 200 -> 40; hidden R and G values must stay preserved (120, 80).
    w.slider_widgets['B'][0].setValue(40)
    w._on_channel_slider_changed('RGB', 'B')
    settle()
    assert w.current_rgb == (120, 80, 40)
    # Hidden R gradient was skipped and marked dirty.
    assert 'R' in w._dirty_slider_channels()
    assert list(w.slider_widgets['R'][0]._cached_colors) == r_grad_before

    # Re-showing R flushes its gradient immediately to match (0..255, 80, 40).
    assert w.workspace_set_slider_channel('sliders.rgb', 'R', True)
    settle()
    assert 'R' not in w._dirty_slider_channels()
    r_stops = w.slider_widgets['R'][0]._cached_colors
    assert r_stops[0][1] == QColor(0, 80, 40)
    assert r_stops[-1][1] == QColor(255, 80, 40)

    # OKLCh: hide C_oklch, switch to absolute C range, re-show C_oklch -> gamut range & gradient refresh.
    assert w.workspace_set_slider_channel('sliders.oklch', 'C_oklch', False)
    settle()
    w.workspace_set_option('oklchChromaClipGamut', False)
    settle()
    assert w.cfg['oklchChromaClipGamut'] is False
    assert w.workspace_set_slider_channel('sliders.oklch', 'C_oklch', True)
    settle()
    c_slider = w.slider_widgets['C_oklch'][0]
    assert c_slider._gamut_min == 0 and c_slider._gamut_max is not None
    assert len(c_slider._cached_colors) >= 2
''')


def test_floating_slider_channel_editing_undo_and_independent_main_history(tmp_path):
    _run(tmp_path, r'''
    from PyQt6.QtTest import QTest
    from core.color_modules import SLIDER_CHANNELS_KEY

    # Open floating workspace and customize sliders.rgb (unlocked while main owns HSV/OKLCh).
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    local.library._cards['sliders.rgb'].edit.click()
    settle()

    f_page = local._float_slider
    assert f_page.slider_preview is not None
    assert tuple(f_page.slider_preview.spots) == ('R', 'G', 'B')
    h_before = win.height()

    QTest.mouseClick(f_page.slider_preview.spots['R'], Qt.MouseButton.LeftButton)
    QTest.mouseClick(f_page.slider_preview.spots['G'], Qt.MouseButton.LeftButton)
    settle()
    assert w.slider_widgets['R'][0].isHidden()
    assert w.slider_widgets['G'][0].isHidden()
    assert not w.slider_widgets['B'][0].isHidden()
    assert win.height() < h_before

    # Float snapshot carries sliderChannels; main Undo must not undo the float's edit.
    snap = local.session.workspace_float_snapshot()
    assert snap[SLIDER_CHANNELS_KEY] == {'sliders.rgb': {'R': False, 'G': False}}

    # Edit main HSV independently while float editor is open.
    w.workspace_customize('sliders.hsv')
    settle()
    QTest.mouseClick(editor.pages.currentWidget().slider_preview.spots['H_hsv'], Qt.MouseButton.LeftButton)
    settle()
    assert w.slider_widgets['H_hsv'][0].isHidden()

    # Undoing in main only restores HSV, leaving float's RGB intact.
    editor.undo.click()
    settle()
    assert not w.slider_widgets['H_hsv'][0].isHidden()
    assert w.slider_widgets['R'][0].isHidden()

    # Canceling float restores RGB channels without breaking main.
    local.cancel.click()
    settle()
    assert not w.slider_widgets['R'][0].isHidden()
    assert not w.slider_widgets['G'][0].isHidden()
    assert SLIDER_CHANNELS_KEY not in w.cfg
''')


def test_csp_box_tight_top_align_and_preset_persistence_e2e(tmp_path):
    _run(tmp_path, r'''
    from ui.panels import layout_codec, tree
    from core.color_modules import SLIDER_CHANNELS_KEY

    # Switch to CSP box border theme and exit edit mode to test non-edit tight top-alignment.
    w.cfg['sliderStyle'] = 'csp'
    w.apply_theme()
    settle()

    # Hide H and S in HSV (1 row), keep OKLCh at 3 rows.
    assert w.workspace_set_slider_channel('sliders.hsv', 'H_hsv', False)
    assert w.workspace_set_slider_channel('sliders.hsv', 'S_hsv', False)
    settle()

    # Save workspace snapshot for preset round-trip test.
    compact_snap = layout_codec.capture(w.cfg)
    assert compact_snap[SLIDER_CHANNELS_KEY] == {'sliders.hsv': {'H_hsv': False, 'S_hsv': False}}

    # Finish editing so panels mount raw (without PanelFrame) in PanelHost.
    editor.done.click()
    settle()
    assert not w.cfg['panelDrag']

    # Mount 1-row HSV next to 3-row OKLCh in a horizontal splitter.
    w.panel_host.set_tree(tree.Split(
        tree.HORIZONTAL,
        (tree.Leaf('sliders.hsv'), tree.Leaf('sliders.oklch')),
        (0.5, 0.5),
        resizable=True,
    ))
    settle()
    hsv_box = w.slider_containers['HSV']
    oklch_box = w.slider_containers['OKLCh']
    assert hsv_box.height() < oklch_box.height()
    assert hsv_box.geometry().y() == 0

    # Mount 1-row HSV and 3-row OKLCh in Tabs (HSV active).
    w.panel_host.set_tree(tree.Tabs((), 0, (('sliders.hsv',), ('sliders.oklch',))))
    settle()
    assert hsv_box.height() < oklch_box.sizeHint().height()
    assert hsv_box.geometry().y() == 0

    # Switching to a baseline preset restores all 3 channels; switching back re-hides them.
    base_snap = layout_codec.capture(config.default_hotkey_config())
    w.workspace_apply(base_snap)
    settle()
    assert SLIDER_CHANNELS_KEY not in w.cfg
    assert not w.slider_widgets['H_hsv'][0].isHidden()
    assert not w.slider_widgets['S_hsv'][0].isHidden()

    w.workspace_apply(compact_snap)
    settle()
    assert w.slider_widgets['H_hsv'][0].isHidden()
    assert w.slider_widgets['S_hsv'][0].isHidden()
    assert not w.slider_widgets['V_hsv'][0].isHidden()
''')


def test_panel_host_top_aligns_collapsed_tabs_and_mirrors_direct_hide(qapp):
    def make_panel(height):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        child = QWidget(w)
        child.setFixedHeight(height)
        lay.addWidget(child)
        return w

    short_p, hidden_tab_p, tall_p = make_panel(24), make_panel(96), make_panel(96)
    panels = {"sliders.hsv": short_p, "sliders.rgb": hidden_tab_p, "sliders.oklch": tall_p}
    host = PanelHost(panels.get)
    host.resize(360, 140)
    host.set_floating_panels({"sliders.rgb"}, remount=False)
    host.set_tree(tree.Split(
        tree.HORIZONTAL,
        (
            tree.Tabs((), 0, (("sliders.hsv",), ("sliders.rgb",))),
            tree.Leaf("sliders.oklch"),
        ),
        (0.5, 0.5),
        resizable=True,
    ))
    host.show()
    qapp.processEvents()

    splitter = host.findChildren(QSplitter)[0]
    assert short_p.height() <= 30 < tall_p.height()
    assert short_p.geometry().y() == 0

    # Hiding the wrapped raw panel directly collapses its splitter slot & handle.
    short_p.hide()
    qapp.processEvents()
    assert splitter.widget(0).isHidden()
    assert splitter.sizes()[0] == 0

    short_p.show()
    qapp.processEvents()
    assert not splitter.widget(0).isHidden()
    assert splitter.sizes()[0] > 0
    assert short_p.height() <= 30
    host.close()


def test_preset_thumbnail_reflects_hidden_slider_channels(qapp):
    from ui.workspace_presets import _thumbnail

    theme = {
        "bg": "#1e1e1e",
        "text": "#f0f0f0",
        "accent": "#4c8bf5",
    }
    base_cfg = config.default_hotkey_config()
    full_snap = layout_codec.capture(base_cfg)
    trimmed_cfg = deepcopy(base_cfg)
    assert set_slider_channel_visible(trimmed_cfg, "sliders.hsv", "H_hsv", False)
    assert set_slider_channel_visible(trimmed_cfg, "sliders.hsv", "S_hsv", False)
    trimmed_snap = layout_codec.capture(trimmed_cfg)

    full_img = _thumbnail(full_snap, theme).pixmap(120, 80).toImage()
    trimmed_img = _thumbnail(trimmed_snap, theme).pixmap(120, 80).toImage()
    assert full_img != trimmed_img


def test_ownership_guard_float_library_preview_and_preset_conflict(tmp_path):
    _run(tmp_path, r'''
    from copy import deepcopy
    from PyQt6.QtTest import QTest
    from core.color_modules import SLIDER_CHANNELS_KEY
    from ui.panels import layout_codec

    # 1. Open floating editor, add sliders.rgb, hide R -> FloatScope.cfg reflects it.
    win = w.create_floating_workspace()
    local = w.editor_for(win)
    local.library._cards['sliders.rgb'].edit.click()
    settle()
    QTest.mouseClick(local._float_slider.slider_preview.spots['R'], Qt.MouseButton.LeftButton)
    settle()
    assert local.library._main.cfg.get(SLIDER_CHANNELS_KEY) == {'sliders.rgb': {'R': False}}

    # 2. Main workspace_set_slider_channel must refuse panels owned by a float window.
    assert not w.workspace_set_slider_channel('sliders.rgb', 'G', False)
    assert not w.slider_widgets['G'][0].isHidden()

    # 3. Main preset changing sliderChannels for an active float panel finishes that float editor
    #    instead of polluting the float editor's undo stack.
    preset = layout_codec.capture(w.cfg)
    preset.pop(SLIDER_CHANNELS_KEY, None)
    assert w.editor_for(win) is local
    w.workspace_apply(preset)
    settle()
    assert w.editor_for(win) is None
    assert SLIDER_CHANNELS_KEY not in w.cfg
    assert not w.slider_widgets['R'][0].isHidden()
''')


def test_slider_channel_optimizations_and_ps_theme_tooltip_sync(tmp_path):
    _run(tmp_path, r'''
    from unittest.mock import patch
    from core.color_modules import SLIDER_CHANNELS_KEY

    # 1. PS sliderStyle switch via apply_theme updates V_hsv hotspot tooltip & accessibleName.
    w.workspace_customize('sliders.hsv')
    settle()
    preview = editor.pages.currentWidget().slider_preview
    assert 'V' in preview.spots['V_hsv'].accessibleName()
    w.cfg['sliderStyle'] = 'ps'
    preview.apply_theme()
    assert 'B' in preview.spots['V_hsv'].accessibleName()
    assert 'B' in preview.spots['V_hsv'].toolTip()

    # 2. SettingsSidebar._save_workspace pops empty sliderChannels instead of writing {}.
    w.cfg[SLIDER_CHANNELS_KEY] = {'sliders.hsv': {'H_hsv': False}}
    w.settings_sidebar._save_workspace(sliderChannels={})
    assert SLIDER_CHANNELS_KEY not in w.cfg

    # 3. on_interaction_finished must NOT force-update hidden channels, and re-showing C_oklch
    #    only recomputes OKLCh gradients once.
    w.workspace_toggle('sliders.rgb')
    settle()
    assert w.workspace_set_slider_channel('sliders.rgb', 'R', False)
    settle()
    r_before = list(w.slider_widgets['R'][0]._cached_colors)
    c1 = w.color_state.set_from('rgb', (40, 210, 90))
    w._project_color(c1, source='test')
    w.on_interaction_finished()
    settle()
    assert 'R' in w._dirty_slider_channels()
    assert list(w.slider_widgets['R'][0]._cached_colors) == r_before

    assert w.workspace_set_slider_channel('sliders.oklch', 'C_oklch', False)
    settle()
    with patch.object(w, '_update_oklch_slider_gradients', wraps=w._update_oklch_slider_gradients) as spy:
        assert w.workspace_set_slider_channel('sliders.oklch', 'C_oklch', True)
        settle()
        assert spy.call_count == 1
''')

