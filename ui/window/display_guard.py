"""Display-topology anchor & sleep-safe placement coordinator.

Tracks the last user- or workspace-committed screen anchor for the main window
and every floating window so monitor sleep / DisplayPort hot-unplug events
never permanently overwrite saved coordinates with primary-monitor fallback
positions, and windows automatically return to their original monitor once it
comes back online — unless the user explicitly dragged them elsewhere in the
meantime.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Callable

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtWidgets import QApplication

MAIN_WINDOW_KEY = "__main__"


def floating_window_key(panel_id: str) -> str:
    return f"float:{panel_id}"


@dataclass
class WindowAnchor:
    """Last committed placement for one top-level window."""

    key: str
    screen_name: str
    rel_x: int
    rel_y: int
    abs_x: int
    abs_y: int
    width: int
    height: int
    displaced: bool = False
    sleep_snapshot: bool = False
    updated_at: float = 0.0


def _screen_name(screen) -> str:
    try:
        name = screen.name()
        return str(name).strip() if name else ""
    except Exception:
        return ""


def _screen_available_rect(screen) -> QRect:
    try:
        avail = screen.availableGeometry()
        if avail.isValid() and not avail.isEmpty():
            return QRect(avail)
    except Exception:
        pass
    try:
        geom = screen.geometry()
        if geom.isValid() and not geom.isEmpty():
            return QRect(geom)
    except Exception:
        pass
    return QRect()


def _screen_full_rect(screen) -> QRect:
    try:
        geom = screen.geometry()
        if geom.isValid() and not geom.isEmpty():
            return QRect(geom)
    except Exception:
        pass
    return _screen_available_rect(screen)


def _best_screen_for_rect(rect: QRect, screens: list):
    """Return the screen with the largest overlap with *rect*, or None if off-screen."""
    if not screens:
        return None
    best = None
    best_area = 0
    for screen in screens:
        sg = _screen_full_rect(screen)
        hit = sg.intersected(rect)
        area = max(0, hit.width()) * max(0, hit.height())
        if area > best_area:
            best_area = area
            best = screen
    if best is not None:
        return best
    center = rect.center()
    for screen in screens:
        if _screen_full_rect(screen).contains(center):
            return screen
    return None


def _clamp_to_available(x: int, y: int, width: int, height: int, avail: QRect) -> tuple[int, int]:
    """Keep the top title strip reachable inside *avail* without disturbing valid overhang."""
    if not avail.isValid() or avail.isEmpty():
        return int(x), int(y)
    w = max(1, int(width))
    h = max(1, int(height))
    strip_h = min(40, h)
    min_w = min(80, w)
    min_h = min(20, strip_h)
    top_strip = QRect(int(x), int(y), w, strip_h)
    hit = avail.intersected(top_strip)
    if hit.width() >= min_w and hit.height() >= min_h:
        return int(x), int(y)
    max_x = max(avail.left(), avail.right() - w + 1)
    max_y = max(avail.top(), avail.bottom() - min(h, avail.height()) + 1)
    clamped_x = max(avail.left(), min(int(x), max_x))
    clamped_y = max(avail.top(), min(int(y), max_y))
    return clamped_x, clamped_y


class DisplayPlacementGuard:
    """Coordinate monitor-aware window anchors across sleep and topology shifts."""

    def __init__(self, screens_fn: Callable[[], list] | None = None) -> None:
        self._screens_fn = screens_fn or (lambda: list(QApplication.screens()))
        self._anchors: dict[str, WindowAnchor] = {}
        self._suspended: bool = False
        self._persistence_frozen: bool = False

    def screens(self) -> list:
        try:
            return list(self._screens_fn() or ())
        except Exception:
            return []

    def anchor(self, key: str) -> WindowAnchor | None:
        return self._anchors.get(key)

    def is_displaced(self, key: str) -> bool:
        anchor = self._anchors.get(key)
        return bool(anchor is not None and anchor.displaced)

    def has_displaced(self) -> bool:
        return any(anchor.displaced for anchor in self._anchors.values())

    @property
    def persistence_frozen(self) -> bool:
        return self._persistence_frozen or self._suspended

    def forget(self, key: str) -> None:
        self._anchors.pop(key, None)
        if not self._suspended and not self.has_displaced():
            self._persistence_frozen = False

    def migrate(self, old_key: str, new_key: str) -> None:
        """Move an existing anchor from *old_key* to *new_key* (e.g. leader change)."""
        if old_key == new_key:
            return
        anchor = self._anchors.pop(old_key, None)
        if anchor is not None:
            anchor.key = new_key
            self._anchors[new_key] = anchor
        if not self._suspended and not self.has_displaced():
            self._persistence_frozen = False

    def _window_rect(self, window, *, home_pos: QPoint | None = None) -> tuple[int, int, int, int]:
        x = int(home_pos.x()) if home_pos is not None else int(window.x())
        y = int(home_pos.y()) if home_pos is not None else int(window.y())
        w = max(1, int(window.width()))
        h = max(1, int(window.height()))
        return x, y, w, h

    def commit_rect(
        self,
        key: str,
        rect: tuple[int, int, int, int],
        *,
        reason: str = "user",
    ) -> WindowAnchor:
        """Record an explicit user/workspace/startup target rect as the new anchor."""
        x, y, w, h = (int(v) for v in rect)
        screens = self.screens()
        target_rect = QRect(x, y, max(1, w), max(1, h))
        screen = _best_screen_for_rect(target_rect, screens)
        now = time.monotonic()
        if screen is not None:
            avail = _screen_available_rect(screen)
            anchor = WindowAnchor(
                key=key,
                screen_name=_screen_name(screen),
                rel_x=x - avail.x(),
                rel_y=y - avail.y(),
                abs_x=x,
                abs_y=y,
                width=max(1, w),
                height=max(1, h),
                displaced=False,
                sleep_snapshot=False,
                updated_at=now,
            )
        elif screens and reason == "workspace":
            # Keep the monitor identity if an existing home has just gone offline.
            return self.record_offscreen_anchor(key, rect)
        else:
            # Target rect lies off every currently online screen (e.g. startup
            # or workspace switch while the secondary monitor is still asleep).
            anchor = WindowAnchor(
                key=key,
                screen_name="",
                rel_x=0,
                rel_y=0,
                abs_x=x,
                abs_y=y,
                width=max(1, w),
                height=max(1, h),
                displaced=bool(screens),
                sleep_snapshot=False,
                updated_at=now,
            )
        self._anchors[key] = anchor
        if reason in ("user", "user_drag", "workspace") and not self._suspended:
            if not self.has_displaced():
                self._persistence_frozen = False
        return anchor

    def commit_window(
        self,
        key: str,
        window,
        *,
        reason: str = "user",
        home_pos: QPoint | None = None,
    ) -> WindowAnchor:
        rect = self._window_rect(window, home_pos=home_pos)
        return self.commit_rect(key, rect, reason=reason)

    def record_offscreen_anchor(
        self,
        key: str,
        rect: tuple[int, int, int, int],
    ) -> WindowAnchor:
        """Preserve an off-screen saved rect as a displaced anchor awaiting its screen."""
        x, y, w, h = (int(v) for v in rect)
        existing = self._anchors.get(key)
        screen_name = existing.screen_name if (existing and existing.abs_x == x and existing.abs_y == y) else ""
        rel_x = existing.rel_x if screen_name else 0
        rel_y = existing.rel_y if screen_name else 0
        anchor = WindowAnchor(
            key=key,
            screen_name=screen_name,
            rel_x=rel_x,
            rel_y=rel_y,
            abs_x=x,
            abs_y=y,
            width=max(1, w),
            height=max(1, h),
            displaced=True,
            sleep_snapshot=False,
            updated_at=time.monotonic(),
        )
        self._anchors[key] = anchor
        return anchor

    def _find_target_screen(self, anchor: WindowAnchor, screens: list):
        if not screens:
            return None
        if anchor.screen_name:
            for screen in screens:
                if _screen_name(screen) == anchor.screen_name:
                    return screen
        # Fallback: match if Windows renamed the display device (e.g. DISPLAY2 ->
        # DISPLAY3) or if the anchor was recorded from raw off-screen config
        # coordinates while the target screen was offline.
        anchor_rect = QRect(anchor.abs_x, anchor.abs_y, max(1, anchor.width), max(1, anchor.height))
        pt = QPoint(anchor.abs_x, anchor.abs_y)
        for screen in screens:
            sg = _screen_full_rect(screen)
            if sg.contains(pt) or sg.contains(anchor_rect.center()):
                return screen
        return None

    def on_suspend(
        self,
        windows: dict[str, object] | None = None,
        *,
        home_pos_fn: Callable[[object], QPoint | None] | None = None,
    ) -> None:
        """Snapshot non-displaced window positions before sleep / display-off."""
        self._suspended = True
        self._persistence_frozen = True
        if not windows:
            return
        screens = self.screens()
        for key, win in windows.items():
            if win is None:
                continue
            existing = self._anchors.get(key)
            if existing is not None and existing.displaced:
                # Never overwrite a pre-displacement secondary anchor with a
                # primary fallback coordinate.
                continue
            home_pos = home_pos_fn(win) if callable(home_pos_fn) else None
            x, y, w, h = self._window_rect(win, home_pos=home_pos)
            screen = _best_screen_for_rect(QRect(x, y, w, h), screens)
            avail = _screen_available_rect(screen) if screen is not None else QRect()
            self._anchors[key] = WindowAnchor(
                key=key,
                screen_name=_screen_name(screen) if screen is not None else (existing.screen_name if existing else ""),
                rel_x=(x - avail.x()) if screen is not None else (existing.rel_x if existing else 0),
                rel_y=(y - avail.y()) if screen is not None else (existing.rel_y if existing else 0),
                abs_x=x,
                abs_y=y,
                width=w,
                height=h,
                displaced=False,
                sleep_snapshot=True,
                updated_at=time.monotonic(),
            )

    def on_topology_changed(
        self,
        windows: dict[str, object] | None = None,
        *,
        home_pos_fn: Callable[[object], QPoint | None] | None = None,
    ) -> None:
        """Mark anchors displaced when their monitor vanishes or OS relocates them."""
        screens = self.screens()
        self._persistence_frozen = True
        for key, anchor in self._anchors.items():
            target_screen = self._find_target_screen(anchor, screens)
            if target_screen is None:
                anchor.displaced = True
                continue
            if windows and key in windows and windows[key] is not None:
                win = windows[key]
                home_pos = home_pos_fn(win) if callable(home_pos_fn) else None
                wx = int(home_pos.x()) if home_pos is not None else int(win.x())
                wy = int(home_pos.y()) if home_pos is not None else int(win.y())
                if (self._suspended or anchor.sleep_snapshot) and (
                    abs(wx - anchor.abs_x) > 2 or abs(wy - anchor.abs_y) > 2
                ):
                    anchor.displaced = True

    def on_resume(
        self,
        windows: dict[str, object] | None = None,
        *,
        home_pos_fn: Callable[[object], QPoint | None] | None = None,
    ) -> None:
        """Detect OS-induced drift during sleep before scheduled restoration runs."""
        self._suspended = False
        self.on_topology_changed(windows, home_pos_fn=home_pos_fn)

    def restore_displaced_windows(
        self,
        windows: dict[str, object],
        *,
        popup_state=None,
        is_busy_fn: Callable[[], bool] | None = None,
    ) -> list[str]:
        """Restore displaced windows whose target monitor is back online."""
        if callable(is_busy_fn) and is_busy_fn():
            return []
        screens = self.screens()
        if not screens:
            return []

        restored: list[str] = []
        for key, win in windows.items():
            if win is None:
                continue
            anchor = self._anchors.get(key)
            if anchor is None or not anchor.displaced:
                continue
            target_screen = self._find_target_screen(anchor, screens)
            if target_screen is None:
                continue

            avail = _screen_available_rect(target_screen)
            if anchor.screen_name and _screen_name(target_screen) == anchor.screen_name:
                desired_x = avail.x() + anchor.rel_x
                desired_y = avail.y() + anchor.rel_y
            else:
                desired_x = anchor.abs_x
                desired_y = anchor.abs_y

            w = max(1, int(win.width()))
            h = max(1, int(win.height()))
            tx, ty = _clamp_to_available(desired_x, desired_y, w, h, avail)

            if popup_state is not None and getattr(popup_state, "window", None) is win:
                # Never yank an actively summoned popup away from the user's cursor;
                # update its home position so dismiss snaps back to the restored screen.
                popup_state.orig_pos = QPoint(tx, ty)
            elif (int(win.x()), int(win.y())) != (tx, ty):
                win.move(tx, ty)
                settle = getattr(win, "_schedule_settle", None)
                if callable(settle):
                    settle(width_changed=False)

            anchor.screen_name = _screen_name(target_screen)
            anchor.rel_x = tx - avail.x()
            anchor.rel_y = ty - avail.y()
            anchor.abs_x = tx
            anchor.abs_y = ty
            anchor.width = w
            anchor.height = h
            anchor.displaced = False
            anchor.sleep_snapshot = False
            anchor.updated_at = time.monotonic()
            restored.append(key)

        if not self._suspended and not self.has_displaced():
            self._persistence_frozen = False
        return restored

    def persisted_pos(
        self,
        key: str,
        window,
        *,
        home_pos: QPoint | None = None,
    ) -> tuple[int, int]:
        """Return the coordinates that should be saved to disk for *window*."""
        live_x = int(home_pos.x()) if home_pos is not None else int(window.x())
        live_y = int(home_pos.y()) if home_pos is not None else int(window.y())
        anchor = self._anchors.get(key)
        if anchor is not None and (anchor.displaced or self._persistence_frozen or self._suspended):
            return int(anchor.abs_x), int(anchor.abs_y)
        return live_x, live_y

    def persisted_rect(
        self,
        key: str,
        current_rect: tuple[int, int, int, int],
        *,
        home_pos: QPoint | None = None,
    ) -> tuple[int, int, int, int]:
        """Return the rect that should be saved to disk for a floating window."""
        cx, cy, cw, ch = (int(v) for v in current_rect)
        live_x = int(home_pos.x()) if home_pos is not None else cx
        live_y = int(home_pos.y()) if home_pos is not None else cy
        anchor = self._anchors.get(key)
        if anchor is not None and (anchor.displaced or self._persistence_frozen or self._suspended):
            return int(anchor.abs_x), int(anchor.abs_y), cw, ch
        return live_x, live_y, cw, ch
