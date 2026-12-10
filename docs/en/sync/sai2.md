# PaintTool SAI 2 & UDM PAINT Sync Guide

Colorink provides a zero-plugin direct memory color engine for **PaintTool SAI 2** and **UDM PAINT (4.0 Pro / EX)** with smart wheel & swatch UI refresh.

![SAI2 Direct Memory Sync & UDM PAINT Dual-Slot Settings](/shots/sync-sai2-udm.webp)

---

## 1. Overview

- **Zero-Plugin Instant Brush Injection**: Writes directly to the active brush color data — works out of the box with no external extensions.
- **SAI2 Live Color Wheel & Gradient Refresh**: Mirrors updates into SAI2's color panel state so the **color wheel, hue/square markers, and all 6 slider track gradients** update smoothly alongside full swatch & brush-preview repaint — with **zero simulated clicks** (no wedge-shaped stroke artifacts).
- **UDM PAINT Full Dual-Slot & Transparent Sync**: Supports Foreground, Background, active slot tracking, and native Transparent Eraser two-way sync.

---

## 2. PaintTool SAI 2 Setup

### Step 1: Prepare SAI 2
1. Launch **64-bit PaintTool SAI 2** (2020 – 2026 builds supported).
2. **Open or create a canvas** (SAI 2 keeps its brush color engine asleep when no canvas is open).
3. Select any painting brush tool.

### Step 2: Connect Colorink
1. Open Colorink → **Settings → Sync**.
2. Select **SAI2** (or leave on **Auto Detect**).
3. Colorink automatically scans known signatures for `sai2.exe` and turns green (**Connected**).

### SAI2 Panel Mode (`Settings → Sync → SAI2 Panel Mode`)

Colorink updates SAI2's color wheel, markers, and slider track gradients. *(Slider thumb triangles and numeric labels on the right edge remain controlled by SAI's own UI state because Colorink deliberately avoids injecting synthetic mouse clicks.)*

| Option | Behavior |
| :--- | :--- |
| **auto (Default, Recommended)** | Automatically detects whether SAI is using **HSV**, **VHSV**, or **HSL** by reading SAI's slider labels (`V` / `L`), inverse-matching the active color slot, and inspecting numeric readouts (~2s adaptation on mode switch). |
| **vhsv / hsv / hsl** | Manual override for edge cases where SAI's current color stays on pure grayscale with no hue signal. |

> [!TIP] Exact Wheel Alignment
> Each SAI panel mode encodes its memory channels differently (HSL stores Lightness L; VHSV uses SAI's non-linear saturation curve). Matching the panel mode ensures pinpoint wheel marker accuracy immediately without restarting.

### Full UI Refresh (Always On Since v1.8.7)
- **Palette Swatch Repaint**: Sends a targeted Windows repaint to SAI2's color swatches so colors refresh immediately.
- **Brush Preview Refresh**: Keeps the brush preview strip current during long sessions and auto-recovers if the preview handle changes.

---

## 3. UDM PAINT (4.0 Pro / EX) Dual-Slot & Transparent Sync

For **UDM PAINT** (`UDMPaintPro.exe` / `UDMPaintEX.exe`):
1. Launch UDM PAINT and open or create a canvas.
2. Open **Settings → Sync** and select **UDM Paint** (or keep **Auto Detect**).
3. Once connected, you get full two-way sync:
   - **Independent Foreground & Background Slots**: Reads and writes both slots and follows `X` active-slot swaps automatically;
   - **Native Transparent Eraser**: Click Colorink's checkerboard capsule to toggle UDM's transparent swatch;
   - **Source-Space Float Encoding**: Avoids RGB round-trip hue drift.

---

## 4. Troubleshooting

### Stuck on "Not Connected"?
- **Canvas required**: Make sure at least one canvas document is open.
- **Matching privileges**: Run both SAI2 / UDM and Colorink at the same privilege level (standard user recommended for both).
- **64-bit build required**: Confirm your SAI2 build is 64-bit.
- **Check Diagnostics `reason`**: Click **Copy Diagnostics** in **Settings → Sync** to inspect the exact cause:
  - `not_running`: App closed or no canvas open;
  - `access_denied`: Privilege elevation mismatch;
  - `no_signature`: Unrecognized SAI2 build — try selecting a manual version or submit diagnostics for support;
  - `write_verify_failed`: Another utility interfered with the color write.
