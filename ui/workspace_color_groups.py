"""Visual color-group cards and live grid preview for Edit Workspace.

Follows Colorink's ``workspace_theme()`` contract (same as ``SwatchBarEditor``
and ``ElementsEditor``) so every theme and border style looks native.
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import config, i18n
from core.color_groups import (
    MAX_GROUP_NAME_LEN,
    ColorGroupsStore,
    is_empty_entry,
    parse_hex_colors,
)
from core.swatch_formats import export_palettes_file, import_palettes_file
from ui.border_themes import get_border_theme
from ui.color_groups import ensure_palette_extension, safe_palette_filename
from ui.workspace_theme import workspace_theme


def _style_metrics(palette: dict) -> dict:
    """Derive card/strip/preview geometry from the active software border theme."""
    key = str(palette.get("border_style", "default"))
    bt = get_border_theme(key)
    btn_r = int(bt.get("button_radius", 2))
    chrome = str(bt.get("tab_style", "default"))
    if chrome == "ps":
        return {"chrome": "ps", "card_r": 0, "btn_r": 1, "swatch_r": 0, "group_frame": "none"}
    if chrome == "csp":
        return {"chrome": "csp", "card_r": 0, "btn_r": min(2, btn_r), "swatch_r": 0, "group_frame": "box"}
    if chrome == "sai":
        return {"chrome": "sai", "card_r": 2, "btn_r": min(3, btn_r), "swatch_r": 0, "group_frame": "line"}
    return {"chrome": "default", "card_r": min(4, btn_r), "btn_r": btn_r, "swatch_r": 2, "group_frame": "none"}


class _MiniSwatchStrip(QWidget):
    """Live miniature strip showing a group's actual colors and blank dividers."""

    def __init__(self, entries: list[dict], palette: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries = entries
        self._palette = palette
        self.setFixedHeight(14)

    def apply_palette(self, palette: dict) -> None:
        self._palette = palette
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        try:
            rect = QRectF(self.rect())
            edge = QColor(self._palette.get("subtle_border", self._palette["border"]))
            muted = QColor(self._palette.get("muted", self._palette["text"]))
            metrics = _style_metrics(self._palette)
            chrome = metrics["chrome"]
            swatch_r = float(metrics["swatch_r"])
            bevel_color = QColor(self._palette.get("groove_inner_border", "#ffffff"))
            if not self._entries:
                p.setPen(QPen(edge, 1, Qt.PenStyle.DashLine))
                p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
                p.setPen(muted)
                font = QFont(self.font())
                font.setPointSize(7)
                p.setFont(font)
                p.drawText(rect, Qt.AlignmentFlag.AlignCenter, i18n.tr("空组"))
                return

            gap = 1
            max_show = min(len(self._entries), 16)
            slot_w = max(8.0, min(18.0, (rect.width() - gap * (max_show - 1)) / max(1, max_show)))
            x = 0.0
            for i in range(max_show):
                if x + slot_w > rect.width() + 0.5:
                    break
                entry = self._entries[i]
                cell = QRectF(x, 1, slot_w, rect.height() - 2)
                if is_empty_entry(entry):
                    faint = QColor(edge)
                    faint.setAlpha(110)
                    p.setPen(QPen(faint, 1, Qt.PenStyle.DotLine))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRect(cell.adjusted(0.5, 0.5, -0.5, -0.5))
                else:
                    rgb = entry.get("rgb", (0, 0, 0))
                    fill = QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]))
                    if swatch_r > 0:
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(fill)
                        p.drawRoundedRect(cell, swatch_r, swatch_r)
                    else:
                        p.fillRect(cell, fill)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    if chrome == "sai":
                        p.setPen(QPen(edge, 1))
                        p.drawRect(cell.adjusted(0.5, 0.5, -0.5, -0.5))
                        bv = QColor(bevel_color)
                        bv.setAlpha(150)
                        p.setPen(QPen(bv, 1))
                        p.drawRect(cell.adjusted(1.5, 1.5, -1.5, -1.5))
                    elif chrome == "csp":
                        hair = QColor(edge)
                        hair.setAlpha(170)
                        p.setPen(QPen(hair, 1))
                        p.drawRect(cell.adjusted(0.5, 0.5, -0.5, -0.5))
                    else:
                        subtle = QColor(edge)
                        subtle.setAlpha(70)
                        p.setPen(QPen(subtle, 1))
                        if swatch_r > 0:
                            p.drawRoundedRect(cell.adjusted(0.5, 0.5, -0.5, -0.5), swatch_r, swatch_r)
                        else:
                            p.drawRect(cell.adjusted(0.5, 0.5, -0.5, -0.5))
                x += slot_w + gap
            if len(self._entries) > max_show and x + 14 <= rect.width():
                p.setPen(muted)
                font = QFont(self.font())
                font.setPointSize(7)
                p.setFont(font)
                p.drawText(
                    QRectF(x + 2, 0, rect.width() - x - 2, rect.height()),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    f"+{len(self._entries) - max_show}",
                )
        finally:
            if p.isActive():
                p.end()


class _GroupCard(QFrame):
    """Visual palette card: group name (double-click to rename), actions, swatch strip."""

    def __init__(
        self,
        manager: "ColorGroupsManagerWidget",
        group: dict,
        idx: int,
        total: int,
        palette: dict,
    ) -> None:
        super().__init__(manager)
        self.setObjectName("ColorGroupCard")
        self._manager = manager
        self._gid = group["id"]
        self._name = group["name"]
        self._count = sum(1 for e in group["colors"] if not is_empty_entry(e))
        self._editing = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 5, 6, 5)
        outer.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(3)

        self._label = QLabel(self._display_text(), self)
        self._label.setObjectName("ColorGroupCardTitle")
        self._label.setToolTip(i18n.tr("双击重命名"))
        self._label.setCursor(Qt.CursorShape.IBeamCursor)
        self._label.installEventFilter(self)
        top.addWidget(self._label, 1)

        self._edit = QLineEdit(self._name, self)
        self._edit.setMaxLength(MAX_GROUP_NAME_LEN)
        self._edit.returnPressed.connect(self._commit_rename)
        self._edit.installEventFilter(self)
        self._edit.hide()
        top.addWidget(self._edit, 1)

        btn_up = QPushButton("↑", self)
        btn_up.setObjectName("ColorGroupIconBtn")
        btn_up.setFixedSize(20, 18)
        btn_up.setEnabled(idx > 0)
        btn_up.setToolTip(i18n.tr("上移"))
        btn_up.clicked.connect(lambda: manager._store.move_group(self._gid, -1))
        top.addWidget(btn_up)

        btn_dn = QPushButton("↓", self)
        btn_dn.setObjectName("ColorGroupIconBtn")
        btn_dn.setFixedSize(20, 18)
        btn_dn.setEnabled(idx < total - 1)
        btn_dn.setToolTip(i18n.tr("下移"))
        btn_dn.clicked.connect(lambda: manager._store.move_group(self._gid, 1))
        top.addWidget(btn_dn)

        btn_more = QPushButton("•••", self)
        btn_more.setObjectName("ColorGroupIconBtn")
        btn_more.setFixedSize(30, 18)
        btn_more.setToolTip(i18n.tr("颜色组菜单"))
        btn_more.clicked.connect(
            lambda: manager._show_row_menu(
                self, btn_more.mapToGlobal(QPoint(0, btn_more.height()))
            )
        )
        top.addWidget(btn_more)
        outer.addLayout(top)

        self._strip = _MiniSwatchStrip(group["colors"], palette, self)
        outer.addWidget(self._strip)

    def _display_text(self) -> str:
        return f"{self._name}  ({self._count})" if self._count else self._name

    def apply_palette(self, palette: dict) -> None:
        self._strip.apply_palette(palette)

    def start_rename(self) -> None:
        if self._editing:
            return
        self._editing = True
        self._label.hide()
        self._edit.setText(self._name)
        self._edit.show()
        self._edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self._edit.selectAll()

    def _commit_rename(self) -> None:
        if not self._editing:
            return
        self._editing = False
        new_name = self._edit.text().strip()
        self._edit.hide()
        self._label.show()
        if new_name and new_name != self._name:
            self._manager._store.rename_group(self._gid, new_name)

    def _cancel_rename(self) -> None:
        if not self._editing:
            return
        self._editing = False
        self._edit.hide()
        self._label.show()

    def eventFilter(self, obj, event):
        if obj is self._label and event.type() == QEvent.Type.MouseButtonDblClick:
            if event.button() == Qt.MouseButton.LeftButton:
                self.start_rename()
                return True
        elif obj is self._edit:
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self._cancel_rename()
                return True
            if event.type() == QEvent.Type.FocusOut:
                QTimer.singleShot(0, self._commit_rename)
        return super().eventFilter(obj, event)


class ColorGroupsLayoutPreview(QWidget):
    """Live miniature preview matching active theme, column count, and visible rows."""

    _SAMPLE_COLORS = (
        "#f3d2c1", "#e5ac96", "#bd7a6b", "#864c47", "#5c3237",
        "#2a4478", "#4a74b2", "#8ab8e1", "#c3e7d0", "#60999d",
        "#fff1c7", "#ffbf76", "#f27b5e", "#bf455f", "#755492",
    )

    def __init__(self, sidebar, store: ColorGroupsStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sidebar = sidebar
        self._store = store
        self._cols = 8
        self._rows = 4
        self._palette = workspace_theme(getattr(sidebar, "_parent", None) or sidebar)
        self.setFixedHeight(86)
        self._store.subscribe(self._on_store_changed)
        _s, _cb = self._store, self._on_store_changed
        self.destroyed.connect(lambda _obj=None, s=_s, c=_cb: s.unsubscribe(c))

    def _on_store_changed(self, _groups, _active_id) -> None:
        self.update()

    def apply_theme(self) -> None:
        self._palette = workspace_theme(getattr(self._sidebar, "_parent", None) or self._sidebar)
        self.update()

    def set_grid(self, cols: int, rows: int) -> None:
        self._cols = max(3, min(24, int(cols)))
        self._rows = max(1, min(48, int(rows)))
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            pal = self._palette
            metrics = _style_metrics(pal)
            chrome = metrics["chrome"]
            group_frame = metrics["group_frame"]
            card_r = float(metrics["card_r"])
            swatch_r = float(metrics["swatch_r"])
            bg = QColor(pal["card"])
            ps_hdr = QColor(pal.get("ps_box_bg", pal["card"]))
            border = QColor(pal["subtle_border"])
            accent = QColor(pal["accent"])
            text = QColor(pal["text"])
            muted = QColor(pal["muted"])
            bevel = QColor(pal.get("groove_inner_border", "#ffffff"))

            outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            p.setBrush(bg)
            p.setPen(QPen(border, 1))
            if card_r > 0:
                p.drawRoundedRect(outer, card_r, card_r)
            else:
                p.drawRect(outer)

            inner_x = 8.0
            inner_w = max(40.0, outer.width() - 16.0)
            y = 7.0
            gap = 1.0
            cols = self._cols
            cell_w = max(3.0, (inner_w - gap * (cols - 1)) / cols)
            cell_h = max(4.0, min(11.0, cell_w))

            groups = self._store.groups
            if not groups:
                preview_groups = [{"name": i18n.tr("颜色组"), "colors": [{"rgb": [
                    QColor(c).red(), QColor(c).green(), QColor(c).blue()
                ]} for c in self._SAMPLE_COLORS[:cols]]}]
            else:
                preview_groups = groups[:3]

            max_y = outer.height() - 18.0
            font = QFont(self.font())
            font.setPointSize(7)
            p.setFont(font)

            for gi, grp in enumerate(preview_groups):
                if y + 12 > max_y:
                    break
                sec_top = y
                if chrome == "ps":
                    band = QColor(ps_hdr)
                    band.setAlpha(255)
                    p.fillRect(QRectF(inner_x - 2, y, inner_w + 4, 11), band)
                p.setPen(text)
                label = QFontMetrics(font).elidedText(grp["name"], Qt.TextElideMode.ElideRight, int(inner_w - 4))
                p.drawText(QRectF(inner_x + 2, y, inner_w - 4, 11), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)
                y += 12.0

                entries = grp["colors"]
                total_slots = len(entries) + 1
                rows_draw = min(max(1, (total_slots + cols - 1) // cols), max(1, self._rows))
                for r in range(rows_draw):
                    if y + cell_h > max_y:
                        break
                    for c in range(cols):
                        idx = r * cols + c
                        if idx >= total_slots:
                            break
                        rect = QRectF(inner_x + c * (cell_w + gap), y, cell_w, cell_h)
                        if idx < len(entries):
                            entry = entries[idx]
                            if is_empty_entry(entry):
                                faint = QColor(border)
                                faint.setAlpha(120)
                                p.setPen(QPen(faint, 1, Qt.PenStyle.DotLine))
                                p.setBrush(Qt.BrushStyle.NoBrush)
                                p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
                            else:
                                rgb = entry.get("rgb", (120, 120, 120))
                                fill = QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]))
                                if swatch_r > 0:
                                    p.setPen(Qt.PenStyle.NoPen)
                                    p.setBrush(fill)
                                    p.drawRoundedRect(rect, swatch_r, swatch_r)
                                else:
                                    p.fillRect(rect, fill)
                                if chrome == "sai":
                                    p.setBrush(Qt.BrushStyle.NoBrush)
                                    p.setPen(QPen(border, 1))
                                    p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
                                    bv = QColor(bevel)
                                    bv.setAlpha(140)
                                    p.setPen(QPen(bv, 1))
                                    p.drawRect(rect.adjusted(1.5, 1.5, -1.5, -1.5))
                                elif chrome == "csp":
                                    p.setBrush(Qt.BrushStyle.NoBrush)
                                    p.setPen(QPen(border, 1))
                                    p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
                        else:
                            p.setPen(QPen(accent, 1, Qt.PenStyle.DashLine))
                            p.setBrush(Qt.BrushStyle.NoBrush)
                            if swatch_r > 0:
                                p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), swatch_r, swatch_r)
                            else:
                                p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
                    y += cell_h + gap

                if group_frame == "box":
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(border, 1))
                    p.drawRect(QRectF(inner_x - 3, sec_top - 1, inner_w + 6, y - sec_top + 2))
                elif group_frame == "line" and gi < len(preview_groups) - 1:
                    p.setPen(QPen(border, 1))
                    p.drawLine(QPoint(int(inner_x - 2), int(y + 1)), QPoint(int(inner_x + inner_w + 2), int(y + 1)))
                if gi < len(preview_groups) - 1:
                    y += 4.0

            p.setPen(muted)
            summary = f"{chrome.upper()}  ·  {self._cols} {i18n.tr('列')} × {self._rows} {i18n.tr('行')}"
            p.drawText(
                QRectF(inner_x, outer.height() - 16, inner_w, 13),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                summary,
            )
        finally:
            if p.isActive():
                p.end()


class ColorGroupsManagerWidget(QWidget):
    """Visual card-based color group manager embedded in WorkspaceProperties."""

    def __init__(self, sidebar, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sidebar = sidebar
        self._owner = getattr(sidebar, "_parent", None)
        self._store = self._resolve_store()
        self._palette = workspace_theme(self._owner or sidebar)
        self._cards: list[_GroupCard] = []

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(5)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)

        self.btn_new_group = QPushButton(i18n.tr("+ 新建"), self)
        self.btn_new_group.setObjectName("LayoutAction")
        self.btn_new_group.clicked.connect(self._create_group)
        actions.addWidget(self.btn_new_group)

        self.btn_import_groups = QPushButton(i18n.tr("导入…"), self)
        self.btn_import_groups.setObjectName("LayoutAction")
        self.btn_import_groups.clicked.connect(self._import_palettes)
        actions.addWidget(self.btn_import_groups)

        self.btn_export_all = QPushButton(i18n.tr("导出全部…"), self)
        self.btn_export_all.setObjectName("LayoutAction")
        self.btn_export_all.clicked.connect(self._export_all)
        actions.addWidget(self.btn_export_all)
        actions.addStretch(1)
        self._root.addLayout(actions)

        self._list_lay = QVBoxLayout()
        self._list_lay.setContentsMargins(0, 0, 0, 0)
        self._list_lay.setSpacing(4)
        self._root.addLayout(self._list_lay)

        self._status_row = QWidget(self)
        status_lay = QHBoxLayout(self._status_row)
        status_lay.setContentsMargins(2, 1, 2, 1)
        status_lay.setSpacing(4)
        self._status_label = QLabel("", self._status_row)
        self._status_label.setObjectName("RowSubtitle")
        status_lay.addWidget(self._status_label, 1)
        self._btn_undo = QPushButton(i18n.tr("撤销"), self._status_row)
        self._btn_undo.setObjectName("LayoutAction")
        self._btn_undo.clicked.connect(self._undo)
        status_lay.addWidget(self._btn_undo)
        self._status_row.hide()
        self._root.addWidget(self._status_row)

        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(self._status_row.hide)

        self._store.subscribe(self._on_store_changed)
        _s, _cb = self._store, self._on_store_changed
        self.destroyed.connect(lambda _obj=None, s=_s, c=_cb: s.unsubscribe(c))
        self.apply_theme()
        self.refresh()

    @property
    def store(self) -> ColorGroupsStore:
        return self._store

    def _resolve_store(self) -> ColorGroupsStore:
        owner = self._owner
        if owner is not None:
            fn = getattr(owner, "ensure_color_groups_store", None)
            if callable(fn):
                return fn()
            existing = getattr(owner, "color_groups_store", None)
            if existing is not None:
                return existing
        return ColorGroupsStore(path=config.get_color_groups_path())

    def apply_theme(self) -> None:
        pal = self._palette = workspace_theme(self._owner or self._sidebar)
        metrics = _style_metrics(pal)
        card_r = metrics["card_r"]
        btn_r = metrics["btn_r"]
        if metrics["chrome"] == "sai":
            card_border = f"border: none; border-bottom: 1px solid {pal['subtle_border']};"
        elif metrics["chrome"] == "ps":
            card_border = f"border: 1px solid {pal.get('ps_box_border', pal['subtle_border'])};"
        else:
            card_border = f"border: 1px solid {pal['subtle_border']};"
        self.setStyleSheet(
            f"""
            QFrame#ColorGroupCard {{
                background: {pal['card']};
                {card_border}
                border-radius: {card_r}px;
            }}
            QFrame#ColorGroupCard:hover {{
                border-color: {pal['accent']};
            }}
            QLabel#ColorGroupCardTitle {{
                color: {pal['card_text']};
                font-size: 11px;
                font-weight: bold;
                background: transparent;
            }}
            QPushButton#ColorGroupIconBtn {{
                background: transparent;
                color: {pal['card_text']};
                border: 1px solid {pal['subtle_border']};
                border-radius: {btn_r}px;
                padding: 0;
                font-size: 10px;
                font-weight: bold;
            }}
            QPushButton#ColorGroupIconBtn:hover {{
                border-color: {pal['accent']};
                color: {pal['accent']};
            }}
            QPushButton#ColorGroupIconBtn:disabled {{
                color: {pal['disabled']};
                border-color: {pal['subtle_border']};
            }}
            """
        )
        for card in self._cards:
            card.apply_palette(pal)

    def _on_store_changed(self, _groups: list[dict], _active_id: str) -> None:
        self.refresh()

    def refresh(self) -> None:
        self._cards.clear()
        while self._list_lay.count():
            item = self._list_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        groups = self._store.groups
        self.btn_export_all.setEnabled(bool(groups))
        if not groups:
            hint = QLabel(i18n.tr("暂无颜色组，点击「+ 新建」或「导入…」"), self)
            hint.setObjectName("RowSubtitle")
            self._list_lay.addWidget(hint)
            return

        for idx, group in enumerate(groups):
            card = _GroupCard(self, group, idx, len(groups), self._palette)
            self._cards.append(card)
            self._list_lay.addWidget(card)

    def _show_status(self, msg: str, *, undo: bool = False) -> None:
        self._status_label.setText(msg)
        self._btn_undo.setVisible(undo)
        self._status_row.show()
        self._status_timer.start(5000 if undo else 3000)

    def _undo(self) -> None:
        self._status_timer.stop()
        self._store.undo_last()
        self._status_row.hide()

    def _create_group(self) -> None:
        self._store.create_group(None, activate=True)

    def _import_palettes(self) -> None:
        flt = i18n.tr(
            "所有支持的色板 (*.ase *.aco *.cls *.gpl *.json);;"
            "Adobe 色板交换 (*.ase);;"
            "Photoshop 色板 (*.aco);;"
            "CLIP STUDIO PAINT 色板 (*.cls);;"
            "GIMP 色板 (*.gpl);;"
            "Colorink 色板 (*.json)"
        )
        path, _ = QFileDialog.getOpenFileName(self, i18n.tr("导入色板"), "", flt)
        if not path:
            return
        try:
            incoming = import_palettes_file(path)
            imported = self._store.import_groups(incoming)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入色板"), str(exc))
            return
        if imported:
            self._show_status(f"{i18n.tr('已导入')} {len(imported)} {i18n.tr('个颜色组')}")

    def _export_groups(self, groups: list[dict], default_name: str) -> None:
        flt = i18n.tr(
            "Adobe 色板交换 (*.ase);;"
            "Photoshop 色板 (*.aco);;"
            "CLIP STUDIO PAINT 色板 (*.cls);;"
            "GIMP 色板 (*.gpl);;"
            "Colorink 色板 (*.json)"
        )
        path, selected = QFileDialog.getSaveFileName(
            self, i18n.tr("导出色板"), f"{safe_palette_filename(default_name)}.ase", flt
        )
        if not path:
            return
        path = ensure_palette_extension(path, selected)
        try:
            export_palettes_file(path, groups, active_id=groups[0]["id"])
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出色板"), str(exc))
            return
        label = groups[0]["name"] if len(groups) == 1 else f"{len(groups)} {i18n.tr('个颜色组')}"
        self._show_status(f"{i18n.tr('已导出')}「{label}」")

    def _export_all(self) -> None:
        groups = self._store.groups
        if groups:
            self._export_groups(groups, "colorink_palettes")

    def _paste_hex_create(self) -> None:
        from PyQt6.QtWidgets import QInputDialog

        text, ok = QInputDialog.getText(
            self,
            i18n.tr("粘贴 HEX 创建"),
            i18n.tr("粘贴 HEX 列表，如 #F3D2C1 #5A94E2"),
        )
        if ok and text.strip():
            entries = parse_hex_colors(text)
            if entries:
                self._store.create_group_with_colors(None, entries)

    def _show_row_menu(self, card: _GroupCard, global_pos: QPoint) -> None:
        gid = card._gid
        group = next((g for g in self._store.groups if g["id"] == gid), None)
        if group is None:
            return
        menu = QMenu(self)
        menu.addAction(i18n.tr("重命名"), card.start_rename)
        menu.addAction(i18n.tr("复制组"), lambda: self._store.duplicate_group(gid))
        menu.addAction(i18n.tr("添加空白格（分隔）"), lambda: self._store.insert_spacer(gid))
        menu.addSeparator()
        owner = self._owner
        if owner is not None and callable(getattr(owner, "on_color_group_import_history", None)):
            menu.addAction(i18n.tr("从历史颜色创建"), owner.on_color_group_import_history)
        menu.addAction(i18n.tr("粘贴 HEX 创建"), self._paste_hex_create)
        menu.addAction(i18n.tr("导出此组…"), lambda: self._export_groups([group], group["name"]))
        menu.addSeparator()
        act_clear = menu.addAction(i18n.tr("清空颜色"), lambda: self._clear_with_undo(gid, group["name"]))
        act_clear.setEnabled(bool(group["colors"]))
        menu.addAction(i18n.tr("删除颜色组"), lambda: self._delete_with_undo(gid, group["name"], bool(group["colors"])))
        menu.exec(global_pos)

    def _clear_with_undo(self, gid: str, name: str) -> None:
        if self._store.clear_group(gid, undo_label=name):
            self._show_status(f"{i18n.tr('已清空')}「{name}」", undo=True)

    def _delete_with_undo(self, gid: str, name: str, had_colors: bool) -> None:
        if self._store.delete_group(gid, undo_label=name) and had_colors:
            self._show_status(f"{i18n.tr('已删除')}「{name}」", undo=True)


class ColorGroupPropertiesWidget(QWidget):
    """Per-group visual property page opened from a color-group card's ⚙ button."""

    deleted = pyqtSignal()

    def __init__(self, sidebar, group_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sidebar = sidebar
        self._owner = getattr(sidebar, "_parent", None)
        self._gid = group_id
        self._store = self._resolve_store()
        self._palette = workspace_theme(self._owner or sidebar)
        self._build_ui()
        self._store.subscribe(self._on_store_changed)
        _s, _cb = self._store, self._on_store_changed
        self.destroyed.connect(lambda _obj=None, s=_s, c=_cb: s.unsubscribe(c))
        self.apply_theme()
        self.refresh()

    @property
    def store(self) -> ColorGroupsStore:
        return self._store

    def _resolve_store(self) -> ColorGroupsStore:
        owner = self._owner
        if owner is not None:
            fn = getattr(owner, "ensure_color_groups_store", None)
            if callable(fn):
                return fn()
            existing = getattr(owner, "color_groups_store", None)
            if existing is not None:
                return existing
        return ColorGroupsStore(path=config.get_color_groups_path())

    def _build_ui(self) -> None:
        from ui.settings.settings_helpers import NonScrollComboBox, NonScrollSpinBox
        from PyQt6.QtWidgets import QCheckBox, QSizePolicy
        from core.color_groups import MAX_COLS, MAX_ROWS, MIN_COLS, MIN_ROWS

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 5, 6, 6)
        root.setSpacing(6)

        # Group name (true inline QLineEdit inside activatable WorkspaceEditor).
        name_row = QHBoxLayout()
        name_row.setSpacing(5)
        name_row.addWidget(QLabel(i18n.tr("组名称"), self))
        self._name_edit = QLineEdit(self)
        self._name_edit.setMaxLength(MAX_GROUP_NAME_LEN)
        self._name_edit.editingFinished.connect(self._commit_name)
        name_row.addWidget(self._name_edit, 1)
        root.addLayout(name_row)

        # Live miniature preview scoped to this single color group.
        self._preview = _SingleGroupPreview(self._sidebar, self._store, self._gid, self)
        root.addWidget(self._preview)

        # Per-group columns & visible rows.
        grid_row = QHBoxLayout()
        grid_row.setSpacing(5)
        grid_row.addWidget(QLabel(i18n.tr("每行列数"), self))
        self._cols_combo = NonScrollComboBox(self)
        for n in range(MIN_COLS, MAX_COLS + 1):
            self._cols_combo.addItem(str(n), n)
        self._cols_combo.currentIndexChanged.connect(self._on_cols_changed)
        grid_row.addWidget(self._cols_combo)
        grid_row.addSpacing(6)
        grid_row.addWidget(QLabel(i18n.tr("可见行数"), self))
        self._rows_spin = NonScrollSpinBox(self)
        self._rows_spin.setRange(MIN_ROWS, MAX_ROWS)
        self._rows_spin.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._rows_spin.valueChanged.connect(self._on_rows_changed)
        grid_row.addWidget(self._rows_spin)
        grid_row.addStretch(1)
        root.addLayout(grid_row)

        # Switches
        self._cb_title = QCheckBox(i18n.tr("显示组标题"), self)
        self._cb_title.toggled.connect(lambda on: self._store.set_group_option(self._gid, showTitle=bool(on)))
        root.addWidget(self._cb_title)

        self._cb_dup = QCheckBox(i18n.tr("允许重复颜色"), self)
        self._cb_dup.toggled.connect(lambda on: self._store.set_group_option(self._gid, allowDuplicates=bool(on)))
        root.addWidget(self._cb_dup)

        # Compact swatch actions
        act_row = QHBoxLayout()
        act_row.setSpacing(4)
        for text, slot in (
            (i18n.tr("+ 空白格"), lambda: self._store.insert_spacer(self._gid)),
            (i18n.tr("粘贴 HEX"), self._paste_hex),
            (i18n.tr("导出此组…"), self._export_group),
        ):
            btn = QPushButton(text, self)
            btn.setObjectName("LayoutAction")
            btn.clicked.connect(slot)
            act_row.addWidget(btn)
        act_row.addStretch(1)
        root.addLayout(act_row)

        # Group-level actions
        grp_row = QHBoxLayout()
        grp_row.setSpacing(4)
        btn_dup = QPushButton(i18n.tr("复制组"), self)
        btn_dup.setObjectName("LayoutAction")
        btn_dup.clicked.connect(lambda: self._store.duplicate_group(self._gid))
        grp_row.addWidget(btn_dup)

        self._btn_clear = QPushButton(i18n.tr("清空颜色"), self)
        self._btn_clear.setObjectName("LayoutAction")
        self._btn_clear.clicked.connect(self._clear_colors)
        grp_row.addWidget(self._btn_clear)

        btn_del = QPushButton(i18n.tr("删除此颜色组"), self)
        btn_del.setObjectName("LayoutAction")
        btn_del.clicked.connect(self._delete_group)
        grp_row.addWidget(btn_del)
        grp_row.addStretch(1)
        root.addLayout(grp_row)

        self._status = QLabel("", self)
        self._status.setObjectName("RowSubtitle")
        root.addWidget(self._status)
        root.addStretch(1)

    def apply_theme(self) -> None:
        self._palette = workspace_theme(self._owner or self._sidebar)
        self._preview.apply_theme()

    def _on_store_changed(self, _groups, _active_id) -> None:
        self.refresh()

    def refresh(self) -> None:
        from PyQt6.QtCore import QSignalBlocker

        grp = self._store.get_group(self._gid)
        if grp is None:
            return
        cfg = self._sidebar._workspace_config()
        cols = grp.get("cols") or cfg.get("colorGroupsCols", 8)
        rows = grp.get("rows") or min(2, int(cfg.get("colorGroupsRows", 2)))
        with QSignalBlocker(self._name_edit):
            if not self._name_edit.hasFocus():
                self._name_edit.setText(grp["name"])
        with QSignalBlocker(self._cols_combo):
            idx = self._cols_combo.findData(int(cols))
            self._cols_combo.setCurrentIndex(max(0, idx))
        with QSignalBlocker(self._rows_spin):
            self._rows_spin.setValue(max(self._rows_spin.minimum(), min(self._rows_spin.maximum(), int(rows))))
        with QSignalBlocker(self._cb_title):
            self._cb_title.setChecked(bool(grp.get("showTitle", True)))
        with QSignalBlocker(self._cb_dup):
            allow_dup = grp["allowDuplicates"] if isinstance(grp.get("allowDuplicates"), bool) else bool(
                cfg.get("colorGroupsAllowDuplicates", False)
            )
            self._cb_dup.setChecked(allow_dup)
        self._btn_clear.setEnabled(bool(grp["colors"]))
        self._preview.set_grid(int(cols), int(rows))
        self._preview.update()

    def _commit_name(self) -> None:
        new_name = self._name_edit.text().strip()
        if new_name:
            self._store.rename_group(self._gid, new_name)

    def _on_cols_changed(self) -> None:
        val = self._cols_combo.currentData()
        if val is not None:
            self._store.set_group_option(self._gid, cols=int(val))

    def _on_rows_changed(self, value: int) -> None:
        self._store.set_group_option(self._gid, rows=int(value))

    def _paste_hex(self) -> None:
        from PyQt6.QtWidgets import QInputDialog

        text, ok = QInputDialog.getText(
            self,
            i18n.tr("粘贴 HEX"),
            i18n.tr("粘贴 HEX 列表，如 #F3D2C1 #5A94E2"),
        )
        if ok and text.strip():
            entries = parse_hex_colors(text)
            added = 0
            for entry in entries:
                _, ok_add = self._store.add_color(self._gid, entry, allow_duplicates=False)
                if ok_add:
                    added += 1
            self._status.setText(f"{i18n.tr('已添加')} {added} {i18n.tr('个颜色')}")

    def _export_group(self) -> None:
        grp = self._store.get_group(self._gid)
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
            self._status.setText(f"{i18n.tr('已导出')}「{grp['name']}」")
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出色板"), str(exc))

    def _clear_colors(self) -> None:
        grp = self._store.get_group(self._gid)
        if grp is not None and grp["colors"]:
            self._store.clear_group(self._gid, undo_label=grp["name"])
            self._status.setText(f"{i18n.tr('已清空')}「{grp['name']}」")

    def _delete_group(self) -> None:
        grp = self._store.get_group(self._gid)
        if grp is None:
            return
        self._store.delete_group(self._gid, undo_label=grp["name"])
        self.deleted.emit()


class _SingleGroupPreview(QWidget):
    """Compact theme-aware live preview for one color group."""

    def __init__(self, sidebar, store: ColorGroupsStore, group_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sidebar = sidebar
        self._store = store
        self._gid = group_id
        self._cols = 8
        self._rows = 2
        self._palette = workspace_theme(getattr(sidebar, "_parent", None) or sidebar)
        self.setFixedHeight(78)

    def apply_theme(self) -> None:
        self._palette = workspace_theme(getattr(self._sidebar, "_parent", None) or self._sidebar)
        self.update()

    def set_grid(self, cols: int, rows: int) -> None:
        self._cols = max(3, min(24, int(cols)))
        self._rows = max(1, min(48, int(rows)))
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            pal = self._palette
            metrics = _style_metrics(pal)
            chrome = metrics["chrome"]
            card_r = float(metrics["card_r"])
            swatch_r = float(metrics["swatch_r"])
            bg = QColor(pal["card"])
            border = QColor(pal["subtle_border"])
            accent = QColor(pal["accent"])
            text = QColor(pal["text"])
            muted = QColor(pal["muted"])
            bevel = QColor(pal.get("groove_inner_border", "#ffffff"))

            outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            p.setBrush(bg)
            p.setPen(QPen(border, 1))
            if chrome == "default" and card_r > 0:
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p.drawRoundedRect(outer, card_r, card_r)
                p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            else:
                p.drawRect(outer)

            grp = self._store.get_group(self._gid)
            if grp is None:
                return
            inner_x = 8.0
            inner_w = max(40.0, outer.width() - 16.0)
            y = 7.0
            if grp.get("showTitle", True):
                hdr_h = 14.0 if chrome == "ps" else 12.0
                hdr_rect = QRectF(inner_x - 2, y, inner_w + 4, hdr_h)
                if chrome == "ps":
                    band = QColor(pal.get("ps_box_bg", pal["card"]))
                    band.setAlpha(255)
                    p.fillRect(hdr_rect, band)
                elif chrome == "csp":
                    p.fillRect(QRectF(inner_x - 2, y + 2, 2, hdr_h - 4), QColor(accent.red(), accent.green(), accent.blue(), 130))
                    p.setPen(QPen(border, 1))
                    p.drawLine(QPointF(hdr_rect.left(), hdr_rect.bottom()), QPointF(hdr_rect.right(), hdr_rect.bottom()))
                elif chrome == "sai":
                    p.setPen(QPen(border, 1))
                    p.drawLine(QPointF(hdr_rect.left(), hdr_rect.bottom()), QPointF(hdr_rect.right(), hdr_rect.bottom()))
                    if bevel.isValid():
                        p.setPen(QPen(bevel, 1))
                        p.drawLine(QPointF(hdr_rect.left(), hdr_rect.top()), QPointF(hdr_rect.right(), hdr_rect.top()))
                else:
                    band = QColor(text)
                    band.setAlpha(18)
                    p.fillRect(hdr_rect, band)
                p.setPen(text)
                font = QFont(self.font())
                font.setPointSize(7)
                font.setBold(True)
                p.setFont(font)
                p.drawText(QRectF(inner_x + 3, y, inner_w - 6, hdr_h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, grp["name"])
                y += hdr_h + (2.0 if chrome in ("sai", "csp") else 0.0)

            entries = grp["colors"]
            total_slots = len(entries) + 1
            cols = self._cols
            cell_w = max(3.0, inner_w / cols)
            cell_h = max(4.0, min(14.0, cell_w))
            max_y = outer.height() - 18.0
            rows_draw = min(max(1, (total_slots + cols - 1) // cols), max(1, self._rows))
            is_dark_ui = text.lightnessF() > 0.5
            seam = QColor(127, 127, 127)
            chk_a = QColor(47, 47, 47) if is_dark_ui else QColor(246, 246, 246)
            chk_b = QColor(64, 64, 64) if is_dark_ui else QColor(224, 224, 224)
            for r in range(rows_draw):
                if y + cell_h > max_y:
                    break
                for c in range(cols):
                    idx = r * cols + c
                    if idx >= total_slots:
                        break
                    rect = QRectF(inner_x + c * cell_w, y, cell_w, cell_h)
                    if idx < len(entries):
                        entry = entries[idx]
                        if is_empty_entry(entry):
                            step = 3.0
                            p.fillRect(rect, chk_a)
                            sy = rect.y()
                            ri = int(sy // step)
                            while sy < rect.bottom():
                                ch = min(step, rect.bottom() - sy)
                                sx = rect.x()
                                ci = int(sx // step)
                                while sx < rect.right():
                                    if (ri + ci) & 1:
                                        cw = min(step, rect.right() - sx)
                                        p.fillRect(QRectF(sx, sy, cw, ch), chk_b)
                                    sx += step
                                    ci += 1
                                sy += step
                                ri += 1
                        else:
                            rgb = entry.get("rgb", (120, 120, 120))
                            p.fillRect(QRectF(rect.x(), rect.y(), max(1.0, rect.width() - 1), max(1.0, rect.height() - 1)),
                                       QColor(int(rgb[0]), int(rgb[1]), int(rgb[2])))
                            p.fillRect(QRectF(rect.right() - 1, rect.y(), 1, rect.height()), seam)
                            p.fillRect(QRectF(rect.x(), rect.bottom() - 1, rect.width(), 1), seam)
                    else:
                        p.setPen(QPen(accent, 1))
                        p.setBrush(Qt.BrushStyle.NoBrush)
                        p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
                y += cell_h

            p.setPen(muted)
            font = QFont(self.font())
            font.setPointSize(7)
            font.setBold(False)
            p.setFont(font)
            summary = f"{chrome.upper()}  ·  {self._cols} {i18n.tr('列')} × {self._rows} {i18n.tr('行')}"
            p.drawText(QRectF(inner_x, outer.height() - 16, inner_w, 13), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, summary)
        finally:
            if p.isActive():
                p.end()
