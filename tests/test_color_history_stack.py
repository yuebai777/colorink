"""Tests for ui.color_history_stack and ColorSlotsMixin / HotkeyMixin undo/redo."""

from __future__ import annotations

from ui.color_history_stack import ColorHistoryStack
from ui.color_model import ColorState
from ui.window.color_slots_mixin import ColorSlotsMixin
from ui.window.hotkey_mixin import HotkeyMixin


def test_color_history_stack_dedup_undo_redo_and_truncation():
    stack = ColorHistoryStack(capacity=20)
    stack.seed("fg", (10, 10, 10))
    assert stack.current("fg") == (10, 10, 10)
    assert not stack.can_undo("fg")
    assert not stack.can_redo("fg")

    # Duplicate adjacent color is ignored
    assert stack.push("fg", (10, 10, 10)) is False
    assert stack.push("fg", (20, 30, 40)) is True
    assert stack.push("fg", (20, 30, 40)) is False
    assert stack.push("fg", (50, 60, 70)) is True

    assert stack.undo("fg") == (20, 30, 40)
    assert stack.can_redo("fg") is True

    # Pushing a new color after undo truncates the redo branch
    assert stack.push("fg", (90, 100, 110)) is True
    assert stack.can_redo("fg") is False
    assert stack.entries("fg") == [(10, 10, 10), (20, 30, 40), (90, 100, 110)]

    assert stack.undo("fg") == (20, 30, 40)
    assert stack.undo("fg") == (10, 10, 10)
    assert stack.undo("fg") is None
    assert stack.redo("fg") == (20, 30, 40)
    assert stack.redo("fg") == (90, 100, 110)
    assert stack.redo("fg") is None


def test_color_history_stack_capacity_and_slot_isolation():
    stack = ColorHistoryStack(capacity=20)
    stack.seed("fg", (0, 0, 0))
    stack.seed("bg", (255, 255, 255))

    for i in range(1, 26):
        stack.push("fg", (i, i, i))

    entries = stack.entries("fg")
    assert len(entries) == 20
    assert entries[0] == (6, 6, 6)
    assert entries[-1] == (25, 25, 25)
    assert stack.entries("bg") == [(255, 255, 255)]
    assert stack.undo("bg") is None

    stack.push("bg", (100, 120, 140))
    assert stack.undo("bg") == (255, 255, 255)
    assert stack.current("fg") == (25, 25, 25)


class _UndoHost(ColorSlotsMixin, HotkeyMixin):
    def __init__(self):
        self.active_slot = "fg"
        self.color_state = ColorState()
        self.color_undo_stack = ColorHistoryStack(capacity=20)
        self.color_undo_stack.seed("fg", (10, 20, 30))
        self.color_undo_stack.push("fg", (200, 100, 50))
        self.projected = []

    def _project_color(self, color, source=""):
        self.projected.append((color.rgb, source))


def test_mixin_undo_redo_and_hotkey_dispatch():
    host = _UndoHost()
    host.on_hotkey_triggered("colorUndoKey")
    assert host.projected[-1] == ((10, 20, 30), "undo")

    host.on_hotkey_triggered("colorRedoKey")
    assert host.projected[-1] == ((200, 100, 50), "redo")

    # Further redo is a no-op returning False
    assert host.redo_color_edit() is False
    assert len(host.projected) == 2
