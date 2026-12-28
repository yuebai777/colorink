"""Color history widget: a themed grid showing recently used colors.

The widget is hosted inside the same vertical strip as the gradient sliders
and shares their order mechanism, so users can reorder it among the slider
groups from the settings sidebar (just like RGB / HSV / LAB / OKLab / OKLCh).

Design notes
------------
The color cells are positioned *absolutely* (no QLayout) rather than in a
QGridLayout. Recreating a QGridLayout while a QApplication is alive is a
known cause of C++-side access violations in PyQt6 (the old layout's
backing object is destroyed underneath Python references). Absolute
positioning lets us rebuild the grid arbitrarily without ever touching a
layout object — we just `move()` each cell and toggle its visibility.

Theme contract
--------------
MainWindow resolves the active theme (auto/CSP-matched or gray/white/black)
and pushes the three palette colors down via `apply_theme`:

    bg           — the central widget background (the body color)
    border_color — the window frame border color, used as the panel outline
    text         — the foreground text color (for the empty-state hint)

The widget paints its own background + 1px border, so it visually belongs
to the surrounding chrome regardless of which theme is active.

Recording contract
------------------
* `record(r, g, b)` is called by MainWindow whenever a drag finishes
  (slider released, wheel released, lab square released). A color already
  present in the history is promoted to the first cell instead of being
  duplicated; only genuinely new colors are appended (capped by capacity).
* `color_picked` is emitted back to MainWindow when the user clicks a
  swatch; MainWindow loads that color into the active slot.

Persistence
-----------
The color list is mirrored to config so it survives restarts. The maximum
in-memory list is `cols * rows`; older entries are dropped FIFO.
"""

from PyQt6.QtCore import QPoint, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QCursor, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QMenu, QWidget

# Maximum grid extent. The settings sidebar caps the configuration at these
# values (cols ≤ 24, rows ≤ 48). The cell pool grows lazily by row so default
# startup stays lightweight while supporting tall history grids.
MAX_COLS = 24
MAX_ROWS = 48
_HALF = 0.5  # sub-pixel offset for crisp 1px borders
_SEAM = QColor(127, 127, 127)  # the 1px grey line between swatches


def _to_int(v):
    """Coerce a QColor.value-style float to a clamped int in 0..255."""
    if v is None:
        return 0
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0
    return max(0, min(255, int(round(f))))


class _SwatchCell(QWidget):
    """A single clickable color tile. Owns its paintEvent and click dispatch.

    States
    ------
    _hovered  — mouse is inside the cell → blue outline
    _selected — this cell holds the "active" color → red/white dashed frame
                (hover takes visual priority over select so the user can see
                the blue feedback on hover even when selected)
    """

    clicked = pyqtSignal(QColor)
    # Emitted with the cell on hover enter (non-empty cells only) and with
    # None on hover leave, so the container can restore neighbor seams.
    hover_changed = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._color = QColor(0, 0, 0, 0)  # transparent → "empty"
        self._selected = False
        self._hovered = False
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(20, 20)
        self.setVisible(False)

    @property
    def color(self):
        return self._color

    def set_color(self, color):
        new_color = QColor(color) if color is not None else QColor(0, 0, 0, 0)
        if new_color == self._color:
            return
        self._color = new_color
        self.update()

    def clear(self):
        self._color = QColor(0, 0, 0, 0)
        self.update()

    def is_empty(self):
        return self._color.alpha() == 0

    def set_selected(self, sel):
        if self._selected != sel:
            self._selected = sel
            self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        if not self.is_empty():
            self.hover_changed.emit(self)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        if not self.is_empty():
            self.hover_changed.emit(None)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.is_empty():
            self.clicked.emit(QColor(self._color))
        elif event.button() == Qt.MouseButton.RightButton and not self.is_empty():
            self._show_color_context_menu()
        event.accept()

    def _show_color_context_menu(self):
        """Show a right-click context menu to copy RGB/HEX or add to a color group."""
        from ui.color_context_menu import populate_add_to_group_menu

        menu = QMenu()
        color = self._color
        r, g, b = color.red(), color.green(), color.blue()

        menu.addAction(f"Copy RGB: rgb({r}, {g}, {b})",
                       lambda r=r, g=g, b=b: (cb := QApplication.clipboard()) is not None and cb.setText(f"rgb({r}, {g}, {b})"))
        menu.addAction(f"Copy HEX: #{r:02X}{g:02X}{b:02X}",
                       lambda r=r, g=g, b=b: (cb := QApplication.clipboard()) is not None and cb.setText(f"#{r:02X}{g:02X}{b:02X}"))

        owner = self.parentWidget()
        host = getattr(owner, "menu_host", None)
        if host is None and owner is not None:
            host = owner.window()
        populate_add_to_group_menu(menu, host, color)

        menu.exec(QCursor.pos())

    def sizeHint(self):
        return QSize(self.width(), self.height())

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            # No antialiasing: plain squares should stay pixel-crisp.
            dpr = self.devicePixelRatioF()
            if dpr <= 0:
                dpr = 1.0
            painter.scale(1.0 / dpr, 1.0 / dpr)

            if not self.is_empty():
                # Paint in *device* pixels: scale the painter down by 1/DPR
                # so every coordinate below is one physical pixel. The seam
                # is then always exactly 1 physical pixel wide, whatever the
                # display scaling factor is (100%, 125%, 150%, ...).
                #
                # The cell's on-screen footprint is decided by Qt, which
                # rounds the *window-relative* logical position of the cell
                # (not its parent-relative pos()) once by dpr. On fractional
                # scaling (125%, 150%, 175%, ...) the parent's own offset
                # carries a fractional device-pixel remainder, so rounding
                # self.pos() alone can disagree with Qt by 1 device pixel
                # and leave an unpainted 1px sliver of panel background
                # between rows. Rounding the window-relative origin instead
                # reproduces Qt's exact device footprint.
                origin = self.mapTo(self.window(), QPoint(0, 0))
                w, h = self.width(), self.height()

                def dev_edge(v):
                    return int(v * dpr + 0.5)  # qRound, same as Qt's widget rounding

                dev_w = max(1, dev_edge(origin.x() + w) - dev_edge(origin.x()))
                dev_h = max(1, dev_edge(origin.y() + h) - dev_edge(origin.y()))

                # 1) Colour fill spanning the cell, leaving the last
                #    row/column for the seam.
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(QColor(self._color.rgb())))
                painter.drawRect(QRectF(0, 0, dev_w - 1, dev_h - 1))

                # 2) 1 physical-pixel gray seam on the right + bottom edges.
                #    Adjacent swatches share these lines, so the seam between
                #    two colors is always exactly 1px on screen.
                painter.setBrush(QBrush(_SEAM))
                painter.drawRect(QRectF(dev_w - 1, 0, 1, dev_h))  # right edge
                painter.drawRect(QRectF(0, dev_h - 1, dev_w, 1))  # bottom edge
        finally:
            painter.end()


class _HoverOverlay(QWidget):
    """Transparent overlay that paints selection/hover frames above cells.

    This replaces the previous "distribute small blue rects to neighbouring
    cells" approach.  The overlay sits above every swatch, ignores mouse
    events, and draws a single crisp frame around the selected/hovered cell.
    Because it paints on top of the whole grid it can cover the 1px seams
    between cells without any per-cell piece bookkeeping.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def paintEvent(self, event):
        parent = self.parentWidget()
        if parent is None:
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            dpr = self.devicePixelRatioF()
            if dpr <= 0:
                dpr = 1.0
            painter.scale(1.0 / dpr, 1.0 / dpr)

            def dev_edge(v):
                return int(v * dpr + 0.5)  # qRound, same as Qt's widget rounding

            # Selected red frame (2 device px).
            sel_idx = getattr(parent, "_selected_index", -1)
            if sel_idx >= 0:
                cells = parent._visible_cells()
                if sel_idx < len(cells):
                    self._draw_frame(painter, parent, cells[sel_idx], dev_edge,
                                     QColor(220, 40, 40), 2)

            # Hover blue frame (2 device px) — drawn after red so it takes
            # visual priority when the hovered cell is also selected.
            hovered = getattr(parent, "_hovered_cell", None)
            if hovered is not None and not hovered.isHidden():
                self._draw_frame(painter, parent, hovered, dev_edge,
                                 QColor(55, 88, 255), 2)
        finally:
            painter.end()

    def _draw_frame(self, painter, parent, cell, dev_edge, color, width):
        """Draw a square frame of *width* device pixels around *cell*.

        Coordinates are converted to overlay-local device pixels so the
        frame aligns exactly with the visual colour tile (including any
        spare-column strip to its left and the 1px seams on all four sides)
        regardless of where the history widget sits inside the window.
        """
        win = self.window()
        cell_origin = cell.mapTo(win, QPoint(0, 0))
        overlay_origin = self.mapTo(win, QPoint(0, 0))
        ox0 = dev_edge(overlay_origin.x())
        oy0 = dev_edge(overlay_origin.y())

        color_x0 = dev_edge(cell_origin.x()) - ox0
        color_y0 = dev_edge(cell_origin.y()) - oy0
        x1 = dev_edge(cell_origin.x() + cell.width()) - ox0
        y1 = dev_edge(cell_origin.y() + cell.height()) - oy0

        # Locate (r, c) in the visible grid so we include any 1px spare strip
        # painted with this cell's colour immediately to its left.
        cols = getattr(parent, "_cols", 0)
        spare = getattr(parent, "_spare", 0)
        gap = getattr(parent, "_gap", 0)
        cells = getattr(parent, "_cells", ())
        visible = parent._visible_cells() if hasattr(parent, "_visible_cells") else []
        try:
            vis_idx = visible.index(cell)
        except ValueError:
            vis_idx = -1

        if vis_idx >= 0 and cols > 0:
            r = vis_idx // cols
            c = vis_idx % cols
            if c > 0 and (c - 1) < spare and gap == 0:
                left_idx = r * MAX_COLS + (c - 1)
                if left_idx < len(cells):
                    left_cell = cells[left_idx]
                    left_origin = left_cell.mapTo(win, QPoint(0, 0))
                    color_x0 = dev_edge(left_origin.x() + left_cell.width()) - ox0

        # Cover the 1px left/top seam (or border) just like x1/y1 cover the
        # 1px right/bottom seam inside the cell.
        x0 = max(0, color_x0 - 1)
        y0 = max(0, color_y0 - 1)
        dw = max(1, x1 - x0)
        dh = max(1, y1 - y0)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(color))
        if width == 1:
            painter.drawRect(QRectF(x0, y0, dw, 1))
            painter.drawRect(QRectF(x0, y1 - 1, dw, 1))
            painter.drawRect(QRectF(x0, y0, 1, dh))
            painter.drawRect(QRectF(x1 - 1, y0, 1, dh))
        else:
            painter.drawRect(QRectF(x0, y0, dw, width))
            painter.drawRect(QRectF(x0, y1 - width, dw, width))
            painter.drawRect(QRectF(x0, y0, width, dh))
            painter.drawRect(QRectF(x1 - width, y0, width, dh))


class ColorHistoryWidget(QWidget):
    """Container that lays color swatches out in a grid and matches the
    active background/border theme.

    Public API
    ----------
    * `apply_theme(bg, border_color, text)` — push palette colors from MainWindow
    * `configure(cols, rows, swatch_size)`    — rebuild the grid geometry
    * `set_colors(list[QColor])`             — bulk-load colors (used by init)
    * `record(r, g, b)`                       — append a color, returns the
                                               updated list so MainWindow
                                               can persist it
    * `color_picked` signal                   — emitted with a QColor when the
                                               user clicks a swatch
    """

    color_picked = pyqtSignal(QColor)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ColorHistoryWidget")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)
        # Theme colors — pushed by MainWindow. Defaults match the gray theme
        # so the widget looks reasonable before apply_theme runs.
        self._bg = QColor(178, 178, 178)
        self._border = QColor(120, 120, 120)
        self._text = QColor(34, 34, 34)
        self._cols = 8
        self._rows = 2
        self._swatch_size = 18
        self._gap = 0
        self._pad = 1
        self._left_pad = 1  # updated by _relayout after centring
        self._colors = []  # list[QColor]
        self._selected_index = -1  # index into visible cells (-1 = none)
        # Cell pool sized to MAX_COLS * MAX_ROWS; never grown. configure()
        # just repositions and toggles visibility on this pool. Avoids the
        # Qt/PyQt6 C++-side crash you get when deleting/recreating layout items.
        self._cells = []
        self._hovered_cell = None  # cell whose blue hover frame is showing
        self._init_pool()
        self._overlay = _HoverOverlay(self)
        self._relayout()

    # ───────────────────────── public configuration ─────────────────────────

    def apply_theme(self, bg, border_color, text):
        self._bg = QColor(bg) if not isinstance(bg, QColor) else QColor(bg)
        self._border = (QColor(border_color) if not isinstance(border_color, QColor)
                        else QColor(border_color))
        self._text = QColor(text) if not isinstance(text, QColor) else QColor(text)
        self.update()

    def configure(self, cols, rows, swatch_size=None):
        """Apply new columns/rows. The cell size is auto-derived from the
        widget width (see _relayout) so that the grid always spans the full
        width of the parent. The `swatch_size` argument is accepted for API
        compatibility but ignored — width drives the cell size now."""
        cols = max(1, min(MAX_COLS, int(cols)))
        rows = max(1, min(MAX_ROWS, int(rows)))
        if cols == self._cols and rows == self._rows:
            # Same grid: nothing to rebuild. The theme pass calls this on every
            # resize event, and going through with it dropped the user's
            # selected swatch (_selected_index = -1) mid-drag. Width changes
            # are already handled by this widget's own resizeEvent.
            return
        self._cols = cols
        self._rows = rows
        capacity = cols * rows
        if len(self._colors) > capacity:
            self._colors = self._colors[-capacity:]
        self._selected_index = -1  # selection invalidated by shape change
        self._relayout()

    def set_colors(self, colors):
        """Bulk-load a list of QColor objects (values clipped to capacity)."""
        capacity = self._cols * self._rows
        cleaned = []
        for c in colors:
            if c is None:
                continue
            qc = QColor(c) if not isinstance(c, QColor) else QColor(c)
            if qc.isValid() and qc.alpha() > 0:
                cleaned.append(qc)
        self._colors = cleaned[-capacity:]
        self._selected_index = -1
        self._refill_cells()

    def record(self, r, g, b):
        """Record (r, g, b) into the history, moving a color that is already
        present to the front (first cell) instead of duplicating it.

        * If the color is already in the history anywhere, it is moved to the
          front ("first cell"); the list does NOT grow — no duplicate is added.
        * Only genuinely new colors are appended (and capped to the grid
          capacity, dropping the oldest FIFO).
        The recorded color becomes the selected one, visible as the *first*
        cell. Returns the updated color list so the caller can persist it."""
        r_i, g_i, b_i = _to_int(r), _to_int(g), _to_int(b)
        new_color = QColor(r_i, g_i, b_i)
        for c in self._colors:
            if c == new_color:
                # Already exists → promote to front (end of _colors = newest),
                # unchanged length.
                return list(self._apply_selection_by_color(c))
        self._colors.append(new_color)
        capacity = self._cols * self._rows
        if len(self._colors) > capacity:
            self._colors = self._colors[-capacity:]
        # Newest color is now the first visible cell → mark it selected
        self._apply_selection_by_color(new_color)
        return list(self._colors)

    def clear(self):
        self._colors = []
        self._selected_index = -1
        self._refill_cells()

    # ────────────────────────────── pool setup ──────────────────────────────

    def _init_pool(self):
        """Allocate initial rows lazily; further rows grow on demand."""
        self._allocated_rows = 0
        self._ensure_rows(self._rows)

    def _ensure_rows(self, needed_rows: int) -> None:
        target = min(MAX_ROWS, max(self._allocated_rows, int(needed_rows)))
        while self._allocated_rows < target:
            for _c in range(MAX_COLS):
                cell = _SwatchCell(self)
                cell.setFixedSize(self._swatch_size, self._swatch_size)
                cell.clicked.connect(self.color_picked)
                cell.hover_changed.connect(self._on_cell_hovered)
                self._cells.append(cell)
            self._allocated_rows += 1

    def _on_cell_hovered(self, cell):
        """Track the hovered cell and repaint the overlay frame."""
        if cell is None and self.isVisible():
            local_pos = self.mapFromGlobal(QCursor.pos())
            spare_cell = self._spare_strip_cell_at(local_pos)
            if spare_cell is not None:
                cell = spare_cell
        self._hovered_cell = cell
        if hasattr(self, "_overlay"):
            self._overlay.update()

    def _spare_strip_cell_at(self, pos: QPoint):
        """Return the right-hand ``_SwatchCell`` if *pos* falls on its 1px
        left spare strip (which is painted with that cell's colour)."""
        col_x = getattr(self, "_column_x", None)
        spare = getattr(self, "_spare", 0)
        if not col_x or spare <= 0 or self._gap != 0:
            return None
        px, py = pos.x(), pos.y()
        swatch = self._swatch_size
        for r in range(self._rows):
            y0 = self._pad + r * (swatch + self._gap)
            if not (y0 <= py < y0 + swatch):
                continue
            for c in range(1, min(self._cols, spare + 1)):
                strip_x = self._left_pad + col_x[c - 1] + swatch
                if strip_x <= px < self._left_pad + col_x[c]:
                    idx = r * MAX_COLS + c
                    if idx < len(self._cells):
                        cell = self._cells[idx]
                        if not cell.isHidden() and not cell.is_empty():
                            return cell
        return None

    def mouseMoveEvent(self, event):
        cell = self._spare_strip_cell_at(event.position().toPoint())
        if cell is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            if self._hovered_cell is not cell:
                self._hovered_cell = cell
                if hasattr(self, "_overlay"):
                    self._overlay.update()
        else:
            self.unsetCursor()
            if self._hovered_cell is not None and not self._hovered_cell.underMouse():
                self._hovered_cell = None
                if hasattr(self, "_overlay"):
                    self._overlay.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.unsetCursor()
        if self._hovered_cell is not None:
            self._hovered_cell = None
            if hasattr(self, "_overlay"):
                self._overlay.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        cell = self._spare_strip_cell_at(event.position().toPoint())
        if cell is not None and not cell.is_empty():
            if event.button() == Qt.MouseButton.LeftButton:
                cell.clicked.emit(QColor(cell.color))
            elif event.button() == Qt.MouseButton.RightButton:
                cell._show_color_context_menu()
            event.accept()
            return
        super().mousePressEvent(event)

    def _relayout(self):
        """Reposition + resize + show/hide cells to fill the *current* width.

        We never tear down a QLayout (QGridLayout rebuild is a known PyQt6 C++
        -side crash). Cell size is derived from the parent-given width so the
        grid spans the full horizontal space of whatever container hosts us
        — typically the sliders vertical strip, which tracks the window
        width. The widget's own height is then derived from the computed
        cell size × rows, and reported back via setFixedHeight so the parent
        layout knows how tall we need to be."""
        cols = self._cols
        rows = self._rows
        gap = self._gap
        pad = self._pad

        # Inner width available for cells: total width minus the 2px border
        # pair and the 2*pad. Until the first layout pass width() can be 0; in
        # that case fall back to a min cell size of 8 so we don't divide by
        # ~0 — the real width arrives via the first resizeEvent shortly after.
        width = self.width()
        # Net space for the cells *after* accounting for the (cols-1) gaps.
        inner_cells = width - 2 * pad - 2
        if cols > 1:
            inner_cells -= (cols - 1) * gap
        swatch = max(8, inner_cells // cols) if cols > 0 else 8
        self._swatch_size = swatch

        # Pixels that do not divide evenly across the columns. Parking them in
        # the side margin (what centring did) makes that margin creep 1px per
        # pixel of width and then snap back several px each time the cell size
        # steps — the whole grid visibly twitches sideways while the window is
        # resized. Spread them one-per-gap instead: cells stay square, the
        # margin stays put, and the grid always spans the full width.
        spare = max(0, inner_cells - swatch * cols) if cols > 0 else 0
        spare = min(spare, max(0, cols - 1))
        self._spare = spare
        column_x = []
        offset = 0
        for c in range(cols):
            column_x.append(offset)
            offset += swatch + gap + (1 if c < spare else 0)
        self._column_x = column_x

        # Centre whatever is still left over (only when the widget is wider
        # than the grid can use), so left and right margins stay identical.
        total_used_w = cols * swatch + (cols - 1) * gap + spare
        left_pad = max(pad, (self.width() - 1 - total_used_w) // 2)
        self._left_pad = left_pad

        self._ensure_rows(rows)
        for r in range(self._allocated_rows):
            for c in range(MAX_COLS):
                idx = r * MAX_COLS + c
                if idx >= len(self._cells):
                    continue
                cell = self._cells[idx]
                visible = (r < rows and c < cols)
                if visible:
                    cell.setFixedSize(swatch, swatch)
                    cell.move(left_pad + column_x[c], pad + r * (swatch + gap))
                    cell.show()
                else:
                    cell.hide()

        # Height is ours to dictate (rows × swatch + padding + border).
        # Width is the parent's call — we only set a minimum so the parent
        # doesn't squeeze us below what cols×8 need to render sanely.
        total_h = pad * 2 + rows * swatch + (rows - 1) * gap + 2
        min_w = pad * 2 + cols * 8 + (cols - 1) * gap + 2
        self.setFixedHeight(max(20, total_h))
        self.setMinimumWidth(max(20, min_w))
        self.updateGeometry()
        self.update()
        # Repaint the cells with the new (possibly clipped) color set
        self._refill_cells()
        # Keep the overlay sized/raised above the cells after any geometry change.
        self._overlay.setGeometry(self.rect())
        self._overlay.raise_()
        self._overlay.update()

    def resizeEvent(self, event):
        """Widget width changed (parent layout reflowed, or window resized)
        → recompute the swatch size to fill it. Bubbling up to the parent
        keeps the grid visually anchored to the window width."""
        super().resizeEvent(event)
        self._relayout()

    def _refill_cells(self):
        """Push self._colors into the visible cells, **newest first**
        (top-left cell = most recent). Also re-applies the selection flag
        on the cell at `_selected_index`."""
        visible = self._visible_cells()
        n_colors = len(self._colors)
        for i, cell in enumerate(visible):
            if i < n_colors:
                # newest = colors[-1] → fills cell 0; colors[-2] → cell 1; ...
                idx = n_colors - 1 - i
                cell.set_color(self._colors[idx])
            else:
                cell.clear()
            cell.set_selected(i == self._selected_index)
        if hasattr(self, "_overlay"):
            self._overlay.update()

    def _visible_cells(self):
        """Return the pool cells that are currently shown, in row-major order."""
        result = []
        for r in range(self._rows):
            for c in range(self._cols):
                idx = r * MAX_COLS + c
                if idx < len(self._cells):
                    result.append(self._cells[idx])
        return result

    def _apply_selection_by_color(self, color):
        """Find the visible cell holding `color` and mark it selected.
        The color is moved to the end of `_colors` (= newest) so it
        appears in the first cell. Returns the updated color list."""
        # Reorder: remove the clicked color from its current position and
        # append it to the end so it becomes the "newest" (cell 0).
        for i, c in enumerate(self._colors):
            if c == color:
                self._colors.pop(i)
                self._colors.append(c)
                break
        self._refill_cells()
        # Mark cell 0 (the now-newest) as selected
        visible = self._visible_cells()
        for i, cell in enumerate(visible):
            cell.set_selected(i == 0)
        self._selected_index = 0
        if hasattr(self, "_overlay"):
            self._overlay.update()
        return list(self._colors)

    def newest_color(self):
        """Return the most recently recorded QColor (cell 0), or None if empty."""
        if not self._colors:
            return None
        return QColor(self._colors[-1])

    def select_in_place(self, color) -> bool:
        """Highlight the visible cell matching *color* WITHOUT reordering.

        Used in SAI2-style stroke-commit mode so browsing history swatches or
        adjusting uncommitted colors never shuffles the grid until a stroke
        actually commits the color. Passing ``None`` (or an unrecorded color)
        clears the selection frame.
        """
        target = None
        if color is not None:
            qc = QColor(color) if not isinstance(color, QColor) else QColor(color)
            if qc.isValid():
                target = qc
        visible = self._visible_cells()
        matched = -1
        if target is not None:
            for i, cell in enumerate(visible):
                c = cell.color
                if c is not None and c == target:
                    matched = i
                    break
        if matched == self._selected_index:
            return matched >= 0
        for i, cell in enumerate(visible):
            cell.set_selected(i == matched)
        self._selected_index = matched
        if hasattr(self, "_overlay"):
            self._overlay.update()
        return matched >= 0

    def mark_selected(self, color: QColor):
        """Called by MainWindow when the user clicks a history swatch.

        The contract is explicit: *color* must already be a ``QColor``.
        MainWindow is responsible for converting its internal ``Color``
        model to ``QColor`` before calling this method.  Keeping one input
        type avoids a hidden fallback path.
        """
        return self._apply_selection_by_color(QColor(color))

    # ─────────────────────────── painting + sizing ─────────────────────────

    def sizeHint(self):
        """Width: report the parent's width (we adapt to it). Height: the
        current rows × derived swatch size, so vertical layout planning works
        even before the first paint. _relayout keeps `_swatch_size` in sync
        with the actual widget width."""
        swatch = self._swatch_size if self._swatch_size > 0 else 8
        h = self._pad * 2 + self._rows * swatch + (self._rows - 1) * self._gap + 2
        return QSize(max(self.width(), 20), max(20, h))

    def minimumSizeHint(self):
        # We don't have a real minimum width beyond cols×8 + padding — the
        # parent layout is free to make us narrower if needed, _relayout
        # stays robust to a 0-width input.
        min_w = self._pad * 2 + self._cols * 8 + (self._cols - 1) * self._gap + 2
        swatch = 8
        min_h = self._pad * 2 + self._rows * swatch + (self._rows - 1) * self._gap + 2
        return QSize(max(20, min_w), max(20, min_h))

    def paintEvent(self, event):
        """Draw the themed panel background + 1px outline. Drawing the panel
        ourselves (rather than via stylesheet border) gives precise control
        over how swatches align with the border."""
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            rect = self.rect().adjusted(0, 0, -1, -1)

            # Body
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(self._bg))
            painter.drawRect(rect)

            # Spare pixels that _relayout distributed one-per-column-gap. The
            # cell already paints a 1px gray seam on its own right edge, so an
            # extra +1px gap would render as seam + background = a visible 2px
            # gap between some swatches. Paint that strip with the RIGHT
            # neighbour's colour instead: the separating line stays the cell's
            # own 1px seam everywhere, while the grid still spans the width
            # (and the square-cell / no-twitch invariants are untouched).
            col_x = getattr(self, "_column_x", None)
            spare = getattr(self, "_spare", 0)
            n_colors = len(self._colors)
            if col_x and spare > 0 and n_colors:
                dpr = self.devicePixelRatioF()
                if dpr <= 0:
                    dpr = 1.0

                def dev_edge(v):
                    return int(v * dpr + 0.5)

                win = self.window()
                panel_origin = self.mapTo(win, QPoint(0, 0))
                px0 = dev_edge(panel_origin.x())
                py0 = dev_edge(panel_origin.y())

                painter.save()
                painter.scale(1.0 / dpr, 1.0 / dpr)
                painter.setPen(Qt.PenStyle.NoPen)
                for r in range(self._rows):
                    for c in range(1, self._cols):
                        if c - 1 >= spare:
                            continue
                        right_idx = r * self._cols + c
                        if 0 <= right_idx < n_colors:
                            right = self._colors[n_colors - 1 - right_idx]
                            left_cell = self._cells[r * MAX_COLS + (c - 1)]
                            right_cell = self._cells[r * MAX_COLS + c]
                            left_origin = left_cell.mapTo(win, QPoint(0, 0))
                            right_origin = right_cell.mapTo(win, QPoint(0, 0))
                            gx0 = dev_edge(left_origin.x() + left_cell.width()) - px0
                            gx1 = dev_edge(right_origin.x()) - px0
                            gy0 = dev_edge(right_origin.y()) - py0
                            gy1 = dev_edge(right_origin.y() + right_cell.height()) - py0
                            gw = max(0, gx1 - gx0)
                            gh = max(0, gy1 - gy0)
                            if gw > 0 and gh > 0:
                                # Fill the spare strip with the right neighbour's
                                # colour, but keep the last device row grey so the
                                # horizontal seam stays continuous across the
                                # strip (otherwise the row seam has a 1px notch).
                                color_h = max(1, gh - 1)
                                painter.setBrush(QColor(right.rgb()))
                                painter.drawRect(QRectF(gx0, gy0, gw, color_h))
                                painter.setBrush(QBrush(_SEAM))
                                painter.drawRect(QRectF(gx0, gy1 - 1, gw, 1))
                painter.restore()

            # Border
            painter.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(self._border, 1.0)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawRect(QRectF(rect).adjusted(_HALF, _HALF, -_HALF, -_HALF))
        finally:
            painter.end()