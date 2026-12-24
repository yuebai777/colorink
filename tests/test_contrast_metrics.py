"""Tests for core.contrast_metrics and ColorValueReadout contrast mode."""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from core.contrast_metrics import (
    apca_contrast,
    evaluate_contrast,
    wcag_contrast_ratio,
    wcag_grade,
)
from ui.color_model import Color
from ui.widgets.color_value_readout import ColorValueReadout, format_readout_spec

_APP: QApplication | None = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _APP = QApplication.instance() or QApplication([])
    return _APP


def test_core_contrast_metrics_has_no_ui_or_qt_imports():
    tree = ast.parse(Path("core/contrast_metrics.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("ui", "PyQt6"))
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("ui", "PyQt6"))


def test_wcag_ratios_grades_and_symmetry():
    bw = wcag_contrast_ratio((0, 0, 0), (255, 255, 255))
    wb = wcag_contrast_ratio((255, 255, 255), (0, 0, 0))
    assert abs(bw - 21.0) < 1e-6
    assert abs(wb - 21.0) < 1e-6
    assert wcag_grade(bw) == "AAA"

    ww = wcag_contrast_ratio((255, 255, 255), (255, 255, 255))
    assert abs(ww - 1.0) < 1e-6
    assert wcag_grade(ww) == "Fail"

    assert wcag_grade(7.0) == "AAA"
    assert wcag_grade(4.5) == "AA"
    assert wcag_grade(3.0) == "AA-L"
    assert wcag_grade(2.99) == "Fail"


def test_apca_polarity_extremes_and_zero_sign():
    lc_bw = apca_contrast((0, 0, 0), (255, 255, 255))
    lc_wb = apca_contrast((255, 255, 255), (0, 0, 0))
    assert lc_bw > 104.0
    assert lc_wb < -106.0

    same = apca_contrast((128, 128, 128), (128, 128, 128))
    assert same == 0.0
    assert str(same) == "0.0"

    report = evaluate_contrast((0, 0, 0), (255, 255, 255))
    assert report.wcag_grade == "AAA"
    assert report.apca_lc > 104.0


def test_readout_contrast_mode_and_compare_bg(qapp):
    fg = Color.from_rgb(0, 0, 0)
    white = Color.from_rgb(255, 255, 255)
    spec = format_readout_spec(fg, "contrast", bg_color=white)
    assert spec.mode == "contrast"
    assert [b.label for b in spec.badges] == ["W", "G", "L"]
    assert spec.badges[0].value == "21.0:1"
    assert spec.badges[1].value == "AAA"
    assert spec.badges[2].value == "+106"
    assert "WCAG 21.00:1 (AAA)" in spec.copy_text

    # Identical foreground/background never emits "-0"
    same_spec = format_readout_spec(white, "contrast", bg_color=white)
    assert "-0" not in same_spec.copy_text
    assert same_spec.badges[2].value == "0"

    ro = ColorValueReadout()
    ro.set_mode("contrast")
    ro.set_color(fg)
    ro.set_compare_bg(white)
    assert ro.spec.badges[1].value == "AAA"
    ro.set_compare_bg((0, 0, 0))
    assert ro.spec.badges[1].value == "Fail"
    assert ro.spec.badges[0].value == "1.0:1"
    assert ro.fit_width(1000) is not None
    ro.deleteLater()
    qapp.processEvents()
