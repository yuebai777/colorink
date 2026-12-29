"""Current-user login registration. All changes keep the two values in sync."""
import sys

_RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_STARTUP_APPROVED_KEY_PATH = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
)
_VALUE_NAME = "Colorink"
LOGIN_AUTOSTART_ARG = "--autostart"
# Bit 0 of the first byte of StartupApproved\Run means disabled.
_STARTUP_APPROVED_ENABLED = b"\x02" + b"\x00" * 11


def format_run_command(executable: str, *, login_arg: bool = False) -> str:
    """Format the quoted HKCU Run command, optionally with the fixed login flag."""
    cmd = f'"{executable}"'
    return f"{cmd} {LOGIN_AUTOSTART_ARG}" if login_arg else cmd


class RegistryRollbackError(Exception):
    """The previous Run or StartupApproved value could not be restored."""


def is_autostart_supported() -> bool:
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def _is_approval_disabled(raw_value) -> bool:
    return (isinstance(raw_value, (bytes, bytearray, memoryview))
            and len(raw_value) > 0 and bool(raw_value[0] & 1))


def _read_value(winreg, path):
    try:
        key = winreg.OpenKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_QUERY_VALUE)
        try:
            return winreg.QueryValueEx(key, _VALUE_NAME)
        finally:
            winreg.CloseKey(key)
    except FileNotFoundError:
        return None


def _write_value(winreg, path, record):
    if record is None:
        try:
            key = winreg.OpenKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE)
            try:
                winreg.DeleteValue(key, _VALUE_NAME)
            finally:
                winreg.CloseKey(key)
        except FileNotFoundError:
            pass
    else:
        key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE)
        try:
            value, kind = record
            winreg.SetValueEx(key, _VALUE_NAME, 0, kind, value)
        finally:
            winreg.CloseKey(key)


def is_autostart_blocked_by_windows() -> bool:
    """Check Task Manager's disabled marker, even if Run is currently missing."""
    if sys.platform != "win32":
        return False
    import winreg
    try:
        record = _read_value(winreg, _STARTUP_APPROVED_KEY_PATH)
        return record is not None and _is_approval_disabled(record[0])
    except OSError:
        return False


def apply_autostart(enabled: bool, *, clear_disabled_approval: bool = True,
                    watcher_path: str | None = None) -> bool:
    """Apply a quoted program path (plus fixed ``--autostart`` for login mode).

    Never accepts caller-supplied arguments. Ordinary startup and target
    edits leave Windows' disabled marker alone. Report incomplete rollback
    separately so the UI can offer repair instead of showing a false success.
    """
    if not is_autostart_supported():
        return False
    import winreg

    changed = []
    try:
        run = _read_value(winreg, _RUN_KEY_PATH)
        approval = _read_value(winreg, _STARTUP_APPROVED_KEY_PATH)
        desired_run = desired_approval = None
        if enabled:
            executable = watcher_path or sys.executable
            if '"' in executable or "\0" in executable:
                return False
            desired_run = (
                format_run_command(executable, login_arg=watcher_path is None),
                winreg.REG_SZ,
            )
            desired_approval = approval
            if clear_disabled_approval and approval and _is_approval_disabled(approval[0]):
                desired_approval = (_STARTUP_APPROVED_ENABLED, winreg.REG_BINARY)
        for path, old, new in (
            (_RUN_KEY_PATH, run, desired_run),
            (_STARTUP_APPROVED_KEY_PATH, approval, desired_approval),
        ):
            if old != new:
                changed.append((path, old))
                _write_value(winreg, path, new)
        return True
    except (OSError, ValueError, TypeError):
        failed = False
        for path, old in reversed(changed):
            try:
                if _read_value(winreg, path) != old:
                    _write_value(winreg, path, old)
            except (OSError, ValueError, TypeError):
                failed = True
        if failed:
            raise RegistryRollbackError() from None
        return False
