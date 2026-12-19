# App Sync Overview

Colorink features a sub-6ms color sync engine that pushes wheel adjustments and global picks directly into your active painting software, with automatic foreground detection and optional per-app appearance matching.

![Auto-Detect Foreground Painting App & One-Click Diagnostics](/shots/sync-overview.webp)

---

## 1. Supported Painting Apps Matrix

| App | Supported Versions | Recommended Mode | FG / BG Two-Way | Transparent Eraser | Privileges |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Auto Detect** | All supported apps | **Foreground auto-follow** | ✅ Per app | ✅ Per app | ❌ No Admin |
| **CLIP STUDIO PAINT (CSP)** | 1.x / 2.x / 3.x / 4.x / 5.x | **Companion Mode (Recommended)**<br>Memory Sync (Legacy) | ✅ Full support | ✅ Native support | ❌ No Admin |
| **Adobe Photoshop (PS)** | CC 2015 – 2026+ (Official / Portable) | **ActionManager CEP Bridge** | ✅ Full support | ✅ Brush Clear mode | ❌ User-dir only |
| **PhotoCraft** | v0.20+ (Installed / Portable) | **Loopback Control Protocol (HMAC-SHA256)** | ✅ Full support | ✅ Brush Clear mode | ❌ No Admin |
| **PaintTool SAI 2** | 2020 – 2026 (32 / 64-bit) | **Direct Memory Sync** | ✅ FG & BG dual slots | ✅ Native support | ❌ Standard user |
| **UDM PAINT** | 2.x / 3.x / 4.x Pro / EX | **Dual-Slot Memory Sync (dynamic PE resolver)** | ✅ FG, BG & Active Slot | ✅ Native support | ❌ Standard user |

---

## 2. Core Sync Workflow

### 1. Automatic Foreground Detection (Recommended)
Select **Auto Detect (Follow foreground app)** under **Settings → Sync → Sync Target**:
- Paint in CSP, switch to Photoshop, jump to PhotoCraft, SAI2, or UDM PAINT — Colorink switches sync backends automatically in milliseconds.
- Pair with **Settings → Interface → Per-App Appearance** so Colorink's theme, slider style, and border style follow whichever painting app is in focus.

### 2. Two-Way Foreground & Background Sync
- **Colorink → App**: Click Foreground or Background in Colorink and adjust color cleanly in that exact slot.
- **App → Colorink**: Eyedrop on your canvas and Colorink mirrors the color and logs it to history (optionally only when you paint a stroke via **Record on Stroke**). Press `X` to swap slots in SAI2 / Photoshop / PhotoCraft and Colorink only moves the active-slot highlight; the two swatches keep their colors and positions.

### 3. Erase with your current brush
Click the **checkerboard** to erase. CSP, SAI2, and UDM PAINT use their native transparent color. Photoshop and PhotoCraft switch the Brush tool to **Clear**, keeping your brush tip and both colors. Click the checkerboard again, select a swatch, or pick a color to resume painting.

Select the Brush tool and use a layer that allows transparency. Restart Photoshop once after updating the bridge. PhotoCraft needs support for the Clear shortcut and brush state reporting, verified in 0.24.6.

### 4. Live Status & One-Click Diagnostics
The top of **Settings → Sync** shows real-time connection status alongside **Copy Diagnostics**, bundling version, build flavor, appearance state, sync channel details, and recent logs for quick troubleshooting.

---

## 3. App-Specific Setup Guides

- 👉 **[CLIP STUDIO PAINT (CSP) Setup Guide](/en/sync/csp)** — Companion QR scan, window auto-dodge & silent reconnect
- 👉 **[Adobe Photoshop (PS) Setup Guide](/en/sync/photoshop)** — One-click user-directory CEP bridge & WinTab safety
- 👉 **[PhotoCraft Setup Guide](/en/sync/photocraft)** — One-click loopback bridge & graceful restart
- 👉 **[PaintTool SAI 2 & UDM PAINT Setup Guide](/en/sync/sai2)** — SAI2 panel modes & UDM dual-slot / transparent sync
