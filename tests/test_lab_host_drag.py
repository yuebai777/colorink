"""LAB and OKLab in the main column: native grips vs deferred library drops."""

from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt
from PyQt6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtWidgets import QLabel, QToolButton, QWidget

from ui.panels import rearrange, registry, tree
from ui.panels.drag import PANEL_MIME, PanelFrame, library_drag
from ui.panels.floating import FloatingPanelWindow
from ui.panels.host import PanelHost
from ui.wheel_grip import WheelGripBar
from ui.window.lab_pages import docked_lab_page

from .test_ringless_preview_support import qapp  # noqa: F401

LAB, OKLAB = registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID
HISTORY, WHEEL = registry.HISTORY, 'wheel.rgb'


@pytest.fixture
def main(qapp):  # noqa: F811
    owner = QWidget()
    owner.resize(720, 600)
    owner.workspace_customize = Mock()
    owner.workspace_hide = Mock()
    owner.workspace_editor = QWidget(owner)
    owner.wheel_grip_bar = WheelGripBar(LAB, 'LAB', owner)
    owner.pages = {pid: QLabel(pid, owner) for pid in (HISTORY, WHEEL, LAB, OKLAB)}
    for pid, page in owner.pages.items():
        if pid != HISTORY:
            page.setFixedHeight(160)
        page.hide()
    host = owner.panel_host = PanelHost(owner.pages.get, owner)
    host.setGeometry(0, 24, 350, 540)
    host.set_drag_enabled(True)
    host.set_allow_external_drops(True)
    host.set_tree(tree.Leaf(HISTORY))
    owner.show()
    qapp.processEvents()
    yield owner
    owner.hide()
    owner.deleteLater()
    qapp.sendPostedEvents(owner, QEvent.Type.DeferredDelete)


def _bottom(host):
    page = host.widget_for(HISTORY)
    return page.mapTo(host, QPoint(page.width() // 2, page.height() - 1))


def _drag(host, pid, pos, source=None, *, accept=True):
    mime = QMimeData()
    mime.setData(PANEL_MIME, pid.encode())
    args = Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    for event, handler in ((QDragEnterEvent(pos, *args), host.dragEnterEvent),
                           (QDragMoveEvent(pos, *args), host.dragMoveEvent),
                           (QDropEvent(QPointF(pos), *args), host.dropEvent)):
        # Qt fills in the source only during a platform QDrag.exec().
        event.source = lambda: source
        handler(event)
        assert event.isAccepted() == accept, type(event)
        if event.type() == QEvent.Type.DragMove:
            assert (host.drop_hint_rect() is not None) == accept
    assert host.drop_hint_rect() is None


@pytest.mark.parametrize('pid', [LAB, OKLAB])
def test_library_records_below_history_without_moving_the_page(main, pid):
    host = main.panel_host
    with library_drag(pid, (host,)) as pending:
        _drag(host, pid, _bottom(host), main.workspace_editor)
        assert pending.host_drop == (host, HISTORY, rearrange.BOTTOM)
        assert host.layout_ids() == (HISTORY,)
        assert main.pages[pid].parentWidget() is main


@pytest.mark.parametrize('pid, target', [(LAB, WHEEL), (WHEEL, OKLAB), (OKLAB, LAB)])
def test_library_canvas_center_stacks_and_edge_tiles(main, pid, target):
    host = main.panel_host
    host.set_tree(tree.Leaf(target))
    host.set_allow_tab_drops(True)
    host.layout().activate()
    page = host.widget_for(target)
    pos = page.mapTo(host, page.rect().center())
    edge = page.mapTo(host, QPoint(page.width() - 1, page.height() // 2))
    for point, zone in ((edge, rearrange.RIGHT), (pos, rearrange.CENTER)):
        with library_drag(pid, (host,)) as pending:
            _drag(host, pid, point)
            assert pending.host_drop == (host, target, zone)


@pytest.mark.parametrize('pid', [LAB, OKLAB])
def test_picker_grip_reorders_tiles_and_keeps_controls_and_size(main, pid):
    host = main.panel_host
    page = main.pages[pid] = docked_lab_page(main, pid)
    main.wheel_grip_bar.panel_id = pid
    _drag(host, pid, _bottom(host), main.wheel_grip_bar)
    assert host.layout_ids() == (HISTORY, pid)
    frame = host.frame_for(pid)
    grip = frame.title_bar
    assert frame.panel() is page and page.isVisible()
    assert host.column_hint() == host.frame_for(HISTORY).sizeHint().height() + frame.sizeHint().height()
    chrome = grip.height() + frame.layout().spacing()
    assert frame.minimumSizeHint().height() >= page.minimumSizeHint().height() + chrome
    _drag(host, pid, QPoint(host.width() // 2, 1), grip)
    assert host.layout_ids() == (pid, HISTORY)
    history = host.frame_for(HISTORY)
    _drag(host, pid, history.mapTo(host, QPoint(history.width() - 2, history.height() // 2)), grip)
    assert host.tree().orientation == tree.HORIZONTAL and host.layout_ids() == (HISTORY, pid)
    assert host.column_hint() == frame.sizeHint().height()
    assert host.frame_for(pid) is frame and frame.panel() is page
    buttons = sorted(grip.findChildren(QToolButton), key=lambda b: b.x())
    assert len(buttons) == 2
    for button in buttons:
        assert button.isVisible() and grip.childAt(button.geometry().center()) is button
        button.click()
    main.workspace_customize.assert_called_once_with(pid)
    main.workspace_hide.assert_called_once_with(pid)
    host.set_drag_enabled(False)
    assert host.frame_for(pid) is None and page.isVisible()
    assert host.column_hint() == page.sizeHint().height()


def test_edge_grip_can_move_to_column_but_not_from_another_window(main):
    host = main.panel_host
    edge = PanelHost(main.pages.get, main)
    edge.set_allow_external_drops(True)
    edge.set_drag_enabled(True)
    edge.set_tree(tree.Split(tree.VERTICAL, (tree.Leaf(WHEEL), tree.Leaf(LAB)), (), False))
    edge.show()
    grip = edge.frame_for(LAB).title_bar
    other = FloatingPanelWindow(HISTORY, 'History', main)
    other.set_panel(QLabel('history'))
    other.add_panel(LAB, QLabel('copy'))
    other.set_drag_enabled(True)
    other.show()
    copy = other.panel_host.frame_for(LAB).title_bar
    _drag(host, LAB, _bottom(host), copy, accept=False)
    _drag(other.panel_host, LAB, _bottom(other.panel_host), grip, accept=False)
    with library_drag(LAB, (other.panel_host,)) as pending:
        _drag(other.panel_host, LAB, _bottom(other.panel_host), accept=False)
        assert pending.host_drop is None
    # The main window reconciles the column against the saved edges in its
    # synchronous rearranged callback. A deferred removal loses the drop.
    seen = []
    host.rearranged.connect(lambda _: seen.append(edge.layout_ids()))
    assert not host.apply_drop(LAB, QPoint(-1, -1))
    assert edge.layout_ids() == (WHEEL, LAB)
    _drag(host, LAB, _bottom(host), grip)
    assert seen == [(WHEEL,)] and edge.frame_for(LAB) is None
    assert host.widget_for(LAB) is main.pages[LAB]
    assert other.panel_host.frame_for(LAB).title_bar is copy


def test_untrusted_or_disallowed_lab_drops_do_not_preview_or_commit(main):
    host = main.panel_host
    pos = _bottom(host)
    for source in (None, main, WheelGripBar(LAB, 'fake', main), host.frame_for(HISTORY).title_bar):
        _drag(host, LAB, pos, source, accept=False)
    fake = PanelFrame(LAB, 'LAB', main)
    fake.set_panel(main.pages[LAB])
    _drag(host, LAB, pos, fake.title_bar, accept=False)
    fake.take_panel()
    for pid, hosts in ((OKLAB, (host,)), (LAB, ())):
        with library_drag(pid, hosts) as pending:
            _drag(host, LAB, pos, main.workspace_editor, accept=False)
            assert pending.host_drop is None
    with library_drag(LAB, (host,)) as pending:
        _drag(host, LAB, pos, main.wheel_grip_bar, accept=False)
        assert pending.host_drop is None
    for refusal in ('disabled', 'filter', 'floating', 'missing'):
        host.set_allow_external_drops(refusal != 'disabled')
        host.set_external_drop_filter((lambda pid: False) if refusal == 'filter' else None)
        host.set_floating_panels({LAB} if refusal == 'floating' else set())
        if refusal == 'missing':
            main.pages.pop(LAB)
        with library_drag(LAB, (host,)) as pending:
            _drag(host, LAB, pos, accept=False)
            assert pending.host_drop is None
        _drag(host, LAB, pos, main.wheel_grip_bar, accept=False)
        assert not host.apply_drop(LAB, pos)
    assert host.layout_ids() == (HISTORY,)
