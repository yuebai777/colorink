"""Fullscreen and region grayscale filter controls."""

from __future__ import annotations

from ui.lazy_views import mounted
from ui.window.exit_state import editable
from PyQt6.QtCore import QTimer

from core import config
from core.logging_utils import get_logger

_logger = get_logger("grayscale")


class GrayscaleMixin:

    def showEvent(self, event):
        super().showEvent(event)
        # Let show(), raise_() and the floating panels finish changing Z order.
        QTimer.singleShot(0, self._restore_grayscale_order)

    def _restore_grayscale_order(self) -> None:
        if not self.isVisible():
            return
        for name in ("grayscale_overlay", "region_grayscale_overlay"):
            controller = mounted(self, name)
            # System-wide Magnification has no overlay windows.
            raise_overlays = getattr(controller, "raise_overlays", None)
            if callable(raise_overlays) and controller.is_active:
                raise_overlays()

    def _apply_grayscale_settings_from_cfg(self) -> None:
        """Synchronize fullscreen and region grayscale controllers with ``self.cfg``."""
        if mounted(self, 'grayscale_overlay') is None and mounted(self, 'region_grayscale_overlay') is None:
            return
        new_backend = self.cfg.get("grayscaleFilterBackend", "dcomp")
        if new_backend not in ("dcomp", "mag"):
            new_backend = "dcomp"
        from core.dcomp_grayscale import VALID_DCOMP_PRESENT_MODES, VALID_INSPECTION_MODES

        new_present_mode = self.cfg.get("grayscaleDcompPresentMode", "gdi")
        if new_present_mode not in VALID_DCOMP_PRESENT_MODES:
            new_present_mode = "gdi"
        new_mode = self.cfg.get("grayscaleFilterMode", "oklch")
        if new_mode not in VALID_INSPECTION_MODES:
            new_mode = "oklch"
        new_region_mode = self.cfg.get("regionGrayscaleFilterMode", "oklch")
        if new_region_mode not in VALID_INSPECTION_MODES:
            new_region_mode = "oklch"
        cls_name = type(self.grayscale_overlay).__name__
        if cls_name == "MagFilterController":
            current_backend = "mag"
        else:
            current_backend = "dcomp"

        was_fs_active = self.grayscale_overlay.is_active is True
        if new_backend != current_backend:
            self.grayscale_overlay.set_active(False)
            close_fn = getattr(self.grayscale_overlay, "close", None)
            if callable(close_fn):
                close_fn()
            if new_backend == "mag":
                from core.mag_grayscale import MagFilterController
                self.grayscale_overlay = MagFilterController(mode="luma")
            else:  # dcomp
                from core.dcomp_grayscale import DCompGrayscaleController
                dcomp_ctrl = DCompGrayscaleController(mode=new_mode)
                if dcomp_ctrl.is_available and dcomp_ctrl.is_healthy:
                    self.grayscale_overlay = dcomp_ctrl
                else:
                    from core.mag_grayscale import MagFilterController
                    self.grayscale_overlay = MagFilterController(mode="luma")
        screen_target = self.cfg.get("grayscaleFilterScreen", "all")
        self.grayscale_overlay.set_target(screen_target)
        set_present_fn = getattr(self.grayscale_overlay, "set_present_mode", None)
        if callable(set_present_fn):
            set_present_fn(new_present_mode)
        self.grayscale_overlay.set_mode(
            "luma" if new_backend == "mag" else new_mode
        )
        if new_backend != current_backend and was_fs_active:
            if not self.grayscale_overlay.set_active(True):
                err = getattr(self.grayscale_overlay, "last_error", "")
                if err:
                    self._warn_grayscale("灰度滤镜", err)
        region_ctrl = getattr(self, "region_grayscale_overlay", None)
        if region_ctrl is not None:
            from core.region_grayscale import (
                active_region_tuples,
                read_region_entries_from_config,
            )
            region_ctrl.set_backend("mag" if new_backend == "mag" else "auto")
            region_ctrl.set_target(screen_target)
            region_set_present_fn = getattr(region_ctrl, "set_present_mode", None)
            if callable(region_set_present_fn):
                region_set_present_fn(new_present_mode)
            region_ctrl.set_mode("luma" if new_backend == "mag" else new_region_mode)
            region_ctrl.set_regions(active_region_tuples(read_region_entries_from_config(self.cfg)))
        sync_ui = getattr(self, "_sync_sidebar_grayscale_ui", None)
        if callable(sync_ui):
            sync_ui()

    def _sync_sidebar_grayscale_ui(self) -> None:
        sidebar = mounted(self, 'settings_sidebar')
        if sidebar is None:
            return
        refresh_region = getattr(sidebar, "_refresh_grayscale_region_ui", None)
        if callable(refresh_region):
            refresh_region()
        refresh_status = getattr(sidebar, "_refresh_grayscale_status_ui", None)
        if callable(refresh_status):
            refresh_status()

    @editable
    def toggle_fullscreen_grayscale(self) -> bool:
        """Toggle the fullscreen grayscale filter with automatic Mag fallback."""
        fs_ctrl = getattr(self, "grayscale_overlay", None)
        if fs_ctrl is None or getattr(self, "_grayscale_toggling", False):
            return False
        self._grayscale_toggling = True
        try:
            region_ctrl = getattr(self, "region_grayscale_overlay", None)
            if region_ctrl is not None and region_ctrl.is_active:
                region_ctrl.set_active(False)
            result = fs_ctrl.toggle()
            if result is False:
                from core.mag_grayscale import MagFilterController
                cur_mode = self.cfg.get("grayscaleFilterMode", "oklch")
                dcomp_only = cur_mode not in ("oklch", "luma")
                if not isinstance(fs_ctrl, MagFilterController):
                    if dcomp_only:
                        err = getattr(fs_ctrl, "last_error", "")
                        msg = "当前检视滤镜模式仅支持 DComp 显存直通后端，Windows Magnifier 仅支持 Luma 灰度。"
                        if err:
                            msg = f"{msg}\n{err}"
                        self._warn_grayscale("灰度滤镜", msg)
                        self._sync_sidebar_grayscale_ui()
                        return False
                    backend_name = type(fs_ctrl).__name__
                    err = getattr(fs_ctrl, "last_error", "")
                    _logger.warning("Grayscale backend %s failed (%s), falling back to Mag backend", backend_name, err)
                    mag_ctrl = MagFilterController(mode="luma")
                    if mag_ctrl.is_available:
                        try:
                            fs_ctrl.set_active(False)
                            close_fn = getattr(fs_ctrl, "close", None)
                            if callable(close_fn):
                                close_fn()
                        except Exception:
                            pass
                        self.grayscale_overlay = mag_ctrl
                        self.cfg["grayscaleFilterBackend"] = "mag"
                        config.save_hotkey_config(self.cfg)
                        result = self.grayscale_overlay.toggle()
                        if result:
                            _logger.info("Successfully fell back to Mag filter backend")
                            self._sync_sidebar_grayscale_ui()
                            return True
                err = getattr(self.grayscale_overlay, "last_error", "")
                if err:
                    self._warn_grayscale("灰度滤镜", err)
            self._sync_sidebar_grayscale_ui()
            return bool(result)
        except Exception as exc:
            _logger.warning("Fullscreen grayscale toggle error: %s", exc)
            from core.mag_grayscale import MagFilterController
            cur_mode = self.cfg.get("grayscaleFilterMode", "oklch")
            if (cur_mode in ("oklch", "luma")
                    and not isinstance(getattr(self, "grayscale_overlay", None), MagFilterController)):
                try:
                    mag_ctrl = MagFilterController(mode="luma")
                    if mag_ctrl.is_available:
                        self.grayscale_overlay = mag_ctrl
                        self.cfg["grayscaleFilterBackend"] = "mag"
                        config.save_hotkey_config(self.cfg)
                        if self.grayscale_overlay.toggle():
                            self._sync_sidebar_grayscale_ui()
                            return True
                except Exception:
                    pass
            self._warn_grayscale("灰度滤镜", f"切换失败: {exc}")
            self._sync_sidebar_grayscale_ui()
            return False
        finally:
            self._grayscale_toggling = False

    def _is_visible_on_active_screen(self) -> bool:
        from PyQt6.QtWidgets import QApplication, QWidget

        if not isinstance(self, QWidget):
            return False
        if not self.isVisible() or self.isMinimized():
            return False
        screens = QApplication.screens()
        if screens:
            rect = self.frameGeometry()
            if not rect.isValid() or rect.isEmpty():
                rect = self.geometry()
            if not any(screen.geometry().intersects(rect) for screen in screens):
                return False
        return True

    def _warn_grayscale(self, title: str, message: str) -> None:
        from PyQt6.QtWidgets import QMessageBox, QSystemTrayIcon

        if self._is_visible_on_active_screen():
            QMessageBox.warning(self, title, message)
            return
        _logger.warning("%s: %s", title, message)
        tray = getattr(self, "tray_icon", None)
        show_msg = getattr(tray, "showMessage", None)
        if callable(show_msg):
            try:
                if not isinstance(tray, QSystemTrayIcon) or (
                    QSystemTrayIcon.isSystemTrayAvailable() and tray.isVisible()
                ):
                    show_msg(title, message, QSystemTrayIcon.MessageIcon.Warning, 6000)
            except Exception:
                pass

    def _sync_sidebar_grayscale_mode_combo(self, scope: str, mode: str) -> None:
        sidebar = mounted(self, 'settings_sidebar')
        if sidebar is None:
            return
        attr = "combo_region_grayscale_mode" if scope == "region" else "combo_grayscale_mode"
        combo = mounted(sidebar, attr)
        if combo is None:
            return
        combo.blockSignals(True)
        pos = combo.findData(mode)
        if pos >= 0:
            combo.setCurrentIndex(pos)
        combo.blockSignals(False)

    @editable
    def set_inspection_default_mode(self, mode: str, *, scope: str) -> bool:
        """Persist the default inspection mode for 'fullscreen' or 'region' independently."""
        from core.dcomp_grayscale import VALID_INSPECTION_MODES

        if mode not in VALID_INSPECTION_MODES:
            return False
        backend = self.cfg.get("grayscaleFilterBackend", "dcomp")
        fs_ctrl = getattr(self, "grayscale_overlay", None)
        if (backend == "mag" or type(fs_ctrl).__name__ == "MagFilterController") and mode not in ("oklch", "luma"):
            self._warn_grayscale(
                "检视滤镜",
                "当前检视滤镜模式仅支持 DComp 显存直通后端，Windows Magnifier 仅支持 Luma 灰度。",
            )
            return False
        cfg_key = "regionGrayscaleFilterMode" if scope == "region" else "grayscaleFilterMode"
        self.cfg[cfg_key] = mode
        config.save_hotkey_config(self.cfg)
        apply_fn = getattr(self, "_apply_grayscale_settings_from_cfg", None)
        if callable(apply_fn):
            apply_fn()
        self._sync_sidebar_grayscale_mode_combo(scope, mode)
        sync_ui = getattr(self, "_sync_sidebar_grayscale_ui", None)
        if callable(sync_ui):
            sync_ui()
        return True

    @editable
    def activate_inspection_mode(
        self,
        mode: str,
        *,
        scope: str | None = None,
        toggle_if_same: bool = True,
    ) -> bool:
        """Jump straight into *mode* on *scope* (or toggle off if already active with it)."""
        from core.dcomp_grayscale import VALID_INSPECTION_MODES

        if mode not in VALID_INSPECTION_MODES:
            return False
        fs_ctrl = getattr(self, "grayscale_overlay", None)
        rg_ctrl = getattr(self, "region_grayscale_overlay", None)
        fs_active = bool(getattr(fs_ctrl, "is_active", False))
        rg_active = bool(getattr(rg_ctrl, "is_active", False))
        target_scope = scope if scope in ("fullscreen", "region") else ("region" if rg_active else "fullscreen")
        cfg_key = "regionGrayscaleFilterMode" if target_scope == "region" else "grayscaleFilterMode"
        current_mode = self.cfg.get(cfg_key, "oklch")
        target_active = rg_active if target_scope == "region" else fs_active

        backend = self.cfg.get("grayscaleFilterBackend", "dcomp")
        if (backend == "mag" or type(fs_ctrl).__name__ == "MagFilterController") and mode not in ("oklch", "luma"):
            self._warn_grayscale(
                "检视滤镜",
                "当前检视滤镜模式仅支持 DComp 显存直通后端，Windows Magnifier 仅支持 Luma 灰度。",
            )
            return False

        if toggle_if_same and target_active and current_mode == mode:
            ctrl = rg_ctrl if target_scope == "region" else fs_ctrl
            if ctrl is not None:
                ctrl.set_active(False)
            sync_ui = getattr(self, "_sync_sidebar_grayscale_ui", None)
            if callable(sync_ui):
                sync_ui()
            return False

        if not self.set_inspection_default_mode(mode, scope=target_scope):
            return False

        if target_scope == "region":
            if fs_active and fs_ctrl is not None:
                fs_ctrl.set_active(False)
            if rg_ctrl is None:
                return False
            if rg_active:
                rg_ctrl.set_mode(mode)
                sync_ui = getattr(self, "_sync_sidebar_grayscale_ui", None)
                if callable(sync_ui):
                    sync_ui()
                return True
            return bool(self.toggle_region_grayscale())

        if rg_active and rg_ctrl is not None:
            rg_ctrl.set_active(False)
        if fs_ctrl is None:
            return False
        if fs_active:
            fs_ctrl.set_mode(mode)
            sync_ui = getattr(self, "_sync_sidebar_grayscale_ui", None)
            if callable(sync_ui):
                sync_ui()
            return True
        return bool(self.toggle_fullscreen_grayscale())

    def deactivate_inspection_filters(self) -> None:
        """Turn off whichever inspection filter scope is currently active."""
        for name in ("grayscale_overlay", "region_grayscale_overlay"):
            ctrl = getattr(self, name, None)
            if ctrl is not None and getattr(ctrl, "is_active", False):
                ctrl.set_active(False)
        sync_ui = getattr(self, "_sync_sidebar_grayscale_ui", None)
        if callable(sync_ui):
            sync_ui()

    def _ensure_inspection_quick_picker(self):
        picker = getattr(self, "_inspection_quick_picker", None)
        if picker is None:
            from ui.inspection_quick_picker import InspectionQuickPicker

            picker = InspectionQuickPicker(None)

            def _on_mode(mode: str, scope: str) -> None:
                self.activate_inspection_mode(mode, scope=scope)
                self.dismiss_inspection_quick_picker()

            def _on_default(mode: str, scope: str) -> None:
                self.set_inspection_default_mode(mode, scope=scope)

            def _on_turn_off() -> None:
                self.deactivate_inspection_filters()
                self.dismiss_inspection_quick_picker()

            def _on_dismissed() -> None:
                active = getattr(self, "_active_popup", None)
                if active is None or active.shield is not None:
                    from core import global_hotkeys

                    global_hotkeys.set_outside_click_watch_enabled(False)

            picker.modeActivated.connect(_on_mode)
            picker.defaultModeRequested.connect(_on_default)
            picker.turnOffRequested.connect(_on_turn_off)
            picker.dismissed.connect(_on_dismissed)
            self._inspection_quick_picker = picker
        return picker

    @editable
    def toggle_inspection_quick_picker(self, cursor_pos=None) -> bool:
        """Toggle the non-activating pen-tip inspection filter quick picker."""
        picker = self._ensure_inspection_quick_picker()
        if picker.isVisible():
            return self.dismiss_inspection_quick_picker()
        from PyQt6.QtCore import QPoint
        from PyQt6.QtGui import QCursor
        from core import global_hotkeys
        from ui.panels.transitions import cancel_window_animations, reveal_floating_window

        fs_ctrl = getattr(self, "grayscale_overlay", None)
        rg_ctrl = getattr(self, "region_grayscale_overlay", None)
        backend = self.cfg.get("grayscaleFilterBackend", "dcomp")
        if type(fs_ctrl).__name__ == "MagFilterController":
            backend = "mag"
        dark = True
        pal_fn = getattr(self, "palette", None)
        if callable(pal_fn):
            try:
                dark = pal_fn().window().color().lightness() < 128
            except Exception:
                dark = True
        picker.sync_state(
            backend=backend,
            fs_mode=self.cfg.get("grayscaleFilterMode", "oklch"),
            rg_mode=self.cfg.get("regionGrayscaleFilterMode", "oklch"),
            fs_active=bool(getattr(fs_ctrl, "is_active", False)),
            rg_active=bool(getattr(rg_ctrl, "is_active", False)),
            dark=dark,
            auto_scope=True,
        )
        pos = cursor_pos if isinstance(cursor_pos, QPoint) else QCursor.pos()
        cancel_window_animations(picker, restore_opacity=1.0)
        picker.position_near_cursor(pos)
        reveal_floating_window(
            picker,
            lambda: (picker.show(), picker.raise_()),
            duration_ms=75,
        )
        global_hotkeys.set_outside_click_watch_enabled(True)
        return True

    def dismiss_inspection_quick_picker(self) -> bool:
        """Hide the pen-tip inspection filter quick picker cleanly."""
        picker = getattr(self, "_inspection_quick_picker", None)
        if picker is None or not picker.isVisible():
            return False
        from ui.panels.transitions import cancel_window_animations, spawn_fade_out_ghost

        cancel_window_animations(picker, restore_opacity=1.0)
        spawn_fade_out_ghost(picker, duration_ms=65)
        picker.hide()
        return True

    @editable
    def toggle_region_grayscale(self) -> bool:
        """Toggle the window/region grayscale filter (maximized by default or custom regions)."""
        region_ctrl = getattr(self, "region_grayscale_overlay", None)
        if region_ctrl is None or getattr(self, "_grayscale_toggling", False):
            return False
        self._grayscale_toggling = True
        try:
            # Deactivate fullscreen grayscale first if we are about to activate region grayscale
            if not region_ctrl.is_active:
                fs_ctrl = getattr(self, "grayscale_overlay", None)
                if fs_ctrl is not None and fs_ctrl.is_active:
                    fs_ctrl.set_active(False)
                from core.region_grayscale import (
                    active_region_tuples,
                    read_region_entries_from_config,
                )
                if self.cfg.get("grayscaleFilterBackend", "dcomp") != "mag":
                    from core.dcomp_grayscale import VALID_INSPECTION_MODES

                    rg_mode = self.cfg.get("regionGrayscaleFilterMode", "oklch")
                    if rg_mode not in VALID_INSPECTION_MODES:
                        rg_mode = "oklch"
                    region_ctrl.set_mode(rg_mode)
                entries = read_region_entries_from_config(self.cfg)
                region_ctrl.set_regions(active_region_tuples(entries))
            ok = region_ctrl.toggle()
            if not ok and region_ctrl.last_error:
                self._warn_grayscale("区域灰度滤镜", region_ctrl.last_error)
            self._sync_sidebar_grayscale_ui()
            return ok
        except Exception as exc:
            self._warn_grayscale("区域灰度滤镜", f"切换区域灰度失败: {exc}")
            self._sync_sidebar_grayscale_ui()
            return False
        finally:
            self._grayscale_toggling = False

    def _ensure_region_grayscale_selector(self):
        selector = getattr(self, "region_grayscale_selector", None)
        if selector is None:
            from ui.region_grayscale_selector import RegionGrayscaleSelector
            selector = RegionGrayscaleSelector(None)
            selector.regionsSelected.connect(self._on_grayscale_regions_selected)
            selector.regionReplaced.connect(self._on_grayscale_region_replaced)
            selector.regionReset.connect(self._on_grayscale_region_reset)
            selector.canceled.connect(self._on_grayscale_selection_canceled)
            self.region_grayscale_selector = selector
        return selector

    def _restore_after_region_selection(self, activate_region: bool | None = None) -> None:
        resume = getattr(self, "_resume_grayscale_after_select", None)
        self._resume_grayscale_after_select = None

        if activate_region is True:
            region_ctrl = getattr(self, "region_grayscale_overlay", None)
            if region_ctrl is not None and not region_ctrl.is_active:
                fs_ctrl = getattr(self, "grayscale_overlay", None)
                if fs_ctrl is not None and fs_ctrl.is_active:
                    fs_ctrl.set_active(False)
                if not region_ctrl.set_active(True):
                    err = getattr(region_ctrl, "last_error", "")
                    if err:
                        self._warn_grayscale("区域灰度滤镜", err)
        elif activate_region is None:
            if resume == "region":
                region_ctrl = getattr(self, "region_grayscale_overlay", None)
                if region_ctrl is not None and not region_ctrl.is_active:
                    if not region_ctrl.set_active(True):
                        err = getattr(region_ctrl, "last_error", "")
                        if err:
                            self._warn_grayscale("区域灰度滤镜", err)
            elif resume == "fullscreen":
                fs_ctrl = getattr(self, "grayscale_overlay", None)
                if fs_ctrl is not None and not fs_ctrl.is_active:
                    fs_ctrl.set_active(True)

        if getattr(self, "_restore_settings_after_select", False):
            self._restore_settings_after_select = False
            sw = getattr(self, "settings_window", None)
            if sw is not None:
                sw.show()
                sw.raise_()
        self._sync_sidebar_grayscale_ui()

    @editable
    def apply_grayscale_regions(self, entries: list, activate: bool = False) -> list[dict]:
        """Persist region entries and sync the live RegionGrayscaleController + sidebar."""
        from core.region_grayscale import (
            active_region_tuples,
            write_regions_to_config,
        )
        normalized = write_regions_to_config(self.cfg, entries)
        config.save_hotkey_config(self.cfg)
        region_ctrl = getattr(self, "region_grayscale_overlay", None)
        if region_ctrl is not None:
            if activate:
                fs_ctrl = getattr(self, "grayscale_overlay", None)
                if fs_ctrl is not None and fs_ctrl.is_active:
                    fs_ctrl.set_active(False)
            region_ctrl.set_regions(active_region_tuples(normalized))
            if activate and not region_ctrl.is_active:
                region_ctrl.set_active(True)
        self._sync_sidebar_grayscale_ui()
        return normalized

    @editable
    def start_select_grayscale_region(self, replace_index: int | None = None) -> None:
        """Launch the interactive fullscreen multi-region selector for the grayscale filter."""
        from core.region_grayscale import read_region_entries_from_config

        selector = self._ensure_region_grayscale_selector()

        region_ctrl = getattr(self, "region_grayscale_overlay", None)
        fs_ctrl = getattr(self, "grayscale_overlay", None)
        if region_ctrl is not None and region_ctrl.is_active:
            self._resume_grayscale_after_select = "region"
            region_ctrl.set_active(False)
        elif fs_ctrl is not None and fs_ctrl.is_active:
            self._resume_grayscale_after_select = "fullscreen"
            fs_ctrl.set_active(False)
        else:
            self._resume_grayscale_after_select = None

        sw = getattr(self, "settings_window", None)
        if sw is not None and sw.isVisible():
            self._restore_settings_after_select = True
            sw.hide()
        else:
            self._restore_settings_after_select = False

        entries = read_region_entries_from_config(self.cfg)
        self._selecting_replace_index = replace_index
        selector.start_selection(regions=entries, replace_index=replace_index)

    @editable
    def _on_grayscale_regions_selected(self, selected_entries: list) -> None:
        """Persist multi-region selection (preserving disabled rows) and activate region grayscale."""
        from core.region_grayscale import read_region_entries_from_config
        existing = read_region_entries_from_config(self.cfg)
        disabled_entries = [dict(e) for e in existing if not e.get("enabled", True)]
        merged = list(selected_entries) + disabled_entries
        self.apply_grayscale_regions(merged, activate=False)
        self._restore_after_region_selection(activate_region=True)

    @editable
    def _on_grayscale_region_replaced(
        self, index: int, x: int, y: int, width: int, height: int
    ) -> None:
        """Replace a single existing region entry while keeping others and its name intact."""
        from core.region_grayscale import read_region_entries_from_config
        entries = read_region_entries_from_config(self.cfg)
        new_entry: dict = {
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "enabled": True,
        }
        if 0 <= index < len(entries):
            old_name = entries[index].get("name", "")
            if old_name:
                new_entry["name"] = old_name
            entries[index] = new_entry
        else:
            entries.append(new_entry)
        self.apply_grayscale_regions(entries, activate=False)
        self._restore_after_region_selection(activate_region=True)

    @editable
    def _on_grayscale_region_reset(self) -> None:
        """Callback when user resets to maximized inside the region selector."""
        self.reset_grayscale_region_to_maximized()
        self._restore_after_region_selection(activate_region=False)

    def _on_grayscale_selection_canceled(self) -> None:
        self._restore_after_region_selection(activate_region=None)

    @editable
    def reset_grayscale_region_to_maximized(self) -> None:
        """Reset the region grayscale filter to its default frameless maximized window."""
        self.apply_grayscale_regions([], activate=False)
