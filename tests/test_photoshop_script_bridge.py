"""Tests for the user-level CEP bridge (single sync path for all PS)."""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from core.photoshop_script_bridge import (
    CMD_FILENAME,
    INDEX_FILENAME,
    MANIFEST_FILENAME,
    PANEL_VERSION,
    PhotoshopScriptBridge,
    ensure_cep_debug_mode,
)


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    """Point APPDATA at a temp dir so the user-level CEP folder is local."""
    appdata = tmp_path / "Roaming"
    appdata.mkdir()
    monkeypatch.setenv("APPDATA", str(appdata))
    return PhotoshopScriptBridge()


def _bridge_dir(bridge) -> str:
    return bridge.dir


# ── Deployment ───────────────────────────────────────────────────────────

class TestDeploy:
    def test_startup_replaces_pre_pressure_fix_panel(self, bridge, monkeypatch):
        monkeypatch.setattr("core.photoshop_script_bridge.ensure_cep_debug_mode", lambda: True)
        assert bridge.deploy()
        index = Path(bridge.dir, INDEX_FILENAME)
        current = index.read_bytes()
        index.write_text("pv.write('19');pv.close();")
        bridge.upgrade_if_installed()
        assert index.read_bytes() == current

    def test_startup_upgrade_only_updates_existing_older_panel(self, bridge, monkeypatch):
        calls = []
        monkeypatch.setattr("core.photoshop_script_bridge.ensure_cep_debug_mode",
                            lambda: calls.append(True))
        root = Path(bridge.dir)
        bridge.upgrade_if_installed()
        assert not root.exists()
        assert bridge.deploy()
        index = root / INDEX_FILENAME
        current = index.read_bytes()
        # The running version can lag the on-disk version until PS restarts.
        (root / "panel_version.txt").write_text("18")
        (root / "cmd.txt").write_text("pending")
        index.write_text("pv.write('18');pv.close();")
        bridge.upgrade_if_installed()
        assert index.read_bytes() == current
        assert (root / "panel_version.txt").read_text() == "18"
        assert (root / "cmd.txt").read_text() == "pending"
        stamp = index.stat().st_mtime_ns
        bridge.upgrade_if_installed()
        assert index.stat().st_mtime_ns == stamp
        assert calls == [True]  # only the explicit deploy touches Adobe settings

    @pytest.mark.parametrize("version", [PANEL_VERSION, PANEL_VERSION + 1, None])
    def test_startup_preserves_current_newer_or_unrecognized_panels(self, bridge, version):
        assert bridge.deploy()
        index = Path(bridge.dir) / INDEX_FILENAME
        original = f"pv.write('{version}');pv.close();"
        index.write_text(original)
        bridge.upgrade_if_installed()
        assert index.read_text() == original
        if version == PANEL_VERSION + 1:
            assert bridge.deploy()
            assert index.read_text() == original

    def test_startup_skips_foreign_manifest(self, bridge):
        assert bridge.deploy()
        root = Path(bridge.dir)
        (root / "CSXS" / MANIFEST_FILENAME).write_text('<ExtensionManifest ExtensionBundleId="other"/>')
        index = root / INDEX_FILENAME
        index.write_text("pv.write('18');")
        bridge.upgrade_if_installed()
        assert index.read_text() == "pv.write('18');"

    def test_interrupted_upgrade_preserves_working_panel(self, bridge, monkeypatch):
        assert bridge.deploy()
        index = Path(bridge.dir) / INDEX_FILENAME
        index.write_text("pv.write('18');")

        def denied(*args):
            raise PermissionError("locked")

        monkeypatch.setattr(os, "replace", denied)
        bridge.upgrade_if_installed()
        assert index.read_text() == "pv.write('18');"
        assert not list(index.parent.glob("*.tmp"))

    def test_deploy_creates_user_level_cep_extension(self, bridge):
        assert bridge.deploy() is True
        d = _bridge_dir(bridge)
        assert "Adobe" in d and "CEP" in d and "extensions" in d
        # CEP requires the manifest inside a CSXS subfolder of the root.
        manifest = os.path.join(d, "CSXS", MANIFEST_FILENAME)
        assert os.path.isfile(manifest)
        with open(manifest, encoding="utf-8") as f:
            content = f.read()
        assert "com.colorink.bridge" in content
        assert "PHXS" in content

    def test_manifest_uses_butler_pattern_that_auto_loads(self, bridge):
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), "CSXS", MANIFEST_FILENAME),
                  encoding="utf-8") as f:
            content = f.read()
        assert 'Version="7.0"' in content
        assert "<AutoVisible>false</AutoVisible>" in content
        assert "applicationActivate" in content
        assert "<Type>Custom</Type>" in content
        assert "--enable-nodejs" in content
        assert "--disable-background-timer-throttling" in content
        assert "ScriptPath" not in content

    def test_panel_uses_evalscript_and_node_fs(self, bridge):
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), INDEX_FILENAME),
                  encoding="utf-8") as f:
            html = f.read()
        assert "setInterval" in html
        assert "window.__adobe_cep__.evalScript" in html
        assert "require('fs')" in html
        assert "photoshopPicker" in html
        assert "ActionDescriptor" in html
        assert "app.foregroundColor" in html
        assert "app.backgroundColor" in html
        assert "getSystemPath" in html

    def test_panel_routes_by_pid(self, bridge):
        """The panel must resolve its PID (appPid / $.pid) and use it for
        per-instance routing, with a shared-file fallback."""
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), INDEX_FILENAME),
                  encoding="utf-8") as f:
            html = f.read()
        # PID resolution: CEP host environment first, then $.pid.
        assert "appPid" in html
        assert "$.pid" in html
        assert "pidSuffix" in html
        # Node path filters by myPid; fallback path filters by my==''||parts[1]==my
        assert "parts[1] === myPid" in html or "parts[1]==my" in html
        assert "lastToken" in html
        # Per-PID + shared file names both present (suffix pattern).
        assert "'/state" in html and "suff" in html

    def test_panel_claims_stale_command_on_load(self, bridge):
        """On load the panel must only delete a cmd.txt that predates the
        panel itself (mtime < panel start), never a live command."""
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), INDEX_FILENAME),
                  encoding="utf-8") as f:
            html = f.read()
        assert "claimStaleCmd" in html
        assert "panelStart" in html
        assert "if (!claimed) { return; }" in html

    def test_panel_supports_swap_command(self, bridge):
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), INDEX_FILENAME),
                  encoding="utf-8") as f:
            html = f.read()
        assert "'swap'" in html
        # swap must copy channel values (no object assignment / SolidColor).
        assert "fg.rgb.red=br" in html
        assert "bg.rgb.red=fr" in html
        assert "new SolidColor();" not in html

    def test_panel_supports_both_command(self, bridge):
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), INDEX_FILENAME),
                  encoding="utf-8") as f:
            html = f.read()
        assert "'both'" in html
        assert "fg.rgb.red=" in html
        assert "bg.rgb.red=" in html

    def test_deploy_is_idempotent(self, bridge):
        assert bridge.deploy() is True
        manifest = os.path.join(_bridge_dir(bridge), "CSXS", MANIFEST_FILENAME)
        first = open(manifest, encoding="utf-8").read()
        assert bridge.deploy() is True
        assert open(manifest, encoding="utf-8").read() == first

    def test_is_deployed_reflects_manifest(self, bridge):
        assert bridge.is_deployed() is False
        bridge.deploy()
        assert bridge.is_deployed() is True

    def test_remove_deletes_extension(self, bridge):
        bridge.deploy()
        assert bridge.remove() is True
        assert bridge.is_deployed() is False


# ── Write side ───────────────────────────────────────────────────────────

class TestSendColor:
    def test_send_color_writes_pid_command_line(self, bridge):
        bridge.deploy()
        assert bridge.send_color("token-1", 1234, 1, 10, 20, 30) is True
        with open(os.path.join(_bridge_dir(bridge), CMD_FILENAME),
                  encoding="ascii") as f:
            assert f.read() == "token-1|1234|1|10|20|30"

    def test_send_color_foreground_index_zero(self, bridge):
        bridge.deploy()
        bridge.send_color("t", 5678, 0, 1, 2, 3)
        with open(os.path.join(_bridge_dir(bridge), CMD_FILENAME),
                  encoding="ascii") as f:
            assert f.read() == "t|5678|0|1|2|3"

    def test_send_color_leaves_no_temp_file(self, bridge):
        bridge.deploy()
        bridge.send_color("t", 1, 0, 1, 2, 3)
        leftovers = [n for n in os.listdir(_bridge_dir(bridge))
                     if n.endswith(".tmp")]
        assert leftovers == []

    def test_send_color_stores_given_values(self, bridge):
        bridge.deploy()
        assert bridge.send_color("t", 99, 0, 300, -5, 128) is True
        with open(os.path.join(_bridge_dir(bridge), CMD_FILENAME),
                  encoding="ascii") as f:
            assert f.read() == "t|99|0|300|-5|128"

    def test_send_swap_writes_swap_command(self, bridge):
        bridge.deploy()
        assert bridge.send_swap("swap-1", 4321) is True
        with open(os.path.join(_bridge_dir(bridge), CMD_FILENAME),
                  encoding="ascii") as f:
            assert f.read() == "swap-1|4321|swap"

    def test_send_both_colors_writes_both_command(self, bridge):
        bridge.deploy()
        assert bridge.send_both_colors("both-1", 4321, 255, 0, 128, 10, 20, 30) is True
        with open(os.path.join(_bridge_dir(bridge), CMD_FILENAME),
                  encoding="ascii") as f:
            assert f.read() == "both-1|4321|both|255|0|128|10|20|30"


# ── Panel version (restart-Photoshop hint) ───────────────────────────────

class TestPanelVersion:
    def test_clear_uses_latest_shared_panel_even_with_cached_status(self, bridge):
        assert bridge.deploy()
        version = Path(bridge.dir) / "panel_version.txt"
        cmd = Path(bridge.dir) / CMD_FILENAME
        version.write_text("18")
        assert bridge.panel_version(1234) == 18
        assert not bridge.send_brush_mode("old", 1234, True)
        assert not cmd.exists()
        version.write_text(str(PANEL_VERSION))
        assert bridge.send_brush_mode("new", 1234, True)
        assert cmd.read_text() == "new|1234|clear"
        version.write_text("18")
        assert not bridge.send_brush_mode("old-again", 1234, False)
        assert cmd.read_text() == "new|1234|clear"

    def test_missing_panel_version_means_stale(self, bridge):
        bridge.deploy()
        assert bridge.panel_version(1234) is None

    def test_panel_version_reads_per_pid_file(self, bridge):
        bridge.deploy()
        path = os.path.join(_bridge_dir(bridge),
                            "panel_version_1234.txt")
        with open(path, "w", encoding="ascii") as f:
            f.write(str(PANEL_VERSION))
        assert bridge.panel_version(1234) == PANEL_VERSION
        # A different pid stays stale.
        assert bridge.panel_version(9999) is None

    def test_panel_version_garbage_is_stale(self, bridge):
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge),
                               "panel_version_1.txt"),
                  "w", encoding="ascii") as f:
            f.write("oops")
        assert bridge.panel_version(1) is None

    def test_index_template_writes_panel_version(self, bridge):
        """The deployed panel must write panel_version (per-PID or
        shared) and the embedded version must match the Python constant."""
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), INDEX_FILENAME),
                  encoding="utf-8") as f:
            html = f.read()
        assert "'/panel_version" in html
        assert f"pv.write('{PANEL_VERSION}')" in html


# ── Read side ────────────────────────────────────────────────────────────

class TestReadState:
    def test_state_none_before_panel_writes(self, bridge):
        bridge.deploy()
        assert bridge.read_state(1234) is None

    def test_state_parses_fg_and_bg(self, bridge):
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge),
                               "state_1234.txt"),
                  "w", encoding="ascii") as f:
            f.write("255|0|0|0|128|255")
        state = bridge.read_state(1234)
        assert state == {
            "fg": {"r": 255, "g": 0, "b": 0},
            "bg": {"r": 0, "g": 128, "b": 255},
        }
        assert bridge.read_state(9999) is None

    def test_state_tolerates_solidcolor_float_noise(self, bridge):
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge),
                               "state_1.txt"),
                  "w", encoding="ascii") as f:
            f.write("192.000003755093|48.0000009387732|56.000000461936|255|255|255")
        state = bridge.read_state(1)
        assert state["fg"] == {"r": 192, "g": 48, "b": 56}

    def test_state_ignores_garbage(self, bridge):
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge),
                               "state_1.txt"),
                  "w", encoding="ascii") as f:
            f.write("not|a|valid|state")
        assert bridge.read_state(1) is None


# ── Liveness ─────────────────────────────────────────────────────────────

class TestHeartbeat:
    def test_heartbeat_absent_means_dead(self, bridge):
        bridge.deploy()
        assert bridge.heartbeat_age(1234) is None
        assert bridge.is_alive(1234) is False

    def test_fresh_heartbeat_is_alive(self, bridge):
        bridge.deploy()
        path = os.path.join(_bridge_dir(bridge),
                            "heartbeat_1234.txt")
        with open(path, "w", encoding="ascii") as f:
            f.write(str(int(time.time() * 1000)))
        assert bridge.is_alive(1234) is True
        assert bridge.is_alive(9999) is False

    def test_stale_heartbeat_is_dead(self, bridge):
        bridge.deploy()
        path = os.path.join(_bridge_dir(bridge),
                            "heartbeat_1.txt")
        with open(path, "w", encoding="ascii") as f:
            f.write("0")
        old = time.time() - 60
        os.utime(path, (old, old))
        assert bridge.is_alive(1) is False
        assert bridge.heartbeat_age(1) is not None
        assert bridge.heartbeat_age(1) > 8.0


# ── Legacy cleanup ───────────────────────────────────────────────────────

class TestCleanupInstallDirs:
    def test_removes_legacy_per_install_copies(self, bridge, tmp_path,
                                               monkeypatch):
        """cleanup_install_dirs() deletes old per-install extension copies
        from every running Photoshop install (v1..v5 deploys)."""
        import core.photoshop_instances as psi
        ps_dir = tmp_path / "Adobe Photoshop Green"
        ext = ps_dir / "Required" / "CEP" / "extensions" / "ColorinkBridge"
        (ext / "CSXS").mkdir(parents=True)
        (ext / "CSXS" / MANIFEST_FILENAME).write_text(
            '<ExtensionManifest ExtensionBundleId="com.colorink.bridge"/>',
            encoding="utf-8")

        class FakeInst:
            exe_path = str(ps_dir / "Photoshop.exe")

        monkeypatch.setattr(psi, "detect_instances", lambda: [FakeInst()])
        removed = PhotoshopScriptBridge.cleanup_install_dirs()
        assert removed == [str(ps_dir)]
        assert not ext.exists()

    def test_skips_non_bridge_dirs(self, bridge, tmp_path, monkeypatch):
        import core.photoshop_instances as psi
        ps_dir = tmp_path / "Adobe Photoshop Other"
        (ps_dir / "Required" / "CEP" / "extensions").mkdir(parents=True)

        class FakeInst:
            exe_path = str(ps_dir / "Photoshop.exe")

        monkeypatch.setattr(psi, "detect_instances", lambda: [FakeInst()])
        assert PhotoshopScriptBridge.cleanup_install_dirs() == []


# ── Runtime flags & paint protection ─────────────────────────────────────

class TestRuntimeFlags:
    def test_touch_client_alive(self, bridge):
        bridge.deploy()
        bridge.touch_client_alive()
        alive_path = os.path.join(_bridge_dir(bridge), "client_alive.txt")
        assert os.path.isfile(alive_path)
        with open(alive_path, encoding="ascii") as f:
            ts = int(f.read())
        assert ts > 0

    def test_set_drawing_and_cleanup(self, bridge):
        bridge.deploy()
        bridge.set_drawing(True)
        draw_path = os.path.join(_bridge_dir(bridge), "drawing.txt")
        assert os.path.isfile(draw_path)

        bridge.set_drawing(False)
        assert not os.path.isfile(draw_path)

        bridge.touch_client_alive()
        bridge.set_drawing(True)
        alive_path = os.path.join(_bridge_dir(bridge), "client_alive.txt")
        assert os.path.isfile(alive_path)
        assert os.path.isfile(draw_path)

        bridge.cleanup_runtime_flags()
        assert not os.path.isfile(alive_path)
        assert not os.path.isfile(draw_path)

    def test_template_contains_drawing_and_client_alive_checks(self, bridge):
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), INDEX_FILENAME),
                  encoding="utf-8") as f:
            html = f.read()
        assert "client_alive.txt" in html
        assert "drawing.txt" in html
        assert "isClientAlive" in html
        assert "isDrawing" in html
        assert "fs.writeFileSync(d + '/panel_version" in html

    def test_evalscript_callback_signature_and_state_readback(self, bridge):
        """CEP evalScript callback only receives (result), not (code, result).
        State read-back and PID resolution must never expect code === 0."""
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), INDEX_FILENAME),
                  encoding="utf-8") as f:
            html = f.read()
        # evalScript helper must only take (result)
        assert "window.__adobe_cep__.evalScript(script, function (result)" in html
        assert "function (code, result)" not in html
        assert "code === 0" not in html
        # state read-back checks string output
        assert "typeof result === 'string'" in html
        assert "result.indexOf('|') !== -1" in html
        # STATE_EVERY is 4 ticks (0.1 s at 25 ms tick interval)
        assert "var STATE_EVERY = 4;" in html
        # Fallback panel_version matches PANEL_VERSION
        assert f"pv.write('{PANEL_VERSION}')" in html

    def test_apply_script_syncs_last_state_str_and_fallback_supports_both(self, bridge):
        """applyScript must return the applied state so lastStateStr updates in
        lockstep (preventing X-swap-back dropped updates), and the non-Node-fs
        fallback must support atomic 'both' commands."""
        bridge.deploy()
        with open(os.path.join(_bridge_dir(bridge), INDEX_FILENAME),
                  encoding="utf-8") as f:
            html = f.read()
        assert "return out;" in html
        assert "lastStateStr = result;" in html
        assert "parts[2]=='both'&&parts.length>=9" in html


@pytest.mark.parametrize("mode", ["cep", "script"])
def test_fallback_shields_strokes_without_losing_commands_or_heartbeat(mode):
    """Execute the embedded panel and its generated ExtendScript against fake PS files."""
    from core.photoshop_script_bridge import _INDEX_TEMPLATE

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is needed to exercise the CEP panel")
    harness = Path(__file__).with_name("photoshop_panel.cjs")
    subprocess.run([node, str(harness), mode, str(PANEL_VERSION)],
                   input=_INDEX_TEMPLATE, text=True, encoding="utf-8", check=True, timeout=10)


class TestCepDebugMode:
    def test_ensure_cep_debug_mode_sets_player_debug_mode(self):
        try:
            import winreg
        except ImportError:
            pytest.skip("winreg not available on this platform")

        test_ver = 99
        test_key = f"Software\\Adobe\\CSXS.{test_ver}"
        try:
            res = ensure_cep_debug_mode(min_version=test_ver, max_version=test_ver)
            assert res is True

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_key) as k:
                val, reg_type = winreg.QueryValueEx(k, "PlayerDebugMode")
                assert val == "1"
                assert reg_type == winreg.REG_SZ

            # Idempotency check
            assert ensure_cep_debug_mode(min_version=test_ver, max_version=test_ver) is True
        finally:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, test_key)
            except OSError:
                pass

    def test_ensure_cep_debug_mode_no_winreg(self, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, "winreg", None)
        assert ensure_cep_debug_mode() is False

    def test_deploy_calls_ensure_cep_debug_mode(self, bridge, monkeypatch):
        called = False

        def fake_debug_mode(*args, **kwargs):
            nonlocal called
            called = True
            return True

        import core.photoshop_script_bridge as psb
        monkeypatch.setattr(psb, "ensure_cep_debug_mode", fake_debug_mode)
        assert bridge.deploy() is True
        assert called is True



