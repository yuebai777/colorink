# PaintTool SAI 2 & UDM PAINT Sync Guide

Colorink provides a dedicated in-memory brush-color sync engine and smart UI refresh for **PaintTool SAI 2** and **UDM PAINT** (the Chinese-market UDM Paint Pro / EX) — zero plugins, ready out of the box. For UDM, Colorink also parses the target program's PE code section to resolve the color-slot layout automatically.

![SAI2 Memory Sync & UDM PAINT Dual-Slot Settings](/shots/sync-sai2-udm.webp)

---

## 1. How It Works

- **Direct In-Memory Brush Color Injection**: locks onto the painting app's active brush color data; changes apply instantly with no plugin to install.
- **SAI2 Two-Way Foreground / Background Slots (2020–2026)**: Colorink's active slot always maps to SAI2's physical main slot, while the other slot parks in sub. Clicking Colorink's Background swatch writes that color to SAI2's main slot immediately (ready to paint with right away); pressing `X` in SAI2 only moves Colorink's active-slot highlight to the other side — it **does not swap the two swatches' colors** — and never writes the swap back to SAI2 as a second swap.
- **SAI2 Native Transparent Two-Way Sync**: transparent is written into SAI2's color-slot alpha byte (`+0x03`) and picker alpha float (`-0x14`), and read back from the slot alpha byte. Toggle the transparent capsule in Colorink and SAI2 switches to transparent mode; cancelling transparent or swapping slots in SAI2 also clears Colorink's stale transparent highlight instead of leaving a ghost transparent state.
- **SAI2 Wheel & Slider Gradient Refresh**: writes also update SAI's own color panel state, so SAI's **color wheel (ring and inner square, ring marker, square picker dot) and slider track gradients** follow the color automatically. Colorink also refreshes the swatch and brush preview.
- **UDM PAINT Full Dual-Slot & Transparent Support**: full two-way real-time sync for the main color slot, sub color slot, active slot, and native transparent swatch.
- **UDM PAINT Dynamic PE Resolver**: parses the target process's PE code section when connecting to locate the `ColorManager` singleton pointer and color-slot stride — no hard-coded per-patch offsets. Covers 2.x / 3.x / 4.x Pro / EX builds and falls back to the built-in 4.0 Pro / EX static profile only when scanning is unavailable.

---

## 2. PaintTool SAI 2 Setup

### Step 1: Prepare SAI 2
1. Launch PaintTool SAI 2 — both **64-bit and 32-bit** builds are supported (2020–2026 releases).
2. **Open or create a canvas** (SAI 2's brush color engine sleeps when no canvas is open).
3. Select the brush tool you want to paint with (pencil, watercolor, brush, etc.).

### Step 2: Connect Colorink
1. Open Colorink → **Settings → Sync**.
2. Set the sync target to **SAI2** (or leave **Auto Detect**).
3. Colorink scans the known version signatures in the background, finds the `sai2.exe` process, and the status turns green (**Connected**) quickly.
4. Adjust any color in Colorink and the SAI 2 brush color and wheel update live.

### Foreground / Background Slots and SAI2's `X` Swap

SAI2 uses a swap model: the brush always uses the physical main slot, and pressing `X` swaps main and sub as a whole. Colorink keeps a virtual mapping on top:

| Colorink | SAI2 physical slot | Meaning |
| :--- | :--- | :--- |
| Active slot (fg or bg) | main | The brush uses this color immediately |
| The other slot | sub | Parked for later and restored as-is when you switch back |

- **Click the other swatch in Colorink**: Colorink writes that swatch's color to SAI2's main slot and parks the previous color in sub, so the newly activated color can be painted with right away; SAI2 also leaves transparent mode (both slots become opaque).
- **Press `X` in SAI2**: when Colorink detects the main / sub swap, it only moves the "active slot" border to the other side — **the two swatch colors do not swap** — matching the CSP / UDM / PhotoCraft interaction; the external swap is not written back as a second swap.
- **Native transparent**: Colorink's transparent capsule and SAI2's transparent state stay in two-way sync (slot alpha byte + picker alpha float). Selecting transparent in Colorink, cancelling it in SAI2, or switching slots on either side all clear the stale transparent highlight.

### SAI2 Panel Mode (`Settings → Sync → SAI2 Panel Mode`)

When writing a color, Colorink syncs it into SAI's own color panel state **without injecting simulated clicks**. **What follows**: the color ring and inner square, ring marker, square picker dot, all six slider track gradients, numeric readouts, and the slider thumb triangles (synced directly on verified 64-bit `-iu-rabc` builds). Numeric readouts and thumbs begin following once SAI's panel mode is confirmed, so unresolved `auto` detection never overwrites the existing readouts.

| Option | Behavior |
| :--- | :--- |
| **auto (default, recommended)** | Uses SAI's own slider labels, picker position and numeric readouts. Switching wheels in Colorink leaves SAI's mode unchanged. If a color such as gray fits multiple modes, Colorink keeps the last confirmed mode when compatible. |
| **vhsv / hsv / hsl** | Select the mode used by SAI manually. This is useful if you always use the same mode. |

> [!TIP] If the marker stays still on first connection
> Brush colors still sync while Colorink identifies the mode. If the possible modes place the marker in different positions, Colorink leaves it in place. Pick a midtone with some saturation in SAI. Colorink checks the mode again the next time you send a color.

### SAI2 Full UI Refresh

- **Palette swatches** update immediately through a targeted repaint.
- **Brush previews** require simulated clicks on the preview strip. Colorink checks the brush settings panel, the strip's position and frame, and the displayed color or stroke. It rechecks the layout before each click cycle. If the preview is hidden or cannot be identified, Colorink skips the click and retries later. Brush color sync continues.

---

## 3. UDM PAINT Dual-Slot & Transparent Sync

UDM PAINT (Chinese-market release; process names `UDMPaintPro.exe` or `UDMPaintEX.exe`; supports **2.x–4.x Pro / EX**):

1. Launch UDM PAINT and open or create a canvas.
2. Open Colorink **Settings → Sync** and set the sync target to **UDM Paint** (or keep **Auto Detect**).
3. Once connected, you get full two-way sync:
   - **Dynamic PE layout resolution**: analyzes the target executable's PE `.text` code section to locate the `ColorManager` pointer and color-slot stride, covering 2.x / 3.x / 4.x Pro / EX builds; falls back to the built-in 4.0 Pro / EX profile only when signature scanning is unavailable;
   - **Independent main / sub slots**: reads and writes foreground and background together, and follows `X` active-slot swaps in UDM by moving Colorink's active-slot highlight;
   - **Native transparent sync**: click Colorink's transparent capsule (checkerboard icon) and UDM switches to its transparent eraser immediately;
   - **Source-space float encoding**: encodes from the source color space to avoid hue drift from RGB round trips.

---

## 4. Troubleshooting

### Status stays "Not Connected"?
- **Is a canvas open?**: make sure a drawing document is open.
- **Matching privileges**: if you ran SAI2 or UDM PAINT as administrator, Windows blocks a standard-privilege Colorink from reading its memory. Run both at the same privilege level (standard user recommended).
- **Check the program architecture**: both 64-bit and 32-bit SAI 2 builds are supported (2020–2026).
- **Read the diagnostic reason**: click **Copy Diagnostics** at the top right of the Sync page; the `reason` field points at the cause:
  - `not_running`: target app not running or no canvas opened yet;
  - `access_denied`: privilege mismatch;
  - `no_signature`: this SAI build is not in the signature catalog — try selecting a manual SAI2 version or report it for support;
  - `write_verify_failed`: another helper tool interfered with the write.
