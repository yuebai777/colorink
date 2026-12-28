"""Tests for backtick (`) and Alt+Space / modified-Alt hotkey support (Issue #6).

Covers:
1. ``parse_key_event`` for backtick (`Key_QuoteLeft`, `Key_AsciiTilde`,
   `Key_Dead_Grave`, and Windows `VK_OEM_3` scan-code-guarded fallback).
2. ``HotkeyButton`` capture for backtick combos, modified Delete/Backspace vs
   bare Delete/Backspace unbind, and Windows ``_AltSpaceCaptureFilter``
   (including Alt+Shift+Space, repeat suppression, hide/destroy cleanup).
3. Focused-window local shortcut handling for ``Alt+Space`` / ``Alt+Shift+Space``
   via ``LayoutMixin._handle_win_sys_space_message`` and ``MainWindow`` /
   ``FloatingPanelWindow`` ``nativeEvent``.
4. ``core.global_hotkeys`` binding, dead-key scan-code fallback, and live
   ``keyboard`` event dispatch for backtick and ``Alt+Space`` shortcuts.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from types import SimpleNamespace
from unittest import mock

import pytest
from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QLineEdit,
    QStackedWidget,
    QWidget,
)

from core import global_hotkeys, i18n
from ui import hotkey_button
from ui.hotkey_button import (
    HotkeyButton,
    _AltSpaceCaptureFilter,
    _KF_REPEAT,
    _SCAN_BACKTICK,
    _VK_CONTROL,
    _VK_OEM_3,
    _VK_SHIFT,
    _VK_SPACE,
    _WM_SYSCHAR,
    _WM_SYSKEYDOWN,
    capture_active,
    format_win_alt_space_hotkey,
    parse_key_event,
)
from ui.panels import registry
from ui.panels import tree as dock
from ui.panels.floating import FloatingPanelWindow
from ui.panels.host import PanelHost
from ui.window.layout import LayoutMixin


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    i18n.set_language(i18n.LANG_ZH)
    return QApplication.instance() or QApplication([])


@pytest.fixture
def safe_button(qapp, monkeypatch):
    """Create HotkeyButtons without grabbing the desktop's real mouse/keyboard."""
    for method in ("grabMouse", "grabKeyboard", "releaseMouse", "releaseKeyboard"):
        monkeypatch.setattr(HotkeyButton, method, lambda self: None)
    created: list[HotkeyButton] = []

    def _make(initial_val="Ctrl+Shift+1", allow_mouse=False):
        btn = HotkeyButton("testKey", initial_val, allow_mouse=allow_mouse)
        created.append(btn)
        return btn

    yield _make
    for btn in created:
        try:
            if btn.waiting_for_key:
                btn._cancel_capture()
            btn._remove_native_filter()
            btn.deleteLater()
        except RuntimeError:
            pass
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    hotkey_button._set_capture_active(False)


def _key_event(
    key,
    modifiers=Qt.KeyboardModifier.NoModifier,
    *,
    native_scan_code: int = 0,
    native_vk: int = 0,
    text: str = "",
):
    return QKeyEvent(
        QEvent.Type.KeyPress,
        key,
        modifiers,
        native_scan_code,
        native_vk,
        0,
        text,
    )


# ── 1. parse_key_event: backtick & modified keys ─────────────────────────────


@pytest.mark.parametrize(
    ("key", "mods", "expected"),
    [
        (Qt.Key.Key_QuoteLeft, Qt.KeyboardModifier.NoModifier, "`"),
        (Qt.Key.Key_AsciiTilde, Qt.KeyboardModifier.ShiftModifier, "Shift+`"),
        (Qt.Key.Key_QuoteLeft, Qt.KeyboardModifier.ControlModifier, "Ctrl+`"),
        (Qt.Key.Key_QuoteLeft, Qt.KeyboardModifier.AltModifier, "Alt+`"),
        (
            Qt.Key.Key_AsciiTilde,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
            "Ctrl+Shift+`",
        ),
        (
            Qt.Key.Key_QuoteLeft,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
            "Ctrl+Alt+`",
        ),
        (
            Qt.Key.Key_AsciiTilde,
            Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier,
            "Alt+Shift+`",
        ),
        (
            Qt.Key.Key_AsciiTilde,
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.ShiftModifier,
            "Ctrl+Alt+Shift+`",
        ),
        (Qt.Key.Key_Dead_Grave, Qt.KeyboardModifier.NoModifier, "`"),
        (Qt.Key.Key_Dead_Grave, Qt.KeyboardModifier.AltModifier, "Alt+`"),
    ],
)
def test_parse_key_event_backtick_combinations(key, mods, expected):
    ev = _key_event(key, mods, native_scan_code=_SCAN_BACKTICK, native_vk=_VK_OEM_3)
    assert parse_key_event(ev) == expected


@pytest.mark.skipif(sys.platform != "win32", reason="Windows VK_OEM_3 fallback")
def test_parse_key_event_win32_vk_oem3_fallback_respects_scan_code():
    # Chinese IME / alternate layout reporting Key_periodcentered on VK_OEM_3 + sc=41
    ev_sc41 = _key_event(
        Qt.Key.Key_periodcentered,
        Qt.KeyboardModifier.AltModifier,
        native_scan_code=_SCAN_BACKTICK,
        native_vk=_VK_OEM_3,
    )
    assert parse_key_event(ev_sc41) == "Alt+`"

    # Synthetic event without scan code (sc=0) still maps VK_OEM_3 -> `
    ev_sc0 = _key_event(
        Qt.Key.Key_unknown,
        Qt.KeyboardModifier.ShiftModifier,
        native_scan_code=0,
        native_vk=_VK_OEM_3,
    )
    assert parse_key_event(ev_sc0) == "Shift+`"

    # UK layout apostrophe uses VK_OEM_3 on scan code 40 — must NOT map to `
    ev_uk_apostrophe = _key_event(
        Qt.Key.Key_Apostrophe,
        Qt.KeyboardModifier.NoModifier,
        native_scan_code=40,
        native_vk=_VK_OEM_3,
    )
    assert parse_key_event(ev_uk_apostrophe) == ""


# ── 2. HotkeyButton: backtick, modified Delete/Backspace, Alt+Space capture ─


def test_hotkey_button_records_backtick_and_alt_combos(safe_button):
    btn = safe_button("Ctrl+Shift+1")
    recorded: list[str] = []
    btn.hotkeyChanged.connect(recorded.append)

    for ev, expected in [
        (_key_event(Qt.Key.Key_QuoteLeft, Qt.KeyboardModifier.NoModifier), "`"),
        (_key_event(Qt.Key.Key_AsciiTilde, Qt.KeyboardModifier.ShiftModifier), "Shift+`"),
        (_key_event(Qt.Key.Key_QuoteLeft, Qt.KeyboardModifier.AltModifier), "Alt+`"),
        (_key_event(Qt.Key.Key_A, Qt.KeyboardModifier.AltModifier), "Alt+A"),
    ]:
        btn._start_capture()
        assert capture_active() and btn.waiting_for_key
        btn.keyPressEvent(ev)
        assert not btn.waiting_for_key and not capture_active()
        assert btn.val == expected
        assert btn.text() == expected
        assert recorded[-1] == expected


def test_modified_delete_backspace_record_while_bare_keys_unbind(safe_button):
    btn = safe_button("Ctrl+Shift+1")
    recorded: list[str] = []
    btn.hotkeyChanged.connect(recorded.append)

    # Alt+Backspace and Ctrl+Delete (even with Windows KeypadModifier) bind normally.
    btn._start_capture()
    btn.keyPressEvent(_key_event(Qt.Key.Key_Backspace, Qt.KeyboardModifier.AltModifier))
    assert btn.val == "Alt+Backspace"
    assert recorded[-1] == "Alt+Backspace"

    btn._start_capture()
    btn.keyPressEvent(
        _key_event(
            Qt.Key.Key_Delete,
            Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.KeypadModifier,
        )
    )
    assert btn.val == "Alt+Delete"
    assert recorded[-1] == "Alt+Delete"

    # Bare Delete (with KeypadModifier, as Windows reports) still unbinds.
    btn._start_capture()
    btn.keyPressEvent(_key_event(Qt.Key.Key_Delete, Qt.KeyboardModifier.KeypadModifier))
    assert btn.val == ""
    assert recorded[-1] == ""


@pytest.mark.parametrize(
    ("down_vks", "expected"),
    [
        (set(), "Alt+Space"),
        ({_VK_SHIFT}, "Alt+Shift+Space"),
        ({_VK_CONTROL}, "Ctrl+Alt+Space"),
        ({_VK_CONTROL, _VK_SHIFT}, "Ctrl+Alt+Shift+Space"),
    ],
)
def test_format_win_alt_space_hotkey_preserves_modifiers(down_vks, expected):
    fake_state = lambda vk: 0x8000 if vk in down_vks else 0
    assert format_win_alt_space_hotkey(get_key_state=fake_state) == expected


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native MSG filter")
def test_alt_space_native_filter_captures_and_blocks_repeats(qapp, safe_button, monkeypatch):
    import ctypes.wintypes as wintypes

    btn = safe_button("Ctrl+Shift+1")
    recorded: list[str] = []
    btn.hotkeyChanged.connect(recorded.append)

    monkeypatch.setattr(hotkey_button, "format_win_alt_space_hotkey", lambda: "Alt+Shift+Space")
    btn._start_capture()
    flt = btn._native_filter_slot[0]
    assert isinstance(flt, _AltSpaceCaptureFilter)

    # Unrelated messages pass through untouched.
    other_msg = wintypes.MSG(message=_WM_SYSKEYDOWN, wParam=0x41, lParam=0)
    assert flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(other_msg)) == (False, 0)
    assert flt.nativeEventFilter(b"other_event", ctypes.addressof(other_msg)) == (False, 0)

    # Auto-repeat WM_SYSKEYDOWN(VK_SPACE) is swallowed without recording.
    repeat_msg = wintypes.MSG(message=_WM_SYSKEYDOWN, wParam=_VK_SPACE, lParam=_KF_REPEAT)
    assert flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(repeat_msg)) == (True, 0)
    qapp.processEvents()
    assert btn.waiting_for_key is True
    assert recorded == []

    # Fresh WM_SYSKEYDOWN(VK_SPACE) is swallowed and finishes on next loop turn.
    press_msg = wintypes.MSG(message=_WM_SYSKEYDOWN, wParam=_VK_SPACE, lParam=(1 << 29))
    assert flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(press_msg)) == (True, 0)
    # Paired WM_SYSCHAR(VK_SPACE) is also swallowed while still capturing.
    char_msg = wintypes.MSG(message=_WM_SYSCHAR, wParam=_VK_SPACE, lParam=(1 << 29))
    assert flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(char_msg)) == (True, 0)
    # Second press before timer ticks does not double-record.
    assert flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(press_msg)) == (True, 0)

    qapp.processEvents()
    assert btn.waiting_for_key is False
    assert not capture_active()
    assert btn._native_filter_slot[0] is None
    assert btn.val == "Alt+Shift+Space"
    assert recorded == ["Alt+Shift+Space"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native MSG filter")
def test_hotkey_button_hide_and_destroy_clean_up_native_filter(qapp, safe_button):
    import ctypes.wintypes as wintypes

    btn = safe_button("Space")
    btn.show()
    qapp.processEvents()
    btn._start_capture()
    assert btn._native_filter_slot[0] is not None
    assert capture_active()

    # Hiding while capturing cancels capture and detaches the native filter.
    btn.hide()
    qapp.processEvents()
    assert btn.waiting_for_key is False
    assert not capture_active()
    assert btn._native_filter_slot[0] is None

    # Destroying mid-capture after scheduling a deferred Alt+Space callback
    # detaches the filter and does not raise RuntimeError when the timer fires.
    btn2 = HotkeyButton("testKey", "Space")
    btn2._start_capture()
    slot = btn2._native_filter_slot
    flt = slot[0]
    assert flt is not None
    press_msg = wintypes.MSG(message=_WM_SYSKEYDOWN, wParam=_VK_SPACE, lParam=(1 << 29))
    assert flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(press_msg)) == (True, 0)
    btn2.deleteLater()
    qapp.sendPostedEvents(btn2, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    assert slot[0] is None
    # Deferred timer fired safely without crashing; clear global capture flag if needed.
    hotkey_button._set_capture_active(False)


# ── 3. Focused local hover shortcuts for backtick and Alt+Space ──────────────


class _LocalShortcutWindow(LayoutMixin):
    def __init__(self, host, wheel, hotkey="Alt+Space", lab_hotkey=""):
        self.cfg = {"toggleLabKey": hotkey, "toggleLabLocalKey": lab_hotkey}
        self.panel_host = host
        self.stack = QStackedWidget()
        self.color_wheel = wheel
        self.stack.addWidget(wheel)
        self.stack.setGeometry(2000, 2000, 320, 320)
        self.stack.show()
        self.pane_lab = QWidget()
        self.floating_windows = lambda: {}
        self.picker_toggles = 0
        self._last_local_view_ts = 0.0
        QApplication.processEvents()

    def toggle_picker_mode(self):
        self.picker_toggles += 1


@pytest.fixture
def local_window(qapp):
    made: dict = {}
    rgb = registry.slider_panel_id("RGB")
    hsv = registry.slider_panel_id("HSV")
    hsl = registry.slider_panel_id("HSL")
    host = PanelHost(lambda pid: made.setdefault(pid, QLabel(pid)))
    host.set_tree(dock.Tabs((), 0, ((rgb,), (hsv,), (hsl,))))
    host.setGeometry(0, 0, 240, 360)
    host.show()
    QApplication.processEvents()
    tabs = host._tabs[0][0]
    wheel = QWidget()
    win = _LocalShortcutWindow(host, wheel)
    yield win, host, tabs
    win.stack.hide()
    host.hide()
    host.deleteLater()
    win.stack.deleteLater()


def test_local_view_key_matches_backtick_and_shift_backtick(local_window):
    win, _host, tabs = local_window
    center = tabs.mapToGlobal(tabs.rect().center())

    win.cfg["toggleLabKey"] = "`"
    with mock.patch("ui.window.layout.QCursor.pos", return_value=center):
        assert LayoutMixin._maybe_handle_local_view_key(
            win, _key_event(Qt.Key.Key_QuoteLeft)
        ) is True
    assert tabs.currentIndex() == 1

    win.cfg["toggleLabKey"] = "Shift+`"
    with mock.patch("ui.window.layout.QCursor.pos", return_value=center):
        assert LayoutMixin._maybe_handle_local_view_key(
            win, _key_event(Qt.Key.Key_AsciiTilde, Qt.KeyboardModifier.ShiftModifier)
        ) is True
    assert tabs.currentIndex() == 2


def test_local_win_sys_space_switches_tab_and_swallows_paired_syschar(local_window, monkeypatch):
    win, _host, tabs = local_window
    center = tabs.mapToGlobal(tabs.rect().center())
    win.cfg["toggleLabKey"] = "Alt+Space"
    monkeypatch.setattr("ui.window.layout.format_win_alt_space_hotkey", lambda: "Alt+Space")

    with mock.patch("ui.window.layout.QCursor.pos", return_value=center):
        # Fresh WM_SYSKEYDOWN(VK_SPACE) triggers tab switch and swallows message.
        assert win._handle_win_sys_space_message(_WM_SYSKEYDOWN, _VK_SPACE, 1 << 29) is True
        assert tabs.currentIndex() == 1
        # Paired WM_SYSCHAR(VK_SPACE) is swallowed once, then cleared.
        assert win._handle_win_sys_space_message(_WM_SYSCHAR, _VK_SPACE, 1 << 29) is True
        assert win._handle_win_sys_space_message(_WM_SYSCHAR, _VK_SPACE, 1 << 29) is False
        # Auto-repeat swallows without double-advancing the tab.
        assert win._handle_win_sys_space_message(
            _WM_SYSKEYDOWN, _VK_SPACE, (1 << 29) | _KF_REPEAT
        ) is True
        assert tabs.currentIndex() == 1

    # When toggleLabKey is NOT Alt+Space, do not hijack Windows' system menu.
    win.cfg["toggleLabKey"] = "Space"
    assert win._handle_win_sys_space_message(_WM_SYSKEYDOWN, _VK_SPACE, 1 << 29) is False


def test_local_win_sys_space_skips_text_input_and_capture(local_window, monkeypatch):
    win, _host, tabs = local_window
    center = tabs.mapToGlobal(tabs.rect().center())
    win.cfg["toggleLabKey"] = "Alt+Space"
    monkeypatch.setattr("ui.window.layout.format_win_alt_space_hotkey", lambda: "Alt+Space")

    # Skips during hotkey capture.
    hotkey_button._set_capture_active(True)
    try:
        with mock.patch("ui.window.layout.QCursor.pos", return_value=center):
            assert win._handle_win_sys_space_message(_WM_SYSKEYDOWN, _VK_SPACE, 1 << 29) is False
    finally:
        hotkey_button._set_capture_active(False)

    # Skips when a QLineEdit has focus.
    edit = QLineEdit()
    try:
        with mock.patch("ui.window.layout.QApplication.focusWidget", return_value=edit), \
             mock.patch("ui.window.layout.QCursor.pos", return_value=center):
            assert win._handle_win_sys_space_message(_WM_SYSKEYDOWN, _VK_SPACE, 1 << 29) is False
    finally:
        edit.deleteLater()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows nativeEvent dispatch")
def test_main_and_floating_native_event_route_sys_space(qapp):
    import ctypes.wintypes as wintypes
    from ui.main_window import MainWindow

    calls = []
    stub = SimpleNamespace(
        _handle_win_sys_space_message=lambda m, w, l: (calls.append((m, w, l)), True)[1]
    )
    msg = wintypes.MSG(message=_WM_SYSKEYDOWN, wParam=_VK_SPACE, lParam=(1 << 29))
    assert MainWindow.nativeEvent(stub, b"windows_generic_MSG", ctypes.addressof(msg)) == (True, 0)
    assert calls == [(_WM_SYSKEYDOWN, _VK_SPACE, 1 << 29)]

    owner_calls = []

    class _Owner(QWidget):
        def _handle_win_sys_space_message(self, m, w, l):
            owner_calls.append((m, w, l))
            return True

    owner = _Owner()
    panel = FloatingPanelWindow("sliders.rgb", "RGB", parent=owner, no_focus=True)
    try:
        assert panel.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg)) == (True, 0)
        assert owner_calls == [(_WM_SYSKEYDOWN, _VK_SPACE, 1 << 29)]
    finally:
        panel.deleteLater()
        owner.deleteLater()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


# ── 4. global_hotkeys: binding, dead-key fallback, and live hook dispatch ────


@pytest.mark.skipif(sys.platform != "win32", reason="Windows scan-code fallback")
def test_global_hotkeys_backtick_scan_code_fallback(monkeypatch):
    assert global_hotkeys._to_keyboard_hotkey("`") == 41
    assert global_hotkeys._to_keyboard_hotkey("alt+`") == ("alt", 41)
    assert global_hotkeys._to_keyboard_hotkey("ctrl+shift+`") == ("ctrl", "shift", 41)
    assert global_hotkeys._to_keyboard_hotkey("ctrl+alt+shift+,") == "ctrl+alt+shift+comma"

    registered = []
    removed = []

    def fake_add(spec, cb, suppress=False):
        if isinstance(spec, str) and "`" in spec:
            raise ValueError("dead-key layout missing '`'")
        registered.append(spec)
        return spec

    def fake_remove(spec):
        if isinstance(spec, str) and "`" in spec:
            raise KeyError(spec)
        removed.append(spec)

    monkeypatch.setattr(global_hotkeys.keyboard, "add_hotkey", fake_add)
    monkeypatch.setattr(global_hotkeys.keyboard, "remove_hotkey", fake_remove)
    monkeypatch.setattr(global_hotkeys._win_hooks, "ensure_hooks_alive", lambda **kw: True)
    saved_bound = dict(global_hotkeys._bound_hotkeys)
    global_hotkeys._bound_hotkeys.clear()
    try:
        global_hotkeys.bind_hotkey("pickKey", "Alt+`")
        assert registered == [("alt", 41)]
        assert global_hotkeys._bound_hotkeys["pickKey"] == "alt+`"

        global_hotkeys.bind_hotkey("pickKey", "`")
        assert registered == [("alt", 41), 41]
        assert removed == [("alt", 41)]
        assert global_hotkeys._bound_hotkeys["pickKey"] == "`"
    finally:
        global_hotkeys._bound_hotkeys.clear()
        global_hotkeys._bound_hotkeys.update(saved_bound)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook integration")
@pytest.mark.parametrize(
    ("hotkey_str", "events"),
    [
        ("`", [(41, "`")]),
        ("Shift+`", [(42, "shift"), (41, "~")]),
        ("Alt+`", [(56, "alt"), (41, "`")]),
        ("Alt+Space", [(56, "alt"), (57, "space")]),
        ("Alt+Shift+Space", [(56, "alt"), (42, "shift"), (57, "space")]),
    ],
)
def test_global_hotkeys_live_dispatch_backtick_and_alt_space(qapp, hotkey_str, events):
    import keyboard
    from keyboard._keyboard_event import KEY_DOWN, KEY_UP, KeyboardEvent

    fired: list[str] = []
    signals = global_hotkeys.get_hotkey_signals()
    signals.triggered.connect(fired.append)
    try:
        global_hotkeys.unbind_all()
        global_hotkeys.bind_hotkey("pickKey", hotkey_str)
        assert global_hotkeys._bound_hotkeys.get("pickKey") == hotkey_str.lower()

        for sc, name in events:
            keyboard._listener.direct_callback(KeyboardEvent(KEY_DOWN, scan_code=sc, name=name))
            time.sleep(0.01)
        for sc, name in reversed(events):
            keyboard._listener.direct_callback(KeyboardEvent(KEY_UP, scan_code=sc, name=name))
            time.sleep(0.01)
        time.sleep(0.08)
        qapp.processEvents()

        assert "pickKey" in fired, f"{hotkey_str!r} failed to trigger global hotkey"
    finally:
        try:
            signals.triggered.disconnect(fired.append)
        except Exception:
            pass
        global_hotkeys.unbind_all()
