"""CSP Companion Mode setup & reconnect dialog (UI layer).

Extracted from ``core/csp_companion_sync.py`` to keep ``core/`` free of
``PyQt6.QtWidgets`` dependencies. Uses centralized theme tokens and semantic
``objectName`` selectors instead of scattered inline stylesheets.
"""

from __future__ import annotations

from collections.abc import Callable
import threading
import time

from PyQt6 import sip
from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QCursor, QImage
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from ui.dialog_job import DialogJob
from core.foreground import (
    find_csp_companion_qr_window,
    get_widget_screen_rect,
    rects_overlap,
)
from ui.theme_contrast import derive_chrome_palette, readable_ink

_DEFAULT_BG = "#2e2e2e"
_DEFAULT_BAR_BG = "#262626"
_DEFAULT_BORDER = "#555555"


def _companion_dialog_tokens() -> dict[str, str]:
    palette = derive_chrome_palette(_DEFAULT_BG, _DEFAULT_BAR_BG, _DEFAULT_BORDER)
    text = readable_ink(_DEFAULT_BG)
    return {
        "bg": _DEFAULT_BG,
        "text": text,
        "muted": "#888888",
        "accent": "#5a94e2",
        "accent_hover": "#6aa4f2",
        "ok": "#4a4",
        "warn": "#c84",
        "error": "#c44",
        "input_bg": palette["input_bg"],
        "border": palette["input_border"],
        "btn_bg": palette["mode_btn_bg"],
        "btn_hover": palette["bar_hover_bg"],
        "btn_fg": palette["mode_btn_fg"],
    }


def _build_companion_dialog_qss(tokens: dict[str, str]) -> str:
    return f"""
        QDialog {{
            background-color: {tokens["bg"]};
        }}
        QLabel {{
            color: {tokens["text"]};
            background: transparent;
            font-size: 12px;
        }}
        QLabel#CompanionSeparator {{
            background-color: {tokens["border"]};
        }}
        QLabel#CompanionStatus {{
            color: {tokens["muted"]};
        }}
        QLabel#CompanionStatus[state="info"] {{
            color: {tokens["accent"]};
        }}
        QLabel#CompanionStatus[state="ok"] {{
            color: {tokens["ok"]};
            font-weight: bold;
        }}
        QLabel#CompanionStatus[state="warn"] {{
            color: {tokens["warn"]};
        }}
        QLabel#CompanionStatus[state="error"] {{
            color: {tokens["error"]};
        }}
        QLineEdit {{
            background-color: {tokens["input_bg"]};
            border: 1px solid {tokens["border"]};
            color: {tokens["text"]};
            border-radius: 3px;
            padding: 5px 8px;
            font-size: 12px;
        }}
        QLineEdit:focus {{
            border-color: {tokens["accent"]};
        }}
        QPushButton {{
            background-color: {tokens["btn_bg"]};
            border: 1px solid {tokens["border"]};
            color: {tokens["btn_fg"]};
            border-radius: 3px;
            padding: 5px 14px;
            font-size: 12px;
        }}
        QPushButton:hover {{
            background-color: {tokens["btn_hover"]};
            border-color: {tokens["accent"]};
        }}
        QPushButton:default {{
            background-color: {tokens["accent"]};
            border-color: {tokens["accent"]};
            color: #ffffff;
        }}
        QPushButton:default:hover {{
            background-color: {tokens["accent_hover"]};
        }}
        QPushButton:disabled {{
            background-color: {tokens["bg"]};
            color: {tokens["muted"]};
            border-color: {tokens["border"]};
        }}
        QCheckBox#CompanionSuppressCheck {{
            color: {tokens["muted"]};
            background: transparent;
            font-size: 11px;
            spacing: 6px;
        }}
    """


def _set_status(label: QLabel, text: str, state: str = "muted") -> None:
    label.setText(text)
    label.setProperty("state", state)
    style = label.style()
    if style is not None:
        style.unpolish(label)
        style.polish(label)
    label.update()


def position_dialog_clear_of_qr(
    dlg: QDialog,
    qr_rect: tuple[int, int, int, int] | None = None,
) -> None:
    """Place *dlg* away from the upper-middle area where CSP pops up its QR dialog."""
    dlg.adjustSize()
    w = max(dlg.width(), dlg.sizeHint().width(), 440)
    h = max(dlg.height(), dlg.sizeHint().height(), 220)

    screen = None
    if qr_rect is not None:
        cx_p = (qr_rect[0] + qr_rect[2]) // 2
        cy_p = (qr_rect[1] + qr_rect[3]) // 2
        for s in QApplication.screens():
            dpr = max(0.5, float(s.devicePixelRatio() or 1.0))
            geo = s.geometry()
            sl = round(geo.left() * dpr)
            st = round(geo.top() * dpr)
            sr = sl + round(geo.width() * dpr)
            sb = st + round(geo.height() * dpr)
            if sl <= cx_p <= sr and st <= cy_p <= sb:
                screen = s
                break
    if screen is None:
        try:
            screen = QApplication.screenAt(QCursor.pos())
        except Exception:
            screen = None
    if screen is None:
        screen = QApplication.primaryScreen()
    if screen is None:
        return

    avail = screen.availableGeometry()
    dpr = max(0.5, float(screen.devicePixelRatio() or 1.0))

    def _clamp(x: int, y: int) -> tuple[int, int]:
        cx = max(avail.left() + 12, min(x, avail.right() - w - 12))
        cy = max(avail.top() + 12, min(y, avail.bottom() - h - 12))
        return cx, cy

    default_x, default_y = _clamp(
        avail.center().x() - w // 2,
        avail.bottom() - h - 32,
    )

    if qr_rect is None:
        dlg.move(default_x, default_y)
        return

    ql = round(qr_rect[0] / dpr)
    qt = round(qr_rect[1] / dpr)
    qr = round(qr_rect[2] / dpr)
    qb = round(qr_rect[3] / dpr)
    qr_logical = (ql, qt, qr, qb)

    candidates = [
        _clamp(default_x, default_y),
        _clamp((ql + qr) // 2 - w // 2, qb + 20),
        _clamp(avail.right() - w - 24, avail.bottom() - h - 24),
        _clamp(avail.left() + 24, avail.bottom() - h - 24),
        _clamp(qr + 20, qt),
        _clamp(ql - w - 20, qt),
        _clamp((ql + qr) // 2 - w // 2, qt - h - 20),
    ]
    for cx, cy in candidates:
        cand_phys = (
            round(cx * dpr),
            round(cy * dpr),
            round((cx + w) * dpr),
            round((cy + h) * dpr),
        )
        if not rects_overlap(cand_phys, qr_rect, margin=16):
            dlg.move(cx, cy)
            return

    cur_rect = get_widget_screen_rect(dlg)
    if cur_rect is None or rects_overlap(cur_rect, qr_rect, margin=12):
        dlg.move(*_clamp((qr_logical[0] + qr_logical[2]) // 2 - w // 2, qb + 20))


class _CompanionConnectBridge(QObject):
    """Thread-safe signal bridge delivering background TCP connect results to Qt."""

    connect_done = pyqtSignal(int, bool, bool, int, bool)


def _qimage_to_pil(qimg: QImage):
    """Convert a Qt QImage into a PIL RGB Image without temporary files."""
    if qimg.isNull():
        return None
    from PIL import Image

    rgba = qimg.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    if w <= 0 or h <= 0:
        return None
    bits = rgba.constBits()
    if bits is None:
        return None
    nbytes = rgba.sizeInBytes()
    bits.setsize(nbytes)
    stride = rgba.bytesPerLine()
    raw = bytes(bits)
    return Image.frombytes("RGBA", (w, h), raw, "raw", "RGBA", stride, 1).convert("RGB")


def _restore_scan(state, dialog):
    pending = state.pop('restore_pending', None)
    if pending is not None:
        restore, snapshot = pending
        host = getattr(restore, '__self__', None)
        if isinstance(host, QObject) and sip.isdeleted(host):
            return  # parent destruction is already tearing down the host
        restore(snapshot, dialog)


class _ScanCleanup(QObject):
    """Keep scan recovery alive across GC preceding DeferredDelete."""
    def __init__(self, state):
        super().__init__(QApplication.instance())
        self.state = state

    @pyqtSlot()
    def finish(self):
        state, self.state = self.state, None
        self.deleteLater()
        state['closed'] = True
        state['scanning'] = False
        _restore_scan(state, None)


class _CompanionDialog(QDialog):
    _state: dict[str, object]
    watch_tick: Callable[[], None]

    def closeEvent(self, event) -> None:
        # QDialog only rejects visible dialogs on close. A hidden dialog still
        # owns the QR watch and may have a scan awaiting restoration.
        if not self.isVisible() and not self._state["closed"]:
            event.accept()
            self.reject()
            return
        super().closeEvent(event)

    @pyqtSlot()
    def _watch_timeout(self) -> None:
        # Use a QObject receiver rather than a PyQt proxy for the closure:
        # cyclic GC can clear it before the GUI thread runs DeferredDelete.
        self.watch_tick()


def create_companion_dialog(
    parent: QWidget | None = None,
    *,
    reconnect_mode: bool = False,
    auto_show_without_activating: bool = False,
    auto_prompt_enabled: bool = True,
    on_auto_prompt_changed_cb: Callable[[bool], None] | None = None,
    hide_for_scan_cb: Callable[[QDialog], object] | None = None,
    restore_after_scan_cb: Callable[[object, QDialog | None], None] | None = None,
    find_qr_window_cb: Callable[[], tuple[int, tuple[int, int, int, int]] | None] | None = None,
    sync_overlap_cb: Callable[[tuple[int, int, int, int] | None], None] | None = None,
    on_connected_cb: Callable[[], None] | None = None,
    on_dismissed_cb: Callable[[bool], None] | None = None,
) -> QDialog:
    """Build the CSP Companion setup / reconnect dialog with QR auto-watch."""
    from core.csp_companion_sync import CSPCompanionSync

    dlg = _CompanionDialog(parent)
    dlg.setWindowTitle(
        i18n.tr("CSP 智能手机需要重新连接")
        if reconnect_mode
        else i18n.tr("CSP 智能手机连接")
    )
    dlg.setMinimumWidth(460)
    dlg.setWindowFlags(
        Qt.WindowType.Dialog
        | Qt.WindowType.WindowStaysOnTopHint
        | Qt.WindowType.CustomizeWindowHint
        | Qt.WindowType.WindowTitleHint
        | Qt.WindowType.WindowCloseButtonHint
    )
    if auto_show_without_activating:
        dlg.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

    tokens = _companion_dialog_tokens()
    dlg.setStyleSheet(_build_companion_dialog_qss(tokens))

    layout = QVBoxLayout(dlg)
    layout.setSpacing(10)

    if reconnect_mode:
        guide_text = i18n.tr(
            "<b style='font-size:13px;'>CSP 智能手机连接已断开，请重新连接</b>"
        )
        step1_html = i18n.tr(
            "在 <b>CLIP STUDIO PAINT</b> 顶部点击菜单 <b>文件 → 连接智能手机</b>"
        )
        step1_sub = i18n.tr("（弹出二维码窗口时，Colorink 若有遮挡会自动临时隐藏）")
        step2_html = i18n.tr(
            "二维码窗口弹出后将自动扫描重连，或点击下方 <b>自动扫描二维码</b>"
        )
        step2_sub = i18n.tr("（也可手动粘贴二维码链接 URL）")
        steps_html = (
            "<table>"
            + f"<tr><td style='padding:4px 8px; vertical-align:top; color:{tokens['accent']};'><b>①</b></td>"
            + f"<td style='padding:4px 0;'>{step1_html}<br>"
            + f"<span style='color:{tokens['muted']}; font-size:10px;'>{step1_sub}</span></td></tr>"
            + f"<tr><td style='padding:4px 8px; vertical-align:top; color:{tokens['accent']};'><b>②</b></td>"
            + f"<td style='padding:4px 0;'>{step2_html}<br>"
            + f"<span style='color:{tokens['muted']}; font-size:10px;'>{step2_sub}</span></td></tr>"
            + "</table>"
        )
    else:
        guide_text = i18n.tr(
            "<b style='font-size:13px;'>CSP 智能手机连接 — 操作步骤</b>"
        )
        s1 = i18n.tr("打开 <b>CLIP STUDIO PAINT</b>")
        s2 = i18n.tr("点击菜单 <b>文件 → 连接智能手机</b>")
        s2_sub = i18n.tr("（CSP 会弹出二维码窗口；扫描时 Colorink 会自动临时隐藏以避免遮挡）")
        s3 = i18n.tr("点击下方 <b>自动扫描二维码</b>，")
        s3_sub = i18n.tr("或手动粘贴二维码旁边的 URL")
        steps_html = (
            "<table>"
            + f"<tr><td style='padding:4px 8px; vertical-align:top; color:{tokens['accent']};'><b>①</b></td>"
            + f"<td style='padding:4px 0;'>{s1}</td></tr>"
            + f"<tr><td style='padding:4px 8px; vertical-align:top; color:{tokens['accent']};'><b>②</b></td>"
            + f"<td style='padding:4px 0;'>{s2}<br>"
            + f"<span style='color:{tokens['muted']}; font-size:10px;'>{s2_sub}</span></td></tr>"
            + f"<tr><td style='padding:4px 8px; vertical-align:top; color:{tokens['accent']};'><b>③</b></td>"
            + f"<td style='padding:4px 0;'>{s3}<br>"
            + f"<span style='color:{tokens['muted']}; font-size:10px;'>{s3_sub}</span></td></tr>"
            + "</table>"
        )

    guide = QLabel(guide_text)
    guide.setObjectName("CompanionTitle")
    guide.setWordWrap(True)
    layout.addWidget(guide)

    steps = QLabel(steps_html)
    steps.setWordWrap(True)
    steps.setTextFormat(Qt.TextFormat.RichText)
    layout.addWidget(steps)

    sep = QLabel("")
    sep.setObjectName("CompanionSeparator")
    sep.setFixedHeight(1)
    layout.addWidget(sep)

    url_label = QLabel(i18n.tr("<b>连接 URL</b>（可选，手动粘贴链接）："))
    layout.addWidget(url_label)
    url_input = QLineEdit()
    url_input.setPlaceholderText(i18n.tr("粘贴以 https://companion.clip-studio.com 开头的 URL"))
    layout.addWidget(url_input)

    status_lbl = QLabel(
        i18n.tr("等待在 CSP 中打开「文件 → 连接智能手机」...")
        if reconnect_mode
        else ""
    )
    status_lbl.setObjectName("CompanionStatus")
    status_lbl.setProperty("state", "muted")
    status_lbl.setWordWrap(True)
    layout.addWidget(status_lbl)

    suppress_cb: QCheckBox | None = None
    if auto_show_without_activating:
        suppress_cb = QCheckBox(
            i18n.tr("不再自动弹出此提示（可在「设置 → 同步」中重新开启）")
        )
        suppress_cb.setObjectName("CompanionSuppressCheck")
        suppress_cb.setChecked(not bool(auto_prompt_enabled))

        def _on_suppress_toggled(checked: bool) -> None:
            if callable(on_auto_prompt_changed_cb):
                try:
                    on_auto_prompt_changed_cb(not bool(checked))
                except Exception:
                    pass

        _ = suppress_cb.toggled.connect(_on_suppress_toggled)
        layout.addWidget(suppress_cb)

    btn_layout = QHBoxLayout()
    btn_layout.setSpacing(8)

    scan_btn = QPushButton(i18n.tr("自动扫描二维码"))
    scan_btn.setToolTip(i18n.tr("直接抓取 CSP 二维码窗口或临时隐藏软件截屏搜索"))

    paste_btn = QPushButton(i18n.tr("剪贴板导入"))
    paste_btn.setToolTip(i18n.tr("从剪贴板读取二维码截图或连接 URL"))

    connect_btn = QPushButton(i18n.tr("连接"))
    connect_btn.setObjectName("CompanionPrimaryBtn")
    connect_btn.setDefault(True)

    cancel_btn = QPushButton(i18n.tr("稍后") if reconnect_mode else i18n.tr("取消"))

    btn_layout.addWidget(scan_btn)
    btn_layout.addWidget(paste_btn)
    btn_layout.addStretch()
    btn_layout.addWidget(cancel_btn)
    btn_layout.addWidget(connect_btn)
    layout.addLayout(btn_layout)

    state: dict[str, object] = {
        "ok": False,
        "closed": False,
        "scanning": False,
        "connecting": False,
        "connect_gen": 0,
        "notified_connected": False,
        "qr_attempts": {},
        "pending_auto_hwnd": 0,
        "last_qr_hwnd": 0,
        "qr_first_seen_ts": 0.0,
        "last_qr_rect": None,
    }
    dlg._state = state
    instance = CSPCompanionSync()
    bridge = _CompanionConnectBridge(dlg)
    scanner = DialogJob(dlg, 'companion.scan')

    def restore_scan():
        _restore_scan(state, None if state['closed'] else dlg)

    def cancel_scan():
        scanner.cancel()
        state['scanning'] = False
        restore_scan()
    qr_finder = find_qr_window_cb or find_csp_companion_qr_window

    setattr(dlg, "result_ok", False)
    setattr(dlg, "_reconnect_mode", reconnect_mode)
    setattr(dlg, "_auto_prompt", auto_show_without_activating)
    setattr(dlg, "_suppress_auto_prompt_cb", suppress_cb)

    def _is_alive() -> bool:
        return not bool(state["closed"])

    def _default_hide(d: QDialog) -> bool:
        was_vis = d.isVisible()
        if was_vis:
            d.hide()
        return was_vis

    def _default_restore(snap: object, d: QDialog | None) -> None:
        if snap and d is not None:
            d.show()
            d.raise_()

    hide_fn = hide_for_scan_cb or _default_hide
    restore_fn = restore_after_scan_cb or _default_restore

    from ui.window_events import WindowWatch
    watch_timer = WindowWatch(dlg)

    def _set_buttons_enabled(enabled: bool) -> None:
        connect_btn.setEnabled(enabled)
        scan_btn.setEnabled(enabled)
        paste_btn.setEnabled(enabled)

    def _apply_qr_info(info: dict) -> None:
        instance._host = info["host"]
        hosts = info.get("hosts")
        instance._candidate_hosts = list(hosts) if isinstance(hosts, list) and hosts else [info["host"]]
        instance._port = info["port"]
        instance._password = info["password"]
        if info.get("generation"):
            instance._generation = info["generation"]

    def _show_vanished_qr_warning() -> None:
        if not _is_alive() or state["ok"] or state["connecting"]:
            return
        _set_status(
            status_lbl,
            i18n.tr(
                "检测到 CSP 二维码窗口一闪而过并已关闭（此现象属于 CSP 自身异常）：\n"
                "1. 检查后台托盘或手机端是否已自动连接（连接成功时 CSP 会自动关闭二维码）\n"
                "2. 临时关闭代理/VPN（如 Clash TUN）或安全软件拦截后重试\n"
                "3. 确认 CSP 已打开画布且处于工作室模式，或在 CSP「首选项 → 连接智能手机」中更换端口"
            ),
            "warn",
        )
        _set_buttons_enabled(True)
        scan_btn.setText(i18n.tr("重新扫描"))

    def _finish_connected() -> None:
        if state["notified_connected"]:
            return
        state["notified_connected"] = True
        state["ok"] = True
        state["connecting"] = False
        setattr(dlg, "result_ok", True)
        watch_timer.stop()
        instance._disconnect()
        if callable(on_connected_cb):
            try:
                on_connected_cb()
            except Exception:
                pass
        _set_status(
            status_lbl,
            i18n.tr("✓ 重新连接成功！颜色同步已恢复")
            if reconnect_mode
            else i18n.tr("✓ 连接成功！颜色同步已启动"),
            "ok",
        )
        QTimer.singleShot(1000, lambda: dlg.accept() if _is_alive() else None)

    def _on_connect_done(
        gen: int,
        ok: bool,
        auto_triggered: bool,
        qr_hwnd: int,
        from_clipboard_image: bool,
    ) -> None:
        if not _is_alive() or gen != int(state["connect_gen"]):
            return
        state["connecting"] = False
        if ok:
            _finish_connected()
            return

        if auto_triggered and qr_hwnd:
            attempts_map = state["qr_attempts"]
            assert isinstance(attempts_map, dict)
            attempts = int(attempts_map.get(qr_hwnd, 0))
            if attempts < 2:
                _set_status(status_lbl, i18n.tr("连接重试中，请保持 CSP 二维码窗口打开..."), "warn")
                _set_buttons_enabled(True)
                QTimer.singleShot(450, lambda h=qr_hwnd: _auto_scan_for_hwnd(h))
                return

        if from_clipboard_image:
            msg = i18n.tr(
                "已识别二维码，但连接被拒绝 — 请确认：\n"
                "1. CSP 的\"连接智能手机\"窗口仍保持打开（窗口关闭后 CSP 会立即停止配对监听，截图也会随之失效）\n"
                "2. 关闭代理/VPN（如 Clash TUN）并确认防火墙未阻止本地 TCP 连接"
            )
        else:
            msg = i18n.tr(
                "连接失败 — 请确认：\n"
                "1. CSP 正在运行且\"连接智能手机\"窗口已打开\n"
                "2. URL 完整且未过期（每次打开都会生成新的）\n"
                "3. 防火墙未阻止 TCP 连接"
            )
        _set_status(status_lbl, msg, "error")
        _set_buttons_enabled(True)
        scan_btn.setText(i18n.tr("重新扫描"))

    bridge.connect_done.connect(_on_connect_done)

    def _complete_connect(
        auto_triggered: bool = False,
        qr_hwnd: int = 0,
        from_clipboard_image: bool = False,
    ) -> None:
        if not _is_alive() or state["connecting"] or state["ok"]:
            return
        _set_buttons_enabled(False)
        url_text = url_input.text().strip()

        if url_text:
            info = CSPCompanionSync.decode_qr_text(url_text)
            if info:
                _apply_qr_info(info)
            else:
                _set_status(status_lbl, i18n.tr("URL 格式不正确，请检查后重试"), "error")
                _set_buttons_enabled(True)
                return

        if not instance._host:
            _set_status(status_lbl, i18n.tr("请先扫描二维码或粘贴 URL"), "error")
            _set_buttons_enabled(True)
            return

        _set_status(
            status_lbl,
            i18n.tr("正在连接 {host}:{port}...", host=instance._host, port=instance._port),
            "info",
        )
        state["connecting"] = True
        gen = int(state["connect_gen"]) + 1
        state["connect_gen"] = gen
        if hasattr(instance, "reset_abort"):
            instance.reset_abort()

        host = instance._host
        port = instance._port
        password = instance._password
        generation = instance._generation

        def _connect_worker() -> None:
            ok = False
            try:
                ok = bool(
                    instance.connect(
                        host=host,
                        port=port,
                        password=password,
                        generation=generation,
                    )
                )
            except Exception:
                ok = False
            try:
                bridge.connect_done.emit(
                    gen, ok, auto_triggered, qr_hwnd, from_clipboard_image
                )
            except RuntimeError:
                pass

        threading.Thread(
            target=_connect_worker,
            daemon=True,
            name="csp-companion-connect",
        ).start()

    def do_clipboard_import() -> None:
        if not _is_alive() or state["scanning"] or state["connecting"] or state["ok"]:
            return
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return
        mime = clipboard.mimeData()
        text = (clipboard.text() or "").strip()
        if mime is not None and mime.hasImage():
            image = clipboard.image()
            if not image.isNull():
                state["scanning"] = True
                _set_buttons_enabled(False)
                scanner.submit(lambda: CSPCompanionSync.scan_qr_from_image(_qimage_to_pil(image)),
                               lambda info: clipboard_done(info, text))
                return
        clipboard_done(None, text)

    def clipboard_done(info, text):
        state["scanning"] = False
        _set_buttons_enabled(True)
        if info:
            _set_status(status_lbl, i18n.tr("✓ 已从剪贴板图片识别 CSP 服务器: {host}:{port}",
                                          host=info["host"], port=info["port"]), "ok")
            _apply_qr_info(info)
            url_input.clear()
            _complete_connect(auto_triggered=False, from_clipboard_image=True)
            return
        if text:
            info = CSPCompanionSync.decode_qr_text(text)
            if info:
                url_input.setText(text)
                _apply_qr_info(info)
                _complete_connect(auto_triggered=False)
                return

        _set_status(
            status_lbl,
            i18n.tr("剪贴板中未检测到 CSP 二维码图片或连接 URL"),
            "warn",
        )

    def do_scan(
        auto_triggered: bool = False,
        target_rect: tuple[int, int, int, int] | None = None,
        qr_hwnd: int = 0,
    ) -> None:
        if not _is_alive() or state["scanning"] or state["connecting"] or state["ok"]:
            return
        state["scanning"] = True
        _set_buttons_enabled(False)
        scan_btn.setText(i18n.tr("扫描中..."))

        # Fast-path: capture the CSP QR dialog bitmap directly via PrintWindow
        # with zero window-hide flicker and zero 180ms wait when a live HWND exists.
        direct_hwnd = qr_hwnd or int(state["last_qr_hwnd"] or 0)
        def screen_capture():
            if not _is_alive() or not state["scanning"]:
                return
            rect = target_rect if target_rect is not None else state["last_qr_rect"]
            scanner.submit(lambda: CSPCompanionSync.scan_qr_code(target_rect=rect), scanned)

        def fallback():
            _set_status(status_lbl, i18n.tr("正在临时隐藏软件并扫描屏幕上的二维码..."), "info")
            snap = hide_fn(dlg)
            state['restore_pending'] = restore_fn, snap
            QTimer.singleShot(180, screen_capture)

        def direct_done(info):
            if info:
                scanned(info, direct_hwnd)
            else:
                fallback()

        def scanned(info, hwnd=qr_hwnd):
            restore_scan()
            state["scanning"] = False
            if not _is_alive() or state["ok"]:
                return
            if info:
                _set_status(
                    status_lbl,
                    i18n.tr("✓ 发现 CSP 服务器: {host}:{port}", host=info["host"], port=info["port"]),
                    "ok",
                )
                _apply_qr_info(info)
                url_input.clear()
                _complete_connect(auto_triggered=auto_triggered, qr_hwnd=hwnd)
            else:
                if auto_triggered and qr_hwnd:
                    attempts_map = state["qr_attempts"]
                    assert isinstance(attempts_map, dict)
                    attempts = int(attempts_map.get(qr_hwnd, 0))
                    if attempts < 2:
                        _set_status(
                            status_lbl,
                            i18n.tr("已检测到「连接智能手机」窗口，等待二维码显示后重试..."),
                            "info",
                        )
                        _set_buttons_enabled(True)
                        scan_btn.setText(i18n.tr("重新扫描"))
                        QTimer.singleShot(450, lambda h=qr_hwnd: _auto_scan_for_hwnd(h))
                        return
                    _set_status(
                        status_lbl,
                        i18n.tr("已检测到「连接智能手机」窗口，但未识别到二维码，请点击「重新扫描」"),
                        "warn",
                    )
                else:
                    _set_status(
                        status_lbl,
                        i18n.tr(
                            "未找到二维码 — 请确认 CSP 的\"连接智能手机\"窗口可见，\n"
                            "或手动粘贴 URL 后点击\"连接\""
                        ),
                        "warn",
                    )
                _set_buttons_enabled(True)
                scan_btn.setText(i18n.tr("重新扫描"))

        if direct_hwnd:
            scanner.submit(lambda: CSPCompanionSync.scan_qr_from_hwnd(direct_hwnd), direct_done)
        else:
            fallback()

    def _auto_scan_for_hwnd(hwnd: int) -> None:
        if not _is_alive() or state["scanning"] or state["connecting"] or state["ok"]:
            return
        if state["pending_auto_hwnd"] == hwnd:
            state["pending_auto_hwnd"] = 0
        hit = None
        try:
            hit = qr_finder()
        except Exception:
            hit = None
        if hit is None:
            if int(state["last_qr_hwnd"] or 0) == hwnd:
                state["last_qr_hwnd"] = 0
                state["qr_first_seen_ts"] = 0.0
                _show_vanished_qr_warning()
            return
        cur_hwnd, cur_rect = hit
        if cur_hwnd != hwnd:
            return
        attempts_map = state["qr_attempts"]
        assert isinstance(attempts_map, dict)
        attempts = int(attempts_map.get(cur_hwnd, 0))
        if attempts >= 2:
            return
        attempts_map[cur_hwnd] = attempts + 1
        state["last_qr_rect"] = cur_rect
        do_scan(auto_triggered=True, target_rect=cur_rect, qr_hwnd=cur_hwnd)

    def _watch_tick() -> None:
        if not _is_alive() or state["scanning"] or state["connecting"] or state["ok"]:
            return
        try:
            hit = qr_finder()
        except Exception:
            hit = None
        qr_rect = hit[1] if hit is not None else None
        state["last_qr_rect"] = qr_rect
        if callable(sync_overlap_cb):
            try:
                sync_overlap_cb(qr_rect)
            except Exception:
                pass
        if hit is None:
            prev_hwnd = int(state["last_qr_hwnd"] or 0)
            first_seen = float(state["qr_first_seen_ts"] or 0.0)
            state["last_qr_hwnd"] = 0
            state["qr_first_seen_ts"] = 0.0
            state["pending_auto_hwnd"] = 0
            attempts_map = state["qr_attempts"]
            assert isinstance(attempts_map, dict)
            attempts_map.clear()
            if prev_hwnd and first_seen > 0.0 and (time.monotonic() - first_seen) < 2.0:
                _show_vanished_qr_warning()
            return

        qr_hwnd, qr_rect = hit
        if int(state["last_qr_hwnd"] or 0) != qr_hwnd:
            state["last_qr_hwnd"] = qr_hwnd
            state["qr_first_seen_ts"] = time.monotonic()

        if dlg.isVisible():
            dlg_rect = get_widget_screen_rect(dlg)
            if dlg_rect is not None and rects_overlap(dlg_rect, qr_rect, margin=16):
                position_dialog_clear_of_qr(dlg, qr_rect=qr_rect)

        attempts_map = state["qr_attempts"]
        assert isinstance(attempts_map, dict)
        if int(attempts_map.get(qr_hwnd, 0)) == 0 and state["pending_auto_hwnd"] != qr_hwnd:
            state["pending_auto_hwnd"] = qr_hwnd
            _set_status(status_lbl, i18n.tr("已检测到 CSP「连接智能手机」窗口，准备自动扫描..."), "info")
            QTimer.singleShot(80, lambda h=qr_hwnd: _auto_scan_for_hwnd(h))

    def _mark_connected_externally() -> None:
        if not _is_alive() or state["ok"]:
            return
        state["ok"] = True
        cancel_scan()
        state["connecting"] = False
        state["notified_connected"] = True
        setattr(dlg, "result_ok", True)
        watch_timer.stop()
        _set_status(status_lbl, i18n.tr("✓ CSP 智能手机已连接"), "ok")
        QTimer.singleShot(800, lambda: dlg.accept() if _is_alive() else None)

    def _on_finished(_res: int) -> None:
        state["closed"] = True
        cancel_scan()
        state["connecting"] = False
        state["connect_gen"] = int(state["connect_gen"]) + 1
        watch_timer.stop()
        if not state["ok"] and hasattr(instance, "abort"):
            try:
                instance.abort()
            except Exception:
                pass
        if callable(sync_overlap_cb):
            try:
                sync_overlap_cb(None)
            except Exception:
                pass
        if callable(on_dismissed_cb):
            try:
                on_dismissed_cb(bool(state["ok"]))
            except Exception:
                pass

    setattr(dlg, "is_scanning", lambda: bool(state["scanning"]))
    setattr(dlg, "trigger_scan", lambda: do_scan(auto_triggered=False))
    setattr(dlg, "trigger_clipboard_import", do_clipboard_import)
    dlg.watch_tick = _watch_tick
    setattr(dlg, "mark_connected_externally", _mark_connected_externally)
    setattr(dlg, "_status_label", status_lbl)

    _ = scan_btn.clicked.connect(lambda _checked=False: do_scan(auto_triggered=False))
    _ = paste_btn.clicked.connect(lambda _checked=False: do_clipboard_import())
    _ = connect_btn.clicked.connect(lambda _checked=False: _complete_connect(auto_triggered=False))
    _ = cancel_btn.clicked.connect(dlg.reject)
    cleanup = _ScanCleanup(state)
    _ = dlg.destroyed.connect(cleanup.finish)
    _ = dlg.finished.connect(_on_finished)

    watch_timer.timeout.connect(dlg._watch_timeout)
    watch_timer.start()

    _watch_tick()
    position_dialog_clear_of_qr(dlg, qr_rect=state["last_qr_rect"])
    return dlg


def show_setup_dialog(
    parent: QWidget | None = None,
    *,
    reconnect_mode: bool = False,
) -> bool:
    """Show a modal setup dialog to acquire CSP companion connection info."""
    dlg = create_companion_dialog(parent, reconnect_mode=reconnect_mode)
    _ = dlg.exec()
    return bool(getattr(dlg, "result_ok", False))
