"""Single-group ColorGroupPanel widget — one real workspace module per color group.

Reuses the swatch cell, header label, 4-way-exit rename popup and software
style tokens from ``ui.color_groups`` while letting every group dock, float,
tab-stack, flip, and configure its own columns/rows/title independently.

Supports cross-module swatch drag-and-drop (even between the main window and
floating windows) via ``QMimeData("application/x-colorink-swatch")``.
"""

from __future__ import annotations

import json

from PyQt6.QtCore import QEvent, QMimeData, QPoint, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QDrag, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QMenu,
    QMessageBox,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from core.color_groups import (
    DEFAULT_COLS,
    MAX_COLOR_NAME_LEN,
    MAX_COLS,
    MAX_GROUP_NAME_LEN,
    MAX_ROWS,
    MIN_COLS,
    MIN_ROWS,
    ColorGroupsStore,
    is_empty_entry,
    sanitize_cols,
    sanitize_rows,
)
from core.swatch_formats import export_palettes_file
from ui.color_context_menu import format_css_values
from ui.color_groups import (
    _DEFAULT_ACCENT,
    _GroupHeaderLabel,
    _GroupSwatchCell,
    _is_light,
    _NamePopup,
    ensure_palette_extension,
    entry_to_color,
    safe_palette_filename,
)

_SWATCH_MIME = "application/x-colorink-swatch"
_SINGLE_DEFAULT_ROWS = 2


class _SingleGroupCanvas(QWidget):
    """Absolute-positioned swatch grid for one color group with drop support."""

    def __init__(self, panel: "ColorGroupPanel") -> None:
        super().__init__()
        self._panel = panel
        self.setObjectName("ColorGroupsCanvas")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoFillBackground(False)
        self.setAcceptDrops(True)
        self._cells: list[_GroupSwatchCell] = []
        self._swatch_size = 20
        self._left_pad = 0
        self._gap = 0
        self._pad = 0
        self._empty_rect: QRectF | None = None
        self._drag_origin: tuple[str, int] | None = None
        self._drop_target_idx: int = -1

    def _ensure_pool(self, needed: int) -> None:
        while len(self._cells) < needed:
            cell = _GroupSwatchCell(self)
            cell.clicked.connect(self._panel._on_swatch_clicked)
            cell.add_clicked.connect(lambda _gid: self._panel._on_add_clicked())
            cell.context_requested.connect(self._panel._on_swatch_context_menu)
            cell.drag_started.connect(self._on_cell_drag_started)
            self._cells.append(cell)

    def _on_cell_drag_started(self, group_id: str, index: int, _gpos: QPoint) -> None:
        group = self._panel.group_data()
        if group is None or not (0 <= index < len(group["colors"])):
            return
        entry = group["colors"][index]
        drag = QDrag(self)
        mime = QMimeData()
        payload = json.dumps({"gid": group_id, "idx": index}).encode("utf-8")
        mime.setData(_SWATCH_MIME, payload)
        drag.setMimeData(mime)

        # Tiny swatch drag thumbnail so moving across panels feels tactile.
        pix = QPixmap(18, 18)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        if is_empty_entry(entry):
            p.setPen(QPen(self._panel._border, 1, Qt.PenStyle.DotLine))
            p.drawRect(1, 1, 15, 15)
        else:
            rgb = entry.get("rgb", (120, 120, 120))
            p.fillRect(1, 1, 16, 16, QColor(int(rgb[0]), int(rgb[1]), int(rgb[2])))
            p.setPen(QPen(self._panel._accent, 1))
            p.drawRect(0, 0, 17, 17)
        p.end()
        drag.setPixmap(pix)
        drag.setHotSpot(QPoint(9, 9))
        self._drag_origin = (group_id, index)
        drag.exec(Qt.DropAction.MoveAction)
        self._drag_origin = None
        self._set_drop_target(-1)

    def _index_at_pos(self, pos: QPoint) -> int:
        for cell in self._cells:
            if cell.isVisible() and not cell._is_add and cell.geometry().contains(pos):
                return cell._index
        return -1

    def _set_drop_target(self, idx: int) -> None:
        if self._drop_target_idx == idx:
            return
        self._drop_target_idx = idx
        for cell in self._cells:
            cell.set_drag_target(not cell._is_add and cell._index == idx)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(_SWATCH_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasFormat(_SWATCH_MIME):
            self._set_drop_target(self._index_at_pos(event.position().toPoint()))
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:
        self._set_drop_target(-1)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self._set_drop_target(-1)
        if not event.mimeData().hasFormat(_SWATCH_MIME):
            return
        try:
            data = json.loads(bytes(event.mimeData().data(_SWATCH_MIME)).decode("utf-8"))
            src_gid = str(data["gid"])
            src_idx = int(data["idx"])
        except (ValueError, KeyError, TypeError):
            return
        dst_gid = self._panel.group_id
        dst_idx = self._index_at_pos(event.position().toPoint())
        if src_gid == dst_gid:
            if dst_idx >= 0 and dst_idx != src_idx:
                self._panel.store.move_color(dst_gid, src_idx, dst_idx)
        else:
            self._panel.store.move_color_to_group(
                src_gid,
                src_idx,
                dst_gid,
                allow_duplicates=self._panel.effective_allow_duplicates(),
            )
        event.acceptProposedAction()

    def swatch_layout_for_width(self, width: int, cols: int) -> tuple[int, list[int], list[int]]:
        """Compute zero-gap column positions/widths filling *width* edge-to-edge."""
        cols = max(MIN_COLS, min(MAX_COLS, cols))
        inner = max(cols * 8, width)
        base = inner // cols
        rem = inner - base * cols
        col_x: list[int] = []
        col_w: list[int] = []
        offset = 0
        for c in range(cols):
            w = base + (1 if c < rem else 0)
            col_x.append(offset)
            col_w.append(w)
            offset += w
        return max(10, base), col_x, col_w

    def swatch_size_for_width(self, width: int, cols: int) -> tuple[int, int, list[int]]:
        swatch, col_x, _ = self.swatch_layout_for_width(width, cols)
        return swatch, 0, col_x

    def relayout(
        self,
        *,
        viewport_width: int,
        cols: int,
        entries: list[dict],
        active_rgb: tuple[int, int, int] | None,
        flash_idx: int,
        border: QColor,
        text: QColor,
        accent: QColor,
        chrome_style: str,
        swatch_radius: int,
        inner_bevel: QColor | None,
    ) -> int:
        swatch, col_x, col_w = self.swatch_layout_for_width(viewport_width, cols)
        self._swatch_size = swatch
        self._left_pad = 0
        self._empty_rect = None
        total_slots = len(entries) + 1
        self._ensure_pool(total_slots)

        gid = self._panel.group_id
        for i, cell in enumerate(self._cells):
            if i >= total_slots:
                cell.hide()
                continue
            r = i // cols
            c = i % cols
            cell.setGeometry(col_x[c], r * swatch, col_w[c], swatch)
            if i < len(entries):
                entry = entries[i]
                if is_empty_entry(entry):
                    match = False
                else:
                    rgb = tuple(int(v) for v in entry.get("rgb", (0, 0, 0))[:3])
                    match = active_rgb is not None and rgb == active_rgb
                cell.configure_color(
                    gid,
                    i,
                    entry,
                    active_match=match,
                    flash=(i == flash_idx),
                    border=border,
                    text=text,
                    accent=accent,
                    radius=0,
                    chrome_style=chrome_style,
                    inner_bevel=inner_bevel,
                )
            else:
                cell.configure_add(
                    gid,
                    border=border,
                    text=text,
                    accent=accent,
                    radius=0,
                    tooltip=i18n.tr("将当前前景色添加到此颜色组"),
                )
            cell.show()

        rows_needed = max(1, (total_slots + cols - 1) // cols)
        canvas_h = rows_needed * swatch
        if not entries:
            x = col_w[0] + 8
            self._empty_rect = QRectF(x, 0, max(20, viewport_width - x - 6), max(swatch, 16))
        self.resize(max(1, viewport_width), canvas_h)
        self.update()
        return swatch

    def paintEvent(self, event) -> None:
        if self._empty_rect is None:
            return
        p = QPainter(self)
        hint = QColor(self._panel._text)
        hint.setAlpha(130)
        p.setPen(hint)
        font = QFont(self._panel.font())
        font.setPointSize(max(8, int(round(8.5 * self._panel._scale))))
        p.setFont(font)
        text = i18n.tr("点击 + 存入当前色")
        elided = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, int(self._empty_rect.width()))
        p.drawText(self._empty_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        p.end()


class ColorGroupPanel(QWidget):
    """Independent workspace module displaying exactly one named color group."""

    color_picked = pyqtSignal(dict)
    add_current_color_requested = pyqtSignal(str)
    replace_color_requested = pyqtSignal(str, int)
    extract_palette_requested = pyqtSignal()
    height_changed = pyqtSignal(int)

    def __init__(
        self,
        store: ColorGroupsStore,
        group_id: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAcceptDrops(True)
        self._store = store
        self._group_id = group_id
        self._default_cols = DEFAULT_COLS
        self._default_rows = _SINGLE_DEFAULT_ROWS
        self._default_allow_dup = False
        self._scale = 1.0
        self._bg = QColor("#2d2d2d")
        self._border = QColor("#555555")
        self._text = QColor("#eeeeee")
        self._accent = QColor(_DEFAULT_ACCENT)
        self._header_bg = QColor(255, 255, 255, 16)
        self._chrome_style = "default"
        self._group_frame = "none"
        self._group_frame_color = QColor("#555555")
        self._inner_bevel = QColor()
        self._radius = 0
        self._header_h = 19
        self._active_rgb: tuple[int, int, int] | None = None
        self._flash_idx = -1
        self._popup: _NamePopup | None = None

        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._clear_flash)

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(1, 1, 1, 1)
        self._lay.setSpacing(0)

        self._header = _GroupHeaderLabel(self)
        self._header.toggle_collapse.connect(lambda gid: self._store.toggle_collapsed(gid))
        self._header.rename_requested.connect(lambda _gid, pos: self.open_rename_popup(anchor=pos))
        self._header.menu_requested.connect(lambda _gid, pos: self._show_group_menu(pos))
        self._lay.addWidget(self._header)

        self._scroll = QScrollArea(self)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(False)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.viewport().setObjectName("ColorGroupsViewport")
        self._scroll.viewport().setAutoFillBackground(False)
        self._scroll.viewport().installEventFilter(self)
        self._grid = _SingleGroupCanvas(self)
        self._scroll.setWidget(self._grid)
        self._lay.addWidget(self._scroll, 1)

        self._store.subscribe(self._on_store_changed)
        _s, _cb = self._store, self._on_store_changed
        self.destroyed.connect(lambda _obj=None, s=_s, c=_cb: s.unsubscribe(c))
        self._relayout()

    @property
    def store(self) -> ColorGroupsStore:
        return self._store

    @property
    def group_id(self) -> str:
        return self._group_id

    def group_data(self) -> dict | None:
        return self._store.get_group(self._group_id)

    def effective_cols(self) -> int:
        grp = self.group_data()
        return sanitize_cols(grp["cols"]) if (grp and grp.get("cols") is not None) else self._default_cols

    def effective_rows(self) -> int:
        grp = self.group_data()
        return sanitize_rows(grp["rows"]) if (grp and grp.get("rows") is not None) else self._default_rows

    def effective_show_title(self) -> bool:
        grp = self.group_data()
        return bool(grp.get("showTitle", True)) if grp else True

    def effective_allow_duplicates(self) -> bool:
        grp = self.group_data()
        if grp and isinstance(grp.get("allowDuplicates"), bool):
            return grp["allowDuplicates"]
        return self._default_allow_dup

    def configure_defaults(
        self,
        *,
        cols: int | None = None,
        rows: int | None = None,
        allow_duplicates: bool | None = None,
    ) -> None:
        if cols is not None:
            self._default_cols = sanitize_cols(cols)
        if rows is not None:
            self._default_rows = sanitize_rows(rows)
        if allow_duplicates is not None:
            self._default_allow_dup = bool(allow_duplicates)
        self._relayout()

    def apply_theme(
        self,
        bg,
        border_color,
        text,
        scale: float | None = None,
        *,
        accent=None,
        header_bg=None,
        radius: int | None = None,
        chrome_style: str = "default",
        group_frame: str = "none",
        group_frame_color=None,
        inner_bevel=None,
    ) -> None:
        self._bg = QColor(bg) if not isinstance(bg, QColor) else QColor(bg)
        self._border = QColor(border_color) if not isinstance(border_color, QColor) else QColor(border_color)
        self._text = QColor(text) if not isinstance(text, QColor) else QColor(text)
        self._chrome_style = chrome_style if chrome_style in ("default", "ps", "sai", "csp") else "default"
        self._group_frame = group_frame if group_frame in ("none", "line", "box") else "none"
        self._group_frame_color = (
            QColor(group_frame_color) if group_frame_color is not None else QColor(self._border)
        )
        self._inner_bevel = QColor(inner_bevel) if inner_bevel is not None else QColor()
        if accent is not None:
            self._accent = QColor(accent) if not isinstance(accent, QColor) else QColor(accent)
        if header_bg is not None:
            hb = QColor(header_bg) if not isinstance(header_bg, QColor) else QColor(header_bg)
            if self._bg.alpha() == 0:
                hb.setAlpha(min(hb.alpha(), 48))
            self._header_bg = hb
        else:
            tint = QColor(self._text)
            tint.setAlpha(18 if _is_light(self._bg) else 22)
            self._header_bg = tint
        if radius is not None:
            self._radius = max(0, min(4, int(radius)))
        if scale is not None:
            self._scale = max(0.75, min(2.0, float(scale)))
        hdr_base = {"ps": 21, "csp": 18, "sai": 19}.get(self._chrome_style, 19)
        self._header_h = max(17, int(round(hdr_base * self._scale)))
        self._header.setFixedHeight(self._header_h)
        bd = self._border.name()
        ac = self._accent.name()
        self.setStyleSheet(f"""
            QScrollArea {{ background: transparent; border: none; }}
            QWidget#ColorGroupsViewport, QWidget#ColorGroupsCanvas {{
                background: transparent; border: none;
            }}
            QScrollBar:vertical {{ width: 5px; background: transparent; margin: 0; }}
            QScrollBar::handle:vertical {{ background: {bd}; border-radius: 2px; min-height: 14px; }}
            QScrollBar::handle:vertical:hover {{ background: {ac}; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)
        self._relayout()
        self.update()

    def sync_external_color(self, r: int, g: int, b: int) -> None:
        rgb = (int(r), int(g), int(b))
        if rgb != self._active_rgb:
            self._active_rgb = rgb
            self._relayout()

    def add_entry(self, entry: dict) -> tuple[int, bool]:
        idx, added = self._store.add_color(
            self._group_id, entry, allow_duplicates=self.effective_allow_duplicates()
        )
        if not added and idx >= 0:
            self._flash_swatch(idx)
        return idx, added

    def sizeHint(self) -> QSize:
        return QSize(max(160, int(round(220 * self._scale))), self._fixed_height(self.width() or 220))

    def minimumSizeHint(self) -> QSize:
        return QSize(140, self._fixed_height(140))

    def _swatch_radius(self) -> int:
        if self._chrome_style in ("ps", "csp", "sai"):
            return 0
        return min(2, max(0, self._radius))

    def _chrome_margins(self, collapsed: bool) -> tuple[int, int, int, int, int]:
        """Return (left, top, right, bottom, header_grid_gap) for the active software chrome style."""
        if self._chrome_style == "sai":
            return (1, 1, 1, 1, 0) if collapsed else (3, 1, 3, 3, 2)
        if self._chrome_style == "csp":
            return (2, 2, 2, 2, 0) if collapsed else (4, 2, 4, 4, 3)
        # default & ps keep a tight 1px outer frame.
        return (1, 1, 1, 1, 0)

    def _fixed_height(self, width: int) -> int:
        grp = self.group_data()
        show_title = self.effective_show_title()
        collapsed = bool(grp and grp.get("collapsed") and show_title)
        lm, tm, rm, bm, gap = self._chrome_margins(collapsed)
        hdr_h = self._header_h if show_title else 0
        if collapsed:
            return tm + hdr_h + bm
        cols = self.effective_cols()
        rows = self.effective_rows()
        vp_w = max(80, width - lm - rm)
        swatch, _, _ = self._grid.swatch_size_for_width(vp_w, cols)
        grid_h = self._grid._pad * 2 + rows * swatch + max(0, rows - 1) * self._grid._gap
        spacing = gap if show_title else 0
        return tm + hdr_h + spacing + grid_h + bm

    def _relayout(self) -> None:
        grp = self.group_data()
        if grp is None:
            return
        show_title = self.effective_show_title()
        collapsed = bool(grp.get("collapsed") and show_title)
        lm, tm, rm, bm, gap = self._chrome_margins(collapsed)
        self._lay.setContentsMargins(lm, tm, rm, bm)
        self._lay.setSpacing(gap if (show_title and not collapsed) else 0)
        self._header.setVisible(show_title)
        self._scroll.setVisible(not collapsed)
        if show_title:
            count = sum(1 for e in grp["colors"] if not is_empty_entry(e))
            hdr_border = self._group_frame_color if self._chrome_style in ("csp", "sai") else self._border
            self._header.configure(
                self._group_id,
                grp["name"],
                count,
                collapsed=collapsed,
                text=self._text,
                border=hdr_border,
                accent=self._accent,
                header_bg=self._header_bg,
                scale=self._scale,
                chrome_style=self._chrome_style,
                radius=self._radius,
                inner_bevel=self._inner_bevel if self._inner_bevel.isValid() else None,
            )
        width = max(140, self.width())
        if not collapsed:
            sb = self._scroll.verticalScrollBar()
            sb_w = sb.width() if (sb is not None and sb.isVisible()) else 0
            vp_w = max(80, width - lm - rm - sb_w)
            self._grid.relayout(
                viewport_width=vp_w,
                cols=self.effective_cols(),
                entries=grp["colors"],
                active_rgb=self._active_rgb,
                flash_idx=self._flash_idx,
                border=self._border,
                text=self._text,
                accent=self._accent,
                chrome_style=self._chrome_style,
                swatch_radius=self._swatch_radius(),
                inner_bevel=self._inner_bevel if self._inner_bevel.isValid() else None,
            )
        target_h = self._fixed_height(width)
        if self.height() != target_h or self.minimumHeight() != target_h or self.maximumHeight() != target_h:
            self.setFixedHeight(target_h)
            self.updateGeometry()
            self.height_changed.emit(target_h)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._relayout()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def eventFilter(self, obj, event):
        if obj is self._scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._relayout()
        return super().eventFilter(obj, event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        rect = QRectF(self.rect())
        outer = rect.adjusted(0.5, 0.5, -0.5, -0.5)
        style = self._chrome_style

        if style == "default" and self._radius > 0:
            r = float(min(4, self._radius))
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setBrush(self._bg if self._bg.alpha() > 0 else Qt.BrushStyle.NoBrush)
            p.setPen(QPen(self._border, 1))
            p.drawRoundedRect(outer, r, r)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.end()
            return

        if self._bg.alpha() > 0:
            p.fillRect(rect, self._bg)

        if style == "ps":
            # Crisp neutral Photoshop-like panel border (never turns black on dark themes).
            ps_border = (
                QColor(self._border).darker(115)
                if _is_light(self._bg)
                else QColor(self._border).lighter(118)
            )
            p.setPen(QPen(ps_border, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(outer)
        elif style == "sai":
            # SAI classic outer line + recessed inner bevel framing the swatch grid.
            p.setPen(QPen(self._border, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(outer)
            if self._scroll.isVisible():
                sg = QRectF(self._scroll.geometry()).adjusted(-1.5, -1.5, 1.5, 1.5)
                p.setPen(QPen(self._border, 1))
                p.drawRect(sg)
                if self._inner_bevel.isValid():
                    p.setPen(QPen(self._inner_bevel, 1))
                    p.drawRect(sg.adjusted(1.0, 1.0, -1.0, -1.0))
        elif style == "csp":
            # CSP full 1px group_frame_color box wrapping the inset header and padded swatches.
            p.setPen(QPen(self._group_frame_color, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(outer)
        else:
            p.setPen(QPen(self._border, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(outer)
        p.end()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(_SWATCH_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        if not event.mimeData().hasFormat(_SWATCH_MIME):
            return
        try:
            data = json.loads(bytes(event.mimeData().data(_SWATCH_MIME)).decode("utf-8"))
            src_gid = str(data["gid"])
            src_idx = int(data["idx"])
        except (ValueError, KeyError, TypeError):
            return
        if src_gid != self._group_id:
            self._store.move_color_to_group(
                src_gid,
                src_idx,
                self._group_id,
                allow_duplicates=self.effective_allow_duplicates(),
            )
        event.acceptProposedAction()

    def _on_store_changed(self, _groups: list[dict], _active_id: str) -> None:
        self._relayout()
        self.update()

    def _flash_swatch(self, index: int) -> None:
        self._flash_idx = index
        self._relayout()
        self._flash_timer.start(650)

    def _clear_flash(self) -> None:
        self._flash_idx = -1
        self._relayout()

    def _on_add_clicked(self) -> None:
        self.add_current_color_requested.emit(self._group_id)

    def _on_swatch_clicked(self, _gid: str, index: int) -> None:
        grp = self.group_data()
        if grp is None or not (0 <= index < len(grp["colors"])):
            return
        entry = grp["colors"][index]
        if not is_empty_entry(entry):
            self.color_picked.emit(dict(entry))

    def _spawn_popup(self, text: str, placeholder: str, max_len: int, anchor: QPoint, on_commit) -> None:
        if self._popup is not None:
            try:
                self._popup._cancel()
            except RuntimeError:
                pass
        solid_bg = QColor(self._bg.red(), self._bg.green(), self._bg.blue())
        popup = _NamePopup(
            text=text,
            placeholder=placeholder,
            max_len=max_len,
            bg=solid_bg,
            border=self._border,
            fg=self._text,
            accent=self._accent,
            radius=self._radius,
            parent=self,
        )
        popup.committed.connect(on_commit)
        popup.destroyed.connect(lambda _obj=None, p=popup: setattr(self, "_popup", None) if self._popup is p else None)
        self._popup = popup
        popup.show_at(anchor, width=max(185, min(260, self.width() - 4)))

    def open_rename_popup(self, *, anchor: QPoint | None = None) -> None:
        grp = self.group_data()
        if grp is None:
            return
        self._spawn_popup(
            grp["name"],
            i18n.tr("输入颜色组名称"),
            MAX_GROUP_NAME_LEN,
            anchor if anchor is not None else self.mapToGlobal(QPoint(2, 2)),
            lambda val: self._store.rename_group(self._group_id, val) if val else None,
        )

    def _export_this_group(self) -> None:
        grp = self.group_data()
        if grp is None:
            return
        flt = i18n.tr(
            "Adobe 色板交换 (*.ase);;"
            "Photoshop 色板 (*.aco);;"
            "CLIP STUDIO PAINT 色板 (*.cls);;"
            "GIMP 色板 (*.gpl);;"
            "Colorink 色板 (*.json)"
        )
        path, selected = QFileDialog.getSaveFileName(
            self, i18n.tr("导出色板"), f"{safe_palette_filename(grp['name'])}.ase", flt
        )
        if not path:
            return
        try:
            export_palettes_file(ensure_palette_extension(path, selected), [grp], active_id=grp["id"])
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出色板"), str(exc))

    def _show_group_menu(self, global_pos: QPoint) -> None:
        grp = self.group_data()
        if grp is None:
            return
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        menu.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        menu.addAction(i18n.tr("重命名"), self.open_rename_popup)
        menu.addAction(i18n.tr("添加空白格（分隔）"), lambda: self._store.insert_spacer(self._group_id))
        menu.addAction(i18n.tr("复制组"), lambda: self._store.duplicate_group(self._group_id))
        menu.addAction(
            i18n.tr("从图片 / 剪贴板提取色板…"),
            lambda _checked=False: self.extract_palette_requested.emit(),
        )
        menu.addAction(i18n.tr("导出此组…"), self._export_this_group)
        menu.addSeparator()
        act_clear = menu.addAction(
            i18n.tr("清空颜色"),
            lambda: self._store.clear_group(self._group_id, undo_label=grp["name"]),
        )
        act_clear.setEnabled(bool(grp["colors"]))
        menu.addAction(
            i18n.tr("隐藏此组"),
            lambda: self._store.set_group_option(self._group_id, visible=False),
        )
        menu.exec(global_pos)

    def _on_swatch_context_menu(self, _gid: str, index: int, global_pos: QPoint) -> None:
        grp = self.group_data()
        if grp is None or not (0 <= index < len(grp["colors"])):
            return
        entry = grp["colors"][index]
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        menu.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        if is_empty_entry(entry):
            menu.addAction(
                i18n.tr("填充当前色"),
                lambda idx=index: self.replace_color_requested.emit(self._group_id, idx),
            )
            menu.addAction(
                i18n.tr("再插一个空白格"),
                lambda idx=index: self._store.insert_spacer(self._group_id, idx + 1),
            )
            menu.addSeparator()
            menu.addAction(
                i18n.tr("删除空白格"),
                lambda idx=index: self._store.remove_color(self._group_id, idx),
            )
            menu.exec(global_pos)
            return

        r, g, b = (int(v) for v in entry.get("rgb", (0, 0, 0))[:3])
        hex_str = f"#{r:02X}{g:02X}{b:02X}"
        menu.addAction(
            i18n.tr("用当前色替换"),
            lambda idx=index: self.replace_color_requested.emit(self._group_id, idx),
        )
        menu.addAction(
            i18n.tr("编辑名称"),
            lambda idx=index, p=global_pos: self._spawn_popup(
                entry.get("name", ""),
                i18n.tr("输入颜色备注（留空清除）"),
                MAX_COLOR_NAME_LEN,
                p,
                lambda val, idx=idx: self._store.rename_color(self._group_id, idx, val),
            ),
        )
        menu.addAction(
            i18n.tr("在此后插入空白格"),
            lambda idx=index: self._store.insert_spacer(self._group_id, idx + 1),
        )
        menu.addSeparator()
        menu.addAction(
            f"{i18n.tr('复制 RGB')}: rgb({r}, {g}, {b})",
            lambda txt=f"rgb({r}, {g}, {b})": (cb := QApplication.clipboard()) is not None and cb.setText(txt),
        )
        menu.addAction(
            f"{i18n.tr('复制 HEX')}: {hex_str}",
            lambda txt=hex_str: (cb := QApplication.clipboard()) is not None and cb.setText(txt),
        )
        prec = entry_to_color(entry)
        if prec is not None:
            for label, css in format_css_values(prec).items():
                menu.addAction(
                    f"{i18n.tr(f'复制 {label}')}: {css}",
                    lambda txt=css: (cb := QApplication.clipboard()) is not None and cb.setText(txt),
                )
        others = [g_item for g_item in self._store.groups if g_item["id"] != self._group_id]
        if others:
            sub = menu.addMenu(i18n.tr("移到其他组"))
            for other in others:
                sub.addAction(
                    other["name"],
                    lambda idx=index, dst=other["id"]: self._store.move_color_to_group(
                        self._group_id, idx, dst, allow_duplicates=self.effective_allow_duplicates()
                    ),
                )
        menu.addSeparator()
        menu.addAction(
            i18n.tr("删除"),
            lambda idx=index: self._store.remove_color(self._group_id, idx),
        )
        menu.exec(global_pos)
