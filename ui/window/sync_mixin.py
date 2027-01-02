"""Drawing-software color sync (CSP/SAI/UDM/PS/PhotoCraft/companion) for MainWindow."""

from ui.lazy_views import mounted
import os
import sys

from ui.window.exit_state import editable
from PyQt6.QtCore import Qt, QTimer, pyqtSlot
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication

from core import config, i18n, memory_sync
from core.foreground import (
    find_csp_companion_qr_rect,
    find_csp_companion_qr_window,
    get_widget_screen_rect,
    identify_drawing_app,
    is_csp_running,
    rects_overlap,
)
from ui.color_conversions import (
    lab_to_rgb,
    oklab_to_rgb,
    oklch_to_rgb,
    rgb_to_hsv,
    vhsv_to_rgb,
)
from ui.color_model import Color
from ui.window.lab_pages import standalone_lab_drags


def _preserve_picker_coordinates(space):
    """An 8-bit RGB echo loses exact hue even for dark, non-grey colours."""
    return space in ("vhsv", "hsv", "hls")


def _defer_setup_prompt(window) -> bool:
    """Leave sync status visible, but keep dialogs out of an automatic launch."""
    app = QApplication.instance()
    if not (getattr(app, "started_automatically", False)
            or getattr(app, "started_from_drawing_app", False)):
        return False
    settings = mounted(window, 'settings_sidebar')
    return settings is None or not settings.isVisible()


def _show_without_stealing_focus(widget, *, raise_win: bool = True) -> None:
    """Show *widget* without activating it or stealing focus from CSP."""
    if widget is None:
        return
    has_attr_api = hasattr(widget, "testAttribute") and hasattr(widget, "setAttribute")
    prev_no_activate = (
        widget.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        if has_attr_api
        else None
    )
    if has_attr_api and not prev_no_activate:
        widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
    try:
        widget.show()
    finally:
        if has_attr_api and prev_no_activate is False:
            widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
    if raise_win and hasattr(widget, "raise_"):
        widget.raise_()


class SyncMixin:
    def init_memory_sync(self, *, deferred=False):
        # Start background memory syncing thread
        self.sync_thread = memory_sync.MemorySyncThread(self)
        self.sync_thread.signals.session_event.connect(self._on_sync_session_event)
        self._sync_error = None
        self._ps_perm_prompted = False
        self._udm_perm_prompted = False
        self._photocraft_bridge_prompted = False
        self._csp_companion_prompted = False
        self._companion_reconnect_prompted = False
        self._companion_reconnect_pending = False
        self._companion_prompt_scheduled = False
        self._companion_dialog = None
        self._qr_scan_hiding = False
        self._qr_obscuring_hidden = False
        self._qr_hidden_settings = False
        self._qr_hidden_dialog = False

        # Wire non-blocking ui.focus fallback for PhotoCraft into StylusFocusGuard
        try:
            from core.foreground import focus_guard
            def _request_pc_focus():
                st = getattr(self, "sync_thread", None)
                if st is not None and getattr(st, "software_mode", None) == "photocraft":
                    pc = getattr(st, "photocraft_sync", None)
                    if pc is not None:
                        pc.request_focus_restore()
                        wake = getattr(st, "_wake_event", None)
                        if wake is not None:
                            wake.set()
            focus_guard.set_photocraft_focus_callback(_request_pc_focus)
        except Exception:
            pass

        if not deferred:
            from core.foreground import find_running_drawing_software
            running = find_running_drawing_software() if self.cfg.get('syncSoftware', 'auto') == 'auto' else None
            SyncMixin.start_memory_sync(self, running)

    def start_memory_sync(self, running):
        # Set active software mode
        mode = self.cfg.get("syncSoftware", "auto")
        if mode not in ("auto", "csp", "sai", "udm", "ps", "photocraft", "companion"):
            mode = "auto"
        if mode == "auto":
            from core.foreground import resolve_auto_sync_mode
            c_sync = getattr(self.sync_thread, "companion_sync", None)
            has_session = (
                getattr(c_sync, "has_session", None) or getattr(c_sync, "_has_session", None)
            )
            has_session_val = bool(has_session()) if callable(has_session) else False
            initial_mode = resolve_auto_sync_mode(
                running or "csp",
                has_companion_session=has_session_val,
            ) or "csp"
            self.sync_thread.set_software_mode(initial_mode)
            if (
                running == "csp"
                and not has_session_val
                and bool(self.cfg.get("companionAutoPrompt", True))
            ):
                QTimer.singleShot(
                    1000,
                    lambda: self.maybe_prompt_companion_connection(require_csp_running=True),
                )
            elif running == "photocraft" or initial_mode == "photocraft":
                QTimer.singleShot(1000, self.maybe_prompt_photocraft_bridge)
        else:
            self.sync_thread.set_software_mode(mode)
            if mode == "companion":
                c_sync = getattr(self.sync_thread, "companion_sync", None)
                has_session = (
                    getattr(c_sync, "has_session", None) or getattr(c_sync, "_has_session", None)
                )
                has_session_val = bool(has_session()) if callable(has_session) else False
                if (
                    not has_session_val
                    and is_csp_running()
                    and bool(self.cfg.get("companionAutoPrompt", True))
                ):
                    QTimer.singleShot(
                        1000,
                        lambda: self.maybe_prompt_companion_connection(require_csp_running=True),
                    )
            elif mode == "photocraft":
                QTimer.singleShot(1000, self.maybe_prompt_photocraft_bridge)

        self.sync_thread.csp_version = self.cfg.get("cspVersion", "auto")
        self.sync_thread.sai2_version = self.cfg.get("sai2Version", "auto")
        self.sync_thread.sai2_panel_mode = self.cfg.get("sai2PanelMode", "auto")
        # SAI UI refresh is a single always-on full mode (core.sai2_ui_refresh
        # defaults to it); there is no config knob and nothing here overrides it.
        self.sync_thread.udm_version = self.cfg.get("udmVersion", "auto")
        setattr(self.sync_thread, "ps_version", self.cfg.get("psVersion", "auto"))
        self.sync_thread.update_versions()

        # Start syncing
        self.sync_thread.start()

    @pyqtSlot(int, str, str, object)
    @editable
    def _on_sync_session_event(self, generation, mode, kind, payload):
        st = getattr(self, "sync_thread", None)
        if st is None:
            return
        if generation != getattr(st, "sync_generation", generation):
            return
        if mode != getattr(st, "software_mode", mode):
            return
        args = payload if isinstance(payload, tuple) else tuple(payload)
        if kind == "color_changed":
            self.on_external_color_changed(*args)
        elif kind == "transparent_changed":
            self.on_external_transparent_changed(*args)
        elif kind == "active_slot_changed":
            self.on_external_active_slot_changed(*args)
        elif kind == "status_changed":
            self.on_sync_status_changed(*args)
        elif kind == "error_changed":
            self.on_sync_error_changed(*args)
        elif kind == "companion_reconnect_needed":
            self.on_companion_reconnect_needed(*args)

    @pyqtSlot(int, int, int, int)
    def on_external_color_changed(self, r, g, b, color_index):
        # Drawing software (CSP/SAI/UDM/PS) color changed — e.g. the user
        # Alt-picked a new color or switched colors in CSP. color_index
        # maps 0 → fg (main), 1 → bg (sub); each slot updates its own
        # swatch regardless of the local active slot.
        slot = "fg" if color_index == 0 else "bg"
        if slot != self.active_slot:
            # Inactive slots also get RGB-only readbacks during a swap.
            # Don't discard a neutral's selected H/S or a clipped VHSV
            # position when the slot still has the same opaque colour.
            space = self._fg_source_space if slot == "fg" else self._bg_source_space
            swatch = self.preview_box.fg_color if slot == "fg" else self.preview_box.bg_color
            transparent = self._fg_transparent if slot == "fg" else self._bg_transparent
            if (not transparent and _preserve_picker_coordinates(space)
                    and swatch.getRgb()[:3] == (r, g, b)):
                return
            # Off-slot change: update the swatch and that slot's source
            # tracking.  If we only update the QColor, switching to this slot
            # later would rebuild from stale source coords and revert the
            # externally changed color.
            rgb_values = {"r": float(r), "g": float(g), "b": float(b)}
            if slot == "fg":
                self.preview_box.fg_color = QColor(r, g, b)
                self._fg_transparent = False
                self._fg_source_space = "rgb"
                self._fg_source_values = rgb_values
            else:
                self.preview_box.bg_color = QColor(r, g, b)
                self._bg_transparent = False
                self._bg_source_space = "rgb"
                self._bg_source_values = rgb_values
            self.preview_box.set_transparent(slot, False)
            compare = getattr(self, "color_compare", None)
            if compare is not None:
                compare.reset_slot(slot, QColor(r, g, b), "rgb", rgb_values)
            iter_previews = getattr(self, "_iter_floating_previews", None)
            boxes = iter_previews() if callable(iter_previews) else getattr(self, "_floating_preview_boxes", ())
            for box in boxes:
                try:
                    box.set_colors(QColor(self.preview_box.fg_color),
                                   QColor(self.preview_box.bg_color))
                    box.set_transparent(slot, False)
                except RuntimeError:
                    continue
            on_off = getattr(self, "_on_external_off_slot_color_for_history", None)
            if callable(on_off):
                on_off()
            pulse_fn = getattr(self, "_pulse_swatches", None)
            if callable(pulse_fn):
                pulse_fn(slot)
            return
        # Companion mode reports its own HSV: honour it so picking a
        # grayscale/black colour in CSP keeps the reported hue/saturation
        # (RGB alone carries neither for gray/black).
        hsv = None
        if hasattr(self, 'sync_thread') and self.sync_thread.software_mode == 'companion':
            get_chsv = getattr(self.sync_thread, 'get_companion_hsv', None)
            if callable(get_chsv):
                chsv = get_chsv((r, g, b), color_index)
            else:
                chsv = getattr(self.sync_thread, 'companion_hsv', None)
            if chsv is not None:
                hsv = chsv
        native_source = None
        if hasattr(self, "sync_thread") and self.sync_thread.software_mode == "sai":
            getter = getattr(self.sync_thread, "get_external_picker_source", None)
            if callable(getter):
                native_source = getter(color_index, (r, g, b))
        # Retain exact coordinates. A new RGB or companion/native hint still wins.
        current = self.color_state.current
        active_transparent = self._fg_transparent if slot == "fg" else self._bg_transparent
        if (hsv is None and native_source is None
                and current is not None and current.rgb == (r, g, b)
                and _preserve_picker_coordinates(current.source_space)
                and not active_transparent):
            return
        if (native_source is not None and current is not None
                and not active_transparent
                and current.rgb == (r, g, b)
                and current.source_space == native_source[0]):
            c_now = current.to(native_source[0])
            n_vals = native_source[1]
            dh = abs((c_now[0] - n_vals[0] + 180.0) % 360.0 - 180.0)
            if dh <= 0.05 and abs(c_now[1] - n_vals[1]) <= 0.05 and abs(c_now[2] - n_vals[2]) <= 0.05:
                return
        self.current_rgb = (r, g, b)
        if native_source is not None:
            n_space, n_coords = native_source
            color = self.color_state.preview(n_space, n_coords)
            self._source_space = n_space
            src_dict = self._color_source_dict(color) if hasattr(self, "_color_source_dict") else None
            self._source_values = src_dict if src_dict is not None else {"r": float(r), "g": float(g), "b": float(b)}
            on_settled = getattr(self, "_on_color_settled_for_history", None)
            if callable(on_settled):
                on_settled("sync")
            else:
                self._record_color_history()
            self._project_color(color, source="sync", hsv=None)
            pulse_fn = getattr(self, "_pulse_swatches", None)
            if callable(pulse_fn):
                pulse_fn(slot)
            return
        # Record the just-read RGB as the active source BEFORE projecting.
        # _record_color_history reads self._source_space/_source_values; if
        # they still hold the previous interaction's coordinates they end up
        # stored against the wrong RGB (external change gets stale source).
        self._source_space = "rgb"
        self._source_values = {"r": float(r), "g": float(g), "b": float(b)}
        on_settled = getattr(self, "_on_color_settled_for_history", None)
        if callable(on_settled):
            on_settled("sync")
        else:
            self._record_color_history()
        # _project_color compares the incoming sample to the previous one
        # before updating the lock. Do not overwrite current in advance.
        if hsv is not None and r == g == b:
            if r == 0 and hsv[2] == 0:
                color = Color.from_hue_edit("hsv", hsv, hsv[0])
            else:
                color = Color.from_hue_edit("rgb", (r, g, b), hsv[0])
            self.color_state.remember_hue_edit(color)
        else:
            color = self.color_state.preview("rgb", (r, g, b))
        self._project_color(color, source="sync", hsv=hsv)
        pulse_fn = getattr(self, "_pulse_swatches", None)
        if callable(pulse_fn):
            pulse_fn(slot)

    @pyqtSlot(int)
    def on_external_active_slot_changed(self, color_index):
        """The drawing software switched its active slot (e.g. user pressed
        X in CSP / picked the sub swatch). Follow it locally WITHOUT
        writing anything back — the swatch border, transparent-tile
        highlight, source tracking and the whole UI state switch to the
        new slot.
        """
        slot = "fg" if color_index == 0 else "bg"
        if slot == self.active_slot:
            return
        if slot == "fg":
            self._bg_source_space = self._source_space
            self._bg_source_values = self._source_values
            self._source_space = self._fg_source_space
            self._source_values = self._fg_source_values
            col = self.preview_box.fg_color
        else:
            self._fg_source_space = self._source_space
            self._fg_source_values = self._source_values
            self._source_space = self._bg_source_space
            self._source_values = self._bg_source_values
            col = self.preview_box.bg_color
        self.active_slot = slot
        self.preview_box.update_slot_borders(slot)
        iter_previews = getattr(self, "_iter_floating_previews", None)
        boxes = iter_previews() if callable(iter_previews) else getattr(self, "_floating_preview_boxes", ())
        for box in boxes:
            try:
                box.update_slot_borders(slot)
            except RuntimeError:
                continue
        # Rebuild the active slot's full Color and fan it out to every widget
        # (wheel, LAB, sliders, current_rgb, color_state).  `_project_color`
        # updates color_state.current as well, so later UI actions and the
        # right-click menu see the newly active slot's color.
        color = self._color_from_source(
            self._source_space, self._source_values,
            (col.red(), col.green(), col.blue()),
        )
        # The drawing app already performed the slot switch; projecting the
        # new active colour must never be echoed back as a write (that would
        # make SAI2 swap again or overwrite the colour it just activated).
        self._suppress_external_slot_push = True
        try:
            self._project_color(color, source="slot_change")
        finally:
            self._suppress_external_slot_push = False
        sync_compare = getattr(self, "_sync_preview_compare", None)
        if callable(sync_compare):
            sync_compare(animate=False)
        sync_sel = getattr(self, "_sync_history_selection_in_place", None)
        if callable(sync_sel):
            sync_sel()
        sync_cap = getattr(self, "_sync_wintab_capture_timer", None)
        if callable(sync_cap):
            sync_cap()
        pulse_fn = getattr(self, "_pulse_swatches", None)
        if callable(pulse_fn):
            pulse_fn(slot)

    @pyqtSlot(int, bool)
    def on_external_transparent_changed(self, color_index, transparent):
        """The drawing software reports a slot's color is transparent
        (companion read-back / CSP 5.1 memory flag). Mirror onto the
        matching slot and follow the change like CSP's own "current
        drawing color" concept by activating that slot (the slot-change
        write carries the transparent flag, so CSP's state is not
        overwritten).
        """
        mode = "csp"
        if hasattr(self, 'sync_thread') and self.sync_thread is not None:
            mode = self.sync_thread.software_mode
        if color_index in (0, 1):
            # 内存模式：+0x08 透明标志属于激活槽（index 恒 0），映射活动槽
            if mode in ('csp', 'udm') and color_index == 0:
                slot = self.active_slot
            else:
                slot = "fg" if color_index == 0 else "bg"
        else:
            # 透明时 companion 报告 index=-1：透明属于激活槽
            slot = self.active_slot
        if transparent:
            if slot == "fg":
                self._fg_transparent = True
            else:
                self._bg_transparent = True
        else:
            if slot == "fg":
                self._fg_transparent = False
            else:
                self._bg_transparent = False
        self.preview_box.set_transparent(slot, transparent)
        iter_previews = getattr(self, "_iter_floating_previews", None)
        boxes = iter_previews() if callable(iter_previews) else getattr(self, "_floating_preview_boxes", ())
        for box in boxes:
            try:
                box.set_transparent(slot, transparent)
            except RuntimeError:
                continue
        if transparent and slot != self.active_slot:
            if slot == "fg":
                self.select_fg_slot()
            else:
                self.select_bg_slot()
        else:
            sync_sel = getattr(self, "_sync_history_selection_in_place", None)
            if callable(sync_sel):
                sync_sel()
            sync_cap = getattr(self, "_sync_wintab_capture_timer", None)
            if callable(sync_cap):
                sync_cap()

    @pyqtSlot(str, bool)
    def on_sync_status_changed(self, mode, connected):
        st = getattr(self, "sync_thread", None)
        cur_mode = getattr(st, "software_mode", None) if st is not None else None
        if cur_mode and mode != cur_mode:
            return
        self._sync_status = (mode, connected)
        # Optionally update title bar text or border to show connection status
        mode_display = {
            "csp": "CSP",
            "sai": "SAI",
            "udm": "UDM",
            "ps": "PS",
            "photocraft": "PhotoCraft",
            "companion": "csp_c",
        }.get(mode, mode.upper())
        status_text = f"Colorink ({mode_display} {'✓' if connected else '×'})"
        self.title_bar.title_label.setText(status_text)
        if mode == "photocraft" and connected and hasattr(self, "title_bar"):
            self.title_bar.title_label.setToolTip("")
        if mode == "companion":
            if connected:
                self._companion_reconnect_prompted = False
                self._companion_reconnect_pending = False
                if hasattr(self, "title_bar"):
                    self.title_bar.title_label.setToolTip("")
                dlg = getattr(self, "_companion_dialog", None)
                if dlg is not None:
                    mark_fn = getattr(dlg, "mark_connected_externally", None)
                    if callable(mark_fn):
                        mark_fn()
            else:
                c_sync = getattr(getattr(self, "sync_thread", None), "companion_sync", None)
                has_sess_fn = (
                    getattr(c_sync, "has_session", None)
                    or getattr(c_sync, "_has_session", None)
                ) if c_sync is not None else None
                if callable(has_sess_fn) and has_sess_fn() and hasattr(self, "title_bar"):
                    self.title_bar.title_label.setToolTip(
                        i18n.tr("CSP 智能手机连接已断开：请在 CSP 中点击「文件 → 连接智能手机」重新连接")
                    )
            if mounted(self, 'settings_sidebar') is not None:
                self.settings_sidebar._refresh_companion_status()
        if mounted(self, 'settings_sidebar') is not None and self.settings_sidebar.isVisible():
            self.settings_sidebar._refresh_sync_status()

    @pyqtSlot(str, str, bool)
    def on_sync_error_changed(self, mode, error, permission_issue):
        """Show *why* the sync backend failed to connect (e.g. Photoshop)."""
        st = getattr(self, "sync_thread", None)
        cur_mode = getattr(st, "software_mode", None) if st is not None else None
        if cur_mode and mode != cur_mode:
            return
        self._sync_error = (mode, error, permission_issue) if error else None
        if hasattr(self, 'title_bar'):
            self.title_bar.title_label.setToolTip(error if error else "")
        if mounted(self, 'settings_sidebar') is not None and self.settings_sidebar.isVisible():
            self.settings_sidebar._refresh_sync_status()
        if _defer_setup_prompt(self):
            return
        # A UAC integrity mismatch is self-fixable: offer to relaunch
        # Colorink elevated. Prompt once per session to avoid nagging.
        if mode == 'ps' and permission_issue and not self._ps_perm_prompted:
            self._ps_perm_prompted = True
            self._prompt_relaunch_as_admin(mode='ps')
        elif mode == 'udm' and permission_issue and not getattr(self, '_udm_perm_prompted', False):
            self._udm_perm_prompted = True
            self._prompt_relaunch_as_admin(mode='udm')

    def _prompt_relaunch_as_admin(self, mode: str = 'ps'):
        from PyQt6.QtWidgets import QMessageBox
        if mode == 'udm':
            body = (
                "检测到优动漫 PAINT 可能以管理员身份运行，而 Colorink 权限不足，"
                "无法读取 / 写入画笔颜色。\n\n"
                "是否以管理员身份重启 Colorink？"
            )
        else:
            body = (
                "检测到 Photoshop 可能以管理员身份运行，而 Colorink 权限不足，"
                "无法读取 / 写入同步桥文件。\n\n"
                "是否以管理员身份重启 Colorink？"
            )
        ret = QMessageBox.question(
            self, "需要管理员权限",
            body,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ret == QMessageBox.StandardButton.Yes:
            self._relaunch_as_admin()

    def _relaunch_as_admin(self):
        """Restart the app elevated via ShellExecute(runas); exit current."""
        import ctypes
        import subprocess
        from ctypes import wintypes

        exe = sys.executable
        from ui.window.exit_state import prepare_exit, cancel_exit
        try:
            prepare_exit(self)
        except Exception as exc:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, 'Colorink', i18n.tr('保存失败：{detail}', detail=exc))
            return
        # A source launch needs the script too; frozen builds pass only arguments.
        argv = sys.argv[1:] if getattr(sys, 'frozen', False) else sys.argv
        args = subprocess.list2cmdline(argv)
        try:
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            shell32.ShellExecuteW.argtypes = (
                wintypes.HWND,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                ctypes.c_int,
            )
            shell32.ShellExecuteW.restype = ctypes.c_void_p
            ret = int(
                shell32.ShellExecuteW(None, "runas", exe, args, os.getcwd(), 1) or 0
            )
        except Exception as exc:
            from PyQt6.QtWidgets import QMessageBox
            cancel_exit(self)
            QMessageBox.warning(self, "提权失败", f"无法以管理员身份启动: {exc}")
            return
        if ret <= 32:
            from PyQt6.QtWidgets import QMessageBox
            cancel_exit(self)
            QMessageBox.warning(self, "提权失败", f"无法以管理员身份启动 (错误码 {ret})")
            return
        # ShellExecute returned OK — cleanly stop sync backends before handing over.
        st = getattr(self, "sync_thread", None)
        if st is not None and callable(getattr(st, "stop", None)):
            try:
                st.stop()
            except Exception:
                pass
        from core.system_state import current
        if (service := current()) is not None:
            service.shutdown()
        from core import perf_trace
        if perf_trace.ENABLED:
            perf_trace.flush()
        from ui import window_events
        window_events.shutdown()
        os._exit(0)

    def _unique_floating_windows_for_qr(self) -> list:
        unique_fn = getattr(self, "_unique_floating_windows", None)
        if callable(unique_fn):
            try:
                return list(unique_fn())
            except Exception:
                return []
        fw_fn = getattr(self, "floating_windows", None)
        if callable(fw_fn):
            seen: set[int] = set()
            out = []
            for win in fw_fn().values():
                if win is not None and id(win) not in seen:
                    seen.add(id(win))
                    out.append(win)
            return out
        return []

    def _hide_windows_for_qr_scan(self, dialog=None) -> dict:
        """Temporarily hide all visible Colorink windows so QR screen capture is unobstructed."""
        self._qr_scan_hiding = True
        sw = getattr(self, "settings_window", None)
        floaters = self._unique_floating_windows_for_qr()
        visible_floaters = []
        for win in floaters:
            try:
                if not win.isHidden():
                    visible_floaters.append(win)
            except RuntimeError:
                continue

        snapshot = {
            "main": bool(self.isVisible()),
            "floaters": visible_floaters,
            "settings": bool(sw is not None and sw.isVisible()),
            "dialog": bool(dialog is not None and dialog.isVisible()),
        }

        if snapshot["dialog"] and dialog is not None:
            dialog.hide()
        if snapshot["settings"] and sw is not None:
            sw.hide()
        for win in visible_floaters:
            try:
                from ui.panels.transitions import cancel_window_animations
                cancel_window_animations(win, restore_opacity=1.0)
            except Exception:
                pass
            try:
                win.hide()
                win.force_native_visible(False)
            except (RuntimeError, AttributeError):
                continue
        if snapshot["main"]:
            self.hide()
        return snapshot

    def _restore_windows_after_qr_scan(self, snapshot: dict, dialog=None) -> None:
        """Restore Colorink windows that were visible prior to QR screen capture."""
        self._qr_scan_hiding = False
        if getattr(self, "_exiting", False) or not isinstance(snapshot, dict):
            return

        if (
            snapshot.get("main")
            and not getattr(self, "_user_hidden", False)
            and not getattr(self, "_qr_obscuring_hidden", False)
        ):
            _show_without_stealing_focus(self, raise_win=True)

        if self.isVisible():
            for win in snapshot.get("floaters", ()):
                try:
                    if getattr(win, "_qr_hidden", False) or getattr(win, "_foreground_hidden", False):
                        continue
                    win.show_without_stealing_focus()
                    win.force_native_visible(True)
                except (RuntimeError, AttributeError):
                    continue

        sw = getattr(self, "settings_window", None)
        if (
            snapshot.get("settings")
            and sw is not None
            and not getattr(self, "_qr_hidden_settings", False)
        ):
            _show_without_stealing_focus(sw, raise_win=True)

        if (
            snapshot.get("dialog")
            and dialog is not None
            and not getattr(self, "_qr_hidden_dialog", False)
        ):
            _show_without_stealing_focus(dialog, raise_win=True)

        # Immediately re-apply QR-dialog overlap hiding if CSP's QR dialog is open
        self._sync_qr_overlap_visibility(_allow_lookup=True)

    def _sync_qr_overlap_visibility(
        self,
        qr_rect: tuple[int, int, int, int] | None = None,
        *,
        _allow_lookup: bool = True,
        _in_foreground_tick: bool = False,
    ) -> None:
        """Temporarily hide Colorink windows that overlap CSP's QR dialog."""
        if getattr(self, "_qr_scan_hiding", False):
            return
        if qr_rect is None and _allow_lookup:
            qr_rect = find_csp_companion_qr_rect()

        sw = getattr(self, "settings_window", None)
        dlg = getattr(self, "_companion_dialog", None)
        floaters = self._unique_floating_windows_for_qr()
        user_hidden = bool(getattr(self, "_user_hidden", False))

        if qr_rect is not None:
            if not user_hidden and not getattr(self, "_qr_obscuring_hidden", False):
                my_rect = get_widget_screen_rect(self)
                if my_rect is not None and rects_overlap(my_rect, qr_rect, margin=16):
                    self._qr_obscuring_hidden = True
                    if self.isVisible():
                        self.hide()

            if not user_hidden and not getattr(self, "_qr_obscuring_hidden", False):
                for win in floaters:
                    try:
                        if (
                            win.isHidden()
                            or getattr(win, "_qr_hidden", False)
                            or getattr(win, "_foreground_hidden", False)
                        ):
                            continue
                        w_rect = get_widget_screen_rect(win)
                        if w_rect is not None and rects_overlap(w_rect, qr_rect, margin=16):
                            win._qr_hidden = True
                            try:
                                from ui.panels.transitions import cancel_window_animations
                                cancel_window_animations(win, restore_opacity=1.0)
                            except Exception:
                                pass
                            win.hide()
                            win.force_native_visible(False)
                    except (RuntimeError, AttributeError):
                        continue

            if (
                sw is not None
                and sw.isVisible()
                and not getattr(self, "_qr_hidden_settings", False)
            ):
                sw_rect = get_widget_screen_rect(sw)
                if sw_rect is not None and rects_overlap(sw_rect, qr_rect, margin=16):
                    self._qr_hidden_settings = True
                    sw.hide()

            if dlg is not None and dlg.isVisible():
                dlg_rect = get_widget_screen_rect(dlg)
                if dlg_rect is not None and rects_overlap(dlg_rect, qr_rect, margin=16):
                    from ui.companion_dialog import position_dialog_clear_of_qr
                    position_dialog_clear_of_qr(dlg, qr_rect=qr_rect)
                    dlg_rect2 = get_widget_screen_rect(dlg)
                    if dlg_rect2 is not None and rects_overlap(dlg_rect2, qr_rect, margin=12):
                        self._qr_hidden_dialog = True
                        dlg.hide()
            return

        # CSP QR dialog is not visible: restore any windows hidden for it.
        cfg = getattr(self, "cfg", {}) or {}
        fg_controlled = bool(cfg.get("onlyShowInCsp", False) or cfg.get("hideOnPopupMenu", False))

        if getattr(self, "_qr_obscuring_hidden", False):
            self._qr_obscuring_hidden = False
            if not user_hidden and not self.isVisible():
                if not fg_controlled:
                    _show_without_stealing_focus(self, raise_win=True)
                elif not _in_foreground_tick:
                    check_fg = getattr(self, "check_foreground_window", None)
                    if callable(check_fg):
                        check_fg()

        any_floater_restored = False
        for win in floaters:
            try:
                if getattr(win, "_qr_hidden", False):
                    win._qr_hidden = False
                    any_floater_restored = True
            except (RuntimeError, AttributeError):
                continue
        if any_floater_restored and self.isVisible():
            sync_floating = getattr(self, "set_floating_foreground_visible", None)
            if callable(sync_floating):
                sync_floating(True)

        if getattr(self, "_qr_hidden_settings", False):
            self._qr_hidden_settings = False
            if sw is not None:
                _show_without_stealing_focus(sw, raise_win=True)

        if getattr(self, "_qr_hidden_dialog", False):
            self._qr_hidden_dialog = False
            if dlg is not None:
                _show_without_stealing_focus(dlg, raise_win=True)

    @staticmethod
    def _is_csp_or_self_foreground() -> bool:
        """True if foreground belongs to CLIP STUDIO PAINT or this Colorink process."""
        try:
            import win32gui
            import win32process
            from core.foreground import _resolve_process_exe
        except ImportError:
            return True

        try:
            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                return False
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == os.getpid():
                return True
            title = win32gui.GetWindowText(hwnd) or ""
            win_class = win32gui.GetClassName(hwnd) or ""
            exe = _resolve_process_exe(pid) if pid else ""
            return identify_drawing_app(exe_name=exe, title=title, win_class=win_class) == "csp"
        except Exception:
            return False

    def _on_companion_dialog_connected(self):
        sync_thread = getattr(self, "sync_thread", None)
        if sync_thread is None:
            return
        c = sync_thread.companion_sync
        c._load_session()
        reset_fn = getattr(sync_thread, "reset_companion_reconnect_state", None)
        if callable(reset_fn):
            reset_fn()
        switch_fn = getattr(self, "switch_sync_software_mode", None)
        if callable(switch_fn):
            switch_fn("companion")
        else:
            sync_thread.set_software_mode("companion")
        if hasattr(self, 'title_bar') and hasattr(self.title_bar, 'title_label'):
            self.title_bar.title_label.setText("Colorink (csp_c — 连接中...)")
            self.title_bar.title_label.setToolTip("")
        self._companion_reconnect_prompted = False
        self._companion_reconnect_pending = False
        if mounted(self, 'settings_sidebar') is not None:
            self.settings_sidebar._refresh_companion_status()
            self.settings_sidebar._refresh_sync_status()

    def _on_companion_dialog_dismissed(self, accepted: bool):
        self._companion_dialog = None
        self._qr_hidden_dialog = False
        if not accepted and mounted(self, 'settings_sidebar') is not None:
            self.settings_sidebar._refresh_companion_status()

    @editable
    def set_companion_auto_prompt(self, enabled: bool) -> None:
        """Persist whether Colorink may auto-prompt the CSP Companion wizard."""
        flag = bool(enabled)
        cfg = getattr(self, "cfg", None)
        if not isinstance(cfg, dict):
            cfg = {}
            self.cfg = cfg
        cfg["companionAutoPrompt"] = flag
        config.save_hotkey_config(cfg)
        if not flag:
            self._companion_reconnect_pending = False
        sidebar = mounted(self, 'settings_sidebar')
        if sidebar is not None:
            sidebar_cfg = getattr(sidebar, "cfg", None)
            if isinstance(sidebar_cfg, dict):
                sidebar_cfg["companionAutoPrompt"] = flag
            cb = mounted(sidebar, "cb_companion_auto_prompt")
            if cb is not None:
                try:
                    cb.blockSignals(True)
                    cb.setChecked(flag)
                except RuntimeError:
                    pass
                finally:
                    try:
                        cb.blockSignals(False)
                    except RuntimeError:
                        pass

    def _setup_companion_connection(self, reconnect_mode: bool = False, auto_prompt: bool = False):
        if not hasattr(self, 'sync_thread'):
            return
        if auto_prompt:
            picker = mounted(self, 'picker_overlay')
            if picker is not None and getattr(picker, "is_active", False):
                if reconnect_mode:
                    self._companion_reconnect_prompted = False
                    self._companion_reconnect_pending = True
                else:
                    self._csp_companion_prompted = False
                return
        existing = getattr(self, "_companion_dialog", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    if not auto_prompt:
                        existing.activateWindow()
                    return
                existing.deleteLater()
            except RuntimeError:
                pass
            self._companion_dialog = None

        from ui.companion_dialog import create_companion_dialog
        cfg = getattr(self, "cfg", None) or {}
        dlg = create_companion_dialog(
            None,
            reconnect_mode=reconnect_mode,
            auto_show_without_activating=auto_prompt,
            auto_prompt_enabled=bool(cfg.get("companionAutoPrompt", True)),
            on_auto_prompt_changed_cb=self.set_companion_auto_prompt,
            hide_for_scan_cb=self._hide_windows_for_qr_scan,
            restore_after_scan_cb=self._restore_windows_after_qr_scan,
            find_qr_window_cb=find_csp_companion_qr_window,
            sync_overlap_cb=lambda r: self._sync_qr_overlap_visibility(r, _allow_lookup=False),
            on_connected_cb=self._on_companion_dialog_connected,
            on_dismissed_cb=self._on_companion_dialog_dismissed,
        )
        self._companion_dialog = dlg
        if auto_prompt:
            _show_without_stealing_focus(dlg, raise_win=True)
        else:
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()

    @pyqtSlot(str)
    def on_companion_reconnect_needed(self, _reason: str = ""):
        """Handle signal from MemorySyncThread when saved companion session fails."""
        self._companion_reconnect_pending = True
        self.maybe_prompt_companion_reconnection()

    def maybe_prompt_companion_reconnection(self):
        """Prompt the user once per disconnect episode when CSP Companion needs
        reconnection and CSP is currently running/active."""
        self._companion_prompt_scheduled = False
        if os.environ.get("PYTEST_CURRENT_TEST") or _defer_setup_prompt(self):
            return
        cfg = getattr(self, "cfg", None) or {}
        if not bool(cfg.get("companionAutoPrompt", True)):
            self._companion_reconnect_pending = False
            return
        if getattr(self, "_companion_reconnect_prompted", False):
            return
        sync_thread = getattr(self, "sync_thread", None)
        if sync_thread is None or getattr(sync_thread, "software_mode", None) != "companion":
            return
        c = getattr(sync_thread, "companion_sync", None)
        if c is None or getattr(c, "_connected", False):
            return
        has_session = getattr(c, "has_session", None) or getattr(c, "_has_session", None)
        if not (bool(has_session()) if callable(has_session) else False):
            return
        existing = getattr(self, "_companion_dialog", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    return
            except RuntimeError:
                self._companion_dialog = None

        if not is_csp_running():
            self._companion_reconnect_pending = True
            return

        picker = mounted(self, 'picker_overlay')
        if picker is not None and getattr(picker, "is_active", False):
            self._companion_reconnect_pending = True
            return

        if bool(cfg.get("onlyShowInCsp", False)):
            if not self._is_csp_or_self_foreground():
                self._companion_reconnect_pending = True
                return

        self._companion_reconnect_prompted = True
        self._companion_reconnect_pending = False

        if getattr(self, "_user_hidden", False):
            tray = getattr(self, "tray_icon", None)
            if tray is not None:
                from PyQt6.QtWidgets import QSystemTrayIcon
                if QSystemTrayIcon.isSystemTrayAvailable():
                    self._pending_tray_action = "companion_reconnect"
                    tray.showMessage(
                        i18n.tr("CSP 智能手机需要重新连接"),
                        i18n.tr("请在 CSP 中点击「文件 → 连接智能手机」重新打开二维码，点击此通知打开连接向导"),
                        QSystemTrayIcon.MessageIcon.Information,
                        10000,
                    )
            return

        QTimer.singleShot(
            250,
            lambda: self._setup_companion_connection(reconnect_mode=True, auto_prompt=True),
        )

    def maybe_prompt_companion_connection(self, *, require_csp_running: bool = False):
        """Automatically prompt the user to connect CSP companion once per session
        when CSP is active/detected and no saved companion session exists."""
        if os.environ.get("PYTEST_CURRENT_TEST") or _defer_setup_prompt(self):
            return
        cfg = getattr(self, "cfg", None) or {}
        if not bool(cfg.get("companionAutoPrompt", True)):
            return
        if getattr(self, "_user_hidden", False):
            return
        picker = mounted(self, 'picker_overlay')
        if picker is not None and getattr(picker, "is_active", False):
            return
        if getattr(self, "_csp_companion_prompted", False):
            return
        sync_thread = getattr(self, "sync_thread", None)
        if sync_thread is None:
            return
        c = getattr(sync_thread, "companion_sync", None)
        if c is None:
            return
        has_session = getattr(c, "has_session", None) or getattr(c, "_has_session", None)
        has_session_val = bool(has_session()) if callable(has_session) else False
        connected = bool(getattr(c, "_connected", False))
        if connected or has_session_val:
            return
        if require_csp_running:
            if not is_csp_running():
                return
            if bool(cfg.get("onlyShowInCsp", False)) and not self._is_csp_or_self_foreground():
                return
        self._csp_companion_prompted = True

        def _invoke_setup() -> None:
            try:
                self._setup_companion_connection(reconnect_mode=False, auto_prompt=True)
            except TypeError:
                self._setup_companion_connection()

        QTimer.singleShot(400, _invoke_setup)

    def maybe_prompt_photocraft_bridge(self):
        """One-time friendly setup prompt when PhotoCraft is running without its
        local control bridge enabled yet."""
        if os.environ.get("PYTEST_CURRENT_TEST") or _defer_setup_prompt(self):
            return
        if getattr(self, "_photocraft_bridge_prompted", False):
            return
        sync_thread = getattr(self, "sync_thread", None)
        if sync_thread is None:
            return
        pc = getattr(sync_thread, "photocraft_sync", None)
        if pc is None:
            return
        try:
            st = pc.status_lite()
        except Exception:
            return
        if st.get("connected") or not st.get("running"):
            return
        state = st.get("bridgeState", "")
        if state not in ("bridge_disabled", "control_refused", "awaiting_restart"):
            return
        self._photocraft_bridge_prompted = True
        QTimer.singleShot(300, self._show_photocraft_bridge_prompt)

    def _show_photocraft_bridge_prompt(self):
        from PyQt6.QtWidgets import QMessageBox
        sync_thread = getattr(self, "sync_thread", None)
        pc = getattr(sync_thread, "photocraft_sync", None) if sync_thread is not None else None
        if pc is None:
            return
        try:
            st = pc.status_lite()
        except Exception:
            return
        if st.get("connected") or not st.get("running"):
            return
        state = st.get("bridgeState", "")
        if state not in ("bridge_disabled", "control_refused", "awaiting_restart"):
            return

        box = QMessageBox(self)
        box.setWindowTitle(i18n.tr("PhotoCraft 同步"))
        box.setIcon(QMessageBox.Icon.Information)
        if state == "awaiting_restart":
            box.setText(i18n.tr(
                "已为 PhotoCraft 配置本地控制通道，重启 PhotoCraft 后即可双向同步前景 / 背景色。\n\n"
                "重启时会先发送正常关闭请求，如有未保存的文档 PhotoCraft 会弹出保存提示。\n"
                "是否现在重启 PhotoCraft？"
            ))
            btn_restart = box.addButton(i18n.tr("重启 PhotoCraft"), QMessageBox.ButtonRole.AcceptRole)
            btn_enable_only = None
            box.addButton(i18n.tr("稍后手动重启"), QMessageBox.ButtonRole.RejectRole)
        else:
            box.setText(i18n.tr(
                "检测到 PhotoCraft 正在运行，但尚未启用本地控制通道（config.toml 中的 connectAgents）。\n\n"
                "是否由 Colorink 自动写入配置并重启 PhotoCraft，开启前景 / 背景色双向同步？\n"
                "（重启时会发送正常关闭请求，PhotoCraft 会提示保存未保存的文档。）"
            ))
            btn_restart = box.addButton(i18n.tr("启用并重启 PhotoCraft"), QMessageBox.ButtonRole.AcceptRole)
            btn_enable_only = box.addButton(i18n.tr("仅启用配置"), QMessageBox.ButtonRole.ActionRole)
            box.addButton(i18n.tr("取消"), QMessageBox.ButtonRole.RejectRole)

        box.exec()
        clicked = box.clickedButton()
        if clicked is None:
            return
        if clicked == btn_enable_only:
            ok, info = pc.enable_bridge()
            if not ok:
                QMessageBox.warning(
                    self, i18n.tr("PhotoCraft 同步"),
                    i18n.tr("写入 PhotoCraft 配置失败：{e}", e=info),
                )
            if mounted(self, 'settings_sidebar') is not None:
                refresh = getattr(self.settings_sidebar, "_refresh_photocraft_bridge_status", None)
                if callable(refresh):
                    refresh()
            return
        if clicked == btn_restart:
            if state != "awaiting_restart":
                ok, info = pc.enable_bridge()
                if not ok:
                    QMessageBox.warning(
                        self, i18n.tr("PhotoCraft 同步"),
                        i18n.tr("写入 PhotoCraft 配置失败：{e}", e=info),
                    )
                    return
            sidebar = mounted(self, 'settings_sidebar')
            restart_fn = getattr(sidebar, "_restart_photocraft_process", None) if sidebar is not None else None
            if callable(restart_fn):
                restart_fn(confirm=False)
            else:
                self._restart_photocraft_fallback(pc)

    def _restart_photocraft_fallback(self, pc):
        """Gracefully close and relaunch PhotoCraft off the Qt UI thread."""
        import threading

        if getattr(self, "_photocraft_restarting", False):
            return
        self._photocraft_restarting = True

        def _worker():
            import subprocess
            from core.photocraft_color_sync import (
                detect_photocraft_instances,
                graceful_close_photocraft,
            )

            status = "done"
            err_msg = ""
            try:
                instances = detect_photocraft_instances()
                if not instances:
                    return
                target = instances[0]
                res = graceful_close_photocraft(target.pid, timeout=8.0)
                if res == "cancelled_or_timeout":
                    status = "timeout"
                    return
                # Re-assert connectAgents = true after clean exit to avoid shutdown-save race
                pc.enable_bridge()
                if target.exe_path:
                    try:
                        subprocess.Popen([target.exe_path])
                    except OSError as exc:
                        status = "error"
                        err_msg = str(exc)
                        return
            finally:
                def _finish(st_code=status, err=err_msg):
                    self._photocraft_restarting = False
                    if st_code == "timeout":
                        from PyQt6.QtWidgets import QMessageBox
                        QMessageBox.information(
                            self, i18n.tr("重启 PhotoCraft"),
                            i18n.tr("PhotoCraft 尚未关闭（可能正在等待保存文档）。请保存并手动重启 PhotoCraft，配置已生效。"),
                        )
                        return
                    if st_code == "error":
                        from PyQt6.QtWidgets import QMessageBox
                        QMessageBox.warning(
                            self, i18n.tr("重启 PhotoCraft"),
                            i18n.tr("启动失败：{e}", e=err),
                        )
                        return
                    st = getattr(self, "sync_thread", None)
                    if st is not None and hasattr(st, "reset_photocraft_reconnect_state"):
                        QTimer.singleShot(2500, st.reset_photocraft_reconnect_state)

                try:
                    QTimer.singleShot(0, _finish)
                except Exception:
                    self._photocraft_restarting = False

        threading.Thread(
            target=_worker, name="colorink-photocraft-restart", daemon=True
        ).start()

    def _resolve_sync_source(self, software_mode=None):
        """Return coordinates supported by the destination application.

        SAI's picker can represent native VHSV even when the RGB is clipped.
        Other backends still receive float RGB for this space.
        """
        src = self._source_space
        vals = self._source_values
        if not src or not vals:
            return (None, None)
        if src in ("rgb", "cmyk", "hsv", "hls"):
            return (src, vals)
        if software_mode is None:
            software_mode = getattr(getattr(self, "sync_thread", None), "software_mode", None)
        if src == "vhsv" and software_mode == "sai":
            return (src, vals)
        # Fallback: convert non-SPACE_ORDER sources to float RGB
        try:
            if src == "vhsv":
                r, g, b = vhsv_to_rgb(vals["h"], vals["s"], vals["v"])
            elif src == "lab":
                r, g, b = lab_to_rgb(vals["l"], vals["a"], vals["b"])
            elif src == "oklab":
                r, g, b = oklab_to_rgb(vals["L"], vals["a"], vals["b"], snap_gray=False)
            elif src == "oklch":
                r, g, b = oklch_to_rgb(vals["L"], vals["C"], vals["h"])
            else:
                return (None, None)
            rgb = {"r": max(0.0, min(255.0, r)),
                   "g": max(0.0, min(255.0, g)),
                   "b": max(0.0, min(255.0, b))}
            return ("rgb", rgb)
        except Exception:
            return (None, None)

    def _resolve_active_hsv_for_sync(self, r, g, b):
        """Return the HSV that actually describes the active colour.

        ``update_ui_colors`` deliberately skips the hidden colour wheel, so
        the wheel's cached h/s/v go stale as soon as the pane is hidden (or
        disabled).  The unified :class:`ColorState` is the source of truth, so
        use its HSV when it still matches the RGB being pushed; otherwise
        derive HSV from the RGB and re-attach the remembered hue for
        achromatic colours (grayscale must keep its hue instead of snapping
        to 0).
        """
        state = getattr(self, "color_state", None)
        color = getattr(state, "current", None)
        target = (int(round(r)), int(round(g)), int(round(b)))
        if color is not None:
            try:
                if tuple(color.rgb) == target:
                    from ui.window.color_updates import display_hsv
                    return display_hsv(self, color)
            except (TypeError, ValueError, AttributeError):
                pass
        h, s, v = rgb_to_hsv(r, g, b)
        hue_memory = getattr(state, "_hue_hsv", None)
        if s == 0 and hue_memory is not None:
            h = hue_memory
        return (float(h), float(s), float(v))

    def _push_color_to_sync(self, r, g, b, source, hsv):
        """Push a color to the drawing software after a non-sync change.

        Skipped when the change originated from sync itself (to avoid an
        echo loop) or when a slider is still being dragged (the final push
        happens on release in on_interaction_finished).
        """
        if getattr(self, "_suppress_external_slot_push", False):
            return
        if source == "sync" or not hasattr(self, 'sync_thread') or not self.sync_thread.isRunning():
            return
        is_dragging = False
        if source.startswith("sliders_"):
            for chan, (slider, _) in self.slider_widgets.items():
                if slider.isSliderDown():
                    is_dragging = True
                    break
        elif source == "wheel":
            wheel = getattr(self, "color_wheel", None)
            if wheel is not None and getattr(wheel, "dragging", None):
                is_dragging = True
            if not is_dragging:
                for p in (getattr(self, "wheel_panels", None) or {}).values():
                    w = getattr(p, "wheel", None)
                    if w is not None and getattr(w, "dragging", None):
                        is_dragging = True
                        break
        elif source == "lab":
            lab = getattr(self, "lab_square", None)
            if lab is not None and getattr(lab, "dragging", False):
                is_dragging = True
            lab_s = getattr(self, "lab_slider", None)
            if lab_s is not None and getattr(lab_s, "dragging", False):
                is_dragging = True
            if not is_dragging and standalone_lab_drags(self):
                is_dragging = True
        if is_dragging:
            return
        hsv_ov = None
        if self.sync_thread.software_mode == 'companion':
            _U32 = 4294967295
            if hsv is not None and len(hsv) == 3:
                hsv_ov = (round(hsv[0]/360*_U32),
                          round(hsv[1]/100*_U32),
                          round(hsv[2]/100*_U32))
            else:
                h_act, s_act, v_act = self._resolve_active_hsv_for_sync(r, g, b)
                hsv_ov = (round(h_act/360*_U32),
                          round(s_act/100*_U32),
                          round(v_act/100*_U32))
        src_sp, src_v = self._resolve_sync_source()
        color_index = 0 if self.active_slot == "fg" else 1
        # A transparent active slot must keep the transparent semantics when
        # a slot-change re-pushes its color (e.g. switching to a transparent
        # fg slot must not overwrite CSP's transparent state with the RGB).
        is_transparent = (
            self._fg_transparent if color_index == 0 else self._bg_transparent
        )
        if source == "slot_change":
            try:
                self.sync_thread.write_color(
                    r, g, b, hsv_u32=hsv_ov,
                    source_space=src_sp, source_values=src_v,
                    transparent=is_transparent,
                    color_index=color_index,
                    slot_change=True,
                )
                return
            except TypeError:
                pass
        self.sync_thread.write_color(r, g, b, hsv_u32=hsv_ov,
                                     source_space=src_sp, source_values=src_v,
                                     transparent=is_transparent,
                                     color_index=color_index)

    def _get_hsv_u32_for_sync(self, slot_index: int = 0):
        """Compute u32 scaled HSV for companion/CSP synchronization."""
        _U32 = 4294967295
        try:
            active_idx = 0 if getattr(self, "active_slot", "fg") == "fg" else 1
            state = getattr(self, "color_state", None)
            if slot_index == active_idx:
                # The unified colour model is authoritative while the wheel
                # is hidden: its cached h/s/v are stale then.
                color = getattr(state, "current", None)
                if color is not None:
                    h, s, v = self._resolve_active_hsv_for_sync(*color.rgb)
                    return (round(h / 360.0 * _U32),
                            round(s / 100.0 * _U32),
                            round(v / 100.0 * _U32))
                wheel = getattr(self, "color_wheel", None)
                is_visible = getattr(wheel, "isVisible", None)
                if (wheel is not None
                        and (bool(is_visible()) if callable(is_visible) else True)
                        and getattr(wheel, "wheel_mode", None) != "vhsv-square"):
                    return (round(wheel.h / 360.0 * _U32),
                            round(wheel.s / 100.0 * _U32),
                            round(wheel.v / 100.0 * _U32))
            pbox = getattr(self, "preview_box", None)
            col = getattr(pbox, "fg_color" if slot_index == 0 else "bg_color", None)
            if col is not None and col.isValid():
                h, s, v, _ = col.getHsv()
                if h < 0:
                    h = 0
                # QColor drops hue at zero saturation; restore the remembered
                # hue so grayscale does not reset to red.
                hue_memory = getattr(state, "_hue_hsv", None)
                if s == 0 and hue_memory is not None:
                    h = round(float(hue_memory))
                return (round(h / 360.0 * _U32),
                        round((s / 255.0) * _U32),
                        round((v / 255.0) * _U32))
        except Exception:
            pass
        return None

    @editable
    def switch_sync_software_mode(self, new_mode: str):
        """Switch active software sync channel and immediately synchronize
        Colorink's current palette state (both slots) to the new software.

        This prevents the newly focused software's stale colors from overwriting
        Colorink's active colors ("切到ps把颜色切回去") and ensures the new
        software receives the palette colors with zero delay.
        """
        sync_thread = getattr(self, "sync_thread", None)
        if sync_thread is None:
            return
        from core.config import normalize_app_appearance_id

        norm = normalize_app_appearance_id(new_mode)
        if norm is not None:
            self._active_theme_app = norm
            self._pending_theme_app = None
            timer = getattr(self, "_theme_switch_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
        if getattr(sync_thread, "software_mode", None) == new_mode:
            return

        active_slot = getattr(self, "active_slot", "fg")
        active_idx = 0 if active_slot == "fg" else 1

        pbox = getattr(self, "preview_box", None)
        fg_col = getattr(pbox, "fg_color", None)
        bg_col = getattr(pbox, "bg_color", None)

        fg_rgb = (fg_col.red(), fg_col.green(), fg_col.blue()) if (fg_col and fg_col.isValid()) else getattr(self, "current_rgb", (255, 255, 255))
        bg_rgb = (bg_col.red(), bg_col.green(), bg_col.blue()) if (bg_col and bg_col.isValid()) else (255, 255, 255)

        src_sp, src_v = self._resolve_sync_source(new_mode)
        get_hsv = getattr(self, "_get_hsv_u32_for_sync", None)
        hsv_0 = get_hsv(0) if callable(get_hsv) else None
        hsv_1 = get_hsv(1) if callable(get_hsv) else None

        palette = {
            0: {
                "rgb": fg_rgb,
                "transparent": bool(getattr(self, "_fg_transparent", False)),
                "source_space": src_sp if active_idx == 0 else getattr(self, "_fg_source_space", "rgb"),
                "source_values": src_v if active_idx == 0 else getattr(self, "_fg_source_values", None),
                "hsv_u32": hsv_0,
            },
            1: {
                "rgb": bg_rgb,
                "transparent": bool(getattr(self, "_bg_transparent", False)),
                "source_space": src_sp if active_idx == 1 else getattr(self, "_bg_source_space", "rgb"),
                "source_values": src_v if active_idx == 1 else getattr(self, "_bg_source_values", None),
                "hsv_u32": hsv_1,
            },
            "active_slot": active_idx,
        }

        try:
            sync_thread.set_software_mode(new_mode, initial_palette=palette)
        except TypeError:
            sync_thread.set_software_mode(new_mode)

        # Re-resolve the chrome after an app switch. With per-app appearance
        # enabled this applies the new app's overrides; otherwise the resolver
        # is a no-op whenever the style fingerprint still matches (the old
        # "only when ui-theme is auto" guard is subsumed by that check).
        refresh = getattr(self, "refresh_effective_appearance", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass
        else:
            apply_style = getattr(self, "apply_style", None)
            if callable(apply_style):
                try:
                    apply_style()
                except Exception:
                    pass
