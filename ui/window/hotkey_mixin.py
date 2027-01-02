"""Global-hotkey binding and dispatch for the main window."""

from ui.lazy_views import mounted
import os
import sys
import time
from itertools import count
from typing import cast

from ui.window.exit_state import editable
from PyQt6.QtCore import QTimer, pyqtSlot
from PyQt6.QtWidgets import QApplication

from core import config, global_hotkeys, win_hotkey_hooks
from ui.hotkey_button import capture_active, is_mouse_hotkey
from ui.panels import flip
from ui.window.lab_pages import offers_picker_tabs
from core.logging_utils import get_logger
from ui.window.popup_mixin import MAIN_POPUP_TARGET

_logger = get_logger("hotkeys_ui")

# Zone gate for pickKey: the picker hook DLL really swallows clicks, so
# arming it over shell UI must be blocked even for keyboard-bound hotkeys.
try:
    from core import input_zones
except Exception:
    input_zones = None


FLOAT_TAB_HOTKEY_PREFIX = "__float_tab__:"
FLOAT_POPUP_HOTKEY_PREFIX = "__float_popup__:"
FLIP_HOTKEY_PREFIX = "__workspace_flip__:"
_flip_slots = count()


class HotkeyMixin:
    # Minimum monotonic-vs-unbiased delta (seconds) that proves the OS was
    # suspended or hibernated since the last watchdog tick.
    _SLEEP_GAP_THRESHOLD_SEC = 2.0
    # Delay for the post-resume settled rehook (catches wake-storm evictions).
    _RESUME_SETTLE_DELAY_MS = 1500
    # Watchdog polling interval (2 timestamp reads + 2 bool checks; ~0 CPU).
    _HOOK_WATCHDOG_INTERVAL_MS = 5000

    def init_hotkeys(self):
        # Register global hotkeys from config
        signals = global_hotkeys.get_hotkey_signals()
        signals.triggered.connect(self.on_hotkey_triggered)
        on_mouse = getattr(self, "_on_global_mouse_clicked", None)
        if callable(on_mouse) and hasattr(signals, "mouseClicked"):
            signals.mouseClicked.connect(on_mouse)
        on_stroke = getattr(self, "_on_stroke_pointer_event", None)
        if callable(on_stroke) and hasattr(signals, "strokePointerEvent"):
            signals.strokePointerEvent.connect(on_stroke)
        self.update_hotkey_bindings()
        sync_hist = getattr(self, "_sync_history_commit_mode", None)
        if callable(sync_hist):
            sync_hist()
        self._init_hotkey_recovery()
        self._hotkeys_ready = True

    def _init_hotkey_recovery(self) -> None:
        """Set up OS power/session resume notifications and sleep-gap watchdog."""
        self._os_resume_handles = None
        self._hotkey_resume_reason = ""
        self._last_watchdog_mono = time.monotonic()
        self._last_watchdog_unbiased = win_hotkey_hooks.query_unbiased_interrupt_seconds()

        settle_timer = getattr(self, "_hotkey_resume_settle_timer", None)
        if settle_timer is None:
            settle_timer = QTimer(self)
            settle_timer.setSingleShot(True)
            settle_timer.timeout.connect(self._on_resume_settle_timeout)
            self._hotkey_resume_settle_timer = settle_timer

        if sys.platform == "win32" and not os.environ.get("PYTEST_CURRENT_TEST"):
            self._ensure_os_resume_notifications()
            watchdog = getattr(self, "_hotkey_watchdog_timer", None)
            if watchdog is None:
                watchdog = QTimer(self)
                watchdog.setInterval(self._HOOK_WATCHDOG_INTERVAL_MS)
                watchdog.timeout.connect(self._check_hotkey_health)
                self._hotkey_watchdog_timer = watchdog
            if not watchdog.isActive():
                watchdog.start()

    def _ensure_os_resume_notifications(self) -> None:
        """Bind WTS session + Modern Standby power notifications to the live HWND."""
        if sys.platform != "win32":
            return
        win_id_fn = getattr(self, "winId", None)
        if not callable(win_id_fn):
            return
        try:
            hwnd = int(win_id_fn())
        except Exception:
            return
        if not hwnd:
            return
        prev = getattr(self, "_os_resume_handles", None)
        if isinstance(prev, dict) and prev.get("hwnd") == hwnd:
            return
        if prev is not None:
            win_hotkey_hooks.unregister_window_resume_notifications(prev)
        self._os_resume_handles = win_hotkey_hooks.register_window_resume_notifications(hwnd)

    def _teardown_hotkey_recovery(self) -> None:
        """Stop recovery timers and release OS notification registrations."""
        for attr in ("_hotkey_resume_settle_timer", "_hotkey_watchdog_timer"):
            timer = getattr(self, attr, None)
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass
        prev = getattr(self, "_os_resume_handles", None)
        if prev is not None:
            self._os_resume_handles = None
            win_hotkey_hooks.unregister_window_resume_notifications(prev)

    def _tracked_display_windows(self) -> dict[str, object]:
        """Collect live top-level windows managed by DisplayPlacementGuard."""
        from ui.window.display_guard import MAIN_WINDOW_KEY, floating_window_key

        windows: dict[str, object] = {MAIN_WINDOW_KEY: self}
        floating_fn = getattr(self, "floating_windows", None)
        if callable(floating_fn):
            seen: set[int] = set()
            for pid, win in (floating_fn() or {}).items():
                if win is None or id(win) in seen:
                    continue
                seen.add(id(win))
                pids = getattr(win, "panel_ids", None) or (getattr(win, "panel_id", pid),)
                key = floating_window_key(pids[0] if pids else pid)
                windows[key] = win
        return windows

    def _is_display_restore_busy(self) -> bool:
        from PyQt6.QtWidgets import QApplication
        from ui.panels.drag import is_panel_drag_active

        if (getattr(self, "_in_native_move", False)
                or getattr(self, "resizing", False)
                or getattr(self, "_workspace_active", False)
                or is_panel_drag_active()):
            return True
        try:
            if bool(QApplication.mouseButtons()):
                return True
        except Exception:
            pass
        return False

    def _schedule_display_restore(self, delay_ms: int = 350) -> None:
        timer = getattr(self, "_display_restore_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._restore_displaced_windows)
            self._display_restore_timer = timer
        timer.start(max(0, int(delay_ms)))

    @editable
    def _restore_displaced_windows(self) -> list[str]:
        guard = getattr(self, "_display_guard", None)
        if guard is None:
            return []
        if self._is_display_restore_busy():
            if guard.has_displaced():
                self._schedule_display_restore(delay_ms=400)
            return []
        return guard.restore_displaced_windows(
            self._tracked_display_windows(),
            popup_state=getattr(self, "_active_popup", None),
            is_busy_fn=self._is_display_restore_busy,
        )

    def _on_display_topology_changed(self, reason: str = "") -> None:
        """React to monitor hotplug / sleep / resolution / WM_DISPLAYCHANGE."""
        from core.system_state import current
        service = current()
        if service is not None:
            service.invalidate_displays()
        self._reset_transient_interactions(
            reason=reason or "display_change",
            dismiss_popups=True,
            stop_picker=False,
            cancel_hotkey_capture=False,
        )
        guard = getattr(self, "_display_guard", None)
        if guard is not None:
            home_pos_fn = getattr(self, "_popup_home_pos_for", None)
            guard.on_topology_changed(
                self._tracked_display_windows(),
                home_pos_fn=home_pos_fn if callable(home_pos_fn) else None,
            )
            self._schedule_display_restore(delay_ms=350)

    def _reset_transient_interactions(
        self,
        *,
        reason: str = "",
        dismiss_popups: bool = False,
        stop_picker: bool = False,
        cancel_hotkey_capture: bool = False,
    ) -> None:
        """Unified barrier clearing transient drag/resize/capture/shield states."""
        _ = reason
        if getattr(self, "_in_native_move", False):
            self._in_native_move = False
        if getattr(self, "resizing", False):
            self.resizing = False
            self.resize_dir = None
            self.resize_start_pos = None
            self.resize_start_geometry = None
            unset = getattr(self, "unsetCursor", None)
            if callable(unset):
                try:
                    unset()
                except Exception:
                    pass
        title_bar = getattr(self, "title_bar", None)
        if title_bar is not None and getattr(title_bar, "drag_position", None) is not None:
            title_bar.drag_position = None

        floating_fn = getattr(self, "floating_windows", None)
        if callable(floating_fn):
            for win in set((floating_fn() or {}).values()):
                cancel_fn = getattr(win, "cancel_transient_interaction", None)
                if callable(cancel_fn):
                    try:
                        cancel_fn()
                    except Exception:
                        pass

        if dismiss_popups:
            dismiss = getattr(self, "dismiss_active_popup", None)
            if callable(dismiss):
                try:
                    dismiss(restore_pos=True, force_dispose_shield=True)
                except TypeError:
                    dismiss(restore_pos=True)
                except Exception:
                    pass
            else:
                dispose = getattr(self, "_dispose_lingering_popup_shields", None)
                if callable(dispose):
                    try:
                        dispose()
                    except Exception:
                        pass

        if stop_picker:
            picker = mounted(self, 'picker_overlay')
            if picker is not None and getattr(picker, "is_active", False):
                stop_fn = getattr(picker, "stop", None)
                if callable(stop_fn):
                    try:
                        stop_fn()
                    except Exception:
                        pass

        if cancel_hotkey_capture:
            try:
                from ui import hotkey_button
                cancel_cap = getattr(hotkey_button, "cancel_active_capture", None)
                if callable(cancel_cap):
                    cancel_cap()
            except Exception:
                pass

    def _on_system_suspend_or_lock(self) -> None:
        """Snapshot window anchors and clear transient states before sleep/lock."""
        guard = getattr(self, "_display_guard", None)
        if guard is not None:
            home_pos_fn = getattr(self, "_popup_home_pos_for", None)
            guard.on_suspend(
                self._tracked_display_windows(),
                home_pos_fn=home_pos_fn if callable(home_pos_fn) else None,
            )
        self._reset_transient_interactions(
            reason="suspend",
            dismiss_popups=True,
            stop_picker=True,
            cancel_hotkey_capture=True,
        )
        try:
            from ui.picker_renderer import renderer
            suspend_fn = getattr(renderer, "suspend", None)
            if callable(suspend_fn):
                suspend_fn()
        except Exception:
            pass
        global_hotkeys.reset_input_state()

    def _on_system_resume_or_unlock(self, reason: str = "resume") -> None:
        """Recover global keyboard/mouse hooks and restore displaced windows."""
        from core.system_state import current
        if (service := current()) is not None:
            service.invalidate_displays()
        self._hotkey_resume_reason = reason
        self._last_watchdog_mono = time.monotonic()
        self._last_watchdog_unbiased = win_hotkey_hooks.query_unbiased_interrupt_seconds()
        self._reset_transient_interactions(
            reason=f"resume:{reason}",
            dismiss_popups=False,
            stop_picker=False,
            cancel_hotkey_capture=False,
        )
        guard = getattr(self, "_display_guard", None)
        if guard is not None:
            home_pos_fn = getattr(self, "_popup_home_pos_for", None)
            guard.on_resume(
                self._tracked_display_windows(),
                home_pos_fn=home_pos_fn if callable(home_pos_fn) else None,
            )
            self._schedule_display_restore(delay_ms=350)
        from ui.panels import transitions as _transitions
        _transitions.system_animations_enabled(refresh=True)
        global_hotkeys.recover_hooks(reason=reason)
        settle_timer = getattr(self, "_hotkey_resume_settle_timer", None)
        if settle_timer is not None:
            settle_timer.start(self._RESUME_SETTLE_DELAY_MS)

    def _on_resume_settle_timeout(self) -> None:
        reason = getattr(self, "_hotkey_resume_reason", "") or "resume"
        global_hotkeys.recover_hooks(reason=f"{reason}:settled")
        self._restore_displaced_windows()
        from ui.picker_renderer import renderer
        renderer.resume()

    def _check_hotkey_health(self) -> None:
        """Detect missed sleep/hibernation gaps or dead hook threads."""
        mono_now = time.monotonic()
        unbiased_now = win_hotkey_hooks.query_unbiased_interrupt_seconds()
        prev_mono = getattr(self, "_last_watchdog_mono", mono_now)
        prev_unbiased = getattr(self, "_last_watchdog_unbiased", unbiased_now)

        self._last_watchdog_mono = mono_now
        self._last_watchdog_unbiased = unbiased_now

        if prev_unbiased is not None and unbiased_now is not None:
            sleep_gap = (mono_now - prev_mono) - (unbiased_now - prev_unbiased)
            if sleep_gap >= self._SLEEP_GAP_THRESHOLD_SEC:
                self._on_system_resume_or_unlock(f"sleep_gap:{sleep_gap:.1f}s")
                return

        if not global_hotkeys.are_hooks_alive():
            global_hotkeys.recover_hooks(reason="watchdog_dead_hook")

    @staticmethod
    def _bind_global_slot(hotkey_type: str, value: str) -> None:
        if is_mouse_hotkey(value):
            global_hotkeys.bind_mouse_hotkey(hotkey_type, value)
        else:
            global_hotkeys.bind_hotkey(hotkey_type, value)

    def update_hotkey_bindings(self):
        # Never recycle a slot: a signal queued before a preset switch or a
        # shortcut capture must not be dispatched against its replacement.
        self._flip_hotkey_targets = {}
        global_hotkeys.unbind_all()
        # Push the zone-filter switch into global_hotkeys before rebinding so
        # the mouse-button gate reflects the latest config immediately.
        global_hotkeys.set_zone_filter_enabled(
            self.cfg.get("mouseHotkeyZoneFilter", True))
        # Global hotkeys may be bound to a keyboard key or a mouse button —
        # route each value to the matching system hook (mouse hotkeys are
        # not suppressed, so the app under the cursor still gets the click).
        for hotkey_type in ("pickKey", "hideWindowKey", "toggleTitleBarKey",
                            "followMouseKey", "popupMainWindowKey",
                            "grayscaleFilterKey",
                            "regionGrayscaleKey", "inspectionQuickPickerKey",
                            "colorUndoKey", "colorRedoKey",
                            "toggleLabGlobalKey",
                            "toggleWheelTabGlobalKey", "toggleSliderTabGlobalKey"):
            value = cast(str, self.cfg.get(hotkey_type) or "")
            HotkeyMixin._bind_global_slot(hotkey_type, value)
        # Local hover shortcuts are registered as system-wide hooks too so they
        # keep working while focus is in the drawing app (无焦点选色模式).
        # Mouse buttons need no OS hook — the event filter sees them by cursor
        # position — so only keyboard values are bound here.
        for local_key in ("toggleLabKey", "toggleLabLocalKey"):
            key_val = cast(str, self.cfg.get(local_key) or "")
            if not is_mouse_hotkey(key_val):
                global_hotkeys.bind_hotkey(local_key, key_val)
        # Per-floating-window dedicated global hotkeys (only for open floats).
        unique_fn = getattr(self, "_unique_floating_windows", None)
        classify_fn = getattr(self, "_classify_floating_window", None)
        has_content_fn = getattr(self, "_floating_window_has_visible_content", None)
        windows = unique_fn() if callable(unique_fn) else []
        if windows:
            for win_obj in windows:
                if callable(has_content_fn) and not has_content_fn(win_obj):
                    continue
                win_id = getattr(win_obj, "panel_id", "")
                if not win_id:
                    continue
                if callable(classify_fn):
                    pages, planes, slider_pids = classify_fn(win_obj)
                    allow_tab = bool(slider_pids) or offers_picker_tabs(pages, planes, slider_pids)
                else:
                    allow_tab = True
                prefs = config.get_floating_window_hotkeys(self.cfg, win_id)
                if allow_tab and prefs["tab_key"]:
                    HotkeyMixin._bind_global_slot(
                        f"{FLOAT_TAB_HOTKEY_PREFIX}{win_id}", prefs["tab_key"])
                if prefs["popup_key"]:
                    HotkeyMixin._bind_global_slot(
                        f"{FLOAT_POPUP_HOTKEY_PREFIX}{win_id}", prefs["popup_key"])
        # Keep existing global shortcuts' priority in the hook duplicate check.
        # _window_faces hydrates saved float options even before the first paint.
        faces = getattr(self, '_window_faces', None)
        if callable(faces):
            for window in (None, *windows):
                for group in faces(window):
                    if target := flip.hotkey_target(group):
                        slot = f'{FLIP_HOTKEY_PREFIX}{next(_flip_slots)}'
                        self._flip_hotkey_targets[slot] = window, target
                        HotkeyMixin._bind_global_slot(slot, target[0])
        # Hard-wired, unbindable escape hatch: with showTitleBar=false, the
        # right button occupied and the tray unreachable, every visible entry
        # into settings can be unbound — keep one combo that always opens
        # settings. force=True skips the duplicate check (it owns no
        # user-visible slot; on collision both callbacks fire).
        global_hotkeys.bind_hotkey("__openSettings", "ctrl+alt+shift+,", force=True)

    @pyqtSlot(str)
    @editable
    def on_hotkey_triggered(self, hotkey_type):
        if getattr(self, "_onboarding_open", False):
            return
        picker = mounted(self, 'picker_overlay')
        if picker is not None and getattr(picker, "is_active", False):
            # While the global color picker is active, suppress all other
            # hotkeys (keyboard and mouse) so accidental presses cannot
            # trigger unrelated actions or exit — only Esc / Right-click exit.
            return
        if hotkey_type.startswith(FLIP_HOTKEY_PREFIX):
            target = getattr(self, '_flip_hotkey_targets', {}).get(hotkey_type)
            if not target or capture_active() or self._workspace_restoring or self._float_mutating:
                return
            window, identity = target
            if window is not None and window not in self._unique_floating_windows():
                return
            if self.editor_for(window) is not None:
                return
            for index, group in enumerate(self._window_faces(window)):
                if flip.hotkey_target(group) == identity:
                    self.workspace_flip_at(window, index)
                    break
            return
        if hotkey_type == "__openSettings":
            # Unbindable fallback combo (Ctrl+Alt+Shift+,) — always opens
            # settings, even when the main window is hidden to tray. Uses the
            # idempotent show (not the toggle) so mashing the combo in a
            # panic can never close the settings window again.
            self._show_settings_window()
            return
        if hotkey_type in ("hideWindowKey", "followMouseKey"):
            if capture_active():
                return
            if hotkey_type == "hideWindowKey":
                self.toggle_visibility()
                return

            # Summon/move to the cursor in one press even when follow-mouse
            # is already active or the window was hidden — toggling off on
            # every odd press forced users (especially stylus users) to press
            # twice to pull the wheel to the pen tip.
            if not getattr(self, "follow_mouse_active", False):
                self.follow_mouse_active = True
                self.cfg["followMouseEnabled"] = True
                config.save_hotkey_config(self.cfg)
                _logger.debug("Follow Mouse enabled")

                sidebar = mounted(self, 'settings_sidebar')
                if sidebar is not None and hasattr(sidebar, "cb_follow_mouse"):
                    if isinstance(getattr(sidebar, "cfg", None), dict) and sidebar.cfg is not self.cfg:
                        sidebar.cfg = self.cfg
                    sidebar.cb_follow_mouse.blockSignals(True)
                    sidebar.cb_follow_mouse.setChecked(True)
                    sidebar.cb_follow_mouse.blockSignals(False)
                    refresh = getattr(sidebar, "_refresh_hotkey_conflict_ui", None)
                    if callable(refresh):
                        refresh()

            self.show_window_at_cursor()
        elif hotkey_type == "toggleTitleBarKey":
            self.toggle_title_bar()
        elif hotkey_type == "popupMainWindowKey":
            if capture_active():
                return
            toggle_popup = getattr(self, "toggle_popup_target", None)
            if callable(toggle_popup):
                toggle_popup(MAIN_POPUP_TARGET)
        elif hotkey_type in ("toggleLabKey", "toggleLabLocalKey"):
            # System-wide hook path: the Qt event filter already consumed the
            # key when a Colorink window has focus. Without focus — e.g. while
            # drawing in CSP with 无焦点选色模式 — this hook is the only path,
            # and the matching region gate still applies.
            if QApplication.activeWindow() is not None:
                return  # handled by the Qt key path
            if hotkey_type == "toggleLabKey":
                if self._is_tab_shortcut_zone():
                    _logger.debug("Tab switch shortcut (no-focus)")
                    self._run_tab_shortcut()
            elif self._is_lab_view_shortcut_zone():
                _logger.debug("Local LAB toggle shortcut (no-focus)")
                self._run_lab_view_shortcut()
        elif hotkey_type == "toggleLabGlobalKey":
            # Only the main picker handles this key. Floating groups have their own slots.
            if capture_active():
                return
            _logger.debug("Toggle main picker (global)")
            toggle = getattr(self, "toggle_lab_global", None)
            if callable(toggle):
                toggle()
            else:
                self.toggle_picker_mode()
        elif hotkey_type == "toggleWheelTabGlobalKey":
            _logger.debug("Wheel tab switch (global)")
            toggle = getattr(self, "toggle_wheel_tab_global", None)
            if callable(toggle):
                toggle()
        elif hotkey_type == "toggleSliderTabGlobalKey":
            _logger.debug("Slider tab switch (global)")
            toggle = getattr(self, "toggle_slider_tab_global", None)
            if callable(toggle):
                toggle()
        elif hotkey_type.startswith(FLOAT_TAB_HOTKEY_PREFIX):
            win_id = hotkey_type[len(FLOAT_TAB_HOTKEY_PREFIX):]
            fn = getattr(self, "toggle_floating_window_tabs", None)
            if callable(fn):
                fn(win_id)
        elif hotkey_type.startswith(FLOAT_POPUP_HOTKEY_PREFIX):
            if capture_active():
                return
            win_id = hotkey_type[len(FLOAT_POPUP_HOTKEY_PREFIX):]
            toggle_popup = getattr(self, "toggle_popup_target", None)
            if callable(toggle_popup):
                toggle_popup(win_id)
        elif hotkey_type == "pickKey":
            if getattr(self, "_theme_pick_hiding", False):
                return
            if self.picker_overlay.is_active:
                self.picker_overlay.stop()
            else:
                # 最后一次能在 DLL 装钩前拦截的机会：取色钩子会真吞点击
                # （picker_hook.c return 1），此处保护的是其它软件不被吞，
                # 因此对键盘路径同样生效（"键盘热键不过滤"的有意例外）。
                if (self.cfg.get("mouseHotkeyZoneFilter", True)
                        and input_zones is not None
                        and input_zones.is_available()
                        and input_zones.ignore_at_cursor()):
                    _logger.debug("pickKey ignored: cursor over taskbar/tray/shell UI")
                    return
                # Even minimum-alpha input surfaces can tint the picker snapshot.
                dispose_lingering = getattr(self, "_dispose_lingering_popup_shields", None)
                if callable(dispose_lingering):
                    dispose_lingering()
                active = getattr(self, "_active_popup", None)
                if active is not None and active.shield is not None:
                    active.shield.hide()
                self.picker_overlay.start()
                _logger.debug("Global Color Picker activated")
        elif hotkey_type == "grayscaleFilterKey":
            if getattr(self, "_theme_pick_hiding", False):
                return
            _logger.debug("Grayscale Filter toggled")
            toggle_fs = getattr(self, "toggle_fullscreen_grayscale", None)
            if callable(toggle_fs):
                toggle_fs()
        elif hotkey_type == "regionGrayscaleKey":
            if getattr(self, "_theme_pick_hiding", False):
                return
            _logger.debug("Region Grayscale Filter toggled")
            toggle_fn = getattr(self, "toggle_region_grayscale", None)
            if callable(toggle_fn):
                toggle_fn()
        elif hotkey_type == "inspectionQuickPickerKey":
            if getattr(self, "_theme_pick_hiding", False):
                return
            _logger.debug("Inspection quick picker toggled")
            toggle_picker = getattr(self, "toggle_inspection_quick_picker", None)
            if callable(toggle_picker):
                toggle_picker()
        elif hotkey_type == "colorUndoKey":
            undo_fn = getattr(self, "undo_color_edit", None)
            if callable(undo_fn):
                undo_fn()
        elif hotkey_type == "colorRedoKey":
            redo_fn = getattr(self, "redo_color_edit", None)
            if callable(redo_fn):
                redo_fn()

    @editable
    def _on_picker_activated(self):
        """Picker overlay is up — pause the sync thread so its GIL
        traffic and repaint signals cannot drop the picker's frames."""
        picker = mounted(self, 'picker_overlay')
        if picker is not None:
            rgb = getattr(self, "current_rgb", None)
            if rgb is not None and len(rgb) >= 3 and hasattr(picker, "set_reference_color"):
                picker.set_reference_color(rgb[0], rgb[1], rgb[2])
            if hasattr(picker, "set_target_slot"):
                picker.set_target_slot(getattr(self, "active_slot", "fg"))
        active = getattr(self, "_active_popup", None)
        if active is not None and active.shield is not None:
            active.shield.hide()
        on_local = getattr(self, "_on_local_color_edit_started", None)
        if callable(on_local):
            on_local()
        st = getattr(self, "sync_thread", None)
        if st is not None:
            st.paused = True

    @editable
    def _on_picker_deactivated(self):
        """Picker overlay is gone — resume the sync thread. The picked
        colour is written after stop() emits this, so nothing is lost."""
        self._picker_last_deactivated_mono = time.monotonic()
        active = getattr(self, "_active_popup", None)
        if active is not None and active.shield is not None:
            active.shield.refresh()
        st = getattr(self, "sync_thread", None)
        if st is not None:
            st.paused = False
        timer = getattr(self, "_save_zoom_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
            config.save_hotkey_config(self.cfg)

    def _apply_picked_color_to_inactive_slot(self, r, g, b, target_slot: str):
        """Apply an eyedropper pick directly to the non-active FG/BG slot."""
        from PyQt6.QtGui import QColor

        r_i, g_i, b_i = int(round(r)), int(round(g)), int(round(b))
        color = QColor(r_i, g_i, b_i)
        src_vals = {"r": float(r_i), "g": float(g_i), "b": float(b_i)}
        if target_slot == "fg":
            self._fg_transparent = False
            self._fg_source_space = "rgb"
            self._fg_source_values = src_vals
            if hasattr(self, "preview_box"):
                self.preview_box.fg_color = color
                self.preview_box.set_transparent("fg", False)
                self.preview_box.update()
        else:
            self._bg_transparent = False
            self._bg_source_space = "rgb"
            self._bg_source_values = src_vals
            if hasattr(self, "preview_box"):
                self.preview_box.bg_color = color
                self.preview_box.set_transparent("bg", False)
                self.preview_box.update()
        iter_previews = getattr(self, "_iter_floating_previews", None)
        if callable(iter_previews) and hasattr(self, "preview_box"):
            for box in iter_previews():
                try:
                    box.set_colors(QColor(self.preview_box.fg_color), QColor(self.preview_box.bg_color))
                    box.set_transparent("fg", getattr(self, "_fg_transparent", False))
                    box.set_transparent("bg", getattr(self, "_bg_transparent", False))
                except RuntimeError:
                    continue
        if hasattr(self, "sync_thread") and self.sync_thread.isRunning():
            color_index = 0 if target_slot == "fg" else 1
            self.sync_thread.write_color(
                r_i, g_i, b_i,
                source_space="rgb",
                source_values=src_vals,
                transparent=False,
                color_index=color_index,
                activate=False,
            )
            picker = mounted(self, 'picker_overlay')
            if picker is not None and picker.is_active:
                self.sync_thread.request_paused_write_flush()
            else:
                self.sync_thread.flush_pending_writes(timeout=0)

    @editable
    def _on_picker_color_picked(self, r, g, b):
        """Handle color picked from the global magnifier overlay."""
        picker = mounted(self, 'picker_overlay')
        is_continuous = bool(picker is not None and picker.is_active)
        target_slot = getattr(picker, "target_slot", None) if picker is not None else None
        if target_slot in ("fg", "bg") and target_slot != getattr(self, "active_slot", "fg"):
            self._apply_picked_color_to_inactive_slot(r, g, b, target_slot)
            if is_continuous:
                on_edit_started = getattr(self, "_on_local_color_edit_started", None)
                if callable(on_edit_started):
                    on_edit_started()
                self._record_color_history(rgb=(int(round(r)), int(round(g)), int(round(b))))
            return
        on_edit_started = getattr(self, "_on_local_color_edit_started", None)
        if callable(on_edit_started):
            on_edit_started()
        self.current_rgb = (r, g, b)
        self._source_space = "rgb"
        self._source_values = {"r": float(r), "g": float(g), "b": float(b)}
        on_settled = getattr(self, "_on_color_settled_for_history", None)
        if callable(on_settled):
            on_settled("picker_continuous" if is_continuous else "picker")
        else:
            self._record_color_history()
        color = self.color_state.set_from("rgb", (r, g, b))
        self._project_color(color, source="picker")
        undo_stack = getattr(self, "color_undo_stack", None)
        if undo_stack is not None:
            undo_stack.push(self.active_slot, (r, g, b))
        if hasattr(self, 'sync_thread') and self.sync_thread.isRunning():
            picker = mounted(self, 'picker_overlay')
            if picker is not None and picker.is_active:
                # Continuous pick keeps the overlay open (sync_thread.paused is
                # True); request a non-blocking single write instead of
                # stalling the 60 fps tick for 200 ms.
                self.sync_thread.request_paused_write_flush()
            else:
                # The picker has already resumed the writer. Wake it without
                # waiting on the UI thread for e.g. a Companion response.
                self.sync_thread.flush_pending_writes(timeout=0)
                _logger.debug("[Picker] Queued color RGB(%s, %s, %s) for sync", r, g, b)

    def _schedule_picker_cfg_save(self):
        """Debounce disk writes for live picker adjustments."""
        timer = getattr(self, "_save_zoom_timer", None)
        if timer is None:
            from PyQt6.QtCore import QTimer
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: config.save_hotkey_config(self.cfg))
            self._save_zoom_timer = timer
        timer.start(500)

    @editable
    def _on_picker_zoom_changed(self, new_zoom: int):
        """Handle zoom dynamically adjusted via mouse wheel during global color picking."""
        self.cfg["pickerZoom"] = new_zoom
        sidebar = mounted(self, 'settings_sidebar')
        if mounted(sidebar, "lbl_picker_zoom") is not None:
            sidebar.lbl_picker_zoom.setText(f"{new_zoom}×")
        sw = getattr(self, "settings_window", None)
        if sw is not None and hasattr(sw, "lbl_picker_zoom"):
            sw.lbl_picker_zoom.setText(f"{new_zoom}×")
        self._schedule_picker_cfg_save()

    @editable
    def _on_picker_sample_size_changed(self, new_size: int):
        """Persist sampling box size (1, 3, 5) changed during global picking."""
        self.cfg["pickerSampleSize"] = new_size
        sidebar = mounted(self, 'settings_sidebar')
        combo = mounted(sidebar, "combo_picker_sample_size")
        if combo is not None:
            idx = combo.findData(int(new_size))
            if idx >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)
        self._schedule_picker_cfg_save()

    @editable
    def _on_picker_shortcuts_hint_changed(self, visible: bool):
        """Persist bottom-left shortcut hint visibility toggled during picking."""
        self.cfg["pickerShowShortcutsHint"] = bool(visible)
        sidebar = mounted(self, 'settings_sidebar')
        cb = mounted(sidebar, "cb_picker_shortcuts_hint")
        if cb is not None:
            cb.blockSignals(True)
            cb.setChecked(bool(visible))
            cb.blockSignals(False)
        self._schedule_picker_cfg_save()
