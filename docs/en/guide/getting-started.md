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

## 3. Core Workspace Overview

1. **Title Bar & Workspace**: Click the **workspace icon** in the upper-left corner of the main window or choose **Edit workspace** from the system tray menu. Panel grips appear alongside a sidebar with **Modules**, **Faces**, **Layout**, and **Presets**. Combine any of the 17 modules and undo / redo as you go. Click **Done** to finish editing. Press `Ctrl + Shift + 4` anytime to hide the entire title bar for ultra-clean floating.
2. **Module Tab Bar**: Click or scroll to switch between `HSV / VHSV / HLS / RGB / LCH` wheels. Drag tabs to reorder them. New installations start with `OKLab` in the LAB picker. Add **LAB view** under **Edit workspace → Modules → Pickers** to switch between the two views using the same tab strip.
3. **Dual Swatches, Color Compare & Transparent Capsule**:
   - Click to select Foreground / Background target; right-click to copy `HEX / RGB / HSL / OKLCh / LAB`.
   - Adjusting a color smoothly slides out a **30% seamless crescent compare swatch** (or an angled split in Ringless mode); hover and click to revert to the exact prior anchor color.
   - Click the checkerboard capsule to toggle **Transparent Eraser** (native sync with CSP / UDM PAINT).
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
