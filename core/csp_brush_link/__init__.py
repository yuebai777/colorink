#!/usr/bin/env python3

"""CLIP STUDIO PAINT active brush-color synchronization.

This package is the public facade for the CSP memory-sync backend.  The
original monolith was split into:

* :mod:`profiles` — version/profile registry and config-file handling
* :mod:`process` — Win32 process scanning/version detection and attach
* :mod:`memory` — low-level u32/float/pattern memory access
* :mod:`slots` — color-slot read/write and introspection
* :mod:`theme` — CSP UI theme reader

The public API remains unchanged: ``CSPSync``, ``get_csp_theme`` and the
documented helper symbols are all re-exported here.
"""

from __future__ import annotations

from core.csp_brush_link.theme import (
    _resolve_is_dark,
    _theme_fallback,
    get_csp_theme,
)


__all__ = [
    "AOB_MAP",
    "CSPSync",
    "DEFAULT_VERSION_KEY",
    "SECTION_NAME",
    "get_csp_theme",
    "_CSPBuildProfile",
    "_PROFILE_INDEX",
    "_PROFILES",
    "_ProcessVersionQuery",
    "_clamp_byte",
    "_decode_u16x2_duplicate",
    "_detect_build_from_image_path",
    "_detect_build_from_version",
    "_log",
    "_normalize_version_key",
    "_parse_int",
    "_resolve_config_file",
    "_resolve_is_dark",
    "_theme_fallback",
    "_u32_to_signed",
]


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    from . import client
    value = getattr(client, name)
    globals()[name] = value
    return value
