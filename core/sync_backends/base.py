"""Unified sync backend protocol, data records, and shared Win32 helpers."""

from __future__ import annotations

import ctypes
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class BackendCapabilities:
    """Feature flags advertised by a drawing-software sync backend."""

    mode: str
    dual_slot_write: bool = False
    transparent_write: bool = False
    brush_clear_transparent: bool = False
    standalone_active_slot_sync: bool = False
    hsv_echo_dedup: bool = False
    active_slot_echo_guard: bool = False


@dataclass(slots=True)
class WritePayload:
    """Normalized per-slot color write request passed to a backend."""

    rgb: tuple[int, int, int]
    hsv_u32: tuple[int, int, int] | None = None
    source_space: str | None = None
    source_values: Any = None
    transparent: bool = False
    old_color: tuple[int, int, int] | None = None
    slot_change: bool = False
    activate: bool = True

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> WritePayload:
        r, g, b = raw["rgb"]
        return cls(
            rgb=(r, g, b),
            hsv_u32=raw.get("hsv_u32"),
            source_space=raw.get("source_space"),
            source_values=raw.get("source_values"),
            transparent=bool(raw.get("transparent", False)),
            old_color=raw.get("old_color"),
            slot_change=bool(raw.get("slot_change", False)),
            activate=bool(raw.get("activate", True)),
        )


def write_succeeded(result: Any) -> bool:
    """Treat explicit False as write failure; True or legacy mock None as success."""
    return result is not False


@dataclass(slots=True)
class PollResult:
    """Result returned from one backend ``poll_state()`` cycle."""

    connected: bool = False
    colors: list[Mapping[str, Any]] = field(default_factory=list)
    error_text: str = ""
    permission_issue: bool = False
    transparent_updates: list[tuple[int, bool]] = field(default_factory=list)
    active_slot_changed_to: int | None = None
    clear_write_ts: bool = False
    companion_reconnect_reason: str | None = None


def rgb_close(a: tuple | None, b: tuple | None, tolerance: int = 2) -> bool:
    """Return True when two RGB triples match within *tolerance* per channel."""
    if a is None or b is None:
        return False
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


def sai_picker_source(payload: WritePayload | Mapping[str, Any]) -> tuple[str, Any] | None:
    """Extract ``(source_space, source_values)`` when both are present."""
    if isinstance(payload, WritePayload):
        space = payload.source_space
        values = payload.source_values
    else:
        space = payload.get("source_space")
        values = payload.get("source_values")
    return (space, values) if space and values else None


def detect_foreground_painting(pid: int | None) -> tuple[bool, bool]:
    """Check whether *pid* is foreground with a non-Alt pen/mouse drag active.

    Returns ``(is_physically_painting, is_fg_or_self)``.
    """
    is_painting = False
    fg_active = True
    try:
        if pid and ctypes is not None:
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            if hwnd:
                fg_pid = ctypes.c_ulong()
                ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
                fg_val = int(fg_pid.value or 0)
                fg_active = (fg_val == pid) or (fg_val == os.getpid())
                if fg_val == pid:
                    if ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000:
                        is_alt = bool(ctypes.windll.user32.GetAsyncKeyState(0x12) & 0x8000)
                        if not is_alt:
                            is_painting = True
    except Exception:
        pass
    return is_painting, fg_active


class SyncBackend(Protocol):
    """Protocol implemented by each drawing-software sync adapter."""

    capabilities: BackendCapabilities

    def active_pid(self) -> int | None: ...
    def on_enter(self, active_hint: int) -> None: ...
    def on_leave(self, active_hint: int) -> None: ...
    def on_disable(self) -> None: ...
    def on_stop(self) -> None: ...
    def on_run_start(self) -> None: ...
    def pre_tick(self) -> None: ...
    def supports_dual_write(self) -> bool: ...
    def write_dual(self, p0: WritePayload, p1: WritePayload) -> bool: ...
    def write_single(self, color_index: int, payload: WritePayload) -> bool: ...
    def sync_active_slot(self, target_slot: int) -> None: ...
    def poll_state(self) -> PollResult: ...


class BaseSyncBackend:
    """Base adapter holding only the owning ``MemorySyncThread`` reference.

    Clients are resolved dynamically via ``_client()`` on every call so test
    harnesses can swap ``thread.<name>_sync`` stubs after construction.
    """

    capabilities: BackendCapabilities
    _client_attr: str = ""

    def __init__(self, owner: Any) -> None:
        self._owner = owner

    def _client(self) -> Any:
        return getattr(self._owner, self._client_attr)

    def active_pid(self) -> int | None:
        return None

    def on_enter(self, active_hint: int) -> None:
        pass

    def on_leave(self, active_hint: int) -> None:
        pass

    def on_disable(self) -> None:
        pass

    def on_stop(self) -> None:
        pass

    def on_run_start(self) -> None:
        pass

    def pre_tick(self) -> None:
        pass

    def supports_dual_write(self) -> bool:
        return self.capabilities.dual_slot_write

    def write_dual(self, p0: WritePayload, p1: WritePayload) -> bool:
        raise NotImplementedError(f"{self.capabilities.mode} does not support dual writes")

    def write_single(self, color_index: int, payload: WritePayload) -> bool:
        raise NotImplementedError

    def sync_active_slot(self, target_slot: int) -> None:
        pass

    def poll_state(self) -> PollResult:
        return PollResult()
