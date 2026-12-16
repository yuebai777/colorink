# Multi-Region Hardware Grayscale Filter & Value Checking

In illustration and concept art, **value hierarchy determines form, depth, and visual focus**.

Colorink features a sub-millisecond hardware grayscale engine powered by **Rust DirectComposition (`dcomp_filter.dll`)** — supporting one-key fullscreen, per-monitor, and **up to 64 custom interactive grayscale regions** so you can check canvas values while keeping your color references intact!

![Colorink DirectComposition Multi-Region OKLCh Grayscale Filter](/shots/grayscale-regions.webp)

---

## 1. Fullscreen vs. Multi-Region Grayscale

| Mode | Default Hotkey | Best For |
| :--- | :--- | :--- |
| **Fullscreen / Per-Monitor** | **`Ctrl + Shift + 5`** | Turn your entire desktop or **only your pen display** black-and-white while keeping references in full color on your second monitor. |
| **Multi-Region Window Grayscale** | **`Ctrl + Shift + 6`** | Draw up to **64 custom screen rectangles** to inspect focal values and shadows in B&W while the rest of your workspace stays in full color. |

- **Paint right through the filter**: 100% mouse and stylus pass-through — sculpt lighting and values live in grayscale;
- **Zero layer pollution**: never forget to delete a temporary B&W adjustment layer before exporting again.

---

## 2. Managing Interactive Grayscale Regions

Under **Settings → Grayscale Filter → Region Grayscale** (or from the system tray menu):
1. Click **Add / Select Region** to launch the interactive overlay and drag any rectangle on screen;
2. **Double-click or press Space** during selection to reset to full-screen coverage; right-click or `Esc` to cancel;
3. Toggle individual regions on/off, rename them, re-select specific frames, or reset all at once — up to **64 simultaneous regions**.

---

## 3. Scientific Luminance: OKLCh vs. BT.709 Luma

Choose your luminance model under **Settings → Grayscale Filter → Mode**:

| Model | Science | Strengths & Use Cases |
| :--- | :--- | :--- |
| **OKLCh Perceptual (Recommended)** | Modern OKLCh perceptual lightness | **Matches real human vision.** Accurately renders bright yellow as light gray and saturated blue as deep dark — true drawing values. |
| **Luma (BT.709)** | `0.2126 R + 0.7152 G + 0.0722 B` | Broadcast/film luminance standard ideal for storyboards and cinematic lighting checks. |

---

## 4. Rendering Backends

- **DComp (DirectComposition, default & recommended)**: zero-allocation Rust `dcomp_filter.dll` pipeline with `<1ms` latency, **full OKLCh perceptual grayscale, single-monitor targeting, and up to 64 multi-region frames**, with multi-monitor topology recovery.
- **Mag (Windows Magnifier)**: system-level color matrix fallback for maximum compatibility (fullscreen Luma only). If HDR or driver constraints block DComp, Colorink clearly notifies you and lets you fall back to Mag.

---

## 5. Dual-Monitor Painter Workflow

1. Open **Settings → Grayscale Filter → Target Display**;
2. Select your **pen display** (e.g., `1: DISPLAY2`);
3. Tap `Ctrl + Shift + 5` — **only your drawing screen goes OKLCh grayscale while your reference monitor stays in full color**!
