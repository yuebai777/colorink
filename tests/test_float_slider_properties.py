"""A floating slider step belongs to its window, not to the slider or main config."""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QApplication, QSpinBox, QWidget

from ui.widgets.gradient_slider import GradientSlider
from ui.workspace_float_picker import FloatSliderProperties


@pytest.fixture(scope='module')
def app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


def _scroll(slider, delta=120):
    event = QWheelEvent(QPointF(), QPointF(), QPoint(), QPoint(0, delta),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase, False)
    slider.wheelEvent(event)
    assert event.isAccepted()


def test_step_follows_current_window_without_changing_other_sliders(app):
    main = QWidget()
    main.cfg = {'sliderScrollStep': 3}
    first, other = QWidget(main, Qt.WindowType.Tool), QWidget(main, Qt.WindowType.Tool)
    first._workspace_options = {'sliderScrollStep': 7}
    other._workspace_options = {'spacing': 5}
    slider = GradientSlider(Qt.Orientation.Horizontal, first)
    released = Mock()
    slider.sliderReleased.connect(released)
    _scroll(slider)
    assert slider.value() == 7
    slider.setParent(other)
    _scroll(slider)
    assert slider.value() == 10  # no local step or cfg: inherit the owner's step
    other.cfg = {'sliderScrollStep': 2}
    _scroll(slider, -120)
    assert slider.value() == 8
    other._workspace_options['sliderScrollStep'] = 4
    _scroll(slider)
    assert slider.value() == 12
    slider.setParent(main)
    _scroll(slider)
    assert slider.value() == 15 and released.call_count == 5
    assert main.cfg == {'sliderScrollStep': 3} and other.cfg == {'sliderScrollStep': 2}


def test_slider_properties_refresh_is_read_only_and_edits_use_layout(app):
    first = SimpleNamespace(_workspace_options={'sliderScrollStep': 7})
    main = SimpleNamespace(cfg={'sliderScrollStep': 3}, _workspace_window=first,
                           workspace_float_layout=Mock())
    page = FloatSliderProperties(main)
    spin = page.findChild(QSpinBox)
    assert (spin.minimum(), spin.maximum(), spin.value()) == (1, 10, 7)
    main._workspace_window = SimpleNamespace(_workspace_options=None)
    page.refresh()
    assert spin.value() == 3
    main.workspace_float_layout.assert_not_called()
    spin.setValue(6)
    main.workspace_float_layout.assert_called_once_with('sliderScrollStep', 6)
    assert main.cfg == {'sliderScrollStep': 3} and first._workspace_options == {'sliderScrollStep': 7}
    main._workspace_window = None
    page.refresh()
    assert not spin.isEnabled()
    main.workspace_float_layout.assert_called_once_with('sliderScrollStep', 6)


def test_slider_step_ignores_wheel_events_from_the_editor_scroll(app):
    first = SimpleNamespace(_workspace_options={'sliderScrollStep': 7})
    main = SimpleNamespace(cfg={'sliderScrollStep': 3}, _workspace_window=first,
                           workspace_float_layout=Mock())
    page = FloatSliderProperties(main)
    spin = page.findChild(QSpinBox)
    pos = spin.rect().center()
    event = QWheelEvent(QPointF(pos), QPointF(spin.mapToGlobal(pos)), QPoint(),
                        QPoint(0, 120), Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    app.sendEvent(spin, event)
    assert spin.value() == 7
    assert not event.isAccepted()
    main.workspace_float_layout.assert_not_called()


def test_float_slider_properties_shows_oklch_chroma_clip_only_for_oklch(app):
    from PyQt6.QtWidgets import QCheckBox

    first = SimpleNamespace(_workspace_options={'sliderScrollStep': 3})
    main = SimpleNamespace(
        cfg={'sliderScrollStep': 3, 'oklchChromaClipGamut': True},
        _workspace_window=first,
        workspace_float_layout=Mock(),
        workspace_set_option=Mock(),
    )
    page = FloatSliderProperties(main)
    cb = page.findChild(QCheckBox, 'oklchChromaClipGamut')
    assert cb is not None
    page.set_panel('sliders.hsv')
    assert cb.isHidden() is True
    page.set_panel('sliders.oklch')
    assert cb.isHidden() is False
    assert cb.isChecked() is True
    cb.click()
    main.workspace_set_option.assert_called_once_with('oklchChromaClipGamut', False)
