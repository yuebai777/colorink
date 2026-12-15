"""Real float/host handoffs, including changes made before the Qt timer fires."""

import pytest
from PyQt6.QtCore import QEvent, QMimeData, QPointF, Qt
from PyQt6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtTest import QSignalSpy

from core import config
from ui.panels import rearrange, store, transitions
from ui.panels.drag import PANEL_MIME, library_drag
from ui.panels.floating import FloatingPanelWindow
from ui.panels.rearrange import BOTTOM

from . import test_floating_multipanel as multipanel
from .test_floating_multipanel import HSL, HSV, RGB, column

qapp = multipanel.qapp


@pytest.fixture
def owner(qapp, monkeypatch):
    monkeypatch.setattr(config, 'save_hotkey_config', lambda cfg: None)
    monkeypatch.setattr(transitions, '_ANIMATIONS_OVERRIDE', False)
    main = multipanel._TestWindow()
    yield main
    # A detached source may no longer be in floating_windows(). Dispose the
    # entire test-owned Qt hierarchy, including its drop hints, before hover tests.
    for window in main.findChildren(FloatingPanelWindow):
        window.hide()
    main.deleteLater()
    qapp.sendPostedEvents(main, QEvent.Type.DeferredDelete)


@pytest.fixture
def target(owner):
    owner.cfg['panelDrag'] = True
    owner.panel_host.set_drag_enabled(True)
    assert owner.float_panel(RGB)
    return owner.floating_windows()[RGB]


def drag(window, pid, source=None):
    mime = QMimeData()
    mime.setData(PANEL_MIME, pid.encode())
    args = Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    point = window.rect().center()
    accepted = []
    for event, handler in ((QDragEnterEvent(point, *args), window.dragEnterEvent),
                           (QDragMoveEvent(point, *args), window.dragMoveEvent),
                           (QDropEvent(QPointF(point), *args), window.dropEvent)):
        event.source = lambda: source
        handler(event)
        accepted.append(event.isAccepted())
    return accepted


def reserve_hsv(owner, monkeypatch):
    monkeypatch.setattr(owner, '_reserved_elsewhere', lambda pid, window=None: pid == HSV,
                        raising=False)


def test_main_grip_is_not_detached_during_drop(owner, target, qapp):
    frame = owner.panel_host.frame_for(HSV)
    assert all(drag(target, HSV, frame.title_bar))
    assert owner.floating_windows()[HSV] is target
    assert frame.panel() is owner.panel_widget(HSV)
    assert HSV not in target.panel_ids
    qapp.processEvents()
    assert owner.panel_host.widget_for(HSV) is None
    assert target.panel_host.widget_for(HSV) is owner.panel_widget(HSV)


def test_nested_events_before_drag_exec_returns_do_not_move_the_widget(owner, target, qapp):
    mounted = QSignalSpy(target.panel_host.mount_changed)
    with library_drag(HSV, (owner.panel_host,)):
        assert all(drag(target, HSV))
        qapp.processEvents()
        assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)
        assert target.panel_ids == (RGB,)
    assert mounted.wait(1000)
    assert target.panel_host.widget_for(HSV) is owner.panel_widget(HSV)


def test_first_drop_exclusively_claims_the_panel(owner, target, qapp):
    assert owner.float_panel(HSL)
    second = owner.floating_windows()[HSL]
    with library_drag(HSV, (owner.panel_host,)):
        assert all(drag(target, HSV))
        duplicate = drag(second, HSV)
        # Also exercise direct signal delivery without a platform drag event.
        second.panel_dropped_here.emit(HSV, (HSL, BOTTOM))
    qapp.processEvents()
    assert not any(duplicate)
    assert owner.floating_windows()[HSV] is target
    assert target.panel_host.widget_for(HSV) is owner.panel_widget(HSV)
    assert second.panel_ids == (HSL,)


def test_cancelled_drop_does_not_steal_a_new_owner(owner, target, qapp):
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    assert owner.dock_panel(HSV)
    assert owner.float_panel(HSV)
    replacement = owner.floating_windows()[HSV]
    qapp.processEvents()
    assert target.panel_ids == (RGB,)
    assert owner.panel_widget(HSV).window() is replacement
    assert set(store.load_floating_from(owner.cfg)) == {RGB, HSV}


def test_old_timer_does_not_consume_a_retry_to_the_same_target(owner, target, qapp):
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    assert owner.dock_panel(HSV)
    target.panel_dropped_here.emit(HSV, (RGB, rearrange.TOP))
    qapp.processEvents()
    assert target.panel_ids == (HSV, RGB)
    assert owner.panel_widget(HSV).window() is target


def test_replaced_main_edit_does_not_inherit_pending_library_drop(owner, target, qapp):
    owner._main_edit = object()
    with library_drag(HSV, (owner.panel_host,)):
        assert all(drag(target, HSV))
    owner.panel_host.set_floating_panels(set(owner.floating_windows()), remount=False)
    owner._main_edit = object()
    qapp.processEvents()
    assert owner.floating_windows() == {RGB: target}
    assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)
    assert target.panel_ids == (RGB,)


def test_withdrawn_claim_releases_only_its_main_host_mask(owner, target, qapp):
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    owner.panel_host.set_floating_panels(set(owner.floating_windows()), remount=False)
    owner.floating_windows().pop(HSV)
    qapp.processEvents()
    assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)
    assert owner.panel_widget(RGB).window() is target


def test_already_delivered_library_payload_cannot_also_land_in_a_float(owner, target, qapp):
    with library_drag(HSV, (owner.panel_host,)) as pending:
        pending.host_drop = (owner.panel_host, HSL, BOTTOM)
        accepted = drag(target, HSV)
    qapp.processEvents()
    assert not any(accepted)
    assert owner.floating_windows() == {RGB: target}


@pytest.mark.parametrize('replace', [False, True])
def test_close_before_finish_releases_the_library_exclusion(owner, target, qapp, replace):
    with library_drag(HSV, (owner.panel_host,)):
        assert all(drag(target, HSV))
    # The library masks a successful drop before enabling the module.
    owner.panel_host.set_floating_panels(set(owner.floating_windows()), remount=False)
    target._on_close_requested()
    if replace:
        assert owner.float_panel(RGB)
    qapp.processEvents()
    expected = {RGB} if replace else set()
    assert set(owner.floating_windows()) == set(store.load_floating_from(owner.cfg)) == expected
    assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)
    assert target.isHidden() and HSV not in target.panel_ids


def test_changed_target_tree_is_not_rewritten_by_a_queued_drop(owner, target, qapp):
    target.panel_dropped_here.emit(HSL, (RGB, BOTTOM))
    qapp.processEvents()
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    changed = column(HSL, RGB)
    target.set_tree(changed)
    qapp.processEvents()
    assert target.tree() == changed
    assert HSV not in owner.floating_windows()
    assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)


def test_a_bare_leaf_after_detach_is_not_a_live_drop_anchor(owner, target, qapp):
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    # take_panel keeps the last leaf in the host, but no longer owns its widget.
    assert target.take_panel(RGB) is owner.panel_widget(RGB)
    qapp.processEvents()
    assert target.panel(RGB) is None
    assert HSV not in owner.floating_windows()
    assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)


def test_two_target_signals_cannot_take_the_same_floating_source(owner, target, qapp):
    assert owner.float_panel(HSV)
    assert owner.float_panel(HSL)
    second = owner.floating_windows()[HSL]
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    second.panel_dropped_here.emit(HSV, (HSL, BOTTOM))
    qapp.processEvents()
    assert owner.floating_windows()[HSV] is owner.panel_widget(HSV).window() is target
    assert second.panel_ids == (HSL,)


def test_vanished_source_does_not_leave_an_orphan_entry(owner, target, qapp):
    assert owner.float_panel(HSV)
    source = owner.floating_windows()[HSV]
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    assert source.take_panel(HSV) is owner.panel_widget(HSV)
    qapp.processEvents()
    assert owner.floating_windows() == {RGB: target}
    assert target.panel_ids == (RGB,)
    assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)


@pytest.mark.parametrize('close_source', [False, True])
def test_float_to_float_close_keeps_the_surviving_layout(owner, target, qapp, close_source):
    assert owner.float_panel(HSV)
    source = owner.floating_windows()[HSV]
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    assert source.panel(HSV) is owner.panel_widget(HSV)
    (source if close_source else target)._on_close_requested()
    qapp.processEvents()
    if close_source:
        assert owner.floating_windows() == {RGB: target}
        assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)
    else:
        assert owner.floating_windows() == {HSV: source}
        assert owner.panel_widget(HSV).window() is source
    assert HSV not in target.panel_ids


def test_float_grip_handoff_leaves_siblings_mounted(owner, target, qapp):
    assert owner.float_panel(HSL)
    source = owner.floating_windows()[HSL]
    source.panel_dropped_here.emit(HSV, (HSL, BOTTOM))
    qapp.processEvents()
    assert all(drag(target, HSV, source.panel_host.frame_for(HSV).title_bar))
    qapp.processEvents()
    assert owner.floating_windows()[HSV] is target
    assert owner.panel_widget(HSV).window() is target
    assert source.panel_ids == (HSL,) and not source.isHidden()


@pytest.mark.parametrize('late', [False, True])
def test_editor_reservation_is_checked_at_drop_and_finish(owner, target, qapp, monkeypatch, late):
    if not late:
        reserve_hsv(owner, monkeypatch)
    accepted = drag(target, HSV)
    if late:
        assert all(accepted)
        owner.panel_host.set_floating_panels(set(owner.floating_windows()), remount=False)
        reserve_hsv(owner, monkeypatch)
    else:
        target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    qapp.processEvents()
    if not late:
        assert not any(accepted)
    assert owner.floating_windows() == {RGB: target}
    assert target.panel_ids == (RGB,)
    assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)


@pytest.mark.parametrize('action', ['merge', 'tear', 'direct'])
def test_cannot_take_a_reserved_member(owner, target, qapp, monkeypatch, action):
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    qapp.processEvents()
    assert owner.float_panel(HSL)
    other = owner.floating_windows()[HSL]
    reserve_hsv(owner, monkeypatch)
    if action == 'merge':
        target.dropped_at.emit(RGB, other.mapToGlobal(other.rect().center()))
    elif action == 'tear':
        target.panel_float_requested.emit(HSV, target)
    else:
        assert not owner.float_panel(HSV)
    assert owner.floating_windows() == {RGB: target, HSV: target, HSL: other}
    assert target.panel_ids == (RGB, HSV)
    assert owner.panel_widget(HSV).window() is target


def test_old_grip_cannot_move_a_panel_now_owned_by_another_float(owner, target, qapp):
    old_grip = owner.panel_host.frame_for(HSV).title_bar
    assert owner.float_panel(HSV)
    source = owner.floating_windows()[HSV]
    result = drag(target, HSV, old_grip)
    qapp.processEvents()
    assert not any(result)
    assert owner.floating_windows()[HSV] is source
    assert owner.panel_widget(HSV).window() is source


def test_closed_native_target_cannot_receive_a_pending_drop(owner, target, qapp):
    target.panel_dropped_here.emit(HSV, (RGB, BOTTOM))
    target.close()
    qapp.processEvents()
    assert HSV not in owner.floating_windows()
    assert owner.panel_host.widget_for(HSV) is owner.panel_widget(HSV)
    assert target.isHidden() and HSV not in target.panel_ids


def test_retired_window_release_cannot_move_its_replacement(owner, target):
    assert owner.dock_panel(RGB)
    assert owner.float_panel(RGB)
    assert owner.float_panel(HSL)
    current, other = owner.floating_windows()[RGB], owner.floating_windows()[HSL]
    target.dropped_at.emit(RGB, other.mapToGlobal(other.rect().center()))
    target.dock_requested.emit(RGB)
    assert owner.floating_windows() == {RGB: current, HSL: other}
    assert owner.panel_widget(RGB).window() is current


def test_missing_anchor_rejected_without_touching_the_widget(owner, target):
    assert not target.add_panel(HSV, owner.panel_widget(HSV), target_panel_id=HSL)
    assert target.panel(HSV) is None
    assert owner.panel_widget(HSV).window() is owner


def test_external_tab_header_drop_selects_the_landing_page(owner, target, qapp):
    target.panel_dropped_here.emit(HSV, (RGB, rearrange.CENTER))
    qapp.processEvents()
    assert target.tree().current == 1
    target.panel_dropped_here.emit(HSL, (RGB, rearrange.MERGE_PAGE))
    qapp.processEvents()
    assert target.tree().pages == ((RGB, HSL), (HSV,))
    assert target.tree().current == 0


def test_whole_group_lands_in_one_mount(owner, target, qapp):
    assert owner.float_panel(HSL)
    source = owner.floating_windows()[HSL]
    source.panel_dropped_here.emit(HSV, (HSL, BOTTOM))
    qapp.processEvents()
    mounts = []
    target.panel_host.mount_changed.connect(lambda: mounts.append(target.panel_ids))
    source.dropped_at.emit(HSL, target.mapToGlobal(target.rect().center()))
    assert len(mounts) == 1 and set(mounts[0]) == {RGB, HSL, HSV}
    assert all(owner.panel_widget(pid).window() is target for pid in mounts[0])
    assert source.isHidden()
