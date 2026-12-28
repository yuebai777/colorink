"""CLIP STUDIO PAINT Companion Mode (TCP) sync adapter."""

from __future__ import annotations

import colorsys
import time

from core.logging_utils import get_logger, log_throttled
from core.sync_backends.base import (
    BackendCapabilities,
    BaseSyncBackend,
    PollResult,
    WritePayload,
    write_succeeded,
)

_logger = get_logger("memory_sync")
_U32_MAX = 4294967295


class CspCompanionBackend(BaseSyncBackend):
    capabilities = BackendCapabilities(
        mode="companion",
        transparent_write=True,
        hsv_echo_dedup=True,
        active_slot_echo_guard=True,
    )
    _client_attr = "companion_sync"

    def on_run_start(self) -> None:
        client = self._client()
        if hasattr(client, "reset_abort"):
            client.reset_abort()

    def on_stop(self) -> None:
        client = self._client()
        try:
            if hasattr(client, "abort"):
                client.abort()
            elif hasattr(client, "_disconnect"):
                client._disconnect()
        except Exception as exc:
            log_throttled(_logger, "companion_stop", "companion abort/disconnect failed: %s", exc)

    def write_single(self, color_index: int, payload: WritePayload) -> bool:
        r, g, b = payload.rgb
        hsv_override = payload.hsv_u32
        client = self._client()
        if payload.transparent:
            ok = write_succeeded(client.set_color(
                r, g, b, hsv_u32=hsv_override, transparent=True, color_index=color_index
            ))
            if not ok:
                return False
            if color_index == 0 and hsv_override:
                self._owner.companion_hsv = (
                    hsv_override[0] / _U32_MAX * 360.0,
                    hsv_override[1] / _U32_MAX * 100.0,
                    hsv_override[2] / _U32_MAX * 100.0,
                )
                self._owner._last_companion_hsv = self._owner.companion_hsv
            self._owner._last_read_transparent[color_index] = True
            return True

        ok = write_succeeded(client.set_color(
            r, g, b, hsv_u32=hsv_override, color_index=color_index
        ))
        if not ok:
            return False
        if color_index == 0:
            if hsv_override:
                self._owner.companion_hsv = (
                    hsv_override[0] / _U32_MAX * 360.0,
                    hsv_override[1] / _U32_MAX * 100.0,
                    hsv_override[2] / _U32_MAX * 100.0,
                )
            else:
                h_norm, s_norm, v_norm = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                self._owner.companion_hsv = (h_norm * 360.0, s_norm * 100.0, v_norm * 100.0)
            self._owner._last_companion_hsv = self._owner.companion_hsv
        self._owner._last_read_transparent[color_index] = False
        return True

    def poll_state(self) -> PollResult:
        owner = self._owner
        client = self._client()
        is_connected = bool(getattr(client, "_connected", False))
        has_sess_fn = getattr(client, "has_session", None) or getattr(client, "_has_session", None)
        has_sess = bool(has_sess_fn()) if callable(has_sess_fn) else True
        color = None
        if is_connected:
            owner._last_companion_connect_try = 0.0
            color = client.get_color_hsv()
        elif has_sess:
            now_ts = time.time()
            if now_ts - owner._last_companion_connect_try >= 1.2:
                owner._last_companion_connect_try = now_ts
                color = client.get_color_hsv()

        colors = []
        if color:
            colors = [color]
            hsv_val = (color["h"], color["s"], color["v"])
            rgb_val = (int(color["r"]), int(color["g"]), int(color["b"]))
            idx_val = int(color.get("index", 0))
            if hasattr(owner, "set_companion_hsv"):
                owner.set_companion_hsv(hsv_val, rgb_val, color_index=idx_val)
            else:
                owner.companion_hsv = hsv_val
        else:
            if hasattr(owner, "clear_companion_hsv"):
                owner.clear_companion_hsv()
            else:
                owner.companion_hsv = None

        status_fn = getattr(client, "status_lite", None) or client.status
        status = status_fn()
        connected = bool(status.get("connected", False))
        reconnect_reason = None
        if connected:
            owner._companion_reconnect_notified = False
            owner._last_companion_connect_try = 0.0
        else:
            needs_fn = getattr(client, "needs_reconnect", None)
            if callable(needs_fn) and needs_fn() and not owner._companion_reconnect_notified:
                owner._companion_reconnect_notified = True
                reconnect_reason = getattr(client, "last_error", "") or "connect_failed"

        return PollResult(
            connected=connected,
            colors=colors,
            companion_reconnect_reason=reconnect_reason,
        )
