import threading
import time
from functools import cached_property
from collections.abc import Mapping
from typing import Any

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from core.logging_utils import get_logger
from core.sync_backends import (
    SyncBackend,
    WritePayload,
    build_default_backends,
    rgb_close as _rgb_close,
    sai_picker_source as _sai_picker_source,
    write_succeeded,
)

class _Client(cached_property):
    """The sync loop and a GUI action may request the same backend concurrently."""
    def __get__(self, owner, cls=None):
        if owner is None:
            return self
        with owner._state_lock:
            return super().__get__(owner, cls)


_logger = get_logger("memory_sync")


def _picker_sources_close(a, b) -> bool:
    """True when two ``(space, (h, c1, c2))`` picker sources agree."""
    if a is None or b is None or a[0] != b[0]:
        return False
    dh = abs((a[1][0] - b[1][0] + 180.0) % 360.0 - 180.0)
    return (
        dh <= 0.05
        and abs(a[1][1] - b[1][1]) <= 0.05
        and abs(a[1][2] - b[1][2]) <= 0.05
    )

__all__ = [
    "MemorySyncSignals",
    "MemorySyncThread",
    "_rgb_close",
    "_sai_picker_source",
]


class MemorySyncSignals(QObject):
    # (r, g, b, color_index) where color_index is 0 = main/fg, 1 = sub/bg.
    color_changed = pyqtSignal(int, int, int, int)
    # (color_index, transparent).
    transparent_changed = pyqtSignal(int, bool)
    # (color_index) 0 = main, 1 = sub.
    active_slot_changed = pyqtSignal(int)
    # (software_mode, connected_bool)
    status_changed = pyqtSignal(str, bool)
    # (software_mode, error_text, permission_issue)
    error_changed = pyqtSignal(str, str, bool)
    # Emitted once per disconnect episode when CSP Companion mode fails to connect.
    companion_reconnect_needed = pyqtSignal(str)
    # Unified session-tagged event: (generation, software_mode, kind, args_tuple).
    session_event = pyqtSignal(int, str, str, object)


class MemorySyncThread(QThread):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.signals = MemorySyncSignals()
        self.running = True
        self._wake_event = threading.Event()
        self._state_lock = threading.RLock()
        self._sync_generation: int = 0
        self._active_write_session: tuple[int, str] | None = None
        self._is_writing = False
        self._allow_paused_write = False

        # State variables
        self.software_mode = "csp"  # "csp" | "sai" | "udm" | "ps" | "photocraft" | "companion"
        self.sync_enabled = True
        self.paused = False

        # Versions for memory syncing
        self.csp_version = "auto"
        self.sai2_version = "auto"
        self.sai2_panel_mode = "auto"
        self.udm_version = "auto"
        self.sai_ui_refresh = "full"

        # Loop-prevention & per-slot write tracking
        self._last_synced_color: dict[int, tuple[int, int, int]] = {}
        self._last_write_ts: dict[int, float] = {}
        self._last_write_old_color: dict[int, tuple[int, int, int] | None] = {}
        self._pending_writes: dict[int, dict[str, Any]] = {}
        self._desired_active_slot: int | None = None
        self._pending_active_slot: int | None = None
        self._last_read_transparent: dict[int, bool] = {}
        self._last_active_slot: int | None = None
        self._last_sai_picker: dict[int, tuple[str, tuple[float, float, float]]] = {}
        self._external_picker_source: dict[
            int, tuple[tuple[str, tuple[float, float, float]], tuple[int, int, int]]
        ] = {}
        self.companion_hsv = None
        self._last_companion_hsv: tuple[float, float, float] | None = None
        self._last_companion_connect_try = 0.0
        self._last_photocraft_connect_try = 0.0
        self._companion_reconnect_notified = False
        self.last_write_time = 0.0
        self._last_error_text = ("", False)

        self._backends: dict[str, SyncBackend] = build_default_backends(self)
        self.update_versions()

    @property
    def sync_generation(self) -> int:
        return self._sync_generation

    def _emit_session_signal(self, gen: int, mode: str, kind: str, *args: Any) -> bool:
        with self._state_lock:
            if gen != self._sync_generation or mode != self.software_mode:
                return False
        self.signals.session_event.emit(gen, mode, kind, args)
        getattr(self.signals, kind).emit(*args)
        return True

    def _current_backend(self) -> SyncBackend | None:
        return self._backends.get(self.software_mode)

    @_Client
    def csp_sync(self):
        from core.csp_brush_link import CSPSync
        client = CSPSync()
        client.set_version(self.csp_version)
        return client

    @_Client
    def sai2_sync(self):
        from core.sai2_brush_link import SAI2Sync
        client = SAI2Sync()
        client.set_version(self.sai2_version)
        client.set_ui_refresh(self.sai_ui_refresh)
        client.set_panel_mode(self.sai2_panel_mode)
        return client

    @_Client
    def udm_sync(self):
        from core.udm_brush_link import UDMSync
        client = UDMSync()
        client.set_version(self.udm_version)
        return client

    @_Client
    def ps_sync(self):
        from core.photoshop_color_sync import PhotoshopSync
        client = PhotoshopSync()
        client.set_version(getattr(self, 'ps_version', 'auto'))
        return client

    @_Client
    def photocraft_sync(self):
        from core.photocraft_color_sync import PhotoCraftSync
        return PhotoCraftSync()

    @_Client
    def companion_sync(self):
        from core.csp_companion_sync import CSPCompanionSync
        return CSPCompanionSync()

    def update_versions(self):
        with self._state_lock:
            self._update_live_versions()

    def _update_live_versions(self):
        if 'csp_sync' in vars(self):
            self.csp_sync.set_version(self.csp_version)
        if 'sai2_sync' in vars(self):
            self.sai2_sync.set_version(self.sai2_version)
            self.sai2_sync.set_ui_refresh(self.sai_ui_refresh)
            self.sai2_sync.set_panel_mode(self.sai2_panel_mode)
        if 'udm_sync' in vars(self):
            self.udm_sync.set_version(self.udm_version)
        if 'ps_sync' in vars(self):
            self.ps_sync.set_version(getattr(self, 'ps_version', 'auto'))

    def set_software_mode(self, mode, initial_palette: dict | None = None):
        with self._state_lock:
            self._sync_generation += 1
            previous_mode = self.software_mode
            active_hint = 0
            if initial_palette:
                active_hint = 0 if int(initial_palette.get("active_slot", 0)) == 0 else 1

            if previous_mode != mode:
                prev_backend = self._backends.get(previous_mode)
                if prev_backend is not None:
                    prev_backend.on_leave(active_hint)

            self.software_mode = mode
            self._last_synced_color = {}
            self._last_write_ts = {}
            self._last_write_old_color = {}
            self._pending_writes = {}
            self._desired_active_slot = None
            self._pending_active_slot = None
            self._last_read_transparent = {}
            self._last_active_slot = None
            self._last_sai_picker.clear()
            self._external_picker_source.clear()
            self.companion_hsv = None
            self._last_companion_hsv = None
            if "csp_sync" in vars(self):
                self.csp_sync.unsupported_reason = ""
            if hasattr(vars(self).get("udm_sync"), "last_error"):
                self.udm_sync.last_error = ""
            if hasattr(vars(self).get("udm_sync"), "permission_issue"):
                self.udm_sync.permission_issue = False
            self._last_error_text = ("", False)
            self._last_companion_connect_try = 0.0
            self._last_photocraft_connect_try = 0.0
            self._companion_reconnect_notified = False

            if previous_mode != mode:
                next_backend = self._backends.get(mode)
                if next_backend is not None:
                    next_backend.on_enter(active_hint)
            elif mode in ("sai", "ps"):
                cur_backend = self._backends.get(mode)
                if cur_backend is not None:
                    cur_backend.on_enter(active_hint)

            if initial_palette:
                active_idx = int(initial_palette.get("active_slot", 0))
                off_idx = 1 if active_idx == 0 else 0
                now = time.time()
                self._last_active_slot = active_idx
                self._desired_active_slot = active_idx

                for idx in (0, 1):
                    item = initial_palette.get(idx)
                    if item and "rgb" in item:
                        self._last_synced_color[idx] = item["rgb"]
                        self._last_write_ts[idx] = now
                        self._last_write_old_color[idx] = None

                for idx in (off_idx, active_idx):
                    item = initial_palette.get(idx)
                    if item and "rgb" in item:
                        self._pending_writes[idx] = {
                            "rgb": item["rgb"],
                            "hsv_u32": item.get("hsv_u32"),
                            "source_space": item.get("source_space"),
                            "source_values": item.get("source_values"),
                            "transparent": bool(item.get("transparent", False)),
                            "old_color": None,
                            "activate": True,
                        }

        if hasattr(self, "_wake_event"):
            self._wake_event.set()

    def _note_sai_observation(self, color: Mapping[str, Any]) -> None:
        """Feed a sai-mode poll read-back to the SAI UI refresher."""
        r, g, b = color.get("r"), color.get("g"), color.get("b")
        if r is None or g is None or b is None:
            return
        rgb = (int(r), int(g), int(b))
        sai = getattr(self, "sai2_sync", None)
        if sai is None:
            return
        try:
            sai.note_colour(rgb)
            prev = self._last_synced_color.get(0)
            old = self._last_write_old_color.get(0)
            is_change = prev is None or not _rgb_close(rgb, prev)
            if is_change and (old is None or not _rgb_close(rgb, old)):
                sai.on_external_colour(rgb)
        except Exception:  # noqa: BLE001 - an observation must never break the poll
            pass

    def reset_companion_reconnect_state(self):
        self._last_companion_connect_try = 0.0
        self._companion_reconnect_notified = False
        reset_fn = getattr(self.companion_sync, "reset_reconnect_tracking", None)
        if callable(reset_fn):
            reset_fn()
        if hasattr(self, "_wake_event"):
            self._wake_event.set()

    def reset_photocraft_reconnect_state(self):
        self._last_photocraft_connect_try = 0.0
        if hasattr(self, "_wake_event"):
            self._wake_event.set()

    def set_companion_hsv(
        self,
        hsv: tuple[float, float, float] | None,
        rgb: tuple[int, int, int] | None = None,
        *,
        color_index: int = 0,
    ) -> None:
        """Store companion HSV paired with its RGB under _state_lock."""
        idx = int(color_index)
        with self._state_lock:
            self.companion_hsv = hsv
            by_slot = getattr(self, "_companion_hsv_by_slot", None)
            if by_slot is None:
                by_slot = self._companion_hsv_by_slot = {}
            if hsv is None or rgb is None:
                by_slot.pop(idx, None)
            else:
                by_slot[idx] = (hsv, (int(rgb[0]), int(rgb[1]), int(rgb[2])))

    def clear_companion_hsv(self) -> None:
        with self._state_lock:
            self.companion_hsv = None
            by_slot = getattr(self, "_companion_hsv_by_slot", None)
            if isinstance(by_slot, dict):
                by_slot.clear()

    def get_companion_hsv(
        self,
        rgb: tuple[int, int, int],
        color_index: int = 0,
    ) -> tuple[float, float, float] | None:
        """Return companion HSV only when it matches *rgb* for *color_index*."""
        target_rgb = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
        idx = int(color_index)
        with self._state_lock:
            by_slot = getattr(self, "_companion_hsv_by_slot", None)
            if isinstance(by_slot, dict):
                entry = by_slot.get(idx)
                if entry is not None and entry[1] == target_rgb:
                    return entry[0]
            return None

    def set_sync_enabled(self, enabled):
        backends_to_disable = []
        with self._state_lock:
            self.sync_enabled = enabled
            if not enabled:
                self._sync_generation += 1
                self._last_synced_color = {}
                self._last_write_ts = {}
                self._last_write_old_color = {}
                self._pending_writes = {}
                self._desired_active_slot = None
                self._pending_active_slot = None
                self.companion_hsv = None
                self._last_companion_hsv = None
                by_slot = getattr(self, "_companion_hsv_by_slot", None)
                if isinstance(by_slot, dict):
                    by_slot.clear()
                backends_to_disable = list(self._backends.values())
        for backend in backends_to_disable:
            backend.on_disable()

    def write_color(self, r, g, b, hsv_u32=None, source_space=None, source_values=None,
                    transparent=False, color_index=0, slot_change: bool = False,
                    activate: bool = True):
        color_index = int(color_index)
        with self._state_lock:
            pending = self._pending_writes.get(color_index)
            prev_slot_change = bool(pending.get("slot_change", False)) if pending is not None else False
            prev_activate = bool(pending.get("activate", True)) if pending is not None else False
            eff_activate = bool(activate) or prev_activate
            if pending is not None:
                old_color = pending.get("old_color")
            elif time.time() - self._last_write_ts.get(color_index, 0.0) < 1.5:
                old_color = self._last_write_old_color.get(
                    color_index, self._last_synced_color.get(color_index))
            else:
                old_color = self._last_synced_color.get(color_index)
            self._pending_writes[color_index] = {
                "rgb": (r, g, b),
                "hsv_u32": hsv_u32,
                "source_space": source_space,
                "source_values": source_values,
                "transparent": bool(transparent),
                "old_color": old_color,
                "slot_change": bool(slot_change) or prev_slot_change,
                "activate": eff_activate,
            }
            if eff_activate:
                self._desired_active_slot = color_index
                if self._pending_active_slot == color_index:
                    self._pending_active_slot = None
            self.last_write_time = time.time()
        self._wake_event.set()

    def sync_active_slot(self, color_index: int) -> None:
        idx = 0 if int(color_index) == 0 else 1
        with self._state_lock:
            self._desired_active_slot = idx
            self._pending_active_slot = idx
        self._wake_event.set()

    def flush_pending_writes(self, timeout: float = 0.2):
        self._wake_event.set()
        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self._pending_writes and self._pending_active_slot is None and not self._is_writing:
                break
            time.sleep(0.002)

    def request_paused_write_flush(self):
        self._allow_paused_write = True
        self._wake_event.set()

    def _record_brush_clear(self, index: int, enabled: bool, ok: bool) -> None:
        gen, mode = self._active_write_session or (self._sync_generation, self.software_mode)
        if enabled and not ok:
            self._emit_session_signal(gen, mode, "transparent_changed", index, False)
        clear_other = False
        with self._state_lock:
            if gen != self._sync_generation or mode != self.software_mode:
                return
            if not ok:
                return
            self._last_read_transparent[index] = bool(enabled)
            clear_other = bool(self._last_read_transparent.get(1 - index))
            if clear_other:
                self._last_read_transparent[1 - index] = False
        if clear_other:
            self._emit_session_signal(gen, mode, "transparent_changed", 1 - index, False)

    def _note_ps_write(self) -> None:
        note = getattr(self.ps_sync, "note_color_applied", None)
        if callable(note):
            try:
                note(1500)
            except Exception:
                try:
                    note()
                except Exception:
                    pass
            set_drawing = getattr(self.ps_sync, "set_drawing", None)
            if callable(set_drawing):
                try:
                    set_drawing(True)
                except Exception:
                    pass

    def get_active_pid(self):
        if not self.sync_enabled or self.paused:
            return None
        backend = self._current_backend()
        return backend.active_pid() if backend is not None else None

    def get_external_picker_source(
        self, color_index: int, rgb: tuple[int, int, int],
    ) -> tuple[str, tuple[float, float, float]] | None:
        """Return the latest validated native picker source matching *rgb*."""
        idx = int(color_index)
        target = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
        with self._state_lock:
            entry = self._external_picker_source.get(idx)
            if entry is not None and entry[1] == target:
                return entry[0]
        return None

    def stop(self, timeout_ms: int = 3000):
        self.running = False
        self.sync_enabled = False
        self._wake_event.set()
        for backend in self._backends.values():
            backend.on_stop()
        if self.isRunning() and not self.wait(timeout_ms):
            try:
                self.setParent(None)
            except Exception:
                pass

    def _record_write_tracking(self, color_index: int, payload: WritePayload, now: float) -> None:
        old = payload.old_color
        if old is None:
            old = self._last_write_old_color.get(
                color_index, self._last_synced_color.get(color_index))
        self._last_write_old_color[color_index] = old
        self._last_synced_color[color_index] = payload.rgb
        self._last_write_ts[color_index] = now
        self._external_picker_source.pop(color_index, None)
        self._last_sai_picker.pop(color_index, None)

    def _clear_write_tracking_on_failure(self, color_index: int) -> None:
        self._last_synced_color.pop(color_index, None)
        self._last_write_ts.pop(color_index, None)
        self._last_write_old_color.pop(color_index, None)
        self._external_picker_source.pop(color_index, None)
        self._last_sai_picker.pop(color_index, None)
        if color_index == 0:
            self._last_companion_hsv = None

    def _dispatch_pending_write(
        self,
        backend: SyncBackend,
        *,
        expected_gen: int | None = None,
        mode: str | None = None,
    ) -> bool:
        dual = False
        p0: WritePayload | None = None
        p1: WritePayload | None = None
        color_index = 0
        payload: WritePayload | None = None
        with self._state_lock:
            if expected_gen is not None and expected_gen != self._sync_generation:
                return False
            if not self._pending_writes:
                return False
            eff_gen = self._sync_generation if expected_gen is None else expected_gen
            eff_mode = self.software_mode if mode is None else mode
            if (
                backend.supports_dual_write()
                and 0 in self._pending_writes
                and 1 in self._pending_writes
            ):
                dual = True
                p0 = WritePayload.from_dict(self._pending_writes.pop(0))
                p1 = WritePayload.from_dict(self._pending_writes.pop(1))
            else:
                try:
                    color_index = next(iter(self._pending_writes))
                except StopIteration:
                    return True
                try:
                    raw = self._pending_writes.pop(color_index)
                except KeyError:
                    return True
                payload = WritePayload.from_dict(raw)

        self._is_writing = True
        self._active_write_session = (eff_gen, eff_mode)
        try:
            if dual:
                assert p0 is not None and p1 is not None
                ok = write_succeeded(backend.write_dual(p0, p1))
                now = time.time()
                with self._state_lock:
                    if eff_gen != self._sync_generation or eff_mode != self.software_mode:
                        return True
                    if ok:
                        self._record_write_tracking(0, p0, now)
                        self._record_write_tracking(1, p1, now)
                    else:
                        self._clear_write_tracking_on_failure(0)
                        self._clear_write_tracking_on_failure(1)
                return True

            assert payload is not None
            if payload.transparent and not backend.capabilities.transparent_write:
                _logger.warning(
                    "transparent write unsupported in mode '%s' — skipped",
                    backend.capabilities.mode,
                )
                return True
            ok = write_succeeded(backend.write_single(color_index, payload))
            now = time.time()
            with self._state_lock:
                if eff_gen != self._sync_generation or eff_mode != self.software_mode:
                    return True
                if ok:
                    self._record_write_tracking(color_index, payload, now)
                else:
                    self._clear_write_tracking_on_failure(color_index)
            return True
        finally:
            self._active_write_session = None
            self._is_writing = False

    def _process_polled_colors(
        self,
        backend: SyncBackend,
        colors: list[Mapping[str, Any]],
        *,
        expected_gen: int | None = None,
        mode: str | None = None,
    ) -> None:
        with self._state_lock:
            eff_gen = self._sync_generation if expected_gen is None else expected_gen
            eff_mode = self.software_mode if mode is None else mode
            if eff_gen != self._sync_generation or eff_mode != self.software_mode:
                return

        caps = backend.capabilities
        if caps.active_slot_echo_guard:
            for color in colors:
                ai = color.get("index")
                if isinstance(ai, int) and ai in (0, 1):
                    emit_active = False
                    with self._state_lock:
                        if eff_gen != self._sync_generation or eff_mode != self.software_mode:
                            return
                        if ai != self._last_active_slot:
                            self._last_active_slot = ai
                            if time.time() - self._last_write_ts.get(ai, 0.0) >= 1.5:
                                emit_active = True
                    if emit_active:
                        self._emit_session_signal(eff_gen, eff_mode, "active_slot_changed", ai)

        for color in colors:
            color_index = int(color.get("index", 0))
            if "transparent" in color:
                is_transparent = bool(color["transparent"])
                clear_other = False
                emit_trans = False
                with self._state_lock:
                    if eff_gen != self._sync_generation or eff_mode != self.software_mode:
                        return
                    if caps.brush_clear_transparent and self._last_read_transparent.get(1 - color_index):
                        self._last_read_transparent[1 - color_index] = False
                        clear_other = True
                    if is_transparent != self._last_read_transparent.get(color_index, False):
                        self._last_read_transparent[color_index] = is_transparent
                        emit_trans = True
                if clear_other:
                    self._emit_session_signal(eff_gen, eff_mode, "transparent_changed", 1 - color_index, False)
                if emit_trans:
                    self._emit_session_signal(eff_gen, eff_mode, "transparent_changed", color_index, is_transparent)
                if is_transparent:
                    continue

            r = color.get("r")
            g = color.get("g")
            b = color.get("b")
            if r is None or g is None or b is None:
                continue

            emit_color = False
            picker_source = color.get("picker_source")
            picker_changed = bool(color.get("picker_changed", False))
            with self._state_lock:
                if eff_gen != self._sync_generation or eff_mode != self.software_mode:
                    return
                if picker_source is not None and picker_changed:
                    if _picker_sources_close(self._last_sai_picker.get(color_index), picker_source):
                        continue
                    self._last_sai_picker[color_index] = picker_source
                    self._last_synced_color[color_index] = (r, g, b)
                    self._external_picker_source[color_index] = (picker_source, (r, g, b))
                    emit_color = True
                else:
                    pending_companion_hsv = None
                    if caps.hsv_echo_dedup and color_index == 0 and self.companion_hsv is not None:
                        if self._last_companion_hsv is not None:
                            lh, ls, lv = self._last_companion_hsv
                            ch, cs, cv = self.companion_hsv
                            if abs(ch - lh) <= 0.1 and abs(cs - ls) <= 0.5 and abs(cv - lv) <= 0.5:
                                self._last_write_ts.pop(color_index, None)
                                self._last_write_old_color.pop(color_index, None)
                                continue
                        pending_companion_hsv = self.companion_hsv
                    else:
                        prev = self._last_synced_color.get(color_index)
                        if prev is not None:
                            lr, lg, lb = prev
                            if abs(r - lr) <= 2 and abs(g - lg) <= 2 and abs(b - lb) <= 2:
                                self._last_write_ts.pop(color_index, None)
                                self._last_write_old_color.pop(color_index, None)
                                continue

                    age = time.time() - self._last_write_ts.get(color_index, 0.0)
                    if age < 1.5:
                        old = self._last_write_old_color.get(color_index)
                        if old is None or _rgb_close((r, g, b), old):
                            continue

                    if pending_companion_hsv is not None:
                        self._last_companion_hsv = pending_companion_hsv

                    color_tuple = (r, g, b)
                    if self._last_synced_color.get(color_index) != color_tuple:
                        self._last_synced_color[color_index] = color_tuple
                        emit_color = True
                    if emit_color:
                        if picker_source is not None:
                            self._last_sai_picker[color_index] = picker_source
                            self._external_picker_source[color_index] = (picker_source, color_tuple)
                        else:
                            self._last_sai_picker.pop(color_index, None)
                            self._external_picker_source.pop(color_index, None)
            if emit_color:
                self._emit_session_signal(eff_gen, eff_mode, "color_changed", r, g, b, color_index)

    def run(self):
        last_status = None
        last_gen = -1
        for backend in self._backends.values():
            backend.on_run_start()

        while self.running:
            self._wake_event.wait(timeout=0.1)
            self._wake_event.clear()

            if not self.running:
                break
            with self._state_lock:
                enabled = self.sync_enabled
                gen = self._sync_generation
                mode = self.software_mode
                backend = self._backends.get(mode)
                if gen != last_gen:
                    last_status = None
                    last_gen = gen
            if not enabled:
                continue
            if self.paused:
                with self._state_lock:
                    allow_flush = bool(self._allow_paused_write and self._pending_writes)
                    self._allow_paused_write = False
                if not allow_flush:
                    continue

            if backend is None:
                continue

            try:
                backend.pre_tick()

                if self._dispatch_pending_write(backend, expected_gen=gen, mode=mode):
                    continue

                target_slot = None
                with self._state_lock:
                    if gen != self._sync_generation or mode != self.software_mode:
                        continue
                    if self._pending_active_slot is not None:
                        target_slot = self._pending_active_slot
                        self._pending_active_slot = None
                if target_slot is not None:
                    if backend.capabilities.standalone_active_slot_sync:
                        self._is_writing = True
                        self._active_write_session = (gen, mode)
                        try:
                            backend.sync_active_slot(target_slot)
                        finally:
                            self._active_write_session = None
                            self._is_writing = False
                    continue

                poll = backend.poll_state()

                with self._state_lock:
                    if gen != self._sync_generation or mode != self.software_mode or not self.sync_enabled:
                        continue

                # Emit transparent clears before active_slot_changed (SAI2 X-swap safety).
                for t_idx, t_flag in poll.transparent_updates:
                    should_emit = False
                    with self._state_lock:
                        if gen != self._sync_generation or mode != self.software_mode:
                            break
                        if t_flag != self._last_read_transparent.get(t_idx, False):
                            self._last_read_transparent[t_idx] = bool(t_flag)
                            should_emit = True
                    if should_emit:
                        self._emit_session_signal(gen, mode, "transparent_changed", t_idx, bool(t_flag))

                with self._state_lock:
                    if gen != self._sync_generation or mode != self.software_mode or not self.sync_enabled:
                        continue
                    if poll.clear_write_ts:
                        self._last_write_ts.pop(0, None)
                        self._last_write_ts.pop(1, None)
                    if poll.active_slot_changed_to is not None:
                        self._desired_active_slot = poll.active_slot_changed_to

                if poll.active_slot_changed_to is not None:
                    self._emit_session_signal(
                        gen, mode, "active_slot_changed", poll.active_slot_changed_to
                    )

                if poll.companion_reconnect_reason is not None:
                    self._emit_session_signal(
                        gen, mode, "companion_reconnect_needed", poll.companion_reconnect_reason
                    )

                status_key = (mode, poll.connected)
                if status_key != last_status:
                    if self._emit_session_signal(gen, mode, "status_changed", mode, poll.connected):
                        with self._state_lock:
                            if gen == self._sync_generation:
                                last_status = status_key

                err_pair = (poll.error_text, poll.permission_issue)
                with self._state_lock:
                    should_emit_err = (
                        gen == self._sync_generation
                        and mode == self.software_mode
                        and err_pair != self._last_error_text
                    )
                if should_emit_err:
                    if self._emit_session_signal(
                        gen, mode, "error_changed", mode, poll.error_text, poll.permission_issue
                    ):
                        with self._state_lock:
                            if gen == self._sync_generation:
                                self._last_error_text = err_pair

                if poll.connected and poll.colors:
                    self._process_polled_colors(
                        backend, poll.colors, expected_gen=gen, mode=mode
                    )

            except Exception as e:
                now = time.time()
                if now - getattr(self, "_last_loop_error_ts", 0.0) > 5.0:
                    self._last_loop_error_ts = now
                    _logger.warning("poll loop error: %r", e)

        for backend in self._backends.values():
            backend.on_disable()
