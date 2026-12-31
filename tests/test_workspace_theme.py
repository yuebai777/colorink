"""Workspace colours and live, rendered theme changes in the real editor."""
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ui.theme_contrast import derive_chrome_palette, is_light_color
from ui.theme_resolver import resolve_effective_appearance
from ui.workspace_theme import workspace_theme


@pytest.mark.parametrize('mode', ['black', 'white', 'gray'])
def test_workspace_uses_main_palette(mode):
    cfg = {'ui-theme': mode}
    eff = resolve_effective_appearance(cfg)
    t = workspace_theme(SimpleNamespace(cfg=cfg))
    assert (t['bg'], t['text'], t['bar_bg'], t['border']) == (eff.bg, eff.text, eff.bar_bg, eff.border)
    for key, value in derive_chrome_palette(eff.bg, eff.bar_bg, eff.border).items():
        assert t[key] == value
    for key in ('bg', 'text', 'muted', 'bar_bg', 'bar_text', 'border', 'card', 'card_text',
                'hover', 'hover_text', 'accent', 'selected', 'selected_text'):
        assert re.fullmatch('#[0-9a-f]{6}', t[key])


def test_auto_theme_keeps_the_host_ink_and_matching_accent():
    host = {'bg': '#252132', 'text': '#f9e4ee', 'border': '1px solid #755565'}
    main = SimpleNamespace(effective_appearance=lambda: resolve_effective_appearance(
        {'ui-theme': 'auto'}, active_app='csp', host_theme_reader=lambda *_: host))
    t = workspace_theme(main)
    assert (t['bg'], t['text'], t['border']) == ('#252132', '#f9e4ee', '#755565')
    assert t['accent'] == t['bar_accent']


def test_live_appearance_wins_over_global_config():
    cfg = {'ui-theme': 'white', 'perAppAppearanceEnabled': True, 'appAppearanceOverrides': {
        'ps': {'ui-theme': 'eyedropper', 'dropperColorBg': '#172233', 'dropperColorBar': '#ffeed1'}}}
    main = SimpleNamespace(cfg=cfg, effective_appearance=lambda: resolve_effective_appearance(
        cfg, active_app='csp', preview_app='ps'))
    t = workspace_theme(main)
    assert (t['bg'], t['bar_bg']) == ('#172233', '#ffeed1')
    for surface, ink in [('bg', 'text'), ('bg', 'muted'), ('bg', 'accent'), ('bar_bg', 'bar_text'),
                         ('card', 'card_text'), ('selected', 'selected_text')]:
        assert is_light_color(t[surface]) != is_light_color(t[ink])
    cfg['appAppearanceOverrides']['ps']['dropperColorBar'] = '#572430'
    changed = workspace_theme(main)
    assert changed['bg'] == t['bg'] and changed['card'] != t['card']
    assert changed['bar_text'] != t['bar_text']


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_open_workspace_repaints_without_layout_edits(tmp_path, language):
    result = subprocess.run(
        [sys.executable, '-X', 'faulthandler', '-u', '-c', _SCENARIO, language], cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen', APPDATA=str(tmp_path), PYTHONIOENCODING='utf-8'),
        capture_output=True, check=False, text=True, encoding='utf-8', errors='replace', timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr[-2500:]


_SCENARIO = r'''
import sys
from unittest.mock import patch
from PyQt6.QtCore import QEvent, QPointF, QTimer
from PyQt6.QtGui import QEnterEvent
from PyQt6.QtWidgets import QApplication
from core import config
from ui.main_window import MainWindow
from ui.panels import registry
from ui.theme_contrast import blend_colors
from ui.workspace_theme import workspace_theme

app = QApplication([])
cfg = config.default_hotkey_config()
cfg.update({'language': sys.argv[1], 'ui-theme': 'black', 'onlyShowInCsp': False, 'hideOnPopupMenu': False,
            'showColorWheel': True, 'showSlidersMixer': False})
config.save_hotkey_config(cfg)

def pixel(widget, x, y):
    image = widget.grab().toImage()
    dpr = image.devicePixelRatio()
    return image.pixelColor(round(x * dpr), round(y * dpr)).name()

with patch('core.memory_sync.MemorySyncThread.start'), patch('core.global_hotkeys.bind_hotkey'), \
     patch('core.global_hotkeys.bind_mouse_hotkey'), patch('core.global_hotkeys.unbind_all'):
    w = MainWindow()
    # Isolate from real painting apps running on the developer desktop.
    if getattr(w, 'sync_thread', None) is not None:
        w.sync_thread.software_mode = None
    w._active_theme_app = None
    w.show()
    w.open_workspace()
    app.processEvents()
    e = w.workspace_editor
    assert pixel(e, 3, 3) == w.effective_appearance().bar_bg

    def switch(bg, bar):
        w.cfg.update({'ui-theme': 'eyedropper', 'uiThemeDropperColorBg': bg, 'uiThemeDropperColorBar': bar})
        w.refresh_effective_appearance()
        app.processEvents()
        t = workspace_theme(w)
        edge = w._floating_chrome.border_width
        assert pixel(e, 3, 3) == bar and pixel(e, edge, 90) == bg
        assert pixel(e, edge-1, 90) == w._floating_chrome.border_color
        assert e.title.palette().windowText().color().name() == t['bar_text']
        assert pixel(e.nav_buttons[0], 7, 7) == t['selected']
        return t

    def card_surface(card):
        # Inside the frame, above the settings button and clear of the centred artwork.
        return pixel(card, card.width() - 10, 9)

    def check_library(theme):
        tab = e.library._filters['all']
        # Transparent tabs inherit the library surface, not a standalone grab's background.
        assert pixel(e.library, tab.x() + 3, tab.y() + 3) == theme['bg']
        bottom = tab.y() + tab.height() - 1
        assert pixel(e.library, tab.x() + tab.width() // 2, bottom) == theme['accent']
        assert pixel(e.library, tab.x() + 3, bottom) == theme['bg']
        tools = e.library._filters['tools']
        # The English caption can fill the tab. Sample the unselected
        # underline strip, below the glyphs, where the background must show.
        assert pixel(e.library, tools.x() + tools.width() // 2, tools.geometry().bottom()) == theme['bg']
        added = e.library._cards['wheel.hsv']
        idle = e.library._cards[registry.MIXER]
        assert added.isChecked() and not idle.isChecked()
        assert card_surface(idle) == theme['bg']
        tint = card_surface(added)
        assert tint == blend_colors(theme['bg'], theme['selected'], .45)
        return tint

    light = switch('#fff1d4', '#1c2d40')
    assert pixel(e.library, 2, 2) == light['bg']
    light_tint = check_library(light)
    idle = e.library._cards[registry.MIXER]
    pos = QPointF(idle.rect().center())
    app.sendEvent(idle, QEnterEvent(pos, idle.mapTo(e, pos), idle.mapToGlobal(pos)))
    assert card_surface(idle) == light['card']
    other = switch('#fff1d4', '#d99e76')
    assert card_surface(idle) == other['card'] != light['card']
    app.sendEvent(idle, QEvent(QEvent.Type.Leave))
    check_library(other)
    assert not e.undo.isEnabled()
    e.library._cards['wheel.hsv'].edit.click()
    page = e._elements
    dark = switch('#192337', '#f8eada')
    assert e.pages.currentWidget() == e._preview
    assert pixel(page, 2, 31) == dark['bg']
    assert not hasattr(page, '_scopes') and page._pid == 'wheel.hsv'
    assert page.tint.name() == dark['selected'] and page._spots['showSvLockButton'].isVisible()
    assert page._readout._bar_bg_color == w.readout_wheel._bar_bg_color
    assert page._wheel._ring_border_color == w.color_wheel._ring_border_color
    assert page._slider._border_color == w.lab_slider._border_color
    e.select(1)
    app.processEvents()
    assert pixel(e.pages.currentWidget(), 2, 2) == dark['bar_bg']
    assert pixel(e.pages.currentWidget(), 2, 28) == dark['bg']
    e.select(3)
    app.processEvents()
    assert e.flips.colors['bg'] == dark['bg'] and e.flips.colors['bar_bg'] == dark['bar_bg']
    e.select(2)
    w.cfg.update(perAppAppearanceEnabled=True, appAppearanceOverrides={'ps': {'ui-theme': 'white'}})
    w.set_appearance_preview_app('ps')
    app.processEvents()
    assert pixel(e.presets, 2, 2) == '#ffffff'
    # Sample inside the left padding, clear of the first glyph at fractional scale.
    assert pixel(e.app, 3, 6) == workspace_theme(w)['card']
    w.set_appearance_preview_app(None)
    app.processEvents()
    assert pixel(e.presets, 2, 2) == dark['bg']
    e.select(0)
    assert check_library(dark) != light_tint
    assert not e.undo.isEnabled()
    e.done.click()
    # The subprocess has no app.exec() loop to drain pending deletions. Tear
    # down live widgets and timers before Qt starts destroying its globals.
    for timer in w.findChildren(QTimer):
        timer.stop()
    w.hide()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
'''
