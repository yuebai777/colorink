"""No real preference edits, process lookups or desktop notifications."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QWidget

from core import photoshop_pen_notice as notice
from ui.window import tray_mixin as tray

PRODUCT = 'Adobe Photoshop 2025'
MISMATCH = notice.PenNotice(PRODUCT, False, True)
UNKNOWN = notice.PenNotice(PRODUCT, False, None)
EXE = rf'C:\Program Files\Adobe\{PRODUCT}\Photoshop.exe'
OTHER = EXE.replace('2025', '2020')


def profile(global_ink='true', paths=(EXE, OTHER), values=((1, 'true'), (2, 'false'))):
    apps = ''.join(f'<AppID{i}><ApplicationLongName>{path}</ApplicationLongName>'
                   f'<ApplicationRemoved>false</ApplicationRemoved></AppID{i}>'
                   for i, path in enumerate(('', *paths)))
    pens = ''.join(f'<ArrayElement><ApplicationAssociated>{key}</ApplicationAssociated>'
                   f'<WinUseInk>{value}</WinUseInk></ArrayElement>'
                   for key, value in [(0, global_ink), *values])
    return (f'<root><OSInterface><ApplicationMap>{apps}</ApplicationMap></OSInterface>'
            f'<TabletArray><ArrayElement><TabletTransducerArray>{pens}</TabletTransducerArray>'
            '</ArrayElement></TabletArray></root>').encode()


@pytest.mark.parametrize('data,expected', [
    (profile('false'), True), (profile('true', values=((1, 'false'),)), False),
    (profile('true', paths=(OTHER,), values=((1, 'false'),)), True),
    (profile('false', paths=(), values=()), False), (profile(values=()), None),
    (profile(paths=(EXE, EXE)), None), (profile(values=((1, 'false'), (1, 'true'))), None),
    (profile().replace(b'</WinUseInk>', b'</WinUseInk><WinUseInk>false</WinUseInk>'), None),
    (profile().replace(b'<ApplicationAssociated>1', b'<ApplicationAssociated>1</ApplicationAssociated><ApplicationAssociated>2'), None),
    (profile(values=((1, 'unknown'),)), None), (profile(paths=('Photoshop.exe',)), None),
    (profile().replace(b'<TabletArray>', b'<TabletArray><ArrayElement/>'), None),
    (profile().replace(b'<ApplicationRemoved>false', b'<ApplicationRemoved>true'), None),
    (b'<!DOCTYPE root><root/>', None), (b'<root/>', None),
])
def test_wacom_profile(data, expected):
    assert notice._wacom_ink(data, EXE.lower()) is expected


@pytest.fixture
def installation(tmp_path, monkeypatch):
    cfg = tmp_path / 'Adobe' / PRODUCT / (PRODUCT + ' Settings') / 'PSUserConfig.txt'
    cfg.parent.mkdir(parents=True)
    cfg.write_text('# comment\nUseSystemStylus 0\n', encoding='utf-8-sig')
    wacom = tmp_path / 'WTablet/Wacom_Tablet.dat'
    wacom.parent.mkdir()
    wacom.write_bytes(profile('false'))
    proc = SimpleNamespace(exe=lambda: EXE, create_time=lambda: cfg.stat().st_mtime + 60,
                           is_running=lambda: True)
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setattr(notice, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(psutil, 'Process', lambda pid: proc)
    monkeypatch.setattr(psutil, 'process_iter', lambda attrs: [SimpleNamespace(info={'name': 'Wacom_TabletUser.exe'})])
    monkeypatch.setattr(notice, '_product_name', lambda exe: None)
    monkeypatch.setattr(notice, '_loaded_wintab', Mock(return_value=True))
    return cfg, wacom, proc


def test_wintab_requires_module_and_distinguishes_unknown_driver(installation, monkeypatch):
    cfg, wacom, proc = installation
    assert notice.check_pen_settings(123) == MISMATCH
    notice._loaded_wintab.assert_called_once_with(123)
    notice._loaded_wintab.return_value = False
    assert notice.check_pen_settings(123) is None
    notice._loaded_wintab.return_value = True
    monkeypatch.setattr(psutil, 'process_iter', lambda attrs: [])
    assert notice.check_pen_settings(123) == UNKNOWN


@pytest.mark.parametrize('label', ['CC', 'CC 2015.5', 'CC 2019', '2020', '2025', '2026', '2030', '(Beta)'])
def test_settings_follow_running_version(installation, tmp_path, label):
    _, _, proc = installation
    name = 'Adobe Photoshop ' + label
    cfg = tmp_path / 'Adobe' / name / (name + ' Settings') / 'PSUserConfig.txt'
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('UseSystemStylus 0')
    proc.exe = lambda: rf'D:\Apps\{name}\Photoshop.exe'
    # The mock Wacom profile's global setting is off, regardless of the PS year.
    assert notice.check_pen_settings(123) is None
    cfg.write_text('UseSystemStylus 1')
    assert notice.check_pen_settings(123) == notice.PenNotice(name, True, False)
    notice._loaded_wintab.assert_not_called()


def test_portable_uses_embedded_name_not_folder_or_other_year(installation, monkeypatch):
    _, _, proc = installation
    proc.exe = lambda: r'D:\Portable\PS\Photoshop.exe'
    monkeypatch.setattr(psutil, 'process_iter', lambda attrs: [])
    assert notice.check_pen_settings(123) is None
    monkeypatch.setattr(notice, '_product_name', lambda exe: PRODUCT)
    assert notice.check_pen_settings(123) == UNKNOWN
    monkeypatch.setattr(notice, '_product_name', lambda exe: 'Adobe Photoshop 2020')
    assert notice.check_pen_settings(123) is None


@pytest.mark.parametrize('case', ['xp_pen', 'missing_profile', 'broken_profile', 'two_drivers', 'multiple_tablets'])
def test_unconfirmed_driver_only_suggests_checking(installation, monkeypatch, case):
    _, wacom, _ = installation
    if case in ('xp_pen', 'two_drivers'):
        names = ['PenTablet.exe'] if case == 'xp_pen' else ['Wacom_TabletUser.exe', 'HuionTablet.exe']
        monkeypatch.setattr(psutil, 'process_iter', lambda attrs: [SimpleNamespace(info={'name': n}) for n in names])
    elif case == 'missing_profile':
        wacom.unlink()
    elif case == 'broken_profile':
        wacom.write_bytes(b'<root>')
    else:
        wacom.write_bytes(profile().replace(b'<TabletArray>', b'<TabletArray><ArrayElement/>'))
    assert notice.check_pen_settings(123) == UNKNOWN


@pytest.mark.parametrize('case,expected', [
    ('on', MISMATCH), ('off', None), ('override', UNKNOWN), ('excluded', UNKNOWN),
    ('two_devices', UNKNOWN), ('templates_only', UNKNOWN), ('invalid', UNKNOWN),
    ('v20_off_stale_winink_true', None),
    ('v20_on_stale_winink_false', MISMATCH),
    ('v20_invalid_penfuncopt', UNKNOWN),
])
def test_huion_settings(installation, tmp_path, monkeypatch, case, expected):
    monkeypatch.setattr(psutil, 'process_iter', lambda attrs: [SimpleNamespace(info={'name': 'HuionTablet.exe'})])
    data = tmp_path / 'Huion/data/EKeySetting.dt'
    data.parent.mkdir(parents=True)
    exceptions = tmp_path / 'HuionTablet/DisableWinInk.cfg'
    exceptions.parent.mkdir()
    apps = ['Photoshop'] if case == 'excluded' else ['Other']
    exceptions.write_text(json.dumps({'Using': 1, 'Apps': apps}))
    profiles = {'HUION_M19F': {'WinInk': True}, 'HUION_T221': {'WinInk': False}}
    device = {'Apps': [], 'DPens': {'PenID_0': {}}, 'WinInk': case != 'off'}
    if case == 'v20_off_stale_winink_true':
        device['WinInk'] = True
        device['PenFuncOpt'] = 0x43  # 67: bit 0x04 cleared -> Windows Ink OFF
    elif case == 'v20_on_stale_winink_false':
        device['WinInk'] = False
        device['PenFuncOpt'] = 0x47  # 71: bit 0x04 set -> Windows Ink ON
    elif case == 'v20_invalid_penfuncopt':
        device['WinInk'] = True
        device['PenFuncOpt'] = True  # invalid bool instead of bitmask int
    if case == 'override':
        device['Apps'] = [EXE]
    if case != 'templates_only':
        profiles['HUION_T216'] = device
    if case == 'two_devices':
        profiles['HUION_M202'] = device
    data.write_bytes(b'{' if case == 'invalid' else json.dumps(profiles).encode() + b'\0')
    assert notice.check_pen_settings(123) == expected


@pytest.mark.parametrize('case', ['missing', 'after_launch', 'other_ps', 'ink', 'commented', 'conflict',
                                  'wacom_off', 'gone', 'denied'])
def test_silent_if_uncertain(installation, case):
    cfg, wacom, proc = installation
    if case == 'missing':
        proc.create_time = lambda: 100
        cfg.unlink()
    elif case == 'after_launch':
        proc.create_time = lambda: cfg.stat().st_mtime - 1
    elif case == 'other_ps':
        proc.exe = lambda: OTHER
    elif case in ('ink', 'commented', 'conflict'):
        cfg.write_text({'ink': 'UseSystemStylus 1', 'commented': '# UseSystemStylus 0',
                        'conflict': 'UseSystemStylus 0\nUseSystemStylus 1'}[case])
    elif case == 'wacom_off':
        wacom.write_bytes(profile('true', values=((1, 'false'),)))
    elif case == 'gone':
        proc.is_running = lambda: False
    elif case == 'denied':
        proc.exe = Mock(side_effect=psutil.AccessDenied(123))
    assert notice.check_pen_settings(123) is None
    notice._loaded_wintab.assert_not_called()


@pytest.fixture
def host(monkeypatch):
    app = QApplication.instance() or QApplication([])

    class Host(tray.TrayMixin, QWidget):
        pass

    w = Host()
    w._sync_status = ('ps', True)
    w.sync_thread = SimpleNamespace(software_mode='ps', ps_sync=SimpleNamespace(pid=123))
    w.tray_icon = Mock()
    w._pen_notice_action = Mock()
    w._pen_notice_seen = set()
    w._pen_pid = 123
    w._pen_next_check = 0
    monkeypatch.setattr(tray.QSystemTrayIcon, 'supportsMessages', lambda: True)
    monkeypatch.setattr(tray.QMessageBox, 'information', Mock())
    yield w
    w.deleteLater()
    app.processEvents()


def test_once_and_explicit_help_only(host):
    host._receive_pen_notice(123, MISMATCH)
    host._receive_pen_notice(123, MISMATCH)
    host.tray_icon.showMessage.assert_called_once()
    tray.QMessageBox.information.assert_not_called()
    host._show_pen_advice()
    advice = tray.QMessageBox.information.call_args.args[2]
    assert PRODUCT in advice and 'UseSystemStylus 0' in advice and 'Windows Ink' in advice
    host._receive_pen_notice(123, None)
    host._pen_notice_action.setVisible.assert_called_with(False)


@pytest.mark.parametrize('lang,word', [('zh', '未能确认'), ('en', "couldn't verify")])
def test_neutral_balloon_once_and_updated_menu(host, monkeypatch, lang, word):
    monkeypatch.setattr(tray.i18n, '_current_language', lang)
    host._receive_pen_notice(123, UNKNOWN)
    host._receive_pen_notice(123, UNKNOWN)
    title, message = host.tray_icon.showMessage.call_args.args[:2]
    assert word in message and 'Wacom' not in message
    assert '不匹配' not in title and 'mismatch' not in title
    host._receive_pen_notice(123, MISMATCH)
    host.tray_icon.showMessage.assert_called_once()
    host._show_pen_advice()
    assert word not in tray.QMessageBox.information.call_args.args[2]


def test_ink_disabled_advice_does_not_suggest_removing_wintab_directive(host, monkeypatch):
    monkeypatch.setattr(tray.i18n, '_current_language', 'zh')
    host._receive_pen_notice(123, notice.PenNotice(PRODUCT, True, False))
    host._show_pen_advice()
    advice = tray.QMessageBox.information.call_args.args[2]
    assert '开启 Windows Ink' in advice and 'UseSystemStylus 0' not in advice


def test_stale_result_or_pending_update(host):
    host._receive_pen_notice(777, MISMATCH)
    host._pen_notice_action.setVisible.assert_not_called()
    host._pending_tray_action = 'update'
    host._receive_pen_notice(123, MISMATCH)
    host.tray_icon.showMessage.assert_not_called()
    assert host._pending_tray_action == 'update'
    host._sync_status = ('csp', True)
    host._check_pen_notice()
    host._pen_notice_action.setVisible.assert_called_with(False)
    host._show_pen_advice()
    tray.QMessageBox.information.assert_not_called()


def test_notice_can_resume_after_update_click(host):
    host._pending_update = {'latest_version': '2.0'}
    host._pending_tray_action = 'update'
    host.settings_sidebar = Mock()
    host._show_settings_window = Mock()
    host._receive_pen_notice(123, MISMATCH)
    host.tray_icon.showMessage.assert_not_called()
    host._on_tray_message_clicked()
    host.settings_sidebar.prompt_update.assert_called_once()
    host._receive_pen_notice(123, MISMATCH)
    host.tray_icon.showMessage.assert_called_once()
    host._on_tray_message_clicked()
    host.settings_sidebar.prompt_update.assert_called_once()
    tray.QMessageBox.information.assert_not_called()


def test_menu_without_balloon_survives_language_change(host, monkeypatch):
    monkeypatch.setattr(tray.QSystemTrayIcon, 'supportsMessages', lambda: False)
    host.cfg = {}
    for name in ('toggle_region_grayscale', 'start_select_grayscale_region',
                 'reset_grayscale_region_to_maximized', 'toggle_settings_sidebar'):
        setattr(host, name, Mock())
    monkeypatch.setattr(tray.i18n, '_current_language', 'zh')
    host._build_tray_menu()
    assert not host._pen_notice_action.isVisible()
    host._receive_pen_notice(123, MISMATCH)
    host.tray_icon.showMessage.assert_not_called()
    assert host._pen_notice_action.isVisible()
    assert host._pen_notice_action.text() == 'Photoshop 压感设置建议…'
    monkeypatch.setattr(tray.i18n, '_current_language', 'en')
    host.retranslate()
    assert host._pen_notice_action.isVisible()
    assert host._pen_notice_action.text() == 'Photoshop pen pressure tips…'
    host._pen_notice_action.trigger()
    advice = tray.QMessageBox.information.call_args.args[2]
    assert 'keep WinTab' in advice and 'use Windows Ink' in advice
    host._receive_pen_notice(123, None)
    assert not host._pen_notice_action.isVisible()


def test_background_result_is_queued_and_rate_limited(host, monkeypatch):
    import threading
    import time
    threads = []

    def check(pid):
        threads.append(threading.current_thread())
        return MISMATCH

    monkeypatch.setattr(notice, 'check_pen_settings', check)
    host.pen_notice_result.connect(host._receive_pen_notice, Qt.ConnectionType.QueuedConnection)
    host._check_pen_notice()
    end = time.monotonic() + 2
    while host._pen_busy and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(.005)
    host._check_pen_notice()
    assert len(threads) == 1 and threads[0] != threading.current_thread()
    host.tray_icon.showMessage.assert_called_once()
