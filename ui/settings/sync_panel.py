"""Software-sync status and version controls for the settings sidebar.

Extracted from ``ui.settings_sidebar``: CSP/SAI/UDM/PS/PhotoCraft/companion version rows,
connection-status labels, diagnostics copy and bridge setup UIs.
"""

import threading

from PyQt6 import sip
from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from ui.settings.settings_helpers import (
    _CSP_VERSION_ITEMS,
    _CSP_VERSION_TIPS,
    NonScrollComboBox,
)


class _PsRestartSignals(QObject):
    """Worker-to-GUI signal relay for non-blocking Photoshop restart."""

    done = pyqtSignal(str)


_SYNC_VERIFIED_VERSIONS = {
    "companion": "已验证：CSP v1.x – v5.x（手机 Companion 协议，推荐）",
    "csp": "已验证：CSP 4.x / 5.0（内存同步；5.1+ 建议切换手机模式）",
    "ps": "已验证：Photoshop CC / 2020 – 2026（用户级 CEP 桥 + ActionManager）",
    "photocraft": "已验证：PhotoCraft（photocraft-control-v1 本机回环协议）",
    "sai": "已验证：PaintTool SAI 2（32/64 位，含 2026.09.21 构建）",
    "udm": "已验证：优动漫 PAINT 2.x – 4.x Pro / EX（动态解析）",
}


class SyncPanelMixin:

    def _on_csp_version_changed(self, _text: str) -> None:
        """CSP 版本选择变化：保存配置并刷新能力提示。"""
        self.save_settings()
        self._refresh_csp_version_hint()

    def _refresh_csp_version_hint(self):
        """按所选 CSP 版本显示同步能力说明（5.1 内存同步已移除）。"""
        if not hasattr(self, "lbl_csp_hint"):
            return
        val = self.combo_csp.currentData() or "auto"
        if val == "csp5.x":
            text = i18n.tr("CSP 5.0 内存模式仅支持主色同步；CSP 5.1 不再内存同步，请改用手机（Companion）模式。")
        elif val == "csp4.x":
            text = i18n.tr("CSP 4.x 内存模式仅支持主色同步；CSP 5.1 不再内存同步，请改用手机（Companion）模式。")
        else:
            text = i18n.tr("自动检测 CSP 版本：内存模式仅 4.x/5.0 主色同步；检测为 5.1 时不再内存同步，请改用手机（Companion）模式。")
        self.lbl_csp_hint.setText(text)

    def update_version_visibility(self):
        selected = self.combo_software.currentData() or "auto"
        is_auto = (selected == "auto")
        if hasattr(self, "row_auto_mode_tip_widget"):
            self.row_auto_mode_tip_widget.setVisible(is_auto)

        active_mode = selected
        parent = self._parent
        if selected == "auto" and parent is not None:
            sync_thread = getattr(parent, "sync_thread", None)
            if sync_thread is not None:
                active_mode = getattr(sync_thread, "software_mode", "csp")

        show_companion = (selected in ("companion", "csp")) or (selected == "auto" and active_mode in ("companion", "csp"))
        self.row_csp_widget.setVisible(selected == "csp")
        self.row_csp_hint_widget.setVisible(selected == "csp")
        self.row_sai_widget.setVisible(selected == "sai")
        if hasattr(self, "row_sai_panel_widget"):
            self.row_sai_panel_widget.setVisible(selected == "sai")
        self.row_udm_widget.setVisible(selected == "udm")
        self.row_ps_widget.setVisible(selected == "ps")
        self.row_companion_widget.setVisible(show_companion)
        if hasattr(self, "cb_companion_auto_prompt"):
            self.cb_companion_auto_prompt.setVisible(selected in ("auto", "companion", "csp"))
        self._refresh_csp_mode_tip(selected)
        if show_companion:
            self._refresh_companion_status()
        if selected == "csp":
            self._refresh_csp_version_hint()
        self._refresh_sync_status()

    def _refresh_csp_mode_tip(self, selected):
        """标注 CSP 各连接模式的问题与推荐（内存同步 vs 手机 Companion）。"""
        if not hasattr(self, "lbl_csp_mode_tip"):
            return
        if selected in ("csp", "companion"):
            self.lbl_csp_mode_tip.setText(i18n.tr(
                "CSP 内存同步仅 4.x/5.0 主色，依赖内存扫描、易随 CSP 更新失效；"
                "CSP 5.1 已移除内存同步。手机（Companion）模式连接稳定、"
                "支持前景/背景与透明，推荐使用。"))
            self.row_csp_mode_tip_widget.show()
        else:
            self.row_csp_mode_tip_widget.hide()

    def _refresh_ps_instances(self):
        """Keep the Photoshop target combo at "auto" only.

        Every edition — genuine, green/portable or cracked-with-COM —
        shares ONE CEP-bridge sync path routed by PID, so listing concrete
        instances (CC 2019 / 2020 / ...) in the UI adds no choice that
        matters; "auto" picks the first running instance."""
        current = self.combo_ps.currentText()
        labels = ["auto"]
        self.combo_ps.blockSignals(True)
        self.combo_ps.clear()
        self.combo_ps.addItems(labels)
        self.combo_ps.setCurrentText(current if current in labels else "auto")
        self.combo_ps.blockSignals(False)

    def _refresh_sync_status(self):
        if 'sync' not in getattr(self, '_built_pages', ('sync',)):
            return
        if not hasattr(self, "lbl_sync_status"):
            return
        self.lbl_sync_status.setToolTip("")
        selected = self.combo_software.currentData() or "auto"
        software_names = {
            "auto": i18n.tr("自动识别"),
            "csp": "CSP",
            "sai": "SAI2",
            "udm": "UDM",
            "ps": "Photoshop",
            "photocraft": "PhotoCraft",
            "companion": i18n.tr("CSP（手机模式）"),
        }

        # In auto mode, inspect the currently active backend on the sync thread
        parent = self._parent
        active_mode = selected
        if selected == "auto" and parent is not None:
            sync_thread = getattr(parent, "sync_thread", None)
            if sync_thread is not None:
                active_mode = getattr(sync_thread, "software_mode", "csp")

        name = software_names.get(active_mode, active_mode)
        connected = None
        if parent is not None:
            status = getattr(parent, "_sync_status", None)
            if status and len(status) == 2:
                if selected == "auto":
                    connected = status[1]
                    name = software_names.get(status[0], status[0])
                elif status[0] == self.cfg.get("syncSoftware"):
                    connected = status[1]

        # Use one live snapshot for the heading and the bridge notice. The
        # last worker signal can predate a heartbeat timeout or a restart.
        ps_status = None
        if active_mode == "ps":
            ps_sync = self._ps_sync()
            if ps_sync is not None:
                try:
                    ps_status = ps_sync.status_lite()
                except Exception:
                    ps_status = {}
                connected = bool(ps_status.get("connected"))
                name = software_names["ps"]

        if selected == "auto":
            prefix = i18n.tr("自动识别：")
            if connected is True:
                self.lbl_sync_status.setText(prefix + i18n.tr("当前跟随 {name}（已连接）", name=name))
                self._set_label_state(self.lbl_sync_status, "success")
            elif connected is False:
                text = prefix + i18n.tr("当前跟随 {name}（未连接）", name=name)
                sync_err = getattr(parent, "_sync_error", None) if parent is not None else None
                if sync_err and len(sync_err) >= 2 and sync_err[0] == active_mode:
                    err = sync_err[1]
                    if err:
                        text += f" — {err}"
                full_text = text
                if len(text) > 90:
                    text = text[:90] + "…"
                self.lbl_sync_status.setText(text)
                self.lbl_sync_status.setToolTip(full_text)
                self._set_label_state(self.lbl_sync_status, "danger")
            else:
                self.lbl_sync_status.setText(prefix + i18n.tr("等待绘画软件前台（当前通道：{name}）", name=name))
                self._set_label_state(self.lbl_sync_status, "muted")
        else:
            if connected is True:
                self.lbl_sync_status.setText(i18n.tr("{name} 已连接", name=name))
                self._set_label_state(self.lbl_sync_status, "success")
            elif connected is False:
                text = i18n.tr("{name} 未连接", name=name)
                sync_err = getattr(parent, "_sync_error", None) if parent is not None else None
                if sync_err and len(sync_err) >= 2 and sync_err[0] == self.cfg.get("syncSoftware"):
                    err = sync_err[1]
                    if err:
                        text += f" — {err}"
                full_text = text
                if len(text) > 90:
                    text = text[:90] + "…"
                self.lbl_sync_status.setText(text)
                self.lbl_sync_status.setToolTip(full_text)
                self._set_label_state(self.lbl_sync_status, "danger")
            else:
                mode = self.cfg.get("syncSoftware", "csp")
                version = {
                    "csp": self.combo_csp.currentData() or "auto",
                    "sai": self.combo_sai.currentText(),
                    "udm": self.combo_udm.currentText(),
                    "ps": self.combo_ps.currentText(),
                    "photocraft": "",
                    "companion": "",
                }.get(mode, "")
                self.lbl_sync_status.setText(i18n.tr("当前同步：{name} {version}", name=name, version=version).strip())
                self._set_label_state(self.lbl_sync_status, "muted")
        compat_lbl = getattr(self, "lbl_sync_compat", None)
        if compat_lbl is not None:
            compat_key = active_mode if active_mode in _SYNC_VERIFIED_VERSIONS else selected
            compat_text = _SYNC_VERIFIED_VERSIONS.get(compat_key, "")
            compat_lbl.setText(i18n.tr(compat_text) if compat_text else "")
            compat_lbl.setVisible(bool(compat_text))
        self._refresh_ps_bridge_status(ps_status)
        self._refresh_photocraft_bridge_status()

    def _on_copy_diagnostics(self):
        """Copy a diagnostics report to the clipboard (for bug reports)."""
        from core import diagnostics
        parent = self._parent
        report = diagnostics.collect_diagnostics(
            sync_thread=getattr(parent, "sync_thread", None) if parent is not None else None,
            cfg=self.cfg,
            mixin=parent,
        )
        QApplication.clipboard().setText(report)
        # Brief in-place confirmation, then restore the label.
        self.btn_copy_diagnostics.setText(i18n.tr("已复制 ✓"))
        QTimer.singleShot(1500, self._restore_copy_diagnostics_label)

    def _restore_copy_diagnostics_label(self):
        """Restore the button label; safe even if the sidebar was closed."""
        try:
            self.btn_copy_diagnostics.setText(i18n.tr("复制诊断信息"))
        except RuntimeError:
            pass  # widget already deleted (settings window closed)

    def _ps_sync(self):
        """Best-effort access to the PhotoshopSync instance (or None)."""
        parent = self._parent
        st = getattr(parent, "sync_thread", None)
        return getattr(st, "ps_sync", None) if st is not None else None

    def _photocraft_sync(self):
        """Best-effort access to the PhotoCraftSync instance (or None)."""
        parent = self._parent
        st = getattr(parent, "sync_thread", None)
        return getattr(st, "photocraft_sync", None) if st is not None else None

    def _refresh_photocraft_bridge_status(self):
        if 'sync' not in getattr(self, '_built_pages', ('sync',)):
            return
        """Show / hide PhotoCraft local control bridge banner and action buttons."""
        if not hasattr(self, "row_photocraft_bridge_widget"):
            return
        selected = self.combo_software.currentData() or "auto"
        parent = self._parent
        active_mode = selected
        if selected == "auto" and parent is not None:
            st = getattr(parent, "sync_thread", None)
            if st is not None:
                active_mode = getattr(st, "software_mode", "csp")
        if selected != "photocraft" and not (selected == "auto" and active_mode == "photocraft"):
            self.row_photocraft_bridge_widget.hide()
            return

        pc_sync = self._photocraft_sync()
        if pc_sync is None:
            self.row_photocraft_bridge_widget.hide()
            return
        try:
            st = pc_sync.status_lite()
        except Exception:
            self.row_photocraft_bridge_widget.hide()
            return

        self.row_photocraft_bridge_widget.show()
        connected = bool(st.get("connected"))
        running = bool(st.get("running"))
        cfg_enabled = bool(st.get("configEnabled"))
        allow_ctrl = bool(st.get("allowAgentControl", True))
        mcp_flag = bool(st.get("mcpFlag"))
        state = str(st.get("bridgeState") or "")
        app_ver = str(st.get("app") or "").strip()
        ver_suffix = f" v{app_ver.split()[0]}" if app_ver else ""

        if connected:
            self.lbl_pc_bridge_status.setText(
                i18n.tr("PhotoCraft 已连接（控制协议{ver}）：前景 / 背景色双槽双向同步已启用。", ver=ver_suffix)
            )
            self._set_label_state(self.lbl_pc_bridge_status, "success")
        elif state == "ready_to_connect":
            self.lbl_pc_bridge_status.setText(
                i18n.tr("检测到 PhotoCraft 本地控制通道，正在建立连接…")
            )
            self._set_label_state(self.lbl_pc_bridge_status, "muted")
        elif state == "launcher_switch_required":
            self.lbl_pc_bridge_status.setText(
                i18n.tr("检测到 ArtCraft AI-MCP 已开启：请在 ArtCraft Launcher → 设置 → AI agents 中允许使用 Craft 应用（无需重启，约 2 秒内生效）。")
            )
            self._set_label_state(self.lbl_pc_bridge_status, "warning")
        elif state == "control_refused":
            self.lbl_pc_bridge_status.setText(
                i18n.tr("PhotoCraft 已禁用外部控制（allowAgentControl=false）：点击下方「启用同步桥」恢复配置并重启 PhotoCraft 生效。")
            )
            self._set_label_state(self.lbl_pc_bridge_status, "danger")
        elif state == "awaiting_restart":
            self.lbl_pc_bridge_status.setText(
                i18n.tr("已配置 PhotoCraft 本地控制通道，重启 PhotoCraft 后即可双向同步前景 / 背景色。")
            )
            self._set_label_state(self.lbl_pc_bridge_status, "warning")
        elif state == "bridge_disabled":
            self.lbl_pc_bridge_status.setText(
                i18n.tr("检测到 PhotoCraft 正在运行，尚未启用本地控制通道；点击下方「启用同步桥」一键配置并重启生效。")
            )
            self._set_label_state(self.lbl_pc_bridge_status, "warning")
        elif not running:
            if mcp_flag:
                self.lbl_pc_bridge_status.setText(
                    i18n.tr("未检测到运行中的 PhotoCraft；已开启 ArtCraft AI-MCP，请在 ArtCraft Launcher 允许使用 Craft 应用并启动 PhotoCraft。")
                )
                self._set_label_state(self.lbl_pc_bridge_status, "muted")
            elif cfg_enabled and allow_ctrl:
                self.lbl_pc_bridge_status.setText(
                    i18n.tr("PhotoCraft 同步桥已就绪，启动 PhotoCraft 后将自动连接并同步前景 / 背景色。")
                )
                self._set_label_state(self.lbl_pc_bridge_status, "muted")
            else:
                self.lbl_pc_bridge_status.setText(
                    i18n.tr("尚未启用 PhotoCraft 本地控制通道，点击下方「启用同步桥」一键配置（启动 PhotoCraft 后自动生效）。")
                )
                self._set_label_state(self.lbl_pc_bridge_status, "warning")
        else:
            self.lbl_pc_bridge_status.setText(
                str(st.get("lastError") or i18n.tr("PhotoCraft 控制通道未连接，请点击「重新检测」"))
            )
            self._set_label_state(self.lbl_pc_bridge_status, "danger")

        show_enable = (not connected) and (not mcp_flag) and (not cfg_enabled or not allow_ctrl)
        show_restart = (not connected) and running and (not mcp_flag) and (cfg_enabled and allow_ctrl)
        show_disable = (not mcp_flag) and cfg_enabled
        self.btn_pc_bridge_enable.setVisible(show_enable)
        self.btn_pc_bridge_restart.setVisible(show_restart)
        self.btn_pc_bridge_disable.setVisible(show_disable)

    def _on_pc_bridge_enable(self):
        """Enable PhotoCraft's local control bridge in config.toml."""
        pc_sync = self._photocraft_sync()
        if pc_sync is None:
            return
        ok, info = pc_sync.enable_bridge()
        if not ok:
            QMessageBox.warning(
                self, i18n.tr("PhotoCraft 同步"),
                i18n.tr("写入 PhotoCraft 配置失败：{e}", e=info),
            )
            return
        parent = self._parent
        st_thread = getattr(parent, "sync_thread", None) if parent is not None else None
        if st_thread is not None and hasattr(st_thread, "reset_photocraft_reconnect_state"):
            st_thread.reset_photocraft_reconnect_state()
        self._refresh_photocraft_bridge_status()
        try:
            st = pc_sync.status_lite()
        except Exception:
            st = {}
        if st.get("running") and not st.get("connected"):
            ret = QMessageBox.question(
                self, i18n.tr("PhotoCraft 同步"),
                i18n.tr(
                    "已为 PhotoCraft 启用本地控制通道，重启 PhotoCraft 后生效。\n\n"
                    "重启时会先发送正常关闭请求，如有未保存的文档 PhotoCraft 会弹出保存提示。\n"
                    "是否现在重启 PhotoCraft？"
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ret == QMessageBox.StandardButton.Yes:
                self._restart_photocraft_process(confirm=False)

    def _on_pc_bridge_recheck(self):
        """Reset PhotoCraft reconnect throttle and refresh status without blocking UI."""
        parent = self._parent
        st_thread = getattr(parent, "sync_thread", None) if parent is not None else None
        pc_sync = self._photocraft_sync()
        if pc_sync is not None:
            try:
                pc_sync._last_detect_ts = 0.0
            except Exception:
                pass
        if st_thread is not None and hasattr(st_thread, "reset_photocraft_reconnect_state"):
            st_thread.reset_photocraft_reconnect_state()
        self._refresh_photocraft_bridge_status()
        QTimer.singleShot(400, self._refresh_photocraft_bridge_status)

    def _restart_photocraft_process(self, *, confirm: bool = True):
        """Gracefully close (via WM_CLOSE) and relaunch PhotoCraft so config takes effect."""
        import subprocess as _subprocess
        from core.photocraft_color_sync import (
            detect_photocraft_instances,
            graceful_close_photocraft,
        )

        pc_sync = self._photocraft_sync()
        instances = detect_photocraft_instances()
        if not instances:
            QMessageBox.warning(
                self, i18n.tr("重启 PhotoCraft"),
                i18n.tr("未检测到运行中的 PhotoCraft 进程"),
            )
            return
        target = instances[0]
        if confirm:
            ret = QMessageBox.question(
                self, i18n.tr("重启 PhotoCraft"),
                i18n.tr(
                    "将关闭并重新启动 PhotoCraft：\n{path}\n\n"
                    "重启时会先发送正常关闭请求（如有未保存文档会提示保存），是否继续？",
                    path=target.exe_path or "photocraft.exe",
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ret != QMessageBox.StandardButton.Yes:
                return

        res = graceful_close_photocraft(target.pid, timeout=8.0)
        if res == "cancelled_or_timeout":
            QMessageBox.information(
                self, i18n.tr("重启 PhotoCraft"),
                i18n.tr("PhotoCraft 尚未关闭（可能正在等待保存文档）。请保存并手动重启 PhotoCraft，配置已生效。"),
            )
            self._refresh_photocraft_bridge_status()
            return

        # Re-assert connectAgents = true after exit so shutdown saves cannot race
        if pc_sync is not None:
            pc_sync.enable_bridge()
        if target.exe_path:
            try:
                _subprocess.Popen([target.exe_path])
            except OSError as exc:
                QMessageBox.warning(
                    self, i18n.tr("重启 PhotoCraft"),
                    i18n.tr("启动失败：{e}", e=exc),
                )
                return

        parent = self._parent
        st_thread = getattr(parent, "sync_thread", None) if parent is not None else None
        if st_thread is not None and hasattr(st_thread, "reset_photocraft_reconnect_state"):
            QTimer.singleShot(2500, st_thread.reset_photocraft_reconnect_state)
        QTimer.singleShot(3500, self._refresh_photocraft_bridge_status)

    def _on_pc_bridge_restart(self):
        self._restart_photocraft_process(confirm=True)

    def _on_pc_bridge_disable(self):
        """Set connectAgents = false in PhotoCraft's config.toml."""
        pc_sync = self._photocraft_sync()
        if pc_sync is None:
            return
        ok, info = pc_sync.disable_bridge()
        if not ok:
            QMessageBox.warning(
                self, i18n.tr("关闭同步桥"),
                i18n.tr("修改 PhotoCraft 配置失败：{e}", e=info),
            )
            return
        QMessageBox.information(
            self, i18n.tr("关闭同步桥"),
            i18n.tr(
                "已关闭 PhotoCraft 本地控制通道配置（connectAgents = false）。\n\n"
                "如果 PhotoCraft 正在运行，重启 PhotoCraft 后将完全停止本地控制服务。"
            ),
        )
        self._refresh_photocraft_bridge_status()

    def _refresh_ps_bridge_status(self, st):
        """Show bridge details in PS mode and warnings while auto follows PS."""
        if not hasattr(self, "row_ps_bridge_widget"):
            return
        selected = self.combo_software.currentData() or "auto"
        if (not st or st.get("backend") != "script-bridge" or not st.get("pid")
                or (selected == "auto" and st.get("connected") and not st.get("panelStale"))):
            self.row_ps_bridge_widget.hide()
            return
        self.row_ps_bridge_widget.show()
        if st.get("connected"):
            if st.get("panelStale"):
                self.lbl_ps_bridge_status.setText(
                    i18n.tr("Photoshop 已连接，但同步扩展版本不一致。请保存文档并重启 Photoshop。"))
                self._set_label_state(self.lbl_ps_bridge_status, "warning")
                self.btn_ps_bridge_restart.show()
            else:
                self.lbl_ps_bridge_status.setText(
                    i18n.tr("Photoshop 同步扩展已连接。"))
                self._set_label_state(self.lbl_ps_bridge_status, "success")
                self.btn_ps_bridge_restart.hide()
        else:
            self.lbl_ps_bridge_status.setText(
                i18n.tr("已部署 Photoshop 同步扩展，正在等待响应。"
                        "如果一直未连接，请保存文档并重启 Photoshop。"))
            self._set_label_state(self.lbl_ps_bridge_status, "warning")
            self.btn_ps_bridge_restart.show()

    def _on_ps_bridge_recheck(self):
        """Force instance re-detection after the user restarted Photoshop."""
        ps_sync = self._ps_sync()
        if ps_sync is not None:
            try:
                ps_sync.recheck()
            except Exception:
                pass
        self._refresh_sync_status()

    def _on_ps_restart(self):
        """Confirm, then restart the selected Photoshop instance so the
        deployed bridge script gets loaded."""
        if getattr(self, "_ps_restarting", False):
            return
        ps_sync = self._ps_sync()
        if ps_sync is None:
            return
        from core.photoshop_instances import detect_instances, pick_target
        try:
            target = pick_target(detect_instances(), ps_sync.current_version)
        except Exception:
            target = None
        if target is None:
            QMessageBox.warning(self, i18n.tr("重启 Photoshop"),
                                i18n.tr("未检测到运行中的 Photoshop 进程"))
            return
        ret = QMessageBox.question(
            self, i18n.tr("重启 Photoshop"),
            i18n.tr("将关闭并重新启动 Photoshop：\n{path}\n\n未保存的更改可能会丢失，是否继续？", path=target.exe_path),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ret != QMessageBox.StandardButton.Yes:
            return
        self._ps_restarting = True
        btn = getattr(self, "btn_ps_bridge_restart", None)
        if btn is not None:
            btn.setEnabled(False)

        signals = _PsRestartSignals(self)
        self._ps_restart_signals = signals

        def _on_done(err_msg: str) -> None:
            self._ps_restarting = False
            self._ps_restart_signals = None
            signals.deleteLater()
            if sip.isdeleted(self):
                return
            b = getattr(self, "btn_ps_bridge_restart", None)
            if b is not None and not sip.isdeleted(b):
                b.setEnabled(True)
            if err_msg:
                QMessageBox.warning(self, i18n.tr("重启 Photoshop"), i18n.tr("启动失败：{e}", e=err_msg))
                return
            # The bridge script reports heartbeats a few seconds after startup.
            QTimer.singleShot(8000, self._refresh_sync_status)

        signals.done.connect(_on_done)
        target_pid = target.pid
        target_exe = target.exe_path

        def _worker() -> None:
            import psutil as _psutil
            import subprocess as _subprocess

            err = ""
            try:
                proc = _psutil.Process(target_pid)
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except _psutil.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
            except (_psutil.NoSuchProcess, _psutil.AccessDenied):
                pass
            except Exception:
                pass
            try:
                _subprocess.Popen([target_exe])
            except OSError as exc:
                err = str(exc)
            try:
                if not sip.isdeleted(signals):
                    signals.done.emit(err)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name="colorink-ps-restart", daemon=True).start()

    def _on_ps_bridge_remove(self):
        """Remove the deployed bridge extension from the green Photoshop.

        The panel is already loaded inside a running Photoshop, so a
        restart is still required for the engine to be fully released —
        this is the "退出插件后需要重启 PS 才恢复" step, made explicit.
        """
        ps_sync = self._ps_sync()
        if ps_sync is None:
            return
        try:
            ok = ps_sync.remove_bridge()
        except Exception:
            ok = False
        if not ok:
            QMessageBox.warning(
                self, i18n.tr("移除扩展"),
                i18n.tr("未能移除同步扩展（目录不可写？请以管理员身份运行）"))
            return
        QMessageBox.information(
            self, i18n.tr("移除扩展"),
            i18n.tr("已移除 Photoshop 的同步扩展。\n\n"
            "如果 Photoshop 正在运行，需要重启 Photoshop 后才会"
            "完全生效（不再占用其脚本引擎）。"))
        self._refresh_sync_status()

    def _on_software_changed(self, _text):
        """When the user picks Photoshop/PhotoCraft/CSP, offer the one-time setup helper."""
        mode = self.combo_software.currentData()
        if mode == "ps":
            QTimer.singleShot(400, self._maybe_prompt_ps_bridge)
        elif mode == "photocraft":
            parent = self._parent
            if parent is not None:
                maybe_pc = getattr(parent, "maybe_prompt_photocraft_bridge", None)
                if callable(maybe_pc):
                    QTimer.singleShot(400, maybe_pc)
        elif mode == "companion":
            parent = self._parent
            if parent is not None:
                maybe_prompt = getattr(parent, "maybe_prompt_companion_connection", None)
                if callable(maybe_prompt):
                    QTimer.singleShot(400, maybe_prompt)

    def _maybe_prompt_ps_bridge(self):
        """One-time dialog: bridge deployed but Photoshop not restarted yet."""
        if self._ps_bridge_prompted:
            return
        if self.combo_software.currentData() != "ps":
            return
        ps_sync = self._ps_sync()
        if ps_sync is None:
            return
        try:
            # Non-connecting snapshot: never block the UI.
            st = ps_sync.status_lite()
        except Exception:
            return
        if st.get("backend") != "script-bridge":
            return
        self._ps_bridge_prompted = True
        if st.get("bridgeAlive"):
            return
        ret = QMessageBox.question(
            self, i18n.tr("Photoshop 同步"),
            i18n.tr("Colorink 已部署同步桥（正版 / 绿色版 / 便携版"
            "Photoshop 均适用），重启 Photoshop 后即可"
            "双向同步前景 / 背景色。\n是否现在重启 Photoshop？"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ret == QMessageBox.StandardButton.Yes:
            self._on_ps_restart()

    def _refresh_companion_status(self):
        if 'sync' not in getattr(self, '_built_pages', ('sync',)):
            return
        if self._parent is None:
            return
        if not hasattr(self._parent, 'sync_thread'):
            return
        c = self._parent.sync_thread.companion_sync
        connected = getattr(c, '_connected', False)
        has_fn = getattr(c, "has_session", None) or getattr(c, "_has_session", None)
        has_sess = bool(has_fn()) if callable(has_fn) else False
        needs_fn = getattr(c, "needs_reconnect", None)
        needs_reconn = bool(needs_fn()) if callable(needs_fn) else False
        if connected:
            self.lbl_companion_status.setText(i18n.tr("● 已连接"))
            self._set_label_state(self.lbl_companion_status, "success")
            self.btn_companion_reconnect.setVisible(False)
            self.btn_companion_disconnect.setVisible(True)
        elif has_sess:
            if needs_reconn:
                self.lbl_companion_status.setText(
                    i18n.tr("○ 需要重新连接 — 请在 CSP 打开「文件 → 连接智能手机」")
                )
            else:
                self.lbl_companion_status.setText(i18n.tr("○ 已保存 — 等待 CSP..."))
            self._set_label_state(self.lbl_companion_status, "warning")
            self.btn_companion_reconnect.setText(i18n.tr("重新连接"))
            self.btn_companion_reconnect.setVisible(True)
            self.btn_companion_disconnect.setVisible(False)
        else:
            self.lbl_companion_status.setText(i18n.tr("○ 未设置"))
            self._set_label_state(self.lbl_companion_status, "muted")
            self.btn_companion_reconnect.setText(i18n.tr("连接智能手机"))
            self.btn_companion_reconnect.setVisible(True)
            self.btn_companion_disconnect.setVisible(False)
        if hasattr(self, "btn_companion_forget"):
            self.btn_companion_forget.setVisible(has_sess)

    def _on_companion_reconnect(self):
        if self._parent is not None:
            c = getattr(getattr(self._parent, 'sync_thread', None), 'companion_sync', None)
            has_fn = (getattr(c, "has_session", None) or getattr(c, "_has_session", None)) if c is not None else None
            has_sess = bool(has_fn()) if callable(has_fn) else False
            try:
                self._parent._setup_companion_connection(reconnect_mode=has_sess, auto_prompt=False)
            except TypeError:
                self._parent._setup_companion_connection()
            self._refresh_companion_status()

    def _on_companion_disconnect(self):
        if self._parent is not None:
            if hasattr(self._parent, 'sync_thread'):
                self._parent.sync_thread.companion_sync._disconnect()
            self._refresh_companion_status()

    def _on_companion_forget(self):
        parent = self._parent
        if parent is None:
            return
        sync_thread = getattr(parent, "sync_thread", None)
        if sync_thread is not None:
            c = getattr(sync_thread, "companion_sync", None)
            if c is not None:
                clear_fn = getattr(c, "clear_session", None)
                if callable(clear_fn):
                    clear_fn()
            reset_fn = getattr(sync_thread, "reset_companion_reconnect_state", None)
            if callable(reset_fn):
                reset_fn()
        if hasattr(parent, "_companion_reconnect_pending"):
            parent._companion_reconnect_pending = False
        if hasattr(parent, "_companion_reconnect_prompted"):
            parent._companion_reconnect_prompted = False
        selected = (
            self.combo_software.currentData() or "auto"
            if hasattr(self, "combo_software")
            else "auto"
        )
        if selected == "auto" and sync_thread is not None:
            if getattr(sync_thread, "software_mode", None) == "companion":
                from core.foreground import resolve_auto_sync_mode

                fallback = resolve_auto_sync_mode("csp", has_companion_session=False) or "csp"
                switch_fn = getattr(parent, "switch_sync_software_mode", None)
                if callable(switch_fn):
                    switch_fn(fallback)
                elif hasattr(sync_thread, "set_software_mode"):
                    sync_thread.set_software_mode(fallback)
        self._refresh_companion_status()
        self._refresh_sync_status()

    def _build_sync_page(self, page_sync):
        # ═══════════════════ Page 5: 同步 ═══════════════════
        card_sync, cl_sync = self._begin_card(page_sync, i18n.tr("同步与版本"))

        row_sync_status = QHBoxLayout()
        row_sync_status.setSpacing(8)
        self.lbl_sync_status = QLabel("")
        self.lbl_sync_status.setWordWrap(True)
        self.lbl_sync_status.setObjectName("StatusHint")
        row_sync_status.addWidget(self.lbl_sync_status, 1)
        self.btn_copy_diagnostics = QPushButton(i18n.tr("复制诊断信息"))
        self.btn_copy_diagnostics.setToolTip(
            i18n.tr("把版本、同步状态与最近日志复制到剪贴板，"
            "用于排查同步 / 崩溃问题"))
        self.btn_copy_diagnostics.clicked.connect(self._on_copy_diagnostics)
        row_sync_status.addWidget(self.btn_copy_diagnostics, 0)
        cl_sync.addLayout(row_sync_status)

        self.lbl_sync_compat = QLabel("")
        self.lbl_sync_compat.setWordWrap(True)
        self.lbl_sync_compat.setObjectName("StatusHint")
        self._set_label_state(self.lbl_sync_compat, "muted")
        self.lbl_sync_compat.setVisible(False)
        cl_sync.addWidget(self.lbl_sync_compat)

        grid_sync = QGridLayout()
        grid_sync.setSpacing(8)
        grid_sync.setColumnMinimumWidth(0, 110)
        grid_sync.setColumnStretch(1, 1)
        grid_sync.addWidget(QLabel(i18n.tr("同步目标")), 0, 0)
        self.combo_software = NonScrollComboBox()
        for _val, _disp in [("auto", "自动识别（跟随前台软件）·推荐"),
                            ("csp", "CLIP Studio Paint"), ("sai", "SAI2"),
                            ("udm", "UDM Paint"), ("ps", "Photoshop"),
                            ("photocraft", "PhotoCraft"),
                            ("companion", "CSP Companion（手机）")]:
            self.combo_software.addItem(i18n.tr(_disp), _val)
        self.combo_software.currentTextChanged.connect(self.save_settings)
        self.combo_software.currentTextChanged.connect(self._on_software_changed)
        grid_sync.addWidget(self.combo_software, 0, 1)
        cl_sync.addLayout(grid_sync)

        # 自动识别提示：前台切换绘画软件时自动切换同步通道
        self.row_auto_mode_tip_widget = QWidget()
        self.row_auto_mode_tip_widget.setObjectName("TipBanner")
        row_auto_mode_tip = QVBoxLayout(self.row_auto_mode_tip_widget)
        row_auto_mode_tip.setContentsMargins(10, 8, 10, 8)
        row_auto_mode_tip.setSpacing(4)
        self.lbl_auto_mode_tip = QLabel(i18n.tr(
            "已开启自动识别：在前台切换绘画软件时自动切换同步通道（支持 SAI2 / Photoshop / PhotoCraft / CLIP Studio Paint / UDM Paint，其中 CSP 优先使用手机模式）。"
            "若需指定具体软件的版本或高级选项，可临时切换到对应软件进行配置。"
        ))
        self.lbl_auto_mode_tip.setWordWrap(True)
        self.lbl_auto_mode_tip.setObjectName("StatusHint")
        row_auto_mode_tip.addWidget(self.lbl_auto_mode_tip)
        cl_sync.addWidget(self.row_auto_mode_tip_widget)

        # CSP 各连接模式的问题/推荐说明：5.1 内存同步已移除，推荐手机模式。
        self.row_csp_mode_tip_widget = QWidget()
        self.row_csp_mode_tip_widget.setObjectName("TipBanner")
        row_csp_mode_tip = QVBoxLayout(self.row_csp_mode_tip_widget)
        row_csp_mode_tip.setContentsMargins(10, 8, 10, 8)
        row_csp_mode_tip.setSpacing(4)
        self.lbl_csp_mode_tip = QLabel("")
        self.lbl_csp_mode_tip.setWordWrap(True)
        self.lbl_csp_mode_tip.setObjectName("StatusHint")
        row_csp_mode_tip.addWidget(self.lbl_csp_mode_tip)
        cl_sync.addWidget(self.row_csp_mode_tip_widget)
        self.row_csp_mode_tip_widget.hide()

        # Companion status row (visible only when "CSP 智能手机" selected)
        self.row_companion_widget = QWidget()
        row_comp = QHBoxLayout(self.row_companion_widget)
        row_comp.setContentsMargins(0, 0, 0, 0)
        row_comp.setSpacing(8)
        self.lbl_companion_status = QLabel(i18n.tr("未连接"))
        self.btn_companion_reconnect = QPushButton(i18n.tr("重新连接"))
        self.btn_companion_reconnect.clicked.connect(self._on_companion_reconnect)
        self.btn_companion_disconnect = QPushButton(i18n.tr("断开"))
        self.btn_companion_disconnect.clicked.connect(self._on_companion_disconnect)
        self.btn_companion_forget = QPushButton(i18n.tr("忘记配对"))
        self.btn_companion_forget.setToolTip(
            i18n.tr("清除已保存的 CSP 智能手机配对记录并断开连接")
        )
        self.btn_companion_forget.clicked.connect(self._on_companion_forget)
        self.btn_companion_forget.setVisible(False)
        row_comp.addWidget(self.lbl_companion_status)
        row_comp.addStretch()
        row_comp.addWidget(self.btn_companion_reconnect)
        row_comp.addWidget(self.btn_companion_disconnect)
        row_comp.addWidget(self.btn_companion_forget)
        cl_sync.addWidget(self.row_companion_widget)

        self.cb_companion_auto_prompt = QCheckBox(i18n.tr("自动弹出 CSP 手机连接向导"))
        self.cb_companion_auto_prompt.setToolTip(
            i18n.tr(
                "关闭后，启动软件或 CSP 手机连接断开时不再自动弹出连接向导；"
                "需要时仍可在此页面手动点击连接。"
            )
        )
        self.cb_companion_auto_prompt.stateChanged.connect(self.save_settings)
        cl_sync.addWidget(self.cb_companion_auto_prompt)

        # CSP Version Container
        self.row_csp_widget = QWidget()
        row_csp_layout = QHBoxLayout(self.row_csp_widget)
        row_csp_layout.setContentsMargins(0, 0, 0, 0)
        row_csp_layout.setSpacing(8)
        lbl_csp_title = QLabel(i18n.tr("CSP 版本"))
        lbl_csp_title.setFixedWidth(110)
        row_csp_layout.addWidget(lbl_csp_title)
        self.combo_csp = NonScrollComboBox()
        for _val, _disp in _CSP_VERSION_ITEMS:
            self.combo_csp.addItem(i18n.tr(_disp), _val)
        for i, (val, _disp) in enumerate(_CSP_VERSION_ITEMS):
            self.combo_csp.setItemData(
                i, i18n.tr(_CSP_VERSION_TIPS.get(val, "")), Qt.ItemDataRole.ToolTipRole
            )
        self.combo_csp.setToolTip(
            i18n.tr("内存模式仅支持 CSP 4.x/5.0 主色同步；"
            "CSP 5.1 已移除内存同步，请改用手机（Companion）模式")
        )
        self.combo_csp.currentTextChanged.connect(self._on_csp_version_changed)
        row_csp_layout.addWidget(self.combo_csp)
        cl_sync.addWidget(self.row_csp_widget)

        # 版本能力说明行：明确 5.0 与 5.1 的同步能力差异
        self.row_csp_hint_widget = QWidget()
        self.row_csp_hint_widget.setObjectName("TipBanner")
        row_csp_hint = QVBoxLayout(self.row_csp_hint_widget)
        row_csp_hint.setContentsMargins(10, 8, 10, 8)
        row_csp_hint.setSpacing(4)
        self.lbl_csp_hint = QLabel("")
        self.lbl_csp_hint.setWordWrap(True)
        self.lbl_csp_hint.setObjectName("StatusHint")
        row_csp_hint.addWidget(self.lbl_csp_hint)
        cl_sync.addWidget(self.row_csp_hint_widget)

        # SAI2 Version Container
        self.row_sai_widget = QWidget()
        row_sai_layout = QHBoxLayout(self.row_sai_widget)
        row_sai_layout.setContentsMargins(0, 0, 0, 0)
        row_sai_layout.setSpacing(8)
        lbl_sai_title = QLabel(i18n.tr("SAI2 版本"))
        lbl_sai_title.setFixedWidth(110)
        row_sai_layout.addWidget(lbl_sai_title)
        self.combo_sai = NonScrollComboBox()
        self.combo_sai.addItems(["auto", "pre-2024-sai2", "after-2024-sai2", "after-2026-sai2"])
        self.combo_sai.setToolTip(i18n.tr("2024 年后的 SAI2 版本地址偏移不同，自动检测失败时可手动指定"))
        self.combo_sai.currentTextChanged.connect(self.save_settings)
        row_sai_layout.addWidget(self.combo_sai)
        cl_sync.addWidget(self.row_sai_widget)

        # SAI2 colour-panel mode for the UI sync (picker-field mirror write).
        # "auto" reads SAI's own slider labels; pin it when auto-detection
        # cannot run (SAI starts on a grey colour, which hides the hue).
        self.row_sai_panel_widget = QWidget()
        row_sai_panel_layout = QHBoxLayout(self.row_sai_panel_widget)
        row_sai_panel_layout.setContentsMargins(0, 0, 0, 0)
        row_sai_panel_layout.setSpacing(8)
        lbl_sai_panel_title = QLabel(i18n.tr("SAI2 面板模式"))
        lbl_sai_panel_title.setFixedWidth(110)
        row_sai_panel_layout.addWidget(lbl_sai_panel_title)
        self.combo_sai_panel = NonScrollComboBox()
        self.combo_sai_panel.addItems(["auto", "vhsv", "hsv", "hsl"])
        self.combo_sai_panel.setToolTip(i18n.tr(
            "SAI2 颜色面板的显示模式，用于让 SAI 的色轮跟着变色；"
            "auto 会自动识别（推荐），识别不出来时可按 SAI 里实际的模式手动指定"))
        self.combo_sai_panel.currentTextChanged.connect(self.save_settings)
        row_sai_panel_layout.addWidget(self.combo_sai_panel)
        cl_sync.addWidget(self.row_sai_panel_widget)

        # UDM Version Container
        self.row_udm_widget = QWidget()
        row_udm_layout = QHBoxLayout(self.row_udm_widget)
        row_udm_layout.setContentsMargins(0, 0, 0, 0)
        row_udm_layout.setSpacing(8)
        lbl_udm_title = QLabel(i18n.tr("UDM 版本"))
        lbl_udm_title.setFixedWidth(110)
        row_udm_layout.addWidget(lbl_udm_title)
        self.combo_udm = NonScrollComboBox()
        self.combo_udm.addItems(["auto", "udm4.0pro", "udm4.0ex"])
        self.combo_udm.currentTextChanged.connect(self.save_settings)
        row_udm_layout.addWidget(self.combo_udm)
        cl_sync.addWidget(self.row_udm_widget)

        # Photoshop version container
        self.row_ps_widget = QWidget()
        row_ps_layout = QHBoxLayout(self.row_ps_widget)
        row_ps_layout.setContentsMargins(0, 0, 0, 0)
        row_ps_layout.setSpacing(8)
        lbl_ps_title = QLabel(i18n.tr("Photoshop 版本"))
        lbl_ps_title.setFixedWidth(110)
        row_ps_layout.addWidget(lbl_ps_title)
        self.combo_ps = NonScrollComboBox()
        self.combo_ps.addItems(["auto"])
        self.combo_ps.currentTextChanged.connect(self.save_settings)
        row_ps_layout.addWidget(self.combo_ps)
        cl_sync.addWidget(self.row_ps_widget)

        # Green/portable Photoshop script-bridge notice row (visible only
        # when a green edition is detected and PS sync is selected).
        self.row_ps_bridge_widget = QWidget()
        self.row_ps_bridge_widget.setObjectName("TipBanner")
        row_ps_bridge = QVBoxLayout(self.row_ps_bridge_widget)
        row_ps_bridge.setContentsMargins(10, 8, 10, 8)
        row_ps_bridge.setSpacing(4)
        self.lbl_ps_bridge_status = QLabel("")
        self.lbl_ps_bridge_status.setWordWrap(True)
        self.lbl_ps_bridge_status.setObjectName("StatusHint")
        row_ps_bridge.addWidget(self.lbl_ps_bridge_status)
        row_ps_bridge_btns = QHBoxLayout()
        row_ps_bridge_btns.setSpacing(8)
        self.btn_ps_bridge_recheck = QPushButton(i18n.tr("重新检测"))
        self.btn_ps_bridge_recheck.clicked.connect(self._on_ps_bridge_recheck)
        self.btn_ps_bridge_restart = QPushButton(i18n.tr("重启 Photoshop"))
        self.btn_ps_bridge_restart.clicked.connect(self._on_ps_restart)
        self.btn_ps_bridge_remove = QPushButton(i18n.tr("移除扩展"))
        self.btn_ps_bridge_remove.setToolTip(
            i18n.tr("删除已部署的 Photoshop 同步扩展；"
            "如 Photoshop 正在运行，需重启后才会完全生效。"
            "当它与其它插件 / 控制器（如 TourBox、Coolorus）"
            "冲突时使用"))
        self.btn_ps_bridge_remove.clicked.connect(self._on_ps_bridge_remove)
        row_ps_bridge_btns.addWidget(self.btn_ps_bridge_recheck)
        row_ps_bridge_btns.addWidget(self.btn_ps_bridge_restart)
        row_ps_bridge_btns.addWidget(self.btn_ps_bridge_remove)
        row_ps_bridge_btns.addStretch()
        row_ps_bridge.addLayout(row_ps_bridge_btns)
        cl_sync.addWidget(self.row_ps_bridge_widget)
        self.row_ps_bridge_widget.hide()
        self._ps_bridge_prompted = False

        # PhotoCraft local control bridge status & one-click setup banner
        self.row_photocraft_bridge_widget = QWidget()
        self.row_photocraft_bridge_widget.setObjectName("TipBanner")
        row_pc_bridge = QVBoxLayout(self.row_photocraft_bridge_widget)
        row_pc_bridge.setContentsMargins(10, 8, 10, 8)
        row_pc_bridge.setSpacing(4)
        self.lbl_pc_bridge_status = QLabel("")
        self.lbl_pc_bridge_status.setWordWrap(True)
        self.lbl_pc_bridge_status.setObjectName("StatusHint")
        row_pc_bridge.addWidget(self.lbl_pc_bridge_status)
        row_pc_bridge_btns = QHBoxLayout()
        row_pc_bridge_btns.setSpacing(8)
        self.btn_pc_bridge_enable = QPushButton(i18n.tr("启用同步桥"))
        self.btn_pc_bridge_enable.clicked.connect(self._on_pc_bridge_enable)
        self.btn_pc_bridge_recheck = QPushButton(i18n.tr("重新检测"))
        self.btn_pc_bridge_recheck.clicked.connect(self._on_pc_bridge_recheck)
        self.btn_pc_bridge_restart = QPushButton(i18n.tr("重启 PhotoCraft"))
        self.btn_pc_bridge_restart.clicked.connect(self._on_pc_bridge_restart)
        self.btn_pc_bridge_disable = QPushButton(i18n.tr("关闭同步桥"))
        self.btn_pc_bridge_disable.clicked.connect(self._on_pc_bridge_disable)
        row_pc_bridge_btns.addWidget(self.btn_pc_bridge_enable)
        row_pc_bridge_btns.addWidget(self.btn_pc_bridge_recheck)
        row_pc_bridge_btns.addWidget(self.btn_pc_bridge_restart)
        row_pc_bridge_btns.addWidget(self.btn_pc_bridge_disable)
        row_pc_bridge_btns.addStretch()
        row_pc_bridge.addLayout(row_pc_bridge_btns)
        cl_sync.addWidget(self.row_photocraft_bridge_widget)
        self.row_photocraft_bridge_widget.hide()

        page_sync.addWidget(card_sync)


