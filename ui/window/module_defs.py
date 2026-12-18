"""Shared module/constant definitions for the main-window mixins.

These values were previously private to ``ui.main_window``.  They are used
by multiple extracted mixins (slider setup, module switching, colour-space
projection), so they live in their own tiny module to avoid circular imports.
"""

from core import color_modules

ALL_SLIDERS = list(color_modules.SLIDER_SPACES)
_MODULE_DEFS = color_modules.WHEEL_DEFS
_MODULE_ORDER = list(color_modules.WHEEL_ORDER)
_MODULE_NAMES = {key: key.upper() for key in _MODULE_ORDER}
normalize_wheel_module_order = color_modules.normalize_wheel_module_order
normalize_wheel_module_tabs = color_modules.normalize_wheel_module_tabs
normalize_lab_visualizer_order = color_modules.normalize_lab_visualizer_order
normalize_lab_visualizer_tabs = color_modules.normalize_lab_visualizer_tabs
enable_lab_tab = color_modules.enable_lab_tab
reorder_lab_tabs = color_modules.reorder_lab_tabs
_LAB_VIZ_NAMES = {"lab": "LAB", "oklab": "OKLab"}
_LAB_VIZ_ORDER = list(color_modules.LAB_MODES)

# ── Normalized chroma scale for the C_oklch slider ────────────────────────
# With Sun lock off, hue edits keep the fraction of the current row fixed.
# L-only drags retain the absolute C/H target. With Sun lock on, the C
# slider and readout both use absolute chroma.
_C_FRACTION_STEPS = 1000  # unlocked track, 0..100% of the current row
_C_SCALE = 1000          # 0.001 chroma resolution (absolute C slider)
_C_SLIDER_MAX = 321      # C slider range → 0..0.321 absolute chroma (sRGB max C ≈ 0.3215)
