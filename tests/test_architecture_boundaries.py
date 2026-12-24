"""Architecture boundary checks keeping core/ cleanly separated from ui/."""

from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
CORE_DIR = ROOT / "core"

PURE_CORE_COLOR_MODULES = (
    "core/color_conversions.py",
    "core/color_model.py",
    "core/shading_ramp.py",
    "core/pigment_mix.py",
    "core/palette_extractor.py",
    "core/contrast_metrics.py",
)

# Transitional lazy compat wrapper only (zero module-level ui imports allowed).
_ALLOWED_LAZY_UI_IMPORTS: dict[tuple[str, int], str] = {}
_ALLOWED_LAZY_UI_FILES = {
    ("core/csp_companion_sync.py", "ui.companion_dialog"),
}


def _collect_imports(path: pathlib.Path) -> list[tuple[int, str, bool]]:
    """Return list of (lineno, module_name, is_top_level)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    top_level_ids: set[int] = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            top_level_ids.add(id(node))
        elif isinstance(node, ast.If):
            for child in node.body + node.orelse:
                if isinstance(child, (ast.Import, ast.ImportFrom)):
                    top_level_ids.add(id(child))

    found: list[tuple[int, str, bool]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name, id(node) in top_level_ids))
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.lineno, node.module, id(node) in top_level_ids))
    return found


def test_core_has_no_qtwidgets_imports():
    violations: list[str] = []
    for path in sorted(CORE_DIR.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for lineno, mod, _top in _collect_imports(path):
            if mod == "PyQt6.QtWidgets" or mod.startswith("PyQt6.QtWidgets."):
                violations.append(f"{rel}:{lineno}: {mod}")
    assert not violations, f"PyQt6.QtWidgets imports found in core/: {violations}"


def test_core_has_no_disallowed_ui_imports():
    violations: list[str] = []
    for path in sorted(CORE_DIR.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for lineno, mod, is_top in _collect_imports(path):
            if mod == "ui" or mod.startswith("ui."):
                if not is_top and (rel, mod) in _ALLOWED_LAZY_UI_FILES:
                    continue
                violations.append(f"{rel}:{lineno}: {mod} (top_level={is_top})")
    assert not violations, f"Disallowed ui imports found in core/: {violations}"


def test_pure_core_color_modules_have_no_qt_or_ui_imports():
    violations: list[str] = []
    for rel in PURE_CORE_COLOR_MODULES:
        path = ROOT / rel
        assert path.is_file(), f"Missing {rel}"
        for lineno, mod, _top in _collect_imports(path):
            if mod in ("ui", "PyQt6") or mod.startswith(("ui.", "PyQt6.")):
                violations.append(f"{rel}:{lineno}: {mod}")
    assert not violations, f"Pure core color modules import ui/PyQt6: {violations}"


def test_ui_color_shims_reexport_core_identities():
    import core.color_conversions as core_cc
    import core.color_model as core_cm
    import ui.color_conversions as ui_cc
    import ui.color_model as ui_cm

    assert ui_cc.rgb_to_oklab is core_cc.rgb_to_oklab
    assert ui_cc.oklch_to_rgb is core_cc.oklch_to_rgb
    assert ui_cc.map_oklch_to_gamut is core_cc.map_oklch_to_gamut
    assert ui_cm.Color is core_cm.Color
    assert ui_cm.ColorState is core_cm.ColorState
    assert ui_cm.SPACES is core_cm.SPACES
