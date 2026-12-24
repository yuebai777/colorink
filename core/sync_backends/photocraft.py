"""PhotoCraft (loopback HMAC control) sync adapter."""

from __future__ import annotations

import time

from core.logging_utils import get_logger, log_throttled
from core.sync_backends.base import (
    BackendCapabilities,
    BaseSyncBackend,
    PollResult,
    WritePayload,
    detect_foreground_painting,
    rgb_close,
    write_succeeded,
)

_logger = get_logger("memory_sync")


class PhotoCraftBackend(BaseSyncBackend):
    capabilities = BackendCapabilities(
        mode="photocraft",
        dual_slot_write=True,
        transparent_write=True,
        brush_clear_transparent=True,
        standalone_active_slot_sync=True,
    )
    _client_attr = "photocraft_sync"

    def active_pid(self) -> int | None:
        return getattr(self._client(), "pid", None)

    def _disconnect(self, label: str) -> None:
        client = self._client()
        try:
            if hasattr(client, "disconnect"):
                client.disconnect()
        except Exception as exc:
            log_throttled(_logger, label, "photocraft disconnect failed: %s", exc)

    def on_leave(self, active_hint: int) -> None:
        self._disconnect("pc_disc_mode")

    def on_disable(self) -> None:
        self._disconnect("pc_disc_reset")

    def on_stop(self) -> None:
        client = self._client()
        try:
            if hasattr(client, "abort"):
                client.abort()
        except Exception as exc:
            log_throttled(_logger, "pc_abort_stop", "photocraft abort failed: %s", exc)

    def on_run_start(self) -> None:
        client = self._client()
        if hasattr(client, "reset_abort"):
            client.reset_abort()

    def pre_tick(self) -> None:
        client = self._client()
        consume_focus = getattr(client, "consume_focus_restore", None)
        if callable(consume_focus) and consume_focus():
            focus_fn = getattr(client, "focus_window", None)
            if callable(focus_fn):
                focus_fn()

    def write_dual(self, p0: WritePayload, p1: WritePayload) -> bool:
        owner = self._owner
        client = self._client()
        r0, g0, b0 = p0.rgb
        r1, g1, b1 = p1.rgb
        desired_slot = owner._desired_active_slot
        active = desired_slot if desired_slot in (0, 1) else 0
        clear = (p0, p1)[active].transparent
        if hasattr(client, "set_both_colors"):
            try:
                res = client.set_both_colors(
                    r0,
                    g0,
                    b0,
                    r1,
                    g1,
                    b1,
                    fg_source=(p0.source_space, p0.source_values),
                    bg_source=(p1.source_space, p1.source_values),
                    active_slot=desired_slot,
                    transparent=clear,
                )
            except TypeError:
                res = client.set_both_colors(
                    r0,
                    g0,
                    b0,
                    r1,
                    g1,
                    b1,
                    fg_source=(p0.source_space, p0.source_values),
                    bg_source=(p1.source_space, p1.source_values),
                )
            ok = write_succeeded(res)
        else:
            ok1 = write_succeeded(client.set_color(r1, g1, b1, color_index=1))
            ok0 = write_succeeded(client.set_color(r0, g0, b0, color_index=0))
            ok = ok1 and ok0
        if ok:
            if desired_slot in (0, 1):
                owner._last_active_slot = desired_slot
            owner._pending_active_slot = None
        owner._record_brush_clear(active, clear, ok)
        return ok

    def write_single(self, color_index: int, payload: WritePayload) -> bool:
        owner = self._owner
        client = self._client()
        r, g, b = payload.rgb
        try:
            res = client.set_color(
                r,
                g,
                b,
                color_index=color_index,
                source_space=payload.source_space,
                source_values=payload.source_values,
                force_slot_sync=payload.slot_change,
                transparent=payload.transparent,
                activate=payload.activate,
            )
        except TypeError:
            try:
                res = client.set_color(
                    r,
                    g,
                    b,
                    color_index=color_index,
                    source_space=payload.source_space,
                    source_values=payload.source_values,
                    force_slot_sync=payload.slot_change,
                    transparent=payload.transparent,
                )
            except TypeError:
                res = client.set_color(
                    r,
                    g,
                    b,
                    color_index=color_index,
                    source_space=payload.source_space,
                    source_values=payload.source_values,
                )
        ok = write_succeeded(res)
        if payload.activate:
            if ok:
                if owner._pending_active_slot == color_index:
                    owner._pending_active_slot = None
                owner._last_active_slot = color_index
            owner._record_brush_clear(color_index, payload.transparent, ok)
        return ok

    def sync_active_slot(self, target_slot: int) -> None:
        set_slot_fn = getattr(self._client(), "set_active_slot", None)
        if callable(set_slot_fn) and set_slot_fn(target_slot, force=True):
            self._owner._last_active_slot = target_slot

    def poll_state(self) -> PollResult:
        owner = self._owner
        pc = self._client()
        is_connected = bool(getattr(pc, "is_connected", False))
        if not is_connected:
            now_ts = time.time()
            if now_ts - owner._last_photocraft_connect_try >= 1.2:
                owner._last_photocraft_connect_try = now_ts
                is_connected = bool(pc.connect())

        colors = []
        active_slot_changed_to = None
        clear_write_ts = False
        if is_connected:
            owner._last_photocraft_connect_try = 0.0
            pc_pid = getattr(pc, "pid", None)
            is_painting, fg_active = detect_foreground_painting(pc_pid)
            if not is_painting:
                assume_fn = getattr(pc, "assume_drawing_active", None)
                if callable(assume_fn) and assume_fn():
                    is_painting = True
            if not is_painting:
                polled = pc.poll_colors(foreground_active=fg_active)
                if polled is not None:
                    fg, bg = polled
                    if fg is not None:
                        colors.append(fg)
                    if bg is not None:
                        colors.append(bg)
                    pc_active = getattr(pc, "active_slot", None)
                    if isinstance(pc_active, int) and pc_active in (0, 1):
                        if owner._last_active_slot is None:
                            owner._last_active_slot = pc_active
                        elif pc_active != owner._last_active_slot:
                            owner._last_active_slot = pc_active
                            active_slot_changed_to = pc_active
                            clear_write_ts = True
                    if fg is not None and bg is not None:
                        prev_fg = owner._last_synced_color.get(0)
                        prev_bg = owner._last_synced_color.get(1)
                        if prev_fg is not None and prev_bg is not None:
                            fg_rgb = (fg.get("r"), fg.get("g"), fg.get("b"))
                            bg_rgb = (bg.get("r"), bg.get("g"), bg.get("b"))
                            if rgb_close(fg_rgb, prev_bg) and rgb_close(bg_rgb, prev_fg):
                                clear_write_ts = True
            connected = bool(getattr(pc, "is_connected", False))
        else:
            connected = False

        err_text = "" if connected else (getattr(pc, "last_error", "") or "")
        return PollResult(
            connected=connected,
            colors=colors,
            error_text=err_text,
            permission_issue=False,
            active_slot_changed_to=active_slot_changed_to,
            clear_write_ts=clear_write_ts,
        )
