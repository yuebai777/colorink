import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from core.config import HOTKEY_CFG_NAME, load_hotkey_config
from core.csp_companion_sync import _DEBUG
from core.updater import APP_VERSION, _normalize_version

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_application_version_matches_release_notes():
    """APP_VERSION is the single source of truth: the newest release-note
    heading must carry the same version, so a bump only edits updater.py +
    release_notes.md instead of a hardcoded copy inside this test too."""
    content = (PROJECT_ROOT / "release_notes.md").read_text(encoding="utf-8")
    assert content.startswith(f"## v{APP_VERSION}\n")
    # v-prefix stripping must be a no-op against the bare version.
    assert _normalize_version(APP_VERSION) == _normalize_version(f"v{APP_VERSION}")


def test_windows_file_version_matches_application_version():
    content = (PROJECT_ROOT / "file_version_info.txt").read_text(encoding="utf-8")
    major, minor, patch = (int(x) for x in APP_VERSION.split("."))

    assert f"filevers=({major}, {minor}, {patch}, 0)" in content
    assert f"prodvers=({major}, {minor}, {patch}, 0)" in content
    assert f"StringStruct('FileVersion', '{APP_VERSION}.0')" in content
    assert f"StringStruct('ProductVersion', '{APP_VERSION}.0')" in content


def test_release_notes_start_with_current_release():
    content = (PROJECT_ROOT / "release_notes.md").read_text(encoding="utf-8")
    assert content.startswith(f"## v{APP_VERSION}\n")


def test_first_run_defaults_are_compact_and_discoverable():
    with patch("core.config.get_user_data_dir", return_value=str(PROJECT_ROOT / "missing-config")):
        config = load_hotkey_config()

    assert config["pickKey"] == "Ctrl+Shift+1"
    assert config["followMouseKey"] == "Ctrl+Shift+2"
    assert config["hideWindowKey"] == "Ctrl+Shift+3"
    assert config["toggleTitleBarKey"] == "Ctrl+Shift+4"
    assert config["grayscaleFilterKey"] == "Ctrl+Shift+5"
    assert config["regionGrayscaleKey"] == "Ctrl+Shift+6"
    assert config["toggleLabGlobalKey"] == "Ctrl+Shift+7"
    assert config["toggleLabKey"] == "Space"
    assert config["showLabToggleButton"] is True
    assert config["showLabShapeButton"] is True
    assert config["showLabHarmonyButton"] is True
    assert config["showTitleBar"] is True
    assert config["colorSpaceModule"] == "hsv"
    assert config["showModuleSwitchButton"] is True
    assert config["showSlidersHSV"] is True
    assert config["showSlidersVHSV"] is False
    assert config["showSlidersRGB"] is False
    assert config["showSlidersLAB"] is False
    assert config["historyColumns"] == 8
    assert config["historyRows"] == 2
    assert config["syncSoftware"] == "auto"
    assert config["openAtLogin"] is False
    assert config["hideHueRing"] is False
    assert config["ringlessControlsSide"] == "right"
    assert config["orderSlidersHistory"] == 8
    assert config["onlyShowInCsp"] is True
    assert config["noFocusMode"] is True
    assert config["slidersTabs"] is False
    assert "injectionKey" not in config
    assert "colorPickingEnabled" not in config
    assert "cspAutoClick" not in config


def test_legacy_dead_keys_are_stripped_on_load(tmp_path):
    path = tmp_path / HOTKEY_CFG_NAME
    path.write_text(
        json.dumps({
            "pickKey": "F2",
            "injectionKey": "F12",
            "colorPickingEnabled": True,
            "cspAutoClick": True,
            "cspClickDelayMs": 30,
        }),
        encoding="utf-8",
    )

    with patch("core.config.get_user_data_dir", return_value=str(tmp_path)):
        config = load_hotkey_config()

    assert config["pickKey"] == "F2"
    assert "injectionKey" not in config
    assert "colorPickingEnabled" not in config
    assert "cspAutoClick" not in config
    assert "cspClickDelayMs" not in config


def test_slider_orders_are_normalized_on_load(tmp_path):
    path = tmp_path / HOTKEY_CFG_NAME
    path.write_text(
        json.dumps({
            "orderSlidersRGB": 1,
            "orderSlidersHSV": 2,
            "orderSlidersVHSV": 3,
            "orderSlidersHSL": 4,
            "orderSlidersLAB": 5,
            "orderSlidersOKLab": 6,
            "orderSlidersOKLCh": 7,
            "orderSlidersHistory": 1,
        }),
        encoding="utf-8",
    )

    with patch("core.config.get_user_data_dir", return_value=str(tmp_path)):
        config = load_hotkey_config()

    order_keys = [
        "orderSlidersRGB",
        "orderSlidersHSV",
        "orderSlidersVHSV",
        "orderSlidersHSL",
        "orderSlidersLAB",
        "orderSlidersOKLab",
        "orderSlidersOKLCh",
        "orderSlidersHistory",
    ]
    assert sorted(config[k] for k in order_keys) == [1, 2, 3, 4, 5, 6, 7, 8]


def test_existing_config_values_survive_missing_key_merge(tmp_path):
    path = tmp_path / HOTKEY_CFG_NAME
    path.write_text(
        json.dumps({"pickKey": "F2", "colorSpaceModule": "lch"}),
        encoding="utf-8",
    )

    with patch("core.config.get_user_data_dir", return_value=str(tmp_path)):
        config = load_hotkey_config()

    assert config["pickKey"] == "F2"
    assert config["colorSpaceModule"] == "lch"
    assert config["showModuleSwitchButton"] is True
    assert config["showLabToggleButton"] is True
    assert config["showLabShapeButton"] is True
    assert config["showLabHarmonyButton"] is True
    assert config["toggleTitleBarKey"] == "Ctrl+Shift+4"
    assert config["showTitleBar"] is True
    assert config["toggleLabGlobalKey"] == "Ctrl+Shift+7"
    assert config["hideHueRing"] is False
    assert config["ringlessControlsSide"] == "right"


def test_file_version_has_four_components():
    content = (PROJECT_ROOT / "file_version_info.txt").read_text(encoding="utf-8")
    match = re.search(r"StringStruct\('FileVersion', '([0-9.]+)'\)", content)
    assert match is not None
    assert match.group(1) == f"{APP_VERSION}.0"


def test_companion_debug_logging_is_disabled_for_release_builds():
    assert _DEBUG is False


SPEC_FILES = ["Colorink.spec", "Colorink Onefile.spec"]
SOURCE_DIRS = ["ui", "core"]
ICON_REF_RE = re.compile(r"icons/([A-Za-z0-9_.\-]+\.(?:png|ico))")
BINARY_RESOURCE_RE = re.compile(r'"([A-Za-z0-9_.\-]+\.(?:exe|dll))"')
# Directories where bundled binary resources live (source of truth for
# "does a referenced file name exist on disk" — avoids walking venv/).
_BINARY_SEARCH_DIRS = [
    PROJECT_ROOT,
    PROJECT_ROOT / "core",
    PROJECT_ROOT / "mag_overlay" / "build",
    PROJECT_ROOT / "native_dcomp",
]


def _spec_declared_icons() -> set[str]:
    declared: set[str] = set()
    for spec_name in SPEC_FILES:
        content = (PROJECT_ROOT / spec_name).read_text(encoding="utf-8")
        for match in re.finditer(r"_add_if_exists\('icons/([^']+)'", content):
            declared.add(match.group(1))
    return declared


def _source_referenced_icons() -> set[str]:
    referenced: set[str] = set()
    for directory in SOURCE_DIRS:
        for py in (PROJECT_ROOT / directory).glob("*.py"):
            content = py.read_text(encoding="utf-8")
            for match in ICON_REF_RE.finditer(content):
                referenced.add(match.group(1))
    return referenced


def test_declared_icons_cover_source_references():
    """Every icon referenced from source must be declared in the spec datas.

    PyInstaller only bundles files listed in the spec; a QSS image: url()
    pointing at an undeclared icon silently renders nothing in the packaged
    EXE. This test prevents that regression.
    """
    declared = _spec_declared_icons()
    missing = sorted(_source_referenced_icons() - declared)
    assert not missing, (
        "Icons referenced in source but missing from spec datas "
        f"(_add_if_exists): {', '.join(missing)}"
    )


def test_spec_declares_all_icon_files():
    """Every icon file in icons/ must be declared in the spec datas.

    Catches the case where a new icon is added to icons/ but nobody adds the
    corresponding spec entry. (.icns is macOS-only and intentionally skipped.)
    """
    declared = _spec_declared_icons()
    existing = {
        f.name for f in (PROJECT_ROOT / "icons").iterdir()
        if f.suffix in (".png", ".ico")
    }
    undeclared = sorted(existing - declared)
    assert not undeclared, (
        "Icon files in icons/ missing from spec datas "
        f"(_add_if_exists): {', '.join(undeclared)}"
    )


def _spec_declared_resources() -> list[set[str]]:
    """Per-spec _add_if_exists declaration sets (in SPEC_FILES order)."""
    sets = []
    for spec_name in SPEC_FILES:
        content = (PROJECT_ROOT / spec_name).read_text(encoding="utf-8")
        sets.append(set(re.findall(r"_add_if_exists\('([^']+)'", content)))
    return sets


def test_specs_declare_identical_resource_sets():
    """Both specs must declare exactly the same resources.

    The icon contract tests take the union across specs, so a resource
    declared in only one spec would pass them while shipping a different
    payload per build flavour (Onedir vs Onefile).
    """
    sets = _spec_declared_resources()
    assert sets[0] == sets[1], (
        "Spec resource sets drifted between Colorink.spec and "
        f"Colorink Onefile.spec:\n"
        f"  only in {SPEC_FILES[0]}: {sorted(sets[0] - sets[1])}\n"
        f"  only in {SPEC_FILES[1]}: {sorted(sets[1] - sets[0])}"
    )


def test_spec_declared_binary_resources_exist_on_disk():
    """Every non-icon resource declared in the specs must exist.

    _add_if_exists silently skips missing files at build time — the packaged
    EXE then ships without the resource while the build log looks clean.
    """
    for spec_name, declared in zip(SPEC_FILES, _spec_declared_resources()):
        missing = []
        for rel in sorted(declared):
            if rel.endswith((".exe", ".dll")):
                if not (PROJECT_ROOT / rel).is_file():
                    missing.append(rel)
        assert not missing, (
            f"{spec_name} declares binary resources missing from disk: "
            f"{', '.join(missing)}"
        )


def test_spec_declared_binaries_cover_source_references():
    """Every bundled binary referenced from source must be declared in the
    specs.

    Only file names that actually exist on disk (in the known resource
    directories) count — process names like "Photoshop.exe" are not
    bundled resources.
    """
    referenced: set[str] = set()
    for directory in SOURCE_DIRS:
        for py in (PROJECT_ROOT / directory).glob("*.py"):
            content = py.read_text(encoding="utf-8")
            for match in BINARY_RESOURCE_RE.finditer(content):
                name = match.group(1)
                if any(
                    (d / name).is_file() for d in _BINARY_SEARCH_DIRS
                ):
                    referenced.add(name)
    declared = set()
    for content in (
        (PROJECT_ROOT / s).read_text(encoding="utf-8") for s in SPEC_FILES
    ):
        for match in re.finditer(r"_add_if_exists\('([^']+)'", content):
            if match.group(1).endswith((".exe", ".dll")):
                declared.add(Path(match.group(1)).name)
    missing = sorted(referenced - declared)
    assert not missing, (
        "Binary resources referenced in source but missing from spec datas "
        f"(_add_if_exists): {', '.join(missing)}"
    )


# ── hiddenimports 一致性 ───────────────────────────────────────────────────
# 资源集合已有测试保护，但 hiddenimports 没有：一个 spec 多写少写一个模块，
# 只有对应 flavour 的包会在运行期 ImportError，构建日志完全看不出来。


def _spec_hiddenimports(spec_name: str) -> list[str]:
    content = (PROJECT_ROOT / spec_name).read_text(encoding="utf-8")
    block = re.search(r"hiddenimports=\[(.*?)\n\s*\],", content, re.S)
    assert block is not None, f"{spec_name}: 找不到 hiddenimports 块"
    return re.findall(r"'([^']+)'", block.group(1))


def test_specs_declare_identical_hiddenimports():
    """两个 spec 的 hiddenimports 必须逐项一致（顺序可以不同）。"""
    lists = [_spec_hiddenimports(name) for name in SPEC_FILES]
    assert lists[0] == lists[1], (
        "hiddenimports drifted between specs:\n"
        f"  only in {SPEC_FILES[0]}: {sorted(set(lists[0]) - set(lists[1]))}\n"
        f"  only in {SPEC_FILES[1]}: {sorted(set(lists[1]) - set(lists[0]))}"
    )


# ── 版本号单一真源 ─────────────────────────────────────────────────────────
# APP_VERSION 是唯一真源；下面每一条都是历史上真实漂移过的地方
# （docs / package.json 曾长期停在 1.8.5）。清单与写入脚本共用同一份定义，
# 避免"脚本改的位置"和"测试检查的位置"各自漂移。修复命令：
#   python tools/release/bump_version.py <APP_VERSION>

from tools.release.version_sites import VERSION_SITES  # noqa: E402


@pytest.mark.parametrize(
    "rel_path,pattern,label,expected",
    VERSION_SITES,
    ids=[label for _, _, label, _ in VERSION_SITES],
)
def test_hardcoded_version_matches_app_version(rel_path, pattern, label, expected):
    content = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
    found = [m.group(2) for m in re.finditer(pattern, content, re.M)]
    assert found, f"{label}: {rel_path} 没找到版本号（模式 {pattern!r}）"
    assert len(found) == expected, (
        f"{label}: {rel_path} 期望 {expected} 处版本号，实际 {len(found)} 处 —— "
        "正则命中范围变了，检查 version_sites.py"
    )
    stale = sorted({value for value in found if value != APP_VERSION})
    assert not stale, (
        f"{label}: {rel_path} 版本号漂移：{stale}，应为 {APP_VERSION}。"
        f" 修复：python tools/release/bump_version.py {APP_VERSION}"
    )


@pytest.mark.parametrize(
    "rel_path,pattern,label,expected",
    VERSION_SITES,
    ids=[label for _, _, label, _ in VERSION_SITES],
)
def test_version_site_pattern_supports_the_write_path(rel_path, pattern, label, expected):
    """清单契约：每个正则必须有三个捕获组，bump_version 才能写回去。

    ``bump_version.py::apply()`` 用 ``group(1) + 新版本号 + group(3)`` 重建
    文本；少一个组就 IndexError。``--check`` 只读 ``group(2)``，所以组数不足
    时检查依旧全绿，只有真正发版时才炸（v1.8.11 踩过一次：新增的两条下载页
    模式只写了两个组）。这里既断言组数，也真的走一遍替换路径。
    """
    groups = re.compile(pattern, re.M).groups
    assert groups == 3, (
        f"{label}: 模式有 {groups} 个捕获组，必须恰好 3 个 —— "
        "bump_version.py 用 group(1) + group(3) 做替换，少一个组会在发版时崩"
    )
    content = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
    rewritten = re.sub(
        pattern,
        lambda m: f"{m.group(1)}{APP_VERSION}{m.group(3)}",
        content,
        flags=re.M,
    )
    # 版本号已经是当前值时，重写必须是恒等变换。
    assert rewritten == content


def test_inno_setup_installer_inputs_and_contract():
    """Inno Setup 6 安装脚本、语言包、向导图及关键指令必须齐备。"""
    required = (
        "installer/Colorink.iss",
        "installer/ChineseSimplified.isl",
        "installer/wizard_sidebar_light.png",
        "installer/wizard_sidebar_dark.png",
        "installer/wizard_small_light.png",
        "installer/wizard_small_dark.png",
    )
    missing = [rel for rel in required if not (PROJECT_ROOT / rel).is_file()]
    assert not missing, f"缺少安装包构建文件：{', '.join(missing)}"

    iss = (PROJECT_ROOT / "installer" / "Colorink.iss").read_text(encoding="utf-8-sig")
    for directive in (
        "PrivilegesRequired=lowest",
        "PrivilegesRequiredOverridesAllowed=dialog commandline",
        "WizardStyle=modern dynamic",
        "OutputBaseFilename=Colorink-Setup",
        "RESTARTCOLORINK",
        ".colorink-install.json",
    ):
        assert directive in iss, f"installer/Colorink.iss 缺少关键配置：{directive}"


def test_dcomp_filter_dll_exports_imports_and_freshness():
    """Bundled dcomp_filter.dll must export all ABI symbols, omit d3dcompiler_47.dll,
    and be freshly built against native_dcomp sources."""
    from tools.release.build_native import verify_dcomp_dll

    dll_path = PROJECT_ROOT / "native_dcomp" / "dcomp_filter.dll"
    errors = verify_dcomp_dll(dll_path, check_freshness=True)
    assert errors == [], "\n".join(errors)
