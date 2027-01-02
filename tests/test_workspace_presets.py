"""Workspace snapshots are independent of both the settings backup and live colors."""

import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QScrollArea,
    QToolButton,
)

from core import config, i18n
from ui.panels import store, tree
from ui.workspace_presets import (
    PresetsPage,
    _decode,
    _encode,
    available_presets,
    capture,
    preset_names,
    presets_by_id,
    restore,
)


def _layout():
    cfg = config.default_hotkey_config()
    cfg.update(
        slidersTabs=True, historyRows=4, mixerRowSpacing=7, mixerColorSpace="oklab",
        panelTopGap=0, showSlidersSwatchBar=True, orderSlidersMixer=1,
        orderSlidersRGB=9, wheelModuleTabs=["hsv", "lch"], hideHueRing=True,
        labVisualizerOrder=["oklab", "lab"], labViewShape="disc", svLockSpace="lch",
        pickerDocks={"left": store.dump(tree.Leaf("sliders.rgb"))},
        floatingWheelPageOptions={"wheel.lch": {"view": "lab", "buttons": False}},
    )
    store.save_into(cfg, tree.Tabs(("history", "mixer"), 1), "tabs")
    rect = (-200, 42, 280, 164)
    store.save_floating_into(cfg, {
        "history": store.FloatingState(rect, tree=tree.Tabs(("history", "mixer"))),
        "mixer": store.FloatingState(rect, group_id="history", user_resized=True),
    })
    return cfg


@pytest.mark.parametrize("old", ["hsv", "vhsv", "hls"])
def test_legacy_lock_mode_preserves_layout_and_uses_oklch(old):
    from ui.panels.layout_codec import valid_snapshot

    snapshot = capture(_layout()) | {"svLockSpace": old}
    assert valid_snapshot(snapshot)
    dst = {"svLockEnabled": True}
    restore(dst, snapshot)
    assert dst["svLockSpace"] == "oklch"
    assert dst["svLockEnabled"]
    assert dst["wheelModuleTabs"] == ["hsv", "lch"]


def test_round_trip_is_deep_and_limited_to_workspace():
    protected = {
        "panelDrag": True, "showTitleBar": False, "ui-theme": "white", "uiScale": 125,
        "pickKey": "P", "floatingWindowHotkeys": {"history": {"hideKey": "Q"}},
        "language": "zh", "openAtLogin": True, "lockWindowSize": True,
        "historyColors": [[1, 2, 3]], "mixerColors": [[[4, 5, 6], [7, 8, 9]]],
        "historyRecordOnStroke": True, "svLockEnabled": True, "syncSoftware": "ps",
        "workspaceByApp": {"ps": "builtin:minimal"},
        "workspaceHiddenBuiltins": ["builtin:compact"],
        "workspacePresets": {"saved": {}}, "showSlidersFuture": True,
    }
    src = _layout() | protected
    snap = capture(src)
    assert snap.keys().isdisjoint(protected)
    assert json.loads(json.dumps(snap)) == snap
    src["pickerDocks"].clear()
    src["floatingPanels"]["history"]["rect"][0] = 0
    src["wheelModuleTabs"].clear()
    dst = protected.copy()
    assert restore(dst, snap | dict.fromkeys(protected)) is None
    for key, value in protected.items():
        assert dst[key] is value
    original = _layout()
    for key in ("panelLayout", "pickerDocks", "floatingPanels", "floatingWheelPageOptions",
                "wheelModuleTabs", "labVisualizerOrder", "labViewShape", "hideHueRing", "svLockSpace",
                "slidersTabs", "historyRows", "mixerRowSpacing", "mixerColorSpace",
                "panelTopGap", "showSlidersSwatchBar", "orderSlidersMixer"):
        assert dst[key] == original[key]
    dst["panelLayout"]["root"]["items"].clear()
    dst["floatingWheelPageOptions"]["wheel.lch"].clear()
    assert snap == capture(original)


def test_picker_options_are_portable_and_strict():
    options = {'wheel.hsv': {'hideHueRing': True}, 'lab.visualizer': {'labViewShape': 'disc'}}
    snap = capture({'pickerOptions': options})
    cfg = {}
    restore(cfg, _decode(_encode('Local', snap))[1])
    assert cfg.get('pickerOptions') == options
    for invalid in ({'wheel.hsv': {'hideHueRing': 1}}, {'history': {'hideHueRing': True}},
                    {'lab.visualizer': {'labViewShape': 'bad'}}, {'wheel.hsv': {'labViewShape': 'disc'}}):
        with pytest.raises(ValueError):
            _encode('Invalid', dict(snap, pickerOptions=invalid))
    restore(cfg, capture({}))
    assert 'pickerOptions' not in cfg


def test_swatch_bar_width_roundtrip_and_legacy_preset():
    flags = {"showBackground": False, "showColorValueReadout": True}
    snap = capture({"swatchBarWideForeground": True, "swatchBarElements": flags})
    cfg = {}
    restore(cfg, _decode(_encode("Wide", snap))[1])
    assert cfg.get("swatchBarWideForeground") is True
    assert cfg["swatchBarElements"] == flags
    for bad in (None, {"other": True}, {"showBackground": 1}):
        with pytest.raises(ValueError):
            _encode("Invalid", dict(snap, swatchBarElements=bad))
    del snap["swatchBarElements"]
    del snap["swatchBarWideForeground"]
    restore(cfg, _decode(_encode("Legacy", snap))[1])
    assert cfg["swatchBarWideForeground"] is False
    assert not cfg.get("swatchBarElements")


def test_flip_groups_roundtrip_are_detached_and_cleared_by_older_presets():
    group = {"name": "切换", "front": ["history"], "back": ["mixer"], "flipped": True}
    cfg = {"workspaceFlips": [deepcopy(group)]}
    snap = capture(cfg)
    cfg["workspaceFlips"][0]["front"].clear()
    assert _decode(_encode("翻面", snap))[1]["workspaceFlips"] == [group]
    restore(cfg, snap)
    snap["workspaceFlips"].clear()
    assert cfg["workspaceFlips"] == [group]
    restore(cfg, capture({}))
    assert "workspaceFlips" not in cfg


def test_default_snapshot_clears_old_docks_and_floats_without_touching_grips():
    cfg = _layout() | {"panelDrag": True}
    defaults = capture({})
    assert defaults == capture(config.default_hotkey_config())
    restore(cfg, defaults)
    assert not {"panelLayout", "pickerDocks"}.intersection(cfg)
    assert not cfg.get("floatingPanels") and not cfg.get("floatingWheelPageOptions")
    assert cfg["panelDrag"] and capture(cfg) == defaults
    for group in config.SLIDER_GROUPS:
        assert f"showSliders{group}" in defaults and config.slider_order_key(group) in defaults


@pytest.fixture(scope="session")
def app():
    # Other workspace modules keep Qt language relays alive across test modules.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def page(app, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(i18n, "get_language", lambda: "zh")
    main = SimpleNamespace(cfg=_layout(), settings_sidebar=SimpleNamespace(cfg={}))
    widget = PresetsPage(main)
    widget.resize(350, 300)
    widget.show()
    app.processEvents()
    yield main, widget
    widget.close()
    widget.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _button(page, text):
    return next(b for b in page.findChildren(QAbstractButton) if b.text() == text)


def _action(page, label):
    return next(b for b in page.findChildren(QAbstractButton) if b.accessibleName() == label)


def test_sync_restored_library_to_sidebar_without_sharing_or_overwriting_other_settings(page):
    from ui.workspace_presets import PRESET_SETTINGS_KEYS, sync_preset_settings

    main, _ = page
    assert set(PRESET_SETTINGS_KEYS) == {"workspaceByApp", "workspacePresets", "workspaceHiddenBuiltins"}
    sidebar = main.settings_sidebar.cfg
    sidebar["historyRows"] = 7
    restored = {"workspacePresets": {"稿件": capture({})}, "workspaceByApp": {"ps": "custom:稿件"},
                "workspaceHiddenBuiltins": ["builtin:minimal"]}
    main.cfg.update(deepcopy(restored))
    sync_preset_settings(main)
    assert sidebar == restored | {"historyRows": 7}
    sidebar["workspacePresets"]["稿件"]["wheelModuleOrder"].clear()
    sidebar["workspaceByApp"].clear()
    sidebar["workspaceHiddenBuiltins"].clear()
    assert all(main.cfg[k] == restored[k] for k in PRESET_SETTINGS_KEYS)
    main.cfg = {}
    sync_preset_settings(main)
    assert sidebar == {"historyRows": 7}


@pytest.mark.parametrize("hidden", [None, "builtin:classic", {"builtin:classic": True},
                                    [[], {}, "Classic", "custom:稿件", "builtin:unknown"]])
def test_invalid_hidden_entries_do_not_mask_presets(hidden):
    cfg = {"workspacePresets": {"稿件": capture({})}}
    assert preset_names(cfg | {"workspaceHiddenBuiltins": hidden}) == preset_names(cfg)


def test_remove_builtin_unbinds_and_restore_does_not_reassign_apps(page, monkeypatch):
    main, widget = page
    main.cfg["workspaceByApp"] = {"ps": "builtin:classic", "csp": "builtin:classic", "sai": "builtin:mixing"}
    before = capture(main.cfg)
    changes, applied, questions = [], [], []
    widget.presetsChanged.connect(lambda: changes.append(preset_names(main.cfg)))
    widget.applied.connect(applied.append)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: questions.append(a) or QMessageBox.StandardButton.Yes)
    remove = _action(widget, "移除 经典")
    assert remove.isVisible() and remove.text() == "移除" and remove.property("destructive")
    remove.click()
    assert "经典" in questions[0][2] and "2" in questions[0][2] and "恢复" in questions[0][2]
    assert questions[0][-1] == QMessageBox.StandardButton.No
    assert len(changes) == 1 and "builtin:classic" not in changes[0]
    assert "经典" not in available_presets(main.cfg)
    for cfg in (main.cfg, main.settings_sidebar.cfg, config.load_hotkey_config()):
        assert cfg["workspaceHiddenBuiltins"] == ["builtin:classic"]
        assert cfg["workspaceByApp"] == {"sai": "builtin:mixing"}
        assert "builtin:classic" not in presets_by_id(cfg)
    monkeypatch.setattr(i18n, "get_language", lambda: "en")
    widget.refresh()
    assert "Classic" not in available_presets(main.cfg)
    _button(widget, "Restore built-ins").click()
    assert len(changes) == 2 and changes[1]["builtin:classic"] == "Classic"
    assert not applied and capture(main.cfg) == before
    for cfg in (main.cfg, main.settings_sidebar.cfg, config.load_hotkey_config()):
        assert not cfg.get("workspaceHiddenBuiltins")
        assert cfg["workspaceByApp"] == {"sai": "builtin:mixing"}


def test_restore_available_even_when_all_builtins_removed(page, monkeypatch):
    main, widget = page
    names = preset_names(main.cfg)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    for name in names.values():
        _action(widget, f"移除 {name}").click()
    assert not preset_names(main.cfg)
    _button(widget, "恢复内置预设").click()
    assert preset_names(main.cfg) == names


@pytest.mark.parametrize("label", ["移除 极简", "删除 稿件"])
def test_declining_removal_is_a_noop(page, monkeypatch, label):
    main, widget = page
    main.cfg.update(workspacePresets={"稿件": capture({})},
                    workspaceByApp={"ps": "custom:稿件", "csp": "builtin:minimal"})
    widget.refresh()
    before = deepcopy(main.cfg)
    events = []
    widget.presetsChanged.connect(lambda: events.append("change"))
    monkeypatch.setattr(config, "save_hotkey_config", lambda cfg: events.append("save"))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.No)
    _action(widget, label).click()
    assert main.cfg == before and not main.settings_sidebar.cfg and not events


def test_delete_confirmation_preserves_bindings_changed_during_dialog(page, monkeypatch):
    main, widget = page
    main.cfg.update(workspacePresets={"稿件": capture({})},
                    workspaceByApp={"ps": "custom:稿件", "csp": "builtin:minimal"})
    widget.refresh()

    def replace_bindings(*args):
        main.cfg["workspaceByApp"] = {"ps": "custom:new", "sai": "custom:稿件"}
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", replace_bindings)
    _action(widget, "删除 稿件").click()
    assert main.cfg["workspaceByApp"] == {"ps": "custom:new"}
    assert not main.cfg.get("workspacePresets")


def test_delete_custom_unbinds_only_matching_id_in_one_change(page, monkeypatch):
    main, widget = page
    main.cfg.update(workspacePresets={"稿件": capture({}), "稿件2": capture({})},
                    workspaceByApp={"ps": "custom:稿件", "csp": "custom:稿件2", "sai": "custom:稿件"})
    widget.refresh()
    changes, questions = [], []
    widget.presetsChanged.connect(lambda: changes.append(deepcopy(main.cfg)))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: questions.append(a) or QMessageBox.StandardButton.Yes)
    delete = _action(widget, "删除 稿件")
    assert delete.isVisible() and delete.text() == "删除" and delete.property("destructive")
    delete.click()
    assert "稿件" in questions[0][2] and "2" in questions[0][2]
    assert questions[0][-1] == QMessageBox.StandardButton.No
    assert changes == [main.cfg]
    for cfg in (main.cfg, main.settings_sidebar.cfg, config.load_hotkey_config()):
        assert list(cfg["workspacePresets"]) == ["稿件2"]
        assert cfg["workspaceByApp"] == {"csp": "custom:稿件2"}


def test_builtins_emit_independent_complete_snapshots_and_refresh_theme(page, monkeypatch):
    main, widget = page
    scroll = widget.findChild(QScrollArea)
    assert 330 <= widget.width() <= 370 and scroll.verticalScrollBar().maximum() > 0
    assert not scroll.horizontalScrollBar().maximum()
    before = deepcopy(main.cfg)
    seen = []
    widget.applied.connect(seen.append)
    icons = []
    for name in ("极简", "经典", "专业", "混色", "感知", "紧凑"):
        card = _button(widget, name)
        assert isinstance(card, QToolButton) and not card.icon().isNull()
        icons.append(card.icon().pixmap(120, 80).toImage())
        card.click()
        cfg = _layout()
        restore(cfg, seen[-1])
        assert capture(cfg) == seen[-1] and not cfg.get("floatingPanels")
        assert "panelDrag" not in seen[-1] and "historyColors" not in seen[-1]
    assert len({json.dumps(s, sort_keys=True) for s in seen}) == len(seen) == 6
    assert not seen[0]["showSlidersMixer"] and seen[3]["showSlidersMixer"]
    assert seen[4]["showSlidersOKLCh"] and seen[5]["slidersTabs"]
    assert icons[0] != icons[3] and main.cfg == before
    seen[0]["wheelModuleOrder"].clear()
    _button(widget, "极简").click()
    assert seen[-1]["wheelModuleOrder"]
    monkeypatch.setattr(i18n, "get_language", lambda: "en")
    main.cfg = {"ui-theme": "black"}
    widget.refresh()
    assert _button(widget, "Minimal").icon().pixmap(120, 80).toImage() != icons[0]
    assert len(seen) == 7 and main.cfg == {"ui-theme": "black"}


def test_save_export_delete_import_and_apply(page, monkeypatch, tmp_path):
    main, widget = page
    seen = []
    widget.applied.connect(seen.append)
    path = tmp_path / "layout.json"
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("  左手  ", True))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    snap = capture(main.cfg)
    _button(widget, "保存当前工作区").click()
    assert main.cfg["workspacePresets"] == {"左手": snap}
    assert main.settings_sidebar.cfg["workspacePresets"] == config.load_hotkey_config()["workspacePresets"] == {"左手": snap}
    main.cfg["pickerDocks"].clear()
    _button(widget, "导出").click()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["snapshot"] == snap and "mixerColors" not in data["snapshot"]
    _button(widget, "删除").click()
    assert not main.cfg.get("workspacePresets") and not config.load_hotkey_config().get("workspacePresets")
    _button(widget, "导入").click()
    assert not seen and config.load_hotkey_config()["workspacePresets"] == {"左手": snap}
    _button(widget, "左手").click()
    assert seen == [snap] and not main.cfg["pickerDocks"]
    seen[0]["pickerDocks"].clear()
    assert main.cfg["workspacePresets"]["左手"] == snap


@pytest.mark.parametrize("bad", [
    {"workspaceFlips": [{"name": "x", "front": ["mixer"], "back": ["mixer"], "flipped": False}]},
    {"workspaceHiddenBuiltins": ["builtin:classic"]},
    {"panelDrag": True}, {"mixerColors": []}, {"historyRows": True},
    {"mixerRows": 100000}, {"wheelModuleTabs": ["unknown"]},
    {"pickerDocks": {"center": tree.Leaf("picker").to_json()}},
    {"floatingPanels": {"history": {"rect": [0, 0, 999999, 42]}}},
    {"floatingWheelPageOptions": {"wheel.rgb": {"colors": [1]}}},
    {"panelLayout": {"version": 1, "root": {"kind": "tabs", "items": 1}}},
])
def test_rejects_unsafe_layouts(bad):
    data = json.loads(_encode("test", capture(_layout())))
    data["snapshot"].update(bad)
    with pytest.raises(ValueError):
        _decode(json.dumps(data).encode())


def test_failed_import_never_changes_config(page, monkeypatch, tmp_path):
    main, widget = page
    main.cfg["workspacePresets"] = {"broken": None}
    widget.refresh()
    before = deepcopy(main.cfg)
    path = tmp_path / "broken.json"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warnings.append(a))
    for data in (b'{}', b'[]', b'[' * 5000, b' ' * 200000 + b'{}', b'\xff'):
        path.write_bytes(data)
        _button(widget, "导入").click()
        assert main.cfg == before
    assert len(warnings) == 5


def test_app_bindings_have_language_independent_ids_and_private_snapshots(monkeypatch):
    snap = capture(_layout())
    cfg = {"workspacePresets": {"画室": snap, "bad": [], "Classic": snap, "极简": snap}}
    monkeypatch.setattr(i18n, "get_language", lambda: "zh")
    names = preset_names(cfg)
    assert names == {
        "builtin:minimal": "极简", "builtin:classic": "经典", "builtin:professional": "专业",
        "builtin:mixing": "混色", "builtin:perceptual": "感知", "builtin:compact": "紧凑",
        "custom:画室": "画室",
    }
    by_id = presets_by_id(cfg)
    assert available_presets(cfg) == {names[k]: v for k, v in by_id.items()}
    assert by_id["custom:画室"] == snap
    assert all(capture(s) == s for s in by_id.values())
    monkeypatch.setattr(i18n, "get_language", lambda: "en")
    assert preset_names(cfg)["builtin:classic"] == "Classic"
    assert presets_by_id(cfg) == by_id
    by_id["custom:画室"]["floatingPanels"].clear()
    by_id["builtin:classic"]["wheelModuleOrder"].clear()
    assert available_presets(cfg)["画室"]["floatingPanels"]
    assert available_presets(cfg)["Classic"]["wheelModuleOrder"]


def test_duplicate_names_are_not_silently_replaced(page, monkeypatch):
    main, widget = page
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warnings.append(a))
    for name in ("绘图", "绘图", "Classic", "经典", "   "):
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, name=name: (name, True))
        _button(widget, "保存当前工作区").click()
        main.cfg["historyRows"] = 1
    assert len(warnings) == 4
    assert list(main.cfg["workspacePresets"]) == ["绘图"]
    assert main.cfg["workspacePresets"]["绘图"]["historyRows"] == 4


def test_library_change_signal_and_host_theme(page, monkeypatch):
    main, widget = page
    main.effective_appearance = lambda: SimpleNamespace(bg="#312431")
    widget.refresh()
    assert "#312431" in widget.styleSheet()
    for button in widget.findChildren(QAbstractButton):
        assert button.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert button.accessibleName() and button.toolTip()
    changes = []
    widget.presetsChanged.connect(lambda: changes.append(list(main.cfg["workspacePresets"])))
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("Study", True))
    _button(widget, "保存当前工作区").click()
    assert changes == [["Study"]]


def test_newly_saved_custom_is_first_and_visible_even_after_scrolling(page, app, monkeypatch):
    main, widget = page
    main.cfg["workspacePresets"] = {str(i): capture({}) for i in range(6)}
    widget.refresh()
    app.processEvents()
    scroll = widget.findChild(QScrollArea)
    scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("最新", True))
    _button(widget, "保存当前工作区").click()
    app.processEvents()
    newest = _button(widget, "最新")
    assert not scroll.verticalScrollBar().value()
    assert newest.geometry().top() < _button(widget, "0").geometry().top() < _button(widget, "极简").geometry().top()
    assert newest.geometry().bottom() < scroll.viewport().height()


def test_builtin_remove_is_a_compact_secondary_action(page):
    from ui.workspace_theme import workspace_theme

    main, widget = page
    remove = _action(widget, "移除 经典")
    assert remove.width() < _button(widget, "经典").width() // 2
    assert remove.palette().buttonText().color().name() == workspace_theme(main)["muted"]


def test_thumbnail_uses_only_visible_module_options(page):
    main, widget = page
    base = capture({"workspaceView": "wheel", "colorSpaceModule": "hsv", "showColorWheel": True,
                    "hideHueRing": False, "showPickerSwatches": True})
    local = dict(base, pickerOptions={"wheel.hsv": {"hideHueRing": True}},
                 wheelElements={"wheel.hsv": {"showPickerSwatches": False}})
    main.cfg["workspacePresets"] = {
        "Local": local, "Equivalent": dict(base, hideHueRing=True, showPickerSwatches=False),
        "Other": dict(local, colorSpaceModule="rgb"), "Regular": dict(base, colorSpaceModule="rgb"),
    }
    widget.refresh()

    def thumbnail(name):
        return _button(widget, name).icon().pixmap(120, 80).toImage()

    assert thumbnail("Local") == thumbnail("Equivalent")
    assert thumbnail("Other") == thumbnail("Regular")
    assert thumbnail("Local") != thumbnail("Regular")


def test_thumbnail_and_summary_use_visible_face_without_changing_applied_snapshot(page):
    main, widget = page
    snap = capture({"showColorWheel": True, "showLabVisualizer": True, "showSlidersHistory": True,
                    "showSlidersMixer": True, "showSlidersRGB": True, "workspaceView": "wheel",
                    "floatingPanels": {"wheel.rgb": [20, 20, 120, 120]},
                    "pickerDocks": {"left": store.dump(tree.Leaf("sliders.rgb"))},
                    "workspaceFlips": [{"name": "A", "front": ["picker", "history", "sliders.rgb"],
                                        "back": ["lab.visualizer", "mixer"], "flipped": True}]})
    expected = capture(snap | {"workspaceFlips": [], "showColorWheel": False, "showSlidersRGB": False,
                               "showSlidersHistory": False, "floatingPanels": {}, "pickerDocks": {}})
    main.cfg["workspacePresets"] = {"两面": deepcopy(snap), "仅背面": expected}
    widget.refresh()
    card, reference = _button(widget, "两面"), _button(widget, "仅背面")
    assert card.icon().pixmap(120, 80).toImage() == reference.icon().pixmap(120, 80).toImage()
    assert card.toolTip().splitlines()[1] == reference.toolTip().splitlines()[1]
    seen = []
    widget.applied.connect(seen.append)
    card.click()
    assert seen == [snap] and main.cfg["workspacePresets"]["两面"] == snap


def test_legacy_and_noncanonical_presets_are_marked_current_after_apply(page, monkeypatch):
    main, widget = page
    legacy = capture(_layout())
    legacy.pop("labVisualizerTabs")
    legacy.update(visualizerMode="lab", labVisualizerOrder=["lab", "oklab"])
    legacy["workspaceFlips"] = [{
        "name": "旧组", "front": ["history"], "back": [], "flipped": False,
        "showButton": True, "hotkey": " Ctrl+X ",
    }]

    # Saving a legacy live config must retain both legacy LAB tabs, not just the active one.
    main.cfg = deepcopy(legacy)
    main.cfg["workspacePresets"] = {"旧版": legacy}
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("旧版副本", True))
    widget.refresh()
    assert _button(widget, "旧版").property("active")
    _button(widget, "保存当前工作区").click()
    assert main.cfg["workspacePresets"]["旧版副本"]["labVisualizerTabs"] == ["lab", "oklab"]

    def apply(snapshot):
        restore(main.cfg, snapshot)

    widget.applied.connect(apply)
    card = _button(widget, "旧版")
    card.click()
    assert _button(widget, "旧版").property("active")


def test_english_delete_and_restore_fit_the_two_column_grid(page, app, monkeypatch):
    main, widget = page
    main.cfg.update(workspacePresets={"A": capture({}), "B": capture({})},
                    workspaceHiddenBuiltins=["builtin:minimal"])
    monkeypatch.setattr(i18n, "get_language", lambda: "en")
    widget.refresh()
    app.processEvents()
    scroll = widget.findChild(QScrollArea)
    assert not scroll.horizontalScrollBar().maximum()
    assert _action(widget, "Delete B").height() == _action(widget, "Export B").height()
    for label in ("Delete B", "Export B", "Restore built-ins"):
        button = _action(widget, label)
        assert button.width() >= button.fontMetrics().horizontalAdvance(button.text())


def test_preset_cards_follow_shared_split_theme_and_keep_scroll_position(page, app):
    from ui.theme_contrast import is_light_color
    from ui.workspace_theme import workspace_theme

    main, widget = page
    appearance = SimpleNamespace(bg="#192337", bar_bg="#ffeed1")
    main.effective_appearance = lambda: appearance
    changes = []
    widget.presetsChanged.connect(lambda: changes.append(True))
    scroll = widget.findChild(QScrollArea).verticalScrollBar()
    scroll.setValue(32)
    for bg, bar in (("#192337", "#ffeed1"), ("#192337", "#482c30"), ("#ffeed1", "#192337")):
        appearance.bg, appearance.bar_bg = bg, bar
        widget.refresh()
        app.processEvents()
        theme = workspace_theme(main)
        card = _button(widget, "经典")
        image = card.grab().toImage()
        pos = round(8 * image.devicePixelRatio())
        assert image.pixelColor(pos, pos).name() == theme["card"]
        remove = _action(widget, "移除 经典")
        assert is_light_color(remove.palette().buttonText().color().name()) != is_light_color(bg)
        assert scroll.value() == 32 and not changes


def test_real_tree_and_wheel_options_survive_file_roundtrip():
    cfg = _layout()
    root = tree.Split(tree.VERTICAL, (tree.Split(tree.HORIZONTAL, (
        tree.Leaf("sliders.hsv"), tree.Tabs((), 1, (("sliders.lab", "sliders.oklab"), ("history",)))
    ), (0.7, 0.3)),), (), False, 6, (1, 2, 3, 4))
    store.save_into(cfg, root, "tabs")
    cfg["floatingPanels"]["lab.visualizer"] = [-300, 0, 200, 240]
    cfg["floatingWheelPageOptions"]["wheel.lch"].update(lab_enabled=True, follow_global_lab=False)
    snap = capture(cfg)
    assert _decode(_encode("画室", snap)) == ("画室", snap)


@pytest.mark.parametrize("mutation", [
    {"pickerDocks": {slot: store.dump(tree.Leaf("history")) for slot in ("top", "right")}},
    {"floatingPanels": {"history": {"rect": [0, 0, 300, 200], "group": "history"}}},
    {"floatingPanels": {"history": {"rect": [0, 0, 300, 200],
                                      "tree": tree.Tabs(("history", "mixer")).to_json()}}},
])
def test_import_rejects_conflicting_panel_ownership(mutation):
    data = json.loads(_encode("test", capture({})))
    data["snapshot"].update(mutation)
    with pytest.raises(ValueError):
        _decode(json.dumps(data).encode())


def test_current_marker_follows_host_only(page):
    main, widget = page
    _button(widget, "专业").click()
    assert not _button(widget, "专业").property("active")
    widget.applied.connect(lambda snapshot: restore(main.cfg, snapshot))
    _button(widget, "专业").click()
    assert _button(widget, "专业").property("active")
    _button(widget, "紧凑").click()
    assert _button(widget, "紧凑").property("active")
    assert not _button(widget, "专业").property("active")


def test_rejects_wrong_format_version_and_oversize_even_with_valid_snapshot():
    raw = _encode("test", capture({}))
    data = json.loads(raw)
    for patch in ({"version": 2}, {"version": True}, {"format": "colorink-settings"}, {"name": "x\ny"}):
        with pytest.raises(ValueError):
            _decode(json.dumps(data | patch).encode())
    with pytest.raises(ValueError):
        _decode(b' ' * (128 * 1024) + raw)


def test_real_editor_undo_and_cancel_restore_library_and_app_assignments(tmp_path):
    # The main window owns the history and cancellation paths. Isolate its Qt loop and settings.
    scenario = r"""
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton
from core import config
from ui.main_window import MainWindow
from ui.workspace_presets import capture

app = QApplication([])
cfg = config.default_hotkey_config()
bindings = {"csp": "builtin:classic", "ps": "custom:Study"}
presets = {"Study": capture({})}
cfg.update(onlyShowInCsp=False, hideOnPopupMenu=False, workspacePresets=presets, workspaceByApp=bindings)
config.save_hotkey_config(cfg)
with (patch("core.memory_sync.MemorySyncThread.start"), patch("core.global_hotkeys.bind_hotkey"),
      patch("core.global_hotkeys.bind_mouse_hotkey"), patch("core.global_hotkeys.unbind_all"),
      patch("core.i18n.get_language", return_value="en"),
      patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes)):
    w = MainWindow()
    w.open_workspace()
    e = w.workspace_editor
    e.select(2)
    app.processEvents()
    def click(label):
        next(b for b in e.presets.findChildren(QPushButton) if b.accessibleName() == label).click()
    click("Remove Classic")
    assert e.undo.isEnabled() and e.assignment.findData("builtin:classic") == -1
    assert w.cfg["workspaceByApp"] == {"ps": "custom:Study"}
    click("Delete Study")
    assert not w.cfg["workspaceByApp"] and not w.cfg["workspacePresets"]
    e.undo.click()
    assert w.cfg["workspacePresets"] == presets and w.cfg["workspaceByApp"] == {"ps": "custom:Study"}
    assert e.assignment.findData("custom:Study") > 0
    e.undo.click()
    assert not e.undo.isEnabled() and e.assignment.currentData() == "builtin:classic"
    assert w.cfg["workspaceByApp"] == bindings and not w.cfg.get("workspaceHiddenBuiltins")
    click("Delete Study")
    click("Remove Classic")
    e.cancel.click()
    for current in (w.cfg, w.settings_sidebar.cfg, config.load_hotkey_config()):
        assert current["workspacePresets"] == presets and current["workspaceByApp"] == bindings
        assert not current.get("workspaceHiddenBuiltins")
    w.hide()
    from tests.qt_cleanup import destroy_window
    destroy_window(w)
"""
    result = subprocess.run([sys.executable, "-c", scenario], cwd=Path(__file__).resolve().parents[1],
                            env=dict(os.environ, QT_QPA_PLATFORM="offscreen", APPDATA=str(tmp_path),
                                     PYTHONIOENCODING="utf-8"), capture_output=True, text=True, check=False,
                            encoding="utf-8", errors="replace", timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr[-2500:]


def test_preview_uses_each_independent_float_group_mask():
    from ui.workspace_presets import _preview_snapshot

    snap = capture({
        "workspaceFlips": [{"name": "Main", "front": ["mixer"],
                            "back": ["history"], "flipped": False}],
        "floatingPanels": {"history": [10, 10, 220, 100]},
        "floatingWorkspaces": {
            "history": {"groups": [], "tabs": False, "spacing": 8}
        },
    })
    assert "history" in _preview_snapshot(snap)["floatingPanels"]

    hidden = capture({
        "floatingPanels": {"history": [10, 10, 220, 100]},
        "floatingWorkspaces": {
            "history": {
                "groups": [{"name": "Float", "front": ["history"],
                            "back": [], "flipped": True}],
                "tabs": False, "spacing": 8,
            }
        },
    })
    assert _preview_snapshot(hidden)["floatingPanels"] == {}


def test_preview_hides_legacy_shared_lab_picker_dock():
    from ui.workspace_presets import _preview_snapshot, _valid_snapshot

    snap = capture({
        "showColorWheel": True, "showLabVisualizer": True, "workspaceView": "lab",
        "visualizerMode": "oklab", "labVisualizerTabs": ["oklab"],
        "labVisualizerOrder": ["oklab", "lab"],
        "pickerDocks": {"left": store.dump(tree.Leaf("oklab.visualizer"))},
        "workspaceFlips": [{"name": "主窗", "front": ["picker"],
                            "back": ["lab.visualizer"], "flipped": False}],
    })
    assert _valid_snapshot(snap)
    preview = _preview_snapshot(snap)
    assert not preview["showLabVisualizer"] and preview["showColorWheel"]
    assert "pickerDocks" not in preview


def test_shared_float_preset_sync_tolerates_corrupt_library_shape():
    from ui.window.workspace import WorkspaceMixin

    initial = ({}, {"presets": None}, None)
    live = ({}, {"presets": None}, None)
    refreshed = []
    presets = SimpleNamespace(refresh=lambda: refreshed.append(True))
    session = SimpleNamespace(initial=initial)
    editor = SimpleNamespace(
        session=session, history_states=lambda: [live], presets=presets,
        pages=SimpleNamespace(currentWidget=lambda: presets),
    )
    host = SimpleNamespace(
        cfg={"workspaceFloatPresets": {"New": {"tabs": True, "spacing": 6, "groups": []}}},
        _float_editors={"window": editor},
    )
    WorkspaceMixin._sync_float_presets(host, object())
    expected = {"New": {"tabs": True, "spacing": 6, "groups": []}}
    assert initial[1]["presets"] == live[1]["presets"] == expected
    assert refreshed == [True]

    live[1]["presets"] = {"Old": expected["New"]}
    initial[1]["presets"] = {"Old": expected["New"]}
    host.cfg["workspaceFloatPresets"] = []
    WorkspaceMixin._sync_float_presets(host, object())
    assert initial[1]["presets"] == live[1]["presets"] == {}


def test_legacy_preset_missing_phase4_mode_keys_validates_and_restores():
    from ui.panels.layout_codec import _COMPAT_OPTIONAL, valid_snapshot

    legacy = capture(_layout())
    for key in _COMPAT_OPTIONAL:
        legacy.pop(key, None)
    assert "shadingRampPreset" not in legacy
    assert "mixingPadColorSpace" not in legacy
    assert valid_snapshot(legacy) is True

    cfg = config.default_hotkey_config()
    cfg["workspacePresets"] = {"Legacy": legacy}
    assert "Legacy" in available_presets(cfg)

    dst = {}
    restore(dst, legacy)
    assert dst["shadingRampPreset"] == "warm_light"
    assert dst["mixingPadColorSpace"] == "pigment"
