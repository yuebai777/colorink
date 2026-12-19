# Quick Start Guide

Welcome to **Colorink** — a lightweight desktop color picking and mixing studio built for illustration, concept art, and design workflows on Windows. Follow this 3-minute guide to download, explore the workspace, and learn the core shortcuts.

![Colorink Desktop Color Studio Overview](/shots/hero-stage.webp)

---

## 1. Download & Build Options

Grab the latest release (**v1.9.1**) from the official download page or GitHub Releases:
- 👉 **[Official Download Page](/en/download/)** (3 build flavors + mirror links)
- 👉 **[GitHub Releases](https://github.com/yuebai777/colorink/releases/latest)**

### Choose Your Build
- **`Colorink-Setup.exe` (Windows Installer, Recommended)**: Modern light/dark adaptive Inno Setup 6 wizard supporting per-user no-admin install (or all-users install), Start Menu/Desktop shortcuts, clean uninstall, fastest startup, and one-click silent in-app updates.
- **`Colorink.exe` (Single-File Portable)**: One self-contained executable — run from any folder or USB drive with zero installation.
- **`Colorink-Onedir.zip` (Directory Portable)**: Extract and run immediately with faster cold startup than onefile, ideal for strict antivirus environments.

> [!NOTE] System Requirements
> - Windows 10 / Windows 11 (64-bit)
> - **No Python or external runtime required** — everything (including the Rust DComp grayscale engine) is bundled.

---

## 2. First-Launch SmartScreen Prompt

Because Colorink is a 100% free, independent open-source project without a commercial EV code-signing certificate, Windows SmartScreen may show *"Windows protected your PC"* on first launch:
1. Click **"More info"**;
2. Click **"Run anyway"** at the bottom right;
3. Colorink is fully open source under GPL-3.0, and every in-app update is verified via SHA-256 checksums.

---

### First launch

Click **Preferences**, **Shortcuts** or **Finding your way** at the top to go straight to that page. Your edits stay in the guide as you switch pages. Drag the Colorink logo or the empty space in the header to move the window.

When you first open Colorink manually, choose when the panel appears and whether your drawing app keeps keyboard focus. You can also enable startup with selected drawing apps, hide the panel when menus open, or bring it back at the cursor. Hover over an option to see a demo.

Under **Shortcuts**, hover over any row to preview its action on the right. The **Region Grayscale Filter** demo shows two areas in black and white while the rest of the image stays in color. To change a binding, click it and press a key, mouse side button or pen button mapped to either. Press Esc to cancel recording. The last page shows where to find the workspace editor, Settings and the system tray icon.

**Save and start** applies your changes. **Skip setup** discards them. If you already use Colorink, go to **Settings → System → About and updates → Reopen getting started**. When the panel is hidden, right-click the Colorink tray icon and choose **Open settings**.

### Optional · Start Colorink when you open SAI2

Open a packaged Windows build of Colorink once to set this up. At your next Windows sign-in, only the small helper `ColorinkWatcher.exe` will wait in the background. It starts Colorink when you open a selected drawing app, then exits.

1. Open SAI2. In Colorink, go to **Settings → System** and select **Start with drawing apps**.
2. Check the folder shown under `sai2.exe`. If you cannot find it, click **Refresh** or **Browse for .exe**. You can select several apps. Opening any one of them starts Colorink.
3. Click **Confirm**. This turns off **Start on login**. Keep using your usual shortcuts and associated drawing files.

**Try it now**　Click **×** on the main Colorink window or choose **Quit** in the tray menu. The helper keeps waiting in the background. The next time you open SAI2, Colorink starts automatically. If SAI2 is already running, the helper ignores that instance so Colorink stays closed. Save your work and reopen SAI2 to test it.

**Pause temporarily**　Choose **Quit and pause automatic startup** in the tray menu to close both Colorink and the helper. Your app selections are saved. Automatic startup resumes the next time you sign in to Windows or open Colorink manually and quit normally.

**Manage or turn off**　Use **Edit apps** to reselect a program that moved. Clear **Start with drawing apps** to turn it off and remove the list. If Windows disabled startup, click **Restore autostart**. Selected paths stay on this computer and are excluded from settings exports. Custom apps can trigger startup. Foreground visibility and color sync still depend on built-in app support.

Keep the filename `Colorink.exe`. The single-file edition creates a `Colorink.watcher` folder next to it when enabled. After moving a portable build, open Colorink manually once at its new location.

## 3. Core Workspace Overview

1. **Title Bar & Workspace**: Click the **workspace icon** in the upper-left corner of the main window or choose **Edit workspace** from the system tray menu. Panel grips appear alongside a sidebar with **Modules**, **Faces**, **Layout**, and **Presets**. Combine any of the 17 modules and undo / redo as you go. Click **Done** to finish editing. Press `Ctrl + Shift + 4` anytime to hide the entire title bar for ultra-clean floating.
2. **Module Tab Bar**: Click or scroll to switch between `HSV / VHSV / HLS / RGB / LCH` wheels. Drag tabs to reorder them. New installations start with `OKLab` in the LAB picker. Add **LAB view** under **Edit workspace → Modules → Pickers** to switch between the two views using the same tab strip.
3. **Dual Swatches, Color Compare & Transparent Capsule**:
   - Click to select Foreground / Background target; right-click to copy `HEX / RGB / HSL / OKLCh / LAB`.
   - Adjusting a color smoothly slides out a **30% seamless crescent compare swatch** (or an angled split in Ringless mode); hover and click to revert to the exact prior anchor color.
   - Click the checkerboard to erase with the current brush. CSP, SAI2, and UDM PAINT use native transparency. Photoshop and PhotoCraft use the brush's **Clear** mode.
   - Click the sun on the wheel to turn on **Sun lock** and keep brightness and vividness steady as you change hue.
4. **Inline Color Readout**: Displayed right inside the wheel and floating panes — left-click to cycle formats, right-click to copy without stealing focus.
5. **Modular Sliders, History & SAI Color Mixer**: Reorder panels, stack them in tabs, or use them in a floating window. Enable **Record on Stroke** so History only logs colors you paint with.
6. **Settings**: Organized into `Hotkeys / Interface / Window / Eyedropper / Grayscale filter / Sync / System`, featuring **Per-App Appearance Overrides** and **3-Flavor Auto-Update**.

**See LAB and OKLab together:** Show LAB in the main picker and open **Edit workspace**. Drag **OKLab view** from **Modules → Pickers** to the bottom edge of **History**. Drag the OKLab panel’s grip back to the top tab strip to merge the views again.

**Customize one wheel:** In **Edit workspace → Modules**, click the adjustment icon on that wheel’s card. Click the swatches, previous-color comparison, Sun lock button, or color readout in the preview to show or hide it. Each wheel keeps its settings when you move it.

### Create your first floating window

1. In the main window, choose **Edit workspace → Modules → ＋ New floating window**. An empty window opens with its own editor.
2. In the new editor, click an available module or drag it into position inside the window. A gray row with a lock means another window is using that module. **Dropping a module outside cancels the drag. It doesn’t create a window.**
3. Click **Done**. To edit that window again, click the **overlapping windows icon** in its upper-left corner. You can change modules, set up face groups, adjust the layout, or apply a preset. Floating windows share a preset library separate from the main workspace library.

Floating wheels no longer have a built-in LAB mode. In the floating window, open **Modules → Pickers** and add **LAB view** or **OKLab view** as a separate module.

Click **⇄** next to the workspace icon at the top left of the main window or a floating window to flip a group. By default, each group with modules on both faces gets one button. To hide it, clear **Show button** for that group in **Faces**. In narrow windows, look for the group number or open **•••**. See [Floating windows and face groups](/en/guide/floating-and-layout).

---

## 4. Default Shortcuts

Hold `Ctrl + Shift` and press a number from `1` to `7` to use the seven global shortcuts below. Colorink updates a previous default only when the new combination is available in Colorink. Custom and cleared shortcuts stay as you set them. If a shortcut conflicts with your drawing app, change or clear it in **Settings → Hotkeys**.

| Action | Default Shortcut | Scope | Notes |
| :--- | :--- | :--- | :--- |
| **Global Pixel Magnifier** | `Ctrl + Shift + 1` | Global | Opens full-screen magnifier (`1/2/3` multi-pixel average, `Alt` freeze, `Ctrl` multi-pick) |
| **Move to cursor** | `Ctrl + Shift + 2` | Global | Summons Colorink directly to your cursor in a single press |
| **Show / Hide Window** | `Ctrl + Shift + 3` | Global | Toggle window visibility to/from system tray |
| **Show / Hide Title Bar** | `Ctrl + Shift + 4` | Global | Switch to minimal borderless floating mode |
| **Fullscreen / Monitor Grayscale** | `Ctrl + Shift + 5` | Global | Toggle OKLCh perceptual grayscale on all screens or a chosen pen display |
| **Multi-Region Grayscale** | `Ctrl + Shift + 6` | Global | Toggle up to 64 custom hardware B&W value-check regions |
| **Cycle tabs (hover)** | `Space` | Hover | Hover over the wheel or a tabbed slider panel to cycle through its tabs |
| **Flip a specific group** | Unassigned | Global | Give each main or floating group its own shortcut. No hovering required. |
| **Flip group** | Unassigned | Hover | Flip the group under the pointer, or switch between the wheel and LAB over the ungrouped main picker |
| **Flip picker** | `Ctrl + Shift + 7` | Global | Switch the main picker between wheel and LAB without changing any floating window |
| **Failsafe Open Settings** | `Ctrl + Alt + Shift + ,` | Hardcoded | Cannot be unbound — always opens Settings even if hidden |

**Hide and recall with one key:** In **Settings → Hotkeys → Window controls**, check **Move to cursor when showing**. Press your **Show / hide window** shortcut (such as `J`) once to hide, move the pointer, then press again to show the window at the cursor. A locked window reappears in place. Keep **Move to cursor** if you also want a one-press shortcut to pull an already visible window straight to the cursor without hiding it first (or click **Clear** if you do not need it).

![One shortcut to hide and restore at the cursor, plus individual group shortcuts](/shots/shortcut-settings-en.png)

> [!TIP] Mouse Side Buttons, Stylus Keys & Pen-Tip Popup
> In **Settings → Hotkeys**, any action can be bound to **mouse side/middle buttons or stylus keys** (taskbar/tray exclusion is enabled by default so Windows context menus are never blocked). Click **Clear** or press `Delete` to unbind any hotkey, or bind **CSP-style Pen-Tip Popup** keys for the main window and any floating panel.

---

## Next Steps

- Learn every magnifier gesture and stroke-committed history? See [Global Color Picking](/en/guide/color-picking)
- Explore LAB harmony, SAI Color Mixer, crescent compare & Sun lock? See [Palette & Color Harmony](/en/guide/palette-and-harmony)
- Set up the visual workspace, translucent floating & per-app skins? See [Workspace, Panels & Layout](/en/guide/floating-and-layout)
- Audit values with multi-region hardware OKLCh grayscale? See [Grayscale Filter](/en/guide/grayscale-filter)
- Connect CSP, Photoshop, PhotoCraft, SAI2, or UDM? See [App Sync Overview](/en/sync/overview)
