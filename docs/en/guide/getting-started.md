# Quick Start Guide

Welcome to **Colorink** — a fast, precision desktop color studio crafted for illustration, concept art, and design workflows on Windows. Get running in under 3 minutes.

![Colorink v1.8.23 Desktop Color Studio Overview](/shots/hero-stage.webp)

---

## 1. Download & Run

Grab the latest build from our download page or GitHub Releases:
- 👉 **[Official Download Page](/en/download/)** (includes fast mirrors)
- 👉 **[GitHub Releases](https://github.com/yuebai777/colorink/releases/latest)**

### Choosing a Package
- **`Colorink-Setup.exe` (Windows Installer, recommended)**: modern Inno Setup 6 wizard with selectable per-user (no UAC) or all-users install, Start Menu/Desktop shortcuts, clean uninstall, fastest launch, and seamless silent in-app upgrades;
- **`Colorink.exe` (Single Portable EXE)**: drop anywhere and double-click to run — zero setup, zero extraction;
- **`Colorink-Onedir.zip` (Portable Directory)**: extracts with all dependencies visible for fast portable startup and antivirus friendliness.

> [!NOTE] Requirements
> - Windows 10 / Windows 11 (64-bit)
> - **No Python required** — every dependency (including the Rust DComp grayscale engine) is bundled.

---

## 2. First-Run Windows SmartScreen Prompt

Because Colorink is a free open-source project without a commercial code-signing certificate, Windows may show *"Windows protected your PC"* on first launch:
1. Click **"More info"**;
2. Click **"Run anyway"** at the bottom right;
3. Colorink is 100% open source (GPL-3.0) with SHA-256 verified atomic self-updates.

---

## 3. Interface Tour

1. **Module Tab Bar**: switch between `HSV / VHSV / HLS / RGB / LCH` wheels and `LAB / OKLab` views via click or scroll, or tear off as a floating window;
2. **Dual Swatches, Crescent Compare & Transparent Capsule**:
   - Click FG/BG to switch active slot; right-click to copy `HEX / RGB / HSL / OKLCh / LAB`;
   - Tuning a color smoothly slides out a **30% Crescent Compare** of your previous color — hover and click to revert cleanly;
   - Click the checkerboard capsule for transparent-eraser mode (CSP / UDM);
   - Toggle **SV Lock** (lock button) to preserve visual lightness & saturation across hue sweeps;
3. **Inline Color Value Readout**: left-click to cycle color spaces, right-click to copy without stealing focus;
4. **Sliders, Color History & SAI Intermediate Color Mixer**: drag to reorder, stack into tabs, or double-click grips to detach as pinned floating windows;
5. **10-Category Settings Center**: open from the top-left menu or via the unbindable emergency shortcut `Ctrl + Alt + Shift + ,`.

---

## 4. Default Hotkey Cheat Sheet

All defaults use `Ctrl + Alt` to avoid colliding with Photoshop, CSP, or SAI2 shortcuts:

| Action | Default Hotkey | Scope | Notes |
| :--- | :--- | :--- | :--- |
| **Full-screen magnifier** | `Ctrl + Alt + Q` | Global | Pixel-perfect picker with `1/2/3` multi-pixel averaging, `Alt` freeze, `Ctrl` multi-pick |
| **Follow mouse summon** | `Ctrl + Alt + J` | Global | Single-press summon straight to your cursor |
| **Show / hide window** | `Ctrl + Alt + Y` | Global | Toggle visibility cleanly |
| **Show / hide title bar** | `Ctrl + Alt + K` | Global | Switch into ultra-clean borderless floating mode |
| **Fullscreen grayscale** | `Ctrl + Alt + D` | Global | Toggle OKLCh grayscale on all displays or your pen display |
| **Multi-region grayscale** | `Ctrl + Alt + G` | Global | Toggle up to 64 custom interactive B&W inspection regions |
| **Switch view / tab (hover)** | `Space` | Local hover | Flips Wheel ⇄ LAB over the picker, or advances tabs over a tab stack |
| **Switch Wheel ⇄ LAB (global)** | `Ctrl + Alt + L` | Global | Switch views from anywhere |
| **Open Settings (fallback)** | `Ctrl + Alt + Shift + ,` | Hardcoded | Always works, cannot be unbound |

> [!TIP] Mouse Side Buttons, Stylus Keys & Pen-Tip Popup
> Under **Settings → Hotkeys**, remap any shortcut to **mouse side buttons, middle click, or tablet pen keys** (with built-in taskbar/tray zone exclusion so native menus are never covered), or unbind with **None** / **Delete**. You can also assign **CSP-style temporary popup shortcuts** to the main window and every floating panel!

---

## Next Steps

- Master magnifier gestures & multi-pixel sampling: [Global Color Picking](/en/guide/color-picking)
- Explore LAB Harmony, Color Mixer & SV Lock: [Palette & Color Harmony](/en/guide/palette-and-harmony)
- Set up multi-region OKLCh grayscale: [Grayscale Filter](/en/guide/grayscale-filter)
- Connect your painting software: [App Sync Overview](/en/sync/overview)
