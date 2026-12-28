"""User-level CEP bridge — the single sync path for every Photoshop.

One hidden CEP background extension is deployed into the **user-level**
CEP extensions folder (``%APPDATA%\\Adobe\\CEP\\extensions\\ColorinkBridge``)
which every Photoshop edition — registered (genuine), green/portable or
cracked-with-COM — auto-loads on startup.  There is exactly one deployed
copy for the whole machine, so the old per-install copies (one per
Photoshop directory) and their fixed-extension-ID fights are gone; the
user-level folder needs no admin rights.

Multi-instance routing is done by **PID**: command lines carry the target
Photoshop's process id, each panel applies only commands addressed to its
own ``$.pid``, and every panel writes per-PID state/heartbeat/version
files.  Colorink reads the files of the instance it is syncing with.

The extension manifest mirrors Adobe's own ``com.adobe.Butler.backend``
structure (``Version 7.0``, ``AutoVisible false`` + ``StartOn
applicationActivate``, ``Type Custom``) — the only manifest pattern proven
to auto-load on portable builds.  The panel's JS runs in a persistent CEF
runtime with Node.js enabled.

File protocol (ASCII, one line, ``|``-separated), all inside the
extension folder:

- ``cmd.txt``               ``<token>|<pid>|<index>|<r>|<g>|<b>``  — write
                            target for the Photoshop with that pid
                            (``swap`` exchanges fg/bg, ``paint`` restores the brush,
                            ``clear`` selects brush Clear,
                            optionally appended to an RGB write)
- ``state_<pid>.txt``       ``<fg_r>|<fg_g>|<fg_b>|<bg_r>|<bg_g>|<bg_b>|<clear>``
- ``heartbeat_<pid>.txt``   millisecond epoch, refreshed every 4 s
- ``panel_version_<pid>.txt`` panel protocol version, refreshed every 4 s
- ``applied_<pid>.txt``     last-applied token (fallback-path dedup)
- ``nodefs.txt``            diagnostics: '1' = Node fs path active

Deploying only takes effect after Photoshop restarts; ``is_alive(pid)``
reports whether the panel loaded in that Photoshop is polling.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Final
from xml.etree import ElementTree

INDEX_FILENAME: Final = "index.html"
MANIFEST_FILENAME: Final = "manifest.xml"
CMD_FILENAME: Final = "cmd.txt"
STATE_FILENAME: Final = "state.txt"
HEARTBEAT_FILENAME: Final = "heartbeat.txt"
PANEL_VERSION_FILENAME: Final = "panel_version.txt"
CLIENT_ALIVE_FILENAME: Final = "client_alive.txt"
DRAWING_FILENAME: Final = "drawing.txt"
# Bump when the panel's behaviour changes in a way Colorink needs to
# detect. The panel rewrites panel_version_<pid>.txt every 4 s; a running
# panel with an older protocol keeps writing the old value (or nothing),
# so Colorink can tell "deployed file is new" from "running panel is
# new" — only the latter clears the "restart Photoshop" hint.
# NOTE: keep the two hardcoded '…' literals inside _INDEX_TEMPLATE in sync
# (the Node-fs panel_version write and the fallback pv.write(...)).
PANEL_VERSION: Final = 20

# Focus-restore trigger file (<base>_<pid>.txt). Colorink drops it next to
# cmd.txt when it wants Photoshop to pull input focus back itself via the
# CEP ``com.adobe.PhotoshopLoseFocus`` event — immune to the Windows
# foreground lock that defeats SetForegroundWindow.
FOCUS_BASENAME: Final = "focus"

EXTENSION_ID: Final = "com.colorink.bridge"
EXTENSION_DIR_NAME: Final = "ColorinkBridge"

# Legacy per-install deploy location (v1..v5) — cleaned up on connect.
_CEP_RELATIVE_DIR: Final = os.path.join(
    "Required", "CEP", "extensions", EXTENSION_DIR_NAME)


def user_cep_dir() -> str:
    """User-level CEP extensions folder shared by every Adobe host."""
    appdata = os.environ.get("APPDATA") or os.path.join(
        os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "Adobe", "CEP", "extensions",
                        EXTENSION_DIR_NAME)


def _pid_filename(base: str, pid: int) -> str:
    return f"{base.removesuffix('.txt')}_{int(pid)}.txt"


def ensure_cep_debug_mode(min_version: int = 6, max_version: int = 20) -> bool:
    """Enable Adobe CEP PlayerDebugMode for Photoshop extension loading.

    Unsigned CEP extensions (like ColorinkBridge) require PlayerDebugMode="1"
    in HKEY_CURRENT_USER\\Software\\Adobe\\CSXS.<version>. Without this flag,
    Photoshop displays '无法加载“com.colorink.bridge”扩展，因为它未经正确签署'
    (extension could not be loaded because it was not properly signed).

    Writing to HKCU requires no administrator elevation.
    """
    try:
        import winreg
    except ImportError:
        return False

    success = True
    for ver in range(min_version, max_version + 1):
        key_path = f"Software\\Adobe\\CSXS.{ver}"
        try:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as k:
                    val, _ = winreg.QueryValueEx(k, "PlayerDebugMode")
                    if str(val) == "1":
                        continue
            except FileNotFoundError:
                pass

            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE
            ) as k:
                winreg.SetValueEx(k, "PlayerDebugMode", 0, winreg.REG_SZ, "1")
        except OSError:
            success = False
    return success


def request_focus_restore(pid: int) -> bool:
    """Drop a focus-restore trigger file for the Photoshop with *pid*.

    The panel polls ``focus_<pid>.txt`` next to ``cmd.txt`` and, on seeing
    it, dispatches ``com.adobe.PhotoshopLoseFocus`` so Photoshop pulls input
    focus back **itself** — a path that is immune to the Windows foreground
    lock which makes ``SetForegroundWindow`` fail.  This complements (never
    replaces) the direct foreground restore: when the bridge is not deployed
    or the panel is too old, the direct path still applies.  Uses a temp file
    + atomic replace so the panel never reads a half-written trigger.

    Returns False when the user-level bridge is not deployed (or the write
    failed) — callers should treat that as "CEP path unavailable", not an
    error.
    """
    try:
        d = user_cep_dir()
        if not os.path.isdir(d):
            return False
        path = os.path.join(d, _pid_filename(FOCUS_BASENAME, pid))
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="ascii", newline="\n") as f:
            f.write(str(int(time.time() * 1000)))
        os.replace(tmp, path)
        return True
    except OSError:
        return False


# Manifest mirroring com.adobe.Butler.backend (the one structure proven
# to auto-load at startup on green builds) — only IDs changed.
_MANIFEST_TEMPLATE: Final = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<ExtensionManifest xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" ExtensionBundleId="{ext_id}" ExtensionBundleName="ColorinkBridge" ExtensionBundleVersion="1.0.0" Version="7.0">
  <ExtensionList>
    <Extension Id="{ext_id}" Version="1.0.0"/>
  </ExtensionList>
  <ExecutionEnvironment>
    <HostList>
      <Host Name="ILST" Version="[21.0,99.9]"/>
      <Host Name="IDSN" Version="[11.4,99.9]"/>
      <Host Name="PHXS" Version="[16.0,99.9]"/>
    </HostList>
    <LocaleList>
      <Locale Code="All"/>
    </LocaleList>
    <RequiredRuntimeList>
      <RequiredRuntime Name="CSXS" Version="6.0"/>
    </RequiredRuntimeList>
  </ExecutionEnvironment>
  <DispatchInfoList>
    <Extension Id="{ext_id}">
      <DispatchInfo>
        <Resources>
          <MainPath>./index.html</MainPath>
          <CEFCommandLine>
            <Parameter>--enable-nodejs</Parameter>
            <Parameter>--disable-background-timer-throttling</Parameter>
          </CEFCommandLine>
        </Resources>
        <Lifecycle>
          <AutoVisible>false</AutoVisible>
          <StartOn>
            <Event>applicationActivate</Event>
          </StartOn>
        </Lifecycle>
        <UI>
          <Type>Custom</Type>
          <Geometry>
            <Size>
              <Height>1</Height>
              <Width>1</Width>
            </Size>
          </Geometry>
        </UI>
      </DispatchInfo>
    </Extension>
  </DispatchInfoList>
</ExtensionManifest>
"""

# Issue #5：色轮首笔失压在 CEP 未运行时也能复现。WinTab 上下文顺序由
# photoshop_wintab.py 处理；这里减少落笔期间进入 PS 主线程的脚本请求。
# 只延后重复的状态回读。选色命令要赶在下一笔前生效，焦点请求和心跳也要保留。
#
# FAST_MS 每 25 ms 检查命令，STATE_EVERY 每 4 轮尝试回读，BEAT_EVERY
# 每 160 轮更新心跳。不要把每轮检查改成无条件 evalScript：PS 忙时会积压。
# 无 Node 时优先用 CEP 文件接口检查；fallbackPending 等待回调，超时可重试，
# fallbackBeatDue 记住等待期间欠下的心跳。改动要同时跑 tests/test_photoshop_script_bridge.py
# 里的 test_fallback_shields_strokes_without_losing_commands_or_heartbeat。
_INDEX_TEMPLATE: Final = r"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>body { margin: 0; }</style>
</head>
<body>
<script>
var dir = "";
try {
    if (window.__adobe_cep__) {
        dir = window.__adobe_cep__.getSystemPath("extension");
        // This CEP build returns a file:/// URL, not a plain path.
        if (String(dir).indexOf("file:///") === 0) {
            dir = String(dir).slice(8);
        }
        try { dir = decodeURIComponent(dir); } catch (e) {}
    }
} catch (e) {}
// Prefer Node fs for the command-mailbox check so the panel never
// enters Photoshop's ExtendScript engine just to look for work.
// Some CEP builds lack a working Node fs — probe it and fall back.
var useNodeFs = false;
try {
    var fs = require('fs');
    useNodeFs = (typeof fs !== 'undefined' && typeof fs.statSync === 'function' && typeof fs.readFileSync === 'function');
} catch (e) { useNodeFs = false; }
function evalScript(script, cb) {
    if (window.__adobe_cep__) {
        window.__adobe_cep__.evalScript(script, function (result) {
            if (cb) cb(result);
        });
    } else if (cb) { cb(null); }
}
// Ask Photoshop to pull input focus back to itself. The CEP
// com.adobe.PhotoshopLoseFocus event makes PS reclaim focus on its own,
// which is NOT subject to the Windows foreground lock that defeats an
// external SetForegroundWindow. Colorink drops focus_<pid>.txt to trigger
// this when handing a pick back to the canvas.
function loseFocus() {
    try {
        if (!window.__adobe_cep__) { return; }
        var appId = "";
        var extId = "";
        try {
            var env = window.__adobe_cep__.getHostEnvironment();
            if (env && env.appId) { appId = String(env.appId); }
        } catch (e1) {}
        try {
            if (window.__adobe_cep__.getExtensionId) { extId = String(window.__adobe_cep__.getExtensionId()); }
        } catch (e2) {}
        window.__adobe_cep__.dispatchEvent({
            type: "com.adobe.PhotoshopLoseFocus",
            scope: "APPLICATION",
            appId: appId,
            extensionId: extId,
            data: ""
        });
    } catch (e) {}
}
// Resolve this Photoshop's PID for multi-instance routing. Not every
// ExtendScript engine exposes $.pid (green builds return undefined), so
// try the CEP host environment first (appPid), then $.pid via
// evalScript. When neither works the panel falls back to shared
// (non-suffixed) bridge files — sync still works, but every running
// instance shares one state (no per-instance routing).
var myPid = "";
var panelDir0 = String(dir).replace(/\\/g, "/");
try {
    var env = window.__adobe_cep__.getHostEnvironment();
    if (env && env.appPid !== undefined && env.appPid !== null) {
        myPid = String(env.appPid).trim();
    }
} catch (e) {}
evalScript("(function(){try{var pv=$.pid;return(pv!==undefined&&pv!==null)?String(pv):'';}catch(e){return '';}})()", function (result) {
    if (myPid === "" && result && typeof result === 'string') {
        var v = String(result).trim();
        if (v !== "" && v !== "undefined" && v.indexOf("EvalScript error") === -1) { myPid = v; }
    }
    // Diagnostics: record which pid the panel resolved to ('' = shared
    // mode) so Colorink / support can see the routing mode.
    try {
        if (useNodeFs) {
            fs.writeFileSync(panelDir0 + '/mypid.txt', myPid === "" ? "(shared)" : myPid);
        }
    } catch (e) {}
});
function pidSuffix() { return myPid !== "" ? "_" + myPid : ""; }
// On load, DELETE a command that predates this panel (a leftover from
// before Photoshop restarted) so it is not re-applied. A command written
// AFTER this panel started (mtime >= panelStart) must survive — with
// multiple instances sharing cmd.txt this is what stops a freshly
// started Photoshop from eating a live command.
var panelStart = Date.now();
var claimed = false;
function claimStaleCmd() {
    try {
        var d0 = String(dir).replace(/\\/g, "/");
        if (useNodeFs) {
            var st = fs.existsSync(d0 + '/cmd.txt') ? fs.statSync(d0 + '/cmd.txt') : null;
            var m = st ? (st.mtimeMs || st.mtime.getTime()) : 0;
            if (m > 0 && m < panelStart) {
                try { fs.unlinkSync(d0 + '/cmd.txt'); } catch (e) {}
            }
            claimed = true;
        } else {
            var s = "(function(){try{var f=new File(" + JSON.stringify(d0 + "/cmd.txt") + ");" +
                "if(f.exists){var t=f.modified?f.modified.getTime():0;if(t>0&&t<" + panelStart + "){f.remove();}}return true;}catch(e){return false;}})()";
            evalScript(s, function (result) { claimed = true; });
        }
    } catch (e) { claimed = true; }
}
claimStaleCmd();
// Diagnostics: record whether Node fs is usable in this CEP runtime so
// Colorink can tell which polling path is active.
(function () {
    var d0 = String(dir).replace(/\\/g, "/");
    try {
        if (useNodeFs) {
            fs.writeFileSync(d0 + '/nodefs.txt', '1');
        } else {
            evalScript("(function(){try{var f=new File(" + JSON.stringify(d0 + "/nodefs.txt") + ");f.open('w');f.write('0');f.close();}catch(e){}})()", function () {});
        }
    } catch (e) {}
})();
var tick = 0;
var FAST_MS = 25;     // command mailbox check interval (25ms for zero-latency pick apply)
var STATE_EVERY = 4;   // state read-back every 4 ticks (100 ms) for instant color pick sync
var BEAT_EVERY = 160;  // heartbeat + panel_version every 160 ticks (4 s)
var cmdMtime = 0;
var lastToken = "";
var lastStateStr = "";
var fallbackDrawing = false;
var fallbackPending = 0;
var fallbackBeatDue = false;

// CEP's built-in file API can inspect the mailbox without entering PS even
// when Node is disabled. Only ExtendScript consumes commands and focus files.
function fallbackNeedsScript(d, suff, doState) {
    try {
        var io = window.cep && window.cep.fs;
        if (!io || !io.readFile) return !fallbackDrawing || doState;
        function read(name) {
            var result = io.readFile(d + "/" + name + ".txt");
            if (result.err === 3) return null; // CEP ERR_NOT_FOUND
            if (result.err !== 0) throw new Error("CEP file read failed");
            return String(result.data);
        }
        if (read("focus" + suff) !== null) return true;
        var parts = (read("cmd") || "").split("|");
        if (parts.length >= 3 && (!myPid || parts[1] === myPid)
                && parts[0] !== read("applied" + suff)) return true;
        if (!doState) return false;
        if (String(read("drawing")).trim() !== "1") return true;
        var stamp = Number(io.stat(d + "/drawing.txt").data.mtime);
        if (stamp < 1e12) stamp *= 1000; // some CEP versions return epoch seconds
        return !isFinite(stamp) || Date.now() - stamp >= 1500;
    } catch (e) {
        // Without either file API the only way to discover a new command
        // during a stroke is a script probe. Bound its delay to 100 ms.
        return !fallbackDrawing || doState;
    }
}

// Shared ExtendScript for both CEP paths. No argument means read only.
// The saved blend mode belongs to this Photoshop session, not a colour slot.
function brushClear(want) {
    try {
        if (!app.documents.length) return 0;
        var s = stringIDToTypeID, c = charIDToTypeID;
        var brush = s("paintbrushTool"), mode = s("mode"), clear = s("clearEnum");
        function current() {
            var r = new ActionReference();
            r.putProperty(c("Prpr"), s("tool"));
            r.putEnumerated(c("capp"), c("Ordn"), c("Trgt"));
            var d = executeActionGet(r);
            if (d.getEnumerationType(s("tool")) !== brush) return null;
            return d.getObjectValue(s("currentToolOptions")).getEnumerationValue(mode);
        }
        var before = current();
        if (before === null) return 0;
        if (before !== clear) $.global.colorinkBrushMode = before;
        if (want === undefined || want === (before === clear)) return before === clear ? 1 : 0;
        var ref = new ActionReference(), cmd = new ActionDescriptor(), opts = new ActionDescriptor();
        ref.putClass(brush);
        cmd.putReference(c("null"), ref);
        opts.putEnumerated(mode, s("blendMode"), want ? clear : ($.global.colorinkBrushMode || s("normal")));
        cmd.putObject(c("T   "), c("null"), opts);
        executeAction(c("setd"), cmd, DialogModes.NO);
        return current() === clear ? 1 : 0;
    } catch (err) { return 0; }
}
var brushExpr = "(" + brushClear.toString() + ")";

function applyScript(d, parts) {
    // parts: <token>|<pid>|<index>|<r>|<g>|<b>  or  <token>|<pid>|swap  or  <token>|<pid>|both|<fg_r>|<fg_g>|<fg_b>|<bg_r>|<bg_g>|<bg_b>
    // Safe in-process write path: Prefer ActionManager setd with Srce="photoshopPicker".
    // Photoshop treats this as an internal color-picker pick, preserving the tablet/WinTab
    // input context and brush dynamics without dropping first-stroke pressure.
    // Fallback: mutate existing SolidColor objects in place if ActionManager fails.
    var suff = pidSuffix();
    var s = "(function(){try{var d=" + JSON.stringify(d) + ";";
    s += "function _setAM(isBg,r,g,b){try{" +
        "var d0=new ActionDescriptor();var r0=new ActionReference();" +
        "r0.putProperty(charIDToTypeID('Clr '),isBg?charIDToTypeID('BckC'):charIDToTypeID('FrgC'));" +
        "d0.putReference(charIDToTypeID('null'),r0);" +
        "var cd=new ActionDescriptor();" +
        "cd.putDouble(charIDToTypeID('Rd  '),r);" +
        "cd.putDouble(charIDToTypeID('Grn '),g);" +
        "cd.putDouble(charIDToTypeID('Bl  '),b);" +
        "d0.putObject(charIDToTypeID('T   '),charIDToTypeID('RGBC'),cd);" +
        "d0.putString(charIDToTypeID('Srce'),'photoshopPicker');" +
        "executeAction(charIDToTypeID('setd'),d0,DialogModes.NO);" +
        "}catch(eAM){" +
        "var c=isBg?app.backgroundColor:app.foregroundColor;" +
        "c.rgb.red=r;c.rgb.green=g;c.rgb.blue=b;}};" +
        "function _swapAM(){try{executeAction(charIDToTypeID('Exch'),undefined,DialogModes.NO);}catch(eEx){" +
        "var fg=app.foregroundColor;var bg=app.backgroundColor;" +
        "var fr=fg.rgb.red;var fg2=fg.rgb.green;var fb=fg.rgb.blue;" +
        "var br=bg.rgb.red;var bg3=bg.rgb.green;var bb=bg.rgb.blue;" +
        "fg.rgb.red=br;fg.rgb.green=bg3;fg.rgb.blue=bb;" +
        "bg.rgb.red=fr;bg.rgb.green=fg2;bg.rgb.blue=fb;}};" +
        "/* both fg.rgb.red= bg.rgb.red= */";
    if (parts[2] === 'clear' || parts[2] === 'paint') {
        // Mode only. Preserve both physical RGB values.
    } else if (parts[2] === 'swap') {
        s += "_swapAM();";
    } else if (parts[2] === 'swap_and_set' && parts.length >= 6) {
        s += "_swapAM();_setAM(false," + parseInt(parts[3], 10) + "," + parseInt(parts[4], 10) + "," + parseInt(parts[5], 10) + ");";
    } else if (parts[2] === 'both' && parts.length >= 9) {
        s += "_setAM(false," + parseInt(parts[3], 10) + "," + parseInt(parts[4], 10) + "," + parseInt(parts[5], 10) + ");" +
            "_setAM(true," + parseInt(parts[6], 10) + "," + parseInt(parts[7], 10) + "," + parseInt(parts[8], 10) + ");";
    } else {
        var isBg = (parseInt(parts[2], 10) === 1);
        s += "_setAM(" + (isBg ? "true" : "false") + "," + parseInt(parts[3], 10) + "," + parseInt(parts[4], 10) + "," + parseInt(parts[5], 10) + ");";
    }
    // Apply writes the state back immediately and returns it so the JS side
    // updates lastStateStr in lockstep (otherwise an external X-swap back to
    // the pre-write color would match the stale lastStateStr and be dropped).
    s += "var fg=app.foregroundColor;var bg=app.backgroundColor;" +
        "var out=Math.round(fg.rgb.red)+'|'+Math.round(fg.rgb.green)+'|'+Math.round(fg.rgb.blue)+'|'+Math.round(bg.rgb.red)+'|'+Math.round(bg.rgb.green)+'|'+Math.round(bg.rgb.blue);" +
        "out+='|'+ " + brushExpr + "(" + (parts[parts.length-1] === 'clear') + ");" +
        "var st=new File(d+'/state" + suff + ".txt');st.open('w');" +
        "st.write(out);" +
        "st.close();return out;}catch(e){return '';}})()";
    return s;
}
function poll() {
    try {
        // Startup grace period: do not touch ExtendScript during the first 2.5s
        // after launch so Photoshop and other plugins finish initializing cleanly.
        if (Date.now() - panelStart < 2500) { return; }
        tick++;
        var d = String(dir).replace(/\\/g, "/");
        var doState = (tick % STATE_EVERY === 0);
        var doBeat  = (tick % BEAT_EVERY === 0);
        var suff = pidSuffix();
        if (useNodeFs) {
            if (doBeat) {
                try {
                    fs.writeFileSync(d + '/panel_version' + suff + '.txt', '20');
                    fs.writeFileSync(d + '/heartbeat' + suff + '.txt', String(Date.now()));
                } catch (eBeat) {}
            }
            // Focus-restore trigger: Colorink drops focus_<pid>.txt so the
            // panel makes Photoshop reclaim focus itself (the CEP LoseFocus
            // event is immune to the Windows foreground lock). Highest
            // priority — handle before any colour command so a pick hand-back
            // is never queued behind a pending apply.
            try {
                var focusPath = d + '/focus' + suff + '.txt';
                if (fs.existsSync(focusPath)) {
                    try { fs.unlinkSync(focusPath); } catch (eFu) {}
                    loseFocus();
                }
            } catch (eFocus) {}
            try {
                var cmdPath = d + '/cmd.txt';
                if (fs.existsSync(cmdPath)) {
                    var st = fs.statSync(cmdPath);
                    var m = 0;
                    try {
                        m = st ? (st.mtimeMs !== undefined ? st.mtimeMs : st.mtime.getTime()) : 0;
                    } catch (e2) { m = 0; }
                    cmdMtime = m;
                    var raw = fs.readFileSync(cmdPath, 'utf8');
                    var parts = String(raw).split('|');
                    var forUs = (myPid === "" || parts[1] === myPid);
                    if (forUs && parts.length >= 3 && parts[0] !== lastToken) {
                        lastToken = parts[0];
                        evalScript(applyScript(d, parts), function (result) {
                            // Keep lastStateStr synchronized with what applyScript
                            // just wrote to state_<pid>.txt so a subsequent X-swap
                            // back to the previous color is never silently skipped.
                            try {
                                if (result && typeof result === 'string' && result.indexOf("EvalScript error") !== -1) {
                                    fs.writeFileSync(d + '/apply_error.txt', "error=" + result + " cmd=" + raw);
                                } else {
                                    if (result && typeof result === 'string' && result.indexOf('|') !== -1) {
                                        lastStateStr = result;
                                    }
                                    if (useNodeFs && fs.existsSync(d + '/apply_error.txt')) {
                                        try { fs.unlinkSync(d + '/apply_error.txt'); } catch (e) {}
                                    }
                                }
                            } catch (e3) {}
                        });
                        return;  // apply already wrote state back
                    }
                } else {
                    cmdMtime = 0;
                }
            } catch (e) {
                // Diagnostics: never silently swallow a broken poll path.
                try {
                    fs.writeFileSync(d + '/error.txt', String(e && e.message ? e.message : e));
                } catch (e4) {}
            }

            if (doState) {
                // Check if Colorink is active: if client_alive.txt is absent or stale (>4s),
                // Colorink is closed/paused — skip ExtendScript entirely (zero idle load).
                var isClientAlive = false;
                try {
                    var caPath = d + '/client_alive.txt';
                    if (fs.existsSync(caPath)) {
                        var stCa = fs.statSync(caPath);
                        var caMtime = stCa ? (stCa.mtimeMs !== undefined ? stCa.mtimeMs : stCa.mtime.getTime()) : 0;
                        if (Date.now() - caMtime < 4000) {
                            isClientAlive = true;
                        }
                    }
                } catch (eCa) {}

                // Check if the user is painting in Photoshop: drawing.txt containing '1'
                // indicates active stylus/mouse drag on canvas without Alt.
                var isDrawing = false;
                try {
                    var drPath = d + '/drawing.txt';
                    if (fs.existsSync(drPath)) {
                        var drVal = String(fs.readFileSync(drPath, 'utf8')).trim();
                        if (drVal === '1') {
                            var stDr = fs.statSync(drPath);
                            var drMtime = stDr ? (stDr.mtimeMs !== undefined ? stDr.mtimeMs : stDr.mtime.getTime()) : 0;
                            if (Date.now() - drMtime < 1500) {
                                isDrawing = true;
                            }
                        }
                    }
                } catch (eDr) {}

                if (isClientAlive && !isDrawing) {
                    evalScript("(function(){try{var fg=app.foregroundColor.rgb,bg=app.backgroundColor.rgb;return Math.round(fg.red)+'|'+Math.round(fg.green)+'|'+Math.round(fg.blue)+'|'+Math.round(bg.red)+'|'+Math.round(bg.green)+'|'+Math.round(bg.blue)+'|'+ " + brushExpr + "();}catch(e){return '';}})()", function (result) {
                        if (result && typeof result === 'string' && result.indexOf('|') !== -1) {
                            if (result !== lastStateStr) {
                                lastStateStr = result;
                                try {
                                    fs.writeFileSync(d + '/state' + suff + '.txt', result);
                                } catch (eFs) {}
                            }
                        }
                    });
                }
            }
            return;
        } else {
            // A busy Photoshop can defer callbacks for the duration of a
            // stroke. Keep one probe outstanding, retrying after a lost callback.
            fallbackBeatDue = fallbackBeatDue || doBeat;
            if (fallbackPending && Date.now() - fallbackPending < 4000) return;
            if (!fallbackBeatDue && !fallbackNeedsScript(d, suff, doState)) return;
            var script =
                "(function(){var __ckDidFocus=false;try{" +
                "var d=" + JSON.stringify(d) + ";var my=" + JSON.stringify(myPid) + ";" +
                // Focus-restore trigger — see the Node-fs branch. Record it
                // first so it is still reported when the early returns fire.
                "var ckff=new File(d+'/focus" + suff + ".txt');" +
                "if(ckff.exists){ckff.remove();__ckDidFocus=true;}" +
                "var ca=new File(d+'/client_alive.txt');" +
                "if(!ca.exists){return __ckDidFocus?'FOCUS':'';}" +
                "var caT=ca.modified?ca.modified.getTime():0;" +
                "if(new Date().getTime()-caT>4000){return __ckDidFocus?'FOCUS':'';}" +
                "var ap=new File(d+'/applied" + suff + ".txt');var last='';" +
                "if(ap.exists){ap.open('r');last=ap.read();ap.close();}" +
                "var line='';var cf=new File(d+'/cmd.txt');" +
                "if(cf.exists){cf.open('r');line=cf.read();cf.close();}" +
                "var parts=String(line).split('|');" +
                "var applied=false;" +
                "if(parts.length>=3&&(my==''||parts[1]==my)&&parts[0]!=last){" +
                "function _setAMFb(isBg,r,g,b){try{" +
                "var d0=new ActionDescriptor();var r0=new ActionReference();" +
                "r0.putProperty(charIDToTypeID('Clr '),isBg?charIDToTypeID('BckC'):charIDToTypeID('FrgC'));" +
                "d0.putReference(charIDToTypeID('null'),r0);" +
                "var cd=new ActionDescriptor();" +
                "cd.putDouble(charIDToTypeID('Rd  '),r);cd.putDouble(charIDToTypeID('Grn '),g);cd.putDouble(charIDToTypeID('Bl  '),b);" +
                "d0.putObject(charIDToTypeID('T   '),charIDToTypeID('RGBC'),cd);" +
                "d0.putString(charIDToTypeID('Srce'),'photoshopPicker');" +
                "executeAction(charIDToTypeID('setd'),d0,DialogModes.NO);" +
                "}catch(eAM){var c=isBg?app.backgroundColor:app.foregroundColor;c.rgb.red=r;c.rgb.green=g;c.rgb.blue=b;}}" +
                "function _swapAMFb(){try{executeAction(charIDToTypeID('Exch'),undefined,DialogModes.NO);}catch(eEx){" +
                "var fg=app.foregroundColor;var bg=app.backgroundColor;" +
                "var fr=fg.rgb.red;var fg2=fg.rgb.green;var fb=fg.rgb.blue;" +
                "var br=bg.rgb.red;var bg3=bg.rgb.green;var bb=bg.rgb.blue;" +
                "fg.rgb.red=br;fg.rgb.green=bg3;fg.rgb.blue=bb;" +
                "bg.rgb.red=fr;bg.rgb.green=fg2;bg.rgb.blue=fb;}}" +
                "if(parts[2]=='clear'||parts[2]=='paint'){applied=true;}else if(parts[2]=='swap'){" +
                "_swapAMFb();applied=true;" +
                "}else if(parts[2]=='swap_and_set'&&parts.length>=6){" +
                "_swapAMFb();_setAMFb(false,parseInt(parts[3],10),parseInt(parts[4],10),parseInt(parts[5],10));applied=true;" +
                "}else if(parts[2]=='both'&&parts.length>=9){" +
                "_setAMFb(false,parseInt(parts[3],10),parseInt(parts[4],10),parseInt(parts[5],10));" +
                "_setAMFb(true,parseInt(parts[6],10),parseInt(parts[7],10),parseInt(parts[8],10));" +
                "applied=true;" +
                "}else if(parts.length>=6){" +
                "_setAMFb(parseInt(parts[2],10)==1,parseInt(parts[3],10),parseInt(parts[4],10),parseInt(parts[5],10));" +
                "applied=true;" +
                "}" +
                "var a=new File(d+'/applied" + suff + ".txt');a.open('w');" +
                "a.write(parts[0]);a.close();" +
                "}" +
                // Check again inside PS for script-only hosts and heartbeat
                // ticks. A new command still writes its own state immediately.
                "var drawing=false;try{var dr=new File(d+'/drawing.txt');" +
                "if(dr.exists && dr.modified && new Date().getTime()-dr.modified.getTime()<1500){" +
                "dr.open('r');drawing=parseInt(dr.read(),10)==1;dr.close();}}catch(eDr){}" +
                (doState ? "if(applied||!drawing){" : "if(applied){") +
                "var fg=app.foregroundColor;var bg=app.backgroundColor;" +
                "var s=new File(d+'/state" + suff + ".txt');s.open('w');" +
                "var clearState=" + brushExpr + "(applied ? parts[parts.length-1]=='clear' : undefined);" +
                "s.write(Math.round(fg.rgb.red)+'|'+Math.round(fg.rgb.green)+'|'+Math.round(fg.rgb.blue)+'|'+Math.round(bg.rgb.red)+'|'+Math.round(bg.rgb.green)+'|'+Math.round(bg.rgb.blue)+'|'+clearState);" +
                "s.close();" +
                "}" +
                (fallbackBeatDue ?
                "var pv=new File(d+'/panel_version" + suff + ".txt');pv.open('w');" +
                "pv.write('20');pv.close();" +
                "var h=new File(d+'/heartbeat" + suff + ".txt');h.open('w');" +
                "h.write(String(new Date().getTime()));h.close();" : "") +
                "}catch(e){}return __ckDidFocus?'FOCUS':(drawing?'DRAWING':'');})()";
            var sent = Date.now();
            fallbackPending = sent;
            fallbackBeatDue = false;
            evalScript(script, function (res) {
                if (fallbackPending !== sent) return;
                fallbackPending = 0;
                fallbackDrawing = res === "DRAWING";
                if (res === "FOCUS") { loseFocus(); }
            });
            return;
        }
    } catch (e) {}
}
setInterval(function () {
    if (!claimed) { return; }  // wait for the stale-command claim
    poll();
}, FAST_MS);
</script>
</body>
</html>
"""


class PhotoshopScriptBridge:
    """User-level CEP bridge shared by every Photoshop install/version.

    Exactly one deployed copy exists (user-level CEP folder), and all
    instances route through it by PID. Colorink talks to the instance it
    selected by addressing commands to that instance's process id and
    reading that instance's per-PID state/heartbeat files.
    """

    def __init__(self) -> None:
        self.dir: str = user_cep_dir()
        self._panel_version_cache: dict[int, tuple[float, int | None]] = {}
        # Monotonic deadline until which the client reports "assumed drawing"
        # (see note_color_applied). 0.0 = inactive.
        self._assume_drawing_until: float = 0.0

    # -- deployment ---------------------------------------------------------

    def is_deployed(self) -> bool:
        return os.path.isfile(self._manifest_path())

    def _manifest_path(self) -> str:
        # CEP requires the manifest inside a CSXS subfolder of the
        # extension root.
        return os.path.join(self.dir, "CSXS", MANIFEST_FILENAME)

    def _installed_panel_version(self) -> int | None:
        """Read the bundled version even when no Photoshop process is running."""
        try:
            manifest = ElementTree.parse(self._manifest_path()).getroot()
            if manifest.get("ExtensionBundleId") != EXTENSION_ID:
                return None
            html = Path(self.dir, INDEX_FILENAME).read_text(encoding="utf-8")
        except (OSError, ValueError, LookupError, ElementTree.ParseError):
            return None
        # Older releases only record their protocol in the heartbeat writer.
        match = re.search(r"""pv\.write\(['"]([0-9]{1,6})['"]\)""", html)
        return int(match[1]) if match else None

    def upgrade_if_installed(self) -> None:
        """Best-effort preflight. Never opt a new user into Photoshop sync."""
        version = self._installed_panel_version()
        if version is not None and version < PANEL_VERSION:
            try:
                self._write_panel_files()
            except OSError:
                pass  # The normal connection path retries and reports failures.

    @staticmethod
    def _replace_if_changed(path: Path, text: str) -> None:
        """Photoshop may be starting concurrently. Never expose a partial panel."""
        data = text.encode("utf-8")
        if path.is_file() and path.read_bytes() == data:
            return
        tmp = tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False)
        try:
            with tmp:
                tmp.write(data)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def _write_panel_files(self) -> None:
        self._replace_if_changed(Path(self.dir, INDEX_FILENAME), _INDEX_TEMPLATE)
        self._replace_if_changed(Path(self._manifest_path()),
                                 _MANIFEST_TEMPLATE.format(ext_id=EXTENSION_ID))

    def deploy(self) -> bool:
        """Install or refresh the shared extension without downgrading it."""
        installed = self._installed_panel_version()
        if installed is not None and installed > PANEL_VERSION:
            return True
        try:
            try:
                ensure_cep_debug_mode()
            except Exception:
                pass
            os.makedirs(self.dir, exist_ok=True)
            os.makedirs(os.path.join(self.dir, "CSXS"), exist_ok=True)
            self._write_panel_files()
            return True
        except OSError:
            return False

    @staticmethod
    def cleanup_install_dirs() -> list[str]:
        """Remove legacy per-install (application-level) ColorinkBridge
        copies from every *running* Photoshop install.

        v1..v5 deployed one extension per Photoshop directory; those
        copies auto-load whenever that Photoshop starts and, with the
        shared user-level panel now in place, would run a second, older
        panel in the same process. Removing them keeps exactly one panel
        per instance.
        """
        removed: list[str] = []
        try:
            from core.photoshop_instances import detect_instances
            for inst in detect_instances():
                ps_dir = os.path.dirname(os.path.abspath(inst.exe_path))
                ext = os.path.join(ps_dir, *_CEP_RELATIVE_DIR.split(os.sep))
                if (os.path.isdir(ext)
                        and os.path.isfile(os.path.join(
                            ext, "CSXS", MANIFEST_FILENAME))):
                    shutil.rmtree(ext, ignore_errors=True)
                    removed.append(ps_dir)
        except Exception:
            pass
        return removed

    def remove(self) -> bool:
        """Delete the user-level extension directory.

        The running Photoshop keeps the already-loaded panel until it is
        restarted, so callers should surface a "restart Photoshop" hint
        after a successful removal.
        """
        try:
            if os.path.isdir(self.dir) and os.path.isfile(self._manifest_path()):
                shutil.rmtree(self.dir, ignore_errors=True)
            return not (os.path.isdir(self.dir)
                        and os.path.isfile(self._manifest_path()))
        except OSError:
            return False

    # -- write side ----------------------------------------------------------

    def _write_cmd(self, content: str) -> bool:
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = os.path.join(self.dir, CMD_FILENAME + ".tmp")
            with open(tmp, "w", encoding="ascii", newline="\n") as f:
                f.write(content)
            os.replace(tmp, os.path.join(self.dir, CMD_FILENAME))
            return True
        except OSError:
            return False

    def send_color(self, token: str, pid: int, color_index: int,
                   r: int, g: int, b: int) -> bool:
        """Write a color command for the Photoshop with *pid*; the panel
        loaded there applies it on its next poll (<=100 ms). Uses a temp
        file + atomic replace so a panel never reads a half-written line.
        *token* must differ from the previous one for re-application.
        """
        return self._write_cmd(
            f"{token}|{int(pid)}|{int(color_index)}|{int(r)}|{int(g)}|{int(b)}")

    def send_swap(self, token: str, pid: int) -> bool:
        """Swap that Photoshop's foreground/background (like pressing X)."""
        return self._write_cmd(f"{token}|{int(pid)}|swap")

    def send_swap_and_color(self, token: str, pid: int, r: int, g: int, b: int) -> bool:
        """Atomically swap FG/BG and set the new foreground color in one command."""
        return self._write_cmd(
            f"{token}|{int(pid)}|swap_and_set|{int(r)}|{int(g)}|{int(b)}"
        )

    def send_brush_mode(
        self, token: str, pid: int, clear: bool,
        main: tuple[int, int, int] | None = None,
        sub: tuple[int, int, int] | None = None,
    ) -> bool:
        """Keep a queued palette and Clear in the same single-command mailbox."""
        # A panel may have restarted since the last cached status poll.
        if self.panel_version(pid, max_age=0) != PANEL_VERSION:
            return False  # older panels would interpret 'clear' as malformed RGB
        fields = [token, str(int(pid))]
        if main is not None:
            fields.append("both" if sub is not None else "0")
            fields.extend(str(int(v)) for v in (*main, *(sub or ())))
        fields.append("clear" if clear else "paint")
        return self._write_cmd("|".join(fields))

    def send_both_colors(self, token: str, pid: int,
                         fg_r: int, fg_g: int, fg_b: int,
                         bg_r: int, bg_g: int, bg_b: int) -> bool:
        """Write both foreground and background colors in a single atomic command."""
        return self._write_cmd(
            f"{token}|{int(pid)}|both|{int(fg_r)}|{int(fg_g)}|{int(fg_b)}|{int(bg_r)}|{int(bg_g)}|{int(bg_b)}")

    # -- read side ------------------------------------------------------------

    def read_state(self, pid: int) -> dict | None:
        """Return ``{"fg": {...}, "bg": {...}}`` from the panel loaded in
        the Photoshop with *pid*, or ``None`` when nothing is written.

        Per-PID file preferred; the shared (non-suffixed) file is the
        fallback for panels that could not resolve their PID (shared
        mode — see the panel JS).
        """
        for path in (os.path.join(self.dir, _pid_filename(STATE_FILENAME, pid)),
                     os.path.join(self.dir, STATE_FILENAME)):
            try:
                with open(path, encoding="ascii") as f:
                    parts = f.read().split("|")
                if len(parts) >= 6:
                    return {
                        **({"clear": parts[6].strip() == "1"} if len(parts) >= 7 else {}),
                        "fg": {"r": int(float(parts[0])), "g": int(float(parts[1])),
                               "b": int(float(parts[2]))},
                        "bg": {"r": int(float(parts[3])), "g": int(float(parts[4])),
                               "b": int(float(parts[5]))},
                    }
            except (OSError, ValueError):
                continue
        return None

    # -- liveness -------------------------------------------------------------

    def panel_version(self, pid: int, max_age: float = 5.0) -> int | None:
        """Version of the *running* panel in that Photoshop, from
        ``panel_version_<pid>.txt``. Cached *max_age* seconds because this
        is polled on every status snapshot."""
        now = time.monotonic()
        cached = self._panel_version_cache.get(pid)
        if cached is not None:
            ts, val = cached
            if now - ts < max_age:
                return val
        val: int | None = None
        for path in (os.path.join(
                        self.dir, _pid_filename(PANEL_VERSION_FILENAME, pid)),
                     os.path.join(self.dir, PANEL_VERSION_FILENAME)):
            try:
                with open(path, encoding="ascii") as f:
                    val = int(f.read().strip())
                break
            except (OSError, ValueError):
                val = None
                continue
        self._panel_version_cache[pid] = (now, val)
        return val

    def heartbeat_age(self, pid: int) -> float | None:
        """Seconds since that panel's last heartbeat, or ``None``.

        Per-PID file preferred; shared file is the fallback (shared
        mode — see the panel JS).
        """
        for path in (os.path.join(
                        self.dir, _pid_filename(HEARTBEAT_FILENAME, pid)),
                     os.path.join(self.dir, HEARTBEAT_FILENAME)):
            try:
                mtime = os.path.getmtime(path)
                return time.time() - mtime
            except OSError:
                continue
        return None

    def is_alive(self, pid: int, max_age: float = 8.0) -> bool:
        age = self.heartbeat_age(pid)
        return age is not None and age <= max_age

    def _atomic_write_text(self, filename: str, content: str) -> bool:
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = os.path.join(self.dir, filename + ".tmp")
            with open(tmp, "w", encoding="ascii", newline="\n") as f:
                f.write(content)
            os.replace(tmp, os.path.join(self.dir, filename))
            return True
        except OSError:
            return False

    def touch_client_alive(self) -> None:
        """Touch client_alive.txt at most once per ~1s (panel timeout is 4s)."""
        now = time.monotonic()
        last = getattr(self, "_last_client_alive_ts", 0.0)
        if last and (now - last) < 1.0:
            return
        if self._atomic_write_text(CLIENT_ALIVE_FILENAME, str(int(time.time() * 1000))):
            self._last_client_alive_ts = now

    def set_drawing(self, is_drawing: bool) -> None:
        """Flag whether the user is actively painting in Photoshop (throttled & atomic)."""
        try:
            flag = bool(is_drawing)
            now = time.monotonic()
            prev = getattr(self, "_last_drawing_state", None)
            last_ts = getattr(self, "_last_drawing_write_ts", 0.0)
            path = os.path.join(self.dir, DRAWING_FILENAME)
            if flag:
                if prev is True and last_ts and (now - last_ts) < 0.7:
                    return
                if self._atomic_write_text(DRAWING_FILENAME, "1\n"):
                    self._last_drawing_state = True
                    self._last_drawing_write_ts = now
            else:
                if prev is False:
                    return
                self._last_drawing_state = False
                self._last_drawing_write_ts = 0.0
                if os.path.isfile(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        except Exception:
            pass

    def note_color_applied(self, window_ms: int = 1500) -> None:
        """Mark a short "assumed drawing" window after handing PS a colour.

        ExtendScript runs on Photoshop's main thread. A periodic colour
        read-back can compete with input just as the user starts drawing.
        Issue #5 also reproduced with no active panel, so reducing script
        traffic alone cannot guarantee first-stroke pressure.

        ``memory_sync`` mirrors this flag into ``drawing.txt`` so the panel
        skips its periodic state read for the window.  The *apply* itself is
        deliberately not delayed: the colour must land before the user
        paints, and the read-back is redundant during the window anyway
        (applyScript already writes ``state.txt``).

        This is the driver-agnostic fallback for ``is_painting`` detection:
        VK_LBUTTON is not set by every Wintab driver (Huion / XP-Pen builds
        commonly skip it), so tip-contact alone cannot be trusted.
        """
        try:
            self._assume_drawing_until = time.monotonic() + max(0.0, window_ms / 1000.0)
        except Exception:
            pass

    def assume_drawing_active(self) -> bool:
        """True while the post-write "assumed drawing" window is open."""
        try:
            return time.monotonic() < self._assume_drawing_until
        except Exception:
            return False

    def cleanup_runtime_flags(self) -> None:
        """Remove transient client_alive.txt and drawing.txt."""
        for name in (CLIENT_ALIVE_FILENAME, DRAWING_FILENAME):
            path = os.path.join(self.dir, name)
            if os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    pass

