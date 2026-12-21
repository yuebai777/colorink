"""Independent LAB and OKLab pages share colour, not their render modes."""

from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent, QObject, QPoint, Qt
from PyQt6.QtWidgets import QApplication

from ui.color_model import ColorState
from ui.color_preview_box import ColorPreviewBox
from ui.lab_float import FloatingLabPage
from ui.panels import registry
from ui.window.color_slots_mixin import ColorSlotsMixin
from ui.window.color_updates import ColorUpdatesMixin
from ui.window.layout import LayoutMixin
from ui.window.picker_actions import PickerActionsMixin
from ui.window.sync_mixin import SyncMixin


def _page(mode):
    window = SimpleNamespace(_title_override=None, _update_window_title=Mock())
    return SimpleNamespace(
        lab_square=SimpleNamespace(render_mode=mode, dragging=False, isVisible=lambda: True,
                                   schedule_full_prewarm=Mock(), update=Mock()),
        lab_slider=SimpleNamespace(dragging=False), preview=object(),
        sync_lab_settings=Mock(), _sync_lab_from_owner=Mock(),
        sync_from_owner=Mock(), apply_chrome=Mock(), window=lambda: window,
    )


@pytest.fixture
def pair():
    lab, ok = _page('lab'), _page('oklab')
    owner = SimpleNamespace(
        cfg={'visualizerMode': 'oklab'}, _floating_chrome=object(),
        _floating_lab_pages={registry.LAB_FLOAT_ID: lab, registry.OKLAB_FLOAT_ID: ok},
        _floating_lab_page=lab,
    )
    return owner, lab, ok


def test_page_snapshot_and_previews_include_legacy_once(pair):
    from ui.window.lab_pages import floating_lab_pages

    owner, lab, ok = pair
    owner._floating_preview_boxes = [lab.preview, lab.preview]
    owner.swatch_bar = object()
    assert list(ColorSlotsMixin._iter_floating_previews(owner)) == [
        lab.preview, ok.preview, owner.swatch_bar]
    pages = floating_lab_pages(owner)
    del owner._floating_lab_pages
    assert pages == (lab, ok)
    assert floating_lab_pages(owner) == (lab,)
    assert floating_lab_pages(object()) == ()
    PickerActionsMixin._sync_floating_wheel_chrome(owner)
    lab.apply_chrome.assert_called_once_with(owner._floating_chrome)


def test_theme_and_settings_without_any_wheel_use_each_page_title(pair):
    owner, lab, ok = pair
    PickerActionsMixin._sync_floating_wheel_chrome(owner)
    for mode in ('oklab', 'lab'):
        owner.cfg['visualizerMode'] = mode
        PickerActionsMixin._sync_floating_lab_settings(owner)
        assert (lab.window()._title_override, ok.window()._title_override) == ('LAB', 'OKLab')
    for page in (lab, ok):
        page.sync_from_owner.assert_called_once_with()
        page.apply_chrome.assert_called_once_with(owner._floating_chrome)
        assert page.sync_lab_settings.call_count == page._sync_lab_from_owner.call_count == 2
        page.window()._update_window_title.assert_called_once_with()


def test_shared_window_never_gets_a_single_page_override(pair):
    owner, lab, ok = pair
    win = lab.window()
    win.panel_ids = tuple(owner._floating_lab_pages)
    ok.window = lab.window
    PickerActionsMixin._sync_floating_lab_settings(owner)
    assert win._title_override is None
    win._update_window_title.assert_called_once_with()


def test_theme_pass_reaches_unmounted_pages_once_per_shared_window(pair):
    from ui.window.theme import _apply_floating_panel_chrome

    owner, lab, ok = pair
    win = SimpleNamespace(apply_chrome=Mock(), panel_ids=tuple(owner._floating_lab_pages),
                          panel=lambda pid: lab if pid == registry.LAB_FLOAT_ID else None)
    owner.floating_windows = lambda: dict.fromkeys(win.panel_ids, win)
    _apply_floating_panel_chrome(owner, owner._floating_chrome)
    for widget in (win, lab, ok):
        widget.apply_chrome.assert_called_once_with(owner._floating_chrome)


def test_retired_page_does_not_interrupt_other_pages(pair):
    owner, lab, ok = pair
    lab.sync_from_owner.side_effect = RuntimeError('deleted widget')
    lab.sync_lab_settings.side_effect = RuntimeError('deleted widget')
    PickerActionsMixin._sync_floating_wheel_chrome(owner)
    PickerActionsMixin._sync_floating_lab_settings(owner)
    ok.apply_chrome.assert_called_once_with(owner._floating_chrome)
    ok._sync_lab_from_owner.assert_called_once_with()


@pytest.mark.parametrize('attr', ['lab_square', 'lab_slider'])
def test_second_page_drag_blanks_cursor_and_defers_push(pair, attr):
    owner, _, ok = pair
    owner.active_slot = 'fg'
    owner._fg_transparent = False
    owner._resolve_sync_source = lambda: ('rgb', {})
    owner.sync_thread = SimpleNamespace(isRunning=lambda: True, software_mode='ps', write_color=Mock())
    owner._force_cursor_shape = Mock()
    control = getattr(ok, attr)
    control.dragging = True
    SyncMixin._push_color_to_sync(owner, 30, 40, 50, 'lab', None)
    owner.sync_thread.write_color.assert_not_called()
    LayoutMixin._sync_tablet_cursor(owner, QPoint(10, 20))
    owner._force_cursor_shape.assert_called_once_with(Qt.CursorShape.BlankCursor)
    control.dragging = False
    SyncMixin._push_color_to_sync(owner, 30, 40, 50, 'lab', None)
    owner.sync_thread.write_color.assert_called_once()


def test_lost_release_clears_all_dragging_controls(pair, monkeypatch):
    class Base:
        def enterEvent(self, event):
            pass

    class Window(LayoutMixin, Base):
        pass

    owner, lab, ok = pair
    window = Window()
    window._floating_lab_pages = owner._floating_lab_pages
    window.on_interaction_finished = Mock()
    monkeypatch.setattr('win32api.GetKeyState', lambda key: 0)
    controls = (lab.lab_square, ok.lab_slider)
    for control in controls:
        control.dragging = True
        control.mouseReleaseEvent = Mock()
    window.enterEvent(None)
    for control in controls:
        control.mouseReleaseEvent.assert_called_once_with(None)
    # Each real control emits interactionFinished on release. The recovery
    # handler must never commit an additional colour itself.
    window.on_interaction_finished.assert_not_called()


def test_prewarm_both_pages_once_on_release(pair):
    owner, lab, ok = pair
    owner.color_wheel = Mock()
    owner.lab_square = Mock()
    owner.current_rgb = (105, 30, 45)
    owner._deferred_color_timer = Mock()
    owner._deferred_dynamic_gradients_pending = False
    owner._source_space = 'rgb'
    owner.update_slider_gradients = owner._update_all_L_gamut_ranges = owner._record_color_history = Mock()
    ColorUpdatesMixin.on_interaction_finished(owner)
    for page in (lab, ok):
        page.lab_square.schedule_full_prewarm.assert_called_once_with(50)
        page.lab_square.update.assert_called_once_with()


class _Owner(ColorUpdatesMixin, ColorSlotsMixin, SyncMixin):
    pass


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])


def test_color_projection_swatches_and_source_guard(app, request):
    owner = _Owner()
    owner.cfg = {'visualizerMode': 'lab'}
    owner.color_state = ColorState()
    owner.preview_box = ColorPreviewBox()
    owner.active_slot = 'fg'
    owner._fg_transparent = owner._bg_transparent = False
    owner.lab_square = SimpleNamespace(isVisible=lambda: False)
    class _SliderStub(QObject):
        def __init__(self):
            super().__init__()
            self.setValue = Mock()
            self.setMaximum = Mock()
            self.setSingleStep = Mock()
            self.value = lambda: 0

    owner.sv_lock = SimpleNamespace(enabled=False)
    owner.slider_widgets = defaultdict(lambda: (_SliderStub(), Mock()))
    owner._schedule_deferred_color_updates = Mock()
    lab = FloatingLabPage(owner, pid=registry.LAB_FLOAT_ID)
    ok = FloatingLabPage(owner, pid=registry.OKLAB_FLOAT_ID)
    def retire_pages():
        for widget in (lab, ok, owner.preview_box):
            widget.deleteLater()
            app.sendPostedEvents(widget, QEvent.Type.DeferredDelete)

    request.addfinalizer(retire_pages)
    owner._floating_lab_page = lab
    owner._floating_lab_pages = {registry.LAB_FLOAT_ID: lab, registry.OKLAB_FLOAT_ID: ok}
    color = owner.color_state.set_from('rgb', (35, 166, 204))
    owner._project_color(color, source='picker')
    for page, coords in ((lab, color.lab), (ok, color.oklab)):
        assert page.preview.fg_color.getRgb()[:3] == color.rgb
        assert page.lab_square.native_color_values()[1] == pytest.approx(coords)
        assert page.lab_slider.L == pytest.approx(page.lab_square.L)

    lab._sync_lab_from_owner = Mock(wraps=lab._sync_lab_from_owner)
    ok._sync_lab_from_owner = Mock(wraps=ok._sync_lab_from_owner)
    lab.lab_square.set_color(200, 120, 20)
    lab._sync_lab_from_owner.assert_not_called()
    ok._sync_lab_from_owner.assert_called_once_with()
    ok.lab_slider.dragging = True
    owner._project_color(owner.color_state.set_from('rgb', (52, 39, 210)), source='picker')
    assert ok._sync_lab_from_owner.call_count == 1
    lab._sync_lab_from_owner.assert_called_once_with()


def test_lightness_limits_are_per_render_mode(pair):
    owner, lab, ok = pair
    owner._compute_L_gamut_range = ColorUpdatesMixin._compute_L_gamut_range
    owner.lab_square = SimpleNamespace(render_mode='lab', a=0, b=0, isVisible=lambda: True)
    owner.lab_slider = SimpleNamespace(L=50, set_in_gamut_range=Mock())
    lab.lab_square.a = lab.lab_square.b = 0
    lab.lab_slider.L = 50
    ok.lab_square.a, ok.lab_square.b, ok.lab_slider.L = -0.0038, 0.1063, 73
    lab.lab_slider.set_in_gamut_range = Mock()
    ok.lab_slider.set_in_gamut_range = Mock()
    ColorUpdatesMixin._update_lab_slider_gamut_range(owner)
    lab.lab_slider.set_in_gamut_range.assert_called_once_with(*owner.lab_slider.set_in_gamut_range.call_args.args)
    ok.lab_slider.set_in_gamut_range.assert_called_once()
    lo, hi = ok.lab_slider.set_in_gamut_range.call_args.args
    assert 50 <= lo <= 54 and 90 <= hi <= 94
