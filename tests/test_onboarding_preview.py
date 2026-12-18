"""Exercise the painted guide without opening a window or registering shortcuts."""

import pytest
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def preview(app, monkeypatch):
    from ui import onboarding_preview

    # Drive the actual paint path at reproducible points in its loop.
    clock = [0.0]
    monkeypatch.setattr(onboarding_preview, "monotonic", lambda: clock[0])
    widget = onboarding_preview.DemoPreview()
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.resize(widget.sizeHint())

    def frame(phase):
        clock[0] = phase * onboarding_preview._PERIOD
        # Keep coordinates in device-independent units on HiDPI desktops.
        return widget.grab().toImage().scaled(widget.size())

    yield widget, frame
    widget.close()
    widget.deleteLater()


def test_preview_timer_runs_only_while_visible(preview):
    widget, _ = preview
    timer = widget.findChild(QTimer)
    assert timer is not None and not timer.isActive()
    widget.show()
    assert timer.isActive()
    widget.hide()
    widget.set_demo("popup")
    widget.set_dark(True)
    assert not timer.isActive()
    widget.show()
    assert timer.isActive()
    widget.close()
    assert not timer.isActive()


def test_each_lesson_has_its_own_animation(preview):
    widget, frame = preview
    sequences = {}
    widget.resize(260, 164)
    for key in ("startup", "foreground", "focus", "menu", "follow", "pick",
                "move", "hide", "grayscale", "region", "popup", "workspace", "settings", "tray"):
        frame(0)
        widget.set_demo(key)
        samples = [frame(i / 8) for i in range(8)]
        assert any(image != samples[0] for image in samples[1:]), key
        assert frame(1) == samples[0], key
        for other, sequence in sequences.items():
            assert sequence != samples, (key, other)
        sequences[key] = samples


def test_dark_mode_changes_the_palette_without_dimming_the_photo(preview):
    widget, frame = preview
    widget.set_demo("workspace")
    light = frame(0)
    widget.set_dark(True)
    dark = frame(0)
    assert light != dark
    assert light.pixelColor(20, 20) == dark.pixelColor(20, 20)
    widget.set_dark(False)
    assert frame(0) == light


@pytest.mark.parametrize("size", [(440, 275), (350, 355)])
def test_tray_taskbar_stays_flush_with_the_frame(preview, size):
    widget, frame = preview
    widget.resize(*size)
    widget.set_demo("tray")
    light = frame(0)
    widget.set_dark(True)
    dark = frame(0)
    for x in (9, dark.width() // 2, dark.width() - 9):
        y = dark.height() - 9
        assert light.pixelColor(x, y).lightness() > dark.pixelColor(x, y).lightness()


def test_tray_context_menu_appears_above_icon_without_opening_real_windows(preview, app):
    widget, frame = preview
    widget.set_demo("tray")
    before = app.topLevelWidgets()
    light = frame(0.55)
    widget.set_dark(True)
    dark = frame(0.55)
    assert set(before) == set(app.topLevelWidgets())
    # The menu surface above the task bar adapts to the current theme.
    x, y = int(light.width() * .64), int(light.height() * .73)
    assert light.pixelColor(x, y).lightness() > dark.pixelColor(x, y).lightness()


def test_grayscale_uses_the_photo_and_restores_its_colours(preview):
    widget, frame = preview
    widget.set_demo("grayscale")
    colour = frame(0)
    gray = frame(0.5)
    # The black-and-white view preserves the picture's tonal range.
    region = gray.copy(20, 20, gray.width() - 40, gray.height() - 40)
    assert region.allGray()
    assert not colour.allGray()
    assert len({region.pixelColor(x, y).red() for x in range(0, region.width(), 10)
                for y in range(0, region.height(), 10)}) > 20
    assert frame(0.98) == colour


def test_region_demo_grays_two_selections_and_preserves_the_space_between(preview):
    widget, frame = preview
    widget.set_demo("region")
    photo = frame(0)
    left = frame(.36)
    both = frame(.78)
    assert left.copy(55, 75, 110, 95).allGray()
    assert left.copy(230, 130, 65, 65) == photo.copy(230, 130, 65, 65)
    assert both.copy(55, 75, 110, 95).allGray()
    assert both.copy(230, 130, 65, 65).allGray()
    assert both.copy(190, 60, 14, 155) == photo.copy(190, 60, 14, 155)
    assert both.copy(20, 10, 300, 25) == photo.copy(20, 10, 300, 25)
    assert frame(.99) == photo


def test_popup_temporarily_covers_the_canvas_at_the_pen_tip(preview):
    widget, frame = preview
    widget.set_demo("popup")
    before, during, after = frame(0), frame(.5), frame(.99)
    # The stylus covers a small area. Only the temporary panel covers
    # most of this rectangle around the pen tip.
    changed = sum(before.pixel(x, y) != during.pixel(x, y)
                  for x in range(125, 225, 5) for y in range(57, 217, 5))
    assert changed > 500
    assert before == after
