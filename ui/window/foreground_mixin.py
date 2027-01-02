"""Foreground-window tracking and per-app theme/visibility synchronization."""

from __future__ import annotations

from ui.lazy_views import mounted
import os
import sys

from PyQt6.QtCore import Qt, QTimer

from core import config
from core.foreground import (
    _is_popup_menu_class,
    _resolve_process_exe,
    identify_drawing_app,
    is_drawing_app_menu_open,
    resolve_auto_sync_mode,
)

_PICKER_ACTIONS = "ui.window.picker_actions"


def _pa_symbol(name: str, default):
    """Read a picker_actions symbol so existing monkeypatches stay effective."""
    module = sys.modules.get(_PICKER_ACTIONS)
    if module is not None and hasattr(module, name):
        return getattr(module, name)
    return default


def _win32_modules():
    win32gui = _pa_symbol("win32gui", None)
    win32process = _pa_symbol("win32process", None)
    if win32gui is None or win32process is None:
        try:
            import win32gui as _win32gui
            import win32process as _win32process
        except ImportError:
            return None, None
        if win32gui is None:
            win32gui = _win32gui
        if win32process is None:
            win32process = _win32process
    return win32gui, win32process


def _restore_palette_topmost(window, win32gui):
    """Repair a lost native topmost bit without raising an already pinned palette."""
    import pywintypes
    import win32con
    try:
        if not window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint:
            return
        hwnd = int(window.effectiveWinId() or 0)
        if not hwnd or not win32gui.IsWindowVisible(hwnd):
            return
        if win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST:
            return
        win32gui.SetWindowPos(
            hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
            win32con.SWP_NOACTIVATE | win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
    except (AttributeError, RuntimeError, pywintypes.error):
        # A native handle may disappear during a window flag change.
        return


class ForegroundMixin:

    def _needs_foreground_tracker(self) -> bool:
        sync_software = self.cfg.get("syncSoftware", "auto")
        sync_thread = getattr(self, "sync_thread", None)
        active_mode = getattr(sync_thread, "software_mode", None) if sync_thread is not None else None
        return bool(
            self.cfg.get("onlyShowInCsp", False)
            or self.cfg.get("hideOnPopupMenu", False)
            or self.cfg.get("noFocusMode", False)
            or sync_software in ("auto", "companion", "csp")
            or active_mode == "companion"
            or bool(self.cfg.get("workspaceByApp"))
            or config.has_active_app_appearance_overrides(self.cfg)
        )

    def init_foreground_tracker(self):
        self._active_theme_app = config.normalize_app_appearance_id(
            getattr(getattr(self, "sync_thread", None), "software_mode", None))
        self._pending_theme_app = None
        self._theme_switch_timer = QTimer(self)
        self._theme_switch_timer.setSingleShot(True)
        self._theme_switch_timer.setInterval(180)
        self._theme_switch_timer.timeout.connect(self._apply_pending_theme_app)
        from ui.window_events import WindowWatch
        self.foreground_timer = WindowWatch(self)
        self.foreground_timer.timeout.connect(self.check_foreground_window)
        self.refresh_foreground_tracker()

    def refresh_foreground_tracker(self):
        """Apply the same event subscription rules at startup and after settings or title-bar changes."""
        if self._needs_foreground_tracker():
            if not self.foreground_timer.isActive():
                self.foreground_timer.start()
            self.check_foreground_window()
        else:
            self.foreground_timer.stop()

    def _schedule_theme_app_switch(self, detected_app: str | None) -> None:
        """Debounce app-driven theme changes (180 ms), keeping the last app.

        ``None`` is sticky on purpose: moving to the desktop / a browser must
        not flip the picker's appearance back to the global look.
        """
        norm = config.normalize_app_appearance_id(detected_app)
        if norm is None:
            return
        if norm == getattr(self, "_active_theme_app", None):
            self._pending_theme_app = None
            timer = getattr(self, "_theme_switch_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            return
        self._pending_theme_app = norm
        timer = getattr(self, "_theme_switch_timer", None)
        if timer is not None:
            timer.start(180)
        else:
            self._apply_pending_theme_app()

    def _apply_pending_theme_app(self) -> None:
        pending = getattr(self, "_pending_theme_app", None)
        if pending is None:
            return
        self._active_theme_app = pending
        self._pending_theme_app = None
        refresh = getattr(self, "refresh_effective_appearance", None)
        if callable(refresh):
            refresh()

    def check_foreground_window(self):
        if getattr(self, "_exiting", False) or getattr(self, "_workspace_active", False):
            return
        if getattr(self, "_in_native_move", False) or getattr(self, "resizing", False):
            return
        if getattr(self, "_qr_scan_hiding", False) or getattr(self, "_theme_pick_hiding", False):
            return

        only_show_in_csp = bool(self.cfg.get("onlyShowInCsp", False))
        hide_on_popup_menu = bool(self.cfg.get("hideOnPopupMenu", False))
        no_focus = bool(self.cfg.get("noFocusMode", False))
        sync_software = self.cfg.get("syncSoftware", "auto")
        is_auto_sync = bool(sync_software == "auto")
        sync_thread = getattr(self, "sync_thread", None)
        active_mode = getattr(sync_thread, "software_mode", None) if sync_thread is not None else None
        is_companion_watch = bool(
            sync_software in ("companion", "csp")
            or active_mode == "companion"
            or getattr(self, "_companion_dialog", None) is not None
            or getattr(self, "_qr_obscuring_hidden", False)
            or getattr(self, "_qr_hidden_settings", False)
        )
        is_per_app_theme = config.has_active_app_appearance_overrides(self.cfg)
        if (not only_show_in_csp and not hide_on_popup_menu and not no_focus
                and not is_auto_sync and not is_companion_watch
                and not is_per_app_theme and not self.cfg.get("workspaceByApp")):
            return

        win32gui, win32process = _win32_modules()
        if win32gui is None or win32process is None:
            return
        resolve_process_exe = _pa_symbol("_resolve_process_exe", _resolve_process_exe)
        identify_app = _pa_symbol("identify_drawing_app", identify_drawing_app)
        resolve_sync_mode = _pa_symbol("resolve_auto_sync_mode", resolve_auto_sync_mode)
        is_popup_menu_class = _pa_symbol("_is_popup_menu_class", _is_popup_menu_class)
        is_drawing_menu_open = _pa_symbol("is_drawing_app_menu_open", is_drawing_app_menu_open)

        hwnd = win32gui.GetForegroundWindow()
        is_drawing_active = False
        tid = 0
        pid = 0
        win_class = ""
        detected_app = None

        if hwnd:
            try:
                title = (win32gui.GetWindowText(hwnd) or "")
            except Exception:
                title = ""

            try:
                win_class = (win32gui.GetClassName(hwnd) or "")
            except Exception:
                win_class = ""

            try:
                tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            except Exception:
                pass

            if pid:
                # Cache the resolved exe per PID so an unchanged foreground
                # window doesn't re-query the process on every tick.
                if getattr(self, "_fg_exe_cache_pid", None) == pid:
                    exe_name = getattr(self, "_fg_exe_cache", "")
                else:
                    exe_name = resolve_process_exe(pid)
                    if exe_name:
                        self._fg_exe_cache_pid = pid
                        self._fg_exe_cache = exe_name
            else:
                exe_name = ""

            # Multi-layer identification of foreground drawing software
            detected_app = identify_app(
                exe_name=exe_name,
                title=title,
                win_class=win_class,
            )
            if detected_app is not None:
                is_drawing_active = True
                if pid:
                    self._last_drawing_pid = pid

        # A foreground window owned by this process (main window, settings
        # window or picker overlay) means the user is interacting with us.
        is_our_focused = bool(pid and pid == os.getpid())

        # Drive the per-app appearance from the drawing app that actually holds
        # the foreground. Our own windows and non-drawing apps are sticky: the
        # last drawing app's look stays until another drawing app takes over.
        if detected_app is not None and not is_our_focused:
            self._workspace_foreground_app = detected_app
            schedule = getattr(self, "_schedule_theme_app_switch", None)
            if callable(schedule):
                schedule(detected_app)
            if self.cfg.get("workspaceByApp") and hasattr(self, "schedule_app_workspace"):
                self.schedule_app_workspace(detected_app)

        # Auto-switch sync software channel when a drawing app is active
        if is_auto_sync and detected_app is not None:
            sync_thread = getattr(self, "sync_thread", None)
            if sync_thread is not None:
                c_sync = getattr(sync_thread, "companion_sync", None)
                has_session = (
                    getattr(c_sync, "has_session", None) or getattr(c_sync, "_has_session", None)
                )
                has_session_val = bool(has_session()) if callable(has_session) else False
                current_mode = getattr(sync_thread, "software_mode", None)
                target_mode = resolve_sync_mode(
                    detected_app,
                    current_mode=current_mode,
                    has_companion_session=has_session_val,
                )
                if target_mode and current_mode != target_mode:
                    switch_fn = getattr(self, "switch_sync_software_mode", None)
                    if callable(switch_fn):
                        switch_fn(target_mode)
                    else:
                        sync_thread.set_software_mode(target_mode)

                if detected_app == "csp" and not has_session_val:
                    maybe_prompt = getattr(self, "maybe_prompt_companion_connection", None)
                    if callable(maybe_prompt):
                        maybe_prompt()
                elif detected_app == "photocraft":
                    maybe_pc = getattr(self, "maybe_prompt_photocraft_bridge", None)
                    if callable(maybe_pc):
                        maybe_pc()

        if detected_app == "csp":
            if sync_software == "companion" and sync_thread is not None:
                c_sync = getattr(sync_thread, "companion_sync", None)
                has_session = (
                    getattr(c_sync, "has_session", None) or getattr(c_sync, "_has_session", None)
                ) if c_sync is not None else None
                has_session_val = bool(has_session()) if callable(has_session) else False
                if not has_session_val:
                    maybe_prompt = getattr(self, "maybe_prompt_companion_connection", None)
                    if callable(maybe_prompt):
                        maybe_prompt()
            if (
                getattr(self, "_companion_reconnect_pending", False)
                and not getattr(self, "_companion_reconnect_prompted", False)
                and not getattr(self, "_companion_prompt_scheduled", False)
            ):
                maybe_reprompt = getattr(self, "maybe_prompt_companion_reconnection", None)
                if callable(maybe_reprompt):
                    self._companion_prompt_scheduled = True
                    QTimer.singleShot(800, maybe_reprompt)
        elif detected_app is not None and detected_app != "csp":
            dlg = getattr(self, "_companion_dialog", None)
            if dlg is not None and getattr(dlg, "_auto_prompt", False):
                try:
                    dlg.reject()
                    if bool(self.cfg.get("companionAutoPrompt", True)):
                        self._companion_reconnect_prompted = False
                        self._companion_reconnect_pending = True
                except Exception:
                    pass

        dlg = getattr(self, "_companion_dialog", None)
        if (
            only_show_in_csp
            and dlg is not None
            and getattr(dlg, "_auto_prompt", False)
            and not getattr(dlg, "is_scanning", lambda: False)()
        ):
            if is_drawing_active or is_our_focused:
                if getattr(self, "_companion_dialog_fg_hidden", False) and not getattr(self, "_qr_hidden_dialog", False):
                    self._companion_dialog_fg_hidden = False
                    from ui.window.sync_mixin import _show_without_stealing_focus
                    _show_without_stealing_focus(dlg, raise_win=True)
            else:
                if dlg.isVisible():
                    self._companion_dialog_fg_hidden = True
                    dlg.hide()

        sync_qr = getattr(self, "_sync_qr_overlap_visibility", None)
        if callable(sync_qr):
            sync_qr(_in_foreground_tick=True)

        menu_open = False
        if hide_on_popup_menu and not is_our_focused:
            # Never treat Colorink's own active QMenu popup as a drawing-app menu
            app_has_popup = False
            try:
                from PyQt6.QtWidgets import QApplication
                app = QApplication.instance()
                if app is not None and app.activePopupWidget() is not None:
                    app_has_popup = True
            except Exception:
                pass
            if not app_has_popup:
                last_drawing_pid = getattr(self, "_last_drawing_pid", None)
                same_drawing_pid = bool(pid and last_drawing_pid and pid == last_drawing_pid)
                is_menu_fg = bool(
                    hwnd
                    and is_popup_menu_class(win_class, same_process=same_drawing_pid)
                    and (not pid or same_drawing_pid or win_class.strip().lower() == "#32768")
                )
                probe_pid = pid or (last_drawing_pid if not hwnd else 0)
                if is_drawing_active or is_menu_fg or (not hwnd and last_drawing_pid):
                    menu_open = is_drawing_menu_open(
                        hwnd,
                        tid=tid,
                        pid=probe_pid,
                        win32gui_module=win32gui,
                        win32process_module=win32process,
                    )
                    if not menu_open and detected_app == "photocraft" and sync_thread is not None:
                        pc_sync = getattr(sync_thread, "photocraft_sync", None)
                        if pc_sync is not None and getattr(pc_sync, "is_popup_menu_open", False):
                            menu_open = True

        if only_show_in_csp or hide_on_popup_menu:
            if only_show_in_csp:
                should_be_visible = is_drawing_active or is_our_focused
            else:
                should_be_visible = True

            if hide_on_popup_menu and menu_open and not is_our_focused:
                should_be_visible = False

            # Keep the window up during an active color pick
            picker = mounted(self, 'picker_overlay')
            if picker is not None and picker.is_active:
                should_be_visible = True

            # Temporarily hide when overlapping CSP's Companion QR dialog
            if getattr(self, "_qr_obscuring_hidden", False):
                should_be_visible = False

            # If follow_mouse_active is enabled and the window is visible, avoid auto-hiding it.
            if (getattr(self, "follow_mouse_active", False) and self.isVisible()
                    and not only_show_in_csp
                    and not (hide_on_popup_menu and menu_open)):
                should_be_visible = True

            if should_be_visible:
                # 用户手动隐藏后不强制显示；再次手动显示时清除 _user_hidden。
                # 开机静默启动初始化阶段尚未完成 apply_theme/init_tray，不提前抢显。
                if (not self.isVisible()
                        and not getattr(self, "_user_hidden", False)
                        and not getattr(self, "_suppress_initial_float_reveal", False)):
                    # Preserve drawing-app focus when auto-restoring the palette
                    has_attr_api = hasattr(self, "testAttribute") and hasattr(self, "setAttribute")
                    prev_no_activate = (
                        self.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
                        if has_attr_api
                        else None
                    )
                    from ui.panels.transitions import reveal_floating_window

                    def _show_auto() -> None:
                        if has_attr_api and not prev_no_activate:
                            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
                        self._suppress_floating_visibility_mirror = True
                        try:
                            self.show()
                        finally:
                            self._suppress_floating_visibility_mirror = False
                            if has_attr_api and prev_no_activate is False:
                                self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
                        self.raise_()

                    reveal_floating_window(self, _show_auto, duration_ms=85)
                self.auto_hidden = False
            else:
                dismiss = getattr(self, "dismiss_active_popup", None)
                if callable(dismiss):
                    dismiss(restore_pos=True, force_dispose_shield=True)
                if self.isVisible():
                    from ui.panels.transitions import (
                        cancel_window_animations,
                        spawn_fade_out_ghost,
                    )

                    cancel_window_animations(self, restore_opacity=1.0)
                    if not (hide_on_popup_menu and menu_open):
                        spawn_fade_out_ghost(self, duration_ms=85)
                    self._suppress_floating_visibility_mirror = True
                    try:
                        self.hide()
                    finally:
                        self._suppress_floating_visibility_mirror = False
                self.auto_hidden = True

            palette_visible = bool(
                should_be_visible
                and not getattr(self, "_user_hidden", False)
                and not getattr(self, "_suppress_initial_float_reveal", False)
            )
            sync_floating = getattr(self, "set_floating_foreground_visible", None)
            if callable(sync_floating):
                sync_floating(palette_visible)

        if (no_focus and is_drawing_active and not is_our_focused
                and not menu_open and not getattr(self, "_user_hidden", False)
                and not getattr(self, "_qr_obscuring_hidden", False)
                and not getattr(mounted(self, 'picker_overlay'), "is_active", False)
                and self.isVisible()):
            _restore_palette_topmost(self, win32gui)
            floating = getattr(self, "floating_windows", None)
            if callable(floating):
                for window in set(floating().values()):
                    _restore_palette_topmost(window, win32gui)
