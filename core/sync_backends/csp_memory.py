"""CLIP STUDIO PAINT (4.x / 5.0) memory-sync adapter."""

from __future__ import annotations

import time

from core.sync_backends.base import (
    BackendCapabilities,
    BaseSyncBackend,
    PollResult,
    WritePayload,
    write_succeeded,
)


class CspMemoryBackend(BaseSyncBackend):
    capabilities = BackendCapabilities(mode="csp")
    _client_attr = "csp_sync"

    def active_pid(self) -> int | None:
        client = self._client()
        return client.pid if client.pm else None

    def _clear_unsupported(self) -> None:
        self._client().unsupported_reason = ""

    def on_enter(self, active_hint: int) -> None:
        self._clear_unsupported()

    def on_leave(self, active_hint: int) -> None:
        # The initial mode is a placeholder, not necessarily an opened client.
        if self._client_attr in vars(self._owner):
            self._clear_unsupported()

    def write_single(self, color_index: int, payload: WritePayload) -> bool:
        if not payload.activate:
            return True
        r, g, b = payload.rgb
        ok = write_succeeded(self._client().set_color(
            r,
            g,
            b,
            source_space=payload.source_space,
            source_values=payload.source_values,
            color_index=color_index,
        ))
        if not ok:
            return False
        self._owner._last_synced_color[color_index] = (r, g, b)
        self._owner._last_read_transparent[color_index] = False
        return True

    def poll_state(self) -> PollResult:
        client = self._client()
        if getattr(client, "unsupported_reason", ""):
            return PollResult(
                connected=False,
                colors=[],
                error_text=client.unsupported_reason,
                permission_issue=False,
            )
        has_pm_attr = hasattr(client, "pm")
        attached = (client.pm is not None) if has_pm_attr else True
        connect_fn = getattr(client, "connect", None)
        if not attached and callable(connect_fn):
            now = time.monotonic()
            last_try = getattr(self, "_last_connect_try", 0.0)
            if now - last_try < 1.5:
                return PollResult(
                    connected=False,
                    colors=[],
                    error_text=getattr(client, "unsupported_reason", "") or "",
                    permission_issue=False,
                )
            self._last_connect_try = now
            if not connect_fn():
                return PollResult(
                    connected=False,
                    colors=[],
                    error_text=getattr(client, "unsupported_reason", "") or "",
                    permission_issue=False,
                )
            attached = (client.pm is not None) if has_pm_attr else True
        self._last_connect_try = 0.0
        colors = []
        main_color = client.get_color()
        if main_color is not None:
            colors.append(main_color)
        attached = (client.pm is not None) if has_pm_attr else True
        connected = attached and main_color is not None
        if not connected and attached:
            status = client.status()
            connected = bool(status.get("connected", False))
            csp_unsupported = status.get("unsupported_reason") or ""
        else:
            csp_unsupported = getattr(client, "unsupported_reason", "") or ""
        return PollResult(
            connected=connected,
            colors=colors,
            error_text=csp_unsupported,
            permission_issue=False,
        )
