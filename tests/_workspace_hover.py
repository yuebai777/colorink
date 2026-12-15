"""Local pointer events for workspace pages sharing an offscreen desktop."""

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QEnterEvent
from PyQt6.QtWidgets import QApplication


def show_workspace_page(page):
    # Show and lay out the page without the shared cursor entering a card on show.
    page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    page.show()
    QApplication.processEvents()


def enter_at_center(widget):
    # QTest.mouseMove can route Enter to an older, overlapping offscreen window.
    # Keep the hit test, but dispatch the event within this page only.
    window = widget.window()
    pos = QPointF(widget.rect().center())
    scene = widget.mapTo(window, pos)
    assert widget.isVisible() and widget.isEnabled()
    assert window.childAt(scene.toPoint()) is widget
    QApplication.sendEvent(widget, QEnterEvent(pos, scene, widget.mapToGlobal(pos)))
