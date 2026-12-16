# Adobe Photoshop (PS) Sync Guide

Colorink ships a **privilege-free unified user-directory CEP bridge** for Adobe Photoshop (CC 2015 through 2026+) powered by native **ActionManager `photoshopPicker` events** — delivering **25ms** two-way sync while keeping WinTab stylus pressure completely intact.

![Photoshop Unified User-Directory CEP Bridge & Multi-Instance PID Routing](/shots/sync-photoshop.webp)

---

## 1. Key Capabilities

- **WinTab Pressure-Safe ActionManager Path**: Writes colors through Photoshop's native `setd` (`FrgC` / `BckC`, source `photoshopPicker`) and `Exch` events rather than disruptive ExtendScript property assignments — eliminating first-stroke pressure loss and brush-dynamics glitches on Wacom, Huion, and XP-Pen tablets.
- **No Admin Privileges Needed**: Automatically installs into `%APPDATA%\Adobe\CEP\extensions` and configures `PlayerDebugMode=1` across CSXS.9–CSXS.16 with zero manual registry edits.
- **All Editions + Multi-Instance PID Routing**: Works across Creative Cloud, portable, and stripped builds; automatically follows the active foreground Photoshop window or lets you target a specific PID.
- **25ms Fast Polling, Zero Plugin Conflict**: Disables background timer throttling (`--disable-background-timer-throttling`) while staying featherweight alongside **TourBox**, **Coolorus**, and other panels.
- **Virtual active-slot FG / BG sync (consistent with SAI2 / PhotoCraft / CSP)**: clicking Colorink's Background swatch immediately promotes that color to the Photoshop foreground brush while the previous foreground parks in the Photoshop background slot; pressing `X` in Photoshop only moves Colorink's active-slot highlight — Colorink never swaps its two swatches, breaks the crescent compare, or pollutes history.

---

## 2. One-Click Setup

### Step 1: Deploy the CEP Extension
1. Open Colorink → **Settings → Sync**.
2. Select **Photoshop** (you can switch back to **Auto Detect** afterward).
3. Click **Install Photoshop CEP Extension**.
4. Click **Restart Photoshop** (or restart Photoshop manually once).

### Step 2: Start Painting
1. Launch Photoshop and **open or create a canvas**.
2. Status in Colorink turns green (**Photoshop Connected**).
3. Pick with `Ctrl + Shift + 1`, drag the wheel, or mix in the Color Mixer — Photoshop updates instantaneously.

---

## 3. Clean Uninstall

To remove the bridge at any time:
1. Open **Settings → Sync → Photoshop**.
2. Click **Remove Extension** to cleanly delete the user-directory files with zero leftovers.

---

## 4. Troubleshooting

### Still shows "Not Connected" after restarting Photoshop?
- **Open a canvas first (Critical)**: Photoshop ignores external color commands on an empty welcome screen — create or open any document first.
- **Verify plugin loading**: Check **Edit → Preferences → Plug-ins** in Photoshop to ensure extensions are enabled.
- Click **Copy Diagnostics** in the top right of **Settings → Sync** to inspect detailed CEP handshake logs.

### Matching Elevation Privileges
If you launch Photoshop *As Administrator*, Windows UIPI blocks standard-user apps from communicating with it. Run **both as standard user (recommended)** or both elevated.
