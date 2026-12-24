"""Exercise the face board with real Qt geometry and only the native drag loop replaced."""
import os
from copy import deepcopy
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import (
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
)
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QInputDialog,
    QLabel,
    QPushButton,
    QWidget,
)

from core import i18n
from ui.panels import flip
from ui.workspace_flips import FlipEditor, _Face, _Member
from ui.workspace_library import ModuleLibrary

RGB, HSV = 'sliders.rgb', 'sliders.hsv'
MOVE, IGNORE = Qt.DropAction.MoveAction, Qt.DropAction.IgnoreAction


@pytest.fixture(scope='module')
def app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


@pytest.fixture
def page(app):
    groups = [
        {'name': 'Picker', 'front': [flip.WHEEL, RGB, HSV], 'back': [flip.LAB], 'flipped': False},
        {'name': 'Tools', 'front': ['history', 'mixer'], 'back': [], 'flipped': False},
        {'name': 'Empty', 'front': [], 'back': [], 'flipped': True},
    ]
    main = SimpleNamespace(cfg={flip.KEY: groups}, edits=[])

    def commit(result, enable=None):
        main.edits.append(enable)
        main.cfg[flip.KEY] = result
        editor.refresh()

    main.workspace_set_faces = commit
    editor = FlipEditor(main)
    editor.resize(312, 400)  # Leave room for the side margins of a 330px editor.
    editor.refresh()
    editor.show()
    app.processEvents()
    yield editor
    editor.close()
    editor.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def face(page, index, side):
    return next(f for f in page.scroll.widget().findChildren(_Face) if (f.index, f.side) == (index, side))


def member(page, pid):
    return next(m for m in page.scroll.widget().findChildren(_Member) if m.pid == pid)


def point(page, widget, y=None):
    p = widget.rect().center()
    if y is not None:
        p.setY(y)
    return widget.mapTo(page.scroll.widget(), p)


def bottom(page, widget):
    return point(page, widget, widget.rect().bottom())


def drag(page, source, pos, *, result=MOVE, hover=None):
    board = page.scroll.widget()

    def state():
        return page.main.cfg, getattr(page.main, 'edits', None)

    before = deepcopy(state())
    marker = board.findChild(QWidget, 'insertLine')

    def execute(d, action):
        assert action == MOVE and d.source() is source and not d.pixmap().isNull()
        args = MOVE, d.mimeData(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        for cls in (QDragEnterEvent, QDragMoveEvent):
            event = cls(pos, *args)
            QApplication.sendEvent(board, event)
            assert event.isAccepted()
        assert marker.isVisible()
        if hover:
            hover(board, marker)
        else:
            event = QDropEvent(QPointF(pos), *args)
            QApplication.sendEvent(board, event)
            assert event.isAccepted()
        QApplication.processEvents()  # even a nested event loop must not apply the edit
        assert state() == before
        return result

    with patch.object(QDrag, 'exec', execute):
        board.drag(source, source.rect().center())
    QApplication.processEvents()
    assert not marker.isVisible()
    if result == IGNORE:
        assert state() == before


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_compact_controls_and_themed_grip(page, app, monkeypatch, language):
    monkeypatch.setattr(i18n, '_current_language', language)
    page.refresh()
    app.processEvents()
    assert page.scroll.verticalScrollBar().maximum() == 0
    for button in page.findChildren(QPushButton):
        assert 18 <= button.height() <= 22
        assert button.font().pointSizeF() == page.font().pointSizeF()
    for group in page.board.cards:
        header = group.title.parentWidget()
        assert header.width() == group.width() and header.height() == group.title.height()
        assert header.grab().toImage().pixelColor(1, 1).name() == page.colors['bar_bg']
        assert group.title.palette().buttonText().color().name() == page.colors['bar_text']


@pytest.mark.parametrize('language, hints', [
    ('zh', ('窗口左上角', '正反两面', '模块', '提前设置')),
    ('en', ('top-left', 'window', 'both faces', 'module', 'in advance')),
])
def test_one_compact_button_switch_per_group(page, app, monkeypatch, language, hints):
    monkeypatch.setattr(i18n, '_current_language', language)
    page.refresh()

    def check_headers(*, saved):
        app.processEvents()
        for card in page.board.cards:
            switch, = card.findChildren(QCheckBox)
            assert switch.isVisible() and switch.isEnabled()
            assert switch.isChecked() is saved
            assert all(word in switch.toolTip() for word in hints)
            assert switch.parentWidget() is card.title.parentWidget()
            assert card.title.width() >= 64 and switch.width() >= switch.sizeHint().width()
        assert page.scroll.horizontalScrollBar().maximum() == 0 and not page.main.edits

    check_headers(saved=True)
    page.main.cfg.clear()
    page.main.workspace_visible = lambda _: True
    page.main.stack = SimpleNamespace(currentIndex=lambda: 0)
    page.refresh()
    check_headers(saved=False)
    with patch.object(page, 'rename') as rename:
        page.board.cards[0].title.click()
        rename.assert_called_once_with(0)
    page.resize(500, 400)
    app.processEvents()
    card = page.board.cards[0]
    assert card.rename.isVisible()
    assert card.show_button.text() == ('显示按钮' if language == 'zh' else 'Show button')


@pytest.mark.parametrize('language, labels', [('zh', ['正面', '背面']), ('en', ['Front', 'Back'])])
def test_active_face_uses_highlight_not_font_symbols(page, monkeypatch, language, labels):
    monkeypatch.setattr(i18n, '_current_language', language)
    page.refresh()
    faces = page.board.cards[0].faces
    for index in (0, 1):
        faces[index].title.click()
        assert [f.title.text() for f in faces] == labels
        assert faces[index].objectName() == 'activeFace'
        assert faces[1 - index].objectName() == 'otherFace'


@pytest.mark.parametrize('floating', [False, True])
def test_button_can_be_set_on_empty_group_and_follows_reorder(page, floating):
    page.main.floating_scope = floating
    page.main.cfg[flip.KEY].pop(0)  # Leave Tools and Empty, both movable in either scope.
    page.refresh()
    QApplication.processEvents()
    tools, empty = page.board.cards
    empty.show_button.click()
    assert page._groups()[1]['showButton'] is False
    drag(page, empty.title, point(page, tools.title))
    assert [card.show_button.isChecked() for card in page.board.cards] == [False, True]
    page.put(0, 'front', RGB)
    page.put(0, 'back', HSV)
    assert page._groups()[0]['showButton'] is False
    page.board.cards[0].show_button.click()
    assert all('showButton' not in g for g in page._groups())
    assert page.main.edits == [None, None, RGB, HSV, None]


def test_button_edit_preserves_legacy_picker_and_hotkey_target(page):
    group = page.main.cfg[flip.KEY][0]
    group['hotkey'] = 'F7'
    page.main.workspace_display_faces = lambda groups: flip.expand_picker(groups, ['wheel.hsv'], flip.LAB)
    page.refresh()
    assert page._groups()[0]['front'][0] == 'wheel.hsv'
    page.board.cards[0].show_button.click()
    saved = page.main.cfg[flip.KEY][0]
    assert saved == dict(group, showButton=False)
    assert flip.hotkey_target(saved) == flip.hotkey_target(group)
    assert 'showButton' not in group and page.main.edits == [None]


def test_library_scrolls_three_sections_of_two_column_cards(page, app):
    added = {'wheel.hsv', flip.LAB, RGB, 'history'}
    page.main.workspace_visible = added.__contains__
    page.main.workspace_floating = lambda pid: False
    library = ModuleLibrary(page.main, page)
    library.resize(312, 450)
    library.show()
    app.processEvents()
    viewport = library._scroll.viewport()
    bar = library._scroll.verticalScrollBar()
    assert library._scroll.horizontalScrollBar().maximum() == 0
    assert bar.maximum() > 0
    cards = sorted(library._cards.values(), key=lambda card: (card.y(), card.x()))
    assert len(cards) == 19 and tuple(card.pid for card in cards) == flip.FLOAT_MODULES
    assert flip.WHEEL not in library._cards
    assert {card.pid for card in cards if card.isChecked()} == added
    assert len({card.x() for card in cards}) == 2
    for key in ('pickers', 'sliders', 'tools'):
        header = library._sections[key]
        group = [card for card in cards if library.modules[card.pid][0] == key]
        assert header.isVisible() and header.width() > 2 * group[0].width()
        assert header.geometry().bottom() < group[0].y()
        for left, right in zip(group[::2], group[1::2]):
            assert left.y() == right.y() and left.geometry().right() < right.x()
        assert all(a.geometry().bottom() < b.y() for a, b in pairwise(group[::2]))
    for button in library._filters.values():
        assert 18 <= button.height() <= 22
        assert button.font().pointSizeF() == library.font().pointSizeF()
    for card in cards:
        assert card.isVisible() and card.height() >= 100
        assert 0 <= card.x() and card.geometry().right() < viewport.width()
        assert 18 <= card.edit.height() <= 22
        assert 0 < card.width() - card.edit.geometry().right() <= 12
        assert card.edit.y() > card.height() * .7
        assert card.rect().contains(card.edit.geometry())
        preview = library.drag_preview(card.pid)
        assert not preview.isNull() and preview.deviceIndependentSize().toSize() == card.size()

    bar.setValue(bar.maximum())
    app.processEvents()
    assert viewport.rect().contains(cards[-1].mapTo(viewport, cards[-1].rect().bottomRight()))
    library._filters['added'].click()
    app.processEvents()
    assert bar.value() == 0
    wheel, lab, rgb, history = [card for card in cards if card.isVisible()]
    assert wheel.y() == lab.y() < rgb.y() == history.y()
    assert wheel.face_active and not lab.face_active
    assert wheel.face == rgb.face != lab.face
    # A real face-board change updates the existing filtered cards in place.
    page.activate(0, 'back')
    library.refresh()
    assert lab.face_active and not wheel.face_active and not rgb.face_active
    assert history.face_active and {card.pid for card in cards if card.isVisible()} == added


def test_aligned_numbered_rows_and_empty_slots(page):
    front, back = (face(page, 0, s) for s in flip.SIDES)
    numbers = front.parentWidget().findChildren(QLabel, 'rowNumber')
    assert [n.text() for n in numbers] == ['1', '2', '3']
    blanks = back.findChildren(QLabel, 'emptySlot')
    assert len(blanks) == 2
    for number, left, right in zip(numbers, [flip.WHEEL, RGB, HSV], [member(page, flip.LAB), *blanks]):
        assert point(page, member(page, left)).y() == point(page, number).y() == point(page, right).y()
    assert len(face(page, 2, 'front').findChildren(QLabel, 'emptySlot')) == 1
    assert page.scroll.horizontalScrollBar().maximum() == 0


def test_exact_slots_and_widget_reuse(page):
    rgb, hsv = member(page, RGB), member(page, HSV)
    drag(page, rgb, point(page, hsv, hsv.height() - 1))
    assert page._groups()[0]['front'] == [flip.WHEEL, HSV, RGB]
    assert rgb is member(page, RGB) and hsv is member(page, HSV)
    drag(page, rgb, point(page, hsv, 1))
    assert page._groups()[0]['front'] == [flip.WHEEL, RGB, HSV]
    drag(page, rgb, point(page, member(page, 'mixer'), 1))
    assert page._groups()[1]['front'] == ['history', RGB, 'mixer']
    drag(page, rgb, point(page, face(page, 0, 'back').findChild(QLabel, 'emptySlot')))
    assert page._groups()[0]['back'] == [flip.LAB, RGB]
    drag(page, hsv, point(page, rgb, 1))
    assert page._groups()[0]['back'] == [flip.LAB, HSV, RGB]
    assert page.main.edits == [RGB, RGB, RGB, RGB, HSV]
    rgb.click()
    assert page._groups()[0]['front'] == [flip.WHEEL, RGB]


def test_picker_drop_on_blank_below_another_picker_keeps_that_slot(page):
    page.main.cfg[flip.KEY] = [
        {'name': 'Pair', 'front': [flip.LAB], 'back': [RGB], 'flipped': False},
        {'name': 'Pair', 'front': ['wheel.hsv'], 'back': [HSV, 'history'], 'flipped': False},
    ]
    page.refresh()
    QApplication.processEvents()
    blank, = face(page, 1, 'front').blanks
    drag(page, member(page, flip.LAB), point(page, blank))
    target, source = page.main.cfg[flip.KEY]
    assert target['front'] == ['wheel.hsv', flip.LAB]
    assert not source['front'] and source['flipped'] and source['back'] == [RGB]
    assert member(page, flip.LAB).index == 0


def test_group_order_and_pinned_boundaries(page):
    def title(i):
        return face(page, i, 'front').parentWidget().findChild(QPushButton, 'groupName')

    with patch.object(QDrag, 'exec') as run:
        QTest.mousePress(title(0), Qt.MouseButton.LeftButton)
        QTest.mouseMove(title(0), QPoint(1, 1))
        QTest.mouseRelease(title(0), Qt.MouseButton.LeftButton, pos=QPoint(-1, -1))
        run.assert_not_called()
    drag(page, title(1), bottom(page, face(page, 2, 'back')))
    assert [g['name'] for g in page._groups()] == ['Picker', 'Empty', 'Tools']
    drag(page, title(2), point(page, title(0)))
    assert [g['name'] for g in page._groups()] == ['Picker', 'Tools', 'Empty']
    drag(page, member(page, 'history'), point(page, member(page, flip.WHEEL), 1))
    assert page._groups()[0]['front'][:2] == [flip.WHEEL, 'history']
    drag(page, member(page, flip.WHEEL), point(page, member(page, HSV)))
    assert page.main.edits == [None, None, 'history']


def test_cancel_and_noop_do_not_commit(page):
    rgb, hsv = member(page, RGB), member(page, HSV)
    drag(page, rgb, point(page, hsv, hsv.height() - 1), result=IGNORE)
    drag(page, rgb, point(page, hsv, 1))
    assert page.main.edits == []


def test_edge_scroll_retargets_and_stops_on_leave(page):
    page.resize(340, 210)
    QApplication.processEvents()
    viewport = page.scroll.viewport()
    bar = page.scroll.verticalScrollBar()
    bar.setValue(14)
    pos = page.scroll.widget().mapFrom(viewport, QPoint(60, viewport.height() - 2))

    def hover(board, marker):
        initial = marker.y()
        for _ in range(12):
            board._scroll_tick()
        assert bar.value() > 14 and marker.y() != initial
        QApplication.sendEvent(board, QDragLeaveEvent())
        assert not marker.isVisible() and not board.timer.isActive()

    drag(page, member(page, RGB), pos, result=IGNORE, hover=hover)
    assert bar.value() == 14
    drag(page, member(page, RGB), bottom(page, member(page, HSV)))
    assert bar.value() == 14
    with patch.object(QInputDialog, 'getText', return_value=('Changed', True)):
        page.rename(0)
    face(page, 0, 'back').findChild(QPushButton, 'faceTitle').click()
    assert page._groups()[0]['flipped'] and page._groups()[0]['name'] == 'Changed'
    assert bar.value() == 14


def test_float_scope_wheels_and_restricted_menu(page):
    main = page.main
    main.floating_scope = True
    main.face_modules = ('wheel.rgb', RGB, 'history')
    main.face_locked = (RGB,)
    main.cfg[flip.KEY] = []
    page.refresh()
    assert not page.scroll.widget().findChildren(_Face)
    page.create.click()
    page.put(0, 'front', 'history')
    main.cfg[flip.KEY][0]['front'].append('wheel.hsv')  # already grouped, missing from the offer
    page.refresh()
    QApplication.processEvents()
    wheel = member(page, 'wheel.hsv')
    assert 'HSV' in wheel.text() and not wheel.icon().isNull()
    add = face(page, 0, 'back').findChild(QPushButton, 'addMember')

    def pick(menu, *_):
        actions = {a.data(): a for a in menu.actions() if not a.isSeparator()}
        assert actions.keys() == {'wheel.rgb', RGB, 'history', 'wheel.hsv'}
        assert not actions[RGB].isEnabled()
        assert 'RGB' in actions['wheel.rgb'].text() and not actions['wheel.rgb'].icon().isNull()
        return actions['wheel.rgb']

    with patch('ui.workspace_flips.QMenu.exec', pick):
        page.choose(0, 'back', add)
    QApplication.processEvents()
    assert main.edits[-1] == 'wheel.rgb'
    drag(page, member(page, 'wheel.rgb'), bottom(page, wheel))
    assert page._groups()[0]['front'] == ['history', 'wheel.hsv', 'wheel.rgb']
    page.create.click()
    QApplication.processEvents()
    title = face(page, 0, 'front').parentWidget().findChild(QPushButton, 'groupName')
    drag(page, title, bottom(page, face(page, 1, 'front')))
    assert page._groups()[1]['front'] == ['history', 'wheel.hsv', 'wheel.rgb']


def test_floating_lab_can_move_below_sliders_and_between_groups(page):
    page.main.floating_scope = True
    page.main.face_modules = (RGB, flip.LAB)
    page.main.cfg[flip.KEY] = [
        {'name': 'Float', 'front': [flip.LAB, RGB], 'back': [], 'flipped': False},
        {'name': 'Other', 'front': [], 'back': [], 'flipped': False},
    ]
    page.refresh()
    QApplication.processEvents()
    drag(page, member(page, flip.LAB), bottom(page, member(page, RGB)))
    assert page._groups()[0]['front'] == [RGB, flip.LAB]
    title = face(page, 0, 'front').parentWidget().findChild(QPushButton, 'groupName')
    drag(page, title, bottom(page, face(page, 1, 'back')))
    assert page._groups()[1]['front'] == [RGB, flip.LAB]
    assert page.main.edits == [flip.LAB, None]


def test_add_scrolls_to_new_group_then_edits_keep_scroll(page):
    page.resize(340, 250)
    QApplication.processEvents()
    bar = page.scroll.verticalScrollBar()
    old_max = bar.maximum()
    page.create.click()
    for _ in range(3):
        QApplication.processEvents()
    assert bar.value() == bar.maximum() > old_max
    page.put(3, 'back', 'mixer')
    page.put(3, 'back', 'history')
    QApplication.processEvents()
    bar.setValue(65)
    page.dissolve(1)
    QApplication.processEvents()
    assert bar.value() == 65
    assert page._groups()[2]['back'] == ['mixer', 'history']
    row = member(page, 'history').parentWidget()
    row.findChild(QPushButton, 'removeMember').click()
    assert page._groups()[2]['back'] == ['mixer']
    assert bar.value() == 65


def test_drag_threshold_and_cancelled_release_do_not_swap(page):
    button = member(page, RGB)
    center = button.rect().center()
    with patch.object(QDrag, 'exec', return_value=IGNORE) as run:
        QTest.mousePress(button, Qt.MouseButton.LeftButton, pos=center)
        QTest.mouseMove(button, center + QPoint(1, 1))
        run.assert_not_called()
        QTest.mouseMove(button, center + QPoint(QApplication.startDragDistance(), 0))
        QTest.mouseRelease(button, Qt.MouseButton.LeftButton, pos=center)
        run.assert_called_once()
    assert not page.main.edits and not button.isDown()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=center)
    assert page.main.edits == [RGB]


def test_first_frame_after_moving_a_tall_group_stays_aligned(page):
    page.resize(340, 225)
    QApplication.processEvents()
    title = face(page, 1, 'front').parentWidget().findChild(QPushButton, 'groupName')
    drag(page, title, bottom(page, face(page, 2, 'back')))
    for index, pids in ((1, []), (2, ['history', 'mixer'])):
        front, back = (face(page, index, s) for s in flip.SIDES)
        numbers = front.parentWidget().findChildren(QLabel, 'rowNumber')
        rows = [member(page, p) for p in pids] or front.findChildren(QLabel, 'emptySlot')
        for left, right, number in zip(rows, back.findChildren(QLabel, 'emptySlot'), numbers, strict=True):
            assert point(page, left).y() == point(page, right).y() == point(page, number).y()


def test_scope_changes_disable_unavailable_members_without_losing_them(page):
    page.main.face_modules = (HSV, 'mixer')
    page.main.face_locked = (RGB,)
    page.refresh()
    button = member(page, RGB)
    assert not button.isEnabled()
    assert any(reason in button.toolTip() for reason in ('占用', 'in use', 'In use'))
    remove = button.parentWidget().findChild(QPushButton, 'removeMember')
    assert not remove.isEnabled()
    button.click()
    remove.click()
    page.put(0, 'back', RGB)
    page.put(0, 'back', 'swatch_bar')
    assert not page.main.edits
    page.main.face_locked = ()
    page.refresh()
    assert button.isEnabled() and remove.isEnabled()
    button.click()
    assert page._groups()[0]['back'] == [flip.LAB, RGB]


def test_default_pair_is_main_only_and_read_only_until_an_edit(page):
    page.main.cfg.clear()
    page.main.workspace_visible = lambda _: True
    page.main.stack = SimpleNamespace(currentIndex=lambda: 1)
    page.refresh()
    assert face(page, 0, 'back').objectName() == 'activeFace'
    assert not page.main.cfg and not page.main.edits
    page.main.floating_scope = True
    page.refresh()
    assert not page.scroll.widget().findChildren(_Member)
    assert not page.main.cfg and not page.main.edits


def test_face_board_drags_are_tracked_and_always_release(page):
    from ui.panels.drag import is_panel_drag_active

    board = page.scroll.widget()
    title = face(page, 1, 'front').parentWidget().findChild(QPushButton, 'groupName')
    seen = []

    def execute(_drag, _action):
        seen.append(is_panel_drag_active())
        return IGNORE

    with patch.object(QDrag, 'exec', execute):
        board.drag(title, title.rect().center())
    assert seen == [True]
    assert not is_panel_drag_active()

    with patch.object(QDrag, 'exec', side_effect=RuntimeError('drag loop failed')):
        with pytest.raises(RuntimeError, match='drag loop failed'):
            board.drag(title, title.rect().center())
    assert not is_panel_drag_active()

    member_seen = []
    page.main.workspace_member_drag = lambda _pid, _drag: (member_seen.append(is_panel_drag_active()), IGNORE)[1]
    button = member(page, RGB)
    board.drag(button, button.rect().center())
    assert member_seen == [True]
    assert not is_panel_drag_active()

    # A concurrent edit may remove the final group while the native loop is alive.
    page.main.cfg[flip.KEY] = []
    page.main.workspace_visible = lambda _pid: False
    page.refresh()
    assert board._target(QPoint(1, 1)) is None


def test_scope_refresh_during_native_drag_does_not_destroy_source_or_apply_stale_drop(page):
    board = page.scroll.widget()
    source = member(page, RGB)
    pos = point(page, member(page, 'history'))

    def execute(d, _):
        args = MOVE, d.mimeData(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        QApplication.sendEvent(board, QDragEnterEvent(pos, *args))
        QApplication.sendEvent(board, QDropEvent(QPointF(pos), *args))
        page.main.cfg[flip.KEY].pop(0)
        page.refresh()
        QApplication.processEvents()
        assert source.isVisible()
        return MOVE

    with patch.object(QDrag, 'exec', execute):
        board.drag(source, source.rect().center())
    assert not page.main.edits
    assert member(page, 'history').index == 0
    assert RGB not in {m.pid for m in board.findChildren(_Member)}


def test_choose_menu_handles_dynamic_color_groups_and_renames(page, app, monkeypatch):
    from PyQt6.QtWidgets import QMenu
    from ui.panels import registry

    try:
        registry.register_color_groups([{'id': 'grp_1', 'name': '皮肤色', 'visible': True}])
        page.main.face_modules = registry.all_library_ids()
        page.refresh()

        seen = []

        def fake_exec(self, _pos):
            seen.clear()
            for act in self.actions():
                seen.append((act.isSeparator(), act.text(), act.data(), act.isEnabled(), act.icon()))
            for act in self.actions():
                if act.data() == 'color_group.grp_1':
                    return act
            return None

        monkeypatch.setattr(QMenu, 'exec', fake_exec)
        target_face = face(page, 0, 'front')
        page.choose(0, 'front', target_face.add)

        cg_rows = [row for row in seen if row[2] == 'color_group.grp_1']
        assert len(cg_rows) == 1
        _, text, pid, enabled, icon = cg_rows[0]
        assert text.startswith('皮肤色')
        assert pid == 'color_group.grp_1'
        assert enabled is True
        assert not icon.isNull()
        # Dynamic color group sits in its own category after a separator.
        idx = next(i for i, row in enumerate(seen) if row[2] == 'color_group.grp_1')
        assert idx > 0 and seen[idx - 1][0] is True
        assert 'color_group.grp_1' in page.main.cfg[flip.KEY][0]['front']

        # Renaming grp_1 and adding a brand-new grp_2 without theme change must refresh cleanly.
        registry.register_color_groups([
            {'id': 'grp_1', 'name': '高光色', 'visible': True},
            {'id': 'grp_2', 'name': '阴影色', 'visible': True},
        ])
        page.main.face_modules = registry.all_library_ids()
        page.refresh()
        assert not page.icon('color_group.grp_2').isNull()
        assert member(page, 'color_group.grp_1').text() == '高光色'
    finally:
        registry.register_color_groups([])
