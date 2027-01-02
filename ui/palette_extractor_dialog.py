"""Dialog for extracting dominant color palettes from images or the clipboard."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from ui.dialog_job import DialogJob
from core.palette_extractor import (
    MAX_PALETTE_COUNT,
    MIN_PALETTE_COUNT,
    ExtractedSwatch,
    extract_palette_from_array,
)

_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif"})


def _qimage_to_rgba_array(image: QImage) -> np.ndarray:
    """Convert QImage to contiguous (H, W, 4) uint8 RGBA respecting row stride."""
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    w = rgba.width()
    h = rgba.height()
    bpl = rgba.bytesPerLine()
    ptr = rgba.constBits()
    ptr.setsize(h * bpl)
    buf = np.frombuffer(ptr, dtype=np.uint8).reshape((h, bpl))
    return buf[:, : w * 4].reshape((h, w, 4)).copy()  # own bytes after rgba is destroyed


class _SwatchButton(QPushButton):
    def __init__(self, swatch: ExtractedSwatch, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.swatch = swatch
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(44)
        r, g, b = swatch.rgb
        lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
        ink = "#111111" if lum > 145 else "#f8f8f8"
        pct = f"{swatch.weight * 100.0:.0f}%"
        self.setText(f"{swatch.hex_code}\n{pct}")
        self.setStyleSheet(
            f"QPushButton {{ background-color: rgb({r},{g},{b}); color: {ink};"
            " border: 1px solid rgba(0,0,0,64); border-radius: 3px; font-size: 11px; padding: 2px; }"
            "QPushButton:hover { border: 2px solid #5a94e2; }"
        )
        self.setToolTip(f"{swatch.hex_code} · rgb({r}, {g}, {b}) · {swatch.weight * 100.0:.1f}%")


class PaletteExtractorDialog(QDialog):
    """Extract 5..12 dominant colors via OKLab K-Means++ from image or clipboard."""

    palette_ready = pyqtSignal()
    color_picked = pyqtSignal(int, int, int)
    create_group_requested = pyqtSignal(str, list)
    send_to_mixer_requested = pyqtSignal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PaletteExtractorDialog")
        self.setWindowTitle(i18n.tr("从图片 / 剪贴板提取色板"))
        self.setAcceptDrops(True)
        self.resize(520, 400)

        self._source_name: str = ""
        self._image = QImage()
        self._extraction = DialogJob(self, "palette.extract")
        self.finished.connect(self._extraction.cancel)
        self._swatches: list[ExtractedSwatch] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        # Toolbar
        top_row = QHBoxLayout()
        self.btn_open = QPushButton(i18n.tr("打开图片…"))
        self.btn_open.clicked.connect(lambda _checked=False: self._browse_file())
        self.btn_paste = QPushButton(i18n.tr("粘贴剪贴板图片"))
        self.btn_paste.clicked.connect(lambda _checked=False: self.paste_from_clipboard())
        top_row.addWidget(self.btn_open)
        top_row.addWidget(self.btn_paste)
        top_row.addStretch(1)

        top_row.addWidget(QLabel(i18n.tr("色数")))
        self.spin_count = QSpinBox()
        self.spin_count.setRange(MIN_PALETTE_COUNT, MAX_PALETTE_COUNT)
        self.spin_count.setValue(8)
        self.spin_count.valueChanged.connect(lambda _v: self._reextract())
        top_row.addWidget(self.spin_count)

        top_row.addWidget(QLabel(i18n.tr("排序")))
        self.combo_sort = QComboBox()
        self.combo_sort.addItem(i18n.tr("按占比"), "weight")
        self.combo_sort.addItem(i18n.tr("按明度"), "lightness")
        self.combo_sort.addItem(i18n.tr("按色相"), "hue")
        self.combo_sort.currentIndexChanged.connect(lambda _i: self._reextract())
        top_row.addWidget(self.combo_sort)
        root.addLayout(top_row)

        # Preview area
        self.lbl_preview = QLabel(i18n.tr("拖入图片文件、点击打开图片，或按 Ctrl+V 粘贴剪贴板图片"))
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setMinimumHeight(180)
        self.lbl_preview.setStyleSheet(
            "QLabel { border: 1px dashed #888888; border-radius: 4px; color: #888888; }"
        )
        root.addWidget(self.lbl_preview, 1)

        # Extracted swatches row
        self._swatch_host = QWidget()
        self._swatch_layout = QHBoxLayout(self._swatch_host)
        self._swatch_layout.setContentsMargins(0, 0, 0, 0)
        self._swatch_layout.setSpacing(4)
        root.addWidget(self._swatch_host)

        self.lbl_status = QLabel("")
        root.addWidget(self.lbl_status)

        # Action row
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.btn_create_group = QPushButton(i18n.tr("创建为颜色组"))
        self.btn_create_group.setEnabled(False)
        self.btn_create_group.clicked.connect(lambda _checked=False: self._emit_create_group())
        self.btn_send_mixer = QPushButton(i18n.tr("填入中间色"))
        self.btn_send_mixer.setEnabled(False)
        self.btn_send_mixer.clicked.connect(lambda _checked=False: self._emit_send_mixer())
        self.btn_close = QPushButton(i18n.tr("关闭"))
        self.btn_close.clicked.connect(lambda _checked=False: self.close())
        bottom.addWidget(self.btn_create_group)
        bottom.addWidget(self.btn_send_mixer)
        bottom.addWidget(self.btn_close)
        root.addLayout(bottom)

        shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        shortcut.activated.connect(self.paste_from_clipboard)

    @property
    def swatches(self) -> list[ExtractedSwatch]:
        return list(self._swatches)

    def load_qimage(self, image: QImage, source_name: str = "") -> bool:
        """Accept an in-memory image. palette_ready signals completion."""
        if image.isNull() or image.width() <= 0 or image.height() <= 0:
            self.lbl_status.setText(i18n.tr("未读取到有效图片"))
            return False
        self._source_name = source_name or i18n.tr("提取色板")
        self._image = QImage(image)
        self.lbl_preview.clear()
        self._reextract()
        return True

    def load_file(self, path: str) -> bool:
        """Load an image file from disk and extract its palette."""
        img = QImage(path)
        if img.isNull():
            self.lbl_status.setText(i18n.tr("无法打开该图片文件"))
            return False
        return self.load_qimage(img, source_name=Path(path).stem)

    def paste_from_clipboard(self) -> bool:
        cb = QApplication.clipboard()
        if cb is None:
            return False
        img = cb.image()
        if not img.isNull():
            return self.load_qimage(img, source_name=i18n.tr("剪贴板色板"))
        md = cb.mimeData()
        if md is not None and md.hasUrls():
            for url in md.urls():
                if url.isLocalFile():
                    local = url.toLocalFile()
                    if Path(local).suffix.lower() in _IMAGE_EXTENSIONS:
                        return self.load_file(local)
        self.lbl_status.setText(i18n.tr("剪贴板中没有图片"))
        return False

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            i18n.tr("打开图片"),
            "",
            "Images (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.gif)",
        )
        if path:
            self.load_file(path)

    def _reextract(self) -> None:
        if self._image.isNull():
            return
        image = QImage(self._image)
        count = self.spin_count.value()
        sort_by = str(self.combo_sort.currentData() or "weight")
        self._swatches = []
        self._rebuild_swatch_buttons()
        self.btn_create_group.setEnabled(False)
        self.btn_send_mixer.setEnabled(False)
        self.lbl_status.setText(self._source_name + " …")

        def extract():
            preview = image.scaled(480, 220, Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
            swatches = extract_palette_from_array(
                _qimage_to_rgba_array(image), count=count, sort_by=sort_by, max_side=160, seed=0)
            return preview, swatches

        self._extraction.submit(extract, self._palette_ready)

    def _palette_ready(self, result):
        if result is None:
            self.lbl_status.setText(i18n.tr("未读取到有效图片"))
            self.palette_ready.emit()
            return
        preview, self._swatches = result
        self.lbl_preview.setPixmap(QPixmap.fromImage(preview))
        self._rebuild_swatch_buttons()
        enabled = bool(self._swatches)
        self.btn_create_group.setEnabled(enabled)
        self.btn_send_mixer.setEnabled(len(self._swatches) >= 2)
        self.lbl_status.setText(
            f"{self._source_name} · {len(self._swatches)}"
        )

        self.palette_ready.emit()

    def _rebuild_swatch_buttons(self) -> None:
        while self._swatch_layout.count():
            item = self._swatch_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        for sw in self._swatches:
            btn = _SwatchButton(sw, self._swatch_host)
            r, g, b = sw.rgb
            btn.clicked.connect(
                lambda _checked=False, rr=r, gg=g, bb=b: self.color_picked.emit(rr, gg, bb)
            )
            self._swatch_layout.addWidget(btn)

    def _emit_create_group(self) -> None:
        if not self._swatches:
            return
        colors = [sw.rgb for sw in self._swatches]
        self.create_group_requested.emit(self._source_name or i18n.tr("提取色板"), colors)

    def _emit_send_mixer(self) -> None:
        if len(self._swatches) < 2:
            return
        self.send_to_mixer_requested.emit([sw.rgb for sw in self._swatches])

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        md = event.mimeData()
        if md is not None and (md.hasImage() or md.hasUrls()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        md = event.mimeData()
        if md is None:
            return
        if md.hasUrls():
            for url in md.urls():
                if url.isLocalFile():
                    local = url.toLocalFile()
                    if Path(local).suffix.lower() in _IMAGE_EXTENSIONS:
                        self.load_file(local)
                        event.acceptProposedAction()
                        return
        if md.hasImage():
            img = md.imageData()
            if isinstance(img, QImage) and not img.isNull():
                self.load_qimage(img, source_name=i18n.tr("拖入色板"))
                event.acceptProposedAction()
                return
        event.ignore()
