"""UDM (优动漫) memory-sync adapter."""

from __future__ import annotations

import time

from core.sync_backends.base import (
    BackendCapabilities,
    BaseSyncBackend,
    PollResult,
    WritePayload,
    write_succeeded,
)


class UdmBackend(BaseSyncBackend):
    capabilities = BackendCapabilities(
        mode="udm",
        transparent_write=True,
    )
    _client_attr = "udm_sync"

    def active_pid(self) -> int | None:
        client = self._client()
        return client.pid if client.pm else None

    def _clear_error(self) -> None:
        client = self._client()
        if hasattr(client, "last_error"):
            client.last_error = ""
        if hasattr(client, "permission_issue"):
            client.permission_issue = False

    def on_enter(self, active_hint: int) -> None:
        self._clear_error()

    def on_leave(self, active_hint: int) -> None:
        self._clear_error()

    def write_single(self, color_index: int, payload: WritePayload) -> bool:
        r, g, b = payload.rgb
        client = self._client()
        if payload.transparent:
            try:
                res = client.set_color(
                    r,
                    g,
                    b,
                    source_space=payload.source_space,
                    source_values=payload.source_values,
                    transparent=True,
                    color_index=color_index,
                    activate=payload.activate,
                )
            except TypeError:
                res = client.set_color(
                    r,
                    g,
                    b,
                    source_space=payload.source_space,
                    source_values=payload.source_values,
                    transparent=True,
                    color_index=color_index,
                )
            ok = write_succeeded(res)
            if not ok:
                return False
            self._owner._last_read_transparent[0] = True
            return True

        try:
            res = client.set_color(
                r,
                g,
                b,
                source_space=payload.source_space,
                source_values=payload.source_values,
                color_index=color_index,
                activate=payload.activate,
            )
        except TypeError:
            res = client.set_color(
                r,
                g,
                b,
                source_space=payload.source_space,
                source_values=payload.source_values,
                color_index=color_index,
            )
        ok = write_succeeded(res)
        if not ok:
            return False
        self._owner._last_synced_color[color_index] = (r, g, b)
        self._owner._last_read_transparent[color_index] = False
        return True

    def on_stop(self) -> None:
        client = self._client()
        drop = getattr(client, "_drop_connection", None)
        if callable(drop):
            drop()

    def poll_state(self) -> PollResult:
        owner = self._owner
        client = self._client()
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
                    error_text=getattr(client, "last_error", "") or "",
                    permission_issue=bool(getattr(client, "permission_issue", False)),
                )
            self._last_connect_try = now
            if not connect_fn():
                return PollResult(
                    connected=False,
                    colors=[],
                    error_text=getattr(client, "last_error", "") or "",
                    permission_issue=bool(getattr(client, "permission_issue", False)),
                )
        self._last_connect_try = 0.0
        colors = []
        main_color = client.get_color()
        attached = (client.pm is not None) if has_pm_attr else True
        sub_color = client.get_sub_color() if attached else None
        if main_color is not None:
            colors.append(main_color)
        if sub_color is not None:
            colors.append(sub_color)
        active = client.get_active_slot_index() if attached else None
        active_slot_changed_to = None
        if active is not None and active != owner._last_active_slot:
            owner._last_active_slot = active
            active_slot_changed_to = active
        if not attached:
            connected = False
        elif main_color is not None:
            connected = True
        else:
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
        )
