"""Exercise the packaging boundary without launching an installer or an app."""

import hashlib
import re
import runpy
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

import build_pyqt
from core import updater
from tools.release import verify_bundle

ROOT = Path(__file__).resolve().parents[1]
WATCHER = "watcher/ColorinkWatcher.exe"
DIGEST = "watcher/ColorinkWatcher.sha256"
RELEASE = "native_watcher/target/release/ColorinkWatcher.exe"
PAYLOAD = b"test-only watcher bytes"
HASH = hashlib.sha256(PAYLOAD).hexdigest().encode("ascii")


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data)


def test_build_stops_before_clean_if_cargo_produces_no_helper(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / "dist/previous.exe", b"previous")
    monkeypatch.setattr(build_pyqt, "_verify_version_consistency", lambda: "1.0.0")
    # No external commands run in this test, even if packaging erroneously continues.
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: None)
    with pytest.raises(SystemExit, match="ColorinkWatcher"):
        build_pyqt.build(skip_installer=True)
    assert (tmp_path / "dist/previous.exe").read_bytes() == b"previous"


def test_inputs_only_requires_watcher_sources_without_needing_build_output(tmp_path, monkeypatch):
    monkeypatch.setattr(verify_bundle, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(verify_bundle, "INSTALLER_INPUTS", ())
    monkeypatch.setattr(verify_bundle, "_failures", [])
    verify_bundle.check_inputs([])
    assert any("native_watcher/Cargo.lock" in failure for failure in verify_bundle._failures)
    for rel in ["Cargo.lock", "Cargo.toml", "src/main.rs", "build.rs"]:
        write(tmp_path / "native_watcher" / rel, b"stub")
    verify_bundle._failures.clear()
    verify_bundle.check_inputs([])
    assert not verify_bundle._failures


@pytest.mark.parametrize("spec", ["Colorink.spec", "Colorink Onefile.spec"])
def test_spec_supplies_matching_watcher_and_checksum(tmp_path, spec):
    # Stop PyInstaller at its input boundary, without touching build/ or dist/.
    class InputsReady(Exception):
        pass

    inputs = {}

    def capture_analysis(*args, datas, **kwargs):
        for source, dest in datas:
            if dest == "watcher":
                inputs[f"{dest}/{Path(source).name}"] = Path(source).read_bytes()
        raise InputsReady

    write(tmp_path / RELEASE, PAYLOAD)
    with pytest.raises(InputsReady):
        runpy.run_path(str(ROOT / spec), init_globals={
            "Analysis": capture_analysis, "SPECPATH": str(tmp_path), "workpath": str(tmp_path),
        })
    assert inputs == {WATCHER: PAYLOAD, DIGEST: HASH}


@pytest.mark.parametrize("flavor", ["onedir", "onefile"])
@pytest.mark.parametrize("binary,checksum", [
    (PAYLOAD, HASH), (None, HASH), (PAYLOAD, None), (PAYLOAD, b"0" * 64),
    (b"stale", hashlib.sha256(b"stale").hexdigest().encode("ascii")),
])
def test_release_rejects_missing_or_stale_helper(tmp_path, monkeypatch, flavor, binary, checksum):
    monkeypatch.setattr(verify_bundle, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(verify_bundle, "_failures", [])
    write(tmp_path / RELEASE, PAYLOAD)
    files = {name: data for name, data in [(WATCHER, binary), (DIGEST, checksum)] if data}
    if flavor == "onedir":
        monkeypatch.setattr(verify_bundle, "ONEDIR_DIR", tmp_path)
        write(tmp_path / "Colorink.exe", b"stub")
        write(tmp_path / "LICENSE", b"license")
        for plugin in verify_bundle.REQUIRED_IMAGEFORMAT_PLUGINS:
            write(tmp_path / "_internal" / "PyQt6" / "Qt6" / "plugins" / "imageformats" / plugin, b"qt-plugin")
        for name, data in files.items():
            write(tmp_path / "_internal" / name, data)
        verify_bundle.check_onedir([])
    else:
        writer = pytest.importorskip("PyInstaller.archive.writers")
        exe = tmp_path / "Colorink.exe"
        monkeypatch.setattr(verify_bundle, "ONEFILE_EXE", exe)
        entries = []
        for plugin in verify_bundle.REQUIRED_IMAGEFORMAT_PLUGINS:
            rel = f"PyQt6/Qt6/plugins/imageformats/{plugin}"
            write(tmp_path / rel, b"qt-plugin")
            entries.append((rel, str(tmp_path / rel), True, "x"))
        for name, data in files.items():
            write(tmp_path / name, data)
            entries.append((name, str(tmp_path / name), True, "x"))
        writer.CArchiveWriter(str(exe), entries, "python3.dll")
        verify_bundle.check_onefile([])
    assert bool(verify_bundle._failures) == ((binary, checksum) != (PAYLOAD, HASH))


@pytest.mark.parametrize("missing", [WATCHER, DIGEST, None])
def test_installer_requires_complete_watcher_payload(tmp_path, missing):
    compiler = build_pyqt._find_inno_compiler()
    if not compiler:
        pytest.skip("Inno Setup unavailable")
    write(tmp_path / "Colorink.exe", b"stub")
    for name, data in [(WATCHER, PAYLOAD), (DIGEST, HASH)]:
        if name != missing:
            write(tmp_path / "_internal" / name, data)
    result = subprocess.run([
        compiler, "/Q", f"/DSourceDir={tmp_path}", f"/DOutputDirPath={tmp_path / 'out'}",
        str(ROOT / "installer" / "Colorink.iss"),
    ], capture_output=True, check=False)
    assert (result.returncode == 0) == (missing is None), result.stderr


def run_inno_decision(tmp_path, code):
    """Run only a test decision in InitializeSetup. Abort before any installer step."""
    compiler = build_pyqt._find_inno_compiler()
    if not compiler:
        pytest.skip("Inno Setup unavailable")
    assert not re.search(r"Reg(Delete|Query|Write)|\bExec\(|TerminateProcess|SetEvent|OpenEvent",
                         code, re.IGNORECASE)
    harness = r"""
[Setup]
AppName=ColorinkTest
AppVersion=1
PrivilegesRequired=lowest
DefaultDirName={localappdata}\ColorinkTest
OutputDir=.
OutputBaseFilename=decision
Uninstallable=no
CreateAppDir=no
[Code]
"""
    script = tmp_path / "decision.iss"
    script.write_text(harness + code, encoding="utf-8-sig")
    subprocess.run([compiler, "/Q", str(script)], check=True, cwd=tmp_path)
    subprocess.run([str(tmp_path / "decision.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/SP-"],
                   cwd=tmp_path, timeout=15, check=False)
    return (tmp_path / "results.txt").read_text().splitlines()


def test_uninstall_only_cleans_own_exact_run_paths(tmp_path):
    """Compile just the registry decision against fakes. No install or uninstall runs."""
    iss = (ROOT / "installer/Colorink.iss").read_text(encoding="utf-8-sig")
    definitions = "\n".join(line for line in iss.splitlines()
                            if line.startswith(("#define MyAppExeName ", "#define WatcherExe ")))
    cleanup = iss[iss.index("function StripQuotesAndLower"):iss.index("procedure CurUninstallStepChanged")]
    constants = iss.split("[Code]")[1].split("function ")[0]
    harness = r"""
var
  Entry, Deleted: String;
function FakeRead(Root: Integer; Key, Name: String; var Value: String): Boolean;
begin
  Result := (Root = HKEY_CURRENT_USER) and (Key = RUN_KEY_PATH) and (Name = 'Colorink');
  Value := Entry;
end;
function FakeDelete(Root: Integer; Key, Name: String): Boolean;
begin
  Result := (Root = HKEY_CURRENT_USER) and (Name = 'Colorink');
  if Result and (Key = RUN_KEY_PATH) then Deleted := Deleted + 'R'
  else if Result and (Key = STARTUP_APPROVED_PATH) then Deleted := Deleted + 'A'
  else Deleted := Deleted + 'X';
end;
@cleanup@
procedure Check(Value: String);
begin
  Entry := Value;
  Deleted := '';
  CleanupAutostartIfPointingHere();
  SaveStringToFile(ExpandConstant('{src}\results.txt'), Deleted + '.' + #13#10, True);
end;
function InitializeSetup(): Boolean;
begin
  Result := False;
  Check(' "C:\Program Files\Colorink\Colorink.exe" ');
  Check('"C:\Program Files\Colorink\Colorink.exe" --autostart');
  Check('"C:\PROGRAM FILES\Colorink\_internal\watcher\ColorinkWatcher.exe"');
  Check('C:\Program Files\Colorink2\_internal\watcher\ColorinkWatcher.exe');
  Check('"C:\Program Files\Colorink\Colorink.watcher\ColorinkWatcher.exe"');
  Check('"C:\Program Files\Colorink\_internal\watcher\ColorinkWatcher.exe" --extra');
  Check('"C:\Program Files\Colorink\Colorink.exe" --extra');
  Check('C:\Program Files\Colorink\Colorink.exe.old');
end;
"""
    cleanup = cleanup.replace("RegQueryStringValue(", "FakeRead(").replace("RegDeleteValue(", "FakeDelete(")
    cleanup = cleanup.replace("{app}", r"C:\Program Files\Colorink")
    result = run_inno_decision(tmp_path, definitions + "\n" + constants + harness.replace("@cleanup@", cleanup))
    assert result == [
        "RA.", "RA.", "RA.", ".", ".", ".", ".", ".",
    ]


def test_installer_finds_only_own_exact_process_image(tmp_path):
    """Only read the test bootstrapper's image. The harness has no stop API."""
    iss = (ROOT / "installer/Colorink.iss").read_text(encoding="utf-8-sig")
    readonly = iss[iss.index("function GetCurrentProcessId"):iss.index("function OpenEvent")]
    code = readonly + r"""
function InitializeSetup(): Boolean;
var
  Process: THandle;
  Path: String;
begin
  Result := False;
  Path := ExpandConstant('{src}\decision.exe');
  Process := FindInstalledProcess(Path, False);
  if Process <> 0 then begin
    CloseHandle(Process);
    SaveStringToFile(ExpandConstant('{src}\results.txt'), 'found', False);
  end;
  Process := FindInstalledProcess(ExpandConstant('{src}\other\decision.exe'), False);
  if Process <> 0 then begin
    CloseHandle(Process);
    SaveStringToFile(ExpandConstant('{src}\results.txt'), 'wrong copy', True);
  end;
end;
"""
    assert run_inno_decision(tmp_path, code) == ["found"]


@pytest.mark.parametrize("state", ["legacy", "upgrade", "missing", "stale", "locked"])
def test_onedir_update_protects_existing_install(tmp_path, state):
    shell = shutil.which("powershell.exe")
    if not shell:
        pytest.skip("Windows PowerShell unavailable")
    app = tmp_path / "绘画 软件"
    exe = app / "Colorink.exe"
    watcher = app / "_internal" / WATCHER
    write(exe, b"old")
    if state != "legacy":
        write(watcher, b"old")
    archive = tmp_path / "Colorink-Onedir.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Colorink/Colorink.exe", b"new")
        if state != "missing":
            z.writestr("Colorink/_internal/" + WATCHER, PAYLOAD)
            z.writestr("Colorink/_internal/" + DIGEST, b"0" * 64 if state == "stale" else HASH)

    # Real archive extraction and file locking. No waits on, or launches of, real apps.
    script = tmp_path / "update.ps1"
    preamble = (
        # Do not use modules inherited from a different PowerShell host.
        "$env:PSModulePath = Join-Path $PSHOME 'Modules'\n"
        "function Wait-Process {}\n"
        "function Start-Sleep {}\n"
        "function Start-Process { Set-Content -LiteralPath 'relaunched' -Value 'yes' }\n"
    )
    if state == "locked":
        preamble += "$lock = [IO.File]::OpenRead((Resolve-Path '绘画 软件/_internal/" + WATCHER + "'))\n"
    script.write_text(
        preamble + updater.build_onedir_update_script(str(archive), str(exe), current_pid=0),
        encoding="utf-8-sig",
    )
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        cwd=tmp_path, capture_output=True, timeout=30, check=False,
    )
    updated = state in ("legacy", "upgrade")
    assert (result.returncode == 0) == updated, result.stderr
    assert exe.read_bytes() == (b"new" if updated else b"old")
    assert watcher.read_bytes() == (PAYLOAD if updated else b"old")
    assert (tmp_path / "relaunched").exists() == updated


def test_release_rejects_outdated_watcher_version(tmp_path, monkeypatch):
    monkeypatch.setattr(verify_bundle, "_failures", [])
    monkeypatch.setattr(verify_bundle, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(verify_bundle, "ONEDIR_DIR", tmp_path)
    monkeypatch.setattr(verify_bundle, "ONEFILE_EXE", tmp_path / "onefile.exe")
    monkeypatch.setattr(verify_bundle, "INSTALLER_EXE", tmp_path / "installer.exe")
    for name in ["Colorink.exe", "onefile.exe", "installer.exe", "_internal/" + WATCHER]:
        write(tmp_path / name, b"fixture")

    def version_of(file):
        return ("0.0.1.0",) * 2 if file.name == "ColorinkWatcher.exe" else ("1.0.0.0",) * 2

    monkeypatch.setattr(verify_bundle, "_exe_versions", version_of)
    verify_bundle.check_exe_versions("1.0.0")
    assert len(verify_bundle._failures) == 1
    assert "ColorinkWatcher.exe" in verify_bundle._failures[0]
