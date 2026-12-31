"""Slice pre-warming for ColorWheel.

Extracted from ``ui.color_wheel``: background slice rendering coordination,
cache keys and worker-result handling.
"""

from typing import TypedDict

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage

from ui import picker_renderer
from ui.slice_prewarm import (
    SlicePrewarmRequest,
    SlicePrewarmResult,
    render_slice,
)


class _PrewarmedSlice(TypedDict):
    """Payload stored per mode in ``_prewarmed_slices`` by the worker result."""
    key: tuple[object, ...]
    image: QImage
    min_x: int
    min_y: int
    width: int
    height: int
    edge_x: tuple[float, ...] | None


def _wheel_texture(result: SlicePrewarmResult) -> QImage:
    # Standalone thumbnails use the raster alpha. Live wheels clip at the
    # destination resolution, so keep all RGB samples opaque for filtering.
    image = QImage(
        result.image_bytes, result.image_width, result.image_height,
        result.image_width * 4, QImage.Format.Format_RGBA8888,
    ).convertToFormat(QImage.Format.Format_RGBX8888)
    image.setDevicePixelRatio(result.request.pixel_ratio)
    return image


class ColorWheelPrewarmMixin:

    def _slice_hue(self, mode: str) -> float:
        if mode == "oklch-slice":
            return self._oklch_hue_for_ring()
        if mode == "rgb-slice" and self._rgb_slice_hue is not None:
            return self._rgb_slice_hue
        return self.h

    def schedule_slice_prewarm(self, delay_ms: int = 250) -> None:
        """Warm full-resolution slices after the UI has settled."""
        self._prewarm_timer.start(max(0, delay_ms))

    def _slice_cache_key(self, mode: str, center_x: float, center_y: float, radius: float,
                         width: float | None = None, hue: float | None = None,
                         pixel_ratio: float | None = None,
                         fixed_chroma: bool | None = None) -> tuple[object, ...]:
        if hue is None:
            hue = self._slice_hue(mode)
        if pixel_ratio is None:
            pixel_ratio = max(1.0, self.devicePixelRatioF())
        if fixed_chroma is None:
            fixed_chroma = self._oklch_fixed_chroma() if mode == "oklch-slice" else False
        return (mode, hue, radius, center_x, center_y, width, pixel_ratio, fixed_chroma)

    def _invalidate_slice_caches(self) -> None:
        self._prewarm_generation += 1
        self._prewarm_pool.discard()
        self._prewarmed_slices.clear()
        self._cached_img_key = None
        for attr in ("_cached_hls_key", "_cached_rgb_key", "_cached_oklch_key"):
            if hasattr(self, attr):
                delattr(self, attr)

    def prewarm_all_slices(self) -> None:
        """Explicit warmup for a wheel that switches modes in place."""
        self._prewarm_slices((self.wheel_mode,) + tuple(
            mode for mode in self._PREWARM_MODES if mode != self.wheel_mode
        ))

    def _prewarm_visible_slice(self) -> None:
        # Each module owns a different widget, even after tear-off. Other
        # modules can never consume entries cached on this one.
        if self.isVisible():
            self._prewarm_slices((self.wheel_mode,))

    def _prewarm_slices(self, modes) -> None:
        self._prewarm_pool.discard()
        if (picker_renderer.renderer.status == "gpu"
                and getattr(self, "_slice_cost_ms", 0) <= self._SLICE_BUDGET_MS):
            return
        if self.width() < 40 or self.height() < 40:
            return
        self._prewarm_generation += 1
        generation = self._prewarm_generation
        pixel_ratio = max(1.0, self.devicePixelRatioF())
        for mode in modes:
            if mode not in self._PREWARM_MODES:
                continue
            geometry = self.get_slice_geometry(mode)
            hue = self._slice_hue(mode)
            box_w = self._oklch_slice_box_width(geometry.radius) if mode == "oklch-slice" else None
            fixed_c = self._oklch_fixed_chroma() if mode == "oklch-slice" else False
            key = self._slice_cache_key(mode, geometry.center_x, geometry.center_y,
                                        geometry.radius, box_w, hue, pixel_ratio, fixed_c)
            tag = "img" if mode.endswith("-square") else mode.split("-", 1)[0]
            if (getattr(self, f"_cached_{tag}_key", None) == (key, 1)
                    or self._prewarmed_slices.get(mode, {}).get("key") == key):
                continue
            request = SlicePrewarmRequest(
                generation=generation, mode=mode, hue=hue,
                center_x=geometry.center_x, center_y=geometry.center_y,
                radius=geometry.radius, pixel_ratio=pixel_ratio,
                width=box_w, fixed_chroma=fixed_c,
            )
            self._prewarm_pool.submit(request, render_slice)

    def _on_slice_prewarm_finished(self, result: object) -> None:
        if not isinstance(result, SlicePrewarmResult):
            return
        request = result.request
        if request.generation != self._prewarm_generation:
            return
        self._prewarmed_slices[request.mode] = self._slice_entry(result, _wheel_texture(result))
        self.update()

    def _slice_entry(self, result: SlicePrewarmResult, image: QImage) -> _PrewarmedSlice:
        request = result.request
        return {
            "key": self._slice_cache_key(
                request.mode, request.center_x, request.center_y, request.radius,
                request.width, request.hue, request.pixel_ratio, request.fixed_chroma,
            ),
            "image": image,
            "min_x": result.min_x,
            "min_y": result.min_y,
            "width": result.width,
            "height": result.height,
            "edge_x": result.edge_x,
        }

    def _irregular_slice(self, mode, cx, cy, radius, width=None) -> _PrewarmedSlice:
        """Resolve a clipped slice, preferring any matching full-resolution image."""
        hue = self._slice_hue(mode)
        key = self._slice_cache_key(mode, cx, cy, radius, width, hue)
        tag = mode.split("-", 1)[0]
        prefix = f"_cached_{tag}_"
        cached_key = getattr(self, prefix + "key", None)
        # Other widgets can start a preview without calling this wheel's
        # end_drag(). Never reuse that preview after the session settles.
        step = self._slice_subsample(coarse=5 if mode == "rgb-slice" else 3)
        if cached_key == (key, 1):
            return getattr(self, prefix + "entry")
        warmed = self._prewarmed_slices.get(mode)
        if warmed is not None and warmed["key"] == key:
            return warmed
        if cached_key == (key, step):
            return getattr(self, prefix + "entry")

        result, image = self._render_slice_timed(
            mode, hue, cx, cy, radius, width=width, subsample=step)
        entry = self._slice_entry(result, image)
        setattr(self, prefix + "key", (key, step))
        setattr(self, prefix + "entry", entry)
        setattr(self, prefix + "minx", result.min_x)
        setattr(self, prefix + "miny", result.min_y)
        return entry

    def _on_slice_prewarm_failed(self, failure: object) -> None:
        # Prewarming is an optimization only; normal paint remains the fallback.
        return

    def _render_slice_image(
        self, mode: str, hue: float, center_x: float, center_y: float,
        radius: float, width: float | None = None,
        scale: float | None = None, subsample: int = 1,
    ) -> tuple[SlicePrewarmResult, QImage]:
        """Render a live slice through the selected backend.

        Only square modes need a pre-scaled image. Irregular shapes are
        sampled directly into their exact logical rectangle under a clip.
        """
        ratio = max(1.0, self.devicePixelRatioF())
        fixed_c = self._oklch_fixed_chroma() if mode == "oklch-slice" else False
        request = SlicePrewarmRequest(
            generation=0, mode=mode, hue=hue,
            center_x=center_x, center_y=center_y, radius=radius,
            pixel_ratio=ratio, width=width, scale=scale,
            subsample=subsample, live=True, fixed_chroma=fixed_c,
        )
        result = render_slice(request)
        image = _wheel_texture(result)
        if subsample > 1 and mode.endswith("-square"):
            image = image.scaled(
                round(result.width * ratio), round(result.height * ratio),
                Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )
            image.setDevicePixelRatio(ratio)
        return result, image
