"""Right-click color menu on the preview swatches.

The menu copies the swatch colour in several formats. RGB / HEX work from
the raw QColor; HSL / OKLCh / LAB are rendered from the unified Color model
so source-space precision survives (no RGB round-trip drift).

Kept in its own module (not ui/color_preview_box.py) because the preview
box is at its pure-LOC ceiling; this also makes the menu unit-testable
without rendering the swatch widget.
"""

from PyQt6.QtWidgets import QApplication, QMenu

from core import i18n
from ui.color_model import Color


def format_css_values(color: Color) -> dict[str, str]:
    """Return CSS strings for the precision formats of *color*."""
    h, l, s = color.hls  # Color.hls is (h, l, s); CSS hsl() is (h, s, l)
    L, C, h_oklch = color.oklch
    L_lab, a_lab, b_lab = color.lab
    return {
        "HSL": f"hsl({h:.1f}, {s:.1f}%, {l:.1f}%)",
        "OKLCh": f"oklch({L:.3f} {C:.4f} {h_oklch:.1f})",
        "LAB": f"lab({L_lab:.2f}% {a_lab:.2f} {b_lab:.2f})",
    }


def _copy_text(text: str):
    """Return a zero-arg closure that puts *text* on the clipboard."""
    def _do_copy():
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
    return _do_copy


def _coerce_source_values(parent, space, values):
    """Normalize per-slot source values to the tuple Color.from_space expects.

    MainWindow stores source values as dicts keyed by channel name
    (``{"h": ..., "s": ..., "v": ...}``), while Color.from_space wants an
    ordered tuple.  History/legacy code may also pass tuples/lists.
    """
    if not isinstance(values, dict):
        return values
    channels = (getattr(parent, "_SOURCE_CHANNELS", None) or {}).get(space)
    if not channels:
        return None
    try:
        return tuple(float(values[ch]) for ch in channels)
    except (KeyError, TypeError, ValueError):
        return None


def _resolve_color(owner, color) -> Color | None:
    """Best-effort precise Color for the clicked swatch.

    Prefers the active slot's current Color; otherwise rebuilds from the
    slot's remembered source coordinates. Returns None when no state is
    available (menu then shows RGB / HEX only).
    """
    parent = getattr(owner, "_parent", None)
    if parent is None:
        return None
    slot = None
    if getattr(owner, "fg_color", None) is color:
        slot = "fg"
    elif getattr(owner, "bg_color", None) is color:
        slot = "bg"
    if slot is None:
        return None

    cs = getattr(parent, "color_state", None)
    if cs is not None and getattr(parent, "active_slot", None) == slot:
        current = getattr(cs, "current", None)
        if current is not None:
            return current

    space = getattr(parent, f"_{slot}_source_space", None)
    values = getattr(parent, f"_{slot}_source_values", None)
    if space and values:
        coerced = _coerce_source_values(parent, space, values)
        if coerced is not None:
            try:
                return Color.from_space(space, coerced)
            except Exception:
                return None
    return None


def show_color_context_menu(owner, color) -> None:
    """Build and execute the copy menu for *color* at the current cursor.

    Mirrors ``ColorPreviewBox``'s right-click behaviour so every fg/bg swatch
    surface (the picker cluster and the standalone swatch bar) offers the
    same menu.
    """
    from PyQt6.QtGui import QCursor

    build_color_menu(owner, color).exec(QCursor.pos())


def _entry_with_source(color, parent, precise_color: Color | None) -> dict:
    r, g, b = color.red(), color.green(), color.blue()
    entry: dict = {"rgb": [r, g, b]}
    if precise_color is not None:
        space = getattr(precise_color, "source_space", None)
        values = getattr(precise_color, "source_values", None)
        if space and values is not None:
            try:
                entry["s"] = str(space)
                entry["v"] = [float(x) for x in values]
                return entry
            except (TypeError, ValueError):
                pass
    store = getattr(parent, "_color_source_store", None) or {}
    stored = store.get(f"#{r:02x}{g:02x}{b:02x}")
    if stored and stored.get("s") and isinstance(stored.get("v"), (list, tuple)):
        entry["s"] = stored["s"]
        entry["v"] = list(stored["v"])
    return entry


def populate_add_to_group_menu(menu: QMenu, host, color, *, precise_color: Color | None = None) -> None:
    """Append an 'Add to color group' submenu when *host* provides a store."""
    if host is None:
        return
    store = getattr(host, "color_groups_store", None)
    if store is None:
        return
    entry = _entry_with_source(color, host, precise_color)
    allow_dup = bool((getattr(host, "cfg", None) or {}).get("colorGroupsAllowDuplicates", False))

    menu.addSeparator()
    sub = menu.addMenu(i18n.tr("添加到颜色组"))
    groups = store.groups
    for grp in groups:
        gid = grp["id"]
        sub.addAction(
            grp["name"],
            lambda gid=gid, e=dict(entry): store.add_color(gid, e, allow_duplicates=allow_dup),
        )
    if groups:
        sub.addSeparator()
    sub.addAction(
        i18n.tr("新建颜色组并添加…"),
        lambda e=dict(entry): store.create_group_with_colors(None, [e]),
    )


def build_color_menu(owner, color) -> QMenu:
    """Build the right-click copy menu for a swatch colour.

    ``owner`` is the widget that owns the menu (used as parent and to reach
    the main window for the precise Color state). Caller execs the menu.
    """
    menu = QMenu(owner)
    r, g, b = color.red(), color.green(), color.blue()

    menu.addAction(
        f"{i18n.tr('复制 RGB')}: rgb({r}, {g}, {b})",
        _copy_text(f"rgb({r}, {g}, {b})"),
    )
    menu.addAction(
        f"{i18n.tr('复制 HEX')}: #{r:02X}{g:02X}{b:02X}",
        _copy_text(f"#{r:02X}{g:02X}{b:02X}"),
    )

    color_obj = _resolve_color(owner, color)
    if color_obj is not None:
        for label, value in format_css_values(color_obj).items():
            menu.addAction(
                f"{i18n.tr(f'复制 {label}')}: {value}",
                _copy_text(value),
            )
    populate_add_to_group_menu(menu, getattr(owner, "_parent", None), color, precise_color=color_obj)
    return menu
