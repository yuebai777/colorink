#!/usr/bin/env python3
"""Photoshop colour sync via the unified user-level CEP script bridge.

Every Photoshop edition — genuine, green/portable, or custom install — shares
ONE sync path: the user-level CEP bridge deployed into
``%APPDATA%\\Adobe\\CEP\\extensions\\ColorinkBridge`` (see
:mod:`core.photoshop_script_bridge`), routed per instance by PID.

Supports both colour slots: ``color_index`` 0 = foreground (main),
1 = background (sub). The transparent swatch selects the brush's Clear mode.
"""

import ctypes
import sys
import time

import psutil

from core import i18n
from core.photoshop_instances import (
    SCRIPT_BRIDGE_KIND,
    PhotoshopInstance,
    detect_instances,
    pick_target,
)
from core.photoshop_script_bridge import (
    PANEL_VERSION,
    PhotoshopScriptBridge,
)
from core.swap_slot_coordinator import (
    PhysicalPaletteSnapshot,
    SwapPollResult,
    SwapSlotCoordinator,
    SwapWritePlan,
    rgb_close,
)

# ---- constants -----------------------------------------------------------

PROCESS_NAME = "Photoshop.exe"
# CEP commands apply asynchronously (~25–150 ms) and the Wintab silence shield
# spans 1.5 s; keep the pre-write physical echo guard slightly wider so a stale
# state_<pid>.txt read-back can never be misread as an external X-swap.
ASYNC_ECHO_WINDOW_S = 1.8
from core.logging_utils import get_logger

_logger = get_logger("photoshop")
DEBUG = False


def log(msg: str) -> None:
    if DEBUG:
        _logger.info("[PhotoshopSync] %s", msg)


def clamp8(v: int) -> int:
    return max(0, min(255, int(v)))


# ---------------------------------------------------------------------------
# PhotoshopSync
# ---------------------------------------------------------------------------


class PhotoshopSync:
    """Colour bridge to Adobe Photoshop via the user-level CEP script bridge.

    Usage::

        ps = PhotoshopSync()
        ps.connect()
        rgb = ps.get_color()              # -> {'r': 128, 'g': 64, 'b': 32, 'index': 0}
        rgb_bg = ps.get_bg_color()        # -> {..., 'index': 1}
        ps.set_color(255, 0, 0)           # -> True (foreground)
        ps.set_color(0, 0, 255, 1)        # -> True (background)
        print(ps.status())                # -> {connected, backend, pid, ...}
    """

    def __init__(self) -> None:
        self._pid: int | None = None
        self._proc_handle: int = 0     # Win32 process handle for fast alive check
        self.current_version: str = "auto"  # selected instance label
        self.process_name: str = PROCESS_NAME
        self.backend: str = ""       # "" | "script-bridge"
        self._bridge: PhotoshopScriptBridge | None = None
        self._instances: list[PhotoshopInstance] = []
        self._detect_ts: float = 0.0
        # User-facing reason for the last failed connect / read / write.
        self.last_error: str = ""
        self.permission_issue: bool = False
        # Shared virtual-slot state machine (same UX as SAI2 / PhotoCraft / CSP):
        # Colorink slot 0 (FG) and slot 1 (BG) keep their swatch positions;
        # physical PS foreground always holds Colorink's active slot so clicking
        # BG paints with BG immediately and pressing X in PS moves only the
        # highlight ring.
        self.coordinator = SwapSlotCoordinator()
        self._inflight: dict | None = None
        self._brush_clear = False
        self.last_write_was_noop: bool = False

    # -- instance discovery -----------------------------------------------------

    def _detect(self, force: bool = False) -> list[PhotoshopInstance]:
        """Cached (2 s TTL) snapshot of the running Photoshop instances."""
        now = time.monotonic()
        if force or now - self._detect_ts > 2.0:
            try:
                self._instances = detect_instances()
            except Exception:
                self._instances = []
            self._detect_ts = now
        return self._instances

    # -- connect -----------------------------------------------------------------

    def connect(self) -> bool:
        """Prepare the bridge for I/O. Only status() confirms a live panel."""
        if self._has_target():
            return True

        self._reset()

        instances = self._detect()
        target = pick_target(instances, self.current_version)
        if target is None:
            self.last_error = "未检测到运行中的 Photoshop 进程（请先启动 Photoshop）"
            return False

        self._pid = target.pid
        return self._connect_bridge(target)

    def _connect_bridge(self, target: PhotoshopInstance) -> bool:
        """Deploy the shared user-level CEP bridge and target *target*.

        One user-level extension serves every Photoshop (no admin rights
        needed, no per-install copies); commands are addressed to
        ``target.pid`` so multiple instances coexist. Legacy per-install
        copies (v1..v5) are removed so no stale panel keeps running in
        another instance.
        """
        # Remove legacy per-install bridge copies from every running PS.
        try:
            removed = PhotoshopScriptBridge.cleanup_install_dirs()
            if removed:
                log(f"Removed legacy per-install ColorinkBridge from: {removed}")
        except Exception:
            pass
        self._bridge = PhotoshopScriptBridge()
        if not self._bridge.deploy():
            self.last_error = (
                "同步桥部署失败（目录不可写？请以管理员身份运行）"
            )
            return False
        self.backend = SCRIPT_BRIDGE_KIND
        if self._bridge.is_alive(self._pid):
            self.last_error = ""
            log(f"Script bridge alive for PID={self._pid}")
            return True
        # Deployed but the panel is not running yet — it loads when
        # Photoshop restarts. Writes are queued into cmd.txt meanwhile.
        self.last_error = i18n.tr("等待同步扩展响应")
        log("Script bridge deployed, awaiting Photoshop restart")
        return True

    def remove_bridge(self) -> bool:
        """Delete the deployed bridge extension.

        The running Photoshop keeps the already-loaded panel until it is
        restarted, so callers should tell the user to restart Photoshop
        after a successful removal.
        """
        if self._bridge is not None:
            return self._bridge.remove()
        return False

    # -- process liveness --------------------------------------------------------

    K32 = ctypes.windll.kernel32
    # 64 位安全：HANDLE 是指针宽度，必须显式声明 restype/argtypes，
    # 否则默认按 32 位 c_int 截断。
    K32.OpenProcess.restype = ctypes.c_void_p
    K32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    K32.WaitForSingleObject.restype = ctypes.c_uint32
    K32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    K32.CloseHandle.argtypes = (ctypes.c_void_p,)

    def _is_process_alive(self, *, allow_enum: bool = True) -> bool:
        """Check whether the cached Photoshop process is still running.

        Uses WaitForSingleObject (0ms timeout) on the process handle —
        returns instantly, unlike psutil which creates Python objects.
        When OpenProcess is denied (elevated Photoshop vs non-elevated
        Colorink) fall back to process enumeration ONLY on background sync
        calls (*allow_enum=True*); UI-thread ``status_lite()`` reads the
        cached liveness result instead of enumerating all processes.
        """
        if self._pid is None:
            return False
        if not self._proc_handle:
            # SYNCHRONIZE access — just enough to wait on the handle
            self._proc_handle = self.K32.OpenProcess(0x00100000, False, self._pid)
            if not self._proc_handle:
                if not allow_enum:
                    cached = getattr(self, "_cached_pid_alive", None)
                    if cached is not None and cached[0] == self._pid:
                        return bool(cached[1])
                    return False
                try:
                    alive = any(
                        p.info["pid"] == self._pid
                        for p in psutil.process_iter(["pid"])
                    )
                except Exception:
                    alive = False
                self._cached_pid_alive = (self._pid, alive)
                return alive
        # WAIT_OBJECT_0 (0) = process exited; anything else = still alive
        alive = self.K32.WaitForSingleObject(self._proc_handle, 0) != 0
        self._cached_pid_alive = (self._pid, alive)
        return alive

    def _ensure_bridge(self) -> bool:
        if self.backend == SCRIPT_BRIDGE_KIND and self._bridge is not None:
            return True
        return self.connect() and self._bridge is not None

    # -- slot readers & swap coordinator ----------------------------------------

    @property
    def active_slot(self) -> int:
        return self.coordinator.active_slot

    def reset_slot_mapping(self, active_slot: int = 0) -> None:
        """Reset the virtual FG/BG slot mapping and any in-flight echo guard."""
        self.coordinator.reset(0 if int(active_slot) == 0 else 1)
        self._brush_clear = False
        self._inflight = None
        self.last_write_was_noop = False

    def read_palette(self) -> PhysicalPaletteSnapshot | None:
        """Read Photoshop's physical foreground/background pair atomically."""
        if not self._ensure_bridge() or self._bridge is None:
            return None
        state = self._bridge.read_state(self._pid)
        if state is None:
            return None
        fg = state.get("fg")
        bg = state.get("bg")
        if fg is None or bg is None:
            return None
        return PhysicalPaletteSnapshot(
            main_rgb=(int(fg["r"]), int(fg["g"]), int(fg["b"])),
            sub_rgb=(int(bg["r"]), int(bg["g"]), int(bg["b"])),
            main_transparent=bool(state.get("clear")),
            sub_transparent=False,
        )

    def poll_slots(self) -> SwapPollResult | None:
        """Poll Photoshop and fold physical FG/BG into Colorink's virtual slots.

        Suppresses stale pre-write CEP read-backs while an async command is in
        flight so switching slots in Colorink can never be mistaken for an
        external X-swap in Photoshop.
        """
        snapshot = self.read_palette()
        if snapshot is None:
            return None

        inflight = self._inflight
        if inflight is not None:
            age = time.monotonic() - inflight["ts"]
            if age >= ASYNC_ECHO_WINDOW_S:
                self._inflight = None
            else:
                target_main = inflight["target_main"]
                target_sub = inflight["target_sub"]
                pre_main = inflight["pre_main"]
                pre_sub = inflight["pre_sub"]
                main_landed = target_main is None or rgb_close(snapshot.main_rgb, target_main)
                sub_landed = target_sub is None or rgb_close(snapshot.sub_rgb, target_sub)
                if snapshot.main_transparent != inflight["clear"]:
                    # Switching modes alone leaves both RGB triples unchanged.
                    return None
                if main_landed and sub_landed:
                    # CEP applied our write — close the echo guard immediately.
                    self._inflight = None
                else:
                    # Stale pre-write read-back (or pre-switch PS colors when
                    # seeded without prior observation): ignore until applied.
                    main_is_pre = pre_main is None or rgb_close(snapshot.main_rgb, pre_main)
                    sub_is_pre = pre_sub is None or rgb_close(snapshot.sub_rgb, pre_sub)
                    if main_is_pre and sub_is_pre:
                        return None
                    # Genuinely new external change (e.g. user eyedropped or
                    # pressed X right after our write): let it through now.
                    self._inflight = None

        # X still swaps the physical colours while the brush is in Clear.
        result = self.coordinator.ingest_poll(
            PhysicalPaletteSnapshot(snapshot.main_rgb, snapshot.sub_rgb),
            supports_transparent=False,
        )
        self._brush_clear = snapshot.main_transparent
        result.colors[0]["transparent"] = self._brush_clear
        return result

    def get_color(self) -> dict[str, int] | None:
        """Read the current Photoshop foreground colour (slot 0)."""
        if not self._ensure_bridge() or self._bridge is None:
            return None
        state = self._bridge.read_state(self._pid)
        if state is not None:
            fg = state["fg"]
            return {"r": fg["r"], "g": fg["g"], "b": fg["b"], "index": 0}
        return None

    def get_bg_color(self) -> dict[str, int] | None:
        """Read the current Photoshop background colour (slot 1)."""
        if not self._ensure_bridge() or self._bridge is None:
            return None
        state = self._bridge.read_state(self._pid)
        if state is not None:
            bg = state["bg"]
            return {"r": bg["r"], "g": bg["g"], "b": bg["b"], "index": 1}
        return None

    # -- slot writers ---------------------------------------------------------------

    def _apply_write_plan(self, plan: SwapWritePlan) -> bool:
        self.last_write_was_noop = False
        if plan.is_noop:
            self.last_write_was_noop = True
            return True
        if not self._ensure_bridge() or self._bridge is None:
            return False

        now = time.monotonic()
        # Preserve the original pre-write physical snapshot if a previous write
        # is still settling so rapid drags keep suppressing stale CEP echoes.
        pending = self._inflight
        if pending and now - pending["ts"] < ASYNC_ECHO_WINDOW_S:
            pre_main = pending["pre_main"]
            pre_sub = pending["pre_sub"]
        else:
            pending = None
            pre_main = self.coordinator._raw_main
            pre_sub = self.coordinator._raw_sub

        token = str(time.time_ns())
        ok = False
        target_main = plan.main_rgb if plan.write_main else self.coordinator._raw_main
        target_sub = plan.sub_rgb if plan.write_sub else self.coordinator._raw_sub

        restore_only = (
            self._brush_clear and not plan.swap_picker and not plan.write_sub
            and plan.main_rgb == self.coordinator._raw_main
        )
        write_main = plan.write_main and not restore_only
        write_sub = plan.write_sub
        sub_only = (
            not plan.write_main
            and plan.write_sub
            and plan.sub_rgb is not None
            and not plan.swap_picker
            and plan.main_transparent == self._brush_clear
        )
        if sub_only:
            ok = self._bridge.send_color(
                token, self._pid, 1,
                plan.sub_rgb[0], plan.sub_rgb[1], plan.sub_rgb[2],
            )
        elif plan.main_transparent or restore_only:
            # A fast colour pick followed by Clear can overtake the previous
            # command in cmd.txt. Carry its RGB values forward in that case.
            if pending:
                write_main |= pending["write_main"]
                write_sub |= pending["write_sub"]
            ok = self._bridge.send_brush_mode(
                token, self._pid, plan.main_transparent,
                target_main if write_main else None, target_sub if write_sub else None,
            )
        elif plan.write_main and plan.write_sub and plan.main_rgb is not None and plan.sub_rgb is not None:
            ok = self._bridge.send_both_colors(
                token, self._pid,
                plan.main_rgb[0], plan.main_rgb[1], plan.main_rgb[2],
                plan.sub_rgb[0], plan.sub_rgb[1], plan.sub_rgb[2],
            )
        elif plan.write_main and plan.main_rgb is not None:
            if plan.swap_picker and not plan.write_sub:
                # Switching slots before the previous slot's colour was known:
                # swap + set foreground atomically in one cmd.txt command so
                # the swap cannot be overwritten before the 25 ms panel poll.
                ok = self._bridge.send_swap_and_color(
                    token, self._pid,
                    plan.main_rgb[0], plan.main_rgb[1], plan.main_rgb[2],
                )
            else:
                ok = self._bridge.send_color(
                    token, self._pid, 0,
                    plan.main_rgb[0], plan.main_rgb[1], plan.main_rgb[2],
                )
        elif plan.write_sub and plan.sub_rgb is not None:
            ok = self._bridge.send_color(
                token, self._pid, 1,
                plan.sub_rgb[0], plan.sub_rgb[1], plan.sub_rgb[2],
            )

        if ok:
            self.coordinator.commit_write(plan)
            self._brush_clear = plan.main_transparent
            self._inflight = {
                "pre_main": pre_main,
                "pre_sub": pre_sub,
                "target_main": target_main,
                "target_sub": target_sub,
                "clear": plan.main_transparent,
                "write_main": write_main,
                "write_sub": write_sub,
                "ts": time.monotonic(),
            }
        return ok

    def set_slot_color(
        self,
        r: int,
        g: int,
        b: int,
        *,
        color_index: int = 0,
        slot_change: bool = False,
        transparent: bool = False,
        activate: bool = True,
    ) -> bool:
        """Write Colorink virtual slot 0 (FG) or 1 (BG).

        When *activate* is ``True`` (default), the slot becomes Photoshop's
        active painting foreground (parking the other slot in background).
        When *activate* is ``False`` for the non-active slot, only PS's
        background slot is updated and the active painting colour stays put.
        """
        plan = self.coordinator.plan_write(
            0 if int(color_index) == 0 else 1,
            (clamp8(r), clamp8(g), clamp8(b)),
            transparent=transparent,
            slot_change=bool(slot_change) and transparent == self._brush_clear,
            activate=bool(activate),
        )
        return self._apply_write_plan(plan)

    def set_inactive_slot_color(
        self, r: int, g: int, b: int, *, color_index: int = 1
    ) -> bool:
        """Update the non-active virtual slot in PS background without changing active painting color."""
        return self.set_slot_color(
            r, g, b,
            color_index=color_index,
            slot_change=False,
            transparent=False,
            activate=False,
        )

    def sync_active_slot(self, color_index: int) -> bool:
        """Ensure virtual slot *color_index* is active in Photoshop's foreground."""
        idx = 0 if int(color_index) == 0 else 1
        if idx == self.coordinator.active_slot:
            self.last_write_was_noop = True
            return True
        target_rgb = self.coordinator._slot_rgb.get(idx)
        if target_rgb is not None:
            return self.set_slot_color(
                target_rgb[0], target_rgb[1], target_rgb[2],
                color_index=idx, slot_change=True,
            )
        if not self._ensure_bridge() or self._bridge is None:
            return False
        ok = self._bridge.send_swap(str(time.time_ns()), self._pid)
        if ok:
            self.coordinator.reset(idx)
            self._inflight = None
        return ok

    def swap_slots(self) -> bool:
        """Swap Photoshop's foreground/background (like pressing X)."""
        if not self._ensure_bridge() or self._bridge is None:
            return False
        return self._bridge.send_swap(str(time.time_ns()), self._pid)

    def set_color(self, r: int, g: int, b: int, color_index: int = 0) -> bool:
        """Write a colour to the foreground (0) or background (1) slot."""
        r, g, b = clamp8(r), clamp8(g), clamp8(b)
        if not self._ensure_bridge() or self._bridge is None:
            return False
        return self._bridge.send_color(
            str(time.time_ns()), self._pid, color_index, r, g, b)

    def set_both_colors(
        self,
        fg_r: int, fg_g: int, fg_b: int,
        bg_r: int, bg_g: int, bg_b: int,
        *,
        active_slot: int | None = None,
        transparent: bool = False,
    ) -> bool:
        """Atomically write both virtual slots, placing whichever slot is
        active into Photoshop's painting foreground."""
        fg = (clamp8(fg_r), clamp8(fg_g), clamp8(fg_b))
        bg = (clamp8(bg_r), clamp8(bg_g), clamp8(bg_b))
        target_slot = (
            self.coordinator.active_slot
            if active_slot is None
            else (0 if int(active_slot) == 0 else 1)
        )
        plan = self.coordinator.seed_palette(
            fg, bg, active_slot=target_slot,
            slot0_transparent=transparent, slot1_transparent=transparent,
        )
        return self._apply_write_plan(plan)

    # -- status / meta -----------------------------------------------------------

    def _has_target(self, *, allow_enum: bool = True) -> bool:
        if not (self.backend == SCRIPT_BRIDGE_KIND and self._bridge is not None
                and self._bridge.is_deployed()):
            return False
        try:
            return bool(self._is_process_alive(allow_enum=allow_enum))
        except TypeError:
            return bool(self._is_process_alive())

    def status(self) -> dict[str, object]:
        # A missing heartbeat is not a reason to redeploy the panel or reset
        # the colour slots. Keep polling the same target while it starts up.
        snapshot = self._status_snapshot(allow_enum=True)
        if snapshot["pid"] is None:
            self.connect()
            snapshot = self._status_snapshot(allow_enum=True)
        self.last_error = str(snapshot["lastError"])
        return snapshot

    @property
    def pid(self) -> int | None:
        """Return the active Photoshop process ID, or None."""
        return self._pid

    def outdated_panel_pid(self) -> int | None:
        """Check the live panel on a user click, without starting a connection."""
        pid, bridge = self._pid, self._bridge
        if pid is None or bridge is None or not self._has_target() or not bridge.is_alive(pid):
            return None
        version = bridge.panel_version(pid, max_age=0)
        return pid if version is not None and version < PANEL_VERSION else None

    def touch_client_alive(self) -> None:
        """Signal to the CEP bridge that Colorink is alive."""
        if self._bridge is not None:
            self._bridge.touch_client_alive()

    def set_drawing(self, is_drawing: bool) -> None:
        """Flag whether the user is actively painting in Photoshop."""
        if self._bridge is not None:
            self._bridge.set_drawing(is_drawing)

    def note_color_applied(self, window_ms: int = 1500) -> None:
        """Mark a short 'assumed drawing' window after handing PS a colour."""
        if self._bridge is not None:
            self._bridge.note_color_applied(window_ms)

    def assume_drawing_active(self) -> bool:
        """True while the post-write 'assumed drawing' window is open."""
        if self._bridge is not None:
            return self._bridge.assume_drawing_active()
        return False

    def cleanup_runtime_flags(self) -> None:
        """Clean up transient runtime flag files."""
        if self._bridge is not None:
            self._bridge.cleanup_runtime_flags()

    def set_version(self, version: str) -> bool:
        """Select the sync target: ``"auto"`` or an instance label from
        :func:`core.photoshop_instances.detect_instances`."""
        version = str(version or "auto").strip()
        if version == self.current_version:
            return False
        self.current_version = version
        self._reset()
        log(f"Target changed to {version}")
        return True

    def recheck(self) -> bool:
        """Force instance re-detection and reconnect.

        Used after the user restarted Photoshop or changed installs, when
        the 2 s detection cache would otherwise hide the new state.
        """
        self._detect(force=True)
        return self.connect()

    def _status_snapshot(self, *, allow_enum: bool) -> dict[str, object]:
        bridge = self._bridge
        pid = self._pid if self._has_target(allow_enum=allow_enum) else None
        alive = pid is not None and bridge is not None and bridge.is_alive(pid)
        error = self.last_error
        if pid is not None:
            error = "" if alive else i18n.tr("等待同步扩展响应")
        return {
            "connected": alive,
            "pid": pid,
            "version": self.current_version,
            "processName": self.process_name,
            "backend": self.backend,
            "bridgeAlive": alive,
            "panelStale": alive and bridge.panel_version(pid) != PANEL_VERSION,
            "lastError": error,
        }

    def status_lite(self) -> dict[str, object]:
        """Snapshot of the current connection state WITHOUT connecting or process_iter."""
        return self._status_snapshot(allow_enum=False)

    def dump(self) -> dict[str, object]:
        color = self.get_color()
        if color is None:
            return {"error": "not connected"}
        return {
            "pid": self._pid,
            "version": self.current_version,
            "processName": self.process_name,
            "backend": self.backend,
            "color": color,
            "lastError": self.last_error,
        }

    # -- internal helpers --------------------------------------------------------

    def _reset(self) -> None:
        if self._proc_handle:
            self.K32.CloseHandle(self._proc_handle)
            self._proc_handle = 0
        self._pid = None
        self._cached_pid_alive = None
        self._bridge = None
        self.backend = ""
        self.coordinator.reset(0)
        self._brush_clear = False
        self._inflight = None
        self.last_write_was_noop = False
