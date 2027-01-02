"""System-tray, window-visibility and app-lifecycle concerns for MainWindow."""

from ui.lazy_views import mounted
import os
import sys
import time

from ui.window.exit_state import editable
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QStyle, QSystemTrayIcon

from core import autostart, config, global_hotkeys, i18n
from ui.window.placements import undocked_width


def _can_wait_for_drawing_app(cfg):
    from core import drawing_startup

    return (autostart.is_autostart_supported()
            and drawing_startup.startup_mode(cfg) == "drawing"
            and not autostart.is_autostart_blocked_by_windows())


def _pen_notice_text(notice):
    if notice.driver_ink is None:
        return (
            i18n.tr("请核对 {product} 的压感设置", product=notice.product),
            i18n.tr("PS 已配置为 WinTab。未能确认数位板驱动的 Windows Ink 设置，请在驱动中核对。"),
        )
    title = i18n.tr("{product} 压感设置可能不匹配", product=notice.product)
    if notice.ps_ink:
        return title, i18n.tr("PS 已配置为 Windows Ink，数位板驱动配置中关闭了 Windows Ink。")
    return title, i18n.tr("PS 已配置为 WinTab，数位板驱动配置中开启了 Windows Ink。")


class TrayMixin:
    # Cross-thread result channel for the startup update check: emitted from
    # the worker thread, delivered on the GUI thread (AutoConnection).
    silent_update_result = pyqtSignal(dict)
    pen_notice_result = pyqtSignal(int, object)

    def init_tray(self):
        """Setup system tray icon with context menu for minimized window access."""
        # Missing geometry fields and DPI normalization are not user edits.
        if config.queued_writes_enabled():
            self._initial_geometry = self._geometry_document()
        self.silent_update_result.connect(self._on_silent_update_result)
        self.tray_icon = QSystemTrayIcon(self)
        icon_path = os.path.join("icons", "icon.ico")
        if os.path.exists(icon_path):
            self.tray_icon.setIcon(QIcon(icon_path))
        else:
            _style = QApplication.style()
            if _style is not None:
                self.tray_icon.setIcon(_style.standardIcon(QStyle.StandardPixmap.SP_ComputerIcon))

        self.tray_icon.setToolTip("Colorink")

        self._pending_tray_action = None
        self._pen_notice = None
        self._pen_pid = None
        self._build_tray_menu()
        self.tray_icon.activated.connect(self.on_tray_activated)
        self.tray_icon.messageClicked.connect(self._on_tray_message_clicked)
        self.tray_icon.show()
        if sys.platform == 'win32':
            self.pen_notice_result.connect(self._receive_pen_notice, Qt.ConnectionType.QueuedConnection)
            self._pen_notice_seen = set()
            self._pen_notice_timer = QTimer(self)
            self._pen_notice_timer.timeout.connect(self._check_pen_notice)
            self._pen_notice_timer.start(8000)

    def _build_tray_menu(self):
        """(Re)build the tray context menu in the active language.

        The menu must be parented and kept referenced: QSystemTrayIcon does
        NOT take ownership of the context menu, so a bare local QMenu would
        be destroyed right after this method returns and the tray icon would
        hold a dangling pointer (right-click crash / empty menu).
        """
        old_menu = getattr(self, "tray_menu", None)
        if old_menu is not None:
            try:
                old_menu.deleteLater()
            except Exception:
                pass

        tray_menu = QMenu(self)

        show_action = QAction(i18n.tr("显示/隐藏"), tray_menu)
        show_action.triggered.connect(self.toggle_visibility)
        tray_menu.addAction(show_action)

        title_action = QAction(i18n.tr("显示标题栏"), tray_menu)
        title_action.setCheckable(True)
        title_action.setChecked(self.cfg.get("showTitleBar", True))
        title_action.triggered.connect(self.set_title_bar_visible)
        tray_menu.addAction(title_action)
        self.tray_title_action = title_action

        border_action = QAction(i18n.tr("显示窗口边框"), tray_menu)
        border_action.setCheckable(True)
        border_action.setChecked(self.cfg.get("showWindowBorder", True))
        border_action.triggered.connect(self.set_window_border_visible)
        tray_menu.addAction(border_action)
        self.tray_border_action = border_action

        tray_menu.addSeparator()

        toggle_quick_picker = getattr(self, "toggle_inspection_quick_picker", None)
        if callable(toggle_quick_picker):
            quick_picker_action = QAction(i18n.tr("打开检视快选盘..."), tray_menu)
            quick_picker_action.triggered.connect(
                lambda _checked=False, fn=toggle_quick_picker: fn()
            )
            tray_menu.addAction(quick_picker_action)
            self.tray_inspection_picker_action = quick_picker_action

        region_toggle_action = QAction(i18n.tr("切换区域灰度滤镜"), tray_menu)
        region_toggle_action.triggered.connect(self.toggle_region_grayscale)
        tray_menu.addAction(region_toggle_action)
        self.tray_region_grayscale_action = region_toggle_action

        region_select_action = QAction(i18n.tr("框选灰度区域..."), tray_menu)
        region_select_action.triggered.connect(self.start_select_grayscale_region)
        tray_menu.addAction(region_select_action)
        self.tray_select_region_action = region_select_action

        region_reset_action = QAction(i18n.tr("重置灰度区域为最大化"), tray_menu)
        region_reset_action.triggered.connect(self.reset_grayscale_region_to_maximized)
        tray_menu.addAction(region_reset_action)
        self.tray_reset_region_action = region_reset_action

        open_extractor = getattr(self, "open_palette_extractor", None)
        if callable(open_extractor):
            extract_action = QAction(i18n.tr("从图片 / 剪贴板提取色板..."), tray_menu)
            extract_action.triggered.connect(
                lambda _checked=False, fn=open_extractor: fn()
            )
            tray_menu.addAction(extract_action)
            self.tray_palette_extractor_action = extract_action

        tray_menu.addSeparator()

        self._pen_notice_action = QAction(i18n.tr("Photoshop 压感设置建议…"), tray_menu)
        self._pen_notice_action.setVisible(bool(getattr(self, '_pen_notice', None)))
        self._pen_notice_action.triggered.connect(self._show_pen_advice)
        tray_menu.addAction(self._pen_notice_action)

        workspace_action = QAction(i18n.tr("编辑工作区"), tray_menu)
        workspace_action.triggered.connect(lambda: self.open_workspace())
        tray_menu.addAction(workspace_action)

        settings_action = QAction(i18n.tr("打开设置"), tray_menu)
        settings_action.triggered.connect(self.toggle_settings_sidebar)
        tray_menu.addAction(settings_action)

        self.tray_companion_action = QAction(i18n.tr("重新连接 CSP 智能手机"), tray_menu)
        self.tray_companion_action.triggered.connect(self._on_tray_companion_connect)
        self.tray_companion_action.setVisible(False)
        tray_menu.addAction(self.tray_companion_action)

        tray_menu.addSeparator()

        self.tray_full_quit_action = QAction(i18n.tr("完全退出（暂停联动）"), tray_menu)
        self.tray_full_quit_action.triggered.connect(self._finish_quit)
        tray_menu.addAction(self.tray_full_quit_action)
        tray_menu.aboutToShow.connect(self._on_tray_menu_about_to_show)
        self._refresh_tray_quit_actions()

        quit_action = QAction(i18n.tr("退出"), tray_menu)
        quit_action.triggered.connect(self.close_application)
        tray_menu.addAction(quit_action)

        self.tray_menu = tray_menu
        self.tray_icon.setContextMenu(tray_menu)

    def _on_tray_menu_about_to_show(self):
        self._refresh_tray_quit_actions()
        self._refresh_tray_companion_action()
        dismiss = getattr(self, "dismiss_active_popup", None)
        if callable(dismiss):
            dismiss(restore_pos=True, force_dispose_shield=True)
        else:
            dispose = getattr(self, "_dispose_lingering_popup_shields", None)
            if callable(dispose):
                dispose()
        try:
            from core.foreground import focus_guard
            focus_guard.clear()
        except Exception:
            pass

    @staticmethod
    def _companion_has_session(companion) -> bool:
        if companion is None:
            return False
        has_fn = getattr(companion, "has_session", None) or getattr(companion, "_has_session", None)
        return bool(has_fn()) if callable(has_fn) else False

    def _refresh_tray_companion_action(self):
        action = getattr(self, "tray_companion_action", None)
        if action is None:
            return
        sync_thread = getattr(self, "sync_thread", None)
        c = getattr(sync_thread, "companion_sync", None) if sync_thread is not None else None
        if c is None or getattr(c, "_connected", False):
            action.setVisible(False)
            return
        has_sess = self._companion_has_session(c)
        cfg_mode = (getattr(self, "cfg", None) or {}).get("syncSoftware", "auto")
        active_mode = getattr(sync_thread, "software_mode", None)
        show_action = has_sess or cfg_mode == "companion" or active_mode == "companion"
        action.setText(
            i18n.tr("重新连接 CSP 智能手机") if has_sess else i18n.tr("连接 CSP 智能手机")
        )
        action.setVisible(bool(show_action))

    @editable
    def _on_tray_companion_connect(self):
        sync_thread = getattr(self, "sync_thread", None)
        c = getattr(sync_thread, "companion_sync", None) if sync_thread is not None else None
        has_sess = self._companion_has_session(c)
        setup_fn = getattr(self, "_setup_companion_connection", None)
        if callable(setup_fn):
            try:
                setup_fn(reconnect_mode=has_sess, auto_prompt=False)
            except TypeError:
                setup_fn()

    def _refresh_tray_quit_actions(self):
        self.tray_full_quit_action.setVisible(_can_wait_for_drawing_app(self.cfg))

    @editable
    def close_application(self):
        """Both the title bar and ordinary tray Quit honor drawing startup."""
        if _can_wait_for_drawing_app(self.cfg):
            self.exit_and_wait_for_drawing_app()
        else:
            self._finish_quit()

    @editable
    def exit_and_wait_for_drawing_app(self):
        """Shared by the tray and the opt-in action in Settings."""
        from core import drawing_startup, watcher_handoff

        if getattr(self, "_watcher_handoff", None):
            return
        if _can_wait_for_drawing_app(self.cfg):
            from ui.window.exit_state import prepare_exit, cancel_exit
            try:
                prepare_exit(self)
            except Exception as exc:
                QMessageBox.warning(self, 'Colorink', i18n.tr('保存失败：{detail}', detail=exc))
                return
            if not _can_wait_for_drawing_app(self.cfg):
                # An in-flight reset may have removed the drawing targets.
                cancel_exit(self)
                self._warn_handoff_failed()
                return
            try:
                self._watcher_handoff = watcher_handoff.WatcherHandoff()
            except (drawing_startup.StartupError, OSError):
                cancel_exit(self)
            else:
                self._watcher_targets = list(self.cfg["drawingStartupPaths"])
                self._watcher_timer = QTimer(self)
                self._watcher_timer.timeout.connect(self._poll_watcher_handoff)
                self._watcher_timer.start(50)
                return
        self._warn_handoff_failed()

    def _poll_watcher_handoff(self):
        pending = getattr(self, "_watcher_handoff", None)
        if pending is None:
            return
        ready = pending.poll()
        if self._watcher_targets != self.cfg.get("drawingStartupPaths"):
            ready = False
        if ready is None:
            return
        if ready and not _can_wait_for_drawing_app(self.cfg):
            ready = False
        self._finish_watcher_handoff(ready)
        if ready:
            self._finish_quit(prepared=True)
        else:
            self._warn_handoff_failed()

    def _finish_watcher_handoff(self, ready):
        self._watcher_timer.stop()
        self._watcher_timer.deleteLater()
        pending, self._watcher_handoff = self._watcher_handoff, None
        self._watcher_targets = None
        pending.finish(ready)
        if not ready:
            from ui.window.exit_state import cancel_exit
            cancel_exit(self)

    def _warn_handoff_failed(self):
        QMessageBox.warning(
            self, "Colorink",
            i18n.tr("助手未能启动，Colorink 将继续运行。请检查「随绘画软件启动」设置，或在托盘菜单中选择「完全退出（暂停联动）」。"),
        )

    def retranslate(self):
        """Re-apply the active language to tray + settings window chrome."""
        if hasattr(self, "tray_icon") and self.tray_icon is not None:
            self._build_tray_menu()
        if hasattr(self, "title_bar"):
            self.title_bar.retranslate_workspace()
        if hasattr(self, "btn_sv_lock"):
            self._update_sv_lock_button()
        sw = getattr(self, "settings_window", None)
        if sw is not None and hasattr(sw, "_title_bar"):
            sw._title_bar._label.setText(i18n.tr("设置"))
        iter_ro = getattr(self, "_iter_readouts", None)
        if callable(iter_ro):
            for ro in iter_ro():
                retranslate = getattr(ro, "retranslate", None)
                if callable(retranslate):
                    retranslate()

    @editable
    def on_tray_activated(self, reason):
        """Handle tray icon click.

        On Windows a double-click delivers ``Trigger`` first, then
        ``DoubleClick`` — toggling on both would cancel out (visible flash,
        no net effect). Trigger toggles; the DoubleClick that follows it
        force-shows, so a double-click always ends with the panel visible.
        """
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_visibility()
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            # Trigger already toggled once above. If the panel ended up
            # visible, a double-click means "take me straight to settings" —
            # a left-button-only escape hatch for when right-click menus are
            # occupied; otherwise force-show as before.
            self._user_hidden = False
            if self.isVisible():
                self.toggle_settings_sidebar()
            elif self.follow_mouse_active:
                self.show_window_at_cursor()
            else:
                self.show()
                self.raise_()

    def _pen_target(self):
        thread = getattr(self, 'sync_thread', None)
        if (getattr(self, '_sync_status', None) == ('ps', True)
                and getattr(thread, 'software_mode', None) == 'ps'):
            return getattr(getattr(thread, 'ps_sync', None), 'pid', None)
        return None

    def _check_pen_notice(self):
        # Only sample the connected PID here. Never read profiles on the UI
        # thread, during wheel release, or inside the colour sync worker.
        pid = self._pen_target()
        if pid != getattr(self, '_pen_pid', None):
            self._pen_notice = None
            self._pen_notice_action.setVisible(False)
            self._pen_pid = pid
            self._pen_next_check = 0
        if not pid or getattr(self, '_pen_busy', False) or time.monotonic() < self._pen_next_check:
            return
        import threading
        from core.photoshop_pen_notice import check_pen_settings

        def run():
            try:
                notice = check_pen_settings(pid)
            except Exception:
                # Optional diagnostic; driver and process queries may fail.
                notice = None
            try:
                self.pen_notice_result.emit(pid, notice)
            except RuntimeError:
                pass  # Window destroyed while the check was running.

        self._pen_busy = True
        self._pen_next_check = time.monotonic() + 60
        try:
            threading.Thread(target=run, name='colorink-pen-settings', daemon=True).start()
        except RuntimeError:
            self._pen_busy = False

    def _receive_pen_notice(self, pid, notice):
        self._pen_busy = False
        if pid != self._pen_target() or pid != self._pen_pid:
            return
        self._pen_notice = notice
        self._pen_notice_action.setVisible(bool(notice))
        if (not notice or notice.product in self._pen_notice_seen
                or getattr(self, '_pending_tray_action', None)
                or not QSystemTrayIcon.supportsMessages()):
            return
        self._pen_notice_seen.add(notice.product)
        title, summary = _pen_notice_text(notice)
        self.tray_icon.showMessage(
            title, summary + " " + i18n.tr("压感正常可忽略。右键 Colorink 托盘图标查看「Photoshop 压感设置建议」。"),
            QSystemTrayIcon.MessageIcon.Information, 10000,
        )

    def _show_pen_advice(self):
        # The dialog is only opened by a deliberate tray-menu click.
        notice = self._pen_notice
        if not notice or self._pen_pid != self._pen_target():
            return
        title, summary = _pen_notice_text(notice)
        lines = [summary, i18n.tr("压感正常无需修改。若首笔无压感或无法落笔，请先保存作品，优先检查 PS 专属的驱动设置。")]
        if notice.ps_ink:
            lines.append(i18n.tr("在数位板驱动中为 {product} 开启 Windows Ink，再重启 PS 测试。", product=notice.product))
        else:
            lines.extend([
                i18n.tr("保留 WinTab 时，在数位板驱动中为 {product} 关闭 Windows Ink，再重启 PS 测试。", product=notice.product),
                i18n.tr("若改用 Windows Ink，请在驱动中开启该选项。退出 PS，备份该版本的 PSUserConfig.txt，仅移除 UseSystemStylus 0 这一行，再重启 PS 测试。"),
            ])
        lines.append(i18n.tr("Colorink 未修改任何设置。若无改善，请恢复原设置。"))
        QMessageBox.information(self, title, '\n\n'.join(lines))

    def _check_updates_silently(self):
        """Background update check on startup; notify via tray, never a modal."""
        if self._startup_update_checked:
            return
        self._startup_update_checked = True
        if not self.cfg.get("checkUpdatesOnStartup", True):
            return
        import threading as _threading
        from core import updater as _updater

        def _run():
            result = _updater.check_for_update()
            # Marshal the result back onto the GUI thread. A queued signal on
            # this GUI-thread object works from any thread; QTimer.singleShot
            # from a bare Python thread would never fire (no event loop there).
            self.silent_update_result.emit(result)

        _threading.Thread(
            target=_run, daemon=True, name="colorink-update-check"
        ).start()

    @editable
    def _on_silent_update_result(self, result):
        """Show a tray notification when a newer release exists."""
        if "error" in result or not result.get("has_update"):
            return
        latest = result.get("latest_version", "")
        if latest and latest == self.cfg.get("skippedUpdateVersion", ""):
            return  # User already declined this exact version — don't nag.
        self._pending_update = result
        self._pending_tray_action = "update"
        if (hasattr(self, "tray_icon")
                and QSystemTrayIcon.isSystemTrayAvailable()):
            self.tray_icon.showMessage(
                i18n.tr("Colorink 更新"),
                i18n.tr("发现新版本 {latest}，点击查看下载", latest=latest),
                QSystemTrayIcon.MessageIcon.Information,
                10000,
            )

    def _on_tray_companion_reconnect(self):
        """Open CSP Companion setup/reconnect dialog from the tray menu."""
        self._on_tray_companion_connect()

    @editable
    def _on_tray_message_clicked(self):
        """Dispatch tray balloon clicks between companion reconnect & update."""
        action = getattr(self, "_pending_tray_action", None)
        self._pending_tray_action = None
        if action == "companion_reconnect":
            self._on_tray_companion_reconnect()
        elif action == "update":
            self._open_pending_update()

    def _open_pending_update(self):
        """Handle a tray-message click: reuse the in-app download flow."""
        result = getattr(self, "_pending_update", None)
        if not result:
            return
        self._pending_update = None
        sidebar = getattr(self, 'settings_sidebar', None)
        if sidebar is not None and hasattr(sidebar, "prompt_update"):
            self._show_settings_window()
            sidebar.prompt_update(result)
            return
        import webbrowser as _wb
        _wb.open(result.get("release_url") or "https://github.com/yuebai777/colorink")

    def _hide_main_to_tray(self):
        self._user_hidden = True
        active = getattr(self, "_active_popup", None)
        if active is not None and active.window is self:
            self.dismiss_active_popup()
        else:
            self.hide()

    @editable
    def toggle_visibility(self):
        """Toggle window visibility — same logic as hotkey hide/show."""
        minimized = callable(getattr(self, "isMinimized", None)) and self.isMinimized()
        if self.isVisible() and not minimized:
            self._hide_main_to_tray()
        elif self.follow_mouse_active:
            self.show_window_at_cursor()
        else:
            active = getattr(self, "_active_popup", None)
            if active is not None and active.window is self:
                self.dismiss_active_popup()
            self._user_hidden = False
            if minimized:
                self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
            self.show()
            self.raise_()

    @editable
    def set_title_bar_visible(self, visible: bool):
        """Show or hide the title bar and keep the top border aligned."""
        visible = bool(visible)
        if self.title_bar.isVisible() != visible:
            self.cfg["showTitleBar"] = visible
            config.save_hotkey_config(self.cfg)
            self.title_bar.setVisible(visible)
            guard = getattr(self, "_sync_empty_main_window_guard", None)
            if callable(guard):
                guard()
            apply_style = getattr(self, "apply_style", None)
            if callable(apply_style):
                apply_style()
            self.update_geometries()
            self._adjust_content_height()
        if hasattr(self, "tray_title_action"):
            self.tray_title_action.setChecked(visible)
        sidebar = mounted(self, 'settings_sidebar')
        cb = mounted(sidebar, "cb_show_title_bar")
        if cb is not None:
            cb.blockSignals(True)
            cb.setChecked(visible)
            cb.blockSignals(False)

    @editable
    def set_window_border_visible(self, visible: bool):
        """Show or hide the outer window border and re-adapt title/frame margins."""
        visible = bool(visible)
        if bool(self.cfg.get("showWindowBorder", True)) != visible:
            self.cfg["showWindowBorder"] = visible
            config.save_hotkey_config(self.cfg)
            apply_theme = getattr(self, "apply_theme", None)
            if callable(apply_theme):
                apply_theme()
            else:
                self.update_geometries()
            self._adjust_content_height()
        if hasattr(self, "tray_border_action"):
            self.tray_border_action.setChecked(visible)
        sidebar = mounted(self, 'settings_sidebar')
        cb = mounted(sidebar, "cb_show_window_border")
        if cb is not None:
            cb.blockSignals(True)
            cb.setChecked(visible)
            cb.blockSignals(False)

    def toggle_title_bar(self):
        self.set_title_bar_visible(not self.title_bar.isVisible())

    def closeEvent(self, event):
        """Override: hide to tray instead of closing the application."""
        self._hide_main_to_tray()
        event.ignore()

    def save_window_geometry(self):
        """Persist current window geometry, normalized to 1x DPI."""
        cfg = TrayMixin._geometry_document(self)
        initial = getattr(self, '_initial_geometry', None)
        # Automatic height can settle after show(). Only manual height is an
        # independent edit; always persist the full rect on a real change.
        if initial is not None and not getattr(self, '_manual_height_override', False):
            initial = dict(initial, height=cfg['height'])
        if cfg != initial:
            config.save_window_config(cfg)
            # Submission is not a receipt. From here the writer owns equality
            # and retries, including a second exit after a failed handoff.
            self._initial_geometry = None

    def _geometry_document(self):
        dpr = self.devicePixelRatio() if hasattr(self, "devicePixelRatio") else 1.0
        if dpr < 0.1:
            dpr = 1.0
        user_w = getattr(self, "_user_logical_width", None)
        saved_w = user_w if user_w is not None else self.width()
        if getattr(self, "_manual_height_override", False):
            user_h = getattr(self, "_user_manual_height", None)
            saved_h = user_h if user_h is not None else self.height()
        else:
            saved_h = self.height()
            if getattr(self, '_exiting', False) and getattr(self, '_main_workspace_open', False):
                saved_h = self.main_window_rect()[3]
        home_pos_fn = getattr(self, "_popup_home_pos_for", None)
        home_pos = home_pos_fn(self) if callable(home_pos_fn) else None
        guard = getattr(self, "_display_guard", None)
        if guard is not None:
            from ui.window.display_guard import MAIN_WINDOW_KEY
            pos_x, pos_y = guard.persisted_pos(MAIN_WINDOW_KEY, self, home_pos=home_pos)
        else:
            pos_x = home_pos.x() if home_pos is not None else self.x()
            pos_y = home_pos.y() if home_pos is not None else self.y()
        return {
            "x": pos_x,
            "y": pos_y,
            "width": undocked_width(self, saved_w),
            "height": saved_h,
            "dpr": dpr,  # Store DPR so we can restore correctly
            "zoom": 0  # Default placeholder
        }

    def _finish_quit(self, *, prepared=False):
        # Full Quit can interrupt a pending handoff. A successful one is
        # detached before we get here so its watcher survives our exit.
        if getattr(self, "_watcher_handoff", None):
            self._finish_watcher_handoff(False)
        from ui.window.exit_state import prepare_exit
        try:
            if not prepared:
                prepare_exit(self)
        except Exception as exc:
            QMessageBox.warning(self, 'Colorink', i18n.tr('保存失败：{detail}', detail=exc))
            return

        # Clean up hotkeys, OS resume notifications, and hook threads
        disconnect_disp = getattr(self, "_disconnect_display_signals", None)
        if callable(disconnect_disp):
            disconnect_disp()
        teardown_hist = getattr(self, "_teardown_history_commit_timers", None)
        if callable(teardown_hist):
            teardown_hist()
        teardown_recovery = getattr(self, "_teardown_hotkey_recovery", None)
        if callable(teardown_recovery):
            teardown_recovery()
        from ui import window_events
        window_events.shutdown()
        global_hotkeys.unbind_all()
        global_hotkeys.shutdown_hooks()
        if mounted(self, 'picker_overlay') is not None:
            self.picker_overlay.stop()
            self.picker_overlay.close()
        if mounted(self, 'grayscale_overlay') is not None:
            self.grayscale_overlay.set_active(False)
            close_fn = getattr(self.grayscale_overlay, "close", None)
            if callable(close_fn):
                close_fn()
        if mounted(self, 'region_grayscale_overlay') is not None:
            self.region_grayscale_overlay.set_active(False)
            close_fn = getattr(self.region_grayscale_overlay, "close", None)
            if callable(close_fn):
                close_fn()
        if hasattr(self, 'region_grayscale_selector'):
            try:
                self.region_grayscale_selector.stop_selection()
                self.region_grayscale_selector.close()
            except Exception:
                pass
        sb = mounted(self, 'settings_sidebar')
        cancel_pick = getattr(sb, "cancel_eyedropper_pick", None)
        if callable(cancel_pick):
            try:
                cancel_pick()
            except Exception:
                pass
        if hasattr(self, 'sync_thread'):
            # Disable sync & reset PS COM ref so the polling loop
            # won't try to make new COM calls to a dead Photoshop.
            self.sync_thread.sync_enabled = False
            if mounted(self.sync_thread, 'ps_sync') is not None:
                try:
                    self.sync_thread.ps_sync._reset()
                except Exception:
                    pass
            if mounted(self.sync_thread, 'photocraft_sync') is not None:
                try:
                    self.sync_thread.photocraft_sync.abort()
                except Exception:
                    pass
            if mounted(self.sync_thread, 'companion_sync') is not None:
                self.sync_thread.companion_sync._disconnect()
            # Signal the thread to stop, but DO NOT join it.
            # If it's blocked in a hung COM RPC call (Photoshop died
            # mid-call), joining would freeze the main thread forever.
            # The OS reclaims all resources on process exit anyway.
            self.sync_thread.running = False

        # Hide companion dialog & settings window before exit
        comp_dlg = getattr(self, '_companion_dialog', None)
        if comp_dlg is not None:
            try:
                comp_dlg.hide()
                comp_dlg.close()
            except Exception:
                pass
        if hasattr(self, 'settings_window') and self.settings_window is not None:
            self.settings_window.hide()

        # Hide tray icon before exit
        if hasattr(self, 'tray_icon'):
            self.tray_icon.hide()

        # Use os._exit to bypass Python's thread-join on exit.
        # sys.exit(0) would try to join non-daemon threads, which
        # can hang if the sync thread is stuck in a COM RPC call.
        import os as _os
        from core.system_state import current
        if (service := current()) is not None:
            service.shutdown()
        from core import perf_trace
        if perf_trace.ENABLED:
            perf_trace.flush()
        _os._exit(0)
