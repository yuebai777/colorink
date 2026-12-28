"""PaintTool SAI 2 (memory + UI refresh) sync adapter."""

from __future__ import annotations

import time

from core.sync_backends.base import (
    BackendCapabilities,
    BaseSyncBackend,
    PollResult,
    WritePayload,
    sai_picker_source,
    write_succeeded,
)


class Sai2Backend(BaseSyncBackend):
    capabilities = BackendCapabilities(
        mode="sai",
        dual_slot_write=True,
        transparent_write=True,
        standalone_active_slot_sync=True,
    )
    _client_attr = "sai2_sync"

    def active_pid(self) -> int | None:
        return self._client().status().get("pid")

    def supports_dual_write(self) -> bool:
        return hasattr(self._client(), "set_both_colors")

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
        self._reset_slots(active_hint)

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
        try:
            res = client.set_both_colors(
                r0,
                g0,
                b0,
                r1,
                g1,
                b1,
                active_slot=desired_slot,
                fg_transparent=p0.transparent,
                bg_transparent=p1.transparent,
                picker_sources=(sai_picker_source(p0), sai_picker_source(p1)),
            )
            ok = write_succeeded(res)
        except TypeError:
            ok = True
            for idx, (r, g, b) in ((1, (r1, g1, b1)), (0, (r0, g0, b0))):
                try:
                    res = client.set_color(r, g, b)
                except TypeError:
                    res = client.set_color(r, g, b, color_index=idx)
                if not write_succeeded(res):
                    ok = False
        if not ok:
            return False
        owner._desired_active_slot = desired_slot
        owner._last_active_slot = desired_slot
        owner._pending_active_slot = None
        active_flags = (p0.transparent, p1.transparent)
        owner._last_read_transparent[desired_slot] = active_flags[desired_slot]
        owner._last_read_transparent[1 - desired_slot] = False
        return True

    def write_single(self, color_index: int, payload: WritePayload) -> bool:
        owner = self._owner
        client = self._client()
        r, g, b = payload.rgb
        previous_slot = owner._last_active_slot
        setter = getattr(client, "set_slot_color", None)
        if payload.transparent:
            if callable(setter):
                try:
                    res = setter(
                        r,
                        g,
                        b,
                        color_index=color_index,
                        transparent=True,
                        slot_change=payload.slot_change,
                        activate=payload.activate,
                    )
                except TypeError:
                    res = setter(
                        r,
                        g,
                        b,
                        color_index=color_index,
                        transparent=True,
                        slot_change=payload.slot_change,
                    )
            else:
                res = client.set_color(r, g, b)
            ok = write_succeeded(res)
            if not ok:
                return False
            if payload.activate:
                owner._last_read_transparent[color_index] = True
                owner._last_active_slot = color_index
                if previous_slot is not None and previous_slot != color_index:
                    owner._last_read_transparent[1 - color_index] = False
            return True

        switched = payload.activate and (
            payload.slot_change or (previous_slot is not None and previous_slot != color_index)
        )
        if callable(setter):
            try:
                res = setter(
                    r,
                    g,
                    b,
                    color_index=color_index,
                    transparent=False,
                    slot_change=payload.slot_change,
                    picker_source=sai_picker_source(payload),
                    activate=payload.activate,
                )
            except TypeError:
                res = setter(
                    r,
                    g,
                    b,
                    color_index=color_index,
                    transparent=False,
                    slot_change=payload.slot_change,
                    picker_source=sai_picker_source(payload),
                )
        else:
            res = client.set_color(r, g, b)
        ok = write_succeeded(res)
        if not ok:
            return False
        if payload.activate:
            owner._last_active_slot = color_index
            owner._last_read_transparent[color_index] = False
            if switched:
                owner._last_read_transparent[1 - color_index] = False
        else:
            owner._last_read_transparent[color_index] = False
        return True

    def sync_active_slot(self, target_slot: int) -> None:
        owner = self._owner
        if target_slot == owner._last_active_slot:
            return
        set_slot_fn = getattr(self._client(), "sync_active_slot", None)
        if callable(set_slot_fn):
            set_slot_fn(target_slot)
            owner._last_active_slot = target_slot

    def on_stop(self) -> None:
        client = self._client()
        reset_cache = getattr(client, "_reset_cache", None)
        if callable(reset_cache):
            reset_cache(close_handle=True)

    def poll_state(self) -> PollResult:
        owner = self._owner
        client = self._client()
        if not getattr(client, "_handle", None) or not getattr(client, "_color_addr", None):
            now = time.monotonic()
            last_try = getattr(self, "_last_connect_try", 0.0)
            if now - last_try < 1.5:
                return PollResult(connected=False, colors=[])
            self._last_connect_try = now
            connect_fn = getattr(client, "_connect", None)
            if callable(connect_fn) and not connect_fn():
                return PollResult(connected=False, colors=[])
        self._last_connect_try = 0.0
        colors = []
        transparent_updates: list[tuple[int, bool]] = []
        active_slot_changed_to = None
        clear_write_ts = False

        poll_fn = getattr(client, "poll_slots", None)
        result = poll_fn() if callable(poll_fn) else None
        if result is not None:
            colors = list(result.colors)
            for t_idx, t_flag in result.transparent_updates:
                transparent_updates.append((t_idx, bool(t_flag)))
            prev_active = owner._last_active_slot
            owner._last_active_slot = result.active_slot
            slot_realigned = prev_active is not None and prev_active != result.active_slot
            if result.active_slot_changed or slot_realigned:
                active_slot_changed_to = result.active_slot
                clear_write_ts = True
            raw_rgb = result.raw_main_rgb
            note_fn = getattr(client, "note_colour", None)
            if callable(note_fn):
                note_fn(raw_rgb)
            if result.raw_main_changed:
                external_fn = getattr(client, "on_external_colour", None)
                if callable(external_fn):
                    external_fn(raw_rgb)
            if not result.active_slot_changed:
                read_native_fn = getattr(client, "read_main_picker_native", None)
                if callable(read_native_fn):
                    for entry in colors:
                        if (entry.get("index") == result.active_slot
                                and not entry.get("transparent", False)):
                            native_source, picker_changed = read_native_fn(raw_rgb)
                            if native_source is not None:
                                entry["picker_source"] = native_source
                                entry["picker_changed"] = bool(picker_changed)
                            break
        else:
            color = client.get_color()
            if color is not None:
                colors = [color]
                owner._note_sai_observation(color)

        if colors:
            connected = True
        else:
            lite_fn = getattr(client, "status_lite", None)
            if callable(lite_fn):
                connected = bool(lite_fn().get("connected", False))
            else:
                status = client.status()
                connected = bool(status.get("connected", False))
        tick_fn = getattr(client, "tick_ui_refresh", None)
        if callable(tick_fn):
            tick_fn()

        return PollResult(
            connected=connected,
            colors=colors,
            transparent_updates=transparent_updates,
            active_slot_changed_to=active_slot_changed_to,
            clear_write_ts=clear_write_ts,
        )
