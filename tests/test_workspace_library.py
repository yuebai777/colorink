"""Behavior of the workspace editor's non-activating module library."""

import os
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPainter
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QAbstractButton, QApplication, QLabel, QScrollArea, QWidget

from core import i18n
from ui.panels import flip, registry
from ui.workspace_library import ModuleLibrary, _preview

from ._workspace_hover import enter_at_center, show_workspace_page

HSV = registry.wheel_panel_id("hsv")
PICKERS = {*registry.WHEEL_PANELS, *registry.LAB_PANELS}
SLIDERS = {registry.panel_id_for_group(g) for g in registry.SLIDER_GROUPS}
TOOLS = {
    registry.HISTORY,
    registry.MIXER,
    registry.SWATCH_BAR,
    registry.SHADING_RAMP,
    registry.MIXING_PAD,
}
ALL = PICKERS | SLIDERS | TOOLS
LEFT = Qt.MouseButton.LeftButton


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture(params=[False, True], ids=["main", "float"])
def library(app, monkeypatch, request):
    monkeypatch.setattr(i18n, "_current_language", i18n.LANG_ZH)
    visible = {HSV, registry.HISTORY}
    floating = {registry.HISTORY}
    theme = SimpleNamespace(bg="#292a30", text="#eeeeee", bar_bg="#202126")
    main = SimpleNamespace(
        floating_scope=request.param,
        workspace_visible=visible.__contains__,
        workspace_floating=floating.__contains__,
        effective_appearance=lambda: theme,
    )
    page = ModuleLibrary(main)
    page.resize(340, 320)
    show_workspace_page(page)
    yield page, visible, floating, theme
    page.close()
    page.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def card(page, pid):
    return page.findChild(QAbstractButton, "module_" + pid)


def select(page, category):
    page.findChild(QAbstractButton, "filter_" + category).click()
    QApplication.processEvents()
    QApplication.processEvents()  # Scroll range follows the body's layout request.
    return {pid for pid in ALL if card(page, pid).isVisible()}


def headings(page):
    labels = [w for w in page.findChildren(QLabel) if w.isVisible()]
    return [w.text() for w in sorted(labels, key=lambda w: w.mapTo(page, QPoint()).y())]


def assert_two_columns(page, pids):
    cards = [button for pid, button in page._cards.items() if pid in pids]
    viewport = page._scroll.viewport().width()
    for index, button in enumerate(cards):
        assert button.isVisible() and button.height() >= 100
        assert viewport * 0.43 < button.width() <= viewport / 2
        assert 0 <= button.x() and button.geometry().right() < viewport
        assert button.rect().contains(button.edit.geometry())
        assert button.edit.x() > button.width() * 0.75
        assert button.edit.y() > button.height() * 0.7
        if index % 2:
            left = cards[index - 1]
            assert left.y() == button.y() and left.geometry().right() < button.x()
            assert abs(left.width() - button.width()) <= 1
        else:
            assert button.x() == cards[0].x()
            if index:
                assert cards[index - 2].geometry().bottom() < button.y()


def test_two_column_scrollable_accessible_library(library):
    page, visible, _, _ = library
    area = page.findChild(QScrollArea)
    assert page.width() == 340
    assert area.verticalScrollBar().maximum() > 0
    assert area.horizontalScrollBar().maximum() == 0
    assert tuple(page._cards) == flip.FLOAT_MODULES
    assert card(page, registry.PICKER) is None
    for section in (PICKERS, SLIDERS, TOOLS):
        assert_two_columns(page, section)
    assert (
        len(page.findChildren(QAbstractButton))
        == 2 * len(ALL) + len(page._filters) + len(page._cg_actions)
    )
    focusable = [(w.metaObject().className(), w.objectName(), w.focusPolicy())
                 for w in [page, *page.findChildren(QWidget)] if w.focusPolicy() != Qt.FocusPolicy.NoFocus]
    assert not focusable, f"Module library must not take keyboard focus: {focusable}"
    for button in page.findChildren(QAbstractButton):
        assert button.accessibleName() and button.toolTip()
    for pid, button in page._cards.items():
        assert card(page, pid) is button
        assert page.drag_preview(pid).deviceIndependentSize().toSize() == button.size()
    assert {pid for pid in ALL if card(page, pid).isChecked()} == visible
    assert "浮出" in card(page, registry.HISTORY).accessibleDescription()
    for pid, name in ((registry.LAB_FLOAT_ID, "LAB"), (registry.OKLAB_FLOAT_ID, "OKLab")):
        assert card(page, pid).accessibleName() == f"{name} 视图"
        assert card(page, registry.slider_panel_id(name)).accessibleName() == f"{name} 滑块"


def test_seventh_picker_starts_its_own_row_before_sliders(library):
    page, *_ = library
    pickers = [c for c in page._cards.values() if c.pid in PICKERS]
    assert len(pickers) == 7
    assert pickers[-1].pid == registry.OKLAB_FLOAT_ID
    assert pickers[-1].x() == pickers[0].x()
    assert pickers[-2].geometry().bottom() < pickers[-1].y()
    for section, following in ((PICKERS, "sliders"), (SLIDERS, "tools")):
        last = max(card(page, pid).geometry().bottom() for pid in section)
        header = page._sections[following]
        first = next(c for c in page._cards.values() if c.category == following)
        assert last < header.y() and header.geometry().bottom() < first.y()
        assert first.x() == pickers[0].x()


def test_lab_face_icons_differ_without_labels_or_badges(app):
    def icon(pid):
        image = QImage(128, 72, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            _preview(painter, pid, QColor("white"), QColor("gray"))
        return image

    lab = icon(registry.LAB_FLOAT_ID)
    oklab = icon(registry.OKLAB_FLOAT_ID)
    # Even a small face icon distinguishes the square from the gamut disc.
    assert lab.pixelColor(30, 10).alpha() == 255 and oklab.pixelColor(30, 10).alpha() == 0
    for image in (lab, oklab):
        assert image.pixelColor(34, 33).green() > image.pixelColor(34, 33).red()
        assert image.pixelColor(80, 33).red() > image.pixelColor(80, 33).green()
        assert image.pixelColor(98, 8).lightness() > image.pixelColor(98, 64).lightness()


def test_filters_reflow_and_refresh_uses_host_state(library):
    page, visible, floating, _ = library
    assert headings(page) == ["取色", "滑块", "工具", "颜色组"]
    scroll = page._scroll.verticalScrollBar()
    scroll.setValue(scroll.maximum())
    page.refresh()
    assert scroll.value() == scroll.maximum() > 0
    assert select(page, registry.COLOR_GROUP_CATEGORY) == set()
    assert headings(page) == ["颜色组"]
    assert all(btn.isVisible() for btn in page._cg_actions)
    assert select(page, "sliders") == SLIDERS
    assert headings(page) == ["滑块"]
    assert scroll.value() == 0 and scroll.maximum() > 0
    assert_two_columns(page, SLIDERS)
    assert select(page, "tools") == TOOLS
    assert scroll.value() == 0
    assert_two_columns(page, TOOLS)
    assert select(page, "pickers") == PICKERS
    assert_two_columns(page, PICKERS)
    assert select(page, "added") == visible
    assert_two_columns(page, visible)  # No holes between different categories.
    first_slot = card(page, HSV).pos()
    visible.remove(HSV)
    page.refresh()
    QApplication.processEvents()
    assert card(page, registry.HISTORY).pos() == first_slot
    assert_two_columns(page, visible)
    visible.clear()
    page.refresh()
    QApplication.processEvents()
    assert not any(card(page, pid).isVisible() for pid in ALL)
    assert headings(page) == ["尚未添加模块"]
    visible.add(registry.MIXER)
    floating.add(registry.MIXER)
    page.refresh()
    assert card(page, registry.MIXER).isVisible()
    assert not page._empty.isVisible()
    assert "浮出" in card(page, registry.MIXER).accessibleDescription()
    assert select(page, "all") == ALL
    assert headings(page) == ["取色", "滑块", "工具", "颜色组"]
    assert_two_columns(page, PICKERS)


def test_click_customize_and_hover_are_independent(library):
    page, *_ = library
    toggled, customize = QSignalSpy(page.toggled), QSignalSpy(page.customize)
    hovered = QSignalSpy(page.hovered)
    button = card(page, HSV)
    enter_at_center(button)
    assert list(hovered) == [[HSV]]
    QTest.mouseClick(button.findChild(QAbstractButton), LEFT)
    assert list(customize) == [[HSV]] and not toggled
    QTest.mouseClick(button, LEFT, pos=QPoint(14, button.edit.geometry().center().y()))
    assert list(toggled) == [[HSV]]
    assert button.isChecked()  # Only refresh from the host changes membership.
    assert list(hovered) == [[HSV]]
    QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
    assert list(hovered) == [[HSV], [""]]


def test_locked_card_cannot_toggle_or_customize(library):
    page, *_ = library
    button = card(page, "wheel.vhsv")
    toggled, customize = QSignalSpy(page.toggled), QSignalSpy(page.customize)
    page._main.module_locked = lambda pid: pid == button.pid
    page.refresh()
    assert not button.isEnabled() and button.edit.isHidden()
    assert "其他窗口" in button.toolTip()
    assert "其他窗口" in button.accessibleDescription()
    button.click()
    button.edit.click()
    assert not toggled and not customize
    page._main.module_locked = lambda pid: False
    page.refresh()
    assert button.isEnabled() and button.edit.isVisible()
    assert "点击添加" in button.toolTip()


def test_wheel_face_badges_follow_scope_and_clear_on_removal(library):
    page, visible, floating, _ = library
    visible.add(registry.LAB_FLOAT_ID)
    if not page.local:
        floating.add("wheel.hls")
        page._main.module_locked = lambda pid: pid == "wheel.hls"
    wheel = HSV if page.local else registry.PICKER
    group = {"name": "调色", "front": [wheel], "back": [registry.LAB_FLOAT_ID], "flipped": False}
    page._main.cfg = {flip.KEY: [group]}
    page.refresh()
    front, back = card(page, HSV), card(page, registry.LAB_FLOAT_ID)
    assert front.face == "1正" and front.face_active and "调色 · 正面" in front.toolTip()
    assert back.face == "1背" and not back.face_active and "背面" in back.toolTip()
    for pid in PICKERS - visible:
        unused = card(page, pid)
        assert not unused.isChecked() and not unused.face and not unused.face_active, pid
        assert "调色" not in unused.toolTip() and "调色" not in unused.accessibleDescription()
    if not page.local:
        hls = card(page, "wheel.hls")
        assert not hls.isEnabled() and hls.floating and "已浮出" in hls.toolTip()
    # A real second placement shares the legacy main wheel face, not an independent float's face.
    rgb = card(page, "wheel.rgb")
    ok = card(page, registry.OKLAB_FLOAT_ID)
    visible.update((rgb.pid, ok.pid))
    page.refresh()
    assert rgb.face == ("" if page.local else "1正")
    assert ok.face == ("" if page.local else "1背")
    visible.remove(rgb.pid)
    group["flipped"] = True
    page.refresh()
    assert back.face_active and not front.face_active
    assert not rgb.face and not rgb.face_active and "调色" not in rgb.accessibleDescription()
    page._main.cfg.clear()
    page.refresh()
    assert not back.face and not back.face_active and not front.face


def test_specific_picker_badges_follow_their_own_group_and_lock(library):
    page, visible, *_ = library
    lab, ok = registry.LAB_FLOAT_ID, registry.OKLAB_FLOAT_ID
    visible.update(("wheel.rgb", lab, ok))
    page._main.cfg = {flip.KEY: [
        {"name": "甲", "front": [HSV], "back": [lab], "flipped": False},
        {"name": "乙", "front": [ok], "back": ["wheel.rgb"], "flipped": True},
    ]}
    page.refresh()
    assert [card(page, pid).face for pid in (HSV, lab, ok, "wheel.rgb")] == ["1正", "1背", "2正", "2背"]
    assert not card(page, ok).face_active and card(page, "wheel.rgb").face_active
    page._main.module_locked = lambda pid: pid == ok
    visible.remove("wheel.rgb")
    page.refresh()
    for pid in (ok, "wheel.rgb"):
        assert not card(page, pid).face and not card(page, pid).face_active
        assert "乙" not in card(page, pid).accessibleDescription()


def test_face_and_floating_badges_do_not_cover_slider_ramps(library):
    page, visible, floating, _ = library
    pid = "sliders.hsv"
    visible.add(pid)
    floating.add(pid)
    page._main.cfg = {flip.KEY: [{"name": "A", "front": [pid], "back": [], "flipped": False}]}
    page.refresh()
    button = card(page, pid)
    assert button.face and button.floating
    image = page.drag_preview(pid).toImage()
    # The rainbow ramp (cyan at the centre) spans both badge positions.
    top = next(y for y in range(image.height())
               if image.pixelColor(image.width() // 2, y).green() > 180)
    assert top / image.devicePixelRatio() >= 24


def test_drag_once_at_global_threshold_without_click(library):
    page, *_ = library
    button = card(page, "wheel.vhsv")
    dragged, toggled = QSignalSpy(page.dragStarted), QSignalSpy(page.toggled)
    start = button.rect().center()
    threshold = QApplication.startDragDistance()
    QTest.mousePress(button, LEFT, pos=start)
    for dx in (threshold - 1, threshold, threshold + 3):
        pos = start + QPoint(dx, 0)
        event = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(pos),
            QPointF(button.mapToGlobal(pos)),
            Qt.MouseButton.NoButton,
            LEFT,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(button, event)
        assert len(dragged) == int(dx >= threshold)
    QTest.mouseRelease(button, LEFT, pos=start)
    assert not toggled
    assert dragged[0] == [button.pid, button.mapToGlobal(start + QPoint(threshold, 0))]
    QTest.mouseClick(button, LEFT)
    assert list(toggled) == [[button.pid]]


def test_translation_theme_and_distinct_previews(library, monkeypatch):
    page, _, _, theme = library
    picker = card(page, HSV)
    before = picker.grab().toImage()
    monkeypatch.setattr(i18n, "_current_language", i18n.LANG_EN)
    theme.bg, theme.bar_bg, theme.text = "#f4f5f6", "#dddddd", "#202020"
    page.resize(312, 450)
    page.refresh()
    QApplication.processEvents()
    assert "wheel" in picker.accessibleName().lower()
    assert card(page, registry.LAB_FLOAT_ID).text() == "LAB view"
    assert card(page, registry.OKLAB_FLOAT_ID).edit.accessibleName() == "Customize OKLab view"
    assert headings(page) == ["Pickers", "Sliders", "Tools", "Groups"]
    assert page._scroll.verticalScrollBar().maximum() > 0
    assert page._scroll.horizontalScrollBar().maximum() == 0
    assert_two_columns(page, PICKERS)
    assert "floating" in card(page, registry.HISTORY).accessibleDescription().lower()
    assert (
        before.pixelColor(10, 10).lightness() < picker.grab().toImage().pixelColor(10, 10).lightness()
    )
    previews = []
    for pid in ALL:
        button = card(page, pid)
        image = button.grab().toImage()
        if pid in PICKERS and button._thumbnail is None:
            # First paint requests detached images. Check the delivered artwork,
            # not a placeholder, and fail if the worker never publishes it.
            assert QSignalSpy(button._thumbnail_pool.finished).wait(2000), pid
            assert button._thumbnail is not None
            image = button.grab().toImage()
        dpr = image.devicePixelRatio()
        # Sample just the artwork, excluding the footer and corner badges.
        preview = image.copy(round((button.width() / 2 - 48) * dpr), round(6 * dpr),
                             round(96 * dpr), round(72 * dpr))
        assert sum(preview.pixelColor(x, y).saturation() > 80
                   for x in range(preview.width()) for y in range(preview.height())) > 900 * dpr**2, pid
        assert preview not in previews
        previews.append(preview)


def test_hiding_the_page_clears_the_host_highlight(library):
    page, *_ = library
    hovered = QSignalSpy(page.hovered)
    enter_at_center(card(page, HSV))
    assert list(hovered) == [[HSV]]
    page.hide()
    assert list(hovered) == [[HSV], [""]]


def test_minimal_host_and_live_translation(app, monkeypatch):
    monkeypatch.setattr(i18n, "_current_language", i18n.LANG_ZH)
    parent = QWidget()
    main = SimpleNamespace(workspace_visible=lambda pid: False, workspace_floating=lambda pid: False)
    page = ModuleLibrary(main, parent)
    assert page.parentWidget() is parent
    button = card(page, HSV)
    assert button.accessibleName() == "HSV 色轮"
    i18n.set_language(i18n.LANG_EN)
    assert button.accessibleName() == "HSV wheel"
    assert button.findChild(QAbstractButton).accessibleName() == "Customize HSV wheel"
    parent.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
