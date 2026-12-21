"""Standalone LAB/OKLab pages, separate from the LAB views inside wheels."""

from PyQt6 import sip
from PyQt6.QtWidgets import QWidget

from ui.panels import registry


def offers_picker_tabs(wheels, planes, others):
    """A lone LAB copy has no tabs. A pair or mixed float can switch pages."""
    return bool(wheels or (planes and (others or len(planes) > 1)))


def _live(page) -> bool:
    return page is not None and not (isinstance(page, QWidget) and sip.isdeleted(page))


def docked_lab_page(owner, pid, *, create=True) -> QWidget | None:
    """Get the dock's own canvas. Layout probes can pass create=False."""
    if not registry.is_lab_panel(pid):
        return None
    pages = getattr(owner, "_docked_lab_pages", None)
    page = pages.get(pid) if pages is not None else None
    if _live(page):
        return page
    if not create:
        return None

    from ui.lab_float import FloatingLabPage

    if pages is None:
        pages = owner._docked_lab_pages = {}
    parent = owner if isinstance(owner, QWidget) else None
    page = FloatingLabPage(owner, parent, pid=pid, floating=False)
    page.hide()  # Only the mounting host decides when to show it.
    pages[pid] = page

    # PanelHost can park a widget parentless, or destroy it along with a
    # whole dock. Neither path should leak a window or leave a dead wrapper.
    if parent is not None:
        parent.destroyed.connect(page.deleteLater)
    identity = id(page)

    def forget():
        if id(pages.get(pid)) == identity:
            pages.pop(pid)

    page.destroyed.connect(forget)
    return page


def docked_lab_pages(owner) -> tuple:
    """Snapshot existing dock pages, including parked tabs; never create one."""
    pages = getattr(owner, "_docked_lab_pages", None) or {}
    return tuple(page for page in pages.values() if _live(page))


def sync_lab_color(owner, page=None, *, rgb_float=None, oklab=None, lab=None) -> None:
    """Restore a plane and its L bar without emitting a pick or rounding to RGB8.

    With no page this targets the primary view. A live projection can pass
    its coordinates directly; newly opened tabs use the current snapshot.
    """
    if page is None:
        page = owner
    square = getattr(page, "lab_square", None)
    if square is None:
        return
    if rgb_float is None:
        color = getattr(getattr(owner, "color_state", None), "current", None)
        if color is not None:
            rgb_float, oklab = color.rgb_float, color.oklab
            lab = getattr(color, "lab", None)
        else:
            rgb_float = getattr(owner, "current_rgb", None)
    # Showing a tab or changing the renderer must not turn a selected
    # harmony dot into a new anchor. Compare native values before the RGB
    # round trip, allowing only floating-point noise from polar conversion.
    is_oklab = getattr(square, "render_mode", None) == "oklab"
    native = oklab if is_oklab else lab
    unchanged = (native is not None and getattr(square, "shape", None) == "disc"
                 and all(abs(a - b) < 1e-9 for a, b in zip(square.native_color_values()[1], native)))
    if not unchanged:
        if oklab is not None and is_oklab:
            square.set_oklab(*oklab, block_signals=True)
        elif rgb_float is not None:
            square.set_color(*rgb_float, block_signals=True)
        else:
            return
    slider = getattr(page, "lab_slider", None)
    if slider is not None:
        slider.set_lightness(square.L)


def sync_docked_lab_settings(owner) -> None:
    """Refresh the planes without applying floating titles to the main window."""
    for page in docked_lab_pages(owner):
        page.sync_lab_settings()
        page._sync_lab_from_owner()
        page.sync_from_owner()


def floating_lab_pages(owner) -> tuple:
    """Snapshot each page once, including owners with only the legacy alias."""
    pages = getattr(owner, "_floating_lab_pages", None) or {}
    alias = getattr(owner, "_floating_lab_page", None)
    unique = {id(page): page for page in (*pages.values(), alias) if _live(page)}
    return tuple(unique.values())


def standalone_lab_pages(owner) -> tuple:
    """A dock and a float with the same panel id are distinct colour targets."""
    return floating_lab_pages(owner) + docked_lab_pages(owner)


def _lab_drags(pages) -> tuple:
    """Active controls, snapshotted before a release can change the pages."""
    active = []
    for page in pages:
        try:
            for attr in ("lab_square", "lab_slider"):
                control = getattr(page, attr, None)
                if getattr(control, "dragging", False):
                    active.append(control)
        except RuntimeError:  # a Qt page was retired during the interaction
            continue
    return tuple(active)


def floating_lab_drags(owner) -> tuple:
    return _lab_drags(floating_lab_pages(owner))


def standalone_lab_drags(owner) -> tuple:
    return _lab_drags(standalone_lab_pages(owner))
