"""Per-slot bounded color edit undo/redo stack (pure Python, zero Qt)."""

from __future__ import annotations

RGB = tuple[int, int, int]


def _clamp_rgb(rgb: tuple[int, int, int]) -> RGB:
    return (
        max(0, min(255, int(rgb[0]))),
        max(0, min(255, int(rgb[1]))),
        max(0, min(255, int(rgb[2]))),
    )


class ColorHistoryStack:
    """Independent bounded undo/redo history stacks for ``fg`` and ``bg`` slots."""

    def __init__(self, capacity: int = 20) -> None:
        self._capacity: int = max(2, int(capacity))
        self._stacks: dict[str, list[RGB]] = {"fg": [], "bg": []}
        self._cursors: dict[str, int] = {"fg": -1, "bg": -1}

    @property
    def capacity(self) -> int:
        return self._capacity

    def _slot_key(self, slot: str) -> str:
        return "bg" if slot == "bg" else "fg"

    def seed(self, slot: str, rgb: tuple[int, int, int]) -> None:
        """Reset *slot* to a single initial color without creating an undo entry."""
        key = self._slot_key(slot)
        self._stacks[key] = [_clamp_rgb(rgb)]
        self._cursors[key] = 0

    def push(self, slot: str, rgb: tuple[int, int, int]) -> bool:
        """Record a settled color on *slot*.

        Deduplicates consecutive identical colors, truncates any forward redo
        branch, and evicts the oldest entry when exceeding ``capacity``.
        Returns True if a new entry was appended.
        """
        key = self._slot_key(slot)
        color = _clamp_rgb(rgb)
        stack = self._stacks[key]
        cursor = self._cursors[key]

        if 0 <= cursor < len(stack) and stack[cursor] == color:
            return False

        if cursor + 1 < len(stack):
            del stack[cursor + 1 :]

        stack.append(color)
        if len(stack) > self._capacity:
            overflow = len(stack) - self._capacity
            del stack[:overflow]
        self._cursors[key] = len(stack) - 1
        return True

    def can_undo(self, slot: str) -> bool:
        key = self._slot_key(slot)
        return self._cursors[key] > 0

    def can_redo(self, slot: str) -> bool:
        key = self._slot_key(slot)
        return 0 <= self._cursors[key] < len(self._stacks[key]) - 1

    def undo(self, slot: str) -> RGB | None:
        key = self._slot_key(slot)
        if self._cursors[key] <= 0:
            return None
        self._cursors[key] -= 1
        return self._stacks[key][self._cursors[key]]

    def redo(self, slot: str) -> RGB | None:
        key = self._slot_key(slot)
        if self._cursors[key] + 1 >= len(self._stacks[key]):
            return None
        self._cursors[key] += 1
        return self._stacks[key][self._cursors[key]]

    def current(self, slot: str) -> RGB | None:
        key = self._slot_key(slot)
        cursor = self._cursors[key]
        stack = self._stacks[key]
        return stack[cursor] if 0 <= cursor < len(stack) else None

    def entries(self, slot: str) -> list[RGB]:
        return list(self._stacks[self._slot_key(slot)])

    def clear(self, slot: str | None = None) -> None:
        if slot is None:
            for key in ("fg", "bg"):
                self._stacks[key].clear()
                self._cursors[key] = -1
        else:
            key = self._slot_key(slot)
            self._stacks[key].clear()
            self._cursors[key] = -1
