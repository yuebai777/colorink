"""User-facing diagnostics report.

One click turns "sync doesn't work" into a copyable report that carries the
app version, environment, per-backend sync state and the stderr.log tail, so
a maintainer can diagnose without a back-and-forth.

Design rules:

- Pure standard library; importable anywhere.
- Safe to call from the UI thread. It NEVER triggers a blocking connect:
  Photoshop reports via ``status_lite()`` (explicitly non-connecting), the
  memory-scan backends (CSP / SAI2 / UDM) report their cached version /
  process attributes instead of calling ``status()`` (which may connect and
  would race the sync thread). Only Photoshop overrides the cached UI
  connection verdict with its current heartbeat snapshot.
- Never raises: every section is guarded, a failure degrades to a note in
  the report instead of an exception.
"""

import os
import platform
import sys
import time

STDERR_LOG_NAME = "stderr.log"

# Per-backend attributes worth reporting. Reading these is cheap and never
# connects; ``status()`` on the memory backends is deliberately avoided.
_BACKEND_ATTRS = {
    "csp": ("process_name", "current_version", "unsupported_reason"),
    "sai": ("process_name", "version"),
    "udm": (
        "process_name",
        "current_version",
        "exe_version",
        "resolve_strategy",
        "last_error",
        "permission_issue",
    ),
}

_MODE_NAMES = {
    "auto": "自动识别 (跟随前台绘画软件)",
    "csp": "CLIP Studio Paint (内存)",
    "sai": "SAI2",
    "udm": "UDM Paint",
    "ps": "Photoshop",
    "photocraft": "PhotoCraft",
    "companion": "CSP 智能手机 (R)",
}


def _tail(path: str, max_lines: int = 40, max_bytes: int = 8192) -> list[str] | None:
    """Read the tail of a UTF-8 text file; never raises."""
    if not path or not os.path.exists(path):
        return None
    try:
        size = os.path.getsize(path)
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            f.seek(max(0, size - max_bytes))
            text = f.read()
        lines = [ln.rstrip() for ln in text.splitlines()]
        if len(lines) > max_lines:
            lines = lines[-max_lines:]
        return lines
    except Exception:
        return None


def _fmt_dict(d, *, keep_false=()) -> str:
    """Compact ``k=v`` rendering, keeping selected negative status flags."""
    if not isinstance(d, dict):
        return repr(d)
    parts = [f"{k}={v}" for k, v in d.items()
             if v not in (None, "", False, [], {}) or (v is False and k in keep_false)]
    return "; ".join(parts) if parts else "(空)"


def _safe(fn, label: str, lines: list[str]) -> None:
    """Run *fn* and append its result; degrade to a note on failure."""
    try:
        value = fn()
        lines.append(f"{label}: {value}")
    except Exception as exc:  # noqa: BLE001 — diagnostics must never raise
        lines.append(f"{label}: <获取失败: {exc}>")


def collect_diagnostics(sync_thread=None, cfg=None, mixin=None,
                        include_log: bool = True) -> str:
    """Build a plain-text diagnostics report.

    ``sync_thread`` 是 ``MemorySyncThread``（或 None），``mixin`` 是
    ``MainWindow``（提供缓存的同步状态），``cfg`` 是当前配置 dict。
    """
    lines: list[str] = []
    add = lines.append

    add("=" * 60)
    add("Colorink 诊断信息 / Diagnostics")
    add("=" * 60)
    add(f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")

    try:
        from core import updater
        add(f"版本: v{updater.APP_VERSION}")
    except Exception:
        add("版本: <未知>")
    add("")

    # ── 环境 ────────────────────────────────────────────────────────────
    add("[环境 Environment]")
    add(f"系统: {platform.platform()}")
    if getattr(sys, "frozen", False):
        try:
            from core import updater as _updater
            flavor = _updater.build_flavor(sys.executable)
            if flavor == "installer":
                scope = _updater.detect_install_scope(sys.executable)
                pkg_label = f"是 (installer/{scope})"
            else:
                pkg_label = f"是 ({flavor})"
        except Exception:
            pkg_label = "是 (frozen)"
    else:
        pkg_label = "否 (源码)"
    add(f"Python: {sys.version.split()[0]}  打包: {pkg_label}")
    if cfg:
        add(f"界面语言: {cfg.get('language', 'auto')}")
        add(f"同步目标: {_MODE_NAMES.get(cfg.get('syncSoftware', ''), cfg.get('syncSoftware', '<未设置>'))}")
    if mixin is not None:
        dpr = getattr(mixin, "devicePixelRatio", None)
        if callable(dpr):
            add(f"DPI 缩放: {dpr():g}")
    try:
        from core import config as _config
        add(f"用户数据目录: {_config.get_user_data_dir()}")
    except Exception:
        pass
    add("")

    # ── 外观（按绘画软件独立外观）───────────────────────────────────────
    add("[外观 Appearance]")
    try:
        from core import config as _config

        cfgd = cfg or {}
        enabled = bool(cfgd.get("perAppAppearanceEnabled", False))
        active_raw = getattr(mixin, "_active_theme_app", None)
        if active_raw is None and sync_thread is not None:
            active_raw = getattr(sync_thread, "software_mode", None)
        active_app = _config.normalize_app_appearance_id(active_raw)
        theme_source = "global"
        override = {}
        if enabled and active_app is not None:
            override = _config.get_app_appearance_override(cfgd, active_app)
            theme = override.get("ui-theme")
            if isinstance(theme, str) and theme in _config._VALID_UI_THEMES:
                theme_source = f"app:{active_app}"
        add(f"perAppAppearanceEnabled: {enabled}")
        add(f"active_theme_app: {active_app or '-'}")
        add(f"effective_theme_source: {theme_source}")
        raw_overrides = cfgd.get("appAppearanceOverrides")
        parts = []
        if isinstance(raw_overrides, dict):
            for app_id in sorted(raw_overrides):
                entry = raw_overrides.get(app_id)
                if isinstance(entry, dict) and entry:
                    fields = ", ".join(sorted(str(key) for key in entry))
                    parts.append(f"{app_id}={fields}")
        add(f"appAppearanceOverrides: {'; '.join(parts) if parts else '(空)'}")
    except Exception as exc:  # noqa: BLE001 — diagnostics must never raise
        add(f"外观信息: <获取失败: {exc}>")
    add("")

    # ── 检视滤镜 ─────────────────────────────────────────────────────────
    add("[检视滤镜 Filter]")
    try:
        cfgd = cfg or {}
        regions_cfg = cfgd.get("grayscaleFilterRegions")
        region_count = len(regions_cfg) if isinstance(regions_cfg, list) else 0
        add(
            f"backend={cfgd.get('grayscaleFilterBackend', 'dcomp')}"
            f" | presentMode={cfgd.get('grayscaleDcompPresentMode', 'gdi')}"
            f" | fsMode={cfgd.get('grayscaleFilterMode', 'oklch')}"
            f" | regionMode={cfgd.get('regionGrayscaleFilterMode', 'oklch')}"
            f" | screen={cfgd.get('grayscaleFilterScreen', 'all')}"
            f" | regions={region_count}"
        )
        for attr, label in (
            ("grayscale_overlay", "fullscreen"),
            ("region_grayscale_overlay", "region"),
        ):
            ctrl = getattr(mixin, attr, None) if mixin is not None else None
            if ctrl is None:
                continue
            status_fn = getattr(ctrl, "status_lite", None)
            if callable(status_fn):
                _safe(lambda fn=status_fn: _fmt_dict(fn()), label, lines)
            else:
                parts = [
                    f"class={type(ctrl).__name__}",
                    f"available={getattr(ctrl, 'is_available', '?')}",
                    f"active={getattr(ctrl, 'is_active', '?')}",
                    f"healthy={getattr(ctrl, 'is_healthy', '?')}",
                ]
                err_txt = getattr(ctrl, "last_error", "")
                if err_txt:
                    parts.append(f"lastError={err_txt}")
                add(f"{label}: {'; '.join(parts)}")
    except Exception as exc:  # noqa: BLE001 — diagnostics must never raise
        add(f"滤镜信息: <获取失败: {exc}>")
    add("")

    # ── 同步 ─────────────────────────────────────────────────────────────
    add("[同步 Sync]")
    if sync_thread is None:
        add("同步线程: <未启动>")
    else:
        mode = getattr(sync_thread, "software_mode", "?")
        add(f"当前软件: {_MODE_NAMES.get(mode, mode)}")
        add(f"CSP 版本: {getattr(sync_thread, 'csp_version', '?')}"
            f" | SAI2: {getattr(sync_thread, 'sai2_version', '?')}"
            f" | UDM: {getattr(sync_thread, 'udm_version', '?')}"
            f" | PS: {getattr(sync_thread, 'ps_version', '?')}")

        # SAI2 连接细节：严禁在 UI 线程调用会发起连接/扫内存的 sai2.status()，
        # 优先使用无阻塞 status_lite()，否则仅读取只读缓存属性。
        try:
            sai2 = getattr(sync_thread, "sai2_sync", None)
            if sai2 is not None:
                lite_fn = getattr(sai2, "status_lite", None)
                if callable(lite_fn):
                    s = lite_fn() or {}
                else:
                    def _fmt_addr(val):
                        if val is None or val == "":
                            return None
                        return f"0x{val:X}" if isinstance(val, int) else str(val)

                    s = {
                        "resolvedBy": getattr(sai2, "resolved_by", None),
                        "reason": getattr(sai2, "last_error", None) or getattr(sai2, "reason", None),
                        "colorAddr": _fmt_addr(getattr(sai2, "color_addr", None)),
                        "subAddr": _fmt_addr(getattr(sai2, "sub_addr", None)),
                        "capabilities": getattr(sai2, "capabilities", None),
                    }
                caps = s.get("capabilities") or []
                caps_text = ",".join(str(c) for c in caps) if caps else "-"
                add(f"SAI2 解析: {s.get('resolvedBy') or '-'}"
                    f" | 原因: {s.get('reason') or '-'}"
                    f" | 颜色槽: {s.get('colorAddr') or '-'}"
                    f" | 副色槽 subAddr: {s.get('subAddr') or '-'}"
                    f" | 能力 capabilities: {caps_text}")
        except Exception:
            pass

        # 连接摘要与 Photoshop 详情使用同一次心跳检查，避免显示相反的结果。
        status = getattr(mixin, "_sync_status", None)
        err = getattr(mixin, "_sync_error", None)
        ps = getattr(sync_thread, "ps_sync", None)
        ps_detail = None
        if ps is not None:
            try:
                snapshot = ps.status_lite()
                ps_detail = _fmt_dict(snapshot, keep_false=("connected", "bridgeAlive"))
                if mode == "ps":
                    status = ("ps", snapshot.get("connected", False))
                    err = ("ps", snapshot.get("lastError"), getattr(ps, "permission_issue", False))
            except Exception as exc:
                ps_detail = f"<获取失败: {exc}>"
                if mode == "ps":
                    status = None

        if status and len(status) == 2:
            connected = "已连接 ✓" if status[1] else "未连接 ✗"
            add(f"连接状态: {_MODE_NAMES.get(status[0], status[0])} {connected}")
        else:
            add("连接状态: (尚未上报)")

        if err and len(err) >= 3 and err[1]:
            add(f"错误: {err[1]}  权限问题: {'是' if err[2] else '否'}")

        # 各后端非阻塞快照。
        if ps_detail is not None:
            add(f"Photoshop: {ps_detail}")
        pc = getattr(sync_thread, "photocraft_sync", None)
        if pc is not None:
            _safe(lambda: _fmt_dict(pc.status_lite()), "PhotoCraft", lines)
        for key, attrs in _BACKEND_ATTRS.items():
            backend = getattr(sync_thread, f"{key}_sync", None)
            if backend is None:
                continue
            status_lite_fn = getattr(backend, "status_lite", None)
            if callable(status_lite_fn):
                _safe(lambda fn=status_lite_fn: _fmt_dict(fn()), key.upper(), lines)
                continue
            parts = []
            for attr in attrs:
                value = getattr(backend, attr, None)
                if value not in (None, ""):
                    parts.append(f"{attr}={value}")
            add(f"{key.upper()}: {('; '.join(parts)) if parts else '(静态信息不可用)'}")
        companion = getattr(sync_thread, "companion_sync", None)
        if companion is not None:
            _safe(lambda: "session=" + ("有" if companion._has_session() else "无"),
                  "Companion", lines)
    add("")

    # ── 崩溃标记 ─────────────────────────────────────────────────────────
    try:
        from core import crash_report
        if os.path.exists(crash_report.marker_path()):
            add("[上次崩溃] 存在崩溃标记（crash-marker.json）")
    except Exception:
        pass

    # ── 最近日志 ─────────────────────────────────────────────────────────
    if include_log:
        data_dir = None
        try:
            from core import config as _config
            data_dir = _config.get_user_data_dir()
        except Exception:
            pass
        log_path = os.path.join(data_dir, STDERR_LOG_NAME) if data_dir else None
        tail = _tail(log_path) if log_path else None
        if tail:
            add("")
            add(f"[最近日志 {STDERR_LOG_NAME} tail]")
            add(f"日志路径: {log_path}")
            add("")
            add("\n".join(tail))
        else:
            add("")
            add("[最近日志] （无 stderr.log 或不可读）")

        if data_dir:
            for extra_name, label in (
                ("faulthandler.log", "原生崩溃栈 faulthandler.log tail"),
                ("app.log", "运行日志 app.log tail"),
            ):
                extra_path = os.path.join(data_dir, extra_name)
                extra_tail = _tail(extra_path)
                if extra_tail:
                    add("")
                    add(f"[{label}]")
                    add(f"日志路径: {extra_path}")
                    add("")
                    add("\n".join(extra_tail))

    return "\n".join(lines)


def write_diagnostics_report(path: str, sync_thread=None, cfg=None,
                             mixin=None) -> bool:
    """Write the diagnostics report to *path*; True on success."""
    try:
        report = collect_diagnostics(sync_thread=sync_thread, cfg=cfg, mixin=mixin)
        with open(path, "w", encoding="utf-8") as f:
            f.write(report)
        return True
    except Exception:
        return False
