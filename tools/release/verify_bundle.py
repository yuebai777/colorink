#!/usr/bin/env python3
"""构建前后的一致性校验：把"人眼核对"换成可复现的断言。

用法::

    python tools/release/verify_bundle.py                # 全量校验（输入 + 版本 + 产物）
    python tools/release/verify_bundle.py --inputs-only  # 构建前门禁（不要求 dist 存在）

校验内容：

1. 两个 spec 的 ``_add_if_exists`` 声明集合一致，且每个声明文件在磁盘上真实存在
   （``_add_if_exists`` 找不到会静默跳过 —— ``mag_overlay/build/mag_filter.exe``
   就是这种"构建日志干净、发行包缺东西"的典型）。
2. ``APP_VERSION`` / ``file_version_info.txt`` / ``release_notes.md`` 三者一致。
3. 主程序、安装器和助手的 Windows FileVersion / ProductVersion 都是 ``X.Y.Z.0``。
4. 每个声明资源都真的进了 onedir 的 ``_internal`` 与 onefile 的内嵌归档。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SPEC_FILES = ("Colorink.spec", "Colorink Onefile.spec")
INSTALLER_INPUTS = (
    "installer/Colorink.iss",
    "installer/ChineseSimplified.isl",
    "installer/wizard_sidebar_light.png",
    "installer/wizard_sidebar_dark.png",
    "installer/wizard_small_light.png",
    "installer/wizard_small_dark.png",
)
ONEDIR_DIR = PROJECT_ROOT / "dist" / "Onedir" / "Colorink"
ONEFILE_EXE = PROJECT_ROOT / "dist" / "Onefile" / "Colorink.exe"
INSTALLER_EXE = PROJECT_ROOT / "dist" / "Installer" / "Colorink-Setup.exe"

_DECL_RE = re.compile(r"_add_if_exists\('([^']+)'")
REQUIRED_IMAGEFORMAT_PLUGINS = ("qjpeg.dll", "qwebp.dll", "qtiff.dll", "qgif.dll")


def _required_sponsor_avatars() -> list[str]:
    """Return bundled paths (`core/data/...`) for every avatar in sponsors.json."""
    sponsors_path = PROJECT_ROOT / "core" / "data" / "sponsors.json"
    if not sponsors_path.is_file():
        return []
    try:
        doc = json.loads(sponsors_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for entry in doc.get("sponsors", []) if isinstance(doc, dict) else []:
        if not isinstance(entry, dict):
            continue
        av = str(entry.get("avatar") or "").strip().replace("\\", "/").lstrip("/")
        if not av:
            continue
        rel = av if av.startswith("core/data/") else f"core/data/{av}"
        if rel not in seen:
            seen.add(rel)
            out.append(rel)
    return out

# 让 `import core.updater` 在任何入口下都可用。
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from build_pyqt import WATCHER_EXE

_failures: list[str] = []


def _ok(message: str) -> None:
    print(f"  [OK]   {message}")


def _fail(message: str) -> None:
    print(f"  [FAIL] {message}")
    _failures.append(message)


def app_version() -> str:
    from core.updater import APP_VERSION  # noqa: PLC0415 - 复用仓库真源

    return APP_VERSION


def declared_resources() -> list[str]:
    """两个 spec 声明的资源集合（已校验一致），返回排序后的列表。"""
    sets: list[set[str]] = []
    for spec_name in SPEC_FILES:
        spec_path = PROJECT_ROOT / spec_name
        if not spec_path.is_file():
            _fail(f"缺少 spec 文件：{spec_name}")
            return []
        sets.append(set(_DECL_RE.findall(spec_path.read_text(encoding="utf-8"))))
    if sets[0] != sets[1]:
        _fail(
            "两个 spec 的 _add_if_exists 集合不一致："
            f" 仅 {SPEC_FILES[0]} 有 {sorted(sets[0] - sets[1])}；"
            f" 仅 {SPEC_FILES[1]} 有 {sorted(sets[1] - sets[0])}"
        )
    return sorted(sets[0])


def check_inputs(resources: list[str]) -> None:
    print("\n[1/4] 构建输入（磁盘）")
    for source in ("Cargo.toml", "Cargo.lock", "build.rs", "src/main.rs"):
        rel = f"native_watcher/{source}"
        if not (PROJECT_ROOT / rel).is_file():
            _fail(f"缺少助手构建输入：{rel}")
    missing = []
    for rel in resources:
        if (PROJECT_ROOT / rel).is_file():
            _ok(rel)
        else:
            missing.append(rel)
    if missing:
        for rel in missing:
            hint = ""
            if rel.startswith("mag_overlay/"):
                hint = "（先跑 mag_overlay\\build.bat 重新编译）"
            _fail(f"声明了但磁盘上不存在：{rel}{hint}")
    else:
        _ok(f"{len(resources)} 个声明资源全部存在")

    missing_inst = [rel for rel in INSTALLER_INPUTS if not (PROJECT_ROOT / rel).is_file()]
    if missing_inst:
        for rel in missing_inst:
            _fail(f"缺少安装程序构建输入：{rel}")
    else:
        _ok(f"安装程序输入全部存在（{len(INSTALLER_INPUTS)} 项）")

    if "native_dcomp/dcomp_filter.dll" in resources:
        from tools.release.build_native import verify_dcomp_dll  # noqa: PLC0415

        dcomp_errors = verify_dcomp_dll(
            PROJECT_ROOT / "native_dcomp" / "dcomp_filter.dll",
            check_freshness=True,
        )
        if dcomp_errors:
            for err in dcomp_errors:
                _fail(f"dcomp_filter.dll 校验失败：{err}")
        else:
            _ok("dcomp_filter.dll 导出符号齐全、无 d3dcompiler_47.dll 依赖且与源码同步")


def check_version_consistency() -> str:
    print("\n[2/4] 版本一致性")
    version = app_version()
    _ok(f"core/updater.py APP_VERSION = {version}")

    fv_text = (PROJECT_ROOT / "file_version_info.txt").read_text(encoding="utf-8")
    major, minor, patch = (int(x) for x in version.split("."))
    wanted = {
        f"filevers=({major}, {minor}, {patch}, 0)": False,
        f"prodvers=({major}, {minor}, {patch}, 0)": False,
        f"StringStruct('FileVersion', '{version}.0')": False,
        f"StringStruct('ProductVersion', '{version}.0')": False,
    }
    for needle in wanted:
        if needle in fv_text:
            wanted[needle] = True
        else:
            _fail(f"file_version_info.txt 缺少 {needle!r}")
    if all(wanted.values()):
        _ok(f"file_version_info.txt 四处版本值 = {version}.0")

    notes = (PROJECT_ROOT / "release_notes.md").read_text(encoding="utf-8")
    if notes.startswith(f"## v{version}\n"):
        _ok(f"release_notes.md 顶部为 ## v{version}")
    else:
        _fail(f"release_notes.md 顶部不是 '## v{version}'（发布说明还没写？）")
    return version


def _exe_versions(exe: Path) -> tuple[str, str]:
    """读 Windows 资源里的 FileVersion / ProductVersion。"""
    import win32api  # noqa: PLC0415 - pywin32 是运行时依赖，缺失时给出明确提示

    info = win32api.GetFileVersionInfo(str(exe), "\\")
    ms, ls = info["FileVersionMS"], info["FileVersionLS"]
    file_version = f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    ms, ls = info["ProductVersionMS"], info["ProductVersionLS"]
    product_version = f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    return file_version, product_version


def check_exe_versions(version: str) -> None:
    print("\n[3/4] EXE 版本资源")
    want = f"{version}.0"
    for exe in (ONEDIR_DIR / "Colorink.exe", ONEFILE_EXE, INSTALLER_EXE,
                ONEDIR_DIR / "_internal/watcher/ColorinkWatcher.exe"):
        if not exe.is_file():
            _fail(f"缺少 {exe.relative_to(PROJECT_ROOT)}（还没构建？）")
            continue
        try:
            file_version, product_version = _exe_versions(exe)
        except ImportError:
            _fail("读 EXE 版本需要 pywin32（pip install pywin32）")
            return
        label = str(exe.relative_to(PROJECT_ROOT))
        if file_version == want and product_version == want:
            _ok(f"{label} — FileVersion=ProductVersion={want}")
        else:
            _fail(
                f"{label} — FileVersion={file_version} ProductVersion={product_version}，"
                f"应为 {want}"
            )


def _check_watcher(label, read_resource):
    try:
        source = (PROJECT_ROOT / WATCHER_EXE).read_bytes()
        watcher = read_resource("watcher/ColorinkWatcher.exe")
        checksum = read_resource("watcher/ColorinkWatcher.sha256")
    except (OSError, KeyError) as exc:
        _fail(f"{label} 助手或校验文件缺失：{exc}")
        return
    if not source or source != watcher:
        _fail(f"{label} 助手与本次编译结果不一致")
    elif checksum.strip() != hashlib.sha256(watcher).hexdigest().encode("ascii"):
        _fail(f"{label} 助手 SHA-256 校验失败")
    else:
        _ok(f"{label} ColorinkWatcher.exe 与本次编译结果及 SHA-256 一致")


def check_onedir(resources: list[str]) -> None:
    print("\n[4/4] 产物资源")
    if not ONEDIR_DIR.is_dir():
        _fail(f"缺少 {ONEDIR_DIR.relative_to(PROJECT_ROOT)}（还没构建？）")
        return
    for extra in ("Colorink.exe", "LICENSE"):
        if (ONEDIR_DIR / extra).is_file():
            _ok(f"dist/Onedir/Colorink/{extra}")
        else:
            _fail(f"dist/Onedir/Colorink/{extra} 缺失")

    internal = ONEDIR_DIR / "_internal"
    _check_watcher("onedir", lambda rel: (internal / rel).read_bytes())
    missing = [rel for rel in resources if not (internal / rel).is_file()]
    if missing:
        for rel in missing:
            _fail(f"onedir 产物缺少 _internal/{rel}")
    else:
        _ok(f"onedir _internal 含全部 {len(resources)} 个声明资源")
    for dll in REQUIRED_IMAGEFORMAT_PLUGINS:
        rel = f"PyQt6/Qt6/plugins/imageformats/{dll}"
        if not (internal / rel).is_file():
            _fail(f"onedir 产物缺少必需 Qt 图片插件：_internal/{rel}")
    for rel in _required_sponsor_avatars():
        if not (internal / rel).is_file():
            _fail(f"onedir 产物缺少 sponsors.json 引用的头像：_internal/{rel}")
    total = sum(p.stat().st_size for p in ONEDIR_DIR.rglob("*") if p.is_file())
    print(f"         onedir 体积 {total / (1024 * 1024):.1f} MB")


def check_onefile(resources: list[str]) -> None:
    if not ONEFILE_EXE.is_file():
        _fail(f"缺少 {ONEFILE_EXE.relative_to(PROJECT_ROOT)}（还没构建？）")
        return
    from PyInstaller.archive.readers import CArchiveReader  # noqa: PLC0415

    reader = CArchiveReader(str(ONEFILE_EXE))
    embedded = {name.replace("\\", "/"): name for name in reader.toc}
    _check_watcher("onefile", lambda rel: reader.extract(embedded[rel]))
    missing = [rel for rel in resources if rel not in embedded]
    if missing:
        for rel in missing:
            _fail(f"onefile 内嵌归档缺少 {rel}")
    else:
        _ok(f"onefile 内嵌归档含全部 {len(resources)} 个声明资源")
    for dll in REQUIRED_IMAGEFORMAT_PLUGINS:
        rel = f"PyQt6/Qt6/plugins/imageformats/{dll}"
        if rel not in embedded:
            _fail(f"onefile 内嵌归档缺少必需 Qt 图片插件：{rel}")
    for rel in _required_sponsor_avatars():
        if rel not in embedded:
            _fail(f"onefile 内嵌归档缺少 sponsors.json 引用的头像：{rel}")
    print(f"         onefile 体积 {ONEFILE_EXE.stat().st_size / (1024 * 1024):.1f} MB")


def check_installer() -> None:
    if not INSTALLER_EXE.is_file():
        _fail(f"缺少 {INSTALLER_EXE.relative_to(PROJECT_ROOT)}（还没编译 Inno Setup？）")
        return
    setup_size = INSTALLER_EXE.stat().st_size
    _ok(f"dist/Installer/Colorink-Setup.exe（{setup_size / (1024 * 1024):.1f} MB）")
    if ONEFILE_EXE.is_file():
        onefile_size = ONEFILE_EXE.stat().st_size
        if setup_size < onefile_size:
            _ok(
                "兼容旧版单文件更新：Colorink-Setup.exe "
                f"({setup_size / (1024 * 1024):.1f} MB) < "
                f"Colorink.exe ({onefile_size / (1024 * 1024):.1f} MB)"
            )
        else:
            _fail(
                "Colorink-Setup.exe 体积不小于 Colorink.exe —— "
                "<= v1.8.26 的旧版单文件客户端按最大 EXE 挑包时会误选安装程序！"
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="Colorink 构建产物一致性校验")
    parser.add_argument(
        "--inputs-only",
        action="store_true",
        help="只校验构建输入与版本号（构建前门禁），不要求 dist 存在",
    )
    args = parser.parse_args()

    resources = declared_resources()
    check_inputs(resources)
    version = check_version_consistency()

    if args.inputs_only:
        print("\n[跳过] 产物校验（--inputs-only）")
    else:
        check_exe_versions(version)
        check_onedir(resources)
        check_onefile(resources)
        check_installer()

    print("\n" + "=" * 60)
    if _failures:
        print(f"  校验失败：{len(_failures)} 项")
        for item in _failures:
            print(f"    - {item}")
        return 1
    print("  校验通过：构建输入、版本号、产物资源全部一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
