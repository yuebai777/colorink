"""Opening a drawing app must not interrupt the artist with sync setup."""
import os
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from ui.window.sync_mixin import SyncMixin


@pytest.mark.parametrize("mode", ["ps", "udm"])
def test_automatic_launch_keeps_sync_status_without_modal(monkeypatch, mode):
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "started_from_drawing_app", True, raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    scheduled = []
    monkeypatch.setattr(QTimer, "singleShot", lambda *args: scheduled.append(args))
    monkeypatch.setattr("ui.window.sync_mixin.is_csp_running", lambda: True)
    window = SyncMixin()
    window._ps_perm_prompted = False
    window._prompt_relaunch_as_admin = lambda mode: scheduled.append(mode)
    companion = SimpleNamespace(has_session=lambda: False)
    pc = SimpleNamespace(status_lite=lambda: {"running": True, "bridgeState": "bridge_disabled"})
    window.sync_thread = SimpleNamespace(software_mode=mode, companion_sync=companion,
                                         photocraft_sync=pc)
    window.on_sync_error_changed(mode, "Permission denied", True)
    window.sync_thread.software_mode = "companion"
    window.maybe_prompt_photocraft_bridge()
    window.maybe_prompt_companion_connection()
    companion.has_session = lambda: True
    window.maybe_prompt_companion_reconnection()
    assert window._sync_error == (mode, "Permission denied", True)
    assert scheduled == []
    window.settings_sidebar = SimpleNamespace(isVisible=lambda: True)
    window.maybe_prompt_photocraft_bridge()
    assert len(scheduled) == 1
