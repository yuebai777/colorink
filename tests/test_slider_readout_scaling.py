"""Readouts must fit the styled text, even before a long value is shown."""

# ruff: noqa: F811  -- parameters request shared pytest fixtures by name.
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from ui.slider_themes import SLIDER_THEMES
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
        for channels in groups.values():
            column = set()
            for key, text in channels.items():
                slider, label = host.slider_widgets[key]
                column.add(label.width())
                assert slider.width() > 0
                assert label.font().pixelSize() == int(10 * (font / 100) * (zoom / 100))
                needed = label.fontMetrics().horizontalAdvance(text)
                assert label.contentsRect().width() >= needed, (key, zoom, font, text)
                # Hover triangles extend 10.5px in from the opposite edge.
                right = label.alignment() & Qt.AlignmentFlag.AlignRight
                inset = label.contentsMargins().right() if right else label.contentsMargins().left()
                assert label.width() - inset - needed >= 11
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
