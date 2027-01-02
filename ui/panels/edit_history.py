"""Bounded, per-editor history of detached workspace snapshots (no Qt)."""
from __future__ import annotations

from collections.abc import Callable

# Main and floating sessions both capture (layout, session extras, picker view).
Snapshot = tuple[dict | None, dict, int | None]
Restore = Callable[[Snapshot], Snapshot]


class EditHistory:
    """Take ownership of snapshots already detached by the session on capture."""

    def __init__(self, limit: int = 40):
        if limit < 1:
            raise ValueError('limit must include at least the current snapshot')
        self._limit = limit
        self._undo: list[Snapshot] = []
        self._redo: list[Snapshot] = []
        self.current: Snapshot | None = None
        self.replaying = False

    def reset(self, initial: Snapshot | None = None) -> None:
        self._undo.clear()
        self._redo.clear()
        self.current = initial

    @property
    def past(self) -> list[Snapshot]:
        """The original undo stack, including the current snapshot."""
        return [*self._undo, self.current] if self.current is not None else []

    def states(self) -> list[Snapshot]:
        """Live references for in-place rebasing, with the current snapshot last."""
        return [*self._redo, *self.past]

    def _next(self, stack: list[Snapshot]) -> int | None:
        # A neighbour's edits can erase the only difference between steps.
        if self.current is not None:
            for index in range(len(stack) - 1, -1, -1):
                if stack[index][:2] != self.current[:2]:
                    return index
        return None

    @property
    def can_undo(self) -> bool:
        return self._next(self._undo) is not None

    @property
    def can_redo(self) -> bool:
        return self._next(self._redo) is not None

    def record(self, state: Snapshot) -> bool:
        if self.replaying:
            return False
        if self.current is not None:
            # Switching picker panes is context, not an edit or a new branch.
            if self.current[:2] == state[:2]:
                if self.current[2] != state[2]:
                    self.current = state
                return False
            self._undo.append(self.current)
            if len(self._undo) >= self._limit:
                self._undo.pop(0)
        self.current = state
        self._redo.clear()
        return True

    def undo(self, restore: Restore) -> bool:
        return self._replay(self._undo, self._redo, restore)

    def redo(self, restore: Restore) -> bool:
        return self._replay(self._redo, self._undo, restore)

    def _replay(self, source: list[Snapshot], destination: list[Snapshot], restore: Restore) -> bool:
        if self.replaying:
            return False
        index = self._next(source)
        before = self.current
        if index is None or before is None:
            return False
        # Restore may notify editors synchronously, fail, or normalize the
        # requested layout. Commit only after observing the final live state.
        self.replaying = True
        try:
            actual = restore(source[index])
        finally:
            self.replaying = False
        if self.current is not before or actual[:2] == before[:2]:
            return False
        del source[index:]
        destination.append(before)
        self.current = actual
        return True


def queue_history(owner):
    """Business action completed. Capture after the last synchronous remount."""
    if not getattr(owner, '_workspace_active', False) or getattr(owner, '_workspace_restoring', False):
        return
    for editor in (getattr(owner, 'workspace_editor', None), *getattr(owner, '_float_editors', {}).values()):
        request = getattr(editor, 'request_commit', None)
        if request is not None:
            request()
