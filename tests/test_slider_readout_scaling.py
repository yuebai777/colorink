"""Readouts must fit the styled text, even before a long value is shown."""

# ruff: noqa: F811  -- parameters request shared pytest fixtures by name.
import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QCursor, QEnterEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QSlider, QVBoxLayout, QWidget

from ui.slider_themes import SLIDER_THEMES
from ui.widgets import SliderValueLabel
from ui.window.color_updates import ColorUpdatesMixin

from .test_border_themes import _make_theme_host
from .test_settings_window import (  # noqa: F401
    qapp,
    settings_window,
    sidebar,
    stub_main_window,
)


@pytest.mark.parametrize("style", SLIDER_THEMES)
def test_readouts_fit_across_live_scale_changes(qapp, style):
    host = _make_theme_host(qapp, {"sliderStyle": style})
    host.on_interaction_finished = lambda: None
    groups = {
        "OKLCh": {"L_oklch": "100", "C_oklch": "0.087", "h_oklch": "360"},
        "LAB": {"L_lab": "100", "a_lab": "-128", "b_lab": "127"},
        "OKLab": {"L_oklab": "100", "a_oklab": "-40", "b_oklab": "40"},
        "HSL": {"H_hsl": "360", "L_hsl": "100", "S_hsl": "100"},
        "VHSV": {"H_vhsv": "360", "S_vhsv": "100", "V_vhsv": "100"},
        "HSV": {"H_hsv": "360", "S_hsv": "100", "V_hsv": "100"},
        "RGB": {"R": "255", "G": "255", "B": "255"},
    }
    for group, channels in groups.items():
        container = QWidget()
        host.slider_containers[group] = container
        host.sliders_layout.addWidget(container)
        ColorUpdatesMixin.create_group_sliders(host, group, channels, QVBoxLayout(container))

    widths = []
    for zoom, font in [(200, 100), (200, 150), (125, 100), (50, 50), (100, 100)]:
        host.cfg.update(uiScale=zoom, fontSize=font)
        host.resize(round(320 * zoom / 100), 1500)
        host.apply_theme(is_resize_event=True)
        qapp.processEvents()
        column = set()
        for channels in groups.values():
            for key, text in channels.items():
                slider, label = host.slider_widgets[key]
                column.add(label.width())
                assert slider.width() > 0
                base_font = {"sai": 12, "ps": 11, "csp": 11}.get(style, 10)
                assert label.font().pixelSize() == int(base_font * ((font / 100) * (zoom / 100)))
                needed = label.fontMetrics().horizontalAdvance(text)
                assert label.contentsRect().width() >= needed, (key, zoom, font, text)
                # The floating arrows need no gutter in the resting label.
                margins = label.contentsMargins()
                assert margins.left() == margins.right()
                letter = host.slider_labels[key]
                assert letter.width() >= letter.fontMetrics().horizontalAdvance(letter.text())
        assert len(column) == 1
        chroma = host.slider_widgets["C_oklch"][1]
        widths.append(chroma.width())
        chroma.setText("0.087")
        qapp.processEvents()
        assert chroma.width() == widths[-1]
        assert chroma.height() >= chroma.sizeHint().height()
        chroma.setText("0")
    assert widths[1] > widths[0] > widths[-1] > widths[3]
    host.close()


def test_live_slider_style_changes_refresh_units_without_changing_values(qapp):
    host = _make_theme_host(qapp, {})
    host.on_interaction_finished = lambda: None
    host._on_channel_slider_changed = lambda *_: None
    container = QWidget()
    host.slider_containers["HSV"] = container
    host.sliders_layout.addWidget(container)
    channels = ("H_hsv", "S_hsv", "V_hsv")
    ColorUpdatesMixin.create_group_sliders(host, "HSV", channels, QVBoxLayout(container))
    for key, value in zip(channels, (45, 32, 73)):
        host.slider_widgets[key][0].setValue(value)
    for style, expected in (
        ("sai", ["045", "032", "073"]),
        ("ps", ["45", "32", "73"]),
        ("csp", ["45", "32%", "73%"]),
        ("default", ["45", "32", "73"]),
    ):
        host.cfg["sliderStyle"] = style
        host.apply_theme(is_resize_event=True)
        qapp.processEvents()
        labels = [host.slider_widgets[key][1] for key in channels]
        assert [label.text() for label in labels] == expected
        assert [label.slider.value() for label in labels] == [45, 32, 73]
        label = labels[0]
        pos = QPointF(label.rect().center())
        qapp.sendEvent(label, QEvent(QEvent.Type.Leave))
        idle = label.grab().toImage()
        qapp.sendEvent(label, QEnterEvent(pos, pos, label.mapToGlobal(pos)))
        stepper = label._stepper
        assert stepper.isVisible() and stepper.isWindow()
        assert stepper._box.width() > label.width()
        assert stepper._box.height() == label.height()
        assert stepper.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
        assert stepper.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        assert label.grab().toImage() == idle
        qapp.sendEvent(stepper, QEvent(QEvent.Type.Leave))
        assert not stepper.isVisible()
        assert label.grab().toImage() == idle
        assert all(label.unit_label.isHidden() == (style != "ps") for label in labels)
        assert [label.unit_label.text() for label in labels] == ["°", "%", "%"]
        assert host.slider_labels["V_hsv"].text() == ("B" if style == "ps" else "V")
    host.close()


@pytest.mark.parametrize("style", ["csp", "sai"])
def test_expanded_readout_centres_digits_above_the_slider_pointer(qapp, style):
    host = _make_theme_host(qapp, {"sliderStyle": style, "ui-theme": "white"})
    host.on_interaction_finished = lambda: None
    host._on_channel_slider_changed = lambda *_: None
    container = QWidget()
    host.slider_containers["HSV"] = container
    host.sliders_layout.addWidget(container)
    ColorUpdatesMixin.create_group_sliders(host, "HSV", ("H_hsv",), QVBoxLayout(container))
    slider, label = host.slider_widgets["H_hsv"]
    slider.setValue(40)
    host.apply_theme(is_resize_event=True)
    qapp.processEvents()
    pos = QPointF(label.rect().center())
    qapp.sendEvent(label, QEnterEvent(pos, pos, label.mapToGlobal(pos)))
    popup = label._stepper
    assert popup.isVisible()
    assert label._stepper_style == style
    centre = label.mapToGlobal(label.contentsRect().toRectF().center())
    box = popup._box
    assert popup.y() + box.y() + box.height() / 2 == pytest.approx(centre.y(), abs=1)
    dx = popup._arrow_width if popup._left else 0
    assert popup.x() + box.x() + dx + label.width() / 2 == pytest.approx(centre.x(), abs=1)
    assert label.alignment() & Qt.AlignmentFlag.AlignHCenter

    # Check the actual digit ink, outside the arrow column and the frame.
    image = popup.grab(box).toImage()
    ratio = image.devicePixelRatio()
    pixels = [
        (x, y)
        for x in range(round(dx * ratio) + 2, round((dx + label.width()) * ratio) - 2)
        for y in range(2, image.height() - 2)
        if image.pixelColor(x, y).lightness() < 150
    ]
    assert pixels
    xs, ys = zip(*pixels)
    # The fontless Qt offscreen backend paints asymmetric missing-glyph boxes.
    if label.fontMetrics().inFont("4"):
        assert (max(xs) + min(xs) + 1) / 2 == pytest.approx(
            (dx + label.width() / 2) * ratio, abs=1.5 * ratio)
        assert (max(ys) + min(ys) + 1) / 2 == pytest.approx(image.height() / 2, abs=1.5 * ratio)
    host.close()


@pytest.mark.parametrize("style", ["default", "ps", "csp", "sai"])
@pytest.mark.parametrize("right_edge", [False, True])
def test_expanded_stepper_reaches_outside_panel_and_tracks_clicks(qapp, right_edge, style, monkeypatch):
    panel = QWidget()
    slider = QSlider(panel)
    slider.setRange(0, 500)
    slider.setValue(163)
    label = SliderValueLabel(slider, panel)
    label.set_stepper_style("#222222", "#eeeeee", "#999999", 3, style)
    if style in ("csp", "sai"):
        label.setContentsMargins(1, 0, 1, 6)
    label.setGeometry(60, 0, 40, 24)
    label.setText("0.163")
    slider.valueChanged.connect(lambda value: label.setText(f"{value / 1000:.3f}"))
    panel.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    panel.resize(100, 24)
    screen = panel.screen().availableGeometry()
    panel.move(screen.right() - 99 if right_edge else screen.center().x(), screen.center().y())
    panel.show()
    qapp.processEvents()
    before = label.geometry()
    pos = QPointF(label.rect().center())
    qapp.sendEvent(label, QEnterEvent(pos, pos, label.mapToGlobal(pos)))
    stepper = label._stepper
    assert stepper.isVisible()
    assert screen.contains(stepper.geometry())
    if right_edge:
        assert stepper.x() < label.mapToGlobal(QPoint()).x()
    else:
        assert stepper.geometry().right() > panel.geometry().right()
    # A near miss above, below, or beyond the arrows should still step.
    # Leave the same space above and below the digits free for other rows.
    box = stepper._box
    outer = box.left() if right_edge else box.right()
    x = outer + (-3 if right_edge else 3)
    above, below = box.top() - 3, box.bottom() + 3
    digits = stepper.mapFromGlobal(label.mapToGlobal(label.rect().center())).x()
    image = stepper.grab().toImage()
    for y in (above, below):
        assert not stepper.mask().contains(QPoint(digits, y))
        # Zero alpha would let Windows pass the click to the app underneath.
        assert image.pixelColor(QPoint(x, y) * image.devicePixelRatio()).alpha() == 1
    target = QPointF(x, above)
    cursor = stepper.mapToGlobal(target.toPoint())
    monkeypatch.setattr(QCursor, "pos", lambda: cursor)
    qapp.sendEvent(label, QEvent(QEvent.Type.Leave))
    qapp.sendEvent(stepper, QEnterEvent(target, target, stepper.mapToGlobal(target)))
    QTest.qWait(80)
    assert stepper.isVisible()
    arrow_x = outer + (6 if right_edge else -6)
    mid = box.top() + box.height() // 2
    for px, y, value in [
        (x, above, 164), (x, mid - 1, 165), (x, mid, 164), (x, below, 163),
        (arrow_x, mid - 6, 164), (arrow_x, mid - 6, 165), (arrow_x, mid + 6, 164),
    ]:
        assert stepper.mask().contains(QPoint(px, y))
        QTest.mouseClick(stepper, Qt.MouseButton.LeftButton, pos=QPoint(px, y))
        assert slider.value() == value
        assert label.geometry() == before
        assert stepper.isVisible()
    cursor = panel.mapToGlobal(QPoint(1, 2))
    QTest.qWait(90)
    assert not stepper.isVisible()
    qapp.sendEvent(label, QEnterEvent(pos, pos, label.mapToGlobal(pos)))
    assert stepper.isVisible()
    panel.hide()
    assert not stepper.isVisible()


@pytest.mark.parametrize("edge", ["top", "bottom"])
def test_clipped_arrow_padding_keeps_the_visible_midpoint(qapp, edge):
    slider = QSlider()
    slider.setValue(50)
    label = SliderValueLabel(slider)
    label.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    screen = label.screen().availableGeometry()
    y = screen.top() if edge == "top" else screen.bottom() - 19
    label.setGeometry(screen.center().x(), y, 28, 20)
    label.show()
    qapp.processEvents()
    pos = QPointF(label.rect().center())
    qapp.sendEvent(label, QEnterEvent(pos, pos, label.mapToGlobal(pos)))
    popup = label._stepper
    assert screen.contains(popup.geometry())
    assert popup.height() > label.height()
    assert popup.y() + popup._box.top() == y
    for dy, expected in [(9, 51), (10, 50)]:
        pt = popup.mapFromGlobal(label.mapToGlobal(QPoint(label.width() + 6, dy)))
        QTest.mouseClick(popup, Qt.MouseButton.LeftButton, pos=pt)
        assert slider.value() == expected
    label.close()


def test_readout_steps_over_digits_without_reflow(qapp):
    slider = QSlider()
    slider.setValue(87)
    label = SliderValueLabel(slider)
    label.setText("0.087")
    label.adjustSize()
    label.show()
    qapp.processEvents()
    before = label.contentsRect()
    for y, expected in [(label.height() // 4, 88), (3 * label.height() // 4, 87)]:
        pos = QPoint(label.width() // 2, y)
        QTest.mouseMove(label, pos)
        QTest.mouseClick(label, Qt.MouseButton.LeftButton, pos=pos)
        assert slider.value() == expected
        assert label.contentsRect() == before
    label.close()


def test_settings_percentages_fit_without_scaling_the_window_font(qapp, settings_window, sidebar):
    sidebar.nav.setCurrentRow(1)
    settings_window.show()
    for zoom, font in [(200, 150), (200, 100), (100, 100)]:
        sidebar.cfg.update(uiScale=zoom, fontSize=font)
        settings_window._apply_window_theme()
        sidebar.zoom_slider.setValue(200)
        sidebar.lbl_font_size.setText(f"{font}%")
        qapp.processEvents()
        qapp.processEvents()  # The scroll page relays the cards' new minimum heights.
        for label in (sidebar.lbl_zoom, sidebar.lbl_opacity, sidebar.lbl_font_size):
            assert label.font().pixelSize() == int(11 * (font / 100))
            needed = label.fontMetrics().horizontalAdvance("200%")
            assert label.contentsRect().width() >= needed
            assert label.width() >= needed + 2
            assert label.height() >= label.sizeHint().height()
        width = sidebar.lbl_zoom.width()
        sidebar.zoom_slider.setValue(50)
        qapp.processEvents()
        assert sidebar.lbl_zoom.width() == width == sidebar.lbl_opacity.width()
    settings_window.close()


def test_mixer_spin_boxes_fit_their_styled_range(qapp, sidebar):
    host = QWidget()
    sidebar.cfg["fontSize"] = 150
    page = sidebar.workspace_properties("mixer", host)
    page.resize(350, 450)
    host.show()
    qapp.processEvents()
    for spin in (page.spin_mixer_steps, page.spin_mixer_height, page.spin_mixer_rows, page.spin_mixer_spacing):
        assert spin.width() >= spin.minimumSizeHint().width()
    assert page.widget().width() <= page.viewport().width()
    host.close()
