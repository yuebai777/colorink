# Palette, Color Spaces, Color Mixer & Harmony

Colorink's color engine is crafted for illustration and concept art: **5 color-space modules**, **dual Color Wheel & Circulant LAB views**, **five harmony systems**, plus the **SAI-style Intermediate Color Mixer**, **Crescent New/Old Color Compare**, **Cross-Space SV Lock**, and **Inline Color Value Readout**.

![Colorink Five Color Modules & Circulant LAB Harmony](/shots/color-engine.webp)

---

## 1. Five Color-Space Modules & Top Module Tab Bar

Switch seamlessly between 5 mathematical color models using the customizable **PickerTabBar** (drag to reorder or scroll to cycle):

| Module | Color Model | Strengths & Best Use |
| :--- | :--- | :--- |
| **HSV (default)** | Hue–Saturation–Value | Classic digital-painting space with a standard square picking area inside the hue ring. |
| **VHSV** | Perceptual Saturation–Value | Visually corrected saturation & value transitions, smoother in darks and high-chroma tones. |
| **HLS** | Hue–Lightness–Saturation | Double-cone model placing pure white and black at opposite vertices with vivid saturation in between. |
| **RGB** | Red–Green–Blue Slice | Orthogonal cross-sections of the RGB cube for direct channel balancing. |
| **LCH (OKLCh)** | Perceptual Lightness–Chroma–Hue | Modern perceptually uniform OKLCh space aligning lightness and chroma with human vision. |

> [!TIP] Tear-Off Wheel & LAB Windows
> Customize visible module tabs under **Settings → Color Wheel**. Any Wheel or LAB view can also be torn off into its own always-on-top floating window.

---

## 2. Dual Views: Color Wheel & Circulant LAB Palette

Move fluidly between classic color wheels and high-precision LAB / OKLab palettes:

- **Hover hotkey (recommended)**: hover over the palette and tap **`Space`**;
- **Global hotkey**: press **`Ctrl + Alt + L`** anywhere;
- **Floating vector button**: click the crisp vector toggle icon in the bottom-right corner;
- **Customization**: choose **Circulant Disc** or **Square Slice**, enable **horizontal ring mirroring**, toggle the **vertical lightness gamut bar**, toggle the **checkerboard underlay**, or switch to **Ringless minimal slice mode**.

---

## 3. Five Harmony Systems

With harmony enabled on the LAB palette, classic color-theory skeletons appear interactively:

| Harmony Mode | Relationship & Usage Tips |
| :--- | :--- |
| **Complementary** | 180° opposite hues — crisp warm/cool focal contrast. |
| **Split-Complementary** | Y-shaped base plus two hues flanking its complement — layered and lively. |
| **Analogous** | Neighboring hues for unified lighting moods and atmospheric palettes. |
| **Triadic** | 120° equilateral trio — energetic yet balanced color harmony. |
| **Rectangle** | 90° four-color formation providing two complementary pairs for complex scenes. |

### Precision Interactions
- **Click sub-points to pick**: tap any harmony marker to promote it to the foreground slot without disturbing the skeleton;
- **Inverse-kinematic dragging**: drag any sub-point to rotate or scale the entire harmony group smoothly;
- **5px stylus anti-jitter & gamut snapping**: prevents pen taps from drifting and snaps out-of-gamut drags cleanly onto the sRGB boundary.

---

## 4. SAI-Style Color Mixer · Crescent Compare · SV Lock

![SAI Intermediate Color Mixer, Crescent Compare & SV Lock](/shots/mixer-compare-svlock.webp)

### SAI-Style Intermediate Color Mixer
- **Paint-bucket endpoint fill**: left-click left/right endpoint swatches (cursor turns into a bucket) to pour the current foreground color;
- **Live eyedropper sampling**: click or drag across the center mixing bar to sample intermediate tones with an active ring indicator;
- **4 perceptual spaces**: interpolate in **`sRGB`**, **`OKLab`**, **`LAB`**, or **`OKLCh`** (`OKLab` / `OKLCh` stay clean and luminous without muddy midtones);
- **Smooth gradient or discrete steps**: up to **20 rows**, toggle smooth gradient vs. **2–32 discrete stepped swatches**, fully dockable, tabbable, and floatable.

### Crescent New/Old Color Compare & One-Click Revert
- Whenever you tune the active color slot, the previous color glides smoothly out of the lower-right rim of the foreground swatch as a **seamless ~30% crescent**;
- Hover the crescent to reveal the adaptive-contrast revert icon, and **left-click to restore the exact pre-edit source-space color**;
- Automatically collapses when eyedropping, syncing from external apps, or switching to transparent color; synced across main and floating swatches.

### Saturation / Value Lock (SV Lock) & Cross-Space Projection
- Toggle **SV Lock** (lock button on the wheel or in Settings) to anchor visual lightness and saturation/chroma in **`OKLCh`**, **`CIE LCh`**, **`HSV`**, **`VHSV`**, or **`HSL`**;
- Sweep hues freely around the ring or hue slider without breaking your painting's value hierarchy — wide-gamut targets are preserved so passing through narrow-gamut hues never permanently desaturates your anchor;
- Adjusting saturation or chroma in any other color space automatically solves and projects against the locked lightness anchor.

---

## 5. Inline Color Value Readout & Dual Swatches

- **Inline Color Value Readout**: embedded directly below the wheel, LAB view, and floating wheels. **Left-click** to cycle `RGB / HSV / HLS / LAB / OKLab / OKLCh / HEX`, or **right-click** to pick a format / copy without stealing keyboard focus;
- **Foreground / Background Swatches**: click to switch active slot; right-click for instant multi-format copy;
- **Transparent Capsule (checkerboard)**: switches to transparent color for CSP & UDM transparent-eraser mode.
