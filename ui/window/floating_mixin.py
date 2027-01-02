"""Tearing a panel off into its own window, and taking it back.

The window side of ui/panels/floating: which panels are out, the windows
they live in, and the config record that survives a restart. The dock tree
is never rewritten — a floated panel keeps its slot, which is how docking
back lands it where it came from instead of at the end of the column.
"""

from __future__ import annotations

from ui.panels.edit_history import queue_history
from ui.lazy_views import mounted
from functools import cached_property

from PyQt6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication, QSizePolicy

from ui.lab_float import FloatingLabPage
from ui.panels import flip, registry, store
from ui.panels.drag import PanelTitleBar
from ui.panels.floating import BORDER, MIN_FLOATING_SIZE, FloatingPanelWindow
from ui.panels.transitions import (
    animate_panel_landing,
    cancel_window_animations,
    capture_widget_snapshot,
    capture_window_snapshot,
    consume_tear_handoff,
    finish_tear_reveal,
    spawn_dock_ghost,
)
from ui.window.float_workspace import _keep_members, local_options, sync_face_buttons
from ui.window.floating_handoff import FloatingHandoffMixin, _FloatingDrop  # noqa: F401
from ui.window.floating_menus import FloatingMenusMixin
from ui.window.placements import configure_tab_drops, off_main_panels

__all__ = ["FloatingPanelsMixin", "MIN_FLOATING_SIZE"]


class FloatingPanelsMixin(FloatingMenusMixin, FloatingHandoffMixin):

    @cached_property
    def _floating_lab_pages(self) -> dict[str, FloatingLabPage]:
        return {}

    def floating_windows(self) -> dict:
        windows = getattr(self, "_floating_windows_map", None)
        if windows is None:
            windows = {}
            self._floating_windows_map = windows
        return windows

    def _disconnect_floating_window_signals(self, window) -> None:
        """Disconnect all signals connected to *window* so retirement drops handlers."""
        for sig_name in (
            "dock_requested",
            "dropped_at",
            "moving_at",
            "menu_requested",
            "panel_float_requested",
            "panel_dropped_here",
            "options_requested",
            "geometry_changed",
        ):
            sig = getattr(window, sig_name, None)
            if sig is not None:
                try:
                    sig.disconnect()
                except (TypeError, RuntimeError):
                    pass
        panel_host = getattr(window, "panel_host", None)
        rearranged = getattr(panel_host, "rearranged", None) if panel_host is not None else None
        if rearranged is not None:
            try:
                rearranged.disconnect()
            except (TypeError, RuntimeError):
                pass

    def _drain_retired_floating_windows(self) -> None:
        """Safely deleteLater retired floating windows once no panel drag is active."""
        from ui.panels.drag import is_panel_drag_active

        retired = getattr(self, "_retired_floating_windows", None)
        if not retired:
            timer = getattr(self, "_retired_cleanup_timer", None)
            if timer is not None:
                try:
                    timer.stop()
                except RuntimeError:
                    pass
            return
        if is_panel_drag_active():
            self._schedule_retired_floating_cleanup()
            return
        pending_drops = getattr(self, "_pending_floating_drops", None) or {}
        pending_wins = {
            id(w)
            for d in pending_drops.values()
            for w in (getattr(d, "window", None), getattr(d, "source", None))
            if w is not None
        }
        still_pending: list = []
        for win in list(retired):
            if self._floating_window_dead(win):
                continue
            if id(win) in pending_wins:
                still_pending.append(win)
                continue
            try:
                win.deleteLater()
            except RuntimeError:
                pass
        retired[:] = still_pending
        if still_pending:
            self._schedule_retired_floating_cleanup()

    def _schedule_retired_floating_cleanup(self) -> None:
        timer = getattr(self, "_retired_cleanup_timer", None)
        if timer is None:
            from PyQt6.QtCore import QObject, QTimer
            timer = QTimer(self if isinstance(self, QObject) else None)
            timer.setSingleShot(True)
            timer.timeout.connect(self._drain_retired_floating_windows)
            self._retired_cleanup_timer = timer
        if not timer.isActive():
            timer.start(20)

    def _forget_floating_anchor(self, panel_id: str) -> None:
        guard = getattr(self, "_display_guard", None)
        if guard is not None and panel_id:
            from ui.window.display_guard import floating_window_key
            guard.forget(floating_window_key(panel_id))

    def _migrate_floating_anchor(self, old_id: str, new_id: str) -> None:
        guard = getattr(self, "_display_guard", None)
        if guard is not None and old_id and new_id and old_id != new_id:
            from ui.window.display_guard import floating_window_key
            guard.migrate(floating_window_key(old_id), floating_window_key(new_id))

    def _retire_floating_window(self, window) -> None:
        """Disconnect signals, hide, and defer deleteLater until any drag settles."""
        self._cancel_floating_drops(window)
        active = getattr(self, "_active_popup", None)
        if active is not None and active.window is window:
            dismiss = getattr(self, "dismiss_active_popup", None)
            if callable(dismiss):
                dismiss(restore_pos=False)
        if window in getattr(self, "_float_editors", {}):
            self.finish_workspace(window)
        cancel_window_animations(window, restore_opacity=1.0)
        self._disconnect_floating_window_signals(window)
        guard = getattr(self, "_display_guard", None)
        if guard is not None:
            from ui.window.display_guard import floating_window_key
            live_leaders = set()
            for live_win in set(self.floating_windows().values()):
                if live_win is window or self._floating_window_dead(live_win):
                    continue
                pids_live = getattr(live_win, "panel_ids", None) or (live_win.panel_id,)
                if pids_live:
                    live_leaders.add(pids_live[0])
            old_pids = set(getattr(window, "panel_ids", ()) or ())
            if getattr(window, "panel_id", ""):
                old_pids.add(window.panel_id)
            for pid in old_pids:
                if pid and pid not in live_leaders:
                    guard.forget(floating_window_key(pid))
        try:
            window.hide()
        except RuntimeError:
            pass
        retired = getattr(self, "_retired_floating_windows", None)
        if retired is None:
            retired = self._retired_floating_windows = []
        if window not in retired:
            retired.append(window)
        self._schedule_retired_floating_cleanup()
        self._refresh_floating_hotkeys_state()

    @staticmethod
    def _floating_window_dead(window) -> bool:
        """True when *window*'s C++ object has been destroyed."""
        try:
            from PyQt6 import sip
            return bool(sip.isdeleted(window))
        except Exception:
            return False

    @staticmethod
    def _floating_window_has_visible_content(window) -> bool:
        """True when *window* has at least one non-hidden mounted panel."""
        should_show = getattr(window, "_should_be_visible", None)
        if callable(should_show):
            try:
                return bool(should_show(None))
            except RuntimeError:
                return False
        return True

    def _unique_floating_windows(self) -> list:
        """Return deduplicated live FloatingPanelWindow instances in map order."""
        out: list = []
        seen: set[int] = set()
        for win in self.floating_windows().values():
            if win is None or id(win) in seen or self._floating_window_dead(win):
                continue
            seen.add(id(win))
            out.append(win)
        return out

    def _classify_floating_window(self, window) -> tuple[list, list, list]:
        """Return ``(wheel_pages, lab_pages, slider_panel_ids)`` in *window*."""
        pages: list = []
        lab_pages: list = []
        slider_pids: list = []
        if self._floating_window_dead(window):
            return pages, lab_pages, slider_pids
        for pid in getattr(window, "panel_ids", ()) or ():
            try:
                page = window.panel(pid)
            except RuntimeError:
                continue
            if getattr(page, "is_floating_wheel_page", False):
                pages.append(page)
            elif getattr(page, "is_floating_lab_page", False):
                lab_pages.append(page)
            elif page is not None:
                slider_pids.append(pid)
        return pages, lab_pages, slider_pids

    def _floating_hotkey_window_for(self, window_id: str):
        """Return the open floating window matching *window_id*, if any."""
        if not window_id:
            return None
        windows = self._unique_floating_windows()
        for win in windows:
            if getattr(win, "panel_id", None) == window_id:
                return win
        for win in windows:
            if window_id in (getattr(win, "panel_ids", ()) or ()):
                return win
        return None

    def _advance_host_tabs(self, host) -> bool:
        """Advance multi-page tab stacks inside *host*; return True if any moved."""
        if host is None:
            return False
        try:
            if host.isHidden():
                return False
        except RuntimeError:
            return False
        advanced = False
        for tabs, _node in list(getattr(host, "_tabs", ()) or ()):
            if tabs is None:
                continue
            try:
                if tabs.isHidden() or tabs.count() < 2:
                    continue
                if host.advance_tab(tabs):
                    advanced = True
            except RuntimeError:
                continue
        return advanced

    def _floating_window_has_tabs(self, window) -> bool:
        """True when *window* contains at least one multi-page tab stack."""
        if self._floating_window_dead(window):
            return False
        host = getattr(window, "panel_host", None)
        if host is None:
            return False
        for tabs, _node in list(getattr(host, "_tabs", ()) or ()):
            if tabs is None:
                continue
            try:
                if not tabs.isHidden() and tabs.count() >= 2:
                    return True
            except RuntimeError:
                continue
        return False

    def _advance_floating_window_tabs(self, window) -> bool:
        """Advance multi-page tab stack(s) hosted inside *window*."""
        if self._floating_window_dead(window):
            return False
        return self._advance_host_tabs(getattr(window, "panel_host", None))

    def _refresh_floating_hotkeys_state(self, *, settled=False) -> None:
        """Re-sync global floating hotkey bindings and open Settings UI card."""
        if (getattr(self, "_workspace_restoring", False) or getattr(self, "_float_mutating", False)
                or (not settled and getattr(self, "_workspace_active", False))):
            # Ignore intermediate remounts. A completed edit must still refresh
            # its bindings when a different window's editor remains open.
            return
        if getattr(self, "_hotkeys_ready", False):
            rebind = getattr(self, "update_hotkey_bindings", None)
            if callable(rebind):
                rebind()
        sidebar = mounted(self, 'settings_sidebar')
        if sidebar is not None:
            refresh_ui = getattr(sidebar, "refresh_floating_hotkeys_ui", None)
            if callable(refresh_ui):
                refresh_ui()

    def _set_floating_follow_flag(self, window_id: str, field: str, enabled: bool) -> None:
        """Persist a floating window follow-global-hotkey toggle and refresh Settings."""
        from core import config as _config
        cfg = getattr(self, "cfg", None)
        if cfg is None or not window_id:
            return
        _config.set_floating_window_hotkey_field(cfg, window_id, field, bool(enabled))
        _config.save_hotkey_config(cfg)
        self._refresh_floating_hotkeys_state()

    # ── out ──────────────────────────────────────────────────────────────

    def _present_torn_window(self, window, handoff, fallback_snap,
                             no_focus: bool) -> None:
        """Show the permanent floating window smoothly from preview or ghost."""
        if getattr(window, "_foreground_hidden", False):
            if handoff is not None and handoff.preview is not None:
                try:
                    handoff.preview.dismiss_immediate()
                except RuntimeError:
                    pass
            return
        if handoff is not None and handoff.has_visible_preview():
            window.setWindowOpacity(1.0)
            window.show_without_stealing_focus()
        else:
            window.reveal_animated()
        finish_tear_reveal(
            window,
            handoff=handoff,
            fallback_snapshot=fallback_snap,
            no_focus=no_focus,
        )

    def float_panel(self, panel_id: str, position=None, persist: bool = True,
                    refresh: bool = True, fallback_size=None,
                    defer_refresh: bool = False) -> bool:
        """Tear *panel_id* out into its own window. True when it moved.

        *fallback_size* is the size the panel really had where it came from,
        for the cases where the widget cannot report it any more (a panel
        that was just mounted into another window still reports Qt's default
        100px until that window's layout has run).

        *defer_refresh* lets a caller that is floating several panels in a row
        coalesce the column re-mount into one pass (and flush it itself). The
        default is immediate: a single tear-off must be fully mounted by the
        time this returns, or the caller sees a window that is still empty.
        """
        if registry.is_lab_panel(panel_id):
            return self.float_lab_view(pid=panel_id, position=position, persist=persist)
        wheel_key = registry.wheel_panel_key(panel_id)
        if wheel_key is not None:
            return self.float_wheel_module(
                wheel_key, position=position, persist=persist, refresh=refresh,
                fallback_size=fallback_size)
        if self._floating_panel_busy(panel_id):
            return False
        windows = self.floating_windows()
        if panel_id in windows:
            old_win = windows[panel_id]
            if len(old_win.panel_ids) > 1:
                widget = old_win.take_panel(panel_id)
                windows.pop(panel_id, None)
            else:
                return False
        else:
            widget = self.panel_widget(panel_id)
        host = getattr(self, "panel_host", None)
        if widget is None or host is None:
            return False
        fallback_snap = capture_widget_snapshot(widget)
        handoff = consume_tear_handoff(panel_id)
        tear_origin = handoff.drag_origin() if handoff is not None else None
        # Measure it before anything detaches it. A panel's live size is only
        # meaningful while it is laid out in a column: set_floating_panels
        # re-mounts the whole host (every remaining panel is re-parented and
        # the column re-lays out) and the widget comes out of that pass with
        # a collapsed height — floating a tall column panel by panel left
        # windows 7px tall, with the panel squashed inside them.
        original = QSize(widget.size())
        if fallback_size is not None:
            fallback = (QSize(*fallback_size) if isinstance(fallback_size, (tuple, list))
                        else QSize(fallback_size))
            if original.width() <= 1 or original.height() <= 1:
                original = QSize(fallback)
            else:
                # Only the axis the widget cannot know about is taken: a
                # panel keeps its own height, but its width is whatever its
                # container gives it.
                if original.width() < max(60, int(fallback.width() * 0.6)):
                    original.setWidth(fallback.width())
        # Last resort for a widget that never got laid out (never shown, or
        # just adopted): its own hint, which is what the column sizes it by.
        hint = widget.sizeHint()
        if original.width() <= 1 or original.height() <= 1:
            original = QSize(hint)
        # A squashed column must not decide how tall the torn-off window is.
        # Height is the axis that collapses (width comes from the window), so
        # only that one is reconciled — a panel the user deliberately made
        # shorter than its hint keeps its size.
        if hint.height() > 0 and original.height() < max(
                12, int(hint.height() * 0.6)):
            original.setHeight(hint.height())
        # Same for a width that is clearly not a laid-out width: a panel that
        # was just mounted into another window reports Qt's default 100px
        # until that window's layout has run, and tearing it out in that
        # window-sized 100px moment is what made a torn-off panel 100px wide.
        if hint.width() > 0 and original.width() < max(
                60, int(hint.width() * 0.6)):
            original.setWidth(hint.width())
        spec = registry.panel(panel_id)
        saved = store.load_floating_from(getattr(self, "cfg", None))
        no_focus = bool(getattr(self, "cfg", {}).get("noFocusMode", False))
        window = FloatingPanelWindow(
            panel_id, spec.title if spec else panel_id, self,
            no_focus=no_focus)
        self._wire_floating_window(window)
        windows[panel_id] = window
        # Unmount first: the host detaches every panel it holds when it
        # re-mounts, and it would pull this one straight back out of the
        # window we are about to put it in. No re-mount here — the refresh at
        # the end of this method is the pass that mounts the column.
        host.set_floating_panels(off_main_panels(self, windows), remount=False)
        pdrop = getattr(self, "picker_drop", None)
        if pdrop is not None and pdrop.owns_panel(panel_id):
            pdrop.remove_panel(panel_id)

        rect = self._floating_geometry(panel_id, original, position, origin=tear_origin)
        with window.batch_setup():
            if panel_id in saved and getattr(saved[panel_id], "user_resized", False):
                # Restoring a window the user sized by hand: mark it before any
                # content pass runs, so this one does not close it back down.
                window._user_resized = True
            window.set_panel(widget)
            window.setGeometry(*rect)
            # Only a live tear-off has meaningful source dimensions. At
            # startup a parked slider can still report Qt's 640x480 default.
            # Respect its real content minimum, not that temporary height.
            window.adjust_size_for_content(min_content_h=0 if panel_id in saved else original.height())
            if panel_id in saved:
                state = saved[panel_id]
                window.setGeometry(*rect)
                if not state.on_top:
                    window.set_always_on_top(False)
            else:
                # Re-anchor at target (x, y) while honoring adjusted dimensions.
                w_final = max(rect[2], window.width())
                h_final = max(rect[3], window.height())
                window.setGeometry(rect[0], rect[1], w_final, h_final)
                window.ensurePolished()
                layout = window.layout()
                if layout is not None:
                    layout.activate()
                if hasattr(window, "body") and window.body and window.body.layout():
                    window.body.layout().activate()
                panel = window.panel()
                if panel is not None and panel.width() > 0 and panel.height() > 0:
                    fix_w = original.width() - panel.width()
                    fix_h = original.height() - panel.height()
                    if fix_w or fix_h:
                        window.resize(
                            max(MIN_FLOATING_SIZE[0], window.width() + fix_w),
                            max(MIN_FLOATING_SIZE[1], window.height() + fix_h),
                        )
        self._present_torn_window(window, handoff, fallback_snap, no_focus)
        # Only now: a window that is still being assembled must not be able
        # to write its half-built geometry over the record it was restored
        # from.
        window.geometry_changed.connect(lambda _pid: self._save_floating_state())
        if persist:
            self._save_floating_state()
        if refresh:
            fn = getattr(self, "refresh_slider_visibility_and_order", None)
            if callable(fn):
                # defer_refresh is for a caller that is floating several
                # panels in a row: one re-mount of the column at the end
                # instead of one per panel.
                fn(defer=bool(defer_refresh))
        self._refresh_floating_hotkeys_state()
        return True

    def _wrap_floating_wheel(self, panel_id: str, widget):
        """Give a wheel panel its swatches/button wrapper inside a float."""
        from ui.wheel_float import FloatingWheelPage
        pages = getattr(self, "_floating_wheel_pages", None)
        if pages is None:
            pages = self._floating_wheel_pages = {}
        previews = getattr(self, "_floating_preview_boxes", None)
        if previews is None:
            previews = self._floating_preview_boxes = []
        if isinstance(widget, FloatingWheelPage):
            page = widget
            pages[panel_id] = page
        else:
            page = pages.get(panel_id)
            if page is not None and getattr(page, "panel", None) is not widget:
                # The old float page was dismantled and its raw wheel panel
                # is being re-floated. Never reuse a wrapper that no longer
                # owns that panel: it would build an empty window.
                if page.preview in previews:
                    previews.remove(page.preview)
                pages.pop(panel_id, None)
                page.take_panel()
                page.deleteLater()
                page = None
            if page is None:
                page = FloatingWheelPage(widget, self, panel_id=panel_id)
                pages[panel_id] = page
        if page.preview not in previews:
            previews.append(page.preview)
        page.sync_from_owner()
        chrome = getattr(self, "_floating_chrome", None)
        if chrome is not None:
            page.apply_chrome(chrome)
        return page

    def _wire_floating_window(self, window) -> None:
        """One place for every signal/setting a torn-off window needs."""
        def from_member(handler):
            # Retired windows stay alive for Qt. Their last button release
            # must not move a replacement that happens to have the same id.
            def forward(pid, *args):
                if self.floating_windows().get(pid) is window and pid in window.panel_host.layout_ids():
                    handler(pid, *args)
            return forward

        window.dock_requested.connect(from_member(self.dock_panel))
        follow = getattr(self, '_float_order_changed', None)
        if callable(follow):
            window.panel_host.rearranged.connect(lambda node: follow(window, node))
        window.dropped_at.connect(from_member(self._floating_dropped))
        window.moving_at.connect(from_member(self._floating_moving))
        window.menu_requested.connect(self.show_panel_menu)
        window.panel_float_requested.connect(
            self._on_floating_panel_float_requested)
        window.panel_dropped_here.connect(
            lambda pid, tgt, w=window:
            self._on_panel_dropped_into_floating(pid, tgt, w))
        window.options_requested.connect(
            lambda pos, w=window: self._show_floating_options(w, pos))
        cfg = getattr(self, "cfg", {}) or {}
        configure_tab_drops(self, window)
        window.set_drag_enabled(bool(cfg.get("panelDrag", False)))
        chrome = getattr(self, "_floating_chrome", None)
        if chrome is not None:
            window.apply_chrome(chrome)
        if getattr(self, "_suppress_initial_float_reveal", False):
            window.set_foreground_hidden(True)

    def _refresh_after_wheel_float(self) -> None:
        """The wheel tab strip changed shape: re-sync tabs/height."""
        sync = getattr(self, "_sync_picker_tab_bar", None)
        if callable(sync):
            sync()
        update = getattr(self, "update_geometries", None)
        if callable(update):
            update()
        adjust = getattr(self, "_adjust_content_height", None)
        if callable(adjust):
            adjust()

    def float_wheel_module(self, key: str, position=None,
                            persist: bool = True,
                            refresh: bool = True,
                            fallback_size=None) -> bool:
        """Tear one wheel page off into its own window.

        The page's wheel is reparented, so the tab strip loses that page (the
        same way a slider page disappears when its panel floats). Docking it
        back restores it at its saved place in the module order.
        """
        from core import config as _config
        windows = self.floating_windows()
        panel_id = registry.wheel_panel_id(key)
        if panel_id in windows or self._floating_panel_busy(panel_id):
            return False
        panels = getattr(self, "wheel_panels", None) or {}
        panel = self.ensure_wheel(key) if hasattr(self, "ensure_wheel") and registry.is_wheel_panel(panel_id) else panels.get(str(key).lower())
        if panel is None:
            return False
        fallback_snap = capture_widget_snapshot(panel)
        handoff = consume_tear_handoff(panel_id)
        tear_origin = handoff.drag_origin() if handoff is not None else None
        no_focus = bool(getattr(self, "cfg", {}).get("noFocusMode", False))
        sync_page = getattr(self, "_sync_wheel_page", None)
        if callable(sync_page):
            sync_page(panel.wheel)
        panel.wheel.schedule_slice_prewarm(350)
        # Measure a sane default wheel size: hidden pages in wheel_stack report
        # Qt's unlaid-out 640x480 fallback! Match the live main stack when
        # available so floating wheels never balloon to 656x520.
        main_stack = getattr(self, "stack", None)
        if panel.isVisible() and panel.width() > 1 and panel.height() > 1:
            original = QSize(panel.size())
        elif fallback_size and fallback_size[0] > 1:
            fw, fh = int(fallback_size[0]), int(fallback_size[1])
            original = QSize(fw, fh if fh > 1 else fw)
        elif main_stack is not None and main_stack.width() > 1 and main_stack.height() > 1:
            original = QSize(main_stack.width(), main_stack.width())
        else:
            hint = panel.sizeHint()
            if hint.width() > 1 and hint.height() > 1:
                side = max(220, min(360, max(hint.width(), hint.height())))
                original = QSize(side, side)
            else:
                original = QSize(260, 260)
        spec = registry.panel(panel_id)
        window = FloatingPanelWindow(
            panel_id, spec.title if spec else str(key).upper(), self,
            no_focus=no_focus)
        self._wire_floating_window(window)
        windows[panel_id] = window
        host = getattr(self, "panel_host", None)
        pdrop = getattr(self, "picker_drop", None)
        origin = "picker"
        if host is not None:
            try:
                in_host = (panel_id in set(host.tree().panels())
                           or host.widget_for(panel_id) is not None)
            except RuntimeError:
                in_host = False
            if in_host:
                origin = "host"
        if origin == "host":
            # Keep the slot in the slider tree: unmount only, exactly like a
            # slider panel. Docking it back lands it where it was.
            host.set_floating_panels(off_main_panels(self, windows), remount=True)
        else:
            if pdrop is not None and pdrop.owns_panel(panel_id):
                pdrop.remove_panel(panel_id)
                origin = "host"
            stack = getattr(self, "wheel_stack", None)
            if stack is not None and stack.indexOf(panel) >= 0:
                stack.removeWidget(panel)
        origins = getattr(self, "_wheel_float_origin", None)
        if origins is None:
            origins = self._wheel_float_origin = {}
        origins[panel_id] = origin
        saved = store.load_floating_from(getattr(self, "cfg", None)).get(panel_id)
        size = QSize(max(180, original.width()), max(180, original.height()))
        rect = self._floating_geometry(panel_id, size, position, origin=tear_origin)
        wrapper = self._wrap_floating_wheel(panel_id, panel)
        with window.batch_setup():
            if saved is not None and getattr(saved, "user_resized", False):
                window._user_resized = True
            window.setGeometry(*rect)
            window.set_panel(wrapper)
            # A wheel page must fill the floating window, not sit at its 120px
            # size hint above a bottom stretch (the holder adds one for sliders).
            layout = window._panel_layout()
            if layout is not None:
                for i in reversed(range(layout.count())):
                    item = layout.itemAt(i)
                    if item is not None and item.spacerItem() is not None:
                        layout.takeAt(i)
            inner_host = getattr(window, "panel_host", None)
            if inner_host is not None:
                inner_host.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Expanding)
                if layout is not None:
                    index = layout.indexOf(inner_host)
                    if index >= 0:
                        layout.setStretch(index, 1)
            window.adjust_size_for_content(min_content_h=max(180, size.height()))
            window.setGeometry(*rect)
            if saved is not None and not saved.on_top:
                window.set_always_on_top(False)
            wrapper.sync_from_owner()
        self._present_torn_window(window, handoff, fallback_snap, no_focus)
        window.geometry_changed.connect(lambda _pid: self._save_floating_state())
        if persist:
            self._save_floating_state()
        if refresh:
            self._refresh_after_wheel_float()
        self._refresh_floating_hotkeys_state()
        return True

    def _new_floating_lab_page(self, pid=registry.LAB_FLOAT_ID, *, follow_main=False):
        """One canvas per physical ID; the original tear-off may follow the main view."""
        pages = self._floating_lab_pages
        if pid in pages:
            return pages[pid]
        page = FloatingLabPage(self, pid=None if follow_main else pid)
        pages[pid] = page
        self._floating_lab_page = pages.get(registry.LAB_FLOAT_ID, page)
        previews = getattr(self, "_floating_preview_boxes", None)
        if previews is None:
            previews = self._floating_preview_boxes = []
        previews.append(page.preview)
        return page

    def _release_floating_lab_page(self, pid):
        pages = self._floating_lab_pages
        page = pages.pop(pid, None)
        self._floating_lab_page = next(iter(pages.values()), None)
        if page is not None:
            self._floating_preview_boxes.remove(page.preview)
            page.deleteLater()

    def float_lab_view(self, persist: bool = True, state=None,
                        position=None, *, pid=registry.LAB_FLOAT_ID) -> bool:
        """Tear off a copy of LAB without moving the docked visualizer."""
        from core import config as _config
        if not registry.is_lab_panel(pid):
            return False
        windows = self.floating_windows()
        existing = windows.get(pid)
        if existing is not None:
            handoff = consume_tear_handoff(pid) if state is None else None
            no_focus = bool(getattr(self, "cfg", {}).get("noFocusMode", False))
            if existing.isMinimized():
                existing.showNormal()
            existing.show()
            if not no_focus:
                existing.raise_()
                existing.activateWindow()
            if handoff is not None:
                finish_tear_reveal(existing, handoff=handoff, no_focus=no_focus)
            return False
        if self._floating_panel_busy(pid):
            return False
        # Only the shared picker can coexist with a same-id LAB float. On
        # restore, the saved window already takes priority in store.dock_claims.
        owning = getattr(getattr(self, 'picker_drop', None), 'host_owning', None)
        if state is None and owning and owning(pid) is not None:
            return False
        no_focus = bool(getattr(self, "cfg", {}).get("noFocusMode", False))
        fallback_snap = None
        handoff = None
        tear_origin = None
        src_size = None
        if state is None:
            src_widget = getattr(self, "pane_lab", None)
            if src_widget is None or not src_widget.isVisible():
                src_widget = getattr(self, "stack", None)
            fallback_snap = capture_widget_snapshot(src_widget)
            if (
                src_widget is not None
                and src_widget.isVisible()
                and src_widget.width() > 1
                and src_widget.height() > 1
            ):
                src_size = QSize(src_widget.size())
            handoff = consume_tear_handoff(pid)
            if handoff is not None:
                tear_origin = handoff.drag_origin()
        window = FloatingPanelWindow(pid, registry.panel(pid).title, self, no_focus=no_focus)
        follow_main = pid == registry.LAB_FLOAT_ID and not local_options(getattr(self, 'cfg', {}), window)
        page = self._new_floating_lab_page(pid, follow_main=follow_main)
        self._wire_floating_window(window)
        windows[pid] = window

        min_w = 300
        min_h = 300
        if handoff is not None and handoff.from_drag and src_size is not None:
            min_w = max(min_w, src_size.width())
            min_h = max(min_h, src_size.height())
        hint = QSize(max(min_w, page.sizeHint().width()),
                     max(min_h, page.sizeHint().height()))
        on_top = True
        if state is not None:
            rect = state.rect
            if getattr(state, "user_resized", False):
                window._user_resized = True
            on_top = bool(state.on_top)
        else:
            saved = store.load_floating_from(
                getattr(self, "cfg", None)).get(pid)
            rect = self._floating_geometry(pid, hint, position, origin=tear_origin)
            if saved is not None and getattr(saved, "user_resized", False):
                window._user_resized = True
        with window.batch_setup():
            window.setGeometry(*rect)
            window.set_panel(page)
            layout = window._panel_layout()
            if layout is not None:
                for i in reversed(range(layout.count())):
                    item = layout.itemAt(i)
                    if item is not None and item.spacerItem() is not None:
                        layout.takeAt(i)
            inner_host = getattr(window, "panel_host", None)
            if inner_host is not None:
                inner_host.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Expanding)
            if not on_top:
                window.set_always_on_top(False)
            window._update_window_title()
            window.adjust_size_for_content(min_content_h=max(260, hint.height()))
            window.setGeometry(*rect)
            page.sync_from_owner()
        if state is None:
            self._present_torn_window(window, handoff, fallback_snap, no_focus)
        else:
            window.reveal_animated()
        window.geometry_changed.connect(lambda _pid: self._save_floating_state())
        if persist:
            self._save_floating_state()
        self._refresh_floating_hotkeys_state()
        return True

    def _close_lab_float(self, pid=registry.LAB_FLOAT_ID) -> bool:
        if not registry.is_lab_panel(pid):
            return False
        windows = self.floating_windows()
        window = windows.pop(pid, None)
        if window is None:
            return False
        old_pids = getattr(window, "panel_ids", None) or (window.panel_id,)
        old_leader = old_pids[0] if old_pids else pid
        window._title_override = None
        window.take_panel(pid)
        self._release_floating_lab_page(pid)
        if window in windows.values():
            new_pids = getattr(window, "panel_ids", None) or (window.panel_id,)
            new_leader = new_pids[0] if new_pids else ""
            if new_leader and old_leader != new_leader:
                self._migrate_floating_anchor(old_leader, new_leader)
            elif pid != new_leader:
                self._forget_floating_anchor(pid)
            self._refresh_floating_hotkeys_state()
        else:
            self._forget_floating_anchor(old_leader)
            self._forget_floating_anchor(pid)
            self._retire_floating_window(window)
        self._save_floating_state()
        if window in windows.values() and getattr(window, '_workspace_options', None):
            self.sync_floating_picker_visibility()
        return True

    def _dock_wheel_module(self, key: str, refresh: bool = True,
                           reveal: bool = False) -> bool:
        """Put a floating wheel page back into the picker tab strip."""
        panel_id = registry.wheel_panel_id(key)
        windows = self.floating_windows()
        window = windows.pop(panel_id, None)
        if window is None:
            return False
        old_pids = getattr(window, "panel_ids", None) or (window.panel_id,)
        old_leader = old_pids[0] if old_pids else panel_id
        snapshot = capture_window_snapshot(window)
        widget = window.take_panel(panel_id)
        page = getattr(self, "_floating_wheel_pages", {}).pop(panel_id, None)
        if page is not None:
            widget = page.take_panel()
            previews = getattr(self, "_floating_preview_boxes", None)
            if previews is not None and page.preview in previews:
                previews.remove(page.preview)
            page.deleteLater()
        if not any(w is window for w in windows.values()):
            self._forget_floating_anchor(old_leader)
            self._forget_floating_anchor(panel_id)
            self._retire_floating_window(window)
        else:
            new_pids = getattr(window, "panel_ids", None) or (window.panel_id,)
            new_leader = new_pids[0] if new_pids else ""
            if new_leader and old_leader != new_leader:
                self._migrate_floating_anchor(old_leader, new_leader)
            elif panel_id != new_leader:
                self._forget_floating_anchor(panel_id)
        if widget is None:
            self._save_floating_state()
            self._refresh_floating_hotkeys_state()
            return True
        origins = getattr(self, "_wheel_float_origin", None) or {}
        origin = origins.pop(panel_id, "picker")
        if reveal:
            origin = "picker"
        if origin == "host":
            pdrop = getattr(self, "picker_drop", None)
            if pdrop is not None and pdrop.owns_panel(panel_id):
                pdrop.sync_docks(remount=True)
                self._save_floating_state()
                if refresh:
                    self._refresh_after_wheel_float()
                if snapshot is not None:
                    owner_host = pdrop.host_owning(panel_id) or getattr(self, "panel_host", None)
                    if owner_host is not None:
                        dest = QRect(owner_host.mapToGlobal(QPoint(0, 0)), owner_host.size())
                        spawn_dock_ghost(
                            snapshot, dest,
                            no_focus=bool(getattr(self, "cfg", {}).get("noFocusMode", True)),
                        )
                        if refresh:
                            owner_host.trigger_landing_animation(panel_id)
                elif refresh:
                    owner_host = pdrop.host_owning(panel_id) or getattr(self, "panel_host", None)
                    if owner_host is not None:
                        owner_host.trigger_landing_animation(panel_id)
                self._refresh_floating_hotkeys_state()
                return True
            if getattr(self, "panel_host", None) is not None:
                host = self.panel_host
                try:
                    in_tree = panel_id in set(host.tree().panels())
                except RuntimeError:
                    in_tree = False
                if in_tree:
                    # Same route as a slider panel: unmount while floating, leave
                    # the tree slot alone, remount here.
                    host.set_floating_panels(off_main_panels(self, windows), remount=True)
                    self._save_floating_state()
                    if refresh:
                        self._refresh_after_wheel_float()
                    if snapshot is not None:
                        dest = QRect(host.mapToGlobal(QPoint(0, 0)), host.size())
                        spawn_dock_ghost(
                            snapshot, dest,
                            no_focus=bool(getattr(self, "cfg", {}).get("noFocusMode", True)),
                        )
                    if refresh:
                        host.trigger_landing_animation(panel_id)
                    self._refresh_floating_hotkeys_state()
                    return True
        # A tab hidden while its page was floating must come back when the
        # page docks, otherwise the widget would be left parentless.
        from core.color_modules import enable_wheel_tab
        cfg = getattr(self, "cfg", None)
        if cfg is not None:
            enable_wheel_tab(cfg, key)
        apply_module = getattr(self, "_apply_module", None)
        if callable(apply_module):
            apply_module(str(key).lower())
        else:
            self._sync_wheel_stack()
        if reveal:
            # Dropped back on the picker while the main pane was showing LAB:
            # switch to the wheel page so the docked window does not look as
            # if it vanished into a hidden stack.
            stack = getattr(self, "stack", None)
            if stack is not None and stack.currentIndex() != 0:
                toggle = getattr(self, "toggle_picker_mode", None)
                if callable(toggle):
                    toggle()
        self._save_floating_state()
        if refresh:
            self._refresh_after_wheel_float()
        if snapshot is not None:
            stack = getattr(self, "stack", None)
            if stack is not None and stack.isVisible():
                dest = QRect(stack.mapToGlobal(QPoint(0, 0)), stack.size())
            elif hasattr(self, "mapToGlobal"):
                dest = QRect(self.mapToGlobal(QPoint(0, 0)), self.size())
            else:
                dest = QRect()
            if dest.isValid():
                spawn_dock_ghost(
                    snapshot, dest,
                    no_focus=bool(getattr(self, "cfg", {}).get("noFocusMode", True)),
                )
        if refresh and (stack := getattr(self, "stack", None)) is not None:
            QTimer.singleShot(
                0, lambda s=stack: animate_panel_landing(s)
            )
        self._refresh_floating_hotkeys_state()
        return True

    def _floating_geometry(self, panel_id, size, position, *, origin=None):
        """Where and how big the torn-off window should be.

        *size* is the panel's size in the column, measured before it left:
        a block that was 344px wide should not snap to some other width the
        moment it becomes a window. Only the chrome is added on top.
        """
        saved = store.load_floating_from(getattr(self, "cfg", None))
        if origin is None and panel_id in saved:
            rect = saved[panel_id].rect
        else:
            if panel_id in saved:
                width, height = saved[panel_id].rect[2], saved[panel_id].rect[3]
            else:
                chrome = getattr(self, "_floating_chrome", None)
                border = chrome.border_width if chrome is not None else BORDER
                bar = (max(12, int(round(PanelTitleBar.FLOATING_HEIGHT * chrome.scale)))
                       if chrome is not None else PanelTitleBar.FLOATING_HEIGHT)
                pad = (chrome.content_margins if chrome is not None else (4, 6, 4, 6))
                width = (max(MIN_FLOATING_SIZE[0], size.width())
                         + border * 2 + int(pad[0]) + int(pad[2]))
                gap = chrome.grip_gap if chrome is not None else 4
                height = (max(MIN_FLOATING_SIZE[1], size.height())
                          + bar + border + int(pad[1]) + int(gap) + int(pad[3]))
            if origin is not None:
                rx, ry = int(origin.x()), int(origin.y())
            else:
                point = position if position is not None else QCursor.pos()
                rx, ry = point.x() - 24, point.y() - 8
            if origin is not None or position is None:
                anchor_pt = origin if origin is not None else QCursor.pos()
                scr = QApplication.screenAt(anchor_pt) or QApplication.primaryScreen()
                if scr is not None:
                    pg = scr.availableGeometry()
                    rx = max(pg.x(), min(rx, pg.right() - width + 1))
                    ry = max(pg.y(), min(ry, pg.bottom() - height + 1))
            rect = (rx, ry, width, height)
        return self._resolve_float_target(panel_id, rect)

    def _resolve_float_target(self, leader, rect):
        """Commit the requested home, not the temporary on-screen fallback."""
        guard = getattr(self, '_display_guard', None)
        if guard is not None:
            from ui.window.display_guard import floating_window_key
            offline = guard.commit_rect(floating_window_key(leader), rect, reason='workspace').displaced
        else:
            screens = QApplication.screens()
            offline = screens and not any(s.geometry().intersects(QRect(*rect)) for s in screens)
        if offline and (primary := QApplication.primaryScreen()):
            pg = primary.availableGeometry()
            return pg.x() + 50, pg.y() + 50, rect[2], rect[3]
        return rect

    # ── back ─────────────────────────────────────────────────────────────

    def dock_panel(self, panel_id: str, refresh: bool = True,
                   reveal: bool = False) -> bool:
        """Put a torn-off panel back into the arrangement. True when it moved."""
        windows = self.floating_windows()
        window = windows.get(panel_id)
        if window is not None:
            # A provisional library entry is not a remaining window member.
            # Release it before the last real member decides whether to retire.
            self._cancel_floating_drops(window)
            if panel_id not in windows:
                return True
        if registry.is_lab_panel(panel_id):
            return self._close_lab_float(panel_id)
        wheel_key = registry.wheel_panel_key(panel_id)
        if wheel_key is not None:
            return self._dock_wheel_module(
                wheel_key, refresh=refresh, reveal=reveal)
        window = windows.pop(panel_id, None)
        if window is None:
            return False
        snapshot = capture_window_snapshot(window)
        widget = window.take_panel(panel_id)
        has_remaining = any(w is window for w in windows.values())
        if not has_remaining:
            self._retire_floating_window(window)
        host = getattr(self, "panel_host", None)
        fn = getattr(self, "refresh_slider_visibility_and_order", None)
        if host is not None:
            # The tree still holds its slot, so this lands it back home. Skip
            # the re-mount when the refresh below is going to do one anyway:
            # that was the second full column rebuild every dock cost. A host
            # whose owner has no refresh routine still needs the re-mount.
            host.set_floating_panels(
                off_main_panels(self, windows), remount=not (refresh and callable(fn)))
        pdrop = getattr(self, "picker_drop", None)
        dock_host = host
        if pdrop is not None and pdrop.owns_panel(panel_id):
            if not (refresh and callable(fn)):
                pdrop.sync_docks(remount=True)
            dock_host = pdrop.host_owning(panel_id) or host
        if (widget is not None and host is not None
                and host.widget_for(panel_id) is None
                and (pdrop is None or not pdrop.owns_panel(panel_id))):
            # Nothing claimed it (the group is not in the current tree):
            # keep it out of limbo rather than leaking a parentless widget.
            widget.hide()
        guard = getattr(self, "_display_guard", None)
        if guard is not None:
            from ui.window.display_guard import floating_window_key
            guard.forget(floating_window_key(panel_id))
        self._save_floating_state(persist=not refresh)
        if refresh:
            if callable(fn):
                fn()
            cfg = getattr(self, "cfg", None)
            if cfg is not None:
                from core import config
                config.save_hotkey_config(cfg)
        if snapshot is not None and refresh and dock_host is not None and dock_host.isVisible():
            box = dock_host.frame_for(panel_id) or dock_host.widget_for(panel_id) or dock_host
            dest = QRect(box.mapToGlobal(QPoint(0, 0)), box.size())
            spawn_dock_ghost(
                snapshot, dest,
                no_focus=bool(getattr(self, "cfg", {}).get("noFocusMode", True)),
            )
        if refresh and dock_host is not None:
            dock_host.trigger_landing_animation(panel_id)
        self._refresh_floating_hotkeys_state()
        if refresh:
            queue_history(self)
        return True

    def replace_committed_floats(self, apply_settings):
        """Transfer ownership to a committed document without saving torn-down widgets."""
        self._replacing_committed_floats = True
        try:
            for window in tuple(self._float_editors):
                self.finish_workspace(window)
            for pid in tuple(self.floating_windows()):
                self.dock_panel(pid, refresh=False)
            apply_settings()
            self.restore_floating_panels()
        finally:
            self._replacing_committed_floats = False

    def restore_floating_panels(self) -> None:
        """Re-open the windows that were torn off when the app last closed."""
        saved = store.load_floating_from(getattr(self, "cfg", None))
        if not saved:
            return

        # LAB can be the leader carrying the tree or a member of another group.
        restored_picker = any(registry.is_lab_panel(pid) or registry.is_wheel_panel(pid) for pid in saved)
        groups: list[list[str]] = []
        assigned = set()

        for panel_id, state in saved.items():
            if panel_id in assigned:
                continue
            if state.tree is not None and len(state.tree.panels()) > 1:
                member_pids = [p for p in state.tree.panels() if p in saved]
                if member_pids:
                    groups.append(member_pids)
                    assigned.update(member_pids)

        for panel_id, state in saved.items():
            if panel_id in assigned:
                continue
            if state.group_id and state.group_id in saved:
                leader = state.group_id
                cluster = [leader] + [p for p, s in saved.items()
                                      if s.group_id == leader and p != leader]
                groups.append([p for p in cluster if p in saved])
                assigned.update(cluster)

        for panel_id in saved:
            if panel_id not in assigned:
                groups.append([panel_id])
                assigned.add(panel_id)

        windows = self.floating_windows()
        host = getattr(self, "panel_host", None)
        no_focus = bool(getattr(self, "cfg", {}).get("noFocusMode", False))

        # Tell the MAIN host first — same rule as float_panel(): the floating
        # window adopts the panel widgets *after* this, and doing it the other
        # way round used to leave the panels listed in the main host's
        # _mounted while already living in the floating window. The host's
        # next _detach_mounted then called widget.setParent(None) on widgets
        # it no longer parented, tearing them out of the restored floating
        # window: three parentless "stray" containers whose frames still
        # claimed them (probe: restore with a 3-panel group left every
        # container parentless — tools/diag_drag_crash.py, scenario B). The
        # floating window then showed empty grips and every drag around it
        # walked corrupted bookkeeping.
        if host is not None and saved:
            host.set_floating_panels(off_main_panels(self, saved))

        for pids in groups:
            if not pids or all(pid in windows for pid in pids):
                continue
            if len(pids) == 1:
                pid = pids[0]
                if registry.is_lab_panel(pid):
                    self.float_lab_view(pid=pid, persist=False, state=saved[pid])
                else:
                    self.float_panel(pid, persist=False, refresh=False)
                continue

            leader_id = pids[0]
            leader_state = saved.get(leader_id)
            if leader_state is None:
                continue

            widgets = {}
            for pid in pids:
                w = (self._new_floating_lab_page(pid) if registry.is_lab_panel(pid)
                     else self.panel_widget(pid))
                if w is not None:
                    widgets[pid] = w

            if not widgets:
                continue

            spec = registry.panel(leader_id)
            title = spec.title if spec else leader_id
            window = FloatingPanelWindow(
                leader_id, title, self, no_focus=no_focus)
            self._wire_floating_window(window)

            for pid, widget in widgets.items():
                raw_widget = widget
                if registry.is_wheel_panel(pid):
                    origins = getattr(self, "_wheel_float_origin", None)
                    if origins is None:
                        origins = self._wheel_float_origin = {}
                    origin = "picker"
                    if host is not None:
                        try:
                            if pid in set(host.tree().panels()):
                                origin = "host"
                        except RuntimeError:
                            pass
                    origins[pid] = origin
                    widget = self._wrap_floating_wheel(pid, raw_widget)
                    widgets[pid] = widget
                windows[pid] = window
                window._panels[pid] = widget
                widget.removeEventFilter(window)
                widget.installEventFilter(window)

            tree = leader_state.tree
            if tree is None:
                from ui.panels.tree import VERTICAL, Leaf, Split
                tree = Split(VERTICAL, tuple(Leaf(pid) for pid in widgets))
            tree_pids = tuple(tree.panels())
            canonical_leader = tree_pids[0] if tree_pids else leader_id
            rect = self._resolve_float_target(canonical_leader, leader_state.rect)
            with window.batch_setup():
                window.set_tree(tree)
                window.setGeometry(*rect)
                if getattr(leader_state, "user_resized", False):
                    window._user_resized = True
                window.adjust_size_for_content(shrink=True)
                if not leader_state.on_top:
                    window.set_always_on_top(False)
            window.reveal_animated()
            window.geometry_changed.connect(lambda _pid: self._save_floating_state())

        guard = getattr(self, "_display_guard", None)
        for window in set(windows.values()):
            if guard is not None:
                from ui.window.display_guard import floating_window_key
                pids_w = getattr(window, "panel_ids", None) or (window.panel_id,)
                wkey = floating_window_key(pids_w[0] if pids_w else window.panel_id)
                if not guard.is_displaced(wkey):
                    guard.commit_window(wkey, window, reason="restore")
            if local_options(getattr(self, 'cfg', {}) or {}, window):
                self._sync_float_options(window)
            elif registry.LAB_FLOAT_ID in window.panel_ids and registry.OKLAB_FLOAT_ID not in window.panel_ids:
                # A legacy tear-off may have picked up other panels before saving.
                window.panel(registry.LAB_FLOAT_ID).set_mode_locked(False)
                window._update_window_title()
        if host is not None:
            host.set_floating_panels(off_main_panels(self, windows))
        # The host just re-mounted everything it still holds, which forces
        # every panel visible; re-apply the showSliders policy (and the
        # content height that follows from it) or disabled groups appear
        # right after startup.
        fn = getattr(self, "refresh_slider_visibility_and_order", None)
        if callable(fn):
            fn()
        if restored_picker:
            self._refresh_after_wheel_float()
        self._refresh_floating_hotkeys_state()
        # Startup must immediately honor hideWheelAffectsFloating instead of
        # showing restored wheel/LAB windows for a scope already switched off.
        self.sync_floating_picker_visibility()

    # ── bookkeeping ──────────────────────────────────────────────────────

    def refresh_floating_panels_settings(self) -> None:
        """Sync drag_enabled, allow_tab_drops, and theme chrome across all floating windows."""
        cfg = getattr(self, "cfg", {}) or {}
        drag_enabled = bool(cfg.get("panelDrag", False))
        chrome = getattr(self, "_floating_chrome", None)
        for window in set(self.floating_windows().values()):
            try:
                editing = window in getattr(self, '_float_editors', {})
                local = local_options(cfg, window)
                window.set_drag_enabled(editing or (drag_enabled and not local))
                if editing or local:
                    self._sync_float_options(window)
                else:
                    configure_tab_drops(self, window)
                if chrome is not None:
                    window.apply_chrome(chrome)
                # Settings can change what is on screen (tabs on/off, grips on/off):
                # follow the content down so toggling stacking never leaves a
                # ghost band under the panels.
                restoring = (getattr(self, '_suppress_initial_float_reveal', False)
                             or getattr(self, '_replacing_committed_floats', False))
                window.adjust_size_for_content(shrink=not restoring)
            except (RuntimeError, AttributeError):
                # A window torn down between the snapshot and the sync
                # (drop/dock during a settings change) is gone from the map
                # next call; nothing left to sync to.
                continue
        if getattr(self, "_hotkeys_ready", False):
            self._refresh_floating_hotkeys_state()

    def _save_floating_state(self, *, persist=True, committed_only=False) -> None:
        from core import config

        cfg = getattr(self, "cfg", None)
        windows = self.floating_windows()
        seen_windows = set()
        if (getattr(self, '_float_mutating', False) or getattr(self, '_replacing_committed_floats', False)
                or (getattr(self, '_exiting', False) and not committed_only)):
            return
        floating_records = store.load_floating_from(cfg) if committed_only else {}
        workspaces = dict(cfg.get(flip.FLOATS, {})) if committed_only else {}

        for pid, win in windows.items():
            if win in seen_windows:
                continue
            seen_windows.add(win)
            try:
                pids = list(win.panel_ids)
                if not pids:
                    pids = [pid]
                # Exit samples geometry, not ownership. An old/unmounted group
                # must neither resurrect members nor erase the committed layout.
                if committed_only and any(p not in floating_records or windows.get(p) is not win
                                          or (floating_records[p].group_id or p) != pids[0]
                                          for p in pids):
                    continue
                opts = local_options(cfg or {}, win)
                if opts:
                    opts['groups'] = _keep_members(opts['groups'], pids)
                    workspaces[pids[0]] = dict(opts)
                hand_sized = bool(getattr(win, "_user_resized", False))
                rect_rec = getattr(win, 'business_geometry_record', win.geometry_record)()
                home_pos_fn = getattr(self, "_popup_home_pos_for", None)
                home_pos = home_pos_fn(win) if callable(home_pos_fn) else None
                guard = getattr(self, "_display_guard", None)
                if guard is not None:
                    from ui.window.display_guard import floating_window_key
                    rect_rec = guard.persisted_rect(
                        floating_window_key(pids[0]), rect_rec, home_pos=home_pos
                    )
                elif home_pos is not None:
                    rect_rec = (home_pos.x(), home_pos.y(), rect_rec[2], rect_rec[3])
                if len(pids) == 1:
                    floating_records[pids[0]] = store.FloatingState(
                        rect_rec, win.always_on_top(),
                        user_resized=hand_sized)
                else:
                    leader = pids[0]
                    tree = win.tree()
                    for i, p in enumerate(pids):
                        floating_records[p] = store.FloatingState(
                            rect_rec,
                            win.always_on_top(),
                            tree=tree if i == 0 else None,
                            group_id=leader if i > 0 else None,
                            user_resized=hand_sized)
            except (RuntimeError, AttributeError):
                # The window was torn down while this state snapshot was
                # being written (a dock/drop race); skip it — the map no
                # longer holds it and a later save will be exact.
                continue

        store.save_floating_into(cfg, floating_records)
        if cfg is not None:
            if workspaces:
                cfg[flip.FLOATS] = workspaces
            else:
                cfg.pop(flip.FLOATS, None)
            if persist and not getattr(self, "_workspace_restoring", False):
                config.save_hotkey_config(cfg)
                queue_history(self)

    @staticmethod
    def _window_panel_ids(window) -> tuple[str, ...]:
        """Read a floating window's panel ids (property or test double method)."""
        raw = getattr(window, "panel_ids", ())
        if callable(raw):
            try:
                raw = raw()
            except TypeError:
                return ()
        try:
            return tuple(raw or ())
        except TypeError:
            return ()

    def _main_window_allows_floating_restore(self, window) -> bool:
        """Whether a soft-hidden floating window may come back right now."""
        visible_fn = getattr(self, "isVisible", None)
        main_visible = bool(visible_fn()) if callable(visible_fn) else True
        return (
            main_visible
            and not getattr(window, "_foreground_hidden", False)
            and not getattr(window, "_qr_hidden", False)
        )

    def _sync_restored_floating_color(self, window) -> None:
        """Push the current colour into pages that just came back on screen."""
        color = getattr(getattr(self, "color_state", None), "current", None)
        rgb = tuple(color.rgb) if color is not None else getattr(
            self, "current_rgb", None)
        if rgb is None:
            return
        for panel_id in self._window_panel_ids(window):
            try:
                page = window.panel(panel_id)
            except (RuntimeError, AttributeError):
                continue
            if page is None:
                continue
            if not getattr(page, "is_floating_lab_page", False):
                wheel = getattr(getattr(page, "panel", None), "wheel", None)
                if wheel is not None:
                    try:
                        wheel.set_color(*rgb, block_signals=True)
                    except (RuntimeError, AttributeError, TypeError):
                        pass
                continue
            if color is not None:
                page._sync_lab_from_owner()
                continue
            square = getattr(page, "lab_square", None)
            if square is not None:
                try:
                    square.set_color(*rgb, block_signals=True)
                except (RuntimeError, AttributeError, TypeError):
                    pass
                slider = getattr(page, "lab_slider", None)
                if slider is not None:
                    try:
                        slider.set_lightness(square.L)
                    except (RuntimeError, AttributeError):
                        pass

    def sync_floating_picker_visibility(self) -> None:
        """Non-destructively soft-hide floating wheel/LAB scopes.

        The window and its panel records stay exactly where they are: a
        window whose every panel is in a disabled scope is merely hidden and
        flagged, so re-enabling the scope restores it without recreating
        windows, remapping panels or rewriting ``floatingPanels`` /
        ``floatingWindowHotkeys``.  Mixed windows keep their sliders visible
        and only soft-hide the suppressed wheel/LAB pages inside them.
        """
        cfg = getattr(self, "cfg", None) or {}
        disabled_fn = getattr(self, "_disabled_slider_panel_ids", None)
        disabled_ids = set(disabled_fn()) if callable(disabled_fn) else set()

        for window in self._unique_floating_windows():
            if self._floating_window_dead(window):
                continue
            try:
                panel_ids = self._window_panel_ids(window)
            except (RuntimeError, AttributeError):
                continue
            if not panel_ids:
                continue

            opts = local_options(cfg, window)
            suppressed = flip.suppressed(cfg, panel_ids, local_groups=opts['groups'] if opts else None)
            if opts:
                sync_face_buttons(cfg, window, opts)

            if suppressed and suppressed.issuperset(panel_ids):
                # Every panel in this window belongs to a disabled scope.
                window._visibility_suppressed = True
                try:
                    if window.isVisible():
                        window.hide()
                except RuntimeError:
                    continue
                try:
                    window.force_native_visible(False)
                except (RuntimeError, AttributeError):
                    pass
                continue

            was_suppressed = getattr(window, "_visibility_suppressed", False) is True
            window._visibility_suppressed = False

            host = getattr(window, "panel_host", None)
            if host is not None and hasattr(host, "set_hidden_panels"):
                try:
                    if opts:
                        window._updating_visibility = True
                        try:
                            host.set_hidden_panels(suppressed)
                            host.set_stack_spacing(opts['spacing'])
                            window._update_window_title()
                        finally:
                            window._updating_visibility = False
                    else:
                        host.set_hidden_panels(disabled_ids | suppressed)
                except (RuntimeError, AttributeError):
                    pass

            if (was_suppressed or suppressed) and self._main_window_allows_floating_restore(window):
                if not was_suppressed and window.isVisible():
                    # A still-visible mixed window needs no wake-up, only the
                    # hidden page ids applied above.
                    continue
                should_show = True
                has_content = getattr(self, "_floating_window_has_visible_content", None)
                if callable(has_content):
                    try:
                        should_show = bool(has_content(window))
                    except RuntimeError:
                        should_show = True
                if should_show:
                    try:
                        window.show_without_stealing_focus()
                        window.force_native_visible(True)
                    except (RuntimeError, AttributeError):
                        continue
                    self._sync_restored_floating_color(window)

    def set_floating_foreground_visible(self, visible: bool) -> None:
        """Follow the main window's "only while the drawing app is focused".

        check_foreground_window() shows/hides the main window; the torn-off
        panels are part of the same palette, so they obey the same rule
        instead of lingering on screen over an unrelated app. A panel that
        is hidden for its own reason (module filter) stays hidden — only
        windows whose panel is still visible are brought back.

        Hiding is done in both directions: the Qt state (so the window
        behaves like a hidden widget for the rest of the app) and the real
        HWND (Qt's hide() is a no-op for a Tool window that already believes
        it is hidden because its owner is, so without the Win32 call the
        screen keeps showing the panel).
        """
        for window in list(set(self.floating_windows().values())):
            try:
                if visible and getattr(window, "_visibility_suppressed", False) is True:
                    # A scope the user switched off stays parked: the global
                    # foreground restore must not wake it.
                    window.set_foreground_hidden(False)
                    continue
                window.set_foreground_hidden(not visible)
                if visible:
                    if getattr(window, "_qr_hidden", False):
                        continue
                    # getattr/None defaults: a window whose C++ object was
                    # recycled by PyQt can surface a wrapper without its
                    # Python state (same class of teardown race the
                    # eventFilter guard covers). Nothing to mirror then.
                    panels = list(getattr(window, "_panels", {}).values())
                    window_panel = getattr(window, "_panel", None)
                    if window_panel is not None and window_panel not in panels:
                        panels.append(window_panel)
                    any_visible = any(not p.testAttribute(
                        Qt.WidgetAttribute.WA_WState_Hidden) for p in panels) if panels else True
                    if any_visible:
                        window.show_without_stealing_focus()
                        window.force_native_visible(True)
                else:
                    active = getattr(self, "_active_popup", None)
                    if active is not None and active.window is window:
                        dismiss = getattr(self, "dismiss_active_popup", None)
                        if callable(dismiss):
                            dismiss(restore_pos=True)
                    cancel_window_animations(window, restore_opacity=1.0)
                    window.hide()
                    window.force_native_visible(False)
            except (RuntimeError, AttributeError):
                # The window was docked away/deleteLater'd while an event was
                # being delivered (teardown); it is no longer in the map on
                # the next call anyway.
                continue

    def showEvent(self, event):
        """The palette is on screen again: its windows come back too."""
        super().showEvent(event)
        if getattr(self, "_suppress_floating_visibility_mirror", False):
            return
        # A pen-tip summon of the manually hidden palette is main-only.
        if getattr(self, "_user_hidden", False):
            return
        self.set_floating_foreground_visible(True)

    def hideEvent(self, event):
        """The palette went away (hotkey, tray, foreground tracker): park the
        torn-off windows with it. The tracker calls the same path explicitly;
        this covers the user-initiated hide/show toggles."""
        super().hideEvent(event)
        pdrop = getattr(self, "picker_drop", None)
        if pdrop is not None:
            pdrop.set_floating_drag_guides(False)
            pdrop.hide_drop_hint(immediate=True)
        if getattr(self, "_suppress_floating_visibility_mirror", False):
            return
        self.set_floating_foreground_visible(False)

    def refresh_floating_focus(self) -> None:
        """Re-apply the no-focus setting to windows that are already out."""
        enabled = bool(getattr(self, "cfg", {}).get("noFocusMode", False))
        for window in set(self.floating_windows().values()):
            window.set_no_focus(enabled)
