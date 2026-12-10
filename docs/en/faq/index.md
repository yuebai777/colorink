# Frequently Asked Questions (FAQ)

Quick solutions for installation, hotkey conflicts, painting-app sync, stylus pressure, grayscale filters, and diagnostics.

![Conflict-Free Hotkeys & 3-Flavor Auto-Update Settings](/shots/settings-diagnostics-update.webp)

---

## 1. Hotkey Conflicts & Window Recovery

### Right-clicking the tray icon doesn't open the menu, or I can't reach Settings?

Binding Right Click as a global hotkey (e.g., *Hide Window*) can cause Colorink's always-on-top window to overlap Windows context menus near the taskbar or tray.

- **Best Fix**: Go to **Settings → Hotkeys** and keep **"Exclude taskbar & tray area"** checked (enabled by default). Mouse-button hotkeys will pass through natively over the taskbar, system tray, and OS menus.
- **Hardcoded Failsafe Hotkey**: Press **`Ctrl + Alt + Shift + ,`** anytime. It cannot be unbound and always opens Settings even if the window is hidden.
- **Tray Double-Click**: Double-click the Colorink system tray icon while visible to open Settings directly.
- **Manual Reset**: End Colorink in Task Manager, press `Win + R` → `%APPDATA%\Colorink`, and edit or rename `hotkey-config.json` to `.bak` to restore default hotkeys.

### Global hotkeys stop responding after Windows sleep, lock, or UAC?

Colorink uses a custom resilient Win32 low-level hook transport that automatically reinstalls hooks and clears stuck modifier keys after sleep, lock screen, or UAC prompts. If security software still interferes, click **Copy Diagnostics** in **Settings → Sync** and report it on the feedback board.

---

## 2. Painting App Sync Troubleshooting

### Photoshop / SAI2 / UDM stays "Not Connected"?

Check the three most common causes first:
1. **Open or create a canvas**: Both Photoshop and SAI2 keep their color engines idle on an empty start screen. Open or create a canvas and connection usually turns green within 1–2 seconds.
2. **Match Administrator privileges**: If your painting app is launched *As Administrator*, Windows UIPI blocks standard-user processes from communicating with it. Run **both as standard user (recommended)** or both elevated.
3. **Photoshop CEP Extension**: Open **Settings → Sync → Photoshop**, click **Install Photoshop CEP Extension**, and **restart Photoshop**. Colorink automatically enables `PlayerDebugMode` in the registry — no manual edits needed.

### Why doesn't CSP 5.1+ support Memory Sync?

CLIP STUDIO PAINT 5.1 overhauled its internal color memory layout, so **CSP 5.1 and newer must use Companion (Smartphone) Mode**. Companion runs on CSP's official local TCP protocol (~5.5–7.5ms), supports FG/BG and Transparent Eraser, and survives future CSP updates. See [CSP Sync Guide](/en/sync/csp).

### PhotoCraft won't connect?

Open **Settings → Sync → PhotoCraft**, click **Enable Sync Bridge**, then click **Restart PhotoCraft** (it requests a graceful close so unsaved work prompts to save). If you enabled `AI-MCP = true` via ArtCraft Launcher, toggle **Let AI agents use Craft apps** under **ArtCraft Launcher → Settings → AI agents**. See [PhotoCraft Sync Guide](/en/sync/photocraft).

---

## 3. Stylus Pressure & Focus

### First brush stroke loses pressure or first click is ignored after picking?

Colorink includes built-in tablet protection:
- **No-Focus Mode (`WS_EX_NOACTIVATE`)** keeps keyboard & canvas focus on your painting app;
- **Photoshop ActionManager (`photoshopPicker`)** writes colors through Photoshop's native picker path to preserve Wacom, Huion, and XP-Pen WinTab pressure;
- **Physical Button-Release Guard** delays focus handoff until the mouse/pen button physically releases, preventing swallowed clicks.

Ensure **No-Focus Mode** is enabled in **Settings → Window**. If an issue persists, copy diagnostics from **Settings → Sync** to inspect your driver mode (Windows Ink / WinTab).

---

## 4. Grayscale Filter

### Grayscale filter fails to start or behaves strangely with HDR?

Colorink defaults to the Rust **DComp (DirectComposition)** backend (<1ms, OKLCh perceptual lightness, and up to 64 custom regions).
- If HDR or a specific GPU driver blocks DComp capture, Colorink displays a clear explanation instead of failing silently;
- Switch **Backend** under **Settings → Grayscale** to **Mag (Windows Magnifier)** for maximum compatibility;
- Dual-monitor artists can select only their pen display under **Target Monitor** so reference images on the secondary monitor stay in full color.

---

## 5. Builds, Auto-Updates & Config Location

### Which build should I choose, and will I lose settings when switching?

- **Daily driver**: Choose **`Colorink-Setup.exe` (Windows Installer)** for no-admin per-user install, fastest startup, clean uninstall, and silent in-app updates;
- **Portable / USB**: Choose **`Colorink.exe` (Onefile)** or **`Colorink-Onedir.zip` (Onedir)**;
- All three flavors share the exact same config directory (`%APPDATA%\Colorink`), so switching or upgrading preserves all hotkeys, panel layouts, history, and mixer presets. Portable builds can also switch directly to the Installer from the update prompt.

### Is the Windows SmartScreen warning safe?

Yes. Because Colorink is an independent free open-source project without a paid commercial EV certificate, Windows flags new releases by default. Click **More info → Run anyway**. Source code is public on GitHub (GPL-3.0) and all in-app downloads are SHA-256 verified.

### How to report a bug effectively?

1. Open **Settings → Sync** and click **Copy Diagnostics** (captures version, build flavor, active appearance, sync status, and recent logs);
2. Submit directly on **[Feedback & Live Roadmap](/en/feedback/)** (no GitHub account required) or join the QQ Group **1108560464**.
