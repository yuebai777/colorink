"""Update check enhancements: asset selection, asset list in the check
result, and chunked release download (against a local HTTP server).
"""

import functools
import hashlib
import http.server
import json
import threading
from unittest.mock import patch

import pytest

from core import updater


# ── Asset selection ────────────────────────────────────────────────────────


def test_find_installer_asset_prefers_onefile_exe():
    assets = [
        {"name": "Colorink.zip", "url": "https://x/Colorink.zip"},
        {"name": "Colorink.exe", "url": "https://x/Colorink.exe"},
        {"name": "Colorink Onefile.exe", "url": "https://x/onefile.exe"},
    ]

    picked = updater.find_installer_asset(assets)

    assert picked is not None
    assert picked["name"] == "Colorink Onefile.exe"


def test_find_installer_asset_falls_back_to_any_exe():
    assets = [
        {"name": "Colorink.zip", "url": "https://x/Colorink.zip"},
        {"name": "Colorink_1.6.5.exe", "url": "https://x/Colorink_1.6.5.exe"},
    ]

    picked = updater.find_installer_asset(assets)

    assert picked is not None
    assert picked["name"] == "Colorink_1.6.5.exe"


def test_find_installer_asset_returns_none_without_exe():
    assets = [{"name": "Colorink.zip", "url": "https://x/Colorink.zip"}]

    assert updater.find_installer_asset(assets) is None


def test_find_installer_asset_ignores_missing_names():
    assets = [
        {"url": "https://x/a.exe"},
        {"name": "Colorink.exe", "url": "https://x/b.exe"},
    ]

    picked = updater.find_installer_asset(assets)

    assert picked is not None
    assert picked["name"] == "Colorink.exe"


def test_find_installer_asset_onefile_prefers_largest_exe():
    """A onefile build must never download the small onedir stub, so when
    no asset is explicitly named onefile the largest portable EXE wins."""
    assets = [
        {"name": "Colorink.exe", "url": "https://x/stub.exe", "size": 6_578_040},
        {"name": "Colorink-Portable.exe", "url": "https://x/full.exe", "size": 39_303_661},
    ]

    picked = updater.find_installer_asset(assets, flavor="onefile")

    assert picked is not None
    assert picked["name"] == "Colorink-Portable.exe"


def test_find_installer_asset_onefile_excludes_setup_exe_even_if_larger():
    """A onefile build must NEVER pick an Inno Setup installer EXE, even if
    the setup wizard happens to be larger than the portable EXE."""
    assets = [
        {"name": "Colorink.exe", "url": "https://x/onefile.exe", "size": 38_000_000},
        {"name": "Colorink-Setup.exe", "url": "https://x/setup.exe", "size": 45_000_000},
        {"name": "Colorink-Onedir.zip", "url": "https://x/onedir.zip", "size": 39_000_000},
    ]

    picked = updater.find_installer_asset(assets, flavor="onefile")

    assert picked is not None
    assert picked["name"] == "Colorink.exe"


def test_find_installer_asset_installer_picks_setup_exe():
    assets = [
        {"name": "Colorink.exe", "url": "https://x/onefile.exe", "size": 40_400_000},
        {"name": "Colorink-Setup.exe", "url": "https://x/setup.exe", "size": 31_400_000},
        {"name": "Colorink-Onedir.zip", "url": "https://x/onedir.zip", "size": 40_300_000},
    ]

    picked = updater.find_installer_asset(assets, flavor="installer")

    assert picked is not None
    assert picked["name"] == "Colorink-Setup.exe"


def test_find_installer_asset_installer_returns_none_without_setup_exe():
    """An installed copy must not mistakenly feed a portable EXE to the
    Inno Setup silent-upgrade runner."""
    assets = [
        {"name": "Colorink.exe", "url": "https://x/onefile.exe", "size": 40_400_000},
        {"name": "Colorink-Onedir.zip", "url": "https://x/onedir.zip", "size": 40_300_000},
    ]

    assert updater.find_installer_asset(assets, flavor="installer") is None


def test_find_installer_asset_onedir_fallback_excludes_setup_exe():
    assets = [
        {"name": "Colorink-Setup.exe", "url": "https://x/setup.exe", "size": 31_400_000},
        {"name": "Colorink.exe", "url": "https://x/onefile.exe", "size": 40_400_000},
    ]

    picked = updater.find_installer_asset(assets, flavor="onedir")

    assert picked is not None
    assert picked["name"] == "Colorink.exe"


def test_find_installer_asset_onedir_prefers_onedir_zip():
    assets = [
        {"name": "Colorink.exe", "url": "https://x/Colorink.exe", "size": 39_318_700},
        {"name": "Colorink-Onedir.zip", "url": "https://x/Colorink-Onedir.zip", "size": 39_403_439},
    ]

    picked = updater.find_installer_asset(assets, flavor="onedir")

    assert picked is not None
    assert picked["name"] == "Colorink-Onedir.zip"


def test_find_installer_asset_onedir_falls_back_to_exe_without_zip():
    assets = [
        {"name": "Colorink.exe", "url": "https://x/Colorink.exe", "size": 39_318_700},
    ]

    picked = updater.find_installer_asset(assets, flavor="onedir")

    assert picked is not None
    assert picked["name"] == "Colorink.exe"


def test_find_installer_asset_onedir_ignores_unrelated_source_zip():
    assets = [
        {"name": "Source code.zip", "url": "https://x/source.zip", "size": 999},
        {"name": "Colorink-Onedir.zip", "url": "https://x/Colorink-Onedir.zip", "size": 39_403_439},
    ]

    picked = updater.find_installer_asset(assets, flavor="onedir")

    assert picked is not None
    assert picked["name"] == "Colorink-Onedir.zip"


def test_find_installer_asset_onedir_ignores_github_source_zip_and_falls_back_to_exe():
    """GitHub auto-generates ``colorink-<tag>.zip`` source archives.  Without
    a real onedir zip the updater must fall back to the EXE, not download the
    source archive and later destroy the onedir installation."""
    assets = [
        {"name": "colorink-1.6.7.zip", "url": "https://x/source.zip", "size": 12_345},
        {"name": "Colorink.exe", "url": "https://x/Colorink.exe", "size": 39_318_700},
    ]

    picked = updater.find_installer_asset(assets, flavor="onedir")

    assert picked is not None
    assert picked["name"] == "Colorink.exe"


def test_find_installer_asset_onedir_accepts_windows_build_zip():
    assets = [
        {"name": "colorink-1.6.7.zip", "url": "https://x/source.zip", "size": 12_345},
        {"name": "Colorink-Windows.zip", "url": "https://x/Colorink-Windows.zip", "size": 39_403_439},
        {"name": "Colorink.exe", "url": "https://x/Colorink.exe", "size": 39_318_700},
    ]

    picked = updater.find_installer_asset(assets, flavor="onedir")

    assert picked is not None
    assert picked["name"] == "Colorink-Windows.zip"


def test_build_flavor_detects_installer_via_marker(tmp_path):
    exe_dir = tmp_path / "Colorink"
    exe_dir.mkdir()
    (exe_dir / "_internal").mkdir()
    (exe_dir / updater.INSTALL_MARKER_NAME).write_text(
        json.dumps({"flavor": "installer", "scope": "currentuser"}),
        encoding="utf-8",
    )
    assert updater.build_flavor(str(exe_dir / "Colorink.exe")) == "installer"


def test_build_flavor_detects_installer_via_unins000(tmp_path):
    exe_dir = tmp_path / "Colorink"
    exe_dir.mkdir()
    (exe_dir / "_internal").mkdir()
    (exe_dir / "unins000.exe").write_bytes(b"stub")
    assert updater.build_flavor(str(exe_dir / "Colorink.exe")) == "installer"


def test_build_flavor_detects_onedir(tmp_path):
    exe_dir = tmp_path / "Colorink"
    exe_dir.mkdir()
    (exe_dir / "_internal").mkdir()
    assert updater.build_flavor(str(exe_dir / "Colorink.exe")) == "onedir"


def test_build_flavor_defaults_to_onefile(tmp_path):
    assert updater.build_flavor(str(tmp_path / "Colorink.exe")) == "onefile"


def test_detect_install_scope_reads_marker_and_falls_back(tmp_path, monkeypatch):
    exe_dir = tmp_path / "Colorink"
    exe_dir.mkdir()
    exe = str(exe_dir / "Colorink.exe")

    marker = exe_dir / updater.INSTALL_MARKER_NAME
    marker.write_text(json.dumps({"scope": "allusers"}), encoding="utf-8")
    assert updater.detect_install_scope(exe) == "allusers"

    marker.write_text(json.dumps({"scope": "currentuser"}), encoding="utf-8")
    assert updater.detect_install_scope(exe) == "currentuser"

    marker.unlink()
    monkeypatch.setattr(updater, "_dir_writable", lambda _d: False)
    assert updater.detect_install_scope(exe) == "allusers"
    monkeypatch.setattr(updater, "_dir_writable", lambda _d: True)
    assert updater.detect_install_scope(exe) == "currentuser"


# ── check_for_update asset extraction ──────────────────────────────────────


def test_check_for_update_extracts_assets():
    # 远端 tag 故意用一个永远比 APP_VERSION 大的版本，这样每次发版
    # 都不用改这个测试（历史上它写死成"下一个 patch"，发到那个版本就红）。
    fake_response = _FakeResponse(json.dumps({
        "tag_name": "v99.0.0",
        "html_url": "https://github.com/yuebai777/colorink/releases/tag/v99.0.0",
        "body": "notes",
        "assets": [
            {"name": "Colorink.exe",
             "browser_download_url": "https://github.com/yuebai777/colorink/releases/download/v99.0.0/Colorink.exe",
             "size": 100},
            {"name": "Colorink.zip",
             "browser_download_url": "https://github.com/yuebai777/colorink/releases/download/v99.0.0/Colorink.zip",
             "size": 200},
            {"name": "broken", "browser_download_url": "", "size": 0},
        ],
    }))

    with patch.object(updater.urllib.request, "urlopen", return_value=fake_response):
        result = updater.check_for_update()

    assert result["has_update"] is True
    assert [a["name"] for a in result["assets"]] == ["Colorink.exe", "Colorink.zip"]


# ── Download ───────────────────────────────────────────────────────────────


class _StaticHandler(http.server.BaseHTTPRequestHandler):
    payload = b""

    def do_GET(self):
        if self.path.startswith("/missing"):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, *args):  # silence request logging
        pass


@pytest.fixture
def http_server(monkeypatch):
    payload = b"colorink-payload-" * 4096
    handler = functools.partial(_StaticHandler)
    handler = type("BoundHandler", (_StaticHandler,), {"payload": payload})
    server = http.server.HTTPServer(("127.0.0.1", 0), handler)
    local_prefix = f"http://127.0.0.1:{server.server_address[1]}/"
    orig_trusted = updater._is_trusted_url
    monkeypatch.setattr(
        updater,
        "_is_trusted_url",
        lambda url, *, allow_mirrors=False: (
            url.startswith(local_prefix) or orig_trusted(url, allow_mirrors=allow_mirrors)
        ),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, payload
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_download_release_saves_file(http_server, tmp_path):
    server, payload = http_server
    url = f"http://127.0.0.1:{server.server_address[1]}/Colorink.exe"
    dest = tmp_path / "Colorink.exe"

    result = updater.download_release(url, str(dest))

    assert "error" not in result
    assert result["path"] == str(dest)
    assert result["bytes"] == len(payload)
    assert dest.read_bytes() == payload


def test_download_release_reports_progress(http_server, tmp_path):
    server, payload = http_server
    url = f"http://127.0.0.1:{server.server_address[1]}/Colorink.exe"
    dest = tmp_path / "Colorink.exe"
    progress = []

    result = updater.download_release(
        url, str(dest), total_size=len(payload),
        progress_cb=lambda done, total: progress.append((done, total)),
    )

    assert "error" not in result
    assert progress, "progress callback never fired"
    assert progress[-1] == (len(payload), len(payload))


def test_download_release_reports_404(http_server, tmp_path):
    server, _ = http_server
    url = f"http://127.0.0.1:{server.server_address[1]}/missing"
    dest = tmp_path / "Colorink.exe"

    result = updater.download_release(url, str(dest))

    assert "error" in result
    assert not dest.exists()


def test_download_release_rejects_size_mismatch(http_server, tmp_path):
    server, payload = http_server
    url = f"http://127.0.0.1:{server.server_address[1]}/Colorink.exe"
    dest = tmp_path / "Colorink.exe"

    result = updater.download_release(url, str(dest), total_size=len(payload) + 10)

    assert "error" in result
    assert not dest.exists()
    assert not (tmp_path / "Colorink.exe.part").exists()


def test_download_release_rejects_bad_sha256(http_server, tmp_path):
    server, _ = http_server
    url = f"http://127.0.0.1:{server.server_address[1]}/Colorink.exe"
    dest = tmp_path / "Colorink.exe"

    result = updater.download_release(url, str(dest), sha256="0" * 64)

    assert "error" in result
    assert not dest.exists()
    assert not (tmp_path / "Colorink.exe.part").exists()


def test_download_release_accepts_matching_sha256(http_server, tmp_path):
    server, payload = http_server
    url = f"http://127.0.0.1:{server.server_address[1]}/Colorink.exe"
    dest = tmp_path / "Colorink.exe"
    digest = hashlib.sha256(payload).hexdigest()

    result = updater.download_release(url, str(dest), sha256=digest)

    assert "error" not in result
    assert dest.read_bytes() == payload
    assert not (tmp_path / "Colorink.exe.part").exists()


class _FakeResponse:
    def __init__(self, raw: str):
        self._raw = raw.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._raw
