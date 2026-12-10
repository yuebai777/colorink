# Quick Start Guide

Welcome to **Colorink** — a lightweight desktop color picking and mixing studio built for illustration, concept art, and design workflows on Windows. Follow this 3-minute guide to download, explore the workspace, and learn the core shortcuts.

![Colorink Desktop Color Studio Overview](/shots/hero-stage.webp)

---

## 1. Download & Build Options

Grab the latest release (**v1.8.27**) from the official download page or GitHub Releases:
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

1. **Title Bar & Quick Grip Toggle**: Top-left menu plus a **one-click panel grips toggle button** (show drag grips when rearranging panels, hide them while painting). Press `Ctrl + Alt + K` anytime to hide the entire title bar for ultra-clean floating.
2. **Module Tab Bar**: Switch instantly between `HSV / VHSV / HLS / RGB / LCH` wheels and `LAB / OKLab` views via click or scroll wheel, or tear off any view into its own floating window.
3. **Dual Swatches, Color Compare & Transparent Capsule**:
   - Click to select Foreground / Background target; right-click to copy `HEX / RGB / HSL / OKLCh / LAB`.
   - Adjusting a color smoothly slides out a **30% seamless crescent compare swatch** (or an angled split in Ringless mode); hover and click to revert to the exact prior anchor color.
   - Click the checkerboard capsule to toggle **Transparent Eraser** (native sync with CSP / UDM PAINT).
   - Toggle **SV Lock** with the top-left lock button to keep perceptual lightness & chroma steady across hue sweeps.
4. **Inline Color Readout**: Displayed right inside the wheel and floating panes — left-click to cycle formats, right-click to copy without stealing focus.
5. **Modular Sliders, Stroke-Committed History & SAI Color Mixer**: Reorder, fold into tabs, or float independently; enable **Record on Stroke** so history only logs colors you actually paint with.
6. **10-Category Control Center**: Organized into `Hotkeys / Interface / Window / Wheel / LAB / Sliders / Panels / Grayscale / Sync / System`, featuring **Per-App Appearance Overrides** and **3-Flavor Auto-Update**.

---

## 4. Default Shortcuts

Colorink uses `Ctrl + Alt` defaults to stay out of the way of Photoshop, CSP, PhotoCraft, and SAI2 hotkeys:

![Conflict-Free Hotkeys & 3-Flavor Auto-Update Settings](/shots/settings-diagnostics-update.webp)

| Action | Default Shortcut | Scope | Notes |
| :--- | :--- | :--- | :--- |
| **Global Pixel Magnifier** | `Ctrl + Alt + Q` | Global | Opens full-screen magnifier (`1/2/3` multi-pixel average, `Alt` freeze, `Ctrl` multi-pick) |
| **Follow Mouse Summon** | `Ctrl + Alt + J` | Global | Summons Colorink directly to your cursor in a single press |
| **Show / Hide Window** | `Ctrl + Alt + Y` | Global | Toggle window visibility to/from system tray |
| **Show / Hide Title Bar** | `Ctrl + Alt + K` | Global | Switch to minimal borderless floating mode |
| **Fullscreen / Monitor Grayscale** | `Ctrl + Alt + D` | Global | Toggle OKLCh perceptual grayscale on all screens or a chosen pen display |
| **Multi-Region Grayscale** | `Ctrl + Alt + G` | Global | Toggle up to 64 custom hardware B&W value-check regions |
| **Cycle Tab / View (Hover)** | `Space` | Hover | Hover wheel to toggle Wheel ⇄ LAB; hover tabbed sliders to switch tab |
| **Toggle LAB View (Global)** | `Ctrl + Alt + L` | Global | Switch between Color Wheel and LAB Disc from anywhere |
| **Failsafe Open Settings** | `Ctrl + Alt + Shift + ,` | Hardcoded | Cannot be unbound — always opens Settings even if hidden |

> [!TIP] Mouse Side Buttons, Stylus Keys & Pen-Tip Popup
> In **Settings → Hotkeys**, any action can be bound to **mouse side/middle buttons or stylus keys** (taskbar/tray exclusion is enabled by default so Windows context menus are never blocked). Click **None** or press `Delete` to unbind any hotkey, or bind **CSP-style Pen-Tip Popup** keys for the main window and any floating panel.

---

## Next Steps

- Learn every magnifier gesture and stroke-committed history? See [Global Color Picking](/en/guide/color-picking)
- Explore LAB harmony, SAI Color Mixer, crescent compare & SV Lock? See [Palette & Color Harmony](/en/guide/palette-and-harmony)
- Set up translucent floating & per-app automatic skins? See [Floating Panels & Layout](/en/guide/floating-and-layout)
- Audit values with multi-region hardware OKLCh grayscale? See [Grayscale Filter](/en/guide/grayscale-filter)
- Connect CSP, Photoshop, PhotoCraft, SAI2, or UDM? See [App Sync Overview](/en/sync/overview)
