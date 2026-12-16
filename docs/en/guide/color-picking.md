# Global Color Picking & Pixel Magnifier

Colorink includes a native-DPI full-screen pixel magnifier, multi-pixel average sampling, a focusless shortcut HUD, and a persistent color history panel supporting **SAI2-style Record on Stroke**.

![Colorink Full-Screen Pixel Magnifier, 3×3 Averaging & Shortcut HUD](/shots/magnifier-picking.webp)

---

## 1. Summoning the Magnifier

Press **`Ctrl + Shift + 1`** anywhere (customizable to mouse side buttons or stylus keys):
- Captures the screen off-screen instantaneously and opens a crisp pixel grid around your cursor;
- Automatically repositions its readout panel away from your cursor, showing the **live color dot**, **zoom factor**, **sampling size (`1×1 / 3×3 / 5×5`)**, **HEX**, and **RGB** values;
- **Zero Self-Interference**: Colorink excludes its own windows and cursor shadows during capture;
- **Instant First-Stroke Accuracy**: Immediately wakes the sync bridge and flushes to your painting app while waiting for physical button release before returning focus, eliminating color lag and swallowed first clicks.

---

## 2. Magnifier Gestures & Controls

A focusless **Shortcut Hint HUD** appears in the bottom-left corner while picking (press `H` anytime to toggle):

| Key / Gesture | Action | Details |
| :--- | :--- | :--- |
| **Mouse Wheel** | **Zoom (`2×` – `20×`)** | Adjust pixel magnification live (configure default zoom in Settings). |
| **`1` / `2` / `3` or `R`** | **Multi-Pixel Averaging** | Switch between **`1×1`**, **`3×3`** (9-pixel avg), and **`5×5`** (25-pixel avg) — ideal for textured references or noisy paintings. |
| **`Ctrl + Left Click`** | **Rapid Multi-Pick** | Hold `Ctrl` and click multiple points to push colors straight into your history grid; release `Ctrl` to finish. |
| **`Alt` (Hold)** | **Freeze Frame** | Temporarily freeze the sampled frame — great for paused video or hover-only UI elements. |
| **`Shift` (Hold)** | **Axis Lock** | Constrain cursor movement to a strict horizontal or vertical line along gradients. |
| **`Space` (Hold)** | **Hide Crosshair** | Temporarily hide the center crosshair and sampling outline to inspect raw pixels. |
| **`H`** | **Toggle Shortcut HUD** | Show or hide the shortcut reminder overlay (remembered automatically). |
| **Left Click** | **Confirm Pick** | Apply the sampled color and sync immediately to your active painting app. |
| **Right Click / `Esc`** | **Cancel** | Exit without modifying your current color. |

> [!TIP] Mixed-DPI Multi-Monitor Accuracy
> Whether your displays run at 100%, 125%, 150%, or 200% Windows scaling, the magnifier samples exact native physical pixels on whichever monitor your cursor is on.

---

## 3. Color History & Record on Stroke

The history grid records colors sampled from the screen as well as colors synced back from your painting software:

![SAI2-Style Stroke-Committed History](/shots/stroke-history-grips.webp)

- **SAI2-Style Record on Stroke (Recommended)**: Open **Edit workspace → Modules**, click the adjustment icon in the lower-right corner of the **History** card, and enable **Record after brush stroke**. Exploring shades on the wheel or clicking older history swatches will no longer clutter the grid — a color is only committed to history when you actually lay down a brush stroke on your canvas (with Wintab fallback and anti-accidental-click filtering).
- **Click or Click-Drag Scrubbing**: Click any swatch to select it, or **press and drag across the grid** to preview and pick continuously.
- **Right-Click Quick Copy**: Copy `HEX` (`#RRGGBB`) or `RGB` (`rgb(r, g, b)`) straight from any swatch.
- **Auto-Deduplication**: Re-picking an existing swatch promotes it cleanly to the first slot.
- **Grid size**: Click the adjustment icon on the **History** card or the gear on the panel grip to set the number of columns and rows.
- **Separate history palette**: If **History** is visible in the main window, turn it off in **Modules** first. Choose **Edit workspace → Modules → ＋ New floating window**. In the new editor, click **History** or drag its card into the empty window. If the card is gray and locked, remove the module from the window using it first. Dropping the card outside the window cancels the drag.
