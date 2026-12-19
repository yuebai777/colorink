"""Reproducible native artifact build and SHA-256 verification helper.

Builds and/or verifies:
  - ``native_dcomp/dcomp_filter.dll`` (Rust cdylib via Cargo)
  - ``core/picker_hook.dll`` (Win32 C DLL via MSVC ``cl.exe``)
  - ``native_watcher/target/release/ColorinkWatcher.exe`` (Rust static CRT)

Usage:
  python tools/release/build_native.py --verify-only
  python tools/release/build_native.py --dcomp --picker --watcher
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DCOMP_DLL = ROOT / "native_dcomp" / "dcomp_filter.dll"
DCOMP_BUILT = ROOT / "native_dcomp" / "target" / "release" / "dcomp_filter.dll"
PICKER_SRC = ROOT / "core" / "picker_hook.c"
PICKER_DLL = ROOT / "core" / "picker_hook.dll"
WATCHER_EXE = ROOT / "native_watcher" / "target" / "release" / "ColorinkWatcher.exe"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def find_vcvars64() -> Path | None:
    """Locate MSVC ``vcvars64.bat`` via ``vswhere.exe`` or standard VS paths."""
    pf86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
    vswhere = Path(pf86) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if vswhere.is_file():
        res = subprocess.run(
            [
                str(vswhere),
                "-latest",
                "-products",
                "*",
                "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                "-property",
                "installationPath",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        install = res.stdout.strip()
        if install:
            cand = Path(install) / "VC" / "Auxiliary" / "Build" / "vcvars64.bat"
            if cand.is_file():
                return cand
    for base in (
        Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "Microsoft Visual Studio",
        Path(pf86) / "Microsoft Visual Studio",
    ):
        if base.is_dir():
            for cand in sorted(base.glob("*/*/VC/Auxiliary/Build/vcvars64.bat"), reverse=True):
                return cand
    return None


def build_dcomp(*, copy_to_repo: bool = True) -> Path:
    subprocess.run(
        [
            "cargo",
            "build",
            "--release",
            "--locked",
            "--manifest-path",
            str(ROOT / "native_dcomp" / "Cargo.toml"),
        ],
        check=True,
        cwd=ROOT,
    )
    if not DCOMP_BUILT.is_file() or not DCOMP_BUILT.stat().st_size:
        raise SystemExit(f"Missing or empty build output: {DCOMP_BUILT}")
    if copy_to_repo:
        shutil.copy2(DCOMP_BUILT, DCOMP_DLL)
    return DCOMP_DLL if copy_to_repo else DCOMP_BUILT


def build_watcher() -> Path:
    subprocess.run(
        [
            "cargo",
            "rustc",
            "--release",
            "--locked",
            "--manifest-path",
            str(ROOT / "native_watcher" / "Cargo.toml"),
            "--",
            "-C",
            "target-feature=+crt-static",
        ],
        check=True,
        cwd=ROOT,
    )
    if not WATCHER_EXE.is_file() or not WATCHER_EXE.stat().st_size:
        raise SystemExit(f"Missing or empty build output: {WATCHER_EXE}")
    return WATCHER_EXE


def build_picker() -> Path:
    out_obj = ROOT / "core" / "picker_hook.obj"
    out_exp = ROOT / "core" / "picker_hook.exp"
    out_lib = ROOT / "core" / "picker_hook.lib"
    cmd_args = [
        "cl",
        "/nologo",
        "/LD",
        "/O2",
        str(PICKER_SRC),
        f"/Fe:{PICKER_DLL}",
        f"/Fo:{out_obj}",
        "user32.lib",
    ]
    if shutil.which("cl"):
        subprocess.run(cmd_args, check=True, cwd=ROOT)
    else:
        vcvars = find_vcvars64()
        if vcvars is None:
            raise SystemExit("MSVC cl.exe / vcvars64.bat not found; cannot build picker_hook.dll")
        joined = subprocess.list2cmdline(cmd_args)
        subprocess.run(
            ["cmd", "/d", "/s", "/c", f'"{vcvars}" && {joined}'],
            check=True,
            cwd=ROOT,
        )
    for artifact in (out_obj, out_exp, out_lib):
        if artifact.exists():
            artifact.unlink(missing_ok=True)
    if not PICKER_DLL.is_file() or not PICKER_DLL.stat().st_size:
        raise SystemExit(f"Missing or empty build output: {PICKER_DLL}")
    return PICKER_DLL


def print_checksums(paths: list[Path]) -> int:
    missing = 0
    for path in paths:
        if path.is_file() and path.stat().st_size > 0:
            print(f"{sha256_file(path)}  {path.relative_to(ROOT)}  ({path.stat().st_size:,} bytes)")
        else:
            print(f"MISSING  {path.relative_to(ROOT)}")
            missing += 1
    return missing


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and verify Colorink native artifacts")
    parser.add_argument("--verify-only", action="store_true", help="Only print SHA-256 of existing artifacts")
    parser.add_argument("--dcomp", action="store_true", help="Build native_dcomp/dcomp_filter.dll")
    parser.add_argument("--picker", action="store_true", help="Build core/picker_hook.dll")
    parser.add_argument("--watcher", action="store_true", help="Build ColorinkWatcher.exe")
    parser.add_argument("--all", action="store_true", help="Build all native artifacts")
    args = parser.parse_args()

    if args.verify_only or not (args.dcomp or args.picker or args.watcher or args.all):
        missing = print_checksums([DCOMP_DLL, PICKER_DLL, WATCHER_EXE])
        if missing:
            raise SystemExit(1)
        return

    built: list[Path] = []
    if args.all or args.dcomp:
        built.append(build_dcomp())
    if args.all or args.picker:
        built.append(build_picker())
    if args.all or args.watcher:
        built.append(build_watcher())
    print_checksums(built)


if __name__ == "__main__":
    main()
