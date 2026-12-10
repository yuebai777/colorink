#!/usr/bin/env python3
"""Generate crisp 200% DPI light & dark wizard artwork for Inno Setup 6.7+.

Outputs under ``installer/``:
  - wizard_sidebar_light.png  (328 x 628, 2x of 164 x 314)
  - wizard_sidebar_dark.png   (328 x 628, 2x of 164 x 314)
  - wizard_small_light.png    (110 x 116, 2x of 55 x 58)
  - wizard_small_dark.png     (110 x 116, 2x of 55 x 58)
"""

from __future__ import annotations

import math
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QConicalGradient,
    QFont,
    QGuiApplication,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QRadialGradient,
)

ROOT = Path(__file__).resolve().parents[1]
INSTALLER_DIR = ROOT / "installer"
ICON_PATH = ROOT / "icons" / "icon.ico"


def _load_best_icon(size: int) -> QImage:
    # Load the largest frame from icon.ico via Pillow so Qt's display DPR
    # never shifts or shrinks the icon off-center.
    from PIL import Image  # noqa: PLC0415

    with Image.open(ICON_PATH) as pil_img:
        rgba = pil_img.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        data = rgba.tobytes("raw", "RGBA")
    img = QImage(data, size, size, size * 4, QImage.Format.Format_RGBA8888).copy()
    img.setDevicePixelRatio(1.0)
    return img


def _render_sidebar(out_path: Path, *, dark: bool) -> None:
    w, h = 328, 628
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    # 1. Clean studio vertical backdrop
    bg = QLinearGradient(0, 0, 0, h)
    if dark:
        bg.setColorAt(0.0, QColor("#1f2128"))
        bg.setColorAt(0.55, QColor("#191b20"))
        bg.setColorAt(1.0, QColor("#14161b"))
    else:
        bg.setColorAt(0.0, QColor("#f7f8fb"))
        bg.setColorAt(0.55, QColor("#f0f2f7"))
        bg.setColorAt(1.0, QColor("#e8ecf3"))
    p.fillRect(0, 0, w, h, bg)

    # 2. Restrained ambient color-wheel halo behind the emblem
    cx, cy = w / 2.0, 224.0
    halo = QRadialGradient(cx, cy, 138.0)
    if dark:
        halo.setColorAt(0.0, QColor(98, 152, 255, 42))
        halo.setColorAt(0.55, QColor(186, 114, 245, 20))
        halo.setColorAt(1.0, QColor(0, 0, 0, 0))
    else:
        halo.setColorAt(0.0, QColor(86, 142, 248, 36))
        halo.setColorAt(0.55, QColor(210, 128, 245, 18))
        halo.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(0, 0, w, h, halo)

    # 3. Clean elevated disc backing behind the Colorink emblem
    disc_r = 74.0
    p.setPen(QPen(QColor(255, 255, 255, 24) if dark else QColor(15, 23, 42, 18), 1.5))
    p.setBrush(QColor(32, 35, 44, 235) if dark else QColor(255, 255, 255, 245))
    p.drawEllipse(QRectF(cx - disc_r, cy - disc_r, disc_r * 2, disc_r * 2))

    # 4. Crisp centered app icon (native 256px frame downsampled to 116px)
    icon_size = 116
    icon_img = _load_best_icon(icon_size)
    p.drawImage(
        QRectF(cx - icon_size / 2.0, cy - icon_size / 2.0, icon_size, icon_size),
        icon_img,
    )

    # 5. Clean wordmark & subtle tagline
    title_font = QFont("Segoe UI", 22, QFont.Weight.DemiBold)
    title_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.5)
    p.setFont(title_font)
    p.setPen(QColor("#f2f4f8") if dark else QColor("#1b1f27"))
    p.drawText(QRectF(0, 326, w, 46), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, "Colorink")

    sub_font = QFont("Segoe UI", 10, QFont.Weight.Normal)
    p.setFont(sub_font)
    p.setPen(QColor("#9aa2b2") if dark else QColor("#5d6678"))
    p.drawText(
        QRectF(20, 372, w - 40, 28),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "Desktop Color Companion",
    )

    # 6. Minimal color-swatch pill strip near the bottom
    swatches = ("#ef5b6c", "#f3a252", "#4ec59c", "#5897f5", "#9d7cf4")
    dot_d = 10.0
    gap = 10.0
    strip_w = len(swatches) * dot_d + (len(swatches) - 1) * gap
    sx = (w - strip_w) / 2.0
    sy = h - 54.0
    p.setPen(Qt.PenStyle.NoPen)
    for i, hex_col in enumerate(swatches):
        c = QColor(hex_col)
        c.setAlpha(210 if dark else 220)
        p.setBrush(c)
        p.drawEllipse(QRectF(sx + i * (dot_d + gap), sy, dot_d, dot_d))

    # 7. Crisp right-edge separator
    p.setPen(QPen(QColor("#2c2f3a") if dark else QColor("#dde2ec"), 1.0))
    p.drawLine(w - 1, 0, w - 1, h)

    p.end()
    img.save(str(out_path), "PNG")


def _render_small(out_path: Path, *, dark: bool) -> None:
    w, h = 110, 116
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    # Subtle circular badge + crisp icon (transparent outside for Windows 11 headers)
    cx, cy = w / 2.0, h / 2.0
    r = 46.0
    p.setPen(QPen(QColor(255, 255, 255, 26) if dark else QColor(0, 0, 0, 20), 1.5))
    p.setBrush(QColor(34, 37, 46, 210) if dark else QColor(255, 255, 255, 230))
    p.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

    icon_size = 78
    icon_img = _load_best_icon(icon_size)
    p.drawImage(
        QRectF(cx - icon_size / 2.0, cy - icon_size / 2.0, icon_size, icon_size),
        icon_img,
    )
    p.end()
    img.save(str(out_path), "PNG")


def main() -> int:
    _app = QGuiApplication([])
    INSTALLER_DIR.mkdir(parents=True, exist_ok=True)
    _render_sidebar(INSTALLER_DIR / "wizard_sidebar_light.png", dark=False)
    _render_sidebar(INSTALLER_DIR / "wizard_sidebar_dark.png", dark=True)
    _render_small(INSTALLER_DIR / "wizard_small_light.png", dark=False)
    _render_small(INSTALLER_DIR / "wizard_small_dark.png", dark=True)
    for name in (
        "wizard_sidebar_light.png",
        "wizard_sidebar_dark.png",
        "wizard_small_light.png",
        "wizard_small_dark.png",
    ):
        path = INSTALLER_DIR / name
        print(f"  [OK] {path.relative_to(ROOT)} ({path.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
