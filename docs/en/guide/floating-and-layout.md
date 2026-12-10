# Floating Panels, Translucency & Per-App Skins

Colorink offers a modular desktop workspace that adapts to your screen and painting habits — from **drag-to-reorder panels**, **one-click title-bar grip toggle**, **0%–100% translucent floating**, and **CSP-style pen-tip popups**, to **per-app automatic appearance overrides** and a **frozen full-screen magnifier theme point picker**.

![Colorink 0%–100% Translucent Floating & Independent Tear-Off Panels](/shots/floating-translucent.webp)

---

## 1. Modular Panels, Quick Grip Toggle & Layout Memory

Every slider group (RGB, HSV, VHSV, HSL, LAB, OKLab, OKLCh), the **SAI Color Mixer**, **Color History**, and even **Color Wheel / LAB views** run on Colorink's modular panel engine:

- **One-Click Title-Bar Grip Toggle**: Use the grip toggle button in the top-left title bar to show drag handles when rearranging and hide them immediately when painting;
- **Live Translucent Tear-Off Preview**: Dragging any module renders a live translucent preview card under your cursor, with smooth landing transitions when docking back;
- **4-Edge Docking & Independent Floating Wheels**: Tear off wheels, LAB views, or sliders into independent pinned windows with 8-way resize, pin toggle, and dedicated hotkeys; dock panels onto any of the four edges around the picker or stack them as center tabs;
- **Layout & Hidden-Slot Preservation**: Enable tabbed sliders to save vertical space. Toggling a slider group or mixer off and back on **preserves its exact slot in your custom stacked or tabbed layout**, automatically resizing window height; saving settings in the non-modal Settings window never clobbers live layout or history updates.

---

## 2. Translucent Canvas Floating (0% – 100%)

Drag **Background Opacity** in **Settings → Interface**:
- **Stepless Live Preview**: Window chrome, borders, and title bar fade smoothly so your line art and canvas remain visible underneath;
- **0% Invisible Chrome Mode**: At `0%`, only the pure color wheel, sliders, and swatches float over your artwork;
- **100% Pure Opaque Color Controls**: Color wheels, LAB planes, slider tracks, and swatches stay completely opaque so sampled colors are never tinted by background art;
- **Still Draggable**: Even at 0% chrome opacity, empty frame areas remain draggable without passing clicks through unexpectedly.

---

## 3. Pen-Tip Popup & Menu Auto-Hide

- **CSP-Style Pen-Tip Popup**: Bind a temporary popup hotkey for the main window or any floating panel under **Settings → Hotkeys**. Press to summon centered at your pen tip; **click outside onto your canvas to auto-hide** and snap back;
- **Single-Press Follow Mouse (`Ctrl + Alt + J`)**: Summons and moves Colorink straight to your cursor in one press even if hidden;
- **Auto-Hide on App Menus (`hideOnPopupMenu`)**: Enable in **Settings → Window** so Colorink automatically steps aside whenever Photoshop, CSP, PhotoCraft, or SAI2 opens a top or right-click dropdown menu, then reappears once closed;
- **No-Focus Mode & Title Bar Toggle**: Enabled by default (`WS_EX_NOACTIVATE`) so painting hotkeys never lose focus; press **`Ctrl + Alt + K`** to hide or show the title bar.

---

## 4. Per-App Appearance Overrides & Frozen Magnifier Point Picker

If you jump between dark Photoshop, light-gray SAI2, and charcoal CSP, Colorink can match each studio automatically:

![Per-App Automatic Appearance Overrides & Full-Screen Magnifier Theme Point Picker](/shots/per-app-appearance.webp)

- **Per-App Appearance Overrides**: Enable **Per-App Appearance** in **Settings → Interface** to configure independent themes, slider styles, border styles, and sampled screen points for **CSP, Photoshop, SAI2, UDM PAINT, and PhotoCraft**;
  - Switching foreground painting apps switches Colorink's appearance automatically;
  - Switching the editing target inside Settings gives an **instant live preview** on the main window, then restores foreground tracking as soon as Settings closes.
- **Frozen Full-Screen Magnifier Theme Point Picker**: When using the **Sampled (Custom)** theme, clicking pick freezes all monitors at native DPI and opens a guided pixel-grid loupe:
  - **Scroll wheel** to zoom, **arrow keys** to nudge 1 pixel at a time, **Left Click** to confirm, **Right Click / `Esc`** or window switch to cancel;
  - Previously saved coordinates are pinned visibly on screen, and you can re-sync your custom skin from saved coordinates with one click whenever your painting app changes theme.

---

## 5. Studio Skins & 10-Category Control Center

![4 Built-In Skins, Eyedropper Theme & 10-Category Settings](/shots/themes-and-settings.webp)

- **Built-In Skins & Auto-Match**: Choose **Black / Gray / White / Auto-Match (detects CSP & PhotoCraft light/dark themes) / Sampled**, backed by a unified contrast derivation engine so text and tracks stay crisp on any surface;
- **4 Slider & Border Styles**: Mix or pair **Default / CSP / SAI / PS** handles and borders;
- **10 Organized Settings Categories**: `Hotkeys / Interface / Window / Wheel / LAB / Sliders / Panels / Grayscale / Sync / System`, complete with bilingual tooltips and an integrated Sponsors Hall.
