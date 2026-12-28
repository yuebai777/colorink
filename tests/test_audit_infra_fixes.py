"""Regression tests for Workstream 5 audit & infrastructure fixes.

Covers packaging/bundle verification, config durability/backups/clamping,
UI-thread-safe diagnostics, updater URL/redirect/script/panel hardening,
startup/single-instance/i18n/input_zones/sponsors/logging/crash_report fixes,
and Cloudflare feedback worker security hardening.
"""

from __future__ import annotations

import hashlib
import io
import json
import locale
import logging
import os
import runpy
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]


# ── 1. Packaging & verify_bundle ───────────────────────────────────────────


def test_specs_and_build_strip_keep_required_imageformats(tmp_path):
    import build_pyqt

    required = ("qjpeg.dll", "qwebp.dll", "qtiff.dll", "qgif.dll")
    for spec_name in ("Colorink.spec", "Colorink Onefile.spec"):
        text = (PROJECT_ROOT / spec_name).read_text(encoding="utf-8")
        for dll in required:
            assert f"'{dll}'" not in text, f"{dll} must not be stripped in {spec_name}"

    img_dir = tmp_path / "_internal" / "PyQt6" / "Qt6" / "plugins" / "imageformats"
    img_dir.mkdir(parents=True)
    for dll in (*required, "qpdf.dll", "qsvg.dll"):
        (img_dir / dll).write_bytes(b"dll")

    build_pyqt._strip_dist(str(tmp_path))

    for dll in required:
        assert (img_dir / dll).is_file(), f"_strip_dist must keep {dll}"
    assert not (img_dir / "qpdf.dll").exists()
    assert not (img_dir / "qsvg.dll").exists()


@pytest.mark.parametrize("spec_name", ["Colorink.spec", "Colorink Onefile.spec"])
def test_specs_use_abspath_specpath_and_dynamic_avatars(tmp_path, spec_name):
    text = (PROJECT_ROOT / spec_name).read_text(encoding="utf-8")
    assert "os.path.dirname(os.path.abspath(SPECPATH))" not in text
    assert "os.path.abspath(SPECPATH)" in text
    assert "core/data/avatars/miya.jpg" not in text
    assert "core/data/avatars/shenge.jpg" not in text

    watcher = tmp_path / "native_watcher" / "target" / "release" / "ColorinkWatcher.exe"
    watcher.parent.mkdir(parents=True)
    watcher.write_bytes(b"watcher-stub")

    avatars_dir = tmp_path / "core" / "data" / "avatars"
    avatars_dir.mkdir(parents=True)
    (avatars_dir / "miya.jpg").write_bytes(b"jpg-bytes")
    (avatars_dir / "custom_new.webp").write_bytes(b"webp-bytes")
    (avatars_dir / "notes.txt").write_text("not-an-image", encoding="utf-8")

    class _Stop(Exception):
        pass

    captured_avatars: list[str] = []

    def fake_analysis(*args, datas, **kwargs):
        for src, dest in datas:
            if dest.replace("\\", "/") == "core/data/avatars":
                captured_avatars.append(Path(src).name)
        raise _Stop

    with pytest.raises(_Stop):
        runpy.run_path(
            str(PROJECT_ROOT / spec_name),
            init_globals={
                "Analysis": fake_analysis,
                "SPECPATH": str(tmp_path),
                "workpath": str(tmp_path),
            },
        )

    assert sorted(captured_avatars) == ["custom_new.webp", "miya.jpg"]


@pytest.mark.parametrize("flavor", ["onedir", "onefile"])
def test_verify_bundle_checks_imageformats_and_sponsor_avatars(tmp_path, monkeypatch, flavor):
    from tools.release import verify_bundle

    watcher_payload = b"watcher"
    watcher_hash = hashlib.sha256(watcher_payload).hexdigest().encode("ascii")

    def _write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    # Set up synthetic project root with sponsors.json referencing a custom avatar.
    proj = tmp_path / "proj"
    _write(proj / "native_watcher/target/release/ColorinkWatcher.exe", watcher_payload)
    _write(
        proj / "core/data/sponsors.json",
        json.dumps({
            "schema": 1,
            "sponsors": [{"name": "Artist", "avatar": "avatars/custom_artist.jpg"}],
        }).encode("utf-8"),
    )
    _write(proj / "core/data/avatars/custom_artist.jpg", b"avatar-bytes")

    monkeypatch.setattr(verify_bundle, "PROJECT_ROOT", proj)
    required_plugins = ("qjpeg.dll", "qwebp.dll", "qtiff.dll", "qgif.dll")

    def _run_check(include_plugins: tuple[str, ...], include_avatar: bool) -> list[str]:
        verify_bundle._failures.clear()
        bundle_dir = tmp_path / f"bundle_{flavor}_{len(include_plugins)}_{int(include_avatar)}"
        base_files: dict[str, bytes] = {
            "watcher/ColorinkWatcher.exe": watcher_payload,
            "watcher/ColorinkWatcher.sha256": watcher_hash,
            "core/data/sponsors.json": (proj / "core/data/sponsors.json").read_bytes(),
        }
        if include_avatar:
            base_files["core/data/avatars/custom_artist.jpg"] = b"avatar-bytes"
        for dll in include_plugins:
            base_files[f"PyQt6/Qt6/plugins/imageformats/{dll}"] = b"dll"

        if flavor == "onedir":
            monkeypatch.setattr(verify_bundle, "ONEDIR_DIR", bundle_dir)
            _write(bundle_dir / "Colorink.exe", b"exe")
            _write(bundle_dir / "LICENSE", b"lic")
            for rel, data in base_files.items():
                _write(bundle_dir / "_internal" / rel, data)
            verify_bundle.check_onedir(["core/data/sponsors.json"])
        else:
            writer = pytest.importorskip("PyInstaller.archive.writers")
            exe = bundle_dir / "Colorink.exe"
            exe.parent.mkdir(parents=True, exist_ok=True)
            monkeypatch.setattr(verify_bundle, "ONEFILE_EXE", exe)
            entries = []
            staging = bundle_dir / "_stage"
            for rel, data in base_files.items():
                fp = staging / rel
                _write(fp, data)
                entries.append((rel, str(fp), True, "x"))
            writer.CArchiveWriter(str(exe), entries, "python3.dll")
            verify_bundle.check_onefile(["core/data/sponsors.json"])
        return list(verify_bundle._failures)

    # Missing imageformat DLLs -> fails
    failures = _run_check(include_plugins=("qjpeg.dll",), include_avatar=True)
    assert any("qwebp.dll" in f for f in failures)
    assert any("qtiff.dll" in f for f in failures)
    assert any("qgif.dll" in f for f in failures)

    # Missing referenced sponsor avatar -> fails
    failures = _run_check(include_plugins=required_plugins, include_avatar=False)
    assert any("custom_artist.jpg" in f for f in failures)

    # All required imageformats + referenced avatar present -> passes
    failures = _run_check(include_plugins=required_plugins, include_avatar=True)
    assert failures == []


# ── 2. Config durability, corruption backup & clamping ─────────────────────


def test_atomic_write_bytes_calls_fsync(tmp_path, monkeypatch):
    from core import config

    fsynced: list[int] = []
    real_fsync = os.fsync

    def spy_fsync(fd):
        fsynced.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    target = tmp_path / "durable.json"
    config._atomic_write_bytes(target, b'{"ok": true}')

    assert fsynced, "_atomic_write_bytes must call os.fsync before os.replace"
    assert target.read_bytes() == b'{"ok": true}'


def test_corrupt_hotkey_and_window_config_create_timestamped_backup_and_warn(
    tmp_path, monkeypatch, caplog
):
    from core import config

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    hk_path = tmp_path / config.HOTKEY_CFG_NAME
    win_path = tmp_path / config.CFG_NAME
    hk_path.write_text("{corrupt-hotkey", encoding="utf-8")
    win_path.write_text("{corrupt-window", encoding="utf-8")

    records: list[logging.LogRecord] = []

    class _Cap(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Cap(level=logging.WARNING)
    config._logger.addHandler(handler)
    try:
        hk_cfg = config.load_hotkey_config()
        win_cfg = config.load_window_config()
    finally:
        config._logger.removeHandler(handler)

    assert isinstance(hk_cfg, dict) and "pickKey" in hk_cfg
    assert win_cfg == {}

    hk_baks = list(tmp_path.glob(f"{config.HOTKEY_CFG_NAME}.corrupt-*.bak"))
    win_baks = list(tmp_path.glob(f"{config.CFG_NAME}.corrupt-*.bak"))
    assert len(hk_baks) == 1
    assert hk_baks[0].read_text(encoding="utf-8") == "{corrupt-hotkey"
    assert len(win_baks) == 1
    assert win_baks[0].read_text(encoding="utf-8") == "{corrupt-window"
    assert len(records) >= 2


def test_save_window_config_logs_warning_on_error(tmp_path, monkeypatch):
    from core import config

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(
        config, "_atomic_write_json", mock.Mock(side_effect=OSError("disk full"))
    )
    records: list[str] = []

    class _Cap(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = _Cap(level=logging.WARNING)
    config._logger.addHandler(handler)
    try:
        config.save_window_config({"x": 10})
    finally:
        config._logger.removeHandler(handler)

    assert any("disk full" in msg for msg in records)


def test_export_settings_to_file_uses_atomic_write_json(tmp_path, monkeypatch):
    from core import config

    calls = []
    real_atomic = config._atomic_write_json

    def spy_atomic(path, data):
        calls.append((path, data))
        return real_atomic(path, data)

    monkeypatch.setattr(config, "_atomic_write_json", spy_atomic)
    out = tmp_path / "export.json"
    config.export_settings_to_file({"pickKey": "F8"}, str(out))

    assert len(calls) == 1
    assert calls[0][0] == str(out)
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded["config"]["pickKey"] == "F8"


def test_sanitize_types_clamps_int_keys_and_preserves_drawing_startup_when_omitted():
    from core import config

    high = config.merge_imported_config({
        "schemaVersion": config.CONFIG_SCHEMA_VERSION,
        "uiScale": 9999,
        "fontSize": 500,
        "backgroundOpacity": 250,
        "pickerZoom": 99,
        "historyColumns": 999,
        "historyRows": 999,
        "sliderScrollStep": 50,
        "sliderSameSpace": 500,
        "sliderDiffSpace": 500,
        "panelTopGap": 500,
        # Intentionally omit openAtLogin (defaults to False)
        "drawingStartupPaths": [r"D:\Apps\sai2.exe"],
    })
    assert high["uiScale"] == 200
    assert high["fontSize"] == 150
    assert high["backgroundOpacity"] == 100
    assert high["pickerZoom"] == 20
    assert high["historyColumns"] == 24
    assert high["historyRows"] == 48
    assert high["sliderScrollStep"] == 10
    assert high["sliderSameSpace"] == 20
    assert high["sliderDiffSpace"] == 30
    assert high["panelTopGap"] == 30
    assert high["drawingStartupPaths"] == [r"D:\Apps\sai2.exe"]

    low = config.merge_imported_config({
        "schemaVersion": config.CONFIG_SCHEMA_VERSION,
        "uiScale": -10,
        "fontSize": 0,
        "backgroundOpacity": -5,
        "pickerZoom": 0,
        "historyColumns": 0,
        "historyRows": -2,
        "sliderScrollStep": 0,
        "sliderSameSpace": -1,
        "sliderDiffSpace": 0,
        "panelTopGap": -10,
        "openAtLogin": True,
        "drawingStartupPaths": [r"D:\Apps\sai2.exe"],
    })
    assert low["uiScale"] == 50
    assert low["fontSize"] == 50
    assert low["backgroundOpacity"] == 0
    assert low["pickerZoom"] == 2
    assert low["historyColumns"] == 3
    assert low["historyRows"] == 1
    assert low["sliderScrollStep"] == 1
    assert low["sliderSameSpace"] == 2
    assert low["sliderDiffSpace"] == 2
    assert low["panelTopGap"] == 0
    assert low["drawingStartupPaths"] == []


# ── 3. Diagnostics UI-thread safety ────────────────────────────────────────


def test_diagnostics_never_calls_blocking_sai2_status():
    from core import diagnostics

    class _Sai2WithLite:
        def status(self):
            raise AssertionError("blocking sai2.status() must NEVER be called!")

        def status_lite(self):
            return {
                "resolvedBy": "aob-lite",
                "reason": "ok",
                "colorAddr": "0x112233",
                "subAddr": "0x445566",
                "capabilities": ["main", "sub"],
            }

    thread = SimpleNamespace(
        software_mode="sai",
        csp_version="auto",
        sai2_version="auto",
        udm_version="auto",
        ps_version="auto",
        sai2_sync=_Sai2WithLite(),
    )
    report = diagnostics.collect_diagnostics(thread, {}, None, include_log=False)
    assert "aob-lite" in report
    assert "0x112233" in report
    assert "0x445566" in report
    assert "main,sub" in report

    class _Sai2ReadOnlyAttrs:
        resolved_by = "signature-x64"
        last_error = "access_denied"
        color_addr = 0xABCD
        sub_addr = 0xBEEF

        def status(self):
            raise AssertionError("blocking sai2.status() must NEVER be called!")

    thread2 = SimpleNamespace(
        software_mode="sai",
        csp_version="auto",
        sai2_version="auto",
        udm_version="auto",
        ps_version="auto",
        sai2_sync=_Sai2ReadOnlyAttrs(),
    )
    report2 = diagnostics.collect_diagnostics(thread2, {}, None, include_log=False)
    assert "signature-x64" in report2
    assert "access_denied" in report2
    assert "0xABCD" in report2
    assert "0xBEEF" in report2


# ── 4. Updater security, integrity, onedir script & panel guard ────────────


def test_updater_check_for_update_filters_untrusted_urls():
    from core import updater

    payload = json.dumps({
        "tag_name": "v99.0.0",
        "html_url": "http://evil.example/fake-release",
        "body": "notes",
        "assets": [
            {
                "name": "Colorink.exe",
                "browser_download_url": "https://github.com/yuebai777/colorink/releases/download/v99.0.0/Colorink.exe",
                "size": 100,
            },
            {
                "name": "EvilHttp.exe",
                "browser_download_url": "http://github.com/yuebai777/colorink/releases/download/v99.0.0/EvilHttp.exe",
                "size": 100,
            },
            {
                "name": "EvilFile.exe",
                "browser_download_url": "file:///C:/Windows/System32/calc.exe",
                "size": 100,
            },
            {
                "name": "EvilHost.exe",
                "browser_download_url": "https://evil.example/Colorink.exe",
                "size": 100,
            },
            {
                "name": "Colorink-Onedir.zip",
                "browser_download_url": "https://objects.githubusercontent.com/github-production-release-asset/Colorink-Onedir.zip",
                "size": 200,
            },
            {
                "name": "Colorink-Setup.exe",
                "browser_download_url": "https://release-assets.githubusercontent.com/a/Colorink-Setup.exe",
                "size": 300,
            },
        ],
    }).encode("utf-8")

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    with mock.patch.object(updater.urllib.request, "urlopen", return_value=_Resp(payload)):
        result = updater.check_for_update()

    assert result["release_url"] == updater.GITHUB_URL
    assert [a["name"] for a in result["assets"]] == [
        "Colorink.exe",
        "Colorink-Onedir.zip",
        "Colorink-Setup.exe",
    ]


@pytest.mark.parametrize("bad_url,sha256", [
    ("file:///C:/Windows/win.ini", None),
    ("http://github.com/yuebai777/colorink/releases/download/v1.0.0/Colorink.exe", None),
    ("https://evil.example/Colorink.exe", "a" * 64),
    ("https://gh-proxy.com/https://github.com/yuebai777/colorink/releases/download/v1.0.0/Colorink.exe", None),
    ("https://ghfast.top/https://github.com/yuebai777/colorink/releases/download/v1.0.0/Colorink.exe", "not-hex"),
])
def test_updater_download_rejects_untrusted_scheme_or_host(tmp_path, monkeypatch, bad_url, sha256):
    from core import updater

    called = []
    monkeypatch.setattr(
        updater.urllib.request,
        "urlopen",
        lambda *a, **kw: called.append(a) or (_ for _ in ()).throw(AssertionError("should not open")),
    )
    dest = tmp_path / "out.exe"
    result = updater.download_release(bad_url, str(dest), sha256=sha256)
    assert "error" in result
    assert called == []
    assert not dest.exists()


def test_updater_redirect_handler_blocks_downgrade_and_untrusted_hosts():
    from core import updater

    handler_cls = getattr(updater, "_TrustedRedirectHandler", None)
    assert handler_cls is not None, "updater must define a custom _TrustedRedirectHandler"
    assert issubclass(handler_cls, urllib.request.HTTPRedirectHandler)

    handler = handler_cls(allow_mirrors=False)
    orig_req = urllib.request.Request(
        "https://github.com/yuebai777/colorink/releases/download/v1.0.0/Colorink.exe"
    )

    # Allowed redirect to objects.githubusercontent.com
    ok_req = handler.redirect_request(
        orig_req, None, 302, "Found", {},
        "https://objects.githubusercontent.com/some/asset",
    )
    assert ok_req.full_url == "https://objects.githubusercontent.com/some/asset"

    # Blocked redirects: HTTPS->HTTP downgrade, file://, untrusted host, mirror without allow_mirrors
    for bad_target in (
        "http://objects.githubusercontent.com/some/asset",
        "file:///C:/Windows/win.ini",
        "https://evil.example/malware.exe",
        "https://gh-proxy.com/https://github.com/yuebai777/colorink/releases/download/v1.0.0/Colorink.exe",
    ):
        with pytest.raises(urllib.error.URLError):
            handler.redirect_request(orig_req, None, 302, "Found", {}, bad_target)


def test_download_once_overflow_reports_distinct_error_not_incomplete(tmp_path, monkeypatch):
    from core import updater

    class _BigResp(io.BytesIO):
        def __init__(self, data: bytes):
            super().__init__(data)
            self.headers = {"Content-Length": "100"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        updater.urllib.request,
        "urlopen",
        lambda req, timeout=60.0: _BigResp(b"X" * 200),
    )
    dest = tmp_path / "Colorink.exe"
    result = updater.download_release(
        "https://github.com/yuebai777/colorink/releases/download/v9.0.0/Colorink.exe",
        str(dest),
        total_size=100,
    )
    assert "error" in result
    assert "不完整" not in result["error"], "overflow must not report '下载不完整'"
    assert not dest.exists()


def test_onedir_update_script_bounded_wait_full_backup_and_error_log(tmp_path):
    from core import updater

    script_text = updater.build_onedir_update_script(
        str(tmp_path / "pkg.zip"),
        str(tmp_path / "Colorink" / "Colorink.exe"),
        current_pid=1234,
    )
    assert "Wait-Process -Id $currentPid" in script_text
    assert "update-error.log" in script_text
    # Bounded timeout instead of unbounded Wait-Process
    assert "Timeout" in script_text or "AddSeconds" in script_text

    shell = shutil.which("powershell.exe")
    if not shell:
        pytest.skip("Windows PowerShell unavailable")

    app = tmp_path / "Colorink"
    app.mkdir()
    (app / "Colorink.exe").write_bytes(b"old-exe")
    (app / "LICENSE").write_bytes(b"original-license")
    watcher_rel = Path("_internal/watcher/ColorinkWatcher.exe")
    (app / watcher_rel).parent.mkdir(parents=True, exist_ok=True)
    (app / watcher_rel).write_bytes(b"old-watcher")

    watcher_bytes = b"new-watcher"
    watcher_hash = hashlib.sha256(watcher_bytes).hexdigest()

    # Build a zip containing LICENSE + Colorink.exe + _internal, then trigger
    # a move failure on the second item to verify LICENSE was backed up and restored!
    pkg = tmp_path / "update.zip"
    with zipfile.ZipFile(pkg, "w") as z:
        z.writestr("Colorink/Colorink.exe", b"new-exe")
        z.writestr("Colorink/LICENSE", b"new-license")
        z.writestr("Colorink/_internal/watcher/ColorinkWatcher.exe", watcher_bytes)
        z.writestr("Colorink/_internal/watcher/ColorinkWatcher.sha256", watcher_hash)
        z.writestr("Colorink/zzz_trigger_fail.txt", b"boom")

    ps_file = tmp_path / "run_update.ps1"
    # Wrap Move-Item so moving zzz_trigger_fail.txt throws after LICENSE & Colorink.exe moved!
    preamble = (
        "$env:PSModulePath = Join-Path $PSHOME 'Modules'\n"
        "function Wait-Process {}\n"
        "function Start-Sleep {}\n"
        "function Start-Process {}\n"
        "function Move-Item {\n"
        "    param([string]$LiteralPath, [string]$Destination, [switch]$Force, [string]$ErrorAction)\n"
        "    if ($LiteralPath -like '*zzz_trigger_fail.txt') { throw 'simulated move failure' }\n"
        "    Microsoft.PowerShell.Management\\Move-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force\n"
        "}\n"
    )
    ps_file.write_text(
        preamble + updater.build_onedir_update_script(str(pkg), str(app / "Colorink.exe"), current_pid=0),
        encoding="utf-8-sig",
    )
    fake_appdata = tmp_path / "appdata"
    env = {**os.environ, "APPDATA": str(fake_appdata)}
    res = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ps_file)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert res.returncode != 0
    # LICENSE and Colorink.exe must BOTH be rolled back intact (never deleted!)
    assert (app / "LICENSE").read_bytes() == b"original-license"
    assert (app / "Colorink.exe").read_bytes() == b"old-exe"
    assert (app / watcher_rel).read_bytes() == b"old-watcher"
    err_log = fake_appdata / "Colorink" / "update-error.log"
    assert err_log.is_file()
    assert "simulated move failure" in err_log.read_text(encoding="utf-8", errors="replace")


def test_update_panel_in_flight_guard_and_flush_logs_before_exit(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QPushButton, QWidget
    from ui.settings import update_panel

    _app = QApplication.instance() or QApplication([])

    class _DummyPanel(QWidget, update_panel.UpdatePanelMixin):
        def __init__(self):
            super().__init__()
            self.btn_check_update = QPushButton(self)
            self._parent = None

        def _persist_config(self):
            pass

    panel = _DummyPanel()
    started = []

    class _FakeWorker:
        def __init__(self, *a, **kw):
            self.status = SimpleNamespace(connect=lambda cb: None)
            self.progress = SimpleNamespace(connect=lambda cb: None)
            self.done = SimpleNamespace(connect=lambda cb: None)
            self.finished = SimpleNamespace(connect=lambda cb: None)
            self._running = False

        def isRunning(self):
            return self._running

        def start(self):
            self._running = True
            started.append(self)

        def deleteLater(self):
            pass

    release = {
        "assets": [{
            "name": "Colorink.exe",
            "url": "https://github.com/yuebai777/colorink/releases/download/v2.0.0/Colorink.exe",
            "size": 1000,
        }],
        "release_url": "https://github.com/yuebai777/colorink/releases/tag/v2.0.0",
    }

    monkeypatch.setattr(update_panel, "_DownloadWorker", _FakeWorker)
    monkeypatch.setattr(
        update_panel.QFileDialog,
        "getSaveFileName",
        lambda *a, **kw: (str(tmp_path / "Colorink.exe"), ""),
    )

    panel._download_release(release, flavor="onefile")
    panel._download_release(release, flavor="onefile")  # second click while in-flight
    assert len(started) == 1

    # Also test flushing logging handlers before os._exit(0) on update launch.
    flushed = []

    class _SpyHandler(logging.Handler):
        def emit(self, record):
            pass

        def flush(self):
            flushed.append(True)

    spy = _SpyHandler()
    colorink_logger = logging.getLogger("colorink")
    colorink_logger.addHandler(spy)

    exited = []
    monkeypatch.setattr(os, "_exit", lambda code: exited.append(code))
    monkeypatch.setattr(update_panel.updater, "build_flavor", lambda exe: "onefile")
    monkeypatch.setattr(update_panel.updater, "can_self_update", lambda exe: True)
    monkeypatch.setattr(update_panel.updater, "launch_self_replace", lambda p, e: "script.bat")

    class _AutoAcceptBox:
        ButtonRole = update_panel.QMessageBox.ButtonRole

        def __init__(self, parent=None):
            self._buttons = []
            self._clicked = None

        def setWindowTitle(self, t):
            pass

        def setText(self, t):
            pass

        def addButton(self, text, role):
            btn = object()
            self._buttons.append((text, role, btn))
            if self._clicked is None:
                self._clicked = btn
            return btn

        def exec(self):
            return 0

        def clickedButton(self):
            return self._clicked

    monkeypatch.setattr(update_panel, "QMessageBox", _AutoAcceptBox)
    try:
        panel._pending_download_flavor = "onefile"
        panel._on_download_done({"path": str(tmp_path / "Colorink.exe")})
    finally:
        colorink_logger.removeHandler(spy)
        panel.close()

    assert exited == [0]
    assert flushed, "logging handlers must be flushed before os._exit(0)"


# ── 5. Startup, Single-Instance, i18n, InputZones, Sponsors, Logging, Crash ─


def test_main_faulthandler_closes_file_when_enable_fails(tmp_path, monkeypatch):
    import faulthandler
    import main as main_mod
    from core import config

    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(main_mod, "_FAULTHANDLER_FILES", [])
    opened = []
    real_open = open

    def spy_open(path, *a, **kw):
        fh = real_open(path, *a, **kw)
        if str(path).endswith("faulthandler.log"):
            opened.append(fh)
        return fh

    monkeypatch.setattr("builtins.open", spy_open)
    monkeypatch.setattr(
        faulthandler, "enable", mock.Mock(side_effect=RuntimeError("enable failed"))
    )

    main_mod._install_faulthandler_log()
    assert len(opened) == 1
    assert opened[0].closed is True
    assert main_mod._FAULTHANDLER_FILES == []


def test_main_instance_lock_handles_lock_failure_null_data_and_pid_reuse(monkeypatch):
    import main as main_mod

    # 1) shared_mem.lock() returning False or data() returning None must not crash
    class _BrokenShm:
        def __init__(self, key):
            self.detached = False

        def create(self, size):
            return True

        def lock(self):
            return False

        def unlock(self):
            pass

        def data(self):
            return None

        def detach(self):
            self.detached = True

    monkeypatch.setattr(main_mod, "QSharedMemory", _BrokenShm)
    assert main_mod._acquire_instance_lock(activate_existing=False) is None

    class _NullDataShm(_BrokenShm):
        def lock(self):
            return True

        def data(self):
            return None

    monkeypatch.setattr(main_mod, "QSharedMemory", _NullDataShm)
    assert main_mod._acquire_instance_lock(activate_existing=False) is None

    # 2) PID reuse: existing PID belongs to an unrelated executable (e.g. notepad.exe)
    assert hasattr(main_mod, "_is_same_app_process")
    monkeypatch.setattr(
        main_mod, "_query_process_image_path", lambda pid: (True, r"C:\Windows\System32\notepad.exe")
    )
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\Colorink\Colorink.exe")
    assert main_mod._is_same_app_process(99999) is False

    # Same executable name -> treated as existing Colorink instance
    monkeypatch.setattr(
        main_mod, "_query_process_image_path", lambda pid: (True, r"D:\Portable\Colorink.exe")
    )
    assert main_mod._is_same_app_process(99999) is True


def test_main_threading_excepthook_and_persistent_frozen_fallback_dir(tmp_path, monkeypatch):
    import main as main_mod
    from core import config

    # Verify threading.excepthook wiring exists in main.py
    main_src = (PROJECT_ROOT / "main.py").read_text(encoding="utf-8")
    assert "threading.excepthook" in main_src
    assert hasattr(main_mod, "_log_thread_exception")

    logged = []
    monkeypatch.setattr(main_mod, "_log_exception", lambda t, v, tb: logged.append((t, v)))
    main_mod._log_thread_exception(
        SimpleNamespace(exc_type=ValueError, exc_value=ValueError("bg-boom"), exc_traceback=None)
    )
    assert len(logged) == 1 and logged[0][0] is ValueError

    # Verify frozen fallback log dir does NOT write to ephemeral sys._MEIPASS
    meipass = tmp_path / "meipass_temp"
    exe_dir = tmp_path / "install_dir"
    meipass.mkdir()
    exe_dir.mkdir()

    monkeypatch.setattr(main_mod, "_log_exception", main_mod._log_exception)  # ensure real
    monkeypatch.undo()  # restore _log_exception cleanly
    monkeypatch.setattr(config, "get_user_data_dir", mock.Mock(side_effect=RuntimeError("no cfg")))
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "Colorink.exe"))
    monkeypatch.chdir(meipass)

    try:
        raise RuntimeError("frozen-crash-test")
    except RuntimeError as exc:
        main_mod._log_exception(type(exc), exc, exc.__traceback__)

    assert not (meipass / "stderr.log").exists(), "must not write fallback crash log into _MEIPASS"
    assert (exe_dir / "stderr.log").is_file()
    assert "frozen-crash-test" in (exe_dir / "stderr.log").read_text(encoding="utf-8")


def test_i18n_detect_language_no_setlocale_and_remove_listener(monkeypatch):
    from core import i18n

    monkeypatch.setattr(
        locale,
        "setlocale",
        mock.Mock(side_effect=AssertionError("locale.setlocale must not be called")),
    )
    # Test Windows LANGID detection without mutating process locale
    if sys.platform == "win32":
        fake_k32 = SimpleNamespace(GetUserDefaultUILanguage=lambda: 0x0409)  # en-US
        monkeypatch.setattr(i18n, "_win32_ui_lang_id", lambda: 0x0409)
        assert i18n._detect_language() == i18n.LANG_EN
        monkeypatch.setattr(i18n, "_win32_ui_lang_id", lambda: 0x0804)  # zh-CN
        assert i18n._detect_language() == i18n.LANG_ZH
        _ = fake_k32
    else:
        assert i18n._detect_language() in (i18n.LANG_ZH, i18n.LANG_EN)

    # remove_language_listener
    calls = []

    def cb():
        calls.append(1)

    prev = i18n.get_language()
    try:
        i18n.set_language(i18n.LANG_ZH)
        i18n.add_language_listener(cb)
        i18n.set_language(i18n.LANG_EN)
        assert calls == [1]
        i18n.remove_language_listener(cb)
        i18n.remove_language_listener(cb)  # idempotent no-op
        i18n.set_language(i18n.LANG_ZH)
        assert calls == [1]
    finally:
        i18n.remove_language_listener(cb)
        i18n.set_language(prev)


def test_input_zones_nonblocking_start_and_query_full_process_image_name(monkeypatch):
    from core import input_zones

    caller_thread = threading.current_thread()
    refresh_threads = []
    done = threading.Event()

    def fake_refresh():
        refresh_threads.append(threading.current_thread())
        done.set()

    monkeypatch.setattr(input_zones, "_AVAILABLE", True)
    monkeypatch.setattr(input_zones, "_refresh_thread", None)
    monkeypatch.setattr(input_zones, "_refresh_snapshot", fake_refresh)
    monkeypatch.setattr(input_zones, "_TASKBAR_CACHE_TTL", 60.0)

    input_zones.start_background_refresh()
    assert done.wait(timeout=3.0), "background refresh thread did not run"
    assert all(t is not caller_thread for t in refresh_threads), (
        "start_background_refresh must NOT run _refresh_snapshot synchronously on caller thread"
    )

    # Verify _process_image_name uses QueryFullProcessImageNameW (not GetModuleFileNameEx)
    src = (PROJECT_ROOT / "core" / "input_zones.py").read_text(encoding="utf-8")
    assert "QueryFullProcessImageNameW" in src
    assert "GetModuleFileNameEx" not in src

    if sys.platform == "win32" and input_zones.win32process is not None:
        monkeypatch.setattr(
            input_zones.win32process, "GetWindowThreadProcessId", lambda hwnd: (0, os.getpid())
        )
        name = input_zones._process_image_name(12345)
        assert name == os.path.basename(sys.executable).lower()


def test_sponsors_afdian_deadline_and_serialized_refresh_lock(tmp_path, monkeypatch):
    from core import config, sponsors

    # 1) Total wall-clock deadline cuts pagination short
    now = [100.0]

    def fake_monotonic():
        return now[0]

    pages_fetched = []

    def fake_fetch_json(url, *, timeout, opener=None, headers=None):
        pages_fetched.append((url, timeout))
        now[0] += 7.0  # first page takes 7s, second hits 12s deadline
        return {
            "ec": 200,
            "data": {"list": [{"name": f"User{len(pages_fetched)}"}], "has_more": True},
        }

    monkeypatch.setattr(sponsors.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(sponsors, "_fetch_json", fake_fetch_json)

    names = sponsors._fetch_afdian_web_names(timeout=4.0, max_pages=20)
    assert names == ["User1", "User2"]
    assert len(pages_fetched) == 2  # stopped at deadline, never fetched 20 pages + top

    # 2) refresh_sponsors serializes cache read-modify-write via a module-level Lock
    assert isinstance(getattr(sponsors, "_refresh_lock", None), type(threading.Lock()))
    monkeypatch.setattr(config, "get_user_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(sponsors, "_data_path", lambda: tmp_path / "missing_bundled.json")

    in_critical = 0
    max_concurrent = 0
    probe_lock = threading.Lock()
    real_write = config._atomic_write_json

    def slow_write(path, data):
        nonlocal in_critical, max_concurrent
        with probe_lock:
            in_critical += 1
            max_concurrent = max(max_concurrent, in_critical)
        time.sleep(0.05)
        real_write(path, data)
        with probe_lock:
            in_critical -= 1

    monkeypatch.setattr(config, "_atomic_write_json", slow_write)
    monkeypatch.setattr(
        sponsors, "_fetch_remote_doc", lambda timeout, opener: ("2026-12-01", [{"name": "A"}])
    )
    monkeypatch.setattr(sponsors, "_fetch_afdian_web_names", lambda timeout, opener: ["B"])

    threads = [threading.Thread(target=sponsors.refresh_sponsors) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert max_concurrent == 1


def test_logging_utils_force_file_upgrades_null_handler_and_thread_safe_rotation(
    tmp_path, monkeypatch
):
    from core import logging_utils

    # 1) configure_logging(force_file=True) upgrades lone NullHandler to RotatingFileHandler
    root = logging.getLogger(logging_utils._ROOT_LOGGER_NAME)
    old_handlers = list(root.handlers)
    old_configured = logging_utils._configured
    log_file = tmp_path / "upgraded.log"
    try:
        root.handlers.clear()
        root.addHandler(logging.NullHandler())
        logging_utils._configured = True
        monkeypatch.setattr(logging_utils, "_resolve_app_log_path", lambda: str(log_file))

        logging_utils.configure_logging(force_file=True)
        assert len(root.handlers) == 1
        assert isinstance(root.handlers[0], RotatingFileHandler)
    finally:
        for h in list(root.handlers):
            if h not in old_handlers:
                h.close()
        root.handlers[:] = old_handlers
        logging_utils._configured = old_configured

    # 2) Thread-safe concurrent append + rotation
    assert getattr(logging_utils, "_file_io_lock", None) is not None
    rot_log = tmp_path / "concurrent.log"
    errors: list[Exception] = []

    def worker(idx: int):
        try:
            for j in range(25):
                logging_utils.append_rotating_log(
                    str(rot_log), f"t{idx}-line-{j}\n", max_bytes=64, backups=2
                )
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert errors == []
    assert rot_log.is_file()


def test_crash_report_atomic_write_and_stale_marker_cleanup(tmp_path, monkeypatch):
    from core import crash_report

    replaced = []
    real_replace = os.replace

    def spy_replace(src, dst):
        replaced.append((src, dst))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    crash_report.write_crash_marker("trace", user_data_dir=str(tmp_path), timestamp=1000.0)

    assert len(replaced) == 1
    assert Path(replaced[0][1]) == tmp_path / crash_report.CRASH_MARKER_NAME
    assert list(tmp_path.glob("*.tmp")) == []

    # Expiring a >7-day stale marker must also remove the file from disk
    stale_now = 1000.0 + crash_report.DEFAULT_MAX_AGE_SECONDS + 10.0
    assert crash_report.detect_previous_crash(str(tmp_path), now=stale_now) is None
    assert not (tmp_path / crash_report.CRASH_MARKER_NAME).exists()


# ── 6. Feedback Worker hardening (tools/feedback-worker/worker.js) ─────────


def test_feedback_worker_hardening_via_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")

    worker_url = (PROJECT_ROOT / "tools" / "feedback-worker" / "worker.js").resolve().as_uri()
    harness = r"""
import assert from 'node:assert/strict';

const workerUrl = process.env.WORKER_URL;
const cacheStore = new Map();
globalThis.caches = {
  default: {
    async match(req) {
      return cacheStore.get(req.url) || undefined;
    },
    async put(req, res) {
      cacheStore.set(req.url, res);
    },
  },
};

const fetchCalls = [];
let nextFetchImpl = null;
globalThis.fetch = async (url, init) => {
  fetchCalls.push({ url: String(url), init, cacheSizeAtFetch: cacheStore.size });
  if (nextFetchImpl) return nextFetchImpl(String(url), init);
  throw new Error('unexpected fetch');
};

const mod = await import(workerUrl);
const worker = mod.default;

const baseEnv = {
  GITHUB_TOKEN: 'ghp_secret_token',
  GITHUB_REPO: 'yuebai777/colorink',
  ALLOWED_ORIGINS: 'https://yuebai777.github.io',
};

function makeReq(body, { method = 'POST', origin = 'https://yuebai777.github.io', ip = '1.2.3.4', headers = {} } = {}) {
  const h = new Headers({ 'Content-Type': 'application/json', 'cf-connecting-ip': ip, ...headers });
  if (origin) h.set('Origin', origin);
  return new Request('https://worker.example/feedback', {
    method,
    headers: h,
    body: method === 'POST' ? (typeof body === 'string' ? body : JSON.stringify(body)) : undefined,
  });
}

const ctx = { waitUntil(p) { return p; } };

// 1. CORS preflight still works
{
  const res = await worker.fetch(makeReq(null, { method: 'OPTIONS' }), baseEnv, ctx);
  assert.equal(res.status, 204);
  assert.equal(res.headers.get('Access-Control-Allow-Origin'), 'https://yuebai777.github.io');
}

// 2. Rejects array body and non-string content ({} must NOT become "[object Object]")
{
  cacheStore.clear();
  const resArr = await worker.fetch(makeReq('["bad"]', { ip: '10.0.0.1' }), baseEnv, ctx);
  assert.equal(resArr.status, 400);

  cacheStore.clear();
  const resObj = await worker.fetch(makeReq({ content: {} }, { ip: '10.0.0.2' }), baseEnv, ctx);
  assert.equal(resObj.status, 400);
}

// 3. Oversized body rejected before JSON parsing (413)
{
  cacheStore.clear();
  const huge = 'x'.repeat(25 * 1024);
  const res = await worker.fetch(makeReq(huge, { ip: '10.0.0.3' }), baseEnv, ctx);
  assert.equal(res.status, 413);
}

// 4. Rate limit recorded BEFORE upstream calls + Turnstile/GitHub receive AbortSignal + generic errors (no leak)
{
  cacheStore.clear();
  fetchCalls.length = 0;
  const envWithTurnstile = { ...baseEnv, TURNSTILE_SECRET: 'ts_secret' };
  nextFetchImpl = async (url, init) => {
    if (url.includes('turnstile')) {
      return new Response(JSON.stringify({ success: true }), { status: 200 });
    }
    return new Response(JSON.stringify({ message: 'LEAKED_GITHUB_SECRET_ERROR' }), { status: 401 });
  };
  const res1 = await worker.fetch(
    makeReq({ type: 'bug', content: 'Valid bug report content', turnstileToken: 'tok' }, { ip: '10.0.0.4' }),
    envWithTurnstile,
    ctx,
  );
  assert.ok(res1.status >= 500);
  const data1 = await res1.json();
  assert.equal(data1.success, false);
  assert.ok(!data1.message.includes('LEAKED_GITHUB_SECRET_ERROR'), 'must not leak upstream GitHub error');
  assert.equal(fetchCalls.length, 2);
  assert.ok(fetchCalls[0].cacheSizeAtFetch >= 1, 'rate-limit must be recorded before Turnstile fetch');
  assert.ok(fetchCalls[0].init && fetchCalls[0].init.signal instanceof AbortSignal, 'Turnstile fetch needs AbortSignal');
  assert.ok(fetchCalls[1].init && fetchCalls[1].init.signal instanceof AbortSignal, 'GitHub fetch needs AbortSignal');

  // Even though GitHub failed, second request from same IP must be rate-limited (429)!
  const res2 = await worker.fetch(
    makeReq({ type: 'bug', content: 'Second burst attempt', turnstileToken: 'tok' }, { ip: '10.0.0.4' }),
    envWithTurnstile,
    ctx,
  );
  assert.equal(res2.status, 429);
}

// 5. Internal thrown exception does not leak err.message
{
  cacheStore.clear();
  nextFetchImpl = async () => { throw new Error('LEAKED_INTERNAL_SOCKET_DETAIL'); };
  const res = await worker.fetch(
    makeReq({ type: 'bug', content: 'Trigger internal error path' }, { ip: '10.0.0.5' }),
    baseEnv,
    ctx,
  );
  assert.equal(res.status, 500);
  const data = await res.json();
  assert.ok(!data.message.includes('LEAKED_INTERNAL_SOCKET_DETAIL'));
}

// 6. Legitimate browser submission succeeds, fences markdown, and neutralizes @mentions / ### spoofing
{
  cacheStore.clear();
  fetchCalls.length = 0;
  let capturedIssueBody = '';
  nextFetchImpl = async (url, init) => {
    const sent = JSON.parse(init.body);
    capturedIssueBody = sent.body;
    return new Response(JSON.stringify({ html_url: 'https://github.com/yuebai777/colorink/issues/99', number: 99 }), { status: 201 });
  };
  const malicious = 'Hello @octocat!\n```\n### Spoofed Header\n@admin';
  const res = await worker.fetch(
    makeReq({ type: 'bug', content: malicious, contact: '@pingme', url: 'https://yuebai777.github.io/' }, { ip: '10.0.0.6' }),
    baseEnv,
    ctx,
  );
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.success, true);
  assert.equal(data.issue_number, 99);
  assert.ok(!capturedIssueBody.includes('@octocat'), 'raw @mention in content must be neutralized');
  assert.ok(!capturedIssueBody.includes('@admin'), 'raw @mention after backticks must be neutralized');
  assert.ok(!capturedIssueBody.includes('@pingme'), 'raw @mention in contact must be neutralized');
  // Must be fenced with a longer backtick fence (````) so ``` cannot break out to render ### Spoofed Header
  assert.ok(capturedIssueBody.includes('````text\n'), 'content with triple backticks must be fenced with 4+ backticks');
}

console.log('WORKER_OK');
"""
    res = subprocess.run(
        [node, "--input-type=module", "-e", harness],
        env={**os.environ, "WORKER_URL": worker_url},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert res.returncode == 0, f"Node worker test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "WORKER_OK" in res.stdout
