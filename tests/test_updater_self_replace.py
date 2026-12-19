"""Self-replace / restart helpers for the one-click update flow."""

import os

from core import updater


def test_can_self_replace_onefile(tmp_path):
    exe = str(tmp_path / "Colorink.exe")
    # No _internal folder next to the exe -> single-file build.
    assert updater.can_self_replace(exe, frozen=True) is True


def test_can_self_replace_onedir_has_internal(tmp_path):
    exe_dir = tmp_path / "Colorink"
    exe_dir.mkdir()
    (exe_dir / "_internal").mkdir()
    exe = str(exe_dir / "Colorink.exe")
    assert updater.can_self_replace(exe, frozen=True) is False


def test_can_self_replace_not_frozen(tmp_path):
    exe = str(tmp_path / "Colorink.exe")
    assert updater.can_self_replace(exe, frozen=False) is False


def test_can_self_replace_no_exe(tmp_path):
    assert updater.can_self_replace("", frozen=True) is False


def test_build_self_replace_script_absolutizes_and_quotes(tmp_path):
    new = str(tmp_path / "updates" / "Colorink.exe")
    cur = str(tmp_path / "Colorink.exe")
    script = updater.build_self_replace_script(new, cur, current_pid=4321)

    assert "OLD_PID=4321" in script
    assert "tasklist /FI" in script
    assert "move /Y" in script
    assert '"' + os.path.abspath(new) + '"' in script
    assert '"' + os.path.abspath(cur) + '"' in script
    assert 'start ""' in script
    assert 'del "%~f0"' in script


def test_build_onedir_update_script_backs_up_and_rolls_back(tmp_path):
    zip_path = str(tmp_path / "Colorink-Onedir.zip")
    current_exe = str(tmp_path / "Colorink" / "Colorink.exe")
    script = updater.build_onedir_update_script(zip_path, current_exe, current_pid=1234)

    assert "$backupRoot =" in script
    assert "$backedUpItems" in script
    assert "$committed = $true" in script
    assert "catch {" in script
    assert "Move-Item -LiteralPath $bakPath" in script
    assert "Remove-WithRetry" not in script


def test_build_self_replace_script_falls_back_to_new_when_move_fails(tmp_path):
    new = str(tmp_path / "Colorink.exe")
    cur = str(tmp_path / "old" / "Colorink.exe")
    script = updater.build_self_replace_script(new, cur)
    assert 'if exist "' + os.path.abspath(new) + '"' in script


def test_can_self_replace_readonly_dir(tmp_path, monkeypatch):
    """A onefile exe in a non-writable directory (e.g. Program Files
    without elevation) must NOT be offered self-replace — the post-update
    move would fail and silently degrade to running from Downloads."""
    exe = str(tmp_path / "Colorink.exe")
    monkeypatch.setattr(updater, "_dir_writable", lambda _d: False)
    assert updater.can_self_replace(exe, frozen=True) is False


def test_can_self_update_onefile(tmp_path):
    exe = str(tmp_path / "Colorink.exe")
    assert updater.can_self_update(exe, frozen=True) is True


def test_can_self_update_onedir(tmp_path):
    exe_dir = tmp_path / "Colorink"
    exe_dir.mkdir()
    (exe_dir / "_internal").mkdir()
    exe = str(exe_dir / "Colorink.exe")
    assert updater.can_self_update(exe, frozen=True) is True


def test_can_self_update_not_frozen(tmp_path):
    exe = str(tmp_path / "Colorink.exe")
    assert updater.can_self_update(exe, frozen=False) is False


def test_can_self_update_readonly_dir(tmp_path, monkeypatch):
    exe = str(tmp_path / "Colorink.exe")
    monkeypatch.setattr(updater, "_dir_writable", lambda _d: False)
    assert updater.can_self_update(exe, frozen=True) is False


def test_build_onedir_update_script_contains_powershell_flow(tmp_path):
    zip_path = str(tmp_path / "Colorink-Onedir.zip")
    current_exe = str(tmp_path / "Colorink" / "Colorink.exe")
    script = updater.build_onedir_update_script(zip_path, current_exe, current_pid=1234)

    assert "Expand-Archive" in script
    assert "Wait-Process -Id $currentPid" in script
    assert "$currentPid = 1234" in script
    assert "_internal" in script
    assert "Start-Process" in script
    # Safety: retry exhaustion must abort, the payload must be verified
    # before the old installation is deleted, and cleanup runs even on abort.
    assert "throw" in script
    assert "does not contain Colorink.exe" in script
    assert "finally {" in script


def test_can_self_update_installer_even_in_readonly_dir(tmp_path, monkeypatch):
    """Installed copies under Program Files must still allow in-app update,
    because the Inno Setup installer elevates itself via /ALLUSERS."""
    exe_dir = tmp_path / "Colorink"
    exe_dir.mkdir()
    (exe_dir / "_internal").mkdir()
    (exe_dir / updater.INSTALL_MARKER_NAME).write_text(
        '{"flavor": "installer", "scope": "allusers"}', encoding="utf-8"
    )
    exe = str(exe_dir / "Colorink.exe")
    monkeypatch.setattr(updater, "_dir_writable", lambda _d: False)

    assert updater.can_self_replace(exe, frozen=True) is False
    assert updater.can_self_update(exe, frozen=True) is True


def test_build_installer_update_args_preserves_scope_and_dir(tmp_path):
    exe_dir = tmp_path / "Colorink"
    exe_dir.mkdir()
    (exe_dir / updater.INSTALL_MARKER_NAME).write_text(
        '{"flavor": "installer", "scope": "allusers"}', encoding="utf-8"
    )
    exe = str(exe_dir / "Colorink.exe")

    args = updater.build_installer_update_args(exe)
    assert "/ALLUSERS" in args
    assert "/SILENT" in args
    assert "/SP-" in args
    assert "/CLOSEAPPLICATIONS" in args
    assert "/RESTARTCOLORINK=1" in args
    assert f"/DIR={os.path.abspath(str(exe_dir))}" in args

    user_args = updater.build_installer_update_args(exe, scope="currentuser")
    assert "/CURRENTUSER" in user_args
    assert "/ALLUSERS" not in user_args


def test_launch_installer_update_spawns_setup_with_args(tmp_path, monkeypatch):
    setup = tmp_path / "Colorink-Setup.exe"
    setup.write_bytes(b"MZ")
    exe_dir = tmp_path / "Colorink"
    exe_dir.mkdir()
    (exe_dir / updater.INSTALL_MARKER_NAME).write_text(
        '{"flavor": "installer", "scope": "currentuser"}', encoding="utf-8"
    )
    cur_exe = str(exe_dir / "Colorink.exe")

    captured = {}

    def _fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs

    monkeypatch.setattr(updater.subprocess, "Popen", _fake_popen)
    launched = updater.launch_installer_update(str(setup), cur_exe)

    assert launched == os.path.abspath(str(setup))
    assert captured["cmd"][0] == os.path.abspath(str(setup))
    assert "/CURRENTUSER" in captured["cmd"]
    assert "/RESTARTCOLORINK=1" in captured["cmd"]
    assert updater.launch_installer_update(str(tmp_path / "missing.exe"), cur_exe) is None


def test_update_panel_pick_switch_flavor_prefers_installer_for_portable():
    from ui.settings.update_panel import UpdatePanelMixin

    assets = [
        {"name": "Colorink-Setup.exe", "url": "https://x/setup.exe", "size": 31_000_000},
        {"name": "Colorink.exe", "url": "https://x/onefile.exe", "size": 40_000_000},
        {"name": "Colorink-Onedir.zip", "url": "https://x/onedir.zip", "size": 39_000_000},
    ]

    assert UpdatePanelMixin._pick_switch_flavor("installer", assets)[0] == "onefile"
    assert UpdatePanelMixin._pick_switch_flavor("onefile", assets)[0] == "installer"
    assert UpdatePanelMixin._pick_switch_flavor("onedir", assets)[0] == "installer"

    portable_only = [a for a in assets if a["name"] != "Colorink-Setup.exe"]
    assert UpdatePanelMixin._pick_switch_flavor("onefile", portable_only)[0] == "onedir"
    assert UpdatePanelMixin._pick_switch_flavor("onedir", portable_only)[0] == "onefile"
