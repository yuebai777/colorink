# Freeform Panels, Translucent Floating & Theme Customization

Colorink provides a deeply modular desktop workspace: **drag-to-reorder panels**, **tab stacking**, **tear-off floating wheels & panels**, **0%–100% translucent canvas overlays**, **CSP-style pen-tip popup**, **eyedropper-sampled custom skins**, and a **10-category settings center**.

![Colorink 0%–100% Translucent Floating & Detached Panels](/shots/floating-translucent.webp)

---

## 1. Modular Panels, Tear-Off Wheels & 4-Edge Docking

Every slider group (RGB, HSV, VHSV, HSL, LAB, OKLab, OKLCh), the **SAI Color Mixer**, **Color History**, and even the **Color Wheel / LAB Views themselves** run on Colorink's modular panel system:

- **Live translucent drag preview**: enable panel grips to reorder or tear panels off — a translucent live preview follows your pointer, and smooth landing animations settle docked panels into place;
- **Tear-off Wheel & LAB windows + 4-edge docking**: detach your current wheel or LAB pane as a standalone pinned window (with per-window swatch/button toggles), or dock panels onto any of the 4 edges around the main picker;
- **Tab stacking (Tabs mode)**: collapse slider groups into compact top tabs with anti-jump memory and global tab-cycling hotkeys (`toggleWheelTabGlobalKey` / `toggleSliderTabGlobalKey`);
- **Fully independent floaters**: 8-way resizing, always-on-top pin, per-floater toggle hotkeys, double-click title bar to snap back to the original slot, and full geometry persistence across restarts.

---

## 2. Stepless 0%–100% Translucent Floating

Adjust **Settings → Interface → Background Opacity**:
- **Live preview**: window backdrop, frame, and title bar fade together smoothly so your canvas stays visible underneath;
- **0% invisible chrome mode**: at `0%`, only the pure wheel, swatches, and sliders float directly over your painting;
- **100% pure color fidelity**: color wheels, LAB planes, slider gradients, and swatches never become translucent — picked colors are never tinted by artwork beneath;
- **Still draggable**: transparent background areas remain draggable without passing accidental clicks to the canvas.

---

## 3. CSP-Style Pen-Tip Popup & Menu Auto-Hide

- **Temporary Pen-Tip Popup**: bind a popup hotkey (`popupMainWindowKey` or per-floater `popup_key`) to summon the window centered right at your cursor — **click anywhere outside to auto-hide and snap back**;
- **Single-press follow-mouse (`Ctrl + Alt + J`)**: summon and move Colorink to your cursor in a single press, even if hidden;
- **Auto-hide on painting app menus (`hideOnPopupMenu`)**: enable under **Settings → Window** so Colorink temporarily steps aside whenever Photoshop / CSP / SAI2 opens a top menu or right-click dropdown;
- **No-Focus Mode & Title Bar Toggle**: `WS_EX_NOACTIVATE` keeps your painting app's shortcuts active; press **`Ctrl + Alt + K`** to hide/show the title bar instantly.

---

## 4. Adaptive Skins & 10-Category Control Center

![Colorink 4 Themes, Eyedropper Skin & 10-Category Settings Window](/shots/themes-and-settings.webp)

- **Classic themes + Eyedropper custom skin**: choose **Black / Gray / White / Auto-match**, or use the **Screen Eyedropper** to sample your Photoshop, CSP, or SAI2 UI colors — powered by a unified contrast-derivation engine so labels and tracks always stay crisp;
- **4 slider & border themes**: mix and match **Default / CSP / SAI / PS** slider handles and window frames;
- **10-Category Settings Center**: neatly structured into Hotkeys, Interface, Window, Picker, Color Wheel, LAB, Sliders, Panels, Grayscale Filter, Sync, and System — with 46+ bilingual tooltips and an integrated Sponsor Hall.
