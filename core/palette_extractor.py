"""Deterministic OKLab K-Means++ palette extraction (zero Qt / ui imports)."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

VALID_SORT_MODES: tuple[str, ...] = ("weight", "lightness", "hue")
MIN_PALETTE_COUNT = 5
MAX_PALETTE_COUNT = 12


@dataclass(frozen=True, slots=True)
class ExtractedSwatch:
    """One dominant color extracted from an image."""

    rgb: tuple[int, int, int]
    weight: float
    hex_code: str
    oklch: tuple[float, float, float]


def _srgb_to_oklab(rgb_u8: np.ndarray) -> np.ndarray:
    c = np.clip(rgb_u8.astype(np.float32) / 255.0, 0.0, 1.0)
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = lin[:, 0], lin[:, 1], lin[:, 2]
    l_ = np.cbrt(np.maximum(0.0, 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b))
    m_ = np.cbrt(np.maximum(0.0, 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b))
    s_ = np.cbrt(np.maximum(0.0, 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b))
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    b_ = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return np.stack([L, a, b_], axis=1).astype(np.float32, copy=False)


def _oklab_to_rgb_u8(lab: np.ndarray) -> np.ndarray:
    L, a, b = lab[:, 0], lab[:, 1], lab[:, 2]
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l3, m3, s3 = l_ * l_ * l_, m_ * m_ * m_, s_ * s_ * s_
    r = +4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
    g = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
    b_ = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3
    lin = np.clip(np.stack([r, g, b_], axis=1), 0.0, 1.0)
    srgb = np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * np.power(lin, 1.0 / 2.4) - 0.055)
    return np.clip(np.rint(srgb * 255.0), 0, 255).astype(np.uint8)


def _lab_to_oklch_tuple(L: float, a: float, b: float) -> tuple[float, float, float]:
    C = math.hypot(a, b)
    h = (math.degrees(math.atan2(b, a)) + 360.0) % 360.0 if C > 1e-6 else 0.0
    return (float(L), float(C), float(h))


def _kmeans_pp_init(points: np.ndarray, k: int, rng: np.random.Generator) -> np.ndarray:
    n = points.shape[0]
    centers = np.empty((k, 3), dtype=np.float32)
    first = int(rng.integers(0, n))
    centers[0] = points[first]
    min_d2 = np.sum((points - centers[0]) ** 2, axis=1)
    for i in range(1, k):
        total = float(min_d2.sum())
        if total <= 1e-12:
            centers[i] = points[int(rng.integers(0, n))]
            continue
        probs = min_d2 / total
        nxt = int(rng.choice(n, p=probs))
        centers[i] = points[nxt]
        d2 = np.sum((points - centers[i]) ** 2, axis=1)
        min_d2 = np.minimum(min_d2, d2)
    return centers


def _sort_swatches(swatches: list[ExtractedSwatch], sort_by: str) -> list[ExtractedSwatch]:
    mode = str(sort_by).lower() if isinstance(sort_by, str) else "weight"
    if mode not in VALID_SORT_MODES:
        mode = "weight"
    if mode == "lightness":
        return sorted(swatches, key=lambda s: (s.oklch[0], -s.weight))
    if mode == "hue":
        return sorted(
            swatches,
            key=lambda s: (1 if s.oklch[1] < 0.025 else 0, s.oklch[0] if s.oklch[1] < 0.025 else s.oklch[2], -s.weight),
        )
    return sorted(swatches, key=lambda s: (-s.weight, -s.oklch[0]))


def extract_palette_from_array(
    image_array: np.ndarray,
    *,
    count: int = 8,
    sort_by: str = "weight",
    max_side: int = 160,
    seed: int = 0,
) -> list[ExtractedSwatch]:
    """Extract dominant colors from an RGB or RGBA image array via OKLab K-Means++."""
    arr = np.asarray(image_array)
    if arr.ndim != 3 or arr.shape[2] not in (3, 4) or arr.shape[0] == 0 or arr.shape[1] == 0:
        raise ValueError("Expected non-empty (H, W, 3) or (H, W, 4) image array")

    if arr.dtype != np.uint8:
        arr_f = np.asarray(arr, dtype=np.float64)
        finite_mask = np.isfinite(arr_f)
        if np.any(finite_mask):
            max_val = float(np.max(arr_f[finite_mask]))
            scale = 255.0 if max_val <= 1.0 else 1.0
            arr_clean = np.where(finite_mask, arr_f, 0.0)
            arr = np.clip(np.rint(arr_clean * scale), 0, 255).astype(np.uint8)
        else:
            arr = np.zeros(arr_f.shape, dtype=np.uint8)

    h, w = arr.shape[0], arr.shape[1]
    side_limit = max(16, int(max_side))
    step = max(1, math.ceil(max(h, w) / side_limit))
    small = arr[::step, ::step, :]
    flat = small.reshape(-1, small.shape[2])

    if flat.shape[1] == 4:
        opaque = flat[flat[:, 3] >= 128]
        pixels = opaque[:, :3] if opaque.shape[0] > 0 else flat[:, :3]
    else:
        pixels = flat

    if pixels.shape[0] == 0:
        return []

    target_k = max(1, min(16, int(count)))
    unique_rgb, unique_counts = np.unique(pixels, axis=0, return_counts=True)
    if unique_rgb.shape[0] <= target_k:
        labs = _srgb_to_oklab(unique_rgb)
        total = float(unique_counts.sum())
        swatches = [
            ExtractedSwatch(
                rgb=(int(rgb[0]), int(rgb[1]), int(rgb[2])),
                weight=float(cnt) / total,
                hex_code=f"#{int(rgb[0]):02X}{int(rgb[1]):02X}{int(rgb[2]):02X}",
                oklch=_lab_to_oklch_tuple(float(lab[0]), float(lab[1]), float(lab[2])),
            )
            for rgb, cnt, lab in zip(unique_rgb, unique_counts, labs)
        ]
        return _sort_swatches(swatches, sort_by)

    points = _srgb_to_oklab(pixels)
    rng = np.random.default_rng(int(seed))
    centers = _kmeans_pp_init(points, target_k, rng)

    labels = np.zeros(points.shape[0], dtype=np.int32)
    for _ in range(25):
        diff = points[:, None, :] - centers[None, :, :]
        dist2 = np.sum(diff * diff, axis=2)
        labels = np.argmin(dist2, axis=1)
        new_centers = centers.copy()
        for ci in range(target_k):
            mask = labels == ci
            if np.any(mask):
                new_centers[ci] = points[mask].mean(axis=0)
            else:
                farthest = int(np.argmax(np.min(dist2, axis=1)))
                new_centers[ci] = points[farthest]
        shift = float(np.max(np.linalg.norm(new_centers - centers, axis=1)))
        centers = new_centers
        if shift < 1e-4:
            break

    counts = np.bincount(labels, minlength=target_k)
    keep = counts > 0
    centers = centers[keep]
    counts = counts[keep]
    total = float(counts.sum())
    rgb_centers = _oklab_to_rgb_u8(centers)

    swatches = [
        ExtractedSwatch(
            rgb=(int(rgb[0]), int(rgb[1]), int(rgb[2])),
            weight=float(cnt) / total,
            hex_code=f"#{int(rgb[0]):02X}{int(rgb[1]):02X}{int(rgb[2]):02X}",
            oklch=_lab_to_oklch_tuple(float(lab[0]), float(lab[1]), float(lab[2])),
        )
        for rgb, cnt, lab in zip(rgb_centers, counts, centers)
    ]
    return _sort_swatches(swatches, sort_by)
