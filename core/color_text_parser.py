"""Pure stdlib multi-format color text parser (zero Qt dependencies).

Converts pasted or typed strings into ``(space, values)`` tuples matching
``ui.color_model.Color.from_space`` coordinate conventions:

* ``"rgb"``   - ``(r, g, b)`` in 0..255
* ``"hsv"``   - ``(h, s, v)`` with h in 0..360, s/v in 0..100
* ``"hls"``   - ``(h, l, s)`` with h in 0..360, l/s in 0..100 (note order!)
* ``"lab"``   - ``(L, a, b)`` with L in 0..100, a/b in -128..128
* ``"oklab"`` - ``(L, a, b)`` with L in 0..1, a/b in -0.5..0.5
* ``"oklch"`` - ``(L, C, h)`` with L in 0..1, C >= 0, h in 0..360
"""

from __future__ import annotations

import math
import re

_NUM = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
_NUM_UNIT = rf"({_NUM})\s*(%|deg|°)?"

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_FUNC_RE = re.compile(r"^\s*([a-zA-Z]+)\s*\(([^()]*)\)\s*$")
_TOKEN_RE = re.compile(rf"^\s*{_NUM_UNIT}\s*$")
_BARE_RGB_RE = re.compile(rf"^\s*({_NUM})\s*,\s*({_NUM})\s*,\s*({_NUM})\s*$")


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _is_finite(val: float) -> bool:
    return math.isfinite(val)


def _split_components(body: str) -> list[tuple[float, str]] | None:
    """Split CSS functional notation body on commas/whitespace, ignoring alpha."""
    raw_body = body.split("/", 1)[0].strip()
    if "," in raw_body:
        parts = [p.strip() for p in raw_body.split(",") if p.strip()]
    else:
        parts = [p for p in re.split(r"\s+", raw_body) if p]
    if len(parts) not in (3, 4):
        return None
    if len(parts) == 4:
        parts = parts[:3]
    out: list[tuple[float, str]] = []
    for part in parts:
        m = _TOKEN_RE.match(part)
        if not m:
            return None
        val = float(m.group(1))
        if not _is_finite(val):
            return None
        unit = (m.group(2) or "").lower()
        out.append((val, unit))
    return out


def parse_color_text(text: str) -> tuple[str, tuple[float, ...]] | None:
    """Parse a color string into ``(space, values)`` or ``None`` if invalid."""
    if not isinstance(text, str):
        return None
    s = text.strip()
    if not s:
        return None

    # 1) Hex: #RGB, #RRGGBB, or bare RRGGBB (require '#' for 3-digit to avoid matching words like "bad")
    m_hex = _HEX_RE.match(s)
    if m_hex:
        digits = m_hex.group(1)
        if len(digits) == 3 and not s.startswith("#"):
            return None
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        r = int(digits[0:2], 16)
        g = int(digits[2:4], 16)
        b = int(digits[4:6], 16)
        return ("rgb", (float(r), float(g), float(b)))

    # 2) Bare comma-separated RGB triple: "255, 128, 0"
    m_bare = _BARE_RGB_RE.match(s)
    if m_bare:
        vals = tuple(float(m_bare.group(i)) for i in (1, 2, 3))
        if all(_is_finite(v) and 0.0 <= v <= 255.0 for v in vals):
            return ("rgb", vals)
        return None

    # 3) Functional syntax: rgb(), rgba(), hsv(), hsl(), hls(), lab(), oklab(), oklch()
    m_fn = _FUNC_RE.match(s)
    if not m_fn:
        return None
    fn = m_fn.group(1).lower()
    comps = _split_components(m_fn.group(2))
    if comps is None:
        return None
    (v0, u0), (v1, u1), (v2, u2) = comps

    if fn in ("rgb", "rgba"):
        if any(u in ("deg", "°") for u in (u0, u1, u2)):
            return None
        if any(u == "%" for u in (u0, u1, u2)):
            if not all(u == "%" for u in (u0, u1, u2)):
                return None
            if not all(0.0 <= v <= 100.0 for v in (v0, v1, v2)):
                return None
            return ("rgb", (v0 * 2.55, v1 * 2.55, v2 * 2.55))
        if not all(0.0 <= v <= 255.0 for v in (v0, v1, v2)):
            return None
        return ("rgb", (v0, v1, v2))

    if fn == "hsv":
        if u0 == "%" or u1 in ("deg", "°") or u2 in ("deg", "°"):
            return None
        if not (0.0 <= v1 <= 100.0 and 0.0 <= v2 <= 100.0):
            return None
        return ("hsv", (v0 % 360.0, v1, v2))

    if fn in ("hsl", "hsla"):
        if u0 == "%" or u1 in ("deg", "°") or u2 in ("deg", "°"):
            return None
        if not (0.0 <= v1 <= 100.0 and 0.0 <= v2 <= 100.0):
            return None
        # Colorink's Color.from_space("hls", ...) expects (h, l, s)!
        return ("hls", (v0 % 360.0, v2, v1))

    if fn == "hls":
        if u0 == "%" or u1 in ("deg", "°") or u2 in ("deg", "°"):
            return None
        if not (0.0 <= v1 <= 100.0 and 0.0 <= v2 <= 100.0):
            return None
        return ("hls", (v0 % 360.0, v1, v2))

    if fn == "lab":
        if u0 in ("deg", "°") or u1 in ("deg", "°") or u2 in ("deg", "°"):
            return None
        if u1 == "%":
            if not (-100.0 <= v1 <= 100.0):
                return None
            v1 = v1 * 1.25
        if u2 == "%":
            if not (-100.0 <= v2 <= 100.0):
                return None
            v2 = v2 * 1.25
        if not (0.0 <= v0 <= 100.0 and -128.0 <= v1 <= 128.0 and -128.0 <= v2 <= 128.0):
            return None
        return ("lab", (v0, v1, v2))

    if fn == "oklab":
        if u0 in ("deg", "°") or u1 in ("deg", "°") or u2 in ("deg", "°"):
            return None
        if u0 == "%":
            L = v0 / 100.0
        elif v0 > 1.0:
            if v0 > 100.0:
                return None
            L = v0 / 100.0
        else:
            L = v0
        if u1 == "%":
            if not (-100.0 <= v1 <= 100.0):
                return None
            v1 = v1 * 0.004
        if u2 == "%":
            if not (-100.0 <= v2 <= 100.0):
                return None
            v2 = v2 * 0.004
        if not (0.0 <= L <= 1.0 and -0.5 <= v1 <= 0.5 and -0.5 <= v2 <= 0.5):
            return None
        return ("oklab", (L, v1, v2))

    if fn == "oklch":
        if u0 in ("deg", "°") or u1 in ("deg", "°") or u2 == "%":
            return None
        if u0 == "%":
            L = v0 / 100.0
        elif v0 > 1.0:
            if v0 > 100.0:
                return None
            L = v0 / 100.0
        else:
            L = v0
        if u1 == "%":
            if not (0.0 <= v1 <= 100.0):
                return None
            v1 = v1 * 0.004
        if not (0.0 <= L <= 1.0 and 0.0 <= v1 <= 0.5):
            return None
        return ("oklch", (L, v1, v2 % 360.0))

    return None


def format_parsed_preview(space: str, values: tuple[float, ...]) -> str:
    """Return a compact human-readable label for a parsed ``(space, values)``."""
    if space == "rgb":
        r, g, b = (_clamp(round(v), 0, 255) for v in values)
        return f"#{r:02X}{g:02X}{b:02X}"
    if space == "hsv":
        h, s, v = values
        return f"hsv({round(h)}, {round(s)}%, {round(v)}%)"
    if space == "hls":
        h, l, s = values
        return f"hsl({round(h)}, {round(s)}%, {round(l)}%)"
    if space == "lab":
        L, a, b = values
        return f"lab({round(L)}, {round(a)}, {round(b)})"
    if space == "oklab":
        L, a, b = values
        return f"oklab({L:.3f}, {a:.3f}, {b:.3f})"
    if space == "oklch":
        L, c, h = values
        return f"oklch({L:.3f}, {c:.3f}, {round(h)}°)"
    return f"{space}({', '.join(f'{v:.2f}' for v in values)})"
