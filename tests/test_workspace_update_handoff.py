"""Update handoff without a real dialog, download, child process or exit."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from core import config, i18n, updater
from ui.settings import update_panel
from ui.settings_sidebar import SettingsSidebar
from ui.window.workspace import MainEdit, WorkspaceMixin


class _Panel(update_panel.UpdatePanelMixin):
    # Exercise the sidebar's actual snapshot/patch logic without constructing Qt UI.
    _load_config = SettingsSidebar._load_config
    _persist_config = SettingsSidebar._persist_config
    _write_config = SettingsSidebar._write_config


@pytest.fixture
def handoff(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'get_user_data_dir', lambda: str(tmp_path))
    effects = Mock()
    effects.finish.return_value = None
    effects.exit.side_effect = SystemExit(0)
    monkeypatch.setattr(update_panel, 'os', SimpleNamespace(_exit=effects.exit, startfile=effects.open))
    monkeypatch.setattr(updater, 'can_self_update', lambda exe: True)
    monkeypatch.setattr(updater, 'launch_installer_update', effects.installer)
    monkeypatch.setattr(updater, 'launch_onedir_update', effects.onedir)
    monkeypatch.setattr(updater, 'launch_self_replace', effects.onefile)

    buttons = {}
    box = Mock(warning=effects.warning)
    box.return_value.addButton.side_effect = lambda label, role: buttons.setdefault(label, object())
    monkeypatch.setattr(update_panel, 'QMessageBox', box)

    panel = _Panel()
    panel.btn_check_update = Mock()
    panel._parent = SimpleNamespace(_workspace_active=True, finish_all_workspaces=effects.finish,
                                    _flush_module_config_save=effects.modules,
                                    save_window_geometry=effects.geometry)
    panel._load_config()
    effects.settings.side_effect = panel._persist_config
    panel._persist_config = effects.settings

    def done(flavor='installer', path='Colorink-Setup.exe', action='更新并重启'):
        panel._pending_download_flavor = flavor
        monkeypatch.setattr(updater, 'build_flavor', lambda exe: flavor)
        box.return_value.clickedButton.side_effect = lambda: buttons[i18n.tr(action)]
        panel._on_download_done({'path': path})

    return panel, effects, done


@pytest.mark.parametrize('flavor,path', [
    ('installer', 'Colorink-Setup.exe'), ('onedir', 'Colorink-Onedir.zip'), ('onefile', 'Colorink.exe'),
])
def test_finish_and_save_before_launch_then_exit(handoff, flavor, path):
    _, effects, done = handoff
    with pytest.raises(SystemExit):
        done(flavor, path)
    assert effects.mock_calls == [call.finish(), call.modules(), call.settings(), call.geometry(),
                                  getattr(call, flavor)(path, sys.executable), call.exit(0)]


def test_stale_sidebar_patches_only_pending_preferences_onto_finished_layout(handoff):
    panel, effects, done = handoff
    config.save_hotkey_config(dict(panel.cfg, panelDrag=True, workspaceView='wheel',
                                   workspaceExtra={'order': ['rgb']}))
    panel._load_config()
    panel.cfg['fontSize'] = 120

    # Use the real commit path; only the widgets and system hooks are doubles.
    main = panel._parent = WorkspaceMixin()
    main.cfg = config.load_hotkey_config()
    del main.cfg['workspaceExtra']  # Removed while the settings window was hidden.
    main._main_edit = MainEdit((), set())
    main.workspace_editor = Mock()
    main.stack = Mock()
    main.stack.currentIndex.return_value = 1
    main.refresh_slider_visibility_and_order = Mock()
    main._refresh_floating_hotkeys_state = Mock()
    main._needs_foreground_tracker = lambda: False

    def launch(path, _current_exe):
        assert not main._workspace_active
        snapshot = config.load_hotkey_config()
        assert not snapshot['panelDrag'] and 'workspaceExtra' not in snapshot
        assert snapshot['workspaceView'] == 'lab'
        assert snapshot['fontSize'] == 120
        return path

    effects.installer.side_effect = launch
    with pytest.raises(SystemExit):
        done()


@pytest.mark.parametrize('stage', ['finish', 'modules', 'settings', 'geometry'])
def test_save_failure_warns_without_launch_fallback_or_exit(handoff, stage):
    _, effects, done = handoff
    getattr(effects, stage).side_effect = OSError('save error')
    done()
    effects.warning.assert_called_once()
    assert 'save error' in effects.warning.call_args.args[-1]
    assert not any(fn.called for fn in (effects.installer, effects.onedir, effects.onefile,
                                        effects.open, effects.exit))


def test_launch_failure_keeps_manual_fallback_without_exiting(handoff):
    panel, effects, done = handoff
    panel._parent._workspace_active = False
    effects.installer.return_value = None
    done()
    assert effects.mock_calls == [call.modules(), call.settings(), call.geometry(),
                                  call.installer('Colorink-Setup.exe', sys.executable),
                                  call.open('Colorink-Setup.exe')]


def test_close_does_not_end_a_workspace(handoff):
    _, effects, done = handoff
    done(action='关闭')
    assert not effects.mock_calls
