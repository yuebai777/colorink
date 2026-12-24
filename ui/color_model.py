"""Compatibility re-export shim for ``core.color_model``."""

from core.color_model import (  # noqa: F401
    SPACES,
    Color,
    ColorState,
    _clamp,
    _gamut_map,
    _space_to_rgb,
)

__all__ = ["SPACES", "Color", "ColorState", "_clamp", "_gamut_map", "_space_to_rgb"]
