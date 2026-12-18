"""Discovery is opt-in. An open browser or launcher must never become a target."""
import json
from pathlib import Path

import pytest

from core import drawing_targets as targets


def test_watcher_and_selector_accept_the_same_paths():
    cases = json.loads((Path(__file__).parents[1] / "native_watcher/path_cases.json").read_text("utf-8"))
    for source, expected in cases["valid"]:
        assert targets.normalize_paths([source, expected])[0].lower() == expected
        assert len(targets.normalize_paths([source, expected])) == 1
    assert targets.normalize_paths(cases["invalid"] + [None, 0, {}, "D:\\..\\sai.exe"]) == []
    assert targets.normalize_paths("D:\\sai2.exe") == []


def test_moved_target_is_retained_but_cannot_be_added(tmp_path):
    target = tmp_path / "绘 图工具.exe"
    with pytest.raises(ValueError):
        targets.validate_target(str(target))
    assert targets.normalize_paths([str(target)]) == [str(target)]
    target.touch()
    assert targets.validate_target(str(target)) == str(target)
    with pytest.raises(ValueError):
        targets.validate_target(str(tmp_path))


def test_mapped_share_is_not_a_local_target(tmp_path, monkeypatch):
    target = tmp_path / "art.exe"
    target.touch()
    monkeypatch.setattr(targets, "_local_drive", lambda path: False)
    with pytest.raises(ValueError):
        targets.validate_target(str(target))


def test_editor_windows_only_query_selected_filenames_and_recheck_pid(monkeypatch):
    # Window list includes duplicate windows, a launcher and a vanished process.
    monkeypatch.setattr(targets, "_visible_pids", lambda: [2, 1, 3, 4, 5, 6, 7])
    names = {1: "sai2.exe", 2: "sai2.exe", 3: "chrome.exe", 4: "ClipStudio.exe",
             5: "SAI2.EXE", 6: "Photoshop.exe", 7: "sai.exe", 8: "sai2.exe"}
    monkeypatch.setattr(targets, "_process_names", lambda: names.items())
    queried = []

    def lookup(pid):
        queried.append(pid)
        return {1: r"D:\A\sai2.exe", 2: r"D:\B\sai2.exe", 5: r"d:\a\SAI2.exe",
                6: r"D:\other.exe", 7: None}[pid]

    monkeypatch.setattr(targets, "_owned_image", lookup)
    assert targets.running_targets() == [r"D:\B\sai2.exe", r"D:\A\sai2.exe"]
    assert queried == [2, 1, 5, 6, 7]
