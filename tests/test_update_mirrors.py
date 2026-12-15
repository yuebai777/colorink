"""Exercise the updater's parallel source selection without contacting public hosts."""

import hashlib
import io
import threading

import pytest

from core import updater
from ui.settings.update_panel import _DownloadWorker


ASSET = "https://github.com/yuebai777/colorink/releases/download/v9.0.0/Colorink-Setup.exe"
PAYLOAD = b"MZ" + b"x" * 300000
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


class Response(io.BytesIO):
    def __init__(self, data, *, partial=False):
        super().__init__(data)
        self.status = 206 if partial else 200
        self.headers = {"Content-Length": str(len(data))}
        if partial:
            self.headers["Content-Range"] = f"bytes 0-{len(data)-1}/{len(PAYLOAD)}"


@pytest.fixture
def network(monkeypatch):
    probes, downloads = [], []
    attempts = {}

    def fetch(req, timeout):
        url = req.full_url
        byte_range = req.get_header("Range")
        if byte_range:
            probes.append(url)
            stop = int(byte_range.removeprefix("bytes=0-")) + 1
            return Response(PAYLOAD[:stop], partial=True)
        downloads.append(url)
        data = attempts.get(url, PAYLOAD)
        if isinstance(data, Exception):
            raise data
        return Response(data)

    monkeypatch.setattr(updater.urllib.request, "urlopen", fetch)
    return probes, downloads, attempts


def test_first_completed_sample_wins_without_waiting_for_stalled_github(network, monkeypatch, tmp_path):
    probes, downloads, _ = network
    fetch = updater.urllib.request.urlopen
    release = threading.Event()
    stalled = threading.Event()
    started = threading.Barrier(3, timeout=2)

    def racing(req, timeout):
        resp = fetch(req, timeout)
        if req.get_header("Range"):
            started.wait()
            if req.full_url == ASSET:
                if not release.wait(2):
                    stalled.set()
            elif req.full_url.startswith("https://ghfast.top/"):
                return Response(b"<html>error</html>")
        return resp

    monkeypatch.setattr(updater.urllib.request, "urlopen", racing)
    dest = tmp_path / "setup.exe"
    worker = _DownloadWorker(ASSET, str(dest), len(PAYLOAD), sha256=DIGEST)
    events = []
    worker.progress.connect(lambda n, total: events.append((n, total)))
    try:
        worker.run()
    finally:
        release.set()
    assert not stalled.is_set()
    assert len(probes) == 3
    assert downloads == ["https://gh-proxy.com/" + ASSET]
    assert dest.read_bytes() == PAYLOAD
    assert events[-1] == (len(PAYLOAD), len(PAYLOAD))


@pytest.mark.parametrize("bad", [b"!" * len(PAYLOAD), PAYLOAD[:10], TimeoutError()],
                         ids=["wrong-digest", "truncated", "timeout"])
def test_failed_source_retries_without_replacing_destination(network, tmp_path, monkeypatch, bad):
    _, downloads, attempts = network
    mirror = "https://ghfast.top/" + ASSET
    attempts[mirror] = bad
    dest = tmp_path / "setup.exe"
    dest.write_bytes(b"previous")
    fetch = updater.urllib.request.urlopen

    def only_one_probe_works(req, timeout):
        if req.get_header("Range") and req.full_url != mirror:
            raise TimeoutError()
        if req.full_url == ASSET:
            assert dest.read_bytes() == b"previous"
        return fetch(req, timeout)

    monkeypatch.setattr(updater.urllib.request, "urlopen", only_one_probe_works)
    statuses = []
    result = updater.download_release(ASSET, str(dest), len(PAYLOAD), sha256=DIGEST,
                                      status_cb=statuses.append)
    assert downloads == [mirror, ASSET]
    assert statuses[-1] == "切换线路..."
    assert "error" not in result
    assert dest.read_bytes() == PAYLOAD
    assert not (tmp_path / "setup.exe.part").exists()


def test_worker_reports_probing_before_download(network, tmp_path):
    worker = _DownloadWorker(ASSET, str(tmp_path / "setup.exe"), len(PAYLOAD), sha256=DIGEST)
    events = []
    worker.status.connect(events.append)
    worker.progress.connect(lambda n, total: events.append(n))
    worker.run()
    assert events[0] == "测速中..."
    assert events[-1] == len(PAYLOAD)


@pytest.mark.parametrize("url,digest", [
    (ASSET, None), (ASSET, "invalid"), (ASSET + "?token=private", DIGEST),
    (ASSET.replace("yuebai777", "another"), DIGEST),
])
def test_only_public_colorink_assets_with_a_trusted_digest_are_probed(network, tmp_path, url, digest):
    probes, downloads, _ = network
    updater.download_release(url, str(tmp_path / "setup.exe"), len(PAYLOAD), sha256=digest)
    assert probes == []
    assert downloads == [url]


def test_all_checksums_fail_preserves_existing_destination(network, tmp_path):
    _, downloads, _ = network
    dest = tmp_path / "setup.exe"
    dest.write_bytes(b"previous")
    result = updater.download_release(ASSET, str(dest), len(PAYLOAD), sha256="0" * 64)
    assert "error" in result
    assert len(set(downloads)) == 3
    assert dest.read_bytes() == b"previous"
    assert not (tmp_path / "setup.exe.part").exists()


def test_no_valid_range_responses_falls_back_to_github(network, tmp_path, monkeypatch):
    _, downloads, _ = network
    fetch = updater.urllib.request.urlopen

    def missing_range(req, timeout):
        if req.get_header("Range"):
            return Response(b"<html>please log in</html>")
        return fetch(req, timeout)

    monkeypatch.setattr(updater.urllib.request, "urlopen", missing_range)
    dest = tmp_path / "setup.exe"
    updater.download_release(ASSET, str(dest), len(PAYLOAD), sha256=DIGEST)
    assert downloads == [ASSET]
    assert dest.read_bytes() == PAYLOAD


def test_unwritable_destination_does_not_retry_other_sources(network, tmp_path):
    _, downloads, _ = network
    dest = tmp_path / "missing" / "setup.exe"
    result = updater.download_release(ASSET, str(dest), len(PAYLOAD), sha256=DIGEST)
    assert "error" in result
    assert len(downloads) <= 1
