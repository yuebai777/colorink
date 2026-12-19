"""Consistency checks for the Chinese -> English catalog in core/i18n.py."""

import ast
import pathlib
import re

from core import i18n

_BRACE_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?:![rsa])?(?::[^}]*)?\}")
_PRINTF_PLACEHOLDER_RE = re.compile(r"%(?:\([a-zA-Z_][a-zA-Z0-9_]*\))?[-+#0 ]*(?:\d+)?(?:\.\d+)?[sdif]")


def test_en_catalog_has_no_duplicate_keys():
    src = pathlib.Path(i18n.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    dict_node = None
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "_EN":
            dict_node = node.value
            break
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "_EN":
                    dict_node = node.value
                    break
    assert isinstance(dict_node, ast.Dict), "_EN dict literal not found"

    seen: set[str] = set()
    dups: list[str] = []
    for key_node in dict_node.keys:
        if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
            if key_node.value in seen:
                dups.append(key_node.value)
            seen.add(key_node.value)
    assert not dups, f"Duplicate _EN keys found: {dups}"


def test_en_catalog_values_are_non_empty_strings():
    bad = [k for k, v in i18n._EN.items() if not isinstance(v, str) or (k.strip() and not v.strip())]
    assert not bad, f"Empty or non-string _EN translations: {bad}"


def test_en_catalog_placeholders_match_source_keys():
    mismatches = []
    for zh, en in i18n._EN.items():
        zh_braces = sorted(_BRACE_PLACEHOLDER_RE.findall(zh))
        en_braces = sorted(_BRACE_PLACEHOLDER_RE.findall(en))
        zh_printf = _PRINTF_PLACEHOLDER_RE.findall(zh)
        en_printf = _PRINTF_PLACEHOLDER_RE.findall(en)
        if zh_braces != en_braces or zh_printf != en_printf:
            mismatches.append((zh, en, zh_braces, en_braces, zh_printf, en_printf))
    assert not mismatches, f"Placeholder mismatches in _EN: {mismatches}"


def test_en_catalog_has_no_unbalanced_braces():
    bad = []
    for zh, en in i18n._EN.items():
        for text in (zh, en):
            stripped = text.replace("{{", "").replace("}}", "")
            if stripped.count("{") != stripped.count("}"):
                bad.append((zh, en))
                break
    assert not bad, f"Unbalanced braces in _EN entries: {bad}"
