# PhotoCraft Sync Guide

For **PhotoCraft** (the native Rust open-source image editor in the ArtCraft suite), Colorink connects directly to PhotoCraft's official loopback JSON-lines control protocol (`photocraft-control-v1`) — no plugins to install, no memory scanning, and no administrator privileges required.

---

## 1. Key Capabilities

- **Official Challenge-Authenticated Loopback Protocol**: Connects strictly to `127.0.0.1` using `HMAC-SHA256` challenge-response authentication (the bearer token is never transmitted over the wire);
- **Active-Slot Foreground Mapping (Paint Directly With Either Swatch)**:
  - Colorink edits and global eyedropper picks push immediately via `tools.setColors` (preserving floating-point precision and atomically updating both slots on app switch);
  - Clicking the Background swatch in Colorink atomically promotes it to PhotoCraft's active painting **foreground** (so your brush immediately paints with it and PhotoCraft's Color Panel stays aligned) while parking the other swatch in PhotoCraft's background — keeping Colorink's own two swatches stable in place;
  - Eyedropper picks, color edits, or pressing `X` inside PhotoCraft sync back cleanly (moving Colorink's active highlight ring between FG and BG just like CSP / UDM) and record into Color History;
- **Zero Undo History Pollution**: Changing colors never adds entries to PhotoCraft's History panel, and sync works even when no document is open;
- **Stylus & Smoothness First**:
  - Automatically pauses read-back polling while you are painting on the canvas and adapts poll cadence to document complexity;
  - Integrated `StylusFocusGuard` (compatible with Windows Ink and WinTab) keeps first-stroke pressure intact after picking;
- **Full UX Integration**: Works with Auto-detect foreground switching, "only show when drawing app is focused", auto-hide when PhotoCraft's Brush Preset picker or canvas context menus open, and automatic dark/light theme matching.

---

## 2. Quick Setup (One Click)

### Standalone / Portable PhotoCraft (Default)

1. Open Colorink and go to **Settings → Sync**;
2. Choose **Auto-detect** (recommended) or **PhotoCraft**;
3. If the local control channel is not yet enabled, click **【Enable Bridge】** (Colorink safely sets `connectAgents = true` under `[integrations]` in PhotoCraft's `config.toml` while preserving all other settings);
4. If PhotoCraft is already running, click **【Restart PhotoCraft】** (Colorink sends a graceful `WM_CLOSE` request first so PhotoCraft prompts to save any unsaved documents). Once PhotoCraft restarts, the title bar shows **`Colorink (PhotoCraft ✓)`**.

> Portable installs (`portable.txt` or `PhotoCraft.portable` next to `photocraft.exe`) are detected automatically via `PhotoCraftData`.

### ArtCraft Launcher Users (`AI-MCP` Flag Enabled)

If `AI-MCP = true` is enabled in `%LOCALAPPDATA%\ArtCraft\flags.toml`, PhotoCraft follows the ArtCraft Launcher master switch instead:

1. Open **ArtCraft Launcher → Settings → AI agents**;
2. Turn on **Let AI agents use Craft apps**;
3. No restart needed — Colorink connects automatically within ~2 seconds.

---

## 3. Disabling the Bridge

To turn off PhotoCraft's local control channel:

1. Go to **Settings → Sync → PhotoCraft**;
2. Click **【Disable Bridge】** to revert `connectAgents = false` in `config.toml`;
3. Restart PhotoCraft to stop the local control server completely.
