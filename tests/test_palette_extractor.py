"""Tests for core.palette_extractor and ui.palette_extractor_dialog."""

from __future__ import annotations

import ast
import os
import time
from pathlib import Path

import numpy as np
import pytest
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication

from core.palette_extractor import extract_palette_from_array
from ui.palette_extractor_dialog import PaletteExtractorDialog

_APP: QApplication | None = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _APP = QApplication.instance() or QApplication([])
    return _APP


def test_core_palette_extractor_has_no_ui_or_qt_imports():
    tree = ast.parse(Path("core/palette_extractor.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("ui", "PyQt6"))
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("ui", "PyQt6"))


def test_extracts_exact_three_and_six_color_blocks():
    img3 = np.zeros((90, 90, 3), dtype=np.uint8)
    img3[:, :45] = (220, 40, 40)
    img3[:, 45:72] = (30, 120, 230)
    img3[:, 72:] = (240, 220, 60)

    out3 = extract_palette_from_array(img3, count=3, sort_by="weight", seed=0)
    assert len(out3) == 3
    assert out3[0].rgb == (220, 40, 40)
    assert out3[1].rgb == (30, 120, 230)
    assert out3[2].rgb == (240, 220, 60)
    assert abs(sum(s.weight for s in out3) - 1.0) < 1e-6

    colors6 = [
        (200, 30, 30),
        (30, 180, 60),
        (40, 80, 220),
        (235, 200, 40),
        (170, 50, 190),
        (30, 30, 35),
    ]
    img6 = np.zeros((60, 120, 3), dtype=np.uint8)
    for idx, col in enumerate(colors6):
        img6[:, idx * 20 : (idx + 1) * 20] = col

    out6_a = extract_palette_from_array(img6, count=6, sort_by="weight", seed=42)
    out6_b = extract_palette_from_array(img6, count=6, sort_by="weight", seed=42)
    assert [s.rgb for s in out6_a] == [s.rgb for s in out6_b]
    assert set(colors6) == {s.rgb for s in out6_a}


def test_alpha_filtering_and_sort_modes():
    rgba = np.zeros((60, 60, 4), dtype=np.uint8)
    rgba[:, :30] = (0, 255, 0, 0)  # fully transparent — must be ignored
    rgba[:, 30:45] = (20, 20, 20, 255)  # dark
    rgba[:, 45:] = (240, 240, 240, 255)  # bright

    res = extract_palette_from_array(rgba, count=5, sort_by="lightness")
    rgbs = {s.rgb for s in res}
    assert (0, 255, 0) not in rgbs
    assert (20, 20, 20) in rgbs and (240, 240, 240) in rgbs
    assert res[0].oklch[0] <= res[-1].oklch[0]

    # Hue sort places chromatic swatches before achromatic
    mixed = np.zeros((60, 90, 3), dtype=np.uint8)
    mixed[:, :30] = (120, 120, 120)
    mixed[:, 30:60] = (230, 60, 60)
    mixed[:, 60:] = (60, 100, 230)
    by_hue = extract_palette_from_array(mixed, count=3, sort_by="hue")
    assert by_hue[-1].rgb == (120, 120, 120)


def test_large_image_downscale_performance():
    rng = np.random.default_rng(7)
    # 1200x900 synthetic gradient + quantized noise
    img = rng.integers(0, 256, size=(900, 1200, 3), dtype=np.uint8)
    t0 = time.perf_counter()
    res = extract_palette_from_array(img, count=8, max_side=160, seed=0)
    elapsed = time.perf_counter() - t0
    assert len(res) == 8
    assert elapsed < 0.5


def test_palette_extractor_dialog_load_and_signals(qapp):
    dlg = PaletteExtractorDialog()
    img = QImage(120, 60, QImage.Format.Format_RGBA8888)
    palette = [
        QColor(220, 40, 40),
        QColor(40, 180, 60),
        QColor(40, 80, 220),
        QColor(240, 210, 40),
        QColor(180, 60, 180),
        QColor(40, 200, 200),
    ]
    for idx, col in enumerate(palette):
        for x in range(idx * 20, (idx + 1) * 20):
            for y in range(60):
                img.setPixelColor(x, y, col)

    from PyQt6.QtTest import QSignalSpy
    ready = QSignalSpy(dlg.palette_ready)
    assert dlg.load_qimage(img, source_name="test_sheet") is True
    assert ready.wait(3000)
    assert len(dlg.swatches) == 6
    assert dlg.btn_create_group.isEnabled()
    assert dlg.btn_send_mixer.isEnabled()

    # Change sort mode and count
    dlg.combo_sort.setCurrentIndex(1)  # lightness
    assert ready.wait(3000)
    assert dlg.swatches[0].oklch[0] <= dlg.swatches[-1].oklch[0]
    dlg.spin_count.setValue(5)
    assert ready.wait(3000)
    assert len(dlg.swatches) <= 5

    picked = []
    created = []
    sent = []
    dlg.color_picked.connect(lambda r, g, b: picked.append((r, g, b)))
    dlg.create_group_requested.connect(lambda name, cols: created.append((name, cols)))
    dlg.send_to_mixer_requested.connect(sent.append)

    # Click first swatch button
    first_btn = dlg._swatch_layout.itemAt(0).widget()
    first_btn.click()
    assert picked == [dlg.swatches[0].rgb]

    dlg.btn_create_group.click()
    assert len(created) == 1 and created[0][0] == "test_sheet"
    dlg.btn_send_mixer.click()
    assert len(sent) == 1 and len(sent[0]) == len(dlg.swatches)

    dlg.close()
    dlg.deleteLater()
    qapp.processEvents()
