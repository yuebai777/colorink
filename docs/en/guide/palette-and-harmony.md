# Color Wheels, Spaces, Mixer & LAB Harmony

Colorink's floating-point color engine brings together **5 color wheel modules**, **LAB and OKLab discs**, **5 harmony skeletons**, the **SAI-style Color Mixer**, **Crescent & Ringless Angled Color Compare**, **Sun lock**, and an **inline color readout**.

![Colorink 5 Color Modules & Circulant LAB Harmony Disc](/shots/color-engine.webp)

---

## 1. Five Color Modules & Module Tab Bar

Switch modules from the top **PickerTabBar** via click, drag-to-reorder, or scroll wheel:

| Module | Color Model | Best For |
| :--- | :--- | :--- |
| **HSV (Default)** | Hue · Saturation · Value | Classic digital-painting wheel with standard square picker. |
| **VHSV** | Perceptual Saturation · Value | Visually smoothed saturation and dark-value falloff. |
| **HLS** | Hue · Lightness · Saturation | Bi-cone model with pure white at top, pure black at bottom, and full chroma at midpoint. |
| **RGB** | Red · Green · Blue Slice | Orthogonal RGB cube cross-section for direct channel control. |
| **LCH (OKLCh)** | Perceptual Lightness · Chroma · Hue | Modern perceptually uniform space — ideal for disciplined concept-art palettes. |

All five wheels place the same colors at the same positions on the ring, with bright yellow at the top. The OKLCh wheel converts the ring position to its own hue angle. Check the preview swatch for the selected color at the current lightness and chroma.

### If the picker lags while dragging

Open **Settings → Interface → Color picker rendering**. The default **Automatic (recommended)** mode benchmarks simple gradients, complex color conversions and discs separately in the background. Timing includes transferring the image back to the interface. Different picker types and sizes can use different engines at the same time. If the GPU stays significantly slower than the CPU for several frames, affected pickers temporarily use the CPU and try again later. Check the status below the menu for the result.

- Try **GPU acceleration** for large pickers or multiple linked panels. This requires Direct3D 11 hardware and drivers. If initialization or rendering fails, Colorink switches to the CPU.
- Try **CPU compatibility mode** if your painting app is already using most of the GPU, or if you notice stuttering or display issues.

Changes apply the next time a gradient is rendered. After a device failure, Colorink retries a limited number of times during subsequent draws and checks again after the system wakes. **CPU compatibility mode** disables GPU detection.

This setting also applies to floating pickers and Lab and OKLab panels. Disc gradients, picking, indicators and harmony points share the same gamut boundary at the current lightness. Switching engines preserves the selected color.

> [!TIP] Customize tabs and create a floating picker
> In the main window, open **Edit workspace → Modules** and click the adjustment icon at the bottom right of a wheel card. Choose **Global options → Modules shown as tabs**. Drag tabs to reorder them or scroll to switch tabs.
>
> To put a picker beside the canvas, choose **Edit workspace → Modules → ＋ New floating window** in the main window. In the new editor, click an available wheel, LAB view, or OKLab view, or drag it into the empty window. A gray lock means the module is in use. Dropping it outside cancels the drag.

---

## 2. Color wheels and LAB / OKLab discs

- **Main window:** When the wheel and LAB view are both enabled and ungrouped, use the switch in the main picker. If it’s hidden, open a wheel card’s properties in the main window and check **Global options → Show wheel / LAB switch**. The global shortcut `Ctrl + Shift + 7` affects only the main picker.
- **Switch between LAB and OKLab or compare them:** New installations start with OKLab. Add **LAB view** under **Edit workspace → Modules → Pickers** to switch between the two views using tabs. To see both, drag a view’s grip or card to the bottom edge of **History** or an edge of the picker. Drag the docked view back to the top tab strip to merge it into the picker. See [Docking and face groups](/en/guide/floating-and-layout).
- **Floating windows:** A floating wheel no longer has a built-in LAB mode. Open **Modules → Pickers** in that window and add **LAB view** or **OKLab view** separately. Flipping the main picker leaves floating windows unchanged.
- **Grouped pickers:** In either window, place the wheel and view on opposite faces of one group. Click **⇄** next to the workspace icon at the top left to flip the whole group. Once grouped, the main picker uses the group button instead of its own switch.
- **Local shortcut:** Assign a key under **Settings → Hotkeys → Flip group**. Over a group member, it flips only that group. Over the ungrouped main picker, it switches between the wheel and LAB. The default `Space` shortcut cycles tabs.
- **Layout Options**: Switch between **Circulant Disc** and **Square** shapes, horizontal mirror, independent vertical lightness gamut bar, subtle checkerboard backdrop, or **Ringless Mode** (hides the outer ring to maximize the color slice).

---

## 3. Five Color Harmony Modes

Enable harmony on the LAB disc to display live color-theory skeletons:

| Mode | Relationship & Use Case |
| :--- | :--- |
| **Complementary** | 180° opposing hues for strong warm-vs-cool focal contrast. |
| **Split-Complementary** | Y-shaped triad flanking the complement — vibrant yet easier to balance. |
| **Analogous** | Neighboring hues for cohesive lighting and atmospheric unity. |
| **Triadic** | 120° equilateral triangle for lively, balanced multi-color compositions. |
| **Rectangle** | 90° four-color square (Procreate style) for complex character & scene palettes. |

### Precision Harmony Interaction
- **Click any secondary node** to promote it to Foreground without shifting the harmony layout;
- **Drag any secondary node** to inverse-solve and rotate/scale the whole skeleton smoothly;
- **5px Stylus Anti-Jitter & Gamut Boundary Snapping**: Prevents micro-drifts on pen taps and slides cleanly along the valid sRGB boundary when dragged past gamut limits.

---

## 4. SAI-Style Color Mixer · Color Compare · Sun lock

![SAI Color Mixer, Crescent Compare & Sun lock](/shots/mixer-compare-svlock.webp)

### SAI-Style Intermediate Color Mixer
- **Paint-Bucket Endpoints**: Click either end swatch (hover shows a paint-bucket cursor) to pour your active Foreground color into that endpoint;
- **Eyedropper Center Strip**: Click or drag along the center bar (eyedropper cursor) to sample intermediate tones live with a ring indicator;
- **4 Interpolation Spaces**: Choose **`sRGB` / `OKLab` / `LAB` / `OKLCh`** — `OKLab` and `OKLCh` keep mid-tones clean and luminous instead of muddy gray;
- **Smooth & Stepped Modes**: Up to **20 rows**, toggle continuous gradients or **2–32 discrete color bands**, fully integrated with tabs and floating windows.

### New vs. Previous Color Compare & One-Click Revert
- **Wheel Mode (Crescent Compare)**: Editing a color slides out a seamless **30% crescent swatch** of the original color from the bottom-right edge of the Foreground circle;
- **Ringless Mode (Angled Split Compare)**: In Ringless mode, the rectangular Foreground swatch displays a crisp **diagonal split** comparing previous vs. current color;
- **Exact One-Click Revert**: Hover the previous-color zone to reveal the high-contrast `↺` revert icon and click to restore the exact prior source-space anchor color. Automatically dismisses on eyedropper pick, external app sync, or transparent toggle.

### Sun lock

Click the sun on the wheel or swatch bar, then drag the hue ring or hue slider. Sun lock keeps brightness and vividness as steady as possible. Click the sun again to turn it off.

With Sun lock off, each color space follows its native hue rule: dragging the OKLCh ring or hue slider keeps both L and C fixed (clamping cleanly to the sRGB boundary on narrow-gamut hues and restoring C when sweeping back within the drag), while HSV / VHSV / HSL follow their native coordinates. The OKLCh C slider clips out-of-gamut chroma by default so the full track spans the reachable range (while the readout still shows absolute C); you can toggle **Clip out-of-gamut chroma** under **Edit workspace → Modules → OKLCh sliders** to show the full absolute range with a gray out-of-gamut overlay instead.

In **Edit workspace → Modules**, click the adjustment icon on any wheel card or the swatch bar card. Choose **Sun lock mode** below the preview or under **Layout → Picking assists**. All wheels and the swatch bar share this setting. Changing the mode or hiding the button leaves the lock in its current state.

- **OKLCh** holds OKLab lightness L and aims to keep chroma C.
- **CIELAB** holds CIELAB lightness `L*` and aims to keep chroma `C*`. Earlier versions called this mode **CIE LCh**, which expresses CIELAB `a*` and `b*` as chroma and hue angle.

If the target chroma is outside sRGB at the locked lightness, chroma drops temporarily and recovers when you return. Picking inside the wheel sets a new lock target. Older settings and workspace presets that used HSV, VHSV or HSL locks now use OKLCh. Their wheels and sliders remain available.

When you adjust saturation or chroma separately, Sun lock keeps lightness steady.

---

## 5. Inline Color Readout & Dual Swatches

In **Edit workspace → Modules**, click the adjustment icon on a wheel card. Use the preview to show or hide that wheel’s swatches, previous-color comparison, Sun lock button, and color readout. Keep the swatches visible to see the previous color. Each wheel saves these choices independently and keeps them when moved to another window.

- **ColorValueReadout**: Embedded directly beneath the wheel, LAB view, and floating panes — **left-click** to cycle `RGB / HSV / HLS / LAB / OKLab / OKLCh / HEX`, **right-click** to select a format or **copy without stealing focus**;
- **Foreground / Background Dual Slots**: Click to select the active slot; right-click for multi-format copy;
- Click the **checkerboard** to erase with your current brush. Photoshop and PhotoCraft use the brush's **Clear** mode. CSP, SAI2, and UDM PAINT use native transparency. Click again or pick a color to resume painting.
