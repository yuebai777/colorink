"""CLIP STUDIO PAINT (4.x / 5.0) memory-sync adapter."""

from __future__ import annotations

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
        colors = []
        main_color = client.get_color()
        if main_color is not None:
            colors.append(main_color)
        status = client.status()
        connected = bool(status.get("connected", False))
        csp_unsupported = status.get("unsupported_reason") or ""
        return PollResult(
            connected=connected,
            colors=colors,
            error_text=csp_unsupported,
            permission_issue=False,
        )
