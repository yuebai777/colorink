# Global Color Picking & Magnifier Guide

Colorink ships with a high-precision full-screen pixel magnifier, multi-pixel average sampling, a focusless shortcut hint HUD, and a persistent color history grid.

![Colorink Full-Screen Pixel Magnifier, 3×3 Multi-Pixel Sampling & Shortcut HUD](/shots/magnifier-picking.webp)

---

## 1. Summoning the Full-Screen Magnifier

Press the global hotkey **`Ctrl + Alt + Q`** (remappable to mouse side buttons or stylus keys in Settings):
- The screen freezes off-screen with zero self-interference (Colorink's own window and cursor shadows never enter the capture);
- The magnifier dynamically dodges your cursor, displaying the **sampled color preview**, **zoom factor**, **sampling grid (`1×1 / 3×3 / 5×5`)**, **HEX code**, and **RGB values** in real time;
- **Instant stroke sync**: confirming a pick immediately flushes the color to your painting app while preserving WinTab pen pressure.

---

## 2. Picking View Gestures & Shortcuts

While picking, a focusless **Shortcut Hint HUD** appears at the bottom left (press `H` to toggle):

| Key / Gesture | Action | Details & Use Cases |
| :--- | :--- | :--- |
| **Mouse wheel** | **Adjust zoom (2×–20×)** | Scale the magnified pixel grid smoothly in real time (configure default zoom in Settings → Color Picker). |
| **`1` / `2` / `3` or `R`** | **Multi-pixel average sampling** | Switch between **`1×1`**, **`3×3`**, and **`5×5`** averaged sampling grids — ideal for painterly textures and noisy reference photos. |
| **`Ctrl + Left Click`** | **Continuous multi-pick** | Hold `Ctrl` to pick multiple colors straight into your History palette; release `Ctrl` to exit. |
| **`Alt` (hold)** | **Freeze frame** | Freeze the sampling buffer to capture video frames, animations, or transient hover states. |
| **`Shift` (hold)** | **Lock horizontal / vertical axis** | Constrain cursor movement to a straight horizontal or vertical line for clean gradient sampling. |
| **`Space` (hold)** | **Hide crosshair** | Temporarily hide the center crosshair and sampling dashed box to inspect the raw pixel cleanly. |
| **`H`** | **Toggle shortcut HUD** | Show or hide the on-screen shortcut hint overlay (state persisted). |
| **Left click** | **Confirm pick** | Pick the sampled color and sync immediately to your painting app. |
| **Right click / `Esc`** | **Cancel** | Exit without modifying the current color. |

> [!TIP] Multi-Monitor & Mixed-DPI Native Precision
> Roam freely across any number of monitors with mixed resolutions and Windows scaling factors (100% / 125% / 150% / 200%) — Colorink always samples exact physical pixels.

---

## 3. Color History Panel

- **Click or drag-scrub selection**: click any swatch to reuse it, or **hold left-click and drag across swatches** to preview and pick continuously;
- **Right-click quick copy**: copy `HEX` (`#RRGGBB`) or `RGB` (`rgb(r, g, b)`) directly;
- **Auto-dedupe & promote**: picking an existing color promotes it to the first slot; colors picked inside synced painting apps are recorded too;
- **Floating & customizable**: double-click the grip to float as an independent panel, and configure columns, rows, and swatch size under **Settings → Color Picker**.
