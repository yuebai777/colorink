"""Panel model: what the UI is made of, and how a host may arrange it."""

from ui.panels.registry import (
    COLOR_GROUPS,
    HISTORY,
    LIGHTNESS,
    MIXER,
    MIXING_PAD,
    PANELS,
    PICKER,
    SHADING_RAMP,
    SWATCHES,
    is_satellite,
    panel,
    panel_ids,
    satellites_of,
    slider_panel_id,
)
from ui.panels.spec import PanelSpec

__all__ = [
    "PANELS", "PICKER", "LIGHTNESS", "SWATCHES", "HISTORY", "MIXER",
    "SHADING_RAMP", "MIXING_PAD", "COLOR_GROUPS",
    "PanelSpec", "panel", "panel_ids", "satellites_of", "is_satellite",
    "slider_panel_id",
]
