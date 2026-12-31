"""Version tracking and GitHub-based update check for Colorink.

Only depends on the Python standard library (urllib, json) to avoid pulling
in any extra runtime requirement for the packaged EXE.

The current application version lives in ``APP_VERSION``. ``check_for_update``
queries the GitHub releases API for the latest release, compares the tag with
``APP_VERSION``, and returns a plain dict so the caller can render any UI
without needing to handle exceptions.
"""

import ctypes
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# Bump this when shipping a new release. Must match the Windows file version
# major.minor.patch (trailing build component is ignored for comparison).
APP_VERSION = "1.9.19"

# Marker written by the Inno Setup installer into {app} so the running build
# knows it was installed via the wizard and remembers its install scope
# ("currentuser" vs "allusers") for seamless in-app upgrades.
INSTALL_MARKER_NAME = ".colorink-install.json"

# Author's Bilibili homepage — used by the "关于作者" button.
BILIBILI_URL = (
    "https://space.bilibili.com/3546861965150461?spm_id_from=333.788.0.0"
)

GITHUB_OWNER = "yuebai777"
GITHUB_REPO = "colorink"
RELEASES_API = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
GITHUB_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
RELEASE_MIRRORS = ("https://gh-proxy.com/", "https://ghfast.top/")
_TRUSTED_DOWNLOAD_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
_TRUSTED_MIRROR_HOSTS = frozenset(
    h.lower()
    for p in RELEASE_MIRRORS
    for h in (urllib.parse.urlsplit(p).hostname,)
    if h
)
_REAL_URLOPEN = urllib.request.urlopen


def _is_trusted_url(url: str, *, allow_mirrors: bool = False) -> bool:
    """Allow only HTTPS URLs on official GitHub release hosts (or approved mirrors)."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host in _TRUSTED_DOWNLOAD_HOSTS:
        return True
    if allow_mirrors and host in _TRUSTED_MIRROR_HOSTS:
        return True
    return False


class _TrustedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP downgrades, non-HTTPS schemes, and untrusted redirect hosts."""

    def __init__(self, *, allow_mirrors: bool = False):
        super().__init__()
        self._allow_mirrors = bool(allow_mirrors)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not _is_trusted_url(resolved, allow_mirrors=self._allow_mirrors):
            raise urllib.error.URLError(f"Blocked untrusted redirect target: {resolved}")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _open_trusted_url(req: urllib.request.Request, *, timeout: float, allow_mirrors: bool = False):
    if not _is_trusted_url(req.full_url, allow_mirrors=allow_mirrors):
        raise urllib.error.URLError(f"Blocked untrusted URL: {req.full_url}")
    if urllib.request.urlopen is not _REAL_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    opener = urllib.request.build_opener(_TrustedRedirectHandler(allow_mirrors=allow_mirrors))
    return opener.open(req, timeout=timeout)


def _normalize_version(v: str) -> list[int]:
    """Normalize a version tag like 'v1.2.3' or '1.2.3.0' into [1, 2, 3].

    Trailing zero components are stripped so '1.0.0' and '1.0.0.0' compare
    equal. Non-numeric suffixes (e.g. '-beta') break out at the first
    non-digit character to keep the comparison robust against pre-release
    tags without crashing.
    """
    s = (v or "").strip().lstrip("vV")
    parts: list[int] = []
    for chunk in s.split("."):
        num = ""
        for ch in chunk:
            if ch.isdigit():
                num += ch
            else:
                break
        parts.append(int(num) if num else 0)
    # Drop trailing zeros so "1.0.0" == "1.0.0.0"
    while parts and parts[-1] == 0:
        parts.pop()
    return parts


def _github_headers() -> dict:
    """Headers for the GitHub API, including an optional auth token.

    Unauthenticated requests share a 60/hour/IP quota; a token (set via
    ``COLORINK_GITHUB_TOKEN`` or ``GITHUB_TOKEN``) raises that to 5000/hour,
    which matters on shared/NAT connections.
    """
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Colorink-Updater",
    }
    token = os.environ.get("COLORINK_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def check_for_update(timeout: float = 8.0) -> dict:
    """Query GitHub for the latest release and compare against ``APP_VERSION``.

    Returns a dict on success:
        {
            "current_version": str,
            "latest_version": str,   # tag_name from GitHub, e.g. "v1.2.0"
            "release_url": str,     # html_url of the release
            "release_notes": str,    # body of the release (may be "")
            "has_update": bool,
        }
    On failure returns ``{"error": "<message>"}`` so the caller never has to
    catch exceptions.
    """
    req = urllib.request.Request(RELEASES_API, headers=_github_headers())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return {
                "error": (
                    "GitHub API 限流 (403)。未认证请求每小时仅 60 次，"
                    "可稍后重试或设置 COLORINK_GITHUB_TOKEN 提升配额。"
                )
            }
        if e.code == 404:
            return {"error": "未在 GitHub 上找到发布信息 (404)"}
        return {"error": "GitHub 返回 HTTP {detail}，请稍后重试", "error_detail": str(e.code)}
    except urllib.error.URLError as e:
        return {"error": "网络异常：{detail}", "error_detail": str(e.reason)}
    except Exception as e:  # pragma: no cover - defensive
        return {"error": "获取更新失败：{detail}", "error_detail": str(e)}

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {"error": "GitHub 响应解析失败"}

    # 防御畸形 200 响应（代理/镜像返回数组、空对象等）——函数契约是
    # "caller never has to handle exceptions"，解析后的访问必须同样兜底。
    if not isinstance(data, dict):
        return {"error": "GitHub 响应解析失败"}

    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.strip():
        return {"error": "未在响应中找到版本号"}

    assets_raw = data.get("assets")
    if not isinstance(assets_raw, list):
        assets_raw = []
    assets = [
        {"name": a.get("name"), "url": a.get("browser_download_url"),
         "size": a.get("size"), "digest": a.get("digest")}
        for a in assets_raw
        if isinstance(a, dict)
        and isinstance(a.get("browser_download_url"), str)
        and _is_trusted_url(a.get("browser_download_url"))
    ]

    body = data.get("body") or ""
    if not isinstance(body, str):
        body = ""
    release_url = data.get("html_url") or GITHUB_URL
    if not isinstance(release_url, str) or not _is_trusted_url(release_url):
        release_url = GITHUB_URL

    return {
        "current_version": APP_VERSION,
        "latest_version": tag,
        "release_url": release_url,
        "release_notes": body.strip(),
        "has_update": _normalize_version(tag) > _normalize_version(APP_VERSION),
        "assets": assets,
    }


def _is_installer_zip_name(name: str) -> bool:
    """Return True for zip names that look like a Windows build artifact.

    GitHub auto-generates ``<repo>-<tag>.zip`` source archives for every
    release; those are not installers and must never be used by the onedir
    updater.  We only accept zips that carry an explicit build marker
    (``onedir``/``win``/``windows``/``portable``/``x64``/``amd64``) and do
    not look like source archives.
    """
    lower = (name or "").lower()
    if not lower.endswith(".zip"):
        return False
    if any(token in lower for token in ("source", "src", "archive", "github")):
        return False
    return any(token in lower for token in (
        "onedir", "win", "windows", "portable", "x64", "amd64", "release",
        "build", "dist", "installer",
    ))


def _is_setup_exe_name(name: str) -> bool:
    """Return True for EXE names that look like a Windows setup wizard
    (e.g. ``Colorink-Setup.exe``) rather than the standalone portable app."""
    lower = (name or "").lower()
    if not lower.endswith(".exe"):
        return False
    return any(token in lower for token in ("setup", "installer"))


def find_installer_asset(assets: list[dict], name_hint: str = "colorink", flavor: str = "onefile") -> dict | None:
    """Pick the Windows release asset matching *flavor*.

    Supported flavors:
    - ``"installer"``: selects an Inno Setup installer EXE (name containing
      ``setup`` or ``installer``, e.g. ``Colorink-Setup.exe``). Returns
      ``None`` when no setup EXE is published (never feeds a portable EXE to
      the installer runner).
    - ``"onedir"``: prefers a ``*-onedir.zip`` archive, then any Windows build
      zip mentioning *name_hint*; falls back to a portable (non-setup) EXE if
      no usable zip exists.
    - ``"onefile"``: excludes setup EXEs so a standalone build can never
      overwrite itself with an installer wizard, then prefers an explicitly
      named ``onefile`` EXE, then the largest portable EXE (beating any tiny
      onedir stub), then any hinted/portable EXE.

    Returns ``None`` when no usable asset exists. Entries without a usable
    ``name`` are skipped so malformed assets never crash the picker.
    """
    hint = (name_hint or "").lower()

    if flavor == "installer":
        setups = [a for a in assets if _is_setup_exe_name(a.get("name") or "")]
        if not setups:
            return None
        hinted = [a for a in setups if hint in (a.get("name") or "").lower()]
        candidates = hinted or setups
        sized = [a for a in candidates if a.get("size")]
        if sized:
            return max(sized, key=lambda a: a["size"])
        return candidates[0]

    if flavor == "onedir":
        zips = [a for a in assets if _is_installer_zip_name(a.get("name") or "")]
        if zips:
            onedir_zips = [
                a for a in zips if "onedir" in (a.get("name") or "").lower()
            ]
            hinted_zips = [a for a in zips if hint in (a.get("name") or "").lower()]
            candidates = onedir_zips or hinted_zips or zips
            sized = [a for a in candidates if a.get("size")]
            if sized:
                return max(sized, key=lambda a: a["size"])
            return candidates[0]

    exes = [
        a for a in assets
        if (a.get("name") or "").lower().endswith(".exe")
        and not _is_setup_exe_name(a.get("name") or "")
    ]
    if not exes:
        return None
    for a in exes:
        if "onefile" in (a.get("name") or "").lower():
            return a
    if flavor == "onefile":
        sized = [a for a in exes if a.get("size")]
        if sized:
            return max(sized, key=lambda a: a["size"])
    for a in exes:
        if hint in (a.get("name") or "").lower():
            return a
    return exes[0]


def _ranked_sources(url: str, size: int, timeout: float):
    """Yield sources as they finish the same bounded sample, including connection time."""
    sources = [url, *(prefix + url for prefix in RELEASE_MIRRORS)]
    sample = min(size, 128 * 1024)
    probe_timeout = min(timeout, 8.0)
    deadline = time.monotonic() + probe_timeout
    results = queue.Queue()

    def probe(source):
        valid = False
        try:
            req = urllib.request.Request(source, headers={
                "User-Agent": "Colorink-Updater", "Range": f"bytes=0-{sample - 1}",
            })
            with urllib.request.urlopen(req, timeout=probe_timeout) as resp:
                valid = (
                    resp.status == 206
                    and resp.headers.get("Content-Range") == f"bytes 0-{sample - 1}/{size}"
                    and len(resp.read(sample)) == sample
                    and time.monotonic() <= deadline
                )
        except Exception:
            # A failed probe must not prevent a regular GitHub download.
            pass
        results.put(source if valid else None)

    # Slow DNS or a stalled socket must not delay the winner or hold the app open.
    for source in sources:
        threading.Thread(target=probe, args=(source,), daemon=True).start()
    tried_direct = False
    for _ in sources:
        try:
            source = results.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            break
        if source:
            if source == url:
                tried_direct = True
            yield source
    if not tried_direct:
        yield url


def download_release(
    url: str,
    dest_path: str,
    total_size: int | None = None,
    progress_cb=None,
    timeout: float = 60.0,
    sha256: str | None = None,
    status_cb=None,
) -> dict:
    """Download a release asset from *url* to *dest_path* in chunks.

    Writes to ``dest_path + ".part"`` first and only renames it into place
    once the byte count and (optionally) SHA-256 checksum both verify, so a
    truncated or tampered file is never handed to the installer. Returns
    ``{"path": dest_path, "bytes": downloaded}`` on success, or
    ``{"error": message}`` on failure. ``progress_cb(downloaded, total)`` is
    called after each chunk when provided; ``total`` is *total_size* or the
    Content-Length header when available, else 0.
    """
    if not _is_trusted_url(url, allow_mirrors=False):
        return {"error": "下载失败：{detail}", "error_detail": "不受信任的下载地址"}

    # Only share public, versioned Colorink asset paths with mirrors. Never
    # forward signed URLs, API headers or assets without a trusted checksum.
    use_mirrors = (
        isinstance(total_size, int) and total_size > 0
        and isinstance(sha256, str) and re.fullmatch(r"[0-9a-fA-F]{64}", sha256)
        and re.fullmatch(re.escape(GITHUB_URL) + r"/releases/download/v[0-9.]+/[\w.-]+", url)
    )
    sources = _ranked_sources(url, total_size, timeout) if use_mirrors else (url,)
    if use_mirrors and status_cb:
        status_cb("测速中...")

    part_path = dest_path + ".part"
    try:
        for attempt, source in enumerate(sources):
            if status_cb:
                status_cb("切换线路..." if attempt else "下载中")
            is_mirror = source != url
            read_timeout = min(timeout, 15.0) if is_mirror else timeout
            result = _download_once(
                source, part_path, total_size, progress_cb, read_timeout,
                allow_mirrors=is_mirror,
            )
            if "error" in result:
                continue
            if sha256 is not None and _sha256_file(part_path) != sha256.lower():
                result = {"error": "校验失败：下载文件与发布校验和不一致"}
                continue
            os.replace(part_path, dest_path)
            return {"path": dest_path, "bytes": result["bytes"]}
        return result
    except OSError as e:
        # A different host cannot fix a local write, hash-read or rename failure.
        return {"error": "保存失败：{detail}", "error_detail": str(e)}
    finally:
        _remove_file(part_path)


def _download_once(url, part_path, total_size, progress_cb, timeout, *, allow_mirrors: bool = False):
    """Return network errors for retry, letting file errors propagate to the caller."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Colorink-Updater"},
    )
    downloaded = 0
    overflow = False
    try:
        response = _open_trusted_url(req, timeout=timeout, allow_mirrors=allow_mirrors)
    except urllib.error.HTTPError as e:
        return {"error": "下载失败：{detail}", "error_detail": f"HTTP {e.code}"}
    except urllib.error.URLError as e:
        return {"error": "网络异常：{detail}", "error_detail": str(e.reason)}
    except Exception as e:  # pragma: no cover - defensive
        return {"error": "下载失败：{detail}", "error_detail": str(e)}

    with response as resp, open(part_path, "wb") as f:
        total = total_size if total_size is not None else _content_length(resp)
        while True:
            try:
                chunk = resp.read(1 << 16)
            except Exception as e:
                return {"error": "下载失败：{detail}", "error_detail": str(e)}
            if not chunk:
                break
            downloaded += len(chunk)
            if total and downloaded > total:
                overflow = True
                break
            f.write(chunk)
            if progress_cb is not None:
                progress_cb(downloaded, total)

    if overflow:
        return {
            "error": "下载超出预期大小：{detail}",
            "error_detail": f"收到超过 {total} 字节的数据",
        }

    # A partial download must never reach the self-replace/install step.
    # Check against the RESOLVED total: when the release asset carries no
    # "size" (older GitHub assets), *total* still holds the Content-Length, and
    # testing total_size alone silently skipped the check for exactly the
    # responses most likely to truncate.
    if total and downloaded != total:
        return {
            "error": "下载不完整：{detail}",
            "error_detail": f"收到 {downloaded} 字节，应为 {total} 字节",
        }

    return {"bytes": downloaded}


def _content_length(resp) -> int:
    """Read the Content-Length header as int, defaulting to 0."""
    try:
        return int(resp.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        return 0


def _sha256_file(path: str) -> str:
    """Return the lowercase hex SHA-256 of *path*."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _remove_file(path: str) -> None:
    """Best-effort delete of a (partial) download, never raising."""
    try:
        os.remove(path)
    except OSError:
        pass


def can_self_replace(current_exe: str | None = None, frozen: bool | None = None) -> bool:
    """Return True when the running app can replace itself in place.

    Only single-file (onefile) builds qualify: onedir builds ship an
    ``_internal`` folder next to the exe, so swapping just the exe would
    leave the bundled libraries stale and break the app. The exe's directory
    must also be writable — otherwise the post-update ``move`` would fail
    (e.g. under ``C:\\Program Files`` without elevation) and silently degrade
    to running the downloaded copy from Downloads.

    ``frozen`` defaults to the real ``sys.frozen`` so the check is a no-op
    under the source tree (nothing to replace), but tests can inject it.
    """
    exe = getattr(sys, "executable", "") if current_exe is None else current_exe
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not exe or not frozen:
        return False
    if build_flavor(exe) != "onefile":
        return False
    exe_dir = os.path.dirname(exe)
    return _dir_writable(exe_dir)


def _dir_writable(directory: str) -> bool:
    """True when *directory* exists and a file can be created then removed
    inside it — a stronger signal than ``os.access`` under Windows ACLs."""
    if not directory or not os.path.isdir(directory):
        return False
    probe = os.path.join(directory, f".colorink-write-{os.getpid()}")
    try:
        with open(probe, "w") as f:
            f.write("x")
        os.remove(probe)
        return True
    except OSError:
        return False


def can_self_update(current_exe: str | None = None, frozen: bool | None = None) -> bool:
    """Return True when the running app can update itself in place.

    Supports all three packaged flavors:
    - ``"installer"``: always eligible (even under read-only ``Program Files``),
      because the downloaded Inno Setup installer handles UAC elevation and
      syncs the Windows Add/Remove Programs metadata cleanly.
    - ``"onedir"`` / ``"onefile"``: requires the exe directory to be writable
      so the detached helper can replace files after exit.

    ``frozen`` defaults to the real ``sys.frozen`` so the check is a no-op
    under the source tree (nothing to replace), but tests can inject it.
    """
    exe = getattr(sys, "executable", "") if current_exe is None else current_exe
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not exe or not frozen:
        return False
    if build_flavor(exe) == "installer":
        return True
    exe_dir = os.path.dirname(exe)
    return _dir_writable(exe_dir)


def build_flavor(exe: str | None = None) -> str:
    """Return the distribution flavor of *exe*:

    - ``"installer"`` when *exe* sits next to ``.colorink-install.json`` or an
      Inno Setup uninstaller (``unins000.exe``).
    - ``"onedir"`` when *exe* sits next to a PyInstaller ``_internal`` folder
      without installer markers (portable directory extract).
    - ``"onefile"`` otherwise.

    Under the source tree this reports ``"onefile"``; callers gate self-update
    on ``sys.frozen`` separately.
    """
    exe = getattr(sys, "executable", "") if exe is None else exe
    exe_dir = os.path.dirname(os.path.abspath(exe)) if exe else ""
    if exe_dir:
        if (
            os.path.isfile(os.path.join(exe_dir, INSTALL_MARKER_NAME))
            or os.path.isfile(os.path.join(exe_dir, "unins000.exe"))
        ):
            return "installer"
        if os.path.isdir(os.path.join(exe_dir, "_internal")):
            return "onedir"
    return "onefile"


def detect_install_scope(exe: str | None = None) -> str:
    """Return ``"allusers"`` or ``"currentuser"`` for an installed copy.

    Reads the marker written by Inno Setup first; falls back to writability
    of the install directory (non-writable such as ``Program Files`` implies
    an all-users install).
    """
    exe = getattr(sys, "executable", "") if exe is None else exe
    exe_dir = os.path.dirname(os.path.abspath(exe)) if exe else ""
    if exe_dir:
        marker_path = os.path.join(exe_dir, INSTALL_MARKER_NAME)
        if os.path.isfile(marker_path):
            try:
                with open(marker_path, "r", encoding="utf-8-sig") as f:
                    data = json.load(f)
                scope = data.get("scope") if isinstance(data, dict) else None
                if scope in ("allusers", "currentuser"):
                    return scope
            except Exception:
                pass
        if not _dir_writable(exe_dir):
            return "allusers"
    return "currentuser"


def build_installer_update_args(
    current_exe: str | None = None,
    scope: str | None = None,
) -> list[str]:
    """Build Inno Setup command-line arguments for a silent in-place upgrade.

    Explicitly passes ``/ALLUSERS`` or ``/CURRENTUSER`` (required when the
    installer uses ``PrivilegesRequired=lowest`` + ``dialog commandline``),
    preserves ``/DIR=...``, and passes ``/RESTARTCOLORINK=1`` so the installer
    relaunches Colorink as the original non-elevated user once finished.
    """
    resolved_scope = (
        scope
        if scope in ("allusers", "currentuser")
        else detect_install_scope(current_exe)
    )
    args = [
        "/ALLUSERS" if resolved_scope == "allusers" else "/CURRENTUSER",
        "/SP-",
        "/SILENT",
        "/SUPPRESSMSGBOXES",
        "/CLOSEAPPLICATIONS",
        "/NORESTART",
        "/RESTARTCOLORINK=1",
    ]
    if current_exe:
        exe_dir = os.path.dirname(os.path.abspath(current_exe))
        if exe_dir:
            args.append(f"/DIR={exe_dir}")
    return args


def launch_installer_update(
    setup_exe: str,
    current_exe: str | None = None,
    scope: str | None = None,
) -> str | None:
    """Spawn the downloaded Inno Setup installer for a silent upgrade.

    Returns the absolute setup path on success, or ``None`` on failure. The
    caller is responsible for flushing state and exiting afterwards so the
    installer can cleanly replace files and relaunch Colorink.
    """
    if not setup_exe or not os.path.isfile(setup_exe):
        return None
    abs_setup = os.path.abspath(setup_exe)
    args = build_installer_update_args(current_exe, scope=scope)
    try:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        subprocess.Popen(
            [abs_setup, *args],
            cwd=os.path.dirname(abs_setup),
            creationflags=flags,
            close_fds=True,
        )
        return abs_setup
    except OSError as exc:
        if getattr(exc, "winerror", None) == 740 and sys.platform == "win32":
            try:
                rc = ctypes.windll.shell32.ShellExecuteW(
                    None,
                    "runas",
                    abs_setup,
                    subprocess.list2cmdline(args),
                    os.path.dirname(abs_setup),
                    1,
                )
                return abs_setup if rc > 32 else None
            except Exception:
                return None
        return None
    except Exception:
        return None


def build_self_replace_script(
    new_exe: str,
    current_exe: str,
    current_pid: int | None = None,
) -> str:
    """Return the text of a Windows batch helper that replaces *current_exe*
    with *new_exe* and relaunches once the calling process has exited.

    The helper waits for *current_pid* to exit (with a bounded timeout) and
    retries ``move /Y`` while antivirus scanners or the kernel finish closing
    the old image handle. If the move still fails, it falls back to launching
    the new file directly so the user still gets the update.
    """
    new_exe = os.path.abspath(new_exe).replace("%", "%%")
    current_exe = os.path.abspath(current_exe).replace("%", "%%")
    pid = int(os.getpid() if current_pid is None else current_pid)
    return "\r\n".join([
        "@echo off",
        "rem Colorink self-update helper (auto-generated).",
        # cmd.exe 默认按 OEM 代码页（如 GBK）逐行解码 batch 文件；脚本以
        # UTF-8 写入，非 ASCII（中文用户名/安装路径）会被解析成乱码导致
        # move/start 失败。chcp 65001 后后续行按 UTF-8 解码。
        "chcp 65001 >nul",
        f"set \"OLD_PID={pid}\"",
        "for /L %%i in (1,1,15) do (",
        "    tasklist /FI \"PID eq %OLD_PID%\" /NH 2>nul | findstr /R \"\\<%OLD_PID%\\>\" >nul",
        "    if errorlevel 1 goto :do_move",
        "    ping 127.0.0.1 -n 2 >nul",
        ")",
        ":do_move",
        "for /L %%i in (1,1,10) do (",
        f"    move /Y \"{new_exe}\" \"{current_exe}\" >nul 2>&1",
        f"    if not exist \"{new_exe}\" goto :launch",
        "    ping 127.0.0.1 -n 2 >nul",
        ")",
        ":launch",
        f"if exist \"{new_exe}\" (",
        f"    start \"\" \"{new_exe}\"",
        ") else (",
        f"    start \"\" \"{current_exe}\"",
        ")",
        "del \"%~f0\"",
    ]) + "\r\n"


def launch_self_replace(
    new_exe: str,
    current_exe: str,
    current_pid: int | None = None,
) -> str | None:
    """Write the self-replace helper next to *current_exe* and spawn it
    detached. Returns the batch path on success, ``None`` on failure. The
    caller is responsible for exiting the current process afterwards."""
    try:
        bat_dir = os.path.dirname(os.path.abspath(current_exe))
        os.makedirs(bat_dir, exist_ok=True)
        bat_path = os.path.join(bat_dir, "colorink-update.bat")
        with open(bat_path, "w", encoding="utf-8") as f:
            f.write(build_self_replace_script(new_exe, current_exe, current_pid=current_pid))
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        subprocess.Popen(
            ["cmd", "/c", bat_path],
            creationflags=flags,
            close_fds=True,
        )
        return bat_path
    except Exception:
        return None


def _ps_quote(value: str) -> str:
    """Quote a path as a PowerShell single-quoted string literal."""
    return "'" + str(value).replace("'", "''") + "'"


def build_onedir_update_script(new_zip: str, current_exe: str, current_pid: int | None = None) -> str:
    """Return the text of a PowerShell helper that updates an onedir build.

    The helper waits for the running process to exit, removes the old
    ``Colorink.exe`` and ``_internal`` payload, extracts the new onedir zip
    into the same directory, relaunches Colorink, then cleans up after itself.

    ``new_zip`` should point at a private copy outside the app directory so
    the old-payload cleanup cannot delete the downloaded archive.
    """
    zip_path = os.path.abspath(new_zip)
    app_dir = os.path.dirname(os.path.abspath(current_exe))
    pid = int(os.getpid() if current_pid is None else current_pid)
    return "\r\n".join([
        "$ErrorActionPreference = 'Stop'",
        f"$zip = {_ps_quote(zip_path)}",
        f"$appDir = {_ps_quote(app_dir)}",
        f"$currentPid = {pid}",
        "# Wait for the old process to release its file locks (bounded timeout).",
        "Wait-Process -Id $currentPid -Timeout 30 -ErrorAction SilentlyContinue",
        "Start-Sleep -Milliseconds 800",
        "# Extract into a unique temp dir on the same volume as the app first,",
        "# so a bad/corrupt zip cannot destroy the running installation.",
        "$tempRoot = Join-Path $appDir ('.colorink-update-' + [guid]::NewGuid().ToString('N'))",
        "$backupRoot = Join-Path $appDir ('.colorink-backup-' + [guid]::NewGuid().ToString('N'))",
        "$movedItems = @()",
        "$backedUpItems = @()",
        "$committed = $false",
        "try {",
        "    New-Item -ItemType Directory -Path $tempRoot | Out-Null",
        "    Expand-Archive -LiteralPath $zip -DestinationPath $tempRoot -Force",
        "    # Locate the payload root and verify it really is a Colorink build before",
        "    # touching the current installation.",
        "    $extracted = Join-Path $tempRoot 'Colorink'",
        "    if (-not (Test-Path -LiteralPath (Join-Path $extracted 'Colorink.exe'))) {",
        "        $extracted = $tempRoot",
        "    }",
        "    if (-not (Test-Path -LiteralPath (Join-Path $extracted 'Colorink.exe'))) {",
        "        throw 'Update package does not contain Colorink.exe; update aborted'",
        "    }",
        "    $helper = '_internal\\watcher\\ColorinkWatcher.exe'",
        "    $newHelper = Join-Path $extracted $helper",
        "    $checksum = [IO.File]::ReadAllText([IO.Path]::ChangeExtension($newHelper, 'sha256')).Trim()",
        "    if ($checksum -ne (Get-FileHash -LiteralPath $newHelper -Algorithm SHA256).Hash) {",
        "        throw 'ColorinkWatcher checksum mismatch; update aborted'",
        "    }",
        "    # The app normally stops its watcher on startup. If still locked,",
        "    # fail before modifying the old app. Legacy installs have no helper.",
        "    $oldHelper = Join-Path $appDir $helper",
        "    if (Test-Path -LiteralPath $oldHelper) {",
        "        [IO.File]::Open($oldHelper, 'Open', 'ReadWrite', 'None').Dispose()",
        "    }",
        "    # Move all overwritten top-level items aside into a same-volume backup dir",
        "    # so a failed move of the new payload rolls back without deleting files.",
        "    New-Item -ItemType Directory -Path $backupRoot | Out-Null",
        "    $newItems = @(Get-ChildItem -LiteralPath $extracted -Force)",
        "    $backupNames = @('Colorink.exe', '_internal')",
        "    foreach ($item in $newItems) {",
        "        if ($backupNames -notcontains $item.Name) {",
        "            $backupNames += $item.Name",
        "        }",
        "    }",
        "    foreach ($name in $backupNames) {",
        "        $oldPath = Join-Path $appDir $name",
        "        if (Test-Path -LiteralPath $oldPath) {",
        "            Move-Item -LiteralPath $oldPath -Destination (Join-Path $backupRoot $name) -Force",
        "            $backedUpItems += $name",
        "        }",
        "    }",
        "    # Move the freshly extracted payload into place (same volume).",
        "    foreach ($item in $newItems) {",
        "        $dest = Join-Path $appDir $item.Name",
        "        Move-Item -LiteralPath $item.FullName -Destination $dest -Force",
        "        $movedItems += $item.Name",
        "    }",
        "    $committed = $true",
        "    # Remove backup now that the new payload is completely in place.",
        "    Remove-Item -LiteralPath $backupRoot -Recurse -Force -ErrorAction SilentlyContinue",
        "    # Launch the updated app.",
        "    Start-Process -FilePath (Join-Path $appDir 'Colorink.exe')",
        "}",
        "catch {",
        "    try {",
        "        $errDir = Join-Path $env:APPDATA 'Colorink'",
        "        if (-not (Test-Path -LiteralPath $errDir)) {",
        "            New-Item -ItemType Directory -Path $errDir -Force | Out-Null",
        "        }",
        "        $errLog = Join-Path $errDir 'update-error.log'",
        "        $stamp = (Get-Date).ToString('s')",
        "        Add-Content -LiteralPath $errLog -Value (\"[$stamp] Onedir update failed: \" + $_.Exception.Message) -Encoding UTF8",
        "    } catch {}",
        "    if (-not $committed -and $backedUpItems.Count -gt 0) {",
        "        foreach ($name in $movedItems) {",
        "            $badPath = Join-Path $appDir $name",
        "            Remove-Item -LiteralPath $badPath -Recurse -Force -ErrorAction SilentlyContinue",
        "        }",
        "        foreach ($name in $backedUpItems) {",
        "            $bakPath = Join-Path $backupRoot $name",
        "            if (Test-Path -LiteralPath $bakPath) {",
        "                Move-Item -LiteralPath $bakPath -Destination (Join-Path $appDir $name) -Force -ErrorAction SilentlyContinue",
        "            }",
        "        }",
        "    }",
        "    throw",
        "}",
        "finally {",
        "    # Cleanup the private zip copy, temp extraction and this helper even",
        "    # when the update is aborted (missing exe / locked old files).",
        "    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue",
        "    Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue",
        "    if ($committed -or (Test-Path -LiteralPath $backupRoot) -and -not (Get-ChildItem -LiteralPath $backupRoot -Force -ErrorAction SilentlyContinue)) {",
        "        Remove-Item -LiteralPath $backupRoot -Recurse -Force -ErrorAction SilentlyContinue",
        "    }",
        "    Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue",
        "}",
    ]) + "\r\n"


def launch_onedir_update(new_zip: str, current_exe: str, current_pid: int | None = None) -> str | None:
    """Copy the onedir zip to a private temp file and spawn a detached
    PowerShell helper that performs the in-place directory update.

    Returns the PowerShell script path on success, ``None`` on failure. The
    caller is responsible for exiting the current process afterwards.
    """
    temp_zip = None
    ps_path = None
    try:
        fd, temp_zip = tempfile.mkstemp(prefix="colorink-onedir-", suffix=".zip")
        os.close(fd)
        shutil.copyfile(new_zip, temp_zip)

        fd, ps_path = tempfile.mkstemp(prefix="colorink-onedir-", suffix=".ps1")
        os.close(fd)
        with open(ps_path, "w", encoding="utf-8-sig") as f:
            f.write(build_onedir_update_script(temp_zip, current_exe, current_pid))

        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path],
            creationflags=flags,
            close_fds=True,
        )
        return ps_path
    except Exception:
        if temp_zip and os.path.exists(temp_zip):
            _remove_file(temp_zip)
        if ps_path and os.path.exists(ps_path):
            _remove_file(ps_path)
        return None
