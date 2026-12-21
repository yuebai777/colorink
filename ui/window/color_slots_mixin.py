"""Foreground/background color slots, transparency and color history.

Extracted from the former MainWindow god class. Everything that manages
which slot is active, the per-slot transparent state, and recording /
persisting the recently-used color grid lives here. Methods operate on
shared ``self`` state set up by MainWindow.init_ui / setup_sliders.
"""

import os
import sys
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QMessageBox

from core import config, global_hotkeys, i18n
from core.history_commit import (
    CommitDecision,
    HistoryCommitController,
    probe_win32_capture_stroke,
)
from ui.window.lab_pages import standalone_lab_pages
from core.logging_utils import get_logger
from ui.window.picker_elements import docked_wheels

_logger = get_logger("color_slots")


class ColorSlotsMixin:
    # Grace window after global ColorPickerOverlay closes so any trailing
    # button-up in non-DLL fallback mode can never commit as a canvas stroke.
    _PICKER_DRAIN_GRACE_SEC = 0.22
    # Lightweight Wintab-only fallback poll interval; runs ONLY while an
    # uncommitted color is waiting in stroke-commit mode and stops as soon
    # as the first stroke commits.
    _WINTAB_CAPTURE_POLL_MS = 90
    def _on_slot_requested(self, slot):
        """A picker widget asked for a slot through the shared session."""
        if slot == "bg":
            self.select_bg_slot()
        else:
            self.select_fg_slot()

    def _iter_floating_previews(self):
        """All mirrors of the primary swatches, including independent docks."""
        seen = set()
        for box in list(getattr(self, "_floating_preview_boxes", None) or ()):
            if box is not None and id(box) not in seen:
                seen.add(id(box))
                yield box
        for page in standalone_lab_pages(self):
            try:
                box = getattr(page, "preview", None)
            except RuntimeError:
                continue
            if box is not None and id(box) not in seen:
                seen.add(id(box))
                yield box
        for page in docked_wheels(self):
            yield page.preview
        # The standalone swatch bar speaks the same broadcast API, so it rides
        # the same loop and can never drift from the picker swatches.
        swatch_bar = getattr(self, "swatch_bar", None)
        if swatch_bar is not None and id(swatch_bar) not in seen:
            seen.add(id(swatch_bar))
            yield swatch_bar

    def select_fg_slot(self):
        # Clicking the fg swatch restores an opaque fg: clear any transparent
        # state so its highlight returns immediately.
        self._set_slot_transparent("fg", False)
        if self.active_slot != "fg":
            ColorSlotsMixin._clear_previous_slot_transparent(self, "bg")
            # Save current source to bg slot
            self._bg_source_space = self._source_space
            self._bg_source_values = self._source_values
            self.active_slot = "fg"
            self.preview_box.update_slot_borders(self.active_slot)
            iter_previews = getattr(self, "_iter_floating_previews", None)
            if callable(iter_previews):
                for box in iter_previews():
                    try:
                        box.update_slot_borders(self.active_slot)
                    except RuntimeError:
                        continue
            # Restore fg source
            self._source_space = self._fg_source_space
            self._source_values = self._fg_source_values
            col = self.preview_box.fg_color
            color = self._color_from_source(self._source_space, self._source_values,
                                            (col.red(), col.green(), col.blue()))
            self._project_color(color, source="slot_change")
            sync_compare = getattr(self, "_sync_preview_compare", None)
            if callable(sync_compare):
                sync_compare(animate=False)
            sync_sel = getattr(self, "_sync_history_selection_in_place", None)
            if callable(sync_sel):
                sync_sel()
            sync_cap = getattr(self, "_sync_wintab_capture_timer", None)
            if callable(sync_cap):
                sync_cap()
        else:
            sync_thread = getattr(self, "sync_thread", None)
            sync_slot = getattr(sync_thread, "sync_active_slot", None)
            if callable(sync_slot) and sync_thread.isRunning():
                sync_slot(0)

    def select_bg_slot(self):
        # Clicking the bg swatch restores an opaque bg (see select_fg_slot).
        self._set_slot_transparent("bg", False)
        if self.active_slot != "bg":
            ColorSlotsMixin._clear_previous_slot_transparent(self, "fg")
            # Save current source to fg slot
            self._fg_source_space = self._source_space
            self._fg_source_values = self._source_values
            self.active_slot = "bg"
            self.preview_box.update_slot_borders(self.active_slot)
            iter_previews = getattr(self, "_iter_floating_previews", None)
            if callable(iter_previews):
                for box in iter_previews():
                    try:
                        box.update_slot_borders(self.active_slot)
                    except RuntimeError:
                        continue
            # Restore bg source
            self._source_space = self._bg_source_space
            self._source_values = self._bg_source_values
            col = self.preview_box.bg_color
            color = self._color_from_source(self._source_space, self._source_values,
                                            (col.red(), col.green(), col.blue()))
            self._project_color(color, source="slot_change")
            sync_compare = getattr(self, "_sync_preview_compare", None)
            if callable(sync_compare):
                sync_compare(animate=False)
            sync_sel = getattr(self, "_sync_history_selection_in_place", None)
            if callable(sync_sel):
                sync_sel()
            sync_cap = getattr(self, "_sync_wintab_capture_timer", None)
            if callable(sync_cap):
                sync_cap()
        else:
            sync_thread = getattr(self, "sync_thread", None)
            sync_slot = getattr(sync_thread, "sync_active_slot", None)
            if callable(sync_slot) and sync_thread.isRunning():
                sync_slot(1)

    def _sync_preview_compare(self, *, animate: bool = True) -> None:
        """Push the active slot's comparison state to all previews."""
        compare = getattr(self, "color_compare", None)
        if compare is None:
            return
        cmp_color, cmp_active = compare.get_slot_compare(self.active_slot)
        if hasattr(self.preview_box, "set_compare_state"):
            self.preview_box.set_compare_state(cmp_color, cmp_active, animate=animate)
        iter_previews = getattr(self, "_iter_floating_previews", None)
        if callable(iter_previews):
            for box in iter_previews():
                try:
                    if hasattr(box, "set_compare_state"):
                        box.set_compare_state(cmp_color, cmp_active, animate=animate)
                except RuntimeError:
                    continue

    def revert_to_compare_color(self) -> None:
        """Restore the active slot to its pre-edit comparison anchor color."""
        compare = getattr(self, "color_compare", None)
        if compare is None:
            return
        target = compare.get_revert_target(self.active_slot)
        if target is None:
            return
        anchor_color, anchor_space, anchor_values = target
        self._source_space = anchor_space
        self._source_values = anchor_values
        color = self._color_from_source(
            anchor_space, anchor_values,
            (anchor_color.red(), anchor_color.green(), anchor_color.blue()),
        )
        self._project_color(color, source="compare_revert")
        if hasattr(self, "on_interaction_finished"):
            self.on_interaction_finished()

    def set_active_transparent(self):
        """Toggle the active slot's transparent state and push it to the
        drawing software.

        The fg/bg swatches keep their last color — the transparent tile
        shows the state with a blue outline.
        """
        slot = self.active_slot
        is_transparent = self._fg_transparent if slot == "fg" else self._bg_transparent
        sync = getattr(self, "sync_thread", None)
        if (not is_transparent and getattr(sync, "software_mode", None) == "ps"
                and sync.sync_enabled and sync.isRunning()):
            pid = sync.ps_sync.outdated_panel_pid()
            if pid is not None:
                if pid not in self._ps_restart_notified:
                    self._ps_restart_notified.add(pid)
                    notice = QMessageBox(
                        QMessageBox.Icon.Information, "Colorink",
                        i18n.tr("Photoshop 仍在使用旧版同步扩展，暂时无法切换到「清除」。请先保存作品，再完全退出并重新打开 Photoshop。"),
                        QMessageBox.StandardButton.Ok, self,
                    )
                    notice.setModal(False)
                    notice.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                    notice.show()
                return
        self._set_slot_transparent(slot, not is_transparent)

    def _clear_previous_slot_transparent(self, slot):
        """Clear the old highlight when a slot switch exits transparency.

        SAI2 restores both slots to opaque. PS and PhotoCraft leave Clear
        when choosing a swatch, regardless of the active slot. This is a local
        UI update only: the pending ``slot_change`` write already carries the
        correct opaque state, and a second ``write_color`` would race it.
        """
        sync_thread = getattr(self, "sync_thread", None)
        if getattr(sync_thread, "software_mode", None) not in ("sai", "ps", "photocraft"):
            return
        if slot == "fg":
            was_transparent = bool(getattr(self, "_fg_transparent", False))
        else:
            was_transparent = bool(getattr(self, "_bg_transparent", False))
        if not was_transparent:
            return
        if slot == "fg":
            self._fg_transparent = False
        else:
            self._bg_transparent = False
        try:
            self.preview_box.set_transparent(slot, False)
        except (AttributeError, RuntimeError):
            pass
        iter_previews = getattr(self, "_iter_floating_previews", None)
        if callable(iter_previews):
            for box in iter_previews():
                try:
                    box.set_transparent(slot, False)
                except RuntimeError:
                    continue
        sync_cap = getattr(self, "_sync_wintab_capture_timer", None)
        if callable(sync_cap):
            sync_cap()

    def _set_slot_transparent(self, slot, transparent):
        """Set *slot*'s transparent state and push it to the drawing software.

        Used by the transparent-tile toggle (:meth:`set_active_transparent`)
        and by fg/bg swatch clicks, which restore an opaque color for the
        slot. The color always comes from the slot's own swatch, so the
        push is correct regardless of which slot is active. Pushing twice
        (once here, once from a slot-change) is harmless — same values.
        """
        if slot == "fg":
            is_transparent = self._fg_transparent
            color = self.preview_box.fg_color
        else:
            is_transparent = self._bg_transparent
            color = self.preview_box.bg_color
        if is_transparent == transparent:
            return
        if slot == "fg":
            self._fg_transparent = transparent
        else:
            self._bg_transparent = transparent
        self.preview_box.set_transparent(slot, transparent)
        iter_previews = getattr(self, "_iter_floating_previews", None)
        if callable(iter_previews):
            for box in iter_previews():
                try:
                    box.set_transparent(slot, transparent)
                except RuntimeError:
                    continue
        _logger.debug("[Transparent] %s transparent=%s", slot, transparent)
        if hasattr(self, 'sync_thread') and self.sync_thread.isRunning():
            color_index = 0 if slot == "fg" else 1
            source = {}
            if not transparent and getattr(self.sync_thread, "software_mode", None) == "sai":
                # Restoring opacity refreshes SAI's picker, even if RGB is unchanged.
                prefix = "" if slot == self.active_slot else slot + "_"
                source = dict(source_space=getattr(self, f"_{prefix}source_space", None),
                              source_values=getattr(self, f"_{prefix}source_values", None))
            self.sync_thread.write_color(
                color.red(), color.green(), color.blue(),
                transparent=transparent, color_index=color_index, **source)
        sync_cap = getattr(self, "_sync_wintab_capture_timer", None)
        if callable(sync_cap):
            sync_cap()

    def on_history_color_picked(self, color):
        """User clicked a swatch in the history widget → load into active slot."""
        on_local = getattr(self, "_on_local_color_edit_started", None)
        if callable(on_local):
            on_local()
        r, g, b = color.red(), color.green(), color.blue()
        hex_key = f"#{r:02x}{g:02x}{b:02x}"
        stored = self._color_source_store.get(hex_key)
        if stored:
            self._source_space = stored["s"]
            # Reconstruct float values from stored list
            vals_list = stored.get("v", [])
            if hasattr(self, "_SOURCE_CHANNELS"):
                ch_names = self._SOURCE_CHANNELS.get(self._source_space, [])
                self._source_values = {ch: float(vals_list[i]) for i, ch in enumerate(ch_names) if i < len(vals_list)}
            else:
                self._source_values = None
        else:
            self._source_space = "rgb"
            self._source_values = {"r": float(r), "g": float(g), "b": float(b)}
        color = self._color_from_source(self._source_space, self._source_values, (r, g, b))
        self._project_color(color, source="history")
        if hasattr(self, "color_history"):
            stroke_fn = getattr(self, "_history_record_on_stroke_enabled", None)
            if callable(stroke_fn) and stroke_fn():
                # SAI2-style: keep the swatch in place until a stroke is drawn.
                self.color_history.select_in_place(QColor(color.r, color.g, color.b))
                sync_cap = getattr(self, "_sync_wintab_capture_timer", None)
                if callable(sync_cap):
                    sync_cap()
            else:
                updated = self.color_history.mark_selected(QColor(color.r, color.g, color.b))
                self.cfg["historyColors"] = self._build_history_entries(updated)
                config.save_hotkey_config(self.cfg)

    def on_mixer_color_picked(self, rf: float, gf: float, bf: float):
        """User clicked or dragged inside an intermediate mixer bar."""
        color = self.color_state.set_from("rgb", (rf, gf, bf))
        self._project_color(color, source="mixer")

    def on_mixer_endpoint_fill(self, row_idx: int, side: str):
        """User left-clicked a mixer endpoint swatch → fill with current color."""
        if not hasattr(self, "color_mixer"):
            return
        r, g, b = self.current_rgb
        updated = self.color_mixer.set_endpoint_color(row_idx, side, QColor(r, g, b))
        self.cfg["mixerColors"] = updated
        config.save_hotkey_config(self.cfg)

    # ─────────────── SAI2-style stroke-committed history ───────────────

    def _ensure_history_commit(self) -> HistoryCommitController:
        ctrl = getattr(self, "history_commit", None)
        if ctrl is None:
            cfg = getattr(self, "cfg", None) or {}
            ctrl = HistoryCommitController(
                record_on_stroke=bool(cfg.get("historyRecordOnStroke", False)),
            )
            self.history_commit = ctrl
        return ctrl

    def _history_record_on_stroke_enabled(self) -> bool:
        cfg = getattr(self, "cfg", None)
        if isinstance(cfg, dict) and "historyRecordOnStroke" in cfg:
            return bool(cfg.get("historyRecordOnStroke", False))
        ctrl = getattr(self, "history_commit", None)
        return bool(ctrl.record_on_stroke) if ctrl is not None else False

    def _history_stroke_watch_desired(self) -> bool:
        cfg = getattr(self, "cfg", None) or {}
        return bool(
            cfg.get("historyRecordOnStroke", False)
            and cfg.get("showSlidersHistory", True)
        )

    def _is_active_slot_transparent(self) -> bool:
        slot = getattr(self, "active_slot", "fg")
        if slot == "bg":
            return bool(getattr(self, "_bg_transparent", False))
        return bool(getattr(self, "_fg_transparent", False))

    def _is_current_color_at_history_head(self, rgb=None) -> bool:
        hist = getattr(self, "color_history", None)
        if hist is None:
            return False
        newest_fn = getattr(hist, "newest_color", None)
        newest = newest_fn() if callable(newest_fn) else None
        if newest is None:
            return False
        target = rgb if rgb is not None else getattr(self, "current_rgb", None)
        if target is None:
            return False
        return (
            newest.red() == int(target[0])
            and newest.green() == int(target[1])
            and newest.blue() == int(target[2])
        )

    def _is_colorink_busy_for_stroke(self) -> bool:
        session = getattr(self, "color_session", None)
        if session is not None and getattr(session, "interacting", False):
            return True
        picker = getattr(self, "picker_overlay", None)
        if picker is not None and getattr(picker, "is_active", False):
            return True
        deact_ts = float(getattr(self, "_picker_last_deactivated_mono", 0.0) or 0.0)
        if deact_ts > 0.0 and (time.monotonic() - deact_ts) < self._PICKER_DRAIN_GRACE_SEC:
            return True
        if getattr(self, "resizing", False):
            return True
        try:
            from ui.panels.drag import is_panel_drag_active
            if is_panel_drag_active():
                return True
        except Exception:
            pass
        try:
            if QApplication.activePopupWidget() is not None:
                return True
        except Exception:
            pass
        return False

    def _sync_history_selection_in_place(self) -> None:
        if not self._history_record_on_stroke_enabled():
            return
        hist = getattr(self, "color_history", None)
        if hist is None or not hasattr(hist, "select_in_place"):
            return
        if self._is_active_slot_transparent():
            hist.select_in_place(None)
            return
        cur = getattr(self, "current_rgb", None)
        if cur is not None:
            hist.select_in_place(QColor(int(cur[0]), int(cur[1]), int(cur[2])))

    def _stop_history_settle_timer(self) -> None:
        timer = getattr(self, "_history_settle_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass

    def _stop_wintab_capture_timer(self) -> None:
        timer = getattr(self, "_history_capture_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass

    def _teardown_history_commit_timers(self) -> None:
        self._stop_history_settle_timer()
        self._stop_wintab_capture_timer()
        ctrl = getattr(self, "history_commit", None)
        if ctrl is not None:
            ctrl.reset_gesture_state()
        global_hotkeys.set_stroke_watch_enabled(False)

    def _sync_wintab_capture_timer(self) -> None:
        want = (
            self._history_stroke_watch_desired()
            and sys.platform == "win32"
            and not os.environ.get("PYTEST_CURRENT_TEST")
            and not self._is_active_slot_transparent()
            and (
                not self._is_current_color_at_history_head()
                or getattr(getattr(self, "history_commit", None), "_capture_armed_rgb", None) is not None
            )
        )
        if not want:
            self._stop_wintab_capture_timer()
            return
        timer = getattr(self, "_history_capture_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(self._WINTAB_CAPTURE_POLL_MS)
            timer.timeout.connect(self._poll_wintab_capture_fallback)
            self._history_capture_timer = timer
        if not timer.isActive():
            timer.start()

    def _sync_history_commit_mode(self) -> None:
        """Align controller, OS stroke watcher, and Wintab fallback with cfg."""
        ctrl = self._ensure_history_commit()
        enabled = self._history_record_on_stroke_enabled()
        if ctrl.set_record_on_stroke(enabled):
            self._stop_history_settle_timer()
        watch = self._history_stroke_watch_desired()
        if not watch:
            ctrl.reset_gesture_state()
            self._stop_history_settle_timer()
            self._stop_wintab_capture_timer()
            global_hotkeys.set_stroke_watch_enabled(False)
            return
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            global_hotkeys.set_stroke_watch_enabled(True)
        self._sync_history_selection_in_place()
        self._sync_wintab_capture_timer()

    def _sync_backend_context(self) -> tuple[int | None, str, bool]:
        sync_thread = getattr(self, "sync_thread", None)
        if sync_thread is None:
            return (None, "", False)
        mode = str(getattr(sync_thread, "software_mode", "") or "")
        pid = None
        get_pid = getattr(sync_thread, "get_active_pid", None)
        if callable(get_pid):
            try:
                pid = get_pid()
            except Exception:
                pid = None
        connected = bool(pid)
        if not connected and mode == "companion":
            comp = getattr(sync_thread, "companion_sync", None)
            connected = bool(getattr(comp, "_connected", False))
        elif not connected and mode == "photocraft":
            pc = getattr(sync_thread, "photocraft_sync", None)
            connected = bool(getattr(pc, "is_connected", False))
        return (pid, mode, connected)

    def _apply_history_commit_decision(self, decision: CommitDecision) -> None:
        if decision.action == "cancel_defer":
            self._stop_history_settle_timer()
            return
        if decision.action == "defer":
            timer = getattr(self, "_history_settle_timer", None)
            if timer is None:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(self._on_history_settle_timeout)
                self._history_settle_timer = timer
            timer.start(max(1, int(decision.delay_ms)))
            return
        if decision.action == "commit" and decision.rgb is not None:
            self._stop_history_settle_timer()
            self._record_color_history(rgb=decision.rgb)

    def _on_color_settled_for_history(self, source: str = "") -> None:
        """Single entry point when a color finishes updating from any source."""
        ctrl = self._ensure_history_commit()
        if source == "sync":
            decision = ctrl.note_external_color_changed(getattr(self, "current_rgb", None))
            self._apply_history_commit_decision(decision)
        if ctrl.should_record_immediately():
            self._record_color_history()
            return
        self._sync_history_selection_in_place()
        self._sync_wintab_capture_timer()

    def _on_external_off_slot_color_for_history(self) -> None:
        """Cancel any pending stroke candidate when an external off-slot color changes."""
        ctrl = getattr(self, "history_commit", None)
        if ctrl is None or ctrl.should_record_immediately():
            return
        decision = ctrl.note_external_color_changed(None)
        self._apply_history_commit_decision(decision)

    def _on_local_color_edit_started(self) -> None:
        """Flush a just-completed stroke before a local Colorink edit overwrites it."""
        ctrl = getattr(self, "history_commit", None)
        if ctrl is None or ctrl.should_record_immediately():
            return
        decision = ctrl.note_local_color_change_started()
        self._apply_history_commit_decision(decision)

    def _on_session_interaction_changed(self, active: bool) -> None:
        if active:
            self._on_local_color_edit_started()

    def _on_stroke_pointer_event(self, snapshot) -> None:
        """Slot connected to ``global_hotkeys.get_hotkey_signals().strokePointerEvent``."""
        ctrl = self._ensure_history_commit()
        if ctrl.should_record_immediately():
            return
        if not self._history_stroke_watch_desired():
            return
        cur = getattr(self, "current_rgb", None)
        if cur is None:
            return
        pid, mode, connected = self._sync_backend_context()
        decision = ctrl.on_pointer_event(
            snapshot,
            current_rgb=cur,
            active_sync_pid=pid,
            sync_mode=mode,
            sync_connected=connected,
            busy=self._is_colorink_busy_for_stroke(),
            transparent=self._is_active_slot_transparent(),
        )
        self._apply_history_commit_decision(decision)

    def _on_history_settle_timeout(self) -> None:
        ctrl = getattr(self, "history_commit", None)
        if ctrl is None:
            return
        decision = ctrl.on_settle_timeout(
            transparent=self._is_active_slot_transparent(),
        )
        self._apply_history_commit_decision(decision)

    def _poll_wintab_capture_fallback(self) -> None:
        ctrl = getattr(self, "history_commit", None)
        if ctrl is None or ctrl.should_record_immediately() or not self._history_stroke_watch_desired():
            self._stop_wintab_capture_timer()
            return
        cur = getattr(self, "current_rgb", None)
        if cur is None:
            return
        pid, mode, connected = self._sync_backend_context()
        capturing, cap_hwnd = probe_win32_capture_stroke(active_sync_pid=pid)
        decision = ctrl.on_capture_poll(
            capturing,
            cap_hwnd,
            current_rgb=cur,
            sync_mode=mode,
            sync_connected=connected,
            busy=self._is_colorink_busy_for_stroke(),
            transparent=self._is_active_slot_transparent(),
        )
        self._apply_history_commit_decision(decision)

    def _prune_color_source_store(self, colors) -> None:
        store = getattr(self, "_color_source_store", None)
        if not isinstance(store, dict) or not store:
            return
        keep = {f"#{c.red():02x}{c.green():02x}{c.blue():02x}" for c in colors}
        stale = [k for k in store if k not in keep]
        for k in stale:
            store.pop(k, None)

    def _record_color_history(self, rgb=None):
        """Persist *rgb* (or the active RGB) into the history widget and config.

        Short-circuits when the target color and its source coordinates are
        already at cell 0 so repeated strokes with the same color never churn
        disk writes or widget repaints.
        """
        if not hasattr(self, "color_history"):
            return
        target = rgb if rgb is not None else self.current_rgb
        r, g, b = int(target[0]), int(target[1]), int(target[2])
        matches_active = (
            rgb is None
            or tuple(int(v) for v in self.current_rgb) == (r, g, b)
        )
        hex_key = f"#{r:02x}{g:02x}{b:02x}"
        source_store = getattr(self, "_color_source_store", None)
        if not isinstance(source_store, dict):
            source_store = {}
            self._color_source_store = source_store

        new_entry = None
        if matches_active and getattr(self, "_source_space", None) and getattr(self, "_source_values", None):
            ch_names = getattr(self, "_SOURCE_CHANNELS", {}).get(self._source_space, [])
            vals_list = [round(float(self._source_values.get(ch, 0)), 4)
                         for ch in ch_names]
            new_entry = {
                "rgb": [r, g, b], "s": self._source_space, "v": vals_list,
            }

        # No-op dedup: if already newest cell with identical source metadata,
        # avoid rebuilding and rewriting the JSON config on every stroke.
        already_head = self._is_current_color_at_history_head((r, g, b))
        sel_idx = getattr(self.color_history, "_selected_index", -1)
        source_unchanged = (
            new_entry is None or source_store.get(hex_key) == new_entry
        )
        if already_head and source_unchanged and (sel_idx == 0 or not matches_active):
            if not matches_active and hasattr(self.color_history, "select_in_place"):
                self._sync_history_selection_in_place()
            self._sync_wintab_capture_timer()
            return

        updated = self.color_history.record(r, g, b)
        if new_entry is not None:
            source_store[hex_key] = new_entry
        self._prune_color_source_store(updated)
        if not matches_active and hasattr(self.color_history, "select_in_place"):
            self._sync_history_selection_in_place()
        self.cfg["historyColors"] = self._build_history_entries(list(updated))
        config.save_hotkey_config(self.cfg)
        self._sync_wintab_capture_timer()

    def _build_history_entries(self, colors):
        """Convert QColor list to serialisable entries, preserving source info."""
        entries = []
        for c in colors:
            hex_key = f"#{c.red():02x}{c.green():02x}{c.blue():02x}"
            stored = self._color_source_store.get(hex_key)
            if stored:
                entries.append(stored)
            else:
                entries.append([int(c.red()), int(c.green()), int(c.blue())])
        return entries
