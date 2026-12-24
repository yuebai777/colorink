import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path


WATCHER_EXE = Path("native_watcher/target/release/ColorinkWatcher.exe")


def _build_native_dlls():
    """Optionally rebuild native_dcomp and picker_hook from source before packaging."""
    script = Path(__file__).resolve().parent / "tools" / "release" / "build_native.py"
    try:
        subprocess.run([sys.executable, str(script), "--dcomp", "--picker"], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Cannot rebuild native DLLs: {exc}") from exc


def _build_watcher():
    try:
        # The watcher survives a onefile exit. Loading VCRUNTIME140.dll from
        # PyInstaller's temporary directory would block the parent's cleanup.
        subprocess.run([
            "cargo", "rustc", "--release", "--locked",
            "--manifest-path", "native_watcher/Cargo.toml",
            "--", "-C", "target-feature=+crt-static",
        ], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Cannot build ColorinkWatcher.exe: {exc}") from exc
    if not WATCHER_EXE.is_file() or not WATCHER_EXE.stat().st_size:
        raise SystemExit(f"Missing or empty build output: {WATCHER_EXE}")


def watcher_datas(spec_dir, work_dir):
    """Both PyInstaller specs require the unmodified EXE and its SHA-256."""
    exe = Path(spec_dir) / WATCHER_EXE
    checksum = Path(work_dir) / "ColorinkWatcher.sha256"
    checksum.write_text(hashlib.sha256(exe.read_bytes()).hexdigest(), encoding="ascii")
    return [(str(exe), "watcher"), (str(checksum), "watcher")]


def _strip_dist(dist_dir: str):
    """Remove unnecessary bloat from the built distribution folder."""
    removed = 0

    unused_names = {
        'opengl32sw.dll',
        'qt6pdf.dll',
        'qt6network.dll',
        'qt6svg.dll',
        'qpdf.dll',
        'qsvg.dll',
        'qsvgicon.dll',
        'qjpeg.dll',
        'qwebp.dll',
        'qtiff.dll',
        'qicns.dll',
        'qgif.dll',
        'qtga.dll',
        'qwbmp.dll',
        'qtuiotouchplugin.dll',
    }
    unused_path_parts = (
        os.sep + 'numpy' + os.sep + 'random' + os.sep,
        os.sep + 'numpy' + os.sep + 'fft' + os.sep,
        os.sep + 'numpy' + os.sep + '_core' + os.sep + '_multiarray_tests.',
    )
    unused_pil_prefixes = (
        '_avif.',
        '_webp.',
        '_imagingcms.',
        '_imagingmath.',
        '_imagingtk.',
    )

    # 1. Drop unused Qt DLLs/plugins, Pillow codecs and numpy submodules.
    for root, dirs, files in os.walk(dist_dir):
        for f in files:
            path = os.path.join(root, f)
            full = path.lower()
            if (
                f.lower() in unused_names
                or any(part.lower() in full for part in unused_path_parts)
                or f.lower().startswith(unused_pil_prefixes)
            ):
                sz = os.path.getsize(path)
                os.remove(path)
                removed += sz
                print(f"  Stripped: {os.path.relpath(path, dist_dir)} "
                      f"({sz / (1024*1024):.1f} MB)")

    # 2. Pure-Python packages pulled in by hooks but never used by the app.
    for dirname in ('yaml', 'charset_normalizer'):
        dir_path = os.path.join(dist_dir, '_internal', dirname)
        if os.path.isdir(dir_path):
            for dp, _, files in os.walk(dir_path):
                for f in files:
                    removed += os.path.getsize(os.path.join(dp, f))
            shutil.rmtree(dir_path)
            print(f"  Stripped: _internal/{dirname}/")

    # 3. Qt6 translations — keep only Chinese + English (~0.3 MB of ~5.8 MB).
    trans_dir = None
    for root, dirs, files in os.walk(dist_dir):
        if os.path.basename(root) == 'translations' and 'Qt6' in root:
            trans_dir = root
            break
    if trans_dir:
        trans_removed = 0
        keep_patterns = ('qt_zh_CN.qm', 'qt_zh_TW.qm', 'qt_en.qm',
                         'qtbase_zh_CN.qm', 'qtbase_zh_TW.qm', 'qtbase_en.qm',
                         'qt_help_zh_CN.qm', 'qt_help_zh_TW.qm', 'qt_help_en.qm')
        for f in os.listdir(trans_dir):
            if f.endswith('.qm') and f not in keep_patterns:
                path = os.path.join(trans_dir, f)
                sz = os.path.getsize(path)
                os.remove(path)
                trans_removed += sz
                removed += sz
        kept = len(os.listdir(trans_dir))
        print(f"  Stripped translations: kept {kept} .qm files "
              f"({trans_removed / (1024*1024):.1f} MB)")

    if removed > 0:
        print(f"  Total stripped: {removed / (1024*1024):.1f} MB")
    else:
        print("  Nothing to strip.")


def run_pyinstaller(spec_file, label):
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--clean",
        "--noconfirm",
        "--distpath", os.path.join("dist", label),
        "--workpath", os.path.join("build", label),
        spec_file,
    ]
    print(f"\n{'='*60}")
    print(f"  Building: {label}  ({spec_file})")
    print(f"{'='*60}")
    try:
        subprocess.run(cmd, check=True)
        print(f"  [OK] {label} — build succeeded")
        return True
    except subprocess.CalledProcessError as e:
        print(f"  [FAIL] {label} — {e}")
        return False

def _find_inno_compiler() -> str | None:
    """Locate Inno Setup 6's ``ISCC.exe`` compiler on Windows."""
    env_path = os.environ.get("INNO_ISCC", "").strip()
    if env_path and os.path.isfile(env_path):
        return env_path
    on_path = shutil.which("iscc") or shutil.which("ISCC")
    if on_path:
        return on_path
    candidates = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6", "ISCC.exe"),
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        r"C:\Program Files\Inno Setup 6\ISCC.exe",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def run_inno_setup(version: str) -> bool:
    iss_path = os.path.join("installer", "Colorink.iss")
    print(f"\n{'='*60}")
    print(f"  Building: Installer  ({iss_path})")
    print(f"{'='*60}")
    if not os.path.isfile(iss_path):
        print(f"  [FAIL] Installer — missing {iss_path}")
        return False
    iscc = _find_inno_compiler()
    if not iscc:
        print(
            "  [FAIL] Installer — ISCC.exe not found. "
            "Install Inno Setup 6 (e.g. `winget install JRSoftware.InnoSetup`) "
            "or set INNO_ISCC."
        )
        return False
    cmd = [iscc, f"/DMyAppVersion={version}", iss_path]
    try:
        subprocess.run(cmd, check=True)
        print("  [OK] Installer — build succeeded")
        return True
    except subprocess.CalledProcessError as e:
        print(f"  [FAIL] Installer — {e}")
        return False


def _verify_version_consistency() -> str:
    """Fail fast before packaging when APP_VERSION has drifted from the
    Windows file version or the release notes heading."""
    from core import updater
    v = updater.APP_VERSION
    info = ""
    notes = ""
    try:
        with open("file_version_info.txt", "r", encoding="utf-8") as f:
            info = f.read()
    except OSError:
        pass
    try:
        with open("release_notes.md", "r", encoding="utf-8") as f:
            notes = f.read()
    except OSError:
        pass
    expected = f"StringStruct('FileVersion', '{v}.0')"
    if expected not in info:
        raise SystemExit(
            f"Version drift: file_version_info.txt missing {expected!r}. "
            f"Bump it to match core.updater.APP_VERSION ({v})."
        )
    if not notes.startswith(f"## v{v}\n"):
        raise SystemExit(
            f"Version drift: release_notes.md must start with '## v{v}'."
        )
    print(f"  Version consistency OK: v{v}")
    return v


def _verify_native_dcomp() -> None:
    from tools.release.build_native import DCOMP_DLL, verify_dcomp_dll

    errors = verify_dcomp_dll(DCOMP_DLL, check_freshness=True)
    if errors:
        raise SystemExit("dcomp_filter.dll check failed:\n  " + "\n  ".join(errors))
    print("  Native dcomp_filter.dll OK (exports complete, no d3dcompiler_47.dll import)")


def build(skip_installer: bool = False):
    try:
        import PyInstaller
    except ImportError:
        print("Installing PyInstaller...")
        subprocess.run([sys.executable, "-m", "pip", "install", "pyinstaller"], check=True)

    version = _verify_version_consistency()
    _verify_native_dcomp()
    _build_watcher()

    # Clean
    for d in ["build", "dist"]:
        if os.path.isdir(d):
            print(f"Cleaning {d}/ ...")
            shutil.rmtree(d)

    results = {}
    results["onedir"] = run_pyinstaller("Colorink.spec", "Onedir")
    if results["onedir"]:
        onedir_path = os.path.join("dist", "Onedir", "Colorink")
        if os.path.isdir(onedir_path):
            _strip_dist(onedir_path)
            # GPL-3.0 compliance: ship the LICENSE text inside the onedir
            # bundle (and therefore inside both Colorink-Onedir.zip and the
            # Inno Setup installer built from it). Kept next to Colorink.exe.
            try:
                src_license = os.path.join(".", "LICENSE")
                if os.path.isfile(src_license):
                    shutil.copy2(src_license, os.path.join(onedir_path, "LICENSE"))
                    print("  -> Added LICENSE to onedir bundle (GPL-3.0)")
                else:
                    print("  WARN: LICENSE not found at repo root; onedir bundle has no license")
            except Exception as exc:
                print(f"  WARN: could not copy LICENSE into onedir bundle: {exc}")
    results["onefile"] = run_pyinstaller("Colorink Onefile.spec", "Onefile")
    if not skip_installer:
        results["installer"] = run_inno_setup(version) if results["onedir"] else False

    print(f"\n{'='*60}")
    print("  Build Summary")
    print(f"{'='*60}")
    for name, ok in results.items():
        status = "OK" if ok else "FAILED"
        if name == "onefile":
            label = "Onefile"
            exe = os.path.join("dist", label, "Colorink.exe")
            if ok and os.path.exists(exe):
                sz = os.path.getsize(exe) / (1024 * 1024)
                print(f"  [{status}] {label}: {exe} ({sz:.1f} MB)")
            else:
                print(f"  [{status}] {label}")
        elif name == "installer":
            label = "Installer"
            exe = os.path.join("dist", label, "Colorink-Setup.exe")
            if ok and os.path.exists(exe):
                sz = os.path.getsize(exe) / (1024 * 1024)
                print(f"  [{status}] {label}: {exe} ({sz:.1f} MB)")
            else:
                print(f"  [{status}] {label}")
        else:
            label = "Onedir"
            dist_dir = os.path.join("dist", label)
            if ok and os.path.isdir(dist_dir):
                total = sum(
                    os.path.getsize(os.path.join(dp, f))
                    for dp, _, files in os.walk(dist_dir)
                    for f in files
                ) / (1024 * 1024)
                print(f"  [{status}] {label}: {dist_dir}\\ ({total:.1f} MB)")
            else:
                print(f"  [{status}] {label}")

    if not all(results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build Colorink Windows distributions")
    parser.add_argument(
        "--skip-installer",
        action="store_true",
        help="Skip compiling the Inno Setup installer (Colorink-Setup.exe)",
    )
    parser.add_argument(
        "--build-native",
        action="store_true",
        help="Rebuild dcomp_filter.dll and picker_hook.dll from source before packaging",
    )
    args = parser.parse_args()
    if args.build_native:
        _build_native_dlls()
    build(skip_installer=args.skip_installer)
