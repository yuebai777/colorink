"""Update check / download / config management for the settings sidebar.

Extracted from ``ui.settings_sidebar``: the About page's update worker flow,
self-update/download helpers, language switch and config import/export/reset.
"""

import json
import os
import sys
import webbrowser

from ui.window.exit_state import editable
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
)

from core import autostart as autostart  # Compatibility for callers patching the old API.
from core import config, drawing_startup, i18n, updater


class UpdatePanelMixin:

    def on_check_update(self):
        """Run the update check on a worker thread, then show a dialog."""
        if getattr(self, "_update_worker", None) is not None:
            return  # Already running
        self.btn_check_update.setEnabled(False)
        self.btn_check_update.setText(i18n.tr("检查中..."))
        worker = _UpdateWorker(self)
        worker.done.connect(self._on_update_result)
        # Keep a reference alive until the signal fires; QThread auto-deletes
        # via finished->deleteLater once we let go in the slot.
        worker.finished.connect(worker.deleteLater)
        self._update_worker = worker
        worker.start()

    @editable
    def _on_update_result(self, result: dict):
        self.btn_check_update.setEnabled(True)
        self.btn_check_update.setText(i18n.tr("检查更新"))
        self._update_worker = None
        self.prompt_update(result)

    @staticmethod
    def _flavor_display_name(flavor: str) -> str:
        if flavor == "installer":
            return i18n.tr("安装版")
        if flavor == "onedir":
            return i18n.tr("目录版")
        return i18n.tr("单文件版")

    @staticmethod
    def _pick_switch_flavor(current_flavor: str, assets: list[dict]) -> tuple[str | None, dict | None]:
        """Pick the best alternative flavor to offer as a secondary switch button."""
        if current_flavor == "installer":
            order = ("onefile", "onedir")
        elif current_flavor == "onefile":
            order = ("installer", "onedir")
        else:
            order = ("installer", "onefile")
        for cand in order:
            asset = updater.find_installer_asset(assets, flavor=cand)
            if asset is not None:
                return cand, asset
        return None, None

    @editable
    def prompt_update(self, result: dict):
        """Show the "new version available" dialog and act on the choice.

        Shared by the manual check and the tray-notification path so both
        offer the same in-app download flow.
        """
        if "error" in result:
            QMessageBox.warning(self, i18n.tr("检查更新"), self._update_error_text(result))
            return

        current = result.get("current_version", "?")
        latest = result.get("latest_version", "?")
        url = result.get("release_url", updater.GITHUB_URL)
        notes = result.get("release_notes", "")
        has_update = result.get("has_update", False)

        if has_update:
            current_flavor = updater.build_flavor(sys.executable)
            assets = result.get("assets", [])
            # Only offer a download button when a usable asset actually exists
            # for that flavor.  This prevents the “switch” button from sending
            # the user to a GitHub source archive when no onedir zip exists.
            current_asset = updater.find_installer_asset(assets, flavor=current_flavor)
            other_flavor, other_asset = self._pick_switch_flavor(current_flavor, assets)
            msg = (
                f"{i18n.tr('发现新版本')} {latest}！\n"
                f"{i18n.tr('当前版本')}: v{current}\n\n"
            )
            if notes:
                snippet = notes if len(notes) <= 600 else notes[:600] + "..."
                msg += f"{i18n.tr('更新内容:')}\n{snippet}\n\n"
            msg += i18n.tr("可一键下载安装包，或前往 GitHub 页面。")
            box = QMessageBox(self)
            box.setWindowTitle(i18n.tr("发现新版本"))
            box.setText(msg)
            dl_btn = None
            if current_asset is not None:
                dl_btn = box.addButton(
                    i18n.tr("下载更新 ({flavor})", flavor=self._flavor_display_name(current_flavor)),
                    QMessageBox.ButtonRole.AcceptRole,
                )
            switch_btn = None
            if other_asset is not None and other_flavor is not None:
                switch_btn = box.addButton(
                    i18n.tr("下载 {flavor}（切换）", flavor=self._flavor_display_name(other_flavor)),
                    QMessageBox.ButtonRole.ActionRole,
                )
            open_btn = box.addButton(i18n.tr("前往下载"), QMessageBox.ButtonRole.ActionRole)
            skip_btn = box.addButton(i18n.tr("跳过此版本"), QMessageBox.ButtonRole.ActionRole)
            box.addButton(i18n.tr("稍后"), QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if dl_btn is not None and clicked is dl_btn:
                self._download_release(result, flavor=current_flavor)
            elif switch_btn is not None and clicked is switch_btn and other_flavor is not None:
                self._download_release(result, flavor=other_flavor)
            elif clicked is open_btn:
                webbrowser.open(url)
            elif clicked is skip_btn:
                self.cfg["skippedUpdateVersion"] = latest
                self._persist_config()
        else:
            QMessageBox.information(
                self, i18n.tr("检查更新"),
                f"{i18n.tr('已是最新版本')} (v{current})"
            )

    def _update_error_text(self, result: dict) -> str:
        """Translate a structured updater error (source-as-key + detail)."""
        return i18n.tr(result.get("error", ""), detail=result.get("error_detail", ""))

    def _download_release(self, result: dict, flavor: str | None = None):
        """Download the picked release asset to a user-chosen path.

        ``flavor`` selects which build to download: ``"installer"``,
        ``"onefile"``, or ``"onedir"``. It defaults to the currently running build.
        """
        existing = getattr(self, "_download_worker", None)
        if existing is not None:
            try:
                if existing.isRunning():
                    return
            except RuntimeError:
                pass
        flavor = flavor or updater.build_flavor(sys.executable)
        asset = updater.find_installer_asset(result.get("assets", []), flavor=flavor)
        if asset is None:
            # No matching asset on the release — fall back to the page.
            webbrowser.open(result.get("release_url", updater.GITHUB_URL))
            return
        fallback_name = {
            "installer": "Colorink-Setup.exe",
            "onedir": "Colorink-Onedir.zip",
        }.get(flavor, "Colorink.exe")
        name = asset.get("name") or fallback_name
        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        is_zip = name.lower().endswith(".zip")
        is_setup = updater._is_setup_exe_name(name)
        file_filter = i18n.tr("更新包 (*.exe *.zip)") if is_zip else i18n.tr("程序 (*.exe)")
        dest, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("保存安装包"), os.path.join(default_dir, name), file_filter
        )
        if not dest:
            return
        # GitHub 对 release asset 提供 SHA-256 digest（"sha256:<hex>"）；
        # 有则校验，老资产没有 digest 时退回仅字节数校验。
        sha256 = None
        digest = asset.get("digest") or ""
        if isinstance(digest, str) and digest.startswith("sha256:"):
            sha256 = digest[len("sha256:"):].strip()
        # The actual downloaded flavor follows the resolved asset so an onedir
        # fallback to portable exe or a setup wizard is handled accurately.
        if is_setup:
            self._pending_download_flavor = "installer"
        elif is_zip:
            self._pending_download_flavor = "onedir"
        else:
            self._pending_download_flavor = "onefile"
        self._download_worker = _DownloadWorker(
            asset["url"], dest, asset.get("size"), self, sha256=sha256
        )
        self._download_worker.status.connect(self._on_download_status)
        self._download_worker.progress.connect(self._on_download_progress)
        self._download_worker.done.connect(self._on_download_done)
        self._download_worker.finished.connect(self._download_worker.deleteLater)
        self.btn_check_update.setText(i18n.tr("下载中"))
        self.btn_check_update.setEnabled(False)
        self._download_worker.start()

    def _on_download_status(self, status: str):
        self.btn_check_update.setText(i18n.tr(status))

    def _on_download_progress(self, downloaded: int, total: int):
        label = i18n.tr("下载中")
        if total:
            pct = int(downloaded * 100 / total)
            self.btn_check_update.setText(f"{label} {pct}%")
        else:
            self.btn_check_update.setText(f"{label} {downloaded // 1024}KB")

    def _flush_state_before_update(self):
        from ui.window.exit_state import prepare_exit
        prepare_exit(self._parent or self, self)

    @editable
    def _on_download_done(self, result: dict):
        self.btn_check_update.setText(i18n.tr("检查更新"))
        self.btn_check_update.setEnabled(True)
        self._download_worker = None
        downloaded_flavor = getattr(self, "_pending_download_flavor", None) or updater.build_flavor(sys.executable)
        self._pending_download_flavor = None
        if "error" in result:
            QMessageBox.warning(self, i18n.tr("下载失败"), self._update_error_text(result))
            return
        path = result["path"]
        is_zip = path.lower().endswith(".zip")
        is_setup = updater._is_setup_exe_name(path)
        current_flavor = updater.build_flavor(sys.executable)
        same_flavor = downloaded_flavor == current_flavor
        can_update = same_flavor and updater.can_self_update(sys.executable)
        # Validate that the saved file extension/marker matches its update path.
        if (downloaded_flavor == "onedir") != is_zip:
            can_update = False
        if downloaded_flavor == "installer" and not path.lower().endswith(".exe"):
            can_update = False
        if downloaded_flavor == "onefile" and is_setup:
            can_update = False

        box = QMessageBox(self)
        box.setWindowTitle(i18n.tr("下载完成"))
        text = i18n.tr("已下载到:\n{path}", path=path)
        if not same_flavor:
            if downloaded_flavor == "installer":
                text += "\n\n" + i18n.tr(
                    "这是安装程序。点击「立即运行」将启动安装向导。"
                )
            elif is_zip:
                text += "\n\n" + i18n.tr(
                    "这是 onedir 版。请先退出当前 Colorink，解压 zip 后运行其中的 Colorink.exe 以切换。"
                )
            else:
                text += "\n\n" + i18n.tr(
                    "这是 onefile 版。请先退出当前 Colorink，再运行该文件以切换。"
                )
        box.setText(text)
        install_btn = None
        if can_update:
            install_btn = box.addButton(i18n.tr("更新并重启"), QMessageBox.ButtonRole.AcceptRole)
        folder_btn = box.addButton(i18n.tr("打开所在文件夹"), QMessageBox.ButtonRole.ActionRole)
        run_btn = None
        if not is_zip:
            run_btn = box.addButton(i18n.tr("立即运行"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(i18n.tr("关闭"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if install_btn is not None and clicked is install_btn:
            # The installer can request shutdown as soon as it starts.
            try:
                self._flush_state_before_update()
            except Exception as exc:  # noqa: BLE001 - any save error must stop the handoff
                QMessageBox.warning(
                    self, i18n.tr("更新并重启"), i18n.tr("保存失败：{detail}", detail=exc)
                )
                return
            from ui.window.exit_state import cancel_exit
            launch = {'installer': updater.launch_installer_update, 'onedir': updater.launch_onedir_update}
            try:
                launched = launch.get(downloaded_flavor, updater.launch_self_replace)(path, sys.executable)
            except Exception as exc:
                cancel_exit(self._parent or self)
                QMessageBox.warning(self, i18n.tr("更新并重启"), str(exc))
                return
            if launched:
                import logging as _logging
                for _name in ("colorink", ""):
                    for _h in list(_logging.getLogger(_name).handlers):
                        try:
                            _h.flush()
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
                return
            cancel_exit(self._parent or self)
            os.startfile(path)
        elif clicked is folder_btn:
            os.startfile(os.path.dirname(path))
        elif clicked is run_btn:
            os.startfile(path)

    def on_about_author(self):
        """Open the author's Bilibili homepage in the default browser."""
        webbrowser.open(updater.BILIBILI_URL)

    def on_view_source(self):
        """Open the GitHub source repository in the default browser.

        GPL-3.0 compliance: the distributed copies must point users to the
        complete corresponding source, which lives in the GitHub repo.
        """
        webbrowser.open(updater.GITHUB_URL)

    def on_open_sponsors(self):
        """Open the sponsor honour roll, reusing a live instance if one is up.

        Non-modal on purpose: the roll is something to read *while* tweaking
        settings, and an application-modal ``exec()`` would also make the
        reuse guard below unreachable.

        The host window is the ``SettingsWindow`` (this mixin is only ever
        built into its sidebar), which gives the dialog the right parent —
        stacking above the settings chrome, and being hidden together with it.
        It is ``None`` on paths that build the sidebar without that window; the
        dialog tolerates that.
        """
        from ui.sponsor_hall import SponsorHallDialog

        existing = getattr(self, "_sponsor_dialog", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
                # Closed earlier — drop it so repeated open/close cycles do not
                # pile up children on the settings window.
                existing.deleteLater()
            except RuntimeError:
                pass  # wrapped C++ object already gone

        dialog = SponsorHallDialog(self.window())
        self._sponsor_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    @editable
    def _on_check_updates_toggled(self, checked: bool):
        self.cfg["checkUpdatesOnStartup"] = bool(checked)
        self._persist_config()

    @editable
    def _on_language_changed(self, _index=None):
        # Read currentData() rather than the signal argument: PyQt6's
        # currentIndexChanged is overloaded (int / str) and the bound overload
        # can differ, so the argument is unreliable.
        lang = self.cmb_language.currentData()
        if not lang:
            return
        self.cfg["language"] = lang
        self._persist_config()
        i18n.set_language(i18n.resolve_language(lang))
        self.retranslate()
        parent = getattr(self, "_parent", None)
        if parent is not None and hasattr(parent, "retranslate"):
            parent.retranslate()

    def export_config(self):
        default_name = os.path.join(os.path.expanduser("~"), "Colorink-配置.json")
        path, _ = QFileDialog.getSaveFileName(self, i18n.tr("导出配置"), default_name, i18n.tr("JSON 文件 (*.json)"))
        if not path:
            return
        try:
            config.export_settings_to_file(self.cfg, path)
            QMessageBox.information(self, i18n.tr("导出配置"), i18n.tr("配置已导出到：\n{path}", path=path))
        except Exception as e:
            QMessageBox.warning(self, i18n.tr("导出配置"), i18n.tr("导出失败：{e}", e=e))

    @editable
    def import_config(self):
        path, _ = QFileDialog.getOpenFileName(self, i18n.tr("导入配置"), os.path.expanduser("~"), i18n.tr("JSON 文件 (*.json)"))
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("format") == config.SETTINGS_EXPORT_FORMAT:
                imported = config.import_settings(data)
            else:
                # Legacy raw config (pre-envelope): merge + migrate + normalize.
                if not isinstance(data, dict):
                    raise ValueError(i18n.tr("配置文件格式不正确"))
                imported = config.merge_imported_config(data)
        except ValueError as e:
            QMessageBox.warning(self, i18n.tr("导入配置"), str(e))
            return
        except Exception as e:
            QMessageBox.warning(self, i18n.tr("导入配置"), i18n.tr("读取失败：{e}", e=e))
            return
        # Older backups stored the grip switch. Import the layout, not an
        # active edit session without its editor.
        imported["panelDrag"] = False
        def imported_notice():
            message = (i18n.tr("配置已导入。已保留本机的随绘画软件启动设置。")
                       if drawing_startup.startup_mode(self.cfg) == "drawing"
                       else i18n.tr("配置已导入并生效。"))
            QMessageBox.information(self, i18n.tr("导入配置"), message)

        self._commit_startup(drawing_startup.import_config, imported=imported, on_success=imported_notice)

    @editable
    def reset_config(self):
        answer = QMessageBox.question(
            self,
            i18n.tr("恢复默认"),
            (i18n.tr("恢复默认设置将关闭随绘画软件启动，并清空已选软件。继续吗？")
             if drawing_startup.startup_mode(self.cfg) == "drawing"
             else i18n.tr("确定要恢复所有设置为默认值吗？")),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._commit_startup(drawing_startup.reset_config, on_success=lambda:
                             QMessageBox.information(self, i18n.tr("恢复默认"), i18n.tr("设置已恢复为默认值。")))


    def _show_onboarding(self):
        from ui.onboarding import OnboardingDialog

        owner = self._parent
        try:
            config._checked_settings()
            flush = getattr(owner, "_flush_module_config_save", None)
            if callable(flush):
                flush()
            self._persist_config(checked=True)
            cfg, _ = drawing_startup._latest()
        except (config.StartupConfigError, drawing_startup.StartupError, OSError, TypeError, ValueError):
            QMessageBox.warning(self, i18n.tr("新手引导"), i18n.tr("无法保存配置。请检查磁盘空间和写入权限。"))
            return
        guide = OnboardingDialog(cfg, self.window())
        if owner is not None:
            owner._onboarding_open = True
        try:
            saved = guide.exec()
        finally:
            guide.deleteLater()
            if owner is not None:
                owner._onboarding_open = False
        if saved:
            self.cfg.clear()
            self.cfg.update(cfg)
            self.refresh_ui()
            self.settingChanged.emit()

    def _build_about_card(self, parent_layout):
        card_about, cl_about = self._begin_card(parent_layout, i18n.tr("关于与更新"))

        row_version = QHBoxLayout()
        row_version.addWidget(QLabel(i18n.tr("当前版本")))
        self.lbl_version_value = QLabel(f"v{updater.APP_VERSION}")
        self.lbl_version_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row_version.addStretch()
        row_version.addWidget(self.lbl_version_value)
        cl_about.addLayout(row_version)

        row_about_actions = QGridLayout()
        row_about_actions.setSpacing(8)
        self.btn_check_update = QPushButton(i18n.tr("检查更新"))
        self.btn_check_update.clicked.connect(self.on_check_update)
        self.btn_about_author = QPushButton(i18n.tr("关于作者"))
        self.btn_about_author.clicked.connect(self.on_about_author)
        self.btn_view_source = QPushButton(i18n.tr("查看源码"))
        self.btn_view_source.setToolTip(i18n.tr("打开 GitHub 上的项目源码仓库"))
        self.btn_view_source.clicked.connect(self.on_view_source)
        # No inline tooltip here on purpose: the static catalog in
        # ``ui.settings.tooltips`` owns this button's tooltip, and
        # tests/test_settings_tooltips.py asserts the two stay identical.
        self.btn_sponsors = QPushButton(i18n.tr("鸣谢赞助者"))
        self.btn_sponsors.clicked.connect(self.on_open_sponsors)
        for i, button in enumerate((self.btn_check_update, self.btn_about_author,
                                    self.btn_view_source, self.btn_sponsors)):
            row_about_actions.addWidget(button, i // 2, i % 2)
        cl_about.addLayout(row_about_actions)
        self.btn_onboarding = QPushButton(i18n.tr("重新打开新手引导"))
        self.btn_onboarding.clicked.connect(self._show_onboarding)
        cl_about.addWidget(self.btn_onboarding)

        self.cb_check_updates = QCheckBox(i18n.tr("启动时自动检查更新"))
        self.cb_check_updates.setChecked(self.cfg.get("checkUpdatesOnStartup", True))
        self.cb_check_updates.toggled.connect(self._on_check_updates_toggled)
        cl_about.addWidget(self._make_setting_row(
            i18n.tr("启动自动检查更新"),
            i18n.tr("启动软件时在后台检查 GitHub 最新版本"),
            self.cb_check_updates,
        ))

        parent_layout.addWidget(card_about)
        return card_about

    def _build_config_card(self, parent_layout):
        card_config, cl_config = self._begin_card(parent_layout, i18n.tr("配置管理"))
        row_config_actions = QGridLayout()
        row_config_actions.setSpacing(8)
        self.btn_export_config = QPushButton(i18n.tr("导出配置"))
        self.btn_export_config.setToolTip(i18n.tr("把当前设置保存为 JSON 文件"))
        self.btn_export_config.clicked.connect(self.export_config)
        self.btn_import_config = QPushButton(i18n.tr("导入配置"))
        self.btn_import_config.setToolTip(i18n.tr("从 JSON 文件恢复设置"))
        self.btn_import_config.clicked.connect(self.import_config)
        self.btn_reset_config = QPushButton(i18n.tr("恢复默认"))
        self.btn_reset_config.setToolTip(i18n.tr("恢复全部设置为出厂默认值"))
        self.btn_reset_config.clicked.connect(self.reset_config)
        row_config_actions.addWidget(self.btn_export_config, 0, 0)
        row_config_actions.addWidget(self.btn_import_config, 0, 1)
        if i18n.get_language() == i18n.LANG_EN:
            row_config_actions.addWidget(self.btn_reset_config, 1, 0, 1, 2)
        else:
            row_config_actions.addWidget(self.btn_reset_config, 0, 2)
        cl_config.addLayout(row_config_actions)
        parent_layout.addWidget(card_config)
        return card_config

    def _build_about_page(self, page_about):
        # Keep 150% titles, version labels and paired actions within the viewport.
        # Forcing Segoe UI across CJK pages triggers expensive glyph fallback.
        if i18n.get_language() == i18n.LANG_EN:
            page_about.parentWidget().setObjectName("EnglishSystemPage")
        if hasattr(self, "_build_system_env_card"):
            self._build_system_env_card(page_about)
        self._build_config_card(page_about)
        self._build_about_card(page_about)


class _UpdateWorker(QThread):
    """Background worker that queries GitHub for the latest release."""

    done = pyqtSignal(dict)

    def run(self):  # noqa: D401 - QThread override
        self.done.emit(updater.check_for_update())


class _DownloadWorker(QThread):
    """Background worker that downloads a release asset to disk."""

    status = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    done = pyqtSignal(dict)

    def __init__(self, url: str, dest_path: str, total_size, parent=None,
                 sha256: str | None = None):
        super().__init__(parent)
        self._url = url
        self._dest_path = dest_path
        self._total_size = total_size
        self._sha256 = sha256

    def run(self):  # noqa: D401 - QThread override
        self.done.emit(updater.download_release(
            self._url,
            self._dest_path,
            total_size=self._total_size,
            progress_cb=lambda downloaded, total: self.progress.emit(downloaded, total),
            sha256=self._sha256,
            status_cb=self.status.emit,
        ))
