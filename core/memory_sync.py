import colorsys
import ctypes
import os
import sys
import threading
import time
from typing import Any
from collections.abc import Mapping

from PyQt6.QtCore import QObject, QThread, pyqtSignal

# Import native modules
from core import (
    csp_brush_link,
    csp_companion_sync,
    photocraft_color_sync,
    photoshop_color_sync,
    sai2_brush_link,
    udm_brush_link,
)
from core.logging_utils import get_logger, log_throttled

_logger = get_logger("memory_sync")


def _sai_picker_source(pending):
    space = pending.get("source_space")
    values = pending.get("source_values")
    return (space, values) if space and values else None


def _rgb_close(a: tuple | None, b: tuple | None, tolerance: int = 2) -> bool:
    """Return True when two RGB triples match within *tolerance* per channel."""
    if a is None or b is None:
        return False
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


class MemorySyncSignals(QObject):
    # Emitted when the drawing software color changes:
    # (r, g, b, color_index) where color_index is 0 = main/fg, 1 = sub/bg.
    color_changed = pyqtSignal(int, int, int, int)
    # Emitted when the drawing software reports a slot's transparent state
    # changed: (color_index, transparent).
    transparent_changed = pyqtSignal(int, bool)
    # Emitted when the drawing software's ACTIVE slot changes:
    # (color_index) 0 = main, 1 = sub. Only emitted while not transparent.
    active_slot_changed = pyqtSignal(int)
    # Emitted when the connection status changes: (software_mode, connected_bool)
    status_changed = pyqtSignal(str, bool)
    # Emitted when the connection failure reason changes:
    # (software_mode, error_text, permission_issue)
    # error_text is empty when the backend is connected / healthy.
    # permission_issue hints the failure is a UAC privilege mismatch
    # (e.g. Photoshop elevated, Colorink not) — the UI can offer a
    # one-click "relaunch as administrator".
    error_changed = pyqtSignal(str, str, bool)
    # Emitted once per disconnect episode when CSP Companion mode has a saved
    # session that failed to connect or dropped unexpectedly. Carries the
    # short reason code (e.g. "auth_failed", "connect_failed", "disconnected").
    companion_reconnect_needed = pyqtSignal(str)

class MemorySyncThread(QThread):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.signals = MemorySyncSignals()
        self.running = True
        self._wake_event = threading.Event()
        self._is_writing = False
        self._allow_paused_write = False
        
        # State variables
        self.software_mode = "csp"  # "csp" | "sai" | "udm" | "ps" | "photocraft" | "companion"
        self.sync_enabled = True
        self.paused = False
        
        # Versions for memory syncing
        self.csp_version = "auto"
        self.sai2_version = "auto"
        # Which SAI colour-panel mode the picker-field UI sync targets:
        # "auto" (detect from SAI) | "vhsv" | "hsv" | "hsl".
        self.sai2_panel_mode = "auto"
        self.udm_version = "auto"
        # SAI UI refresh is a single always-on mode (swatch repaint + verified
        # stroke-preview click, see core.sai2_ui_refresh). Kept as an
        # attribute only because update_versions() pushes it to the backend.
        self.sai_ui_refresh = "full"
        
        # Cache to prevent loops
        self._last_synced_color: dict[int, tuple[int, int, int]] = {}  # per slot
        # Timestamp of the last local write per slot. The PS script/CEP
        # bridge applies writes asynchronously (up to ~100 ms poll
        # latency); read-back echoes of the previous value during that
        # window must not yank the UI back (乱跳).
        self._last_write_ts: dict[int, float] = {}
        # Pre-write RGB value per slot, so echo suppression can reject only
        # the stale read-back instead of every PS change for 1.5 seconds.
        self._last_write_old_color: dict[int, tuple[int, int, int] | None] = {}
        # Pending writes are kept per slot. A single shared pending value
        # would let a quick fg write be overwritten by a bg write (and vice
        # versa) before the worker thread had a chance to apply it.
        self._pending_writes: dict[int, dict[str, Any]] = {}
        self._desired_active_slot: int | None = None       # most recently selected local slot (0/1)
        self._pending_active_slot: int | None = None       # standalone active-slot sync request
        self._last_read_transparent: dict[int, bool] = {}  # read-back dedup per slot
        self._last_active_slot: int | None = None          # 0/1/None dedup
        self.companion_hsv = None
        self._last_companion_hsv = (0.0, 0.0, 0.0)
        self._last_companion_connect_try = 0.0
        self._last_photocraft_connect_try = 0.0
        self._companion_reconnect_notified = False
        self.last_write_time = 0.0
        self._last_error_text = ("", False)
        
        # Instantiate per-software sync backends
        self.csp_sync = csp_brush_link.CSPSync()
        self.sai2_sync = sai2_brush_link.SAI2Sync()
        self.udm_sync = udm_brush_link.UDMSync()
        self.ps_sync = photoshop_color_sync.PhotoshopSync()
        self.photocraft_sync = photocraft_color_sync.PhotoCraftSync()
        self.companion_sync = csp_companion_sync.CSPCompanionSync()
        
        self.update_versions()
        
    def update_versions(self):
        # Set versions in backend scripts/instances
        self.csp_sync.set_version(self.csp_version)
        self.sai2_sync.set_version(self.sai2_version)
        self.sai2_sync.set_ui_refresh(self.sai_ui_refresh)
        self.sai2_sync.set_panel_mode(self.sai2_panel_mode)
        self.udm_sync.set_version(self.udm_version)
        self.ps_sync.set_version(getattr(self, 'ps_version', 'auto'))
        
    def set_software_mode(self, mode, initial_palette: dict | None = None):
        previous_mode = self.software_mode
        if self.software_mode == 'ps' and mode != 'ps':
            try:
                if hasattr(self.ps_sync, "cleanup_runtime_flags"):
                    self.ps_sync.cleanup_runtime_flags()
            except Exception as exc:
                log_throttled(_logger, "ps_cleanup_mode", "ps cleanup_runtime_flags failed: %s", exc)
        if self.software_mode == 'photocraft' and mode != 'photocraft':
            try:
                if hasattr(self.photocraft_sync, "disconnect"):
                    self.photocraft_sync.disconnect()
            except Exception as exc:
                log_throttled(_logger, "pc_disc_mode", "photocraft disconnect failed: %s", exc)
        self.software_mode = mode
        self._last_synced_color = {}
        self._last_write_ts = {}
        self._last_write_old_color = {}
        self._pending_writes = {}
        self._desired_active_slot = None
        self._pending_active_slot = None
        self._last_read_transparent = {}
        self._last_active_slot = None
        # 切走 / 切回同步目标时清掉 CSP 5.1 的不可用标记和 UDM 错误状态，避免切回后
        # 停留在过期报错而不再重新检测。
        self.csp_sync.unsupported_reason = ""
        if hasattr(self.udm_sync, "last_error"):
            self.udm_sync.last_error = ""
        if hasattr(self.udm_sync, "permission_issue"):
            self.udm_sync.permission_issue = False
        self._last_error_text = ("", False)
        self._last_companion_connect_try = 0.0
        self._last_photocraft_connect_try = 0.0
        self._companion_reconnect_notified = False

        # The virtual FG/BG mapping belongs to one SAI / PS session; entering or
        # leaving must start from a clean coordinator.
        active_hint = 0
        if initial_palette:
            active_hint = 0 if int(initial_palette.get("active_slot", 0)) == 0 else 1
        if previous_mode == 'sai' or mode == 'sai':
            reset_fn = getattr(self.sai2_sync, "reset_slot_mapping", None)
            if callable(reset_fn):
                try:
                    reset_fn(active_hint)
                except Exception:
                    pass
        if previous_mode == 'ps' or mode == 'ps':
            reset_fn = getattr(self.ps_sync, "reset_slot_mapping", None)
            if callable(reset_fn):
                try:
                    reset_fn(active_hint)
                except Exception:
                    pass

        if initial_palette:
            active_idx = int(initial_palette.get("active_slot", 0))
            off_idx = 1 if active_idx == 0 else 0
            now = time.time()
            self._last_active_slot = active_idx
            self._desired_active_slot = active_idx

            # Seed write tracking so stale read-back echoes from the newly
            # focused software are suppressed immediately (避免切到PS把颜色切回去)
            for idx in (0, 1):
                item = initial_palette.get(idx)
                if item and "rgb" in item:
                    self._last_synced_color[idx] = item["rgb"]
                    self._last_write_ts[idx] = now
                    self._last_write_old_color[idx] = None

            # Queue off-slot first, active-slot last (so active slot remains focused)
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
                    }

        if hasattr(self, "_wake_event"):
            self._wake_event.set()
        
    def _note_sai_observation(self, color: Mapping[str, Any]) -> None:
        """Feed a sai-mode poll read-back to the SAI UI refresher.

        The stroke preview's cached bitmap is re-rendered by SAI itself only
        when SAI's colour changes inside SAI — at which moment the cache
        colour equals the slot colour the poll just read. Every read is
        therefore noted as discovery evidence, and a change that is not the
        echo of our own write arms an immediate rediscovery (SAI has just
        re-rendered its preview cache in that colour).
        """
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
            # Any read that is not the echo of our own write is an SAI-side
            # colour event — including the first read after attach, when SAI's
            # cache still shows exactly this colour (startup case). Arm the
            # refresher so the preview is found (and verified) immediately
            # instead of waiting for a coincidental colour match.
            is_change = prev is None or not _rgb_close(rgb, prev)
            if is_change and (old is None or not _rgb_close(rgb, old)):
                sai.on_external_colour(rgb)
        except Exception:  # noqa: BLE001 - an observation must never break the poll
            pass

    def reset_companion_reconnect_state(self):
        """Reset companion reconnect throttling & notification tracking."""
        self._last_companion_connect_try = 0.0
        self._companion_reconnect_notified = False
        reset_fn = getattr(self.companion_sync, "reset_reconnect_tracking", None)
        if callable(reset_fn):
            reset_fn()
        if hasattr(self, "_wake_event"):
            self._wake_event.set()

    def reset_photocraft_reconnect_state(self):
        """Reset PhotoCraft reconnect throttling and wake the worker thread."""
        self._last_photocraft_connect_try = 0.0
        if hasattr(self, "_wake_event"):
            self._wake_event.set()

    def set_sync_enabled(self, enabled):
        self.sync_enabled = enabled
        if not enabled:
            self._last_synced_color = {}
            self._last_write_ts = {}
            self._last_write_old_color = {}
            self._pending_writes = {}
            self._desired_active_slot = None
            self._pending_active_slot = None
            try:
                if hasattr(self.ps_sync, "cleanup_runtime_flags"):
                    self.ps_sync.cleanup_runtime_flags()
            except Exception as exc:
                log_throttled(_logger, "ps_cleanup_reset", "ps cleanup_runtime_flags failed: %s", exc)
            try:
                if hasattr(self.photocraft_sync, "disconnect"):
                    self.photocraft_sync.disconnect()
            except Exception as exc:
                log_throttled(_logger, "pc_disc_reset", "photocraft disconnect failed: %s", exc)

    def write_color(self, r, g, b, hsv_u32=None, source_space=None, source_values=None,
                    transparent=False, color_index=0, slot_change: bool = False):
        color_index = int(color_index)
        pending = self._pending_writes.get(color_index)
        prev_slot_change = bool(pending.get("slot_change", False)) if pending is not None else False
        if pending is not None:
            old_color = pending.get("old_color")
        elif (time.time() - self._last_write_ts.get(color_index, 0.0)
                < 1.5):
            # A previous write to this slot is still in flight; keep the
            # original pre-write color so a stale read-back of it stays
            # suppressed even while the user keeps dragging.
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
        }
        self._desired_active_slot = color_index
        if self._pending_active_slot == color_index:
            self._pending_active_slot = None
        self.last_write_time = time.time()
        self._wake_event.set()

    def sync_active_slot(self, color_index: int) -> None:
        """Request syncing the active fg/bg editing slot to the drawing app
        without writing a new colour (used when re-clicking the active swatch
        in Colorink so PhotoCraft's Color panel snaps back in sync)."""
        idx = 0 if int(color_index) == 0 else 1
        self._desired_active_slot = idx
        self._pending_active_slot = idx
        self._wake_event.set()

    def flush_pending_writes(self, timeout: float = 0.2):
        """Immediately wake the background thread and wait up to *timeout*
        seconds until all pending writes have been dispatched to the drawing software."""
        self._wake_event.set()
        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self._pending_writes and self._pending_active_slot is None and not self._is_writing:
                break
            time.sleep(0.002)

    def request_paused_write_flush(self):
        """Non-blocking one-shot write dispatch while ``self.paused`` is True.

        Used during continuous color picking so each picked swatch reaches the
        drawing app without unpausing read-back polling or stalling the UI tick.
        """
        self._allow_paused_write = True
        self._wake_event.set()

    def _record_brush_clear(self, index: int, enabled: bool, ok: bool) -> None:
        """The tile is optimistic. Undo a rejected request and track external changes."""
        if enabled and not ok:
            self.signals.transparent_changed.emit(index, False)
        self._last_read_transparent[index] = bool(enabled and ok)
        if self._last_read_transparent.get(1 - index):
            self._last_read_transparent[1 - index] = False
            self.signals.transparent_changed.emit(1 - index, False)

    def _note_ps_write(self) -> None:
        """Open the post-write "assumed drawing" window on the PS bridge.

        The CEP panel applies the colour with ExtendScript on Photoshop's main
        thread and then keeps reading state with another ExtendScript every
        ~100 ms; each call blocks the message pump, and with Wintab the
        stylus packet queue stalls while it is blocked.  The user typically
        starts the next stroke in exactly that window after confirming a
        pick, so the opening pressure packet gets dropped.  Marking a short
        "assumed drawing" window lets the panel's periodic state read stand
        down for that moment (the apply itself is never delayed).
        """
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
        if self.software_mode == 'csp':
            return self.csp_sync.pid if self.csp_sync.pm else None
        elif self.software_mode == 'sai':
            status = self.sai2_sync.status()
            return status.get('pid')
        elif self.software_mode == 'udm':
            return self.udm_sync.pid if self.udm_sync.pm else None
        elif self.software_mode == 'ps':
            status_ = self.ps_sync.status()
            return status_.get('pid')
        elif self.software_mode == 'photocraft':
            return getattr(self.photocraft_sync, "pid", None)
        elif self.software_mode == 'companion':
            return None
        return None
        
    def stop(self, timeout_ms: int = 3000):
        """Signal the thread to stop, then wait with a timeout.

        Aborts any in-flight Companion TCP socket operations first so the
        worker loop can exit immediately instead of waiting on socket timeouts.
        """
        self.running = False
        self.sync_enabled = False
        self._wake_event.set()
        try:
            if hasattr(self.companion_sync, "abort"):
                self.companion_sync.abort()
            elif hasattr(self.companion_sync, "_disconnect"):
                self.companion_sync._disconnect()
        except Exception as exc:
            log_throttled(_logger, "companion_stop", "companion abort/disconnect failed: %s", exc)
        try:
            if hasattr(self.ps_sync, "cleanup_runtime_flags"):
                self.ps_sync.cleanup_runtime_flags()
        except Exception as exc:
            log_throttled(_logger, "ps_cleanup_stop", "ps cleanup_runtime_flags failed: %s", exc)
        try:
            if hasattr(self.photocraft_sync, "abort"):
                self.photocraft_sync.abort()
        except Exception as exc:
            log_throttled(_logger, "pc_abort_stop", "photocraft abort failed: %s", exc)
        if self.isRunning() and not self.wait(timeout_ms):
            # Detach from parent QObject so Qt never destroys a still-running
            # QThread if a third-party COM call is hung.
            try:
                self.setParent(None)
            except Exception:
                pass
        
    def run(self):
        last_status = None
        if hasattr(self.companion_sync, "reset_abort"):
            self.companion_sync.reset_abort()
        if hasattr(self.photocraft_sync, "reset_abort"):
            self.photocraft_sync.reset_abort()
        
        while self.running:
            # Wake up immediately when a write is queued; otherwise poll every 100ms
            self._wake_event.wait(timeout=0.1)
            self._wake_event.clear()
            
            if not self.running:
                break
            if not self.sync_enabled:
                continue
            if self.paused:
                if not (self._allow_paused_write and self._pending_writes):
                    self._allow_paused_write = False
                    continue
                self._allow_paused_write = False
                
            try:
                # 0) Optional non-blocking focus restore fallback for PhotoCraft
                if self.software_mode == 'photocraft':
                    consume_focus = getattr(self.photocraft_sync, "consume_focus_restore", None)
                    if callable(consume_focus) and consume_focus():
                        focus_fn = getattr(self.photocraft_sync, "focus_window", None)
                        if callable(focus_fn):
                            focus_fn()

                # 1) Handle write request
                if self._pending_writes:
                    self._is_writing = True
                    try:
                        # Atomic dual-write optimization (PS CEP bridge,
                        # PhotoCraft control, and SAI2's physical main/sub):
                        # If both slot 0 (fg) and slot 1 (bg) are queued, write
                        # both in one command.
                        sai_dual = (
                            self.software_mode == 'sai'
                            and hasattr(self.sai2_sync, "set_both_colors")
                        )
                        if ((self.software_mode in ('ps', 'photocraft') or sai_dual)
                                and 0 in self._pending_writes
                                and 1 in self._pending_writes):
                            p0 = self._pending_writes.pop(0)
                            p1 = self._pending_writes.pop(1)
                            r0, g0, b0 = p0["rgb"]
                            r1, g1, b1 = p1["rgb"]
                            now = time.time()
                            for idx, (r, g, b), p in ((0, (r0, g0, b0), p0), (1, (r1, g1, b1), p1)):
                                old = p.get("old_color")
                                if old is None:
                                    old = self._last_write_old_color.get(
                                        idx, self._last_synced_color.get(idx))
                                self._last_write_old_color[idx] = old
                                self._last_synced_color[idx] = (r, g, b)
                                self._last_write_ts[idx] = now
                            if self.software_mode == 'ps':
                                desired_slot = self._desired_active_slot
                                if desired_slot not in (0, 1):
                                    desired_slot = self._last_active_slot
                                if desired_slot not in (0, 1):
                                    desired_slot = 0
                                self._desired_active_slot = desired_slot
                                self._last_active_slot = desired_slot
                                self._pending_active_slot = None
                                clear = (p0, p1)[desired_slot]["transparent"]
                                ok = False
                                if hasattr(self.ps_sync, "set_both_colors"):
                                    try:
                                        ok = self.ps_sync.set_both_colors(
                                            r0, g0, b0, r1, g1, b1,
                                            active_slot=desired_slot, transparent=clear,
                                        )
                                    except TypeError:
                                        self.ps_sync.set_both_colors(r0, g0, b0, r1, g1, b1)
                                else:
                                    self.ps_sync.set_color(r1, g1, b1, color_index=1)
                                    self.ps_sync.set_color(r0, g0, b0, color_index=0)
                                self._record_brush_clear(desired_slot, clear, ok)
                                self._note_ps_write()
                            elif self.software_mode == 'sai':
                                desired_slot = self._desired_active_slot
                                if desired_slot not in (0, 1):
                                    desired_slot = self._last_active_slot
                                if desired_slot not in (0, 1):
                                    desired_slot = 0
                                self._desired_active_slot = desired_slot
                                self._last_active_slot = desired_slot
                                self._pending_active_slot = None
                                try:
                                    self.sai2_sync.set_both_colors(
                                        r0, g0, b0, r1, g1, b1,
                                        active_slot=desired_slot,
                                        fg_transparent=bool(p0.get("transparent", False)),
                                        bg_transparent=bool(p1.get("transparent", False)),
                                        picker_sources=(_sai_picker_source(p0), _sai_picker_source(p1)),
                                    )
                                except TypeError:
                                    # Partial test stub: fall back to per-slot
                                    # writes rather than dropping the colours.
                                    for idx, (r, g, b) in ((1, (r1, g1, b1)),
                                                           (0, (r0, g0, b0))):
                                        try:
                                            self.sai2_sync.set_color(r, g, b)
                                        except TypeError:
                                            self.sai2_sync.set_color(
                                                r, g, b, color_index=idx)
                                # The seed plan parks the off slot opaque
                                # (sub alpha is always written 0xFF), so only
                                # the active slot may stay transparent.
                                active_flags = (
                                    bool(p0.get("transparent", False)),
                                    bool(p1.get("transparent", False)),
                                )
                                self._last_read_transparent[desired_slot] = (
                                    active_flags[desired_slot])
                                self._last_read_transparent[1 - desired_slot] = False
                            else:
                                desired_slot = self._desired_active_slot
                                if desired_slot in (0, 1):
                                    self._last_active_slot = desired_slot
                                self._pending_active_slot = None
                                active = desired_slot if desired_slot in (0, 1) else 0
                                clear = (p0, p1)[active]["transparent"]
                                ok = False
                                if hasattr(self.photocraft_sync, "set_both_colors"):
                                    try:
                                        ok = self.photocraft_sync.set_both_colors(
                                            r0, g0, b0, r1, g1, b1,
                                            fg_source=(p0.get("source_space"), p0.get("source_values")),
                                            bg_source=(p1.get("source_space"), p1.get("source_values")),
                                            active_slot=desired_slot,
                                            transparent=clear,
                                        )
                                    except TypeError:
                                        self.photocraft_sync.set_both_colors(
                                            r0, g0, b0, r1, g1, b1,
                                            fg_source=(p0.get("source_space"), p0.get("source_values")),
                                            bg_source=(p1.get("source_space"), p1.get("source_values")),
                                        )
                                else:
                                    self.photocraft_sync.set_color(r1, g1, b1, color_index=1)
                                    self.photocraft_sync.set_color(r0, g0, b0, color_index=0)
                                self._record_brush_clear(active, clear, ok)
                            continue

                        # GUI 线程可能同时整体替换 _pending_writes（
                        # set_sync_enabled/set_software_mode），判空与取键
                        # 之间被替换会抛 StopIteration/KeyError——必须捕获，
                        # 否则写入被裸 except 静默吞掉。
                        try:
                            color_index = next(iter(self._pending_writes))
                        except StopIteration:
                            continue
                        try:
                            pending = self._pending_writes.pop(color_index)
                        except KeyError:
                            continue
                        r, g, b = pending["rgb"]
                        hsv_override = pending["hsv_u32"]
                        src_space = pending["source_space"]
                        src_vals = pending["source_values"]
                        transparent = pending["transparent"]

                        old_color = pending.get("old_color")
                        if old_color is None:
                            old_color = self._last_write_old_color.get(
                                color_index, self._last_synced_color.get(color_index))
                        brush_mode = self.software_mode in ("ps", "photocraft")
                        if transparent and not brush_mode and self.software_mode not in ("companion", "udm", "sai"):
                            _logger.warning("transparent write unsupported in mode '%s' — skipped", self.software_mode)
                            continue
                        self._last_write_old_color[color_index] = old_color
                        self._last_synced_color[color_index] = (r, g, b)
                        self._last_write_ts[color_index] = time.time()

                        if transparent and not brush_mode:
                            # Transparent is a flag on the ACTIVE slot
                            # (companion: IsColorTransparent; UDM memory:
                            # +0x08 = 0xFFFFFFFF). Both main and sub slots
                            # support it — the backends activate the target
                            # slot before setting the flag.
                            if self.software_mode == 'companion':
                                self.companion_sync.set_color(
                                    r, g, b, hsv_u32=hsv_override, transparent=True,
                                    color_index=color_index,
                                )
                                if hsv_override:
                                    _U32 = 4294967295
                                    self.companion_hsv = (
                                        hsv_override[0] / _U32 * 360.0,
                                        hsv_override[1] / _U32 * 100.0,
                                        hsv_override[2] / _U32 * 100.0,
                                    )
                                    self._last_companion_hsv = self.companion_hsv
                                self._last_read_transparent[color_index] = True
                            elif self.software_mode == 'udm':
                                self.udm_sync.set_color(
                                    r, g, b, source_space=src_space,
                                    source_values=src_vals, transparent=True,
                                    color_index=color_index,
                                )
                                self._last_read_transparent[0] = True
                            elif self.software_mode == 'sai':
                                previous_slot = self._last_active_slot
                                setter = getattr(self.sai2_sync, "set_slot_color", None)
                                if callable(setter):
                                    setter(
                                        r, g, b, color_index=color_index,
                                        transparent=True,
                                        slot_change=bool(pending.get("slot_change", False)),
                                    )
                                else:
                                    self.sai2_sync.set_color(r, g, b)
                                self._last_read_transparent[color_index] = True
                                self._last_active_slot = color_index
                                if previous_slot is not None and previous_slot != color_index:
                                    # A slot switch in SAI2 always restores the
                                    # old slot to opaque.
                                    self._last_read_transparent[1 - color_index] = False
                            continue

                        if self.software_mode == 'csp':
                            self.csp_sync.set_color(
                                r, g, b, source_space=src_space,
                                source_values=src_vals, color_index=color_index,
                            )
                            self._last_synced_color[color_index] = (r, g, b)
                            self._last_read_transparent[color_index] = False
                        elif self.software_mode == 'sai':
                            previous_slot = self._last_active_slot
                            switched = bool(pending.get("slot_change", False))
                            if previous_slot is not None and previous_slot != color_index:
                                switched = True
                            setter = getattr(self.sai2_sync, "set_slot_color", None)
                            if callable(setter):
                                setter(
                                    r, g, b, color_index=color_index,
                                    transparent=False,
                                    slot_change=bool(pending.get("slot_change", False)),
                                    picker_source=_sai_picker_source(pending),
                                )
                            else:
                                self.sai2_sync.set_color(r, g, b)
                            self._last_active_slot = color_index
                            self._last_read_transparent[color_index] = False
                            if switched:
                                # Native SAI2 rule: swapping / switching slots
                                # exits transparent mode on BOTH slots.
                                self._last_read_transparent[1 - color_index] = False
                        elif self.software_mode == 'udm':
                            self.udm_sync.set_color(
                                r, g, b, source_space=src_space,
                                source_values=src_vals, color_index=color_index,
                            )
                            self._last_synced_color[color_index] = (r, g, b)
                            self._last_read_transparent[color_index] = False
                        elif self.software_mode == 'ps':
                            setter = getattr(self.ps_sync, "set_slot_color", None)
                            if callable(setter):
                                ok = setter(
                                    r, g, b,
                                    color_index=color_index,
                                    transparent=transparent,
                                    slot_change=bool(pending.get("slot_change", False)),
                                )
                            else:
                                ok = self.ps_sync.set_color(r, g, b, color_index=color_index)
                            self._record_brush_clear(color_index, transparent, ok)
                            self._last_active_slot = color_index
                            if not getattr(self.ps_sync, "last_write_was_noop", False):
                                self._note_ps_write()
                        elif self.software_mode == 'photocraft':
                            force_slot = bool(pending.get("slot_change", False))
                            if self._pending_active_slot == color_index:
                                self._pending_active_slot = None
                            self._last_active_slot = color_index
                            try:
                                ok = self.photocraft_sync.set_color(
                                    r, g, b, color_index=color_index,
                                    source_space=src_space, source_values=src_vals,
                                    force_slot_sync=force_slot,
                                    transparent=transparent,
                                )
                            except TypeError:
                                ok = self.photocraft_sync.set_color(
                                    r, g, b, color_index=color_index,
                                    source_space=src_space, source_values=src_vals,
                                )
                            self._record_brush_clear(color_index, transparent, ok)
                        elif self.software_mode == 'companion':
                            self.companion_sync.set_color(
                                r, g, b, hsv_u32=hsv_override, color_index=color_index,
                            )
                            # Seed dedup with what we just wrote so the read-back
                            # echo is suppressed (HSV dedup below catches it).
                            if hsv_override:
                                _U32 = 4294967295
                                self.companion_hsv = (
                                    hsv_override[0] / _U32 * 360.0,
                                    hsv_override[1] / _U32 * 100.0,
                                    hsv_override[2] / _U32 * 100.0,
                                )
                            else:
                                h_norm, s_norm, v_norm = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                                self.companion_hsv = (h_norm * 360.0, s_norm * 100.0, v_norm * 100.0)
                            self._last_companion_hsv = self.companion_hsv
                            self._last_read_transparent[color_index] = False
                    finally:
                        self._is_writing = False
                    continue

                # 1b) Standalone active-slot sync (e.g. user re-clicked the
                # already-active fg/bg swatch in Colorink to pull PhotoCraft's
                # Color panel highlight back in sync without rewriting RGB).
                if self._pending_active_slot is not None:
                    target_slot = self._pending_active_slot
                    self._pending_active_slot = None
                    if self.software_mode == 'photocraft':
                        set_slot_fn = getattr(self.photocraft_sync, "set_active_slot", None)
                        if callable(set_slot_fn):
                            self._is_writing = True
                            try:
                                if set_slot_fn(target_slot, force=True):
                                    self._last_active_slot = target_slot
                            finally:
                                self._is_writing = False
                    elif self.software_mode == 'ps':
                        set_slot_fn = getattr(self.ps_sync, "sync_active_slot", None)
                        if callable(set_slot_fn):
                            self._is_writing = True
                            try:
                                if set_slot_fn(target_slot):
                                    self._last_active_slot = target_slot
                                    if not getattr(self.ps_sync, "last_write_was_noop", False):
                                        self._note_ps_write()
                            finally:
                                self._is_writing = False
                    elif self.software_mode == 'sai':
                        if target_slot != self._last_active_slot:
                            set_slot_fn = getattr(
                                self.sai2_sync, "sync_active_slot", None)
                            if callable(set_slot_fn):
                                self._is_writing = True
                                try:
                                    set_slot_fn(target_slot)
                                    self._last_active_slot = target_slot
                                finally:
                                    self._is_writing = False
                    continue
                
                # 2) Handle read request (polling)
                # Each entry is a color dict with r/g/b plus optional
                # "index" (0 = main/fg, 1 = sub/bg) and "transparent".
                colors: list[Mapping[str, Any]] = []
                connected = False

                if self.software_mode == 'csp':
                    # 纯内存模式（CSP 4.x / 5.0）：只读取主色槽，与 companion 独立。
                    main_color = self.csp_sync.get_color()
                    if main_color is not None:
                        colors.append(main_color)
                    status = self.csp_sync.status()
                    connected = status.get('connected', False)
                    # CSP 5.1 内存同步已移除：把原因抛给 UI（显示在同步页），
                    # 引导改用手机（Companion）模式；恢复连接时同样把错误清掉。
                    csp_unsupported = status.get('unsupported_reason') or ""
                    err_pair = (csp_unsupported, False)
                    if err_pair != self._last_error_text:
                        self._last_error_text = err_pair
                        self.signals.error_changed.emit(
                            self.software_mode, csp_unsupported, False)
                elif self.software_mode == 'sai':
                    # Dual-slot polling is preferred: it detects SAI's own X
                    # swap and the native transparent flag.  Minimal fake
                    # backends in older tests only implement get_color(), so
                    # fall back to the legacy single-slot read.
                    poll_fn = getattr(self.sai2_sync, "poll_slots", None)
                    result = poll_fn() if callable(poll_fn) else None
                    if result is not None:
                        colors = list(result.colors)
                        # Emit transparent clears BEFORE active_slot_changed so
                        # clearing the old slot's transparent badge arrives
                        # while that slot is still active (never hijacking focus
                        # back to the old slot after an X swap).
                        for t_idx, t_flag in result.transparent_updates:
                            if t_flag != self._last_read_transparent.get(t_idx, False):
                                self._last_read_transparent[t_idx] = bool(t_flag)
                                self.signals.transparent_changed.emit(
                                    t_idx, bool(t_flag))
                        prev_active = self._last_active_slot
                        self._last_active_slot = result.active_slot
                        slot_realigned = (
                            prev_active is not None
                            and prev_active != result.active_slot
                        )
                        if result.active_slot_changed or slot_realigned:
                            self._desired_active_slot = result.active_slot
                            self._last_write_ts.pop(0, None)
                            self._last_write_ts.pop(1, None)
                            self.signals.active_slot_changed.emit(
                                result.active_slot)
                        # Physical main is always the active slot.  Feed every
                        # read as preview evidence, but only arm the immediate
                        # rediscovery for a genuinely external change (not the
                        # echo of our own write and not transparent mode).
                        raw_rgb = result.raw_main_rgb
                        note_fn = getattr(self.sai2_sync, "note_colour", None)
                        if callable(note_fn):
                            note_fn(raw_rgb)
                        if result.raw_main_changed:
                            external_fn = getattr(
                                self.sai2_sync, "on_external_colour", None)
                            if callable(external_fn):
                                external_fn(raw_rgb)
                    else:
                        color = self.sai2_sync.get_color()
                        if color is not None:
                            colors = [color]
                            self._note_sai_observation(color)
                    status = self.sai2_sync.status()
                    connected = status.get('connected', False)
                    # Land a UI refresh that the write path had to throttle or
                    # defer (drag bursts, or SAI mid-interaction), so the last
                    # colour of a drag still reaches SAI's widgets.
                    tick_fn = getattr(self.sai2_sync, "tick_ui_refresh", None)
                    if callable(tick_fn):
                        tick_fn()
                elif self.software_mode == 'udm':
                    main_color = self.udm_sync.get_color()
                    sub_color = self.udm_sync.get_sub_color()
                    if main_color is not None:
                        colors.append(main_color)
                    if sub_color is not None:
                        colors.append(sub_color)
                    active = self.udm_sync.get_active_slot_index()
                    if active is not None and active != self._last_active_slot:
                        self._last_active_slot = active
                        self.signals.active_slot_changed.emit(active)
                    status = self.udm_sync.status()
                    connected = status.get('connected', False)
                elif self.software_mode == 'ps':
                    # Signal liveness so the CEP panel knows Colorink is active
                    if hasattr(self.ps_sync, "touch_client_alive"):
                        self.ps_sync.touch_client_alive()

                    # Painting protection: detect if the user is actively painting in Photoshop
                    # (Photoshop is foreground and stylus / left mouse button is pressed).
                    is_physically_painting = False
                    try:
                        ps_pid = getattr(self.ps_sync, "pid", None)
                        if ps_pid and ctypes is not None:
                            hwnd = ctypes.windll.user32.GetForegroundWindow()
                            if hwnd:
                                fg_pid = ctypes.c_ulong()
                                ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
                                if fg_pid.value == ps_pid:
                                    # VK_LBUTTON = 0x01
                                    if ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000:
                                        # VK_MENU = 0x12 (Alt key: Photoshop temporary eyedropper)
                                        is_alt = bool(ctypes.windll.user32.GetAsyncKeyState(0x12) & 0x8000)
                                        if not is_alt:
                                            is_physically_painting = True
                    except Exception:
                        pass
                    # Driver-agnostic fallback (Wintab + Huion/XP-Pen): some
                    # drivers never set VK_LBUTTON for the pen tip, so the
                    # check above misses real strokes.  The user almost always
                    # starts drawing right after confirming a pick, so treat
                    # the short post-write window as "painting" too and keep
                    # the panel's periodic state ExtendScript quiet while the
                    # first stroke's pressure packets are being delivered.
                    is_painting = is_physically_painting
                    if not is_painting:
                        active = getattr(self.ps_sync, "assume_drawing_active", None)
                        if callable(active):
                            try:
                                is_painting = bool(active())
                            except Exception:
                                pass
                    if hasattr(self.ps_sync, "set_drawing"):
                        self.ps_sync.set_drawing(is_painting)

                    # Single sync path for every Photoshop edition: the
                    # user-level CEP bridge. read_state() is a plain local
                    # file read (never touches Photoshop's main thread).
                    # Dual-slot SwapSlotCoordinator polling runs whenever the
                    # user is not physically dragging a brush so applyScript's
                    # immediate state_<pid>.txt write clears the async echo
                    # guard right away; legacy test stubs without poll_slots()
                    # keep the original get_color()/get_bg_color() path.
                    poll_fn = getattr(self.ps_sync, "poll_slots", None)
                    if callable(poll_fn):
                        if not is_physically_painting:
                            result = poll_fn()
                            if result is not None:
                                colors = list(result.colors)
                                prev_active = self._last_active_slot
                                self._last_active_slot = result.active_slot
                                slot_realigned = (
                                    prev_active is not None
                                    and prev_active != result.active_slot
                                )
                                if result.active_slot_changed or slot_realigned:
                                    self._desired_active_slot = result.active_slot
                                    self._last_write_ts.pop(0, None)
                                    self._last_write_ts.pop(1, None)
                                    self.signals.active_slot_changed.emit(
                                        result.active_slot)
                    elif not is_painting:
                        fg = self.ps_sync.get_color()
                        bg = self.ps_sync.get_bg_color()
                        if fg is not None:
                            colors.append(fg)
                        if bg is not None:
                            colors.append(bg)
                        if fg is not None and bg is not None:
                            prev_fg = self._last_synced_color.get(0)
                            prev_bg = self._last_synced_color.get(1)
                            if prev_fg is not None and prev_bg is not None:
                                fg_rgb = (fg.get("r"), fg.get("g"), fg.get("b"))
                                bg_rgb = (bg.get("r"), bg.get("g"), bg.get("b"))
                                fg_is_old_bg = _rgb_close(fg_rgb, prev_bg)
                                bg_is_old_fg = _rgb_close(bg_rgb, prev_fg)
                                if fg_is_old_bg and bg_is_old_fg:
                                    self._last_write_ts.pop(0, None)
                                    self._last_write_ts.pop(1, None)
                    # status() is cheap (file/process checks) — keep the
                    # connection flag fresh every loop.
                    status = self.ps_sync.status()
                    connected = status.get('connected', False)
                elif self.software_mode == 'photocraft':
                    pc = self.photocraft_sync
                    is_pc_connected = bool(getattr(pc, "is_connected", False))
                    if not is_pc_connected:
                        now_ts = time.time()
                        if now_ts - self._last_photocraft_connect_try >= 1.2:
                            self._last_photocraft_connect_try = now_ts
                            is_pc_connected = bool(pc.connect())

                    if is_pc_connected:
                        self._last_photocraft_connect_try = 0.0
                        # Painting protection & foreground check for adaptive poll cadence
                        is_painting = False
                        fg_active = True
                        try:
                            pc_pid = getattr(pc, "pid", None)
                            if pc_pid and ctypes is not None:
                                hwnd = ctypes.windll.user32.GetForegroundWindow()
                                if hwnd:
                                    fg_pid = ctypes.c_ulong()
                                    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
                                    fg_val = int(fg_pid.value or 0)
                                    fg_active = (fg_val == pc_pid) or (fg_val == os.getpid())
                                    if fg_val == pc_pid:
                                        if ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000:
                                            is_alt = bool(ctypes.windll.user32.GetAsyncKeyState(0x12) & 0x8000)
                                            if not is_alt:
                                                is_painting = True
                        except Exception:
                            pass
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
                                # External X-swap active-slot sync: when the user
                                # presses X (or clicks toolbar ⇄) in PhotoCraft,
                                # PhotoCraftSync flips its active_slot mapping so
                                # Colorink moves its highlight ring between FG and
                                # BG (matching CSP/UDM) without shuffling swatches.
                                pc_active = getattr(pc, "active_slot", None)
                                if isinstance(pc_active, int) and pc_active in (0, 1):
                                    if self._last_active_slot is None:
                                        self._last_active_slot = pc_active
                                    elif pc_active != self._last_active_slot:
                                        self._last_active_slot = pc_active
                                        self._desired_active_slot = pc_active
                                        self._last_write_ts.pop(0, None)
                                        self._last_write_ts.pop(1, None)
                                        self.signals.active_slot_changed.emit(pc_active)
                                # Fallback raw-swap detection (for stubs/backends
                                # that report raw swapped fg/bg directly): clear
                                # echo suppression so both swatches refresh cleanly.
                                if fg is not None and bg is not None:
                                    prev_fg = self._last_synced_color.get(0)
                                    prev_bg = self._last_synced_color.get(1)
                                    if prev_fg is not None and prev_bg is not None:
                                        fg_rgb = (fg.get("r"), fg.get("g"), fg.get("b"))
                                        bg_rgb = (bg.get("r"), bg.get("g"), bg.get("b"))
                                        if _rgb_close(fg_rgb, prev_bg) and _rgb_close(bg_rgb, prev_fg):
                                            self._last_write_ts.pop(0, None)
                                            self._last_write_ts.pop(1, None)
                        connected = bool(getattr(pc, "is_connected", False))
                    else:
                        connected = False
                elif self.software_mode == 'companion':
                    is_comp_connected = bool(getattr(self.companion_sync, "_connected", False))
                    has_sess_fn = (
                        getattr(self.companion_sync, "has_session", None)
                        or getattr(self.companion_sync, "_has_session", None)
                    )
                    has_sess = bool(has_sess_fn()) if callable(has_sess_fn) else True
                    color = None
                    if is_comp_connected:
                        self._last_companion_connect_try = 0.0
                        color = self.companion_sync.get_color_hsv()
                    elif has_sess:
                        now_ts = time.time()
                        if now_ts - self._last_companion_connect_try >= 1.2:
                            self._last_companion_connect_try = now_ts
                            color = self.companion_sync.get_color_hsv()

                    if color:
                        colors = [color]
                        self.companion_hsv = (color["h"], color["s"], color["v"])
                    else:
                        self.companion_hsv = None

                    status_fn = getattr(self.companion_sync, "status_lite", None) or self.companion_sync.status
                    status = status_fn()
                    connected = bool(status.get('connected', False))
                    if connected:
                        self._companion_reconnect_notified = False
                        self._last_companion_connect_try = 0.0
                    else:
                        needs_fn = getattr(self.companion_sync, "needs_reconnect", None)
                        if (
                            callable(needs_fn)
                            and needs_fn()
                            and not self._companion_reconnect_notified
                        ):
                            self._companion_reconnect_notified = True
                            reason = getattr(self.companion_sync, "last_error", "") or "connect_failed"
                            self.signals.companion_reconnect_needed.emit(reason)
                    
                # Notify status change
                status_key = (self.software_mode, connected)
                if status_key != last_status:
                    self.signals.status_changed.emit(self.software_mode, connected)
                    last_status = status_key

                # Notify failure reason changes (Photoshop COM etc.) so the
                # UI can show *why* the backend is not connected.
                err_text = ""
                perm_issue = False
                if not connected and self.software_mode == 'ps':
                    err_text = getattr(self.ps_sync, "last_error", "") or ""
                    perm_issue = bool(getattr(self.ps_sync, "permission_issue", False))
                elif not connected and self.software_mode == 'photocraft':
                    err_text = getattr(self.photocraft_sync, "last_error", "") or ""
                    perm_issue = False
                elif not connected and self.software_mode == 'udm':
                    err_text = getattr(self.udm_sync, "last_error", "") or ""
                    perm_issue = bool(getattr(self.udm_sync, "permission_issue", False))
                if (err_text, perm_issue) != self._last_error_text:
                    self._last_error_text = (err_text, perm_issue)
                    self.signals.error_changed.emit(self.software_mode, err_text, perm_issue)

                if not connected or not colors:
                    continue

                # Active-slot tracking (companion mode): CSP reports
                # CurrentColorIndex in every read-back. The write applies
                # asynchronously over TCP, so its read-back echo lags behind
                # local clicks; following it would yank the highlight back to
                # a stale slot during rapid fg/bg switching (抽搐). Suppress
                # the echo within the write window — the same 1.5 s guard as
                # the PS colour echo — so local slot selection stays
                # authoritative while a write settles.
                if self.software_mode == 'companion':
                    for color in colors:
                        ai = color.get("index")
                        if isinstance(ai, int) and ai in (0, 1) and ai != self._last_active_slot:
                            self._last_active_slot = ai
                            if time.time() - self._last_write_ts.get(ai, 0.0) < 1.5:
                                continue
                            self.signals.active_slot_changed.emit(ai)

                # Process each reported slot (main index 0, sub index 1).
                # Transparent read-back: CSP reports the drawing color is
                # transparent via IsCurrentColorTransparent (companion) or
                # the memory flag (CSP 5.1 main slot, get_color returns
                # "transparent": 0/1). Mirror onto the UI and skip the RGB
                # update — the channel values are meaningless then.
                # Entries WITHOUT an explicit "transparent" key are pure RGB
                # observations (companion UI main/sub) — they must not emit
                # transparent signals, or a routine RGB change would clear a
                # slot's transparent state that the dedicated flag observer
                # (ui["transparent"]) is still reporting as set.
                for color in colors:
                    color_index = int(color.get("index", 0))
                    if "transparent" in color:
                        is_transparent = bool(color["transparent"])
                        if (self.software_mode in ("ps", "photocraft")
                                and self._last_read_transparent.get(1 - color_index)):
                            self._last_read_transparent[1 - color_index] = False
                            self.signals.transparent_changed.emit(1 - color_index, False)
                        if is_transparent != self._last_read_transparent.get(color_index, False):
                            self._last_read_transparent[color_index] = is_transparent
                            self.signals.transparent_changed.emit(color_index, is_transparent)
                        if is_transparent:
                            continue

                    r = color.get('r')
                    g = color.get('g')
                    b = color.get('b')
                    if r is None or g is None or b is None:
                        continue

                    if self.software_mode == 'companion' and color_index == 0 and self.companion_hsv is not None:
                        lh, ls, lv = self._last_companion_hsv
                        ch, cs, cv = self.companion_hsv
                        if abs(ch - lh) <= 0.1 and abs(cs - ls) <= 0.5 and abs(cv - lv) <= 0.5:
                            continue
                        self._last_companion_hsv = self.companion_hsv
                    else:
                        prev = self._last_synced_color.get(color_index)
                        if prev is not None:
                            lr, lg, lb = prev
                            if abs(r - lr) <= 2 and abs(g - lg) <= 2 and abs(b - lb) <= 2:
                                # The target value has been observed in the drawing software;
                                # close the write window immediately.
                                self._last_write_ts.pop(color_index, None)
                                self._last_write_old_color.pop(color_index, None)
                                continue

                    # Asynchronous write suppression (up to 1.5s):
                    # While a write is in flight or settling in the drawing software,
                    # the read-back may echo the previous/stale value. Suppress
                    # that stale echo so switching software or picking colors never
                    # causes the UI to revert or jitter ("把颜色切回去").
                    age = time.time() - self._last_write_ts.get(color_index, 0.0)
                    if age < 1.5:
                        old = self._last_write_old_color.get(color_index)
                        if old is None or _rgb_close((r, g, b), old):
                            continue

                    color_tuple = (r, g, b)
                    if self._last_synced_color.get(color_index) != color_tuple:
                        self._last_synced_color[color_index] = color_tuple
                        self.signals.color_changed.emit(r, g, b, color_index)
                    
            except Exception as e:
                # 轮询循环兜底：限频记录（每 5 秒最多一条），绝不静默——
                # 之前裸 except 吞掉一切，任何后端/竞态故障都不可见。
                now = time.time()
                if now - getattr(self, "_last_loop_error_ts", 0.0) > 5.0:
                    self._last_loop_error_ts = now
                    _logger.warning("poll loop error: %r", e)
        try:
            if hasattr(self.ps_sync, "cleanup_runtime_flags"):
                self.ps_sync.cleanup_runtime_flags()
        except Exception:
            pass
        try:
            if hasattr(self.photocraft_sync, "disconnect"):
                self.photocraft_sync.disconnect()
        except Exception:
            pass
