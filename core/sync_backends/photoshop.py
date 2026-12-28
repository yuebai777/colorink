"""Adobe Photoshop (CEP bridge) sync adapter."""

from __future__ import annotations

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


class PhotoshopBackend(BaseSyncBackend):
    capabilities = BackendCapabilities(
        mode="ps",
        dual_slot_write=True,
        transparent_write=True,
        brush_clear_transparent=True,
        standalone_active_slot_sync=True,
    )
    _client_attr = "ps_sync"

    def active_pid(self) -> int | None:
        status = self._client().status()
        return status.get("pid")

    def _cleanup(self, label: str) -> None:
        client = self._client()
        try:
            if hasattr(client, "cleanup_runtime_flags"):
                client.cleanup_runtime_flags()
        except Exception as exc:
            log_throttled(_logger, label, "ps cleanup_runtime_flags failed: %s", exc)

    def _reset_slots(self, active_hint: int) -> None:
        reset_fn = getattr(self._client(), "reset_slot_mapping", None)
        if callable(reset_fn):
            try:
                reset_fn(active_hint)
            except Exception:
                pass

    def on_enter(self, active_hint: int) -> None:
        self._reset_slots(active_hint)

    def on_leave(self, active_hint: int) -> None:
        self._cleanup("ps_cleanup_mode")
        self._reset_slots(active_hint)

    def on_disable(self) -> None:
        self._cleanup("ps_cleanup_reset")

    def on_stop(self) -> None:
        self._cleanup("ps_cleanup_stop")
        reset = getattr(self._client(), "_reset", None)
        if callable(reset):
            try:
                reset()
            except Exception:
                pass

    def write_dual(self, p0: WritePayload, p1: WritePayload) -> bool:
        owner = self._owner
        client = self._client()
        r0, g0, b0 = p0.rgb
        r1, g1, b1 = p1.rgb
        desired_slot = owner._desired_active_slot
        if desired_slot not in (0, 1):
            desired_slot = owner._last_active_slot
        if desired_slot not in (0, 1):
            desired_slot = 0
        clear = (p0, p1)[desired_slot].transparent
        if hasattr(client, "set_both_colors"):
            try:
                res = client.set_both_colors(
                    r0, g0, b0, r1, g1, b1, active_slot=desired_slot, transparent=clear
                )
            except TypeError:
                res = client.set_both_colors(r0, g0, b0, r1, g1, b1)
            ok = write_succeeded(res)
        else:
            ok1 = write_succeeded(client.set_color(r1, g1, b1, color_index=1))
            ok0 = write_succeeded(client.set_color(r0, g0, b0, color_index=0))
            ok = ok1 and ok0
        if ok:
            owner._desired_active_slot = desired_slot
            owner._last_active_slot = desired_slot
            owner._pending_active_slot = None
            owner._record_brush_clear(desired_slot, clear, True)
            owner._note_ps_write()
        elif clear:
            owner._record_brush_clear(desired_slot, clear, False)
        return ok

    def write_single(self, color_index: int, payload: WritePayload) -> bool:
        owner = self._owner
        client = self._client()
        r, g, b = payload.rgb
        setter = getattr(client, "set_slot_color", None)
        if callable(setter):
            try:
                res = setter(
                    r,
                    g,
                    b,
                    color_index=color_index,
                    transparent=payload.transparent,
                    slot_change=payload.slot_change,
                    activate=payload.activate,
                )
            except TypeError:
                res = setter(
                    r,
                    g,
                    b,
                    color_index=color_index,
                    transparent=payload.transparent,
                    slot_change=payload.slot_change,
                )
        else:
            res = client.set_color(r, g, b, color_index=color_index)
        ok = write_succeeded(res)
        if payload.activate:
            owner._record_brush_clear(color_index, payload.transparent, ok)
            if ok:
                owner._last_active_slot = color_index
        if ok and not getattr(client, "last_write_was_noop", False):
            owner._note_ps_write()
        return ok

    def sync_active_slot(self, target_slot: int) -> None:
        owner = self._owner
        client = self._client()
        set_slot_fn = getattr(client, "sync_active_slot", None)
        if callable(set_slot_fn) and set_slot_fn(target_slot):
            owner._last_active_slot = target_slot
            if not getattr(client, "last_write_was_noop", False):
                owner._note_ps_write()

    def poll_state(self) -> PollResult:
        owner = self._owner
        client = self._client()
        if hasattr(client, "touch_client_alive"):
            client.touch_client_alive()

        ps_pid = getattr(client, "pid", None)
        is_physically_painting, _fg_active = detect_foreground_painting(ps_pid)
        is_painting = is_physically_painting
        if not is_painting:
            active_fn = getattr(client, "assume_drawing_active", None)
            if callable(active_fn):
                try:
                    is_painting = bool(active_fn())
                except Exception:
                    pass
        if hasattr(client, "set_drawing"):
            client.set_drawing(is_painting)

        colors = []
        active_slot_changed_to = None
        clear_write_ts = False
        poll_fn = getattr(client, "poll_slots", None)
        if callable(poll_fn):
            if not is_physically_painting:
                result = poll_fn()
                if result is not None:
                    colors = list(result.colors)
                    prev_active = owner._last_active_slot
                    owner._last_active_slot = result.active_slot
                    slot_realigned = prev_active is not None and prev_active != result.active_slot
                    if result.active_slot_changed or slot_realigned:
                        active_slot_changed_to = result.active_slot
                        clear_write_ts = True
        elif not is_painting:
            fg = client.get_color()
            bg = client.get_bg_color()
            if fg is not None:
                colors.append(fg)
            if bg is not None:
                colors.append(bg)
            if fg is not None and bg is not None:
                prev_fg = owner._last_synced_color.get(0)
                prev_bg = owner._last_synced_color.get(1)
                if prev_fg is not None and prev_bg is not None:
                    fg_rgb = (fg.get("r"), fg.get("g"), fg.get("b"))
                    bg_rgb = (bg.get("r"), bg.get("g"), bg.get("b"))
                    if rgb_close(fg_rgb, prev_bg) and rgb_close(bg_rgb, prev_fg):
                        clear_write_ts = True

        status = client.status()
        connected = bool(status.get("connected", False))
        err_text = "" if connected else (getattr(client, "last_error", "") or "")
        perm_issue = False if connected else bool(getattr(client, "permission_issue", False))
        return PollResult(
            connected=connected,
            colors=colors,
            error_text=err_text,
            permission_issue=perm_issue,
            active_slot_changed_to=active_slot_changed_to,
            clear_write_ts=clear_write_ts,
        )
