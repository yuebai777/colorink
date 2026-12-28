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
import struct
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DCOMP_DLL = ROOT / "native_dcomp" / "dcomp_filter.dll"
DCOMP_BUILT = ROOT / "native_dcomp" / "target" / "release" / "dcomp_filter.dll"
PICKER_SRC = ROOT / "core" / "picker_hook.c"
PICKER_DLL = ROOT / "core" / "picker_hook.dll"
WATCHER_EXE = ROOT / "native_watcher" / "target" / "release" / "ColorinkWatcher.exe"

REQUIRED_DCOMP_EXPORTS: frozenset[str] = frozenset({
    "dcomp_filter_init",
    "dcomp_filter_set_active",
    "dcomp_filter_raise_overlays",
    "dcomp_filter_set_mode",
    "dcomp_filter_get_mode_count",
    "dcomp_filter_set_target",
    "dcomp_filter_set_region",
    "dcomp_filter_set_regions",
    "dcomp_filter_is_active",
    "dcomp_filter_is_healthy",
    "dcomp_filter_get_last_error",
    "dcomp_filter_set_present_mode",
    "dcomp_filter_get_present_mode",
    "dcomp_filter_get_screen_count",
    "dcomp_filter_get_screen_info",
    "dcomp_filter_get_frame_count",
    "dcomp_filter_get_stats",
    "dcomp_filter_cleanup",
    "picker_lab_limits",
    "picker_disc_limits",
    "picker_create",
    "picker_render",
    "picker_destroy",
})
FORBIDDEN_DCOMP_IMPORTS: frozenset[str] = frozenset({"d3dcompiler_47.dll"})


def _read_cstr(data: bytes, offset: int) -> str:
    end = data.find(b"\x00", offset)
    if end < 0:
        end = len(data)
    return data[offset:end].decode("ascii", errors="replace")


def inspect_pe_dll(path: Path) -> tuple[set[str], set[str]]:
    """Parse a PE32/PE32+ DLL and return (exported_names, lowercase_import_dlls)."""
    data = path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError(f"Not a valid PE file (missing MZ header): {path}")
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 24 > len(data) or data[pe_off:pe_off + 4] != b"PE\x00\x00":
        raise ValueError(f"Not a valid PE file (missing PE signature): {path}")
    num_sections = struct.unpack_from("<H", data, pe_off + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe_off + 20)[0]
    opt_off = pe_off + 24
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic == 0x20B:  # PE32+
        dd_off = opt_off + 112
    elif magic == 0x10B:  # PE32
        dd_off = opt_off + 96
    else:
        raise ValueError(f"Unsupported PE optional header magic 0x{magic:X}: {path}")

    sec_off = opt_off + opt_size
    sections: list[tuple[int, int, int, int]] = []
    for i in range(num_sections):
        base = sec_off + i * 40
        vsize, va, raw_size, raw_ptr = struct.unpack_from("<IIII", data, base + 8)
        sections.append((va, max(vsize, raw_size), raw_ptr, raw_size))

    def rva_to_off(rva: int) -> int | None:
        for va, span, raw_ptr, raw_size in sections:
            if va <= rva < va + span:
                delta = rva - va
                if delta < raw_size:
                    return raw_ptr + delta
        return None

    exports: set[str] = set()
    exp_rva, exp_size = struct.unpack_from("<II", data, dd_off)
    if exp_rva and exp_size:
        exp_off = rva_to_off(exp_rva)
        if exp_off is not None and exp_off + 40 <= len(data):
            num_names = struct.unpack_from("<I", data, exp_off + 24)[0]
            names_rva = struct.unpack_from("<I", data, exp_off + 32)[0]
            names_off = rva_to_off(names_rva)
            if names_off is not None:
                for i in range(num_names):
                    nrva = struct.unpack_from("<I", data, names_off + i * 4)[0]
                    noff = rva_to_off(nrva)
                    if noff is not None:
                        exports.add(_read_cstr(data, noff))

    imports: set[str] = set()
    imp_rva, imp_size = struct.unpack_from("<II", data, dd_off + 8)
    if imp_rva and imp_size:
        imp_off = rva_to_off(imp_rva)
        if imp_off is not None:
            pos = imp_off
            while pos + 20 <= len(data):
                desc = struct.unpack_from("<IIIII", data, pos)
                if not any(desc):
                    break
                name_rva = desc[3]
                noff = rva_to_off(name_rva)
                if noff is not None:
                    imports.add(_read_cstr(data, noff).lower())
                pos += 20

    return exports, imports


def verify_dcomp_dll(path: Path, *, check_freshness: bool = False) -> list[str]:
    """Validate dcomp_filter.dll exports, runtime imports, and optional freshness."""
    errors: list[str] = []
    if not path.is_file() or path.stat().st_size <= 0:
        return [f"Missing or empty DLL: {path}"]
    try:
        exports, imports = inspect_pe_dll(path)
    except Exception as exc:
        return [f"Failed to parse PE DLL {path}: {exc}"]
    missing_exports = sorted(REQUIRED_DCOMP_EXPORTS - exports)
    if missing_exports:
        errors.append(f"Missing exports in {path.name}: {', '.join(missing_exports)}")
    forbidden = sorted(FORBIDDEN_DCOMP_IMPORTS & imports)
    if forbidden:
        errors.append(f"Forbidden runtime imports in {path.name}: {', '.join(forbidden)}")
    if check_freshness:
        dcomp_dir = ROOT / "native_dcomp"
        sources = [dcomp_dir / "build.rs", *(dcomp_dir / "src").glob("*")]
        newest_src = max((p.stat().st_mtime for p in sources if p.is_file()), default=0.0)
        if path.stat().st_mtime + 1e-3 < newest_src:
            errors.append(
                f"{path.name} is older than native_dcomp sources; rebuild with "
                "python tools/release/build_native.py --dcomp"
            )
    return errors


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
    target_dll = DCOMP_DLL if copy_to_repo else DCOMP_BUILT
    errors = verify_dcomp_dll(target_dll)
    if errors:
        raise SystemExit("dcomp_filter.dll verification failed:\n  " + "\n  ".join(errors))
    return target_dll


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
        errors = verify_dcomp_dll(DCOMP_DLL)
        if errors:
            for err in errors:
                print(f"ERROR: {err}")
            raise SystemExit(1)
        print("dcomp_filter.dll PE verification OK (exports complete, no d3dcompiler_47.dll import)")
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
