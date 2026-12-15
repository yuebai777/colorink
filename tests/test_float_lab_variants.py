"""Independent floating canvases, including the legacy main-LAB tear-off."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QWidget

from core import config
from ui.color_model import ColorState
from ui.panels import flip, rearrange, registry, store, tree
from ui.panels.floating import FloatingPanelWindow
from ui.window.float_workspace import FloatScope, FloatSession
from ui.window.floating_mixin import FloatingPanelsMixin
from ui.window.workspace import WorkspaceMixin

from .test_ringless_preview_support import qapp  # noqa: F401

LAB, OKLAB = registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID


class _Owner(WorkspaceMixin, FloatingPanelsMixin, QWidget):
    def __init__(self):
        super().__init__()
        self.cfg = {'visualizerMode': 'oklab'}
        self.lab_square = SimpleNamespace(render_mode='oklab')
        self.lab_slider = SimpleNamespace(_gamut_min=13, _gamut_max=89)
        self.color_state = ColorState()
        self.color_state.set_from('rgb', (132, 74, 28))
        self.panel_host = SimpleNamespace(layout_ids=tuple, set_floating_panels=Mock())
        self.panel_widget = lambda pid: None  # no docked widget to borrow
        self._sync_wheel_stack = self.refresh_slider_visibility_and_order = Mock()
        self._workspace_changed = Mock()

    def open_workspace(self, window):
        editor = self._float_editors[window] = QWidget(self)
        editor.session = FloatSession(self, window)
        editor.history_states = tuple
        return editor


@pytest.fixture
def owner(qapp, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, 'save_hotkey_config', Mock())
    main = _Owner()
    main.show()
    yield main
    for window in main.findChildren(FloatingPanelWindow):
        window.hide()
    main.hide()
    main.deleteLater()
    qapp.sendPostedEvents(main, QEvent.Type.DeferredDelete)


def _draft(main):
    window = main.create_floating_workspace()
    return window, FloatScope(main.editor_for(window).session)


@pytest.mark.parametrize('first, second', [(LAB, OKLAB), (OKLAB, LAB)])
def test_two_canvases_survive_flip_save_restore_and_close(owner, first, second):
    win, scope = _draft(owner)
    scope.toggle(first)
    scope.workspace_set_faces([{'name': 'Pair', 'front': [first], 'back': [second], 'flipped': True}], enable=second)
    assert win.panel_ids == (first, second)
    assert win.panel_host.visible_panels() == (second,)
    assert owner._floating_lab_pages == {pid: win.panel(pid) for pid in (LAB, OKLAB)}
    assert owner._floating_lab_page is win.panel(LAB)
    assert len(set(owner._floating_preview_boxes)) == 2
    assert win.panel(LAB).lab_square is not win.panel(OKLAB).lab_square
    assert win.panel(LAB).lab_slider._gamut_min != 13
    assert win.panel(OKLAB).lab_slider._gamut_min == 13
    for mode in ('lab', 'oklab'):
        owner.cfg['visualizerMode'] = owner.lab_square.render_mode = mode
        for pid, page in owner._floating_lab_pages.items():
            page.sync_lab_settings()
            assert page.panel_id == pid and page.lab_square.render_mode == registry.lab_panel_mode(pid)
    win.panel(OKLAB).set_show_swatches(False)
    win._title_override = 'OKLab'
    win.set_drag_enabled(False)
    win._update_window_title()
    assert set(win.windowTitle().split(' / ')) == {'LAB', 'OKLab'}
    owner._save_floating_state()
    saved = deepcopy(owner.cfg)
    assert store.load_floating_from(saved, strict=True)[first].tree.panels() == (first, second)
    assert saved[flip.FLOATS].keys() == {first}
    owner._float_editors.clear()
    win._workspace_draft = False
    owner.close_floating_workspace(win)
    assert not owner.floating_windows() and not owner._floating_lab_pages
    assert not owner._floating_preview_boxes and owner._floating_lab_page is None

    owner.cfg = saved
    owner.restore_floating_panels()
    restored = owner.floating_windows()[LAB]
    assert restored is owner.floating_windows()[OKLAB] and restored is not win
    assert restored.panel_host.visible_panels() == (second,)
    assert restored.panel(LAB).show_swatches and not restored.panel(OKLAB).show_swatches
    assert restored.panel(LAB).lab_square.render_mode == 'lab'
    assert restored.panel(OKLAB).lab_square.render_mode == 'oklab'
    owner.workspace_flip_at(restored, 0)
    assert restored.panel_host.visible_panels() == (first,)
    assert owner._close_lab_float(first)
    remaining = restored.panel(second)
    assert owner._floating_lab_pages == {second: remaining}
    assert owner._floating_lab_page is remaining and owner._floating_preview_boxes == [remaining.preview]
    assert restored.panel_host.visible_panels() == (second,)
    assert owner.cfg[flip.FLOATS].keys() == {second}
    assert owner.dock_panel(second)
    assert not store.load_floating_from(owner.cfg) and not owner._floating_lab_pages


def test_face_board_keeps_reserved_cards_and_allows_the_owning_editor_to_undo(owner):
    a, left = _draft(owner)
    b, right = _draft(owner)
    left.toggle(LAB)
    right.toggle(OKLAB)
    assert left.face_modules == right.face_modules == registry.library_ids()
    assert left.face_locked.intersection((LAB, OKLAB)) == {OKLAB}
    assert right.face_locked.intersection((LAB, OKLAB)) == {LAB}
    old = a.panel(LAB)
    left.toggle(LAB)
    assert owner._floating_lab_page is b.panel(OKLAB)
    assert LAB in right.face_locked and LAB not in left.face_locked
    right.toggle(LAB)
    assert b.panel_ids == (OKLAB,)
    assert not owner.float_lab_view()  # reserved until undo/done
    left.toggle(LAB)
    assert owner._floating_lab_page is a.panel(LAB) and a.panel(LAB) is not old
    assert len(owner._floating_preview_boxes) == 2


def test_legacy_tear_follows_main_until_edited_and_cancel_restores_it(owner):
    assert owner.float_lab_view() and not owner.float_lab_view()
    win = owner.floating_windows()[LAB]
    page = owner._floating_lab_page
    assert page.lab_square.render_mode == 'oklab' and win.windowTitle() == 'OKLab'
    session = owner.open_workspace(win).session
    snap = session.workspace_float_snapshot()
    owner._place_float_module(snap, OKLAB, (LAB, rearrange.CENTER))
    assert session.workspace_float_apply(snap)
    assert isinstance(win.tree(), tree.Tabs)
    assert page.lab_square.render_mode == 'lab'
    assert win.panel(OKLAB).lab_square.render_mode == 'oklab'
    session._restore_workspace_state(session.initial)
    assert owner._floating_lab_pages == {LAB: page}
    assert page.lab_square.render_mode == 'oklab' and win.windowTitle() == 'OKLab'
    assert flip.FLOATS not in owner.cfg
    owner._float_editors.clear()
    assert owner._close_lab_float() and owner._floating_lab_page is None


@pytest.mark.parametrize('pid', [LAB, OKLAB])
def test_single_local_page_reopens_locked_and_resyncs_without_rgb_rounding(owner, pid):
    owner.cfg['visualizerMode'] = owner.lab_square.render_mode = 'oklab' if pid == LAB else 'lab'
    store.save_floating_into(owner.cfg, {pid: store.FloatingState((40, 60, 360, 380), False)})
    owner.cfg[flip.FLOATS] = {pid: {'tabs': False, 'groups': [], 'spacing': 9}}
    owner.restore_floating_panels()
    win = owner.floating_windows()[pid]
    page = owner._floating_lab_page
    assert win.panel(pid) is page and not win.always_on_top()
    assert page.lab_square.render_mode == registry.lab_panel_mode(pid)
    assert win.windowTitle() == registry.panel(pid).title
    color = owner.color_state.set_from('rgb', (88.4, 109.2, 171.1))
    owner._sync_restored_floating_color(win)
    expected = color.lab[0] if pid == LAB else color.oklab[0] * 100
    assert page.lab_square.L == pytest.approx(expected)
    win._on_close_requested()
    assert not owner._floating_lab_pages and owner._floating_lab_page is None
