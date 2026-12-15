"""Context menus and panel actions for floating windows."""

from __future__ import annotations

from ui.panels import registry
from ui.window.lab_pages import offers_picker_tabs


class FloatingMenusMixin:

    def _show_floating_options(self, window, global_pos) -> None:
        """Offer group flips, tab shortcuts and window actions, not module settings."""
        from PyQt6.QtWidgets import QMenu
        from core import config as _config, i18n

        if self._floating_window_dead(window):
            return
        pages, lab_pages, slider_pids = self._classify_floating_window(window)
        menu = QMenu(self)
        faces = getattr(self, 'workspace_face_menu', None)
        if callable(faces):
            faces(menu, window)
        if not pages and not lab_pages and not slider_pids:
            action = menu.addAction(i18n.tr("此浮窗没有色图页"))
            action.setEnabled(False)
            menu.exec(global_pos)
            return

        win_id = getattr(window, "panel_id", "") or ""
        hk = _config.get_floating_window_hotkeys(getattr(self, "cfg", {}), win_id)

        follow_wheel_tab = follow_slider_tab = next_tab = open_hotkeys = close = None
        if offers_picker_tabs(pages, lab_pages, slider_pids):
            follow_wheel_tab = menu.addAction(i18n.tr("跟随全局色轮标签快捷键"))
            follow_wheel_tab.setCheckable(True)
            follow_wheel_tab.setChecked(bool(hk["follow_global_wheel_tab"]))

        if slider_pids:
            if pages:
                menu.addSeparator()
            follow_slider_tab = menu.addAction(i18n.tr("跟随全局滑条标签快捷键"))
            follow_slider_tab.setCheckable(True)
            follow_slider_tab.setChecked(bool(hk["follow_global_slider_tab"]))

        if self._floating_window_has_tabs(window):
            next_tab = menu.addAction(i18n.tr("切换到下一个标签页"))

        open_settings = getattr(self, "_show_settings_window", None)
        if callable(open_settings):
            if not menu.isEmpty():
                menu.addSeparator()
            open_hotkeys = menu.addAction(i18n.tr("本浮窗快捷键设置..."))

        if lab_pages and not pages and not slider_pids:
            if not menu.isEmpty():
                menu.addSeparator()
            titles = []
            for pid in window.panel_ids:
                plane = getattr(window.panel(pid), 'lab_square', None)
                mode = getattr(plane, 'render_mode', registry.lab_panel_mode(pid))
                titles.append('OKLab' if mode == 'oklab' else 'LAB')
            close = menu.addAction(i18n.tr("关闭 LAB 浮窗").replace("LAB", ' / '.join(titles)))

        picked = menu.exec(global_pos)
        if picked is None:
            return
        if picked is close:
            if getattr(window, '_workspace_options', None):
                window._on_close_requested()
            else:
                for pid in window.panel_ids:
                    if self.floating_windows().get(pid) is window:
                        self._close_lab_float(pid)
        elif picked is follow_wheel_tab:
            self._set_floating_follow_flag(
                win_id, "follow_global_wheel_tab",
                not hk["follow_global_wheel_tab"],
            )
        elif picked is follow_slider_tab:
            self._set_floating_follow_flag(
                win_id, "follow_global_slider_tab",
                not hk["follow_global_slider_tab"],
            )
        elif picked is next_tab:
            self._advance_floating_window_tabs(window)
        elif picked is open_hotkeys and callable(open_settings):
            open_settings(0)

    def panel_menu_for(self, panel_id: str):
        """The (action, label) pairs to offer for this panel right now."""
        from ui.panels import menu

        floating = panel_id in self.floating_windows()
        actions = menu.panel_menu_actions(panel_id, floating)
        if floating:
            return tuple(entry for entry in actions if entry[0] != menu.HIDE)
        return actions

    def run_panel_action(self, panel_id: str, action: str) -> bool:
        """Carry out a menu choice. False when the action means nothing."""
        from core import config
        from ui.panels import menu

        if action == menu.FLOAT:
            return self.float_panel(panel_id)
        if action == menu.DOCK:
            return self.dock_panel(panel_id)
        if action == menu.HIDE:
            if hasattr(self, "workspace_hide"):
                return self.workspace_hide(panel_id)
            key = menu.visibility_key(panel_id)
            if not key:
                return False
            # Put it away first: hiding a panel that is out would leave its
            # window on screen with nothing in it.
            self.dock_panel(panel_id)
            self.cfg[key] = False
            config.save_hotkey_config(self.cfg)
            self.refresh_slider_visibility_and_order()
            return True
        return False

    def show_panel_menu(self, panel_id: str, global_pos) -> None:
        """Pop the panel menu where the user right-clicked."""
        from PyQt6.QtWidgets import QMenu

        entries = self.panel_menu_for(panel_id)
        if not entries:
            return
        from core import i18n
        from ui.panels import menu
        popup = QMenu(self)
        choices = {}
        create = getattr(self, 'create_floating_workspace', None)
        window = self.floating_windows().get(panel_id)
        if getattr(window, '_workspace_options', None):
            self._show_floating_options(window, global_pos)
            return
        for action, label in entries:
            if action == menu.FLOAT and callable(create):
                label = i18n.tr('新建浮窗')
            choices[popup.addAction(label)] = action
        picked = popup.exec(global_pos)
        if picked is not None:
            if choices[picked] == menu.FLOAT and callable(create):
                create()
            else:
                self.run_panel_action(panel_id, choices[picked])
