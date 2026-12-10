# CLIP STUDIO PAINT (CSP) Sync Guide

CLIP STUDIO PAINT is deeply supported in Colorink. We strongly recommend **Companion (Smartphone) Mode** — built on CSP's official local TCP protocol with **5.5–7.5ms** latency and lifetime version compatibility.

![CSP Companion Official Smartphone Protocol Sync Settings](/shots/sync-csp.webp)

---

## Mode 1: Companion Mode (Recommended ⭐⭐⭐⭐⭐)

### Why Companion Mode?
- **Version-Proof Compatibility**: Uses CSP's official *Connect to Smartphone* local TCP protocol — survives upgrades across CSP 1.x, 2.x, 3.x, 4.x, and 5.x without breaking.
- **Full Feature Set & Ultra-Low Latency**: Non-blocking drain delivers **5.5–7.5ms** updates with Foreground, Background, and **native Transparent Eraser** sync.
- **Auto-Dodge QR Scan & Silent Reconnect**: Automatically dodges overlapping windows while scanning CSP's QR dialog and restores them afterward; provides focusless reconnect prompts if a saved session drops, plus idle heartbeat reset for long sessions.

---

### 30-Second Pairing

#### Step 1: Open CSP's Pairing QR Code
1. Launch CLIP STUDIO PAINT.
2. Click the **Connect to Smartphone** icon (phone symbol) in the command bar or menu to display the pairing QR window.

#### Step 2: One-Click Auto Scan in Colorink
1. Open Colorink → **Settings → Sync**.
2. Set Sync Target to **CSP Companion (Smartphone)** (after pairing, you can switch back to **Auto Detect** — Auto mode prefers Companion automatically).
3. Click **Connect to Smartphone** to auto-scan the QR code on screen.
4. Once status turns green (**Connected**), close CSP's QR popup and start painting!

---

### Manual URL Fallback
If mixed-DPI layouts or window overlays prevent QR detection:
1. Click **"If you cannot scan the QR code"** inside CSP's pairing dialog.
2. Copy the local connection URL (e.g. `http://192.168.x.x:54321?...`).
3. Paste it into Colorink's manual URL field and click **Connect**.

---

## Mode 2: Legacy Memory Sync (CSP 4.x / 5.0 Only)

For offline machines without local network pairing on older CSP builds:
1. Open **Settings → Sync** and select **CLIP Studio Paint** (Memory mode).
2. Choose `auto`, `csp4.x`, or `csp5.0` under Version.
3. Open a canvas in CSP so Colorink can attach.

> [!WARNING] Important Version Notice
> - **CSP 5.1+ removed memory sync support**: CSP 5.1 restructured internal color memory, so **CSP 5.1 and newer require Companion Mode**.
> - Memory mode only syncs the primary color slot (no background or transparent slot).
