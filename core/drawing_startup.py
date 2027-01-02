"""Persist the three mutually exclusive startup modes and update HKCU Run."""
from __future__ import annotations

import hashlib
import stat
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from core import autostart, config, drawing_targets

_WATCHER = "ColorinkWatcher.exe"
_STOP = r"Local\ColorinkWatcherStop_v1"
_OWN_DIR = b"Colorink.watcher v1 created\n"
_SHARED_DIR = b"Colorink.watcher v1 existing\n"


class StartupError(Exception):
    """A path-free error code suitable for localized UI and diagnostics."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def startup_mode(cfg: dict) -> str:
    if cfg.get("openAtLogin") is True:
        return "login"
    if (cfg.get("schemaVersion", config.CONFIG_SCHEMA_VERSION) == config.CONFIG_SCHEMA_VERSION
            and cfg.get("openAtLogin") is False
            and drawing_targets.normalize_paths(cfg.get("drawingStartupPaths"))):
        return "drawing"
    return "manual"


def is_onefile() -> bool:
    root = getattr(sys, "_MEIPASS", None)
    return bool(root and Path(root) != Path(sys.executable).parent / "_internal")


def _sidecar() -> Path:
    return Path(sys.executable).parent / "Colorink.watcher" / _WATCHER


def _check_run_length(exe: Path, *, login_arg: bool = False) -> None:
    # HKCU Run allows 260 UTF-16 code units, including quotes and fixed args.
    cmd = autostart.format_run_command(str(exe), login_arg=login_arg)
    if len(cmd.encode("utf-16-le")) > 520:
        raise StartupError("long")


def _redirected(path: Path) -> bool:
    # The extraction root can itself use a Windows 8.3 short path. Check
    # only the controlled directory and files beneath it for redirection.
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or stat.S_ISLNK(info.st_mode))


def _bundle() -> tuple[Path, bytes]:
    if not autostart.is_autostart_supported():
        raise StartupError("unsupported")
    exe = Path(sys.executable)
    if exe.name.lower() != "colorink.exe":
        raise StartupError("renamed")
    root = getattr(sys, "_MEIPASS", None)
    if not root:
        raise StartupError("missing")
    source = Path(root) / "watcher" / _WATCHER
    _check_run_length(_sidecar() if is_onefile() else source)
    marker = source.with_suffix(".sha256")
    try:
        if any(_redirected(p) for p in (source.parent, source, marker)):
            raise StartupError("missing")
        data = source.read_bytes()
        expected = marker.read_text(encoding="ascii").strip()
        from core import perf_trace
        if perf_trace.ENABLED:
            perf_trace.mark('watcher_sha')
        if data and hashlib.sha256(data).hexdigest() == expected:
            return source, data
    except (OSError, ValueError, RuntimeError):
        pass
    raise StartupError("missing")


def support_error() -> str | None:
    """Check the runtime and bundled artifact without creating any file."""
    try:
        _bundle()
    except StartupError as exc:
        return exc.code
    return None


def watcher_path() -> Path:
    """Only hand off to the helper matching this exact build."""
    source, data = _bundle()
    if not is_onefile():
        return source
    app = _sidecar()
    try:
        if not (_redirected(app.parent) or _redirected(app)) and app.read_bytes() == data:
            return app
    except (OSError, RuntimeError):
        pass
    raise StartupError("deploy")


def stop_watcher() -> None:
    """Signal the session's existing watcher without creating a sticky event."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    import pywintypes
    import win32event
    try:
        event = win32event.OpenEvent(win32event.EVENT_MODIFY_STATE, False, _STOP)
    except pywintypes.error as exc:
        if exc.winerror == 2:  # ERROR_FILE_NOT_FOUND: no watcher is waiting.
            return
        raise StartupError("stop") from None
    try:
        win32event.SetEvent(event)
    except pywintypes.error:
        raise StartupError("stop") from None
    finally:
        event.Close()


def _empty_dir(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass  # Never remove unrelated content, even on rollback.


def _restore(path: Path, previous: bytes | None) -> None:
    if previous is None:
        path.unlink(missing_ok=True)
    else:
        config._atomic_write_bytes(path, previous)


def _replace_watcher(app: Path, data: bytes | None) -> None:
    # SetEvent wakes the helper before Windows has necessarily unmapped it.
    for delay in (0.025, 0.05, 0.1, 0.2, 0.4):
        try:
            _restore(app, data)
            return
        except PermissionError:
            time.sleep(delay)
    _restore(app, data)


def _prepare_sidecar(data: bytes | None, undo: ExitStack) -> bool:
    """Install or remove only a previously marked copy, never a foreign EXE."""
    app = _sidecar()
    marker = app.with_suffix(".sha256")
    created = not app.parent.exists()
    if created:
        if data is None:
            return False
        app.parent.mkdir()
        undo.callback(_empty_dir, app.parent)
    if any(_redirected(path) for path in (app.parent, app, marker)):
        if data is not None:
            raise StartupError("deploy")
        return False
    if data is None and not marker.is_file():
        return False
    stamp = config._read_if_present(marker)
    if stamp is not None and not stamp.startswith((_OWN_DIR, _SHARED_DIR)):
        if data is not None:
            raise StartupError("deploy")
        return False
    prefix = _OWN_DIR if created or (stamp and stamp.startswith(_OWN_DIR)) else _SHARED_DIR
    old = config._read_if_present(app)
    digests = (stamp or b"").splitlines()[1:]
    old_digest = hashlib.sha256(old).hexdigest().encode() if old else None
    digest = hashlib.sha256(data).hexdigest().encode() if data else None
    if old is not None and old_digest not in digests:
        if data is not None:
            raise StartupError("deploy")
        return False
    new_stamp = prefix + digest if digest else None
    if old == data and stamp == new_stamp:
        return False
    undo.callback(_restore, marker, stamp)
    if data is not None:
        # Leave both hashes valid across a power loss between the two replaces.
        pending = prefix + old_digest + b"\n" + digest if old_digest else new_stamp
        config._atomic_write_bytes(marker, pending)
    if old != data:
        _replace_watcher(app, data)
        undo.callback(_replace_watcher, app, old)
    if data is None or old_digest:
        _restore(marker, new_stamp)
    return data is None and prefix == _OWN_DIR


def _prepare(mode: str, undo: ExitStack) -> Path | None:
    if not autostart.is_autostart_supported() and mode != "drawing":
        return None
    stop_watcher()
    if mode == "drawing":
        source, data = _bundle()
        if not is_onefile():
            return source
        _prepare_sidecar(data, undo)
        return watcher_path()
    if mode == "login":
        _check_run_length(Path(sys.executable), login_arg=True)
    return None


def _apply(cfg: dict, *, explicit: bool, save=None, register=True) -> dict:
    """Prepare resources, commit settings, then synchronize Run as the final step."""
    mode = startup_mode(cfg)
    undo = ExitStack()
    remove_directory = False
    code = "deploy"
    try:
        watcher = _prepare(mode, undo) if register else None
        if (register and mode != "drawing" and autostart.is_autostart_supported()
                and getattr(sys, "frozen", False) and is_onefile()
                and Path(sys.executable).name.lower() == "colorink.exe"):
            remove_directory = _prepare_sidecar(None, undo)
        if save is not None:
            code = "save"
            path, raw = save
            document = config.startup_document(cfg)
            config.save_hotkey_config_checked(document)
            undo.callback(config.rollback_settings, path, raw)
            # If an edit arrived during I/O its commit belongs to this same
            # rollback scope, before changing the Windows Run registration.
            while (latest := config.startup_document(cfg)) != document:
                config.save_hotkey_config_checked(latest)
                document = latest
        if register:
            code = "registry"
            if watcher is not None:
                ok = autostart.apply_autostart(
                    True, watcher_path=str(watcher), clear_disabled_approval=explicit)
            elif mode == "login" and not explicit:
                ok = autostart.apply_autostart(True, clear_disabled_approval=False)
            else:
                ok = autostart.apply_autostart(mode == "login")
            if not ok:
                raise StartupError(code)
    except Exception as exc:  # noqa: BLE001 - roll back on any failure, never expose local paths
        if isinstance(exc, StartupError):
            code = exc.code
        if isinstance(exc, autostart.RegistryRollbackError):
            code = "rollback"
        try:
            undo.close()
        except Exception:  # noqa: BLE001 - always report an incomplete rollback
            code = "rollback"
        raise StartupError(code) from None
    if remove_directory:
        _empty_dir(_sidecar().parent)
    # Returning the target is the commit boundary: the file and Run entry
    # now agree. Later GUI edits are a separate, retryable revision.
    return cfg


def sync_startup(cfg: dict) -> None:
    """Ordinary launch repairs moved paths, preserving Task Manager's decision."""
    if autostart.is_autostart_supported():
        _apply(cfg, explicit=False)


def repair_startup(cfg: dict) -> None:
    # The modeless sidebar may still have the settings from when it opened.
    latest, (_, raw) = _latest()
    if raw is not None:
        cfg = latest
    _apply(cfg, explicit=True)


def _latest():
    try:
        path, raw, loaded = config._checked_settings()
        return config.merge_imported_config(loaded), (path, raw)
    except (config.StartupConfigError, OSError, TypeError, ValueError, OverflowError, RecursionError):
        raise StartupError("save") from None


def set_startup(*, open_at_login: bool, paths: list[str]) -> dict:
    """Patch only the startup fields on the latest settings, validating additions."""
    cfg, save = _latest()
    previous = startup_mode(cfg)
    prepare_choices(cfg, open_at_login=open_at_login, paths=paths)
    return _apply(cfg, explicit=previous != startup_mode(cfg), save=save)


def prepare_choices(cfg: dict, *, open_at_login: bool, paths: list[str]) -> None:
    """Validate a local selection before committing it with any other edits."""
    if not isinstance(open_at_login, bool) or not isinstance(paths, list) or (open_at_login and paths):
        raise StartupError("invalid")
    if paths and not autostart.is_autostart_supported():
        raise StartupError("unsupported")
    known = {path.lower(): path for path in cfg["drawingStartupPaths"]}
    checked = []
    for item in paths:
        normalized = drawing_targets.normalize_paths([item])
        if not normalized:
            raise StartupError("invalid")
        try:
            checked.append(known.get(normalized[0].lower()) or drawing_targets.validate_target(item))
        except (ValueError, OSError):
            raise StartupError("invalid") from None
    cfg.update(openAtLogin=open_at_login, drawingStartupPaths=drawing_targets.normalize_paths(checked))


def import_config(imported: dict) -> dict:
    """Import a backup without ever taking executable paths from it."""
    local, save = _latest()
    cfg = config.merge_imported_config({**imported, "drawingStartupPaths": []})
    if startup_mode(local) == "drawing":
        cfg.update(openAtLogin=False, drawingStartupPaths=local["drawingStartupPaths"])
    changed = startup_mode(local) != startup_mode(cfg)
    # A backup is not explicit permission to override a Windows disable.
    explicit = not autostart.is_autostart_supported()
    return _apply(cfg, explicit=explicit, save=save, register=changed)


def reset_config() -> dict:
    local, save = _latest()
    register = startup_mode(local) != "manual" or autostart.is_autostart_supported()
    return _apply(config.default_hotkey_config(), explicit=False, save=save, register=register)
