# Workspace Editor, Floating Panels & Per-App Skins

Colorink offers a modular desktop workspace that adapts to your screen and painting habits — from the **visual workspace editor** with its module library, faces, layout and presets, to **drag-to-reorder panels**, **0%–100% translucent floating**, **CSP-style pen-tip popups**, **per-app automatic appearance overrides**, and a **frozen full-screen magnifier theme point picker**.

![Colorink 0%–100% Translucent Floating & Independent Floating Panels](/shots/floating-translucent.webp)

---

## 1. Edit Workspace: Modules, Faces, Layout & Presets

Click the **workspace icon** at the top left of the main window or choose **Edit workspace** from the system tray menu. Use the panel grips to move panels. To edit an existing floating window, click the **overlapping windows icon** in its upper-left corner.

The main window and each floating window keep separate edit histories. Use the buttons at the top of each editor or its shortcuts while it is active:

- Click **Undo** (`Ctrl+Z`) to go back one step. Click **Redo** (`Ctrl+Y`) to restore that step. Making a new change in the same window clears the steps you can redo.
- Click **Cancel** (`Esc`) to discard changes made since you opened the editor, or **Done** to keep them. Both close only that editor.

### Choose a module for a window or face

In both the main window and floating windows, **Modules → All** and **Faces → + Add module** list the same **17 modules**:

- **Pickers**: Five wheels (HSV, VHSV, HLS, RGB, and LCH), plus **LAB view** and **OKLab view**.
- **Sliders**: Seven slider groups (RGB, HSV, VHSV, HSL, LAB, OKLab, and OKLCh). To pick a color on a plane, choose **LAB view** or **OKLab view** under **Pickers**, not the corresponding sliders.
- **Tools**: History, Mixer, and Swatch bar.

### Switch between LAB and OKLab or show both

New installations start with **OKLab view** enabled. In **Edit workspace → Modules → Pickers**, click **＋** on **LAB view** to switch between the two views using the top tabs. Existing workspaces keep their tab settings. You can compare both views without opening a floating window.

1. **Dock a view separately.** Open **Edit workspace**. Drag the active LAB or OKLab view by its grip to the bottom edge of **History** or any edge of the picker. Release when the docking preview appears. You can also drag a view from **Modules → Pickers** or from the **Faces** panel on the right without switching tabs first.
2. **Show both views.** For example, docking OKLab below History removes it from the tab strip and lets you show LAB in the main picker above. If both views are on the back of the **Picker** group, flipping to the back shows them together.
3. **Merge the views.** Drag the docked view’s grip back to the tab strip at the top of the main picker to restore tab switching.

![LAB at the top of the main window and OKLab docked below History, with both views on the back of the Picker group in the Faces panel on the right](/shots/workspace-lab-dock.png)

**Compare views in a floating window.** Floating wheels no longer include a LAB mode or switch when you flip the main picker. In the floating window, open **Modules → Pickers** and add **LAB view** or **OKLab view** separately. To switch between a wheel and a view, put them on opposite faces of one group. To compare both views at once, add both and choose **Layout → Tile**.

### Use several wheels in one window

To compare three wheels, start with HSV in the main window. Under **Modules → Pickers**, drag RGB to the right edge of the picker and HLS to the left. You can drag checked cards directly. Picking a color on any wheel updates the others and the sliders.

- **Tile wheels for comparison**: Drag a wheel card from the library to an edge of the picker and release when the preview shows the desired position.
- **Switch between tabs**: In the main window or a floating window, drag a card to the center of a module and release when you see **Stack**. The two modules share that space. Other modules stay in place. To add a wheel to the main picker, drop it on the wheel or its tab strip.
- **Hide and restore tabs**: Click **−** on the current wheel in the main window or click its checked card again to hide that tab. If you assigned that specific wheel to a face, this also removes it from the group. Drag its card back onto the main tab strip to restore the tab. If the main wheel area is closed, click **＋** on a wheel card to reopen it.
- **Added**: All wheel tabs and separately docked wheels in the main window are checked. Click **＋** to add a tab. Clicking a checked card removes the wheel. Drag the card to place it alongside another wheel.
- **Global options**: A separately docked wheel or one borrowed by a floating window is unavailable in the main picker’s tab settings. Drag a docked wheel back onto the tab strip to restore it. A borrowed wheel keeps its original tab position. Remove it in the floating editor and click **Done** to release it.
- **Equal-width scaling**: Wheels shown side by side share equal column widths — dragging the window edge or changing the UI scale grows the main column and both side wheels together. Side-by-side slider groups are also equal-width by default; drag a divider if you prefer your own proportions.

**Customize one wheel.** Open **Edit workspace → Modules** and click the adjustment icon at the bottom right of the wheel’s card. Click an outlined element in the preview to show or hide the **foreground/background swatches**, **previous-color comparison**, **Sun lock button**, or **color readout**. Choose the wheel, not a window type. For example, hiding the readout on RGB leaves HSV unchanged. RGB keeps that choice when you move it to a floating window, dock it again, or restart Colorink.

![HLS, HSV and RGB in the main window beside the two-column library](/shots/workspace-wheels.png)

### Create and edit a floating window

1. **Create the window first.** In the main window, choose **Edit workspace → Modules → ＋ New floating window**. An empty floating window opens with its own editor.
2. **Add modules.** In the new editor’s **Modules** tab, click a module or drag it into the empty window. Release when the preview shows the right position. In a tiled window, clicking a card adds a row at the bottom. In a tabbed window, it adds a page after the current tab. To choose which modules to stack, drag the card to the center of the target module. **Dropping a module outside the window cancels the drag. It doesn’t create another window.**
3. **Arrange this window.** Use **Faces** to choose which modules switch together. In **Layout**, choose **Tile** or **Stack in tabs**, set panel spacing (0–30 px), and toggle **Always on top**. Click **Done** to keep the changes.
4. **Reopen the editor.** Click the **overlapping windows icon** in the upper-left corner of the floating window to return to its **Modules**, **Faces**, **Layout**, and **Presets** tabs. Use the group buttons next to the icon to flip groups without opening the editor.

![HLS and VHSV in one floating window, with HSV locked by the main window](/shots/workspace-float-wheels.png)

**Edit multiple windows at once.** The main window and each floating window have their own editors. Check the title to identify the target and drag the title to move an editor aside. Double-click the title to return the editor to its window. Finish editing your floating windows before applying a main workspace preset, which can replace the entire layout.

![The main window and the HLS window with their own face editors open](/shots/workspace-parallel.png)

**Why is a module gray?** Modules in use elsewhere stay listed, but you can’t add them. Their cards show a lock in **Modules**, and the **+ Add module** menu marks them **In use elsewhere**. Even if you add a module and immediately remove it, it stays locked in other windows until you finish editing the original window.

**Move a module to another window.** In the original window’s **Modules** tab, click a checked card (for example, **History**) to remove the module, then click **Done**. In the other window’s **Modules** tab, click **＋** on the same card. If a preset reports a module is in use, remove it and click **Done** in the original window before trying again.

All floating windows share a **preset library** separate from the main workspace library. In **Presets**, click **Save current window** and enter a name. To reuse it, select the preset in the target window and click **Apply**. Only that window takes on the saved module arrangement, element settings for its wheels, groups and active faces, spacing, tab layout, and always-on-top setting. You can also import, export, or delete floating window presets here.

### Arrange and flip groups

In **Faces**, choose a group or click **+ New group**. Click **+ Add module** on each face. Put modules on the same face to flip them together, or on opposite faces to switch between them.

- **Change the layout in the main window on the left.** Drag a panel by its grip to dock it elsewhere. It stays on the same face of the same group. For example, docking OKLab below History doesn’t put it in History’s group.
- **Change group membership in the Faces panel on the right.** Drag a module to reorder it on its face, move it to the opposite face, or drop it on either face of another group. Dragging between groups **moves the module rather than copying it**. Row numbers show the order on each face, not where modules dock in the main window.

**Each face remembers its selected tab.** This works in the main window and in independent floating windows. For example, if you stack HSV and RGB on the front, select RGB, then flip to OKLab on the back, flipping back brings you straight to RGB.

**Three wheels ⇄ three sets of sliders, one button.** Add the HSV, RGB, and VHSV wheels to the front of one group. Add the HSV, RGB, and VHSV sliders to the back. Click the group button once to replace all three wheels with sliders. Click again to bring the wheels back. To switch History and Mixer independently, put them in a second group. Each button flips just its own group. Ungrouped modules stay in place.

Modules marked **Already on this face** can’t be added again. If a module is on another face or in another group in this window, selecting it moves it from the position shown in the menu to the current face.

Older workspaces that use the shared **Color wheel** (`picker`) entry still work. **Faces** lists the wheels added to the main window, the current LAB or OKLab mode, and any separately docked views. You don’t need to recreate the group.

![Module order on the front and back faces and the result of flipping the group](/shots/workspace-flips.png)

![Two face groups in the same floating window, before and after switching](/shots/workspace-float.png)

- **Reorder groups.** Drag a group name to change its position. In the main window’s **Faces** panel, groups containing a wheel, LAB view, or OKLab view stay pinned at the top.
- **Preview or ungroup.** Click **Front** or **Back** to preview that face. Click a module to move it to the other face. Each module belongs to only one face of one group. Click **×** to ungroup one module or **Dissolve** to ungroup all members without removing them from the workspace.
- **Flip with a button.** By default, each group with modules on both faces gets one **⇄** button next to the workspace icon at the top left of the main window or floating window. In **Faces**, clear **Show button** for a group to hide its button. You can check it in advance, but the button appears only when both faces have modules.
- **Find a group in a narrow window.** Group numbers replace names as space gets tight. Hover to see the name and the face you’ll switch to. Buttons that don’t fit move into **••• (More groups)**.
- **Flip from a menu.** Even if you hide a group’s button, you can right-click the main title bar or open the drop-down menu at the top left of a floating window and choose the group name and target face.
- **Give each group its own key.** Under **Settings → Hotkeys → Flip a specific group**, identify a group by its name, window and front/back modules. For example, bind `F6` to the main Picker group and a mouse button to the floating Sliders group. `F6` flips only Picker, wherever the pointer is. Shortcuts stay with their groups when renamed or reordered.
- **Flip the group under the pointer.** Assign a key under **Settings → Hotkeys → Flip group**. Hover over any group member and press that key to flip the group. Over the ungrouped main picker, the same shortcut switches between the wheel and LAB.

### Main window properties, layout, and presets

![Editing wheel and LAB controls and choosing a workspace preset](/shots/workspace-elements.png)

- **Modules**: Click a card to add or remove a module. A check mark means it’s already added. Drag it to preview its position. Release outside the main window to cancel. Click the adjustment icon at the bottom right of a card or the gear on the panel grip to open properties. For wheels, LAB view, and OKLab view, click elements in the preview to show or hide them. Select **Global options** for shared settings.
- **Layout**: Drag panel grips to reorder panels, dock them along any edge of the picker, or stack them as center tabs. Use the sidebar to change spacing, stack sliders in tabs, or dock all floating panels. Hiding and showing a slider group or the mixer preserves its slot and tab arrangement.
- **Switch apps.** Click a square icon below the main editor to expand the selected app’s name. Hover to see a name without switching. If the strip overflows, use the mouse wheel or trackpad to scroll sideways. The **•••** menu stays on the right and lists all apps and the general workspace. Automatic switching pauses during editing. An orange dot marks a draft. Switching finishes open floating editors and keeps their layouts with the draft. Return to a draft to continue editing, undo, or redo.
- **Choose and save presets.** Click the arrow next to the current app to see layout thumbnails. Click a thumbnail to switch layouts. **Save changes** (Ctrl+S) updates the current preset, making a separate copy for built-ins and presets shared by multiple apps. Use **Save as new** to name a copy. **Done** saves all drafts. **Cancel** discards unsaved edits. After editing, switching to a painting app applies its selected preset.
- **All presets.** Open the library above the thumbnails to import, export, or delete custom presets and restore removed built-ins. Removing or deleting a preset clears its app bindings. To disconnect one app, choose it at the bottom of the library and select **No auto-switch**.

You can resize floating windows from any edge or corner, pin them on top, and assign separate show/hide hotkeys.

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
- **Move to cursor (`Ctrl + Shift + 2`)**: Summons and moves Colorink straight to your cursor in one press even if hidden;
- **Auto-Hide on App Menus (`hideOnPopupMenu`)**: Enable in **Settings → Window** so Colorink automatically steps aside whenever Photoshop, CSP, PhotoCraft, or SAI2 opens a top or right-click dropdown menu, then reappears once closed;
- **No-Focus Mode & Title Bar Toggle**: Enabled by default (`WS_EX_NOACTIVATE`) so painting hotkeys never lose focus; press **`Ctrl + Shift + 4`** to hide or show the title bar.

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

## 5. Studio Skins & Settings

![4 Built-In Skins, Eyedropper Theme & Settings](/shots/themes-and-settings.webp)

- **Built-In Skins & Auto-Match**: Choose **Black / Gray / White / Auto-Match (detects CSP & PhotoCraft light/dark themes) / Sampled**, backed by a unified contrast derivation engine so text and tracks stay crisp on any surface;
- **4 Slider & Border Styles**: Mix or pair **Default / CSP / SAI / PS** handles and borders;
- **Settings**: `Hotkeys / Interface / Window / Eyedropper / Grayscale filter / Sync / System`, complete with bilingual tooltips and an integrated Sponsors Hall.
