"""Fullscreen and region grayscale filter controls."""

from __future__ import annotations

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
            controller = getattr(self, name, None)
            # System-wide Magnification has no overlay windows.
            raise_overlays = getattr(controller, "raise_overlays", None)
            if callable(raise_overlays) and controller.is_active:
                raise_overlays()

    def _apply_grayscale_settings_from_cfg(self) -> None:
        """Synchronize fullscreen and region grayscale controllers with ``self.cfg``."""
        new_backend = self.cfg.get("grayscaleFilterBackend", "dcomp")
        if new_backend not in ("dcomp", "mag"):
            new_backend = "dcomp"
        new_mode = self.cfg.get("grayscaleFilterMode", "oklch")
        if new_mode not in ("oklch", "luma"):
            new_mode = "oklch"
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
        self.grayscale_overlay.set_mode(
            "luma" if new_backend == "mag" else new_mode
        )
        if new_backend != current_backend and was_fs_active:
            if not self.grayscale_overlay.set_active(True):
                err = getattr(self.grayscale_overlay, "last_error", "")
                if err:
                    from PyQt6.QtWidgets import QMessageBox
                    QMessageBox.warning(self, "灰度滤镜", err)
        region_ctrl = getattr(self, "region_grayscale_overlay", None)
        if region_ctrl is not None:
            from core.region_grayscale import (
                active_region_tuples,
                read_region_entries_from_config,
            )
            region_ctrl.set_backend("mag" if new_backend == "mag" else "auto")
            region_ctrl.set_target(screen_target)
            region_ctrl.set_mode("luma" if new_backend == "mag" else new_mode)
            region_ctrl.set_regions(active_region_tuples(read_region_entries_from_config(self.cfg)))
        sync_ui = getattr(self, "_sync_sidebar_grayscale_ui", None)
        if callable(sync_ui):
            sync_ui()

    def _sync_sidebar_grayscale_ui(self) -> None:
        sidebar = getattr(self, "settings_sidebar", None)
        if sidebar is None:
            return
        sidebar.cfg["grayscaleFilterRegions"] = list(self.cfg.get("grayscaleFilterRegions") or [])
        sidebar.cfg["grayscaleFilterRegion"] = self.cfg.get("grayscaleFilterRegion")
        refresh_region = getattr(sidebar, "_refresh_grayscale_region_ui", None)
        if callable(refresh_region):
            refresh_region()
        refresh_status = getattr(sidebar, "_refresh_grayscale_status_ui", None)
        if callable(refresh_status):
            refresh_status()

    def toggle_fullscreen_grayscale(self) -> bool:
        """Toggle the fullscreen grayscale filter with automatic Mag fallback."""
        fs_ctrl = getattr(self, "grayscale_overlay", None)
        if fs_ctrl is None:
            return False
        try:
            region_ctrl = getattr(self, "region_grayscale_overlay", None)
            if region_ctrl is not None and region_ctrl.is_active:
                region_ctrl.set_active(False)
            result = fs_ctrl.toggle()
            if result is False:
                from core.mag_grayscale import MagFilterController
                if not isinstance(fs_ctrl, MagFilterController):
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
                    from PyQt6.QtWidgets import QMessageBox
                    QMessageBox.warning(self, "灰度滤镜", err)
            self._sync_sidebar_grayscale_ui()
            return bool(result)
        except Exception as exc:
            _logger.warning("Fullscreen grayscale toggle error: %s", exc)
            from core.mag_grayscale import MagFilterController
            if not isinstance(getattr(self, "grayscale_overlay", None), MagFilterController):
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
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "灰度滤镜", f"切换失败: {exc}")
            self._sync_sidebar_grayscale_ui()
            return False

    def toggle_region_grayscale(self) -> bool:
        """Toggle the window/region grayscale filter (maximized by default or custom regions)."""
        region_ctrl = getattr(self, "region_grayscale_overlay", None)
        if region_ctrl is None:
            return False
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
                entries = read_region_entries_from_config(self.cfg)
                region_ctrl.set_regions(active_region_tuples(entries))
            ok = region_ctrl.toggle()
            if not ok and region_ctrl.last_error:
                from PyQt6.QtWidgets import QMessageBox
                QMessageBox.warning(self, "区域灰度滤镜", region_ctrl.last_error)
            self._sync_sidebar_grayscale_ui()
            return ok
        except Exception as exc:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "区域灰度滤镜", f"切换区域灰度失败: {exc}")
            self._sync_sidebar_grayscale_ui()
            return False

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
                        from PyQt6.QtWidgets import QMessageBox
                        QMessageBox.warning(self, "区域灰度滤镜", err)
        elif activate_region is None:
            if resume == "region":
                region_ctrl = getattr(self, "region_grayscale_overlay", None)
                if region_ctrl is not None and not region_ctrl.is_active:
                    if not region_ctrl.set_active(True):
                        err = getattr(region_ctrl, "last_error", "")
                        if err:
                            from PyQt6.QtWidgets import QMessageBox
                            QMessageBox.warning(self, "区域灰度滤镜", err)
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

    def _on_grayscale_regions_selected(self, selected_entries: list) -> None:
        """Persist multi-region selection (preserving disabled rows) and activate region grayscale."""
        from core.region_grayscale import read_region_entries_from_config
        existing = read_region_entries_from_config(self.cfg)
        disabled_entries = [dict(e) for e in existing if not e.get("enabled", True)]
        merged = list(selected_entries) + disabled_entries
        self.apply_grayscale_regions(merged, activate=False)
        self._restore_after_region_selection(activate_region=True)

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

    def _on_grayscale_region_reset(self) -> None:
        """Callback when user resets to maximized inside the region selector."""
        self.reset_grayscale_region_to_maximized()
        self._restore_after_region_selection(activate_region=False)

    def _on_grayscale_selection_canceled(self) -> None:
        self._restore_after_region_selection(activate_region=None)

    def reset_grayscale_region_to_maximized(self) -> None:
        """Reset the region grayscale filter to its default frameless maximized window."""
        self.apply_grayscale_regions([], activate=False)
