# PhotoCraft Sync Guide

For the native Rust open-source image editor **PhotoCraft** (ArtCraft suite), Colorink speaks directly to its official loopback control protocol (`photocraft-control-v1`) — zero plugins, zero memory scanning, and zero admin privileges required.

![PhotoCraft Loopback Control Protocol & One-Click Bridge Setup](/shots/sync-photocraft.webp)

---

## 1. Key Capabilities

**Erase with the current brush.** Select the Brush tool on a layer that allows transparency and click Colorink's checkerboard to enter **Clear** mode. Click it again, select either swatch, or pick a color to resume painting. Colorink sends PhotoCraft's default brush shortcuts (including `Alt+Shift+R` for Clear) through the local bridge and checks the resulting tool state. Verified in 0.24.6. Older versions or customized shortcuts may affect switching.

- **Official Local Protocol, No Admin Required**: Connects exclusively over `127.0.0.1` loopback using `HMAC-SHA256` challenge-response authentication (tokens are never sent in plaintext).
- **Active FG / BG Slot Mapping (Paint with Whichever Swatch You Click)**:
  - Pushes float-precision RGB updates via `tools.setColors` (atomic dual-slot sync when switching apps);
  - Clicking Colorink's Background swatch promotes that slot to PhotoCraft's **active foreground brush** (stashing the previous foreground in PhotoCraft's background slot), and clicking back swaps atomically while keeping Colorink's own two swatches stationary;
  - Eyedropper picks or `X` swaps inside PhotoCraft sync right back to Colorink and highlight the active slot.
- **Zero Undo History Pollution & Works Without a Canvas**: Color changes never spam PhotoCraft's Undo stack and work even before opening a document.
- **Stylus-Friendly Polling & Full Studio Integration**:
  - Automatically pauses polling mid-stroke and adapts readback cadence to document complexity;
  - Supports Auto-Detect foreground switching, menu/brush-popup auto-hide, **automatic PhotoCraft light/dark theme matching**, and per-app appearance overrides.

---

## 2. One-Click Enablement

### Standalone / Portable PhotoCraft (Default)

1. Open Colorink → **Settings → Sync**.
2. Select **Auto Detect** (recommended) or **PhotoCraft**.
3. Click **Enable Sync Bridge** (safely sets `connectAgents = true` under `[integrations]` in PhotoCraft's `config.toml` while preserving all existing settings).
4. If PhotoCraft is already open, click **Restart PhotoCraft** (sends a graceful close request so unsaved documents prompt to save). Once restarted, the title bar displays **`Colorink (PhotoCraft ✓)`**.

> [!TIP] Portable Auto-Discovery
> Portable builds (`portable.txt` or `PhotoCraft.portable` next to `photocraft.exe`) are detected automatically with their `PhotoCraftData` config folder.

### Using ArtCraft Launcher (`AI-MCP = true`)

If `%LOCALAPPDATA%\ArtCraft\flags.toml` enables `AI-MCP = true`, PhotoCraft follows ArtCraft Launcher's master toggle:

1. Open **ArtCraft Launcher → Settings → AI agents**.
2. Turn on **Let AI agents use Craft apps**.
3. Colorink connects automatically within ~2 seconds — no PhotoCraft restart needed.

---

## 3. Disabling the Bridge

1. Open **Settings → Sync → PhotoCraft**.
2. Click **Disable Sync Bridge** (restores `connectAgents = false` in `config.toml`).
3. Restart PhotoCraft to shut down the local control listener.
