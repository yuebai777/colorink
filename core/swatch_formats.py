"""Import/export codecs for Photoshop (.ase / .aco), CSP (.cls), GIMP (.gpl) and Colorink (.json).

Pure Python stdlib (no Qt dependency) so parsers and writers stay easy to
fuzz and unit-test. Supported formats:

* ``.ase`` (Adobe Swatch Exchange): multi-group + group names + swatch names.
  Supports ``RGB ``, ``LAB ``, ``CMYK`` and ``Gray`` blocks.
* ``.aco`` (Adobe Color Swatch): flat palette, reads v2 (named) with v1
  fallback; writes both v1 + v2 for broad Photoshop compatibility.
* ``.cls`` (CLIP STUDIO PAINT Color Set, ``SLCC``): single named color set
  with UTF-8 palette name and RGBA entries (no sub-groups or per-color names).
* ``.gpl`` (GIMP Palette): plain-text RGB + optional names (Krita / Aseprite / GIMP).
* ``.json`` (Colorink native): full lossless backup including ``s`` / ``v``
  high-precision source coordinates (OKLCh, OKLab, LAB, VHSV, HSL, HSV, RGB).

Note on CMYK: Photoshop converts CMYK through embedded ICC profiles, so the
profile-free conversion here is a standard approximation. RGB, LAB, HSB and
Grayscale convert accurately, and LAB/HSB entries retain their source coords.
"""

from __future__ import annotations

import colorsys
import json
import math
import os
import re
import struct
import tempfile

from core.color_groups import (
    COLOR_GROUPS_SCHEMA,
    MAX_COLOR_NAME_LEN,
    MAX_COLORS_PER_GROUP,
    MAX_GROUP_NAME_LEN,
    MAX_GROUPS,
    DEFAULT_GROUP_PREFIX,
    is_empty_entry,
    sanitize_color_entry,
    sanitize_color_groups,
)

SUPPORTED_EXTENSIONS = (".ase", ".aco", ".cls", ".gpl", ".json")
_MAX_FILE_BYTES = 16 * 1024 * 1024  # Guard against malformed huge files.
_MAX_ASE_BLOCKS = 20000
_MAX_ACO_SWATCHES = 10000
_MAX_CLS_HEADER_BYTES = 131080
_MAX_CLS_COLORS = 4096
_MAX_CLS_BLOCK_BYTES = 1024


def _clamp01(x: float) -> float:
    if not math.isfinite(x):
        return 0.0
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)


def _clamp_byte(x: float) -> int:
    if not math.isfinite(x):
        return 0
    return max(0, min(255, int(round(x))))


def _lab_to_rgb255(L: float, a: float, b: float) -> list[int]:
    """Convert CIE L*a*b* (D50-ish/D65 standard sRGB matrix) to 8-bit sRGB."""
    fy = (L + 16.0) / 116.0
    fx = fy + a / 500.0
    fz = fy - b / 200.0

    def _f_inv(t: float) -> float:
        delta = 6.0 / 29.0
        if t > delta:
            return t * t * t
        return 3.0 * delta * delta * (t - 4.0 / 29.0)

    # D50 reference white (used by Photoshop LAB swatches), adapted to sRGB D65
    # via Bradford matrix so Photoshop LAB swatches match closely.
    x50 = 0.96422 * _f_inv(fx)
    y50 = 1.00000 * _f_inv(fy)
    z50 = 0.82521 * _f_inv(fz)

    x = 0.9555766 * x50 - 0.0230393 * y50 + 0.0631636 * z50
    y = -0.0282895 * x50 + 1.0099416 * y50 + 0.0210077 * z50
    z = 0.0122982 * x50 - 0.0204830 * y50 + 1.3299098 * z50

    rl = 3.2404542 * x - 1.5371385 * y - 0.4985314 * z
    gl = -0.9692660 * x + 1.8760108 * y + 0.0415560 * z
    bl = 0.0556434 * x - 0.2040259 * y + 1.0572252 * z

    def _gamma(u: float) -> float:
        u = _clamp01(u)
        return 12.92 * u if u <= 0.0031308 else 1.055 * (u ** (1.0 / 2.4)) - 0.055

    return [_clamp_byte(_gamma(rl) * 255.0), _clamp_byte(_gamma(gl) * 255.0), _clamp_byte(_gamma(bl) * 255.0)]


def _cmyk_to_rgb255(c: float, m: float, y: float, k: float) -> list[int]:
    c, m, y, k = _clamp01(c), _clamp01(m), _clamp01(y), _clamp01(k)
    r = (1.0 - c) * (1.0 - k)
    g = (1.0 - m) * (1.0 - k)
    b = (1.0 - y) * (1.0 - k)
    return [_clamp_byte(r * 255.0), _clamp_byte(g * 255.0), _clamp_byte(b * 255.0)]


def _encode_utf16be_z(text: str, max_len: int) -> tuple[bytes, int]:
    """Encode *text* as null-terminated UTF-16BE, returning ``(bytes, code_units)``."""
    trimmed = str(text or "")[:max_len]
    encoded = trimmed.encode("utf-16-be") + b"\x00\x00"
    return encoded, len(encoded) // 2


def _read_exact(data: bytes, offset: int, size: int) -> tuple[bytes, int]:
    end = offset + size
    if size < 0 or end > len(data):
        raise ValueError("色板文件数据不完整或已损坏")
    return data[offset:end], end


def _atomic_write_bytes(path: str, payload: bytes) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".colorink_swatch_", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except OSError:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


# ─────────────────────────── ASE (Adobe Swatch Exchange) ───────────────────────────


def parse_ase(data: bytes, *, default_name: str = DEFAULT_GROUP_PREFIX) -> list[dict]:
    """Parse an Adobe Swatch Exchange (``.ase``) binary payload into groups."""
    if len(data) < 12 or data[:4] != b"ASEF":
        raise ValueError("不是有效的 ASE 色板文件")
    _major, _minor, block_count = struct.unpack_from(">HHI", data, 4)
    if block_count > _MAX_ASE_BLOCKS:
        raise ValueError("ASE 文件块数量超出安全上限")

    offset = 12
    groups: list[dict] = []
    current_group: dict | None = None
    ungrouped: list[dict] = []

    def _finish_group() -> None:
        nonlocal current_group
        if current_group is not None:
            groups.append(current_group)
            current_group = None

    for _ in range(block_count):
        if offset >= len(data):
            break
        raw_hdr, offset = _read_exact(data, offset, 6)
        block_type, block_len = struct.unpack(">HI", raw_hdr)
        block_data, offset = _read_exact(data, offset, block_len)

        if block_type == 0xC001:  # Group start
            _finish_group()
            name = ""
            if len(block_data) >= 2:
                (name_units,) = struct.unpack_from(">H", block_data, 0)
                byte_len = name_units * 2
                if 2 + byte_len <= len(block_data):
                    name = block_data[2:2 + byte_len].decode("utf-16-be", errors="replace").rstrip("\x00").strip()
            current_group = {
                "name": (name or default_name)[:MAX_GROUP_NAME_LEN],
                "colors": [],
            }
        elif block_type == 0xC002:  # Group end
            _finish_group()
        elif block_type == 0x0001:  # Color entry
            if len(block_data) < 2:
                continue
            (name_units,) = struct.unpack_from(">H", block_data, 0)
            pos = 2 + name_units * 2
            if pos + 4 > len(block_data):
                continue
            cname = block_data[2:pos].decode("utf-16-be", errors="replace").rstrip("\x00").strip()
            model = block_data[pos:pos + 4]
            pos += 4

            entry: dict | None = None
            if model == b"RGB " and pos + 12 <= len(block_data):
                rf, gf, bf = struct.unpack_from(">fff", block_data, pos)
                if math.isfinite(rf) and math.isfinite(gf) and math.isfinite(bf):
                    entry = {
                        "rgb": [_clamp_byte(_clamp01(rf) * 255.0), _clamp_byte(_clamp01(gf) * 255.0), _clamp_byte(_clamp01(bf) * 255.0)]
                    }
            elif model == b"LAB " and pos + 12 <= len(block_data):
                lf, af, bf = struct.unpack_from(">fff", block_data, pos)
                if math.isfinite(lf) and math.isfinite(af) and math.isfinite(bf):
                    L = lf * 100.0
                    entry = {
                        "rgb": _lab_to_rgb255(L, af, bf),
                        "s": "lab",
                        "v": [round(L, 4), round(af, 4), round(bf, 4)],
                    }
            elif model == b"CMYK" and pos + 16 <= len(block_data):
                cf, mf, yf, kf = struct.unpack_from(">ffff", block_data, pos)
                if all(math.isfinite(v) for v in (cf, mf, yf, kf)):
                    entry = {"rgb": _cmyk_to_rgb255(cf, mf, yf, kf)}
            elif model == b"Gray" and pos + 4 <= len(block_data):
                (gray,) = struct.unpack_from(">f", block_data, pos)
                if math.isfinite(gray):
                    g_byte = _clamp_byte(_clamp01(gray) * 255.0)
                    entry = {"rgb": [g_byte, g_byte, g_byte]}

            if entry is None:
                continue
            if cname:
                entry["name"] = cname[:MAX_COLOR_NAME_LEN]
            target = current_group["colors"] if current_group is not None else ungrouped
            if len(target) < MAX_COLORS_PER_GROUP:
                target.append(entry)

    _finish_group()
    if ungrouped:
        groups.insert(0, {"name": default_name[:MAX_GROUP_NAME_LEN], "colors": ungrouped})

    clean, _ = sanitize_color_groups(groups, default_prefix=default_name)
    if not clean:
        raise ValueError("ASE 文件中没有可导入的颜色")
    return clean


def dump_ase(groups: list[dict]) -> bytes:
    """Serialize *groups* into Adobe Swatch Exchange (``.ase``) binary bytes."""
    clean_groups, _ = sanitize_color_groups(groups)
    blocks: list[bytes] = []

    for group in clean_groups:
        gname_bytes, gname_units = _encode_utf16be_z(group["name"], MAX_GROUP_NAME_LEN)
        gstart_body = struct.pack(">H", gname_units) + gname_bytes
        blocks.append(struct.pack(">HI", 0xC001, len(gstart_body)) + gstart_body)

        for entry in group["colors"]:
            if is_empty_entry(entry):
                # ASE has no blank divider slot; skip so Photoshop never gets fake black.
                continue
            cname_bytes, cname_units = _encode_utf16be_z(entry.get("name", ""), MAX_COLOR_NAME_LEN)
            src = entry.get("s")
            vals = entry.get("v")
            if src == "lab" and isinstance(vals, (list, tuple)) and len(vals) >= 3:
                color_payload = b"LAB " + struct.pack(
                    ">fffH",
                    float(vals[0]) / 100.0,
                    float(vals[1]),
                    float(vals[2]),
                    2,  # Normal
                )
            else:
                rgb = entry.get("rgb", (0, 0, 0))
                color_payload = b"RGB " + struct.pack(
                    ">fffH",
                    float(rgb[0]) / 255.0,
                    float(rgb[1]) / 255.0,
                    float(rgb[2]) / 255.0,
                    2,  # Normal
                )
            body = struct.pack(">H", cname_units) + cname_bytes + color_payload
            blocks.append(struct.pack(">HI", 0x0001, len(body)) + body)

        blocks.append(struct.pack(">HI", 0xC002, 0))

    header = b"ASEF" + struct.pack(">HHI", 1, 0, len(blocks))
    return header + b"".join(blocks)


# ─────────────────────────── ACO (Adobe Color Swatch) ───────────────────────────


def _decode_aco_color(space_id: int, w: int, x: int, y: int, z: int) -> dict | None:
    if space_id == 0:  # RGB (0..65535)
        return {
            "rgb": [
                _clamp_byte(w / 65535.0 * 255.0),
                _clamp_byte(x / 65535.0 * 255.0),
                _clamp_byte(y / 65535.0 * 255.0),
            ]
        }
    if space_id == 1:  # HSB (0..65535)
        h = (w / 65535.0) * 360.0
        s = (x / 65535.0) * 100.0
        v = (y / 65535.0) * 100.0
        rf, gf, bf = colorsys.hsv_to_rgb(h / 360.0, _clamp01(s / 100.0), _clamp01(v / 100.0))
        return {
            "rgb": [_clamp_byte(rf * 255.0), _clamp_byte(gf * 255.0), _clamp_byte(bf * 255.0)],
            "s": "hsv",
            "v": [round(h, 4), round(s, 4), round(v, 4)],
        }
    if space_id == 2:  # CMYK (Adobe inverted 0..65535: 0=100%, 65535=0%)
        c = 1.0 - w / 65535.0
        m = 1.0 - x / 65535.0
        yellow = 1.0 - y / 65535.0
        k = 1.0 - z / 65535.0
        return {"rgb": _cmyk_to_rgb255(c, m, yellow, k)}
    if space_id == 7:  # Lab (L: 0..10000, a/b: signed int16 -12800..12700)
        L = w / 100.0
        a = struct.unpack(">h", struct.pack(">H", x))[0] / 100.0
        b = struct.unpack(">h", struct.pack(">H", y))[0] / 100.0
        return {
            "rgb": _lab_to_rgb255(L, a, b),
            "s": "lab",
            "v": [round(L, 4), round(a, 4), round(b, 4)],
        }
    if space_id == 8:  # Grayscale (0=black, 10000=white)
        g_byte = _clamp_byte(_clamp01(w / 10000.0) * 255.0)
        return {"rgb": [g_byte, g_byte, g_byte]}
    return None


def _read_aco_section(data: bytes, offset: int) -> tuple[int, list[dict], int]:
    hdr, offset = _read_exact(data, offset, 4)
    version, count = struct.unpack(">HH", hdr)
    if version not in (1, 2):
        raise ValueError("不支持的 ACO 色板版本")
    if count > _MAX_ACO_SWATCHES:
        raise ValueError("ACO 色块数量超出安全上限")
    entries: list[dict] = []
    for _ in range(count):
        raw, offset = _read_exact(data, offset, 10)
        space_id, w, x, y, z = struct.unpack(">HHHHH", raw)
        name = ""
        if version == 2:
            raw_len, offset = _read_exact(data, offset, 4)
            (name_units,) = struct.unpack(">I", raw_len)
            name_bytes, offset = _read_exact(data, offset, name_units * 2)
            name = name_bytes.decode("utf-16-be", errors="replace").rstrip("\x00").strip()
        entry = _decode_aco_color(space_id, w, x, y, z)
        if entry is not None:
            if name:
                entry["name"] = name[:MAX_COLOR_NAME_LEN]
            if len(entries) < MAX_COLORS_PER_GROUP:
                entries.append(entry)
    return version, entries, offset


def parse_aco(data: bytes, *, group_name: str = DEFAULT_GROUP_PREFIX) -> list[dict]:
    """Parse a Photoshop ``.aco`` file (prefers v2 with names, falls back to v1)."""
    if len(data) < 4:
        raise ValueError("不是有效的 ACO 色板文件")
    version, entries, offset = _read_aco_section(data, 0)
    if version == 1 and offset + 4 <= len(data):
        try:
            v2, v2_entries, _ = _read_aco_section(data, offset)
            if v2 == 2 and v2_entries:
                entries = v2_entries
        except ValueError:
            pass
    if not entries:
        raise ValueError("ACO 文件中没有可导入的颜色")
    clean, _ = sanitize_color_groups([{"name": group_name[:MAX_GROUP_NAME_LEN], "colors": entries}])
    return clean


def _encode_aco_color(entry: dict) -> tuple[int, int, int, int, int]:
    src = entry.get("s")
    vals = entry.get("v")
    if src == "lab" and isinstance(vals, (list, tuple)) and len(vals) >= 3:
        L = max(0, min(10000, int(round(float(vals[0]) * 100.0))))
        a = max(-12800, min(12700, int(round(float(vals[1]) * 100.0))))
        b = max(-12800, min(12700, int(round(float(vals[2]) * 100.0))))
        au = struct.unpack(">H", struct.pack(">h", a))[0]
        bu = struct.unpack(">H", struct.pack(">h", b))[0]
        return (7, L, au, bu, 0)
    if src == "hsv" and isinstance(vals, (list, tuple)) and len(vals) >= 3:
        h = max(0, min(65535, int(round((float(vals[0]) % 360.0) / 360.0 * 65535.0))))
        s = max(0, min(65535, int(round(_clamp01(float(vals[1]) / 100.0) * 65535.0))))
        v = max(0, min(65535, int(round(_clamp01(float(vals[2]) / 100.0) * 65535.0))))
        return (1, h, s, v, 0)
    rgb = entry.get("rgb", (0, 0, 0))
    return (
        0,
        _clamp_byte(rgb[0]) * 257,
        _clamp_byte(rgb[1]) * 257,
        _clamp_byte(rgb[2]) * 257,
        0,
    )


def dump_aco(groups: list[dict]) -> bytes:
    """Serialize *groups* (flattened) into Photoshop ``.aco`` v1 + v2 bytes."""
    clean_groups, _ = sanitize_color_groups(groups)
    entries: list[dict] = []
    for grp in clean_groups:
        for entry in grp["colors"]:
            if not is_empty_entry(entry):
                entries.append(entry)
    count = len(entries)
    out = [struct.pack(">HH", 1, count)]
    encoded_colors = [_encode_aco_color(e) for e in entries]
    for tup in encoded_colors:
        out.append(struct.pack(">HHHHH", *tup))
    # Append v2 section carrying UTF-16BE swatch names.
    out.append(struct.pack(">HH", 2, count))
    for entry, tup in zip(entries, encoded_colors):
        out.append(struct.pack(">HHHHH", *tup))
        name_bytes, name_units = _encode_utf16be_z(entry.get("name", ""), MAX_COLOR_NAME_LEN)
        out.append(struct.pack(">I", name_units))
        out.append(name_bytes)
    return b"".join(out)


# ─────────────────────────── CLS (CLIP STUDIO PAINT) ───────────────────────────


def parse_cls(data: bytes, *, default_name: str = DEFAULT_GROUP_PREFIX) -> list[dict]:
    """Parse a CLIP STUDIO PAINT ``.cls`` (``SLCC``) color set into one group.

    Follows the reverse-engineered little-endian layout (magic ``SLCC`` +
    uint16 ``256``, UTF-8 name, channels ``<= 4``, RGBA color blocks).
    Transparent slots (alpha == 0) are skipped as empty cells.
    """
    if len(data) < 10 or data[:4] != b"SLCC":
        raise ValueError("不是有效的 CLS (CLIP STUDIO PAINT) 色板文件")
    (magic_ver,) = struct.unpack_from("<H", data, 4)
    if magic_ver != 256:
        raise ValueError("不支持的 CLS 色板版本")

    offset = 6
    raw_hdr_len, offset = _read_exact(data, offset, 4)
    (header_len,) = struct.unpack("<I", raw_hdr_len)
    if header_len > _MAX_CLS_HEADER_BYTES:
        raise ValueError("CLS 文件头长度超出安全上限")
    raw_ascii_len, offset = _read_exact(data, offset, 2)
    (ascii_len,) = struct.unpack("<H", raw_ascii_len)
    raw_ascii, offset = _read_exact(data, offset, ascii_len)
    _unused_zero, offset = _read_exact(data, offset, 4)
    raw_utf8_len, offset = _read_exact(data, offset, 2)
    (utf8_len,) = struct.unpack("<H", raw_utf8_len)
    raw_utf8, offset = _read_exact(data, offset, utf8_len)

    utf8_name = raw_utf8.decode("utf-8", errors="replace").strip()
    ascii_name = raw_ascii.decode("ascii", errors="replace").strip()
    name = (utf8_name or ascii_name or default_name)[:MAX_GROUP_NAME_LEN]

    raw_body_hdr, offset = _read_exact(data, offset, 12)
    channels, color_count, _colors_block_len = struct.unpack("<III", raw_body_hdr)
    if channels > 4:
        raise ValueError("CLS 文件通道数字段无效")
    if color_count > _MAX_CLS_COLORS:
        raise ValueError("CLS 色块数量超出安全上限")

    entries: list[dict] = []
    for _ in range(color_count):
        raw_blen, offset = _read_exact(data, offset, 4)
        (block_len,) = struct.unpack("<I", raw_blen)
        if block_len < 3 or block_len > _MAX_CLS_BLOCK_BYTES:
            raise ValueError("CLS 色块数据长度无效")
        block, offset = _read_exact(data, offset, block_len)
        alpha = block[3] if len(block) >= 4 else 255
        if len(entries) < MAX_COLORS_PER_GROUP:
            if alpha == 0:
                # Preserve CSP blank cells as visual dividers.
                entries.append({"empty": True})
            else:
                entries.append({"rgb": [block[0], block[1], block[2]]})

    # Trim trailing blank padding slots typical of fixed-size CSP color sets,
    # while keeping every internal divider cell intact.
    while entries and is_empty_entry(entries[-1]):
        entries.pop()

    if not entries:
        raise ValueError("CLS 文件中没有可导入的颜色")
    clean, _ = sanitize_color_groups([{"name": name, "colors": entries}])
    return clean


def dump_cls(groups: list[dict], *, palette_name: str = "") -> bytes:
    """Serialize *groups* (flattened) into CLIP STUDIO PAINT ``.cls`` bytes."""
    clean_groups, _ = sanitize_color_groups(groups)
    name = (palette_name or (clean_groups[0]["name"] if clean_groups else DEFAULT_GROUP_PREFIX)).strip()
    name = name[:64] or DEFAULT_GROUP_PREFIX
    ascii_bytes = "".join(ch if ord(ch) < 128 else "?" for ch in name).encode("ascii")
    utf8_bytes = name.encode("utf-8")

    colors: list[tuple[int, int, int, int]] = []
    for grp in clean_groups:
        for entry in grp["colors"]:
            if is_empty_entry(entry):
                colors.append((0, 0, 0, 0))
            else:
                rgb = entry.get("rgb", (0, 0, 0))
                colors.append((_clamp_byte(rgb[0]), _clamp_byte(rgb[1]), _clamp_byte(rgb[2]), 255))

    out = [
        b"SLCC",
        struct.pack("<H", 256),
        struct.pack("<I", len(ascii_bytes) + len(utf8_bytes) + 8),
        struct.pack("<H", len(ascii_bytes)),
        ascii_bytes,
        struct.pack("<I", 0),
        struct.pack("<H", len(utf8_bytes)),
        utf8_bytes,
        struct.pack("<III", 4, len(colors), len(colors) * 12),
    ]
    for r, g, b, a in colors:
        # CSP treats alpha=0 as an empty slot and any non-zero alpha as opaque.
        out.append(struct.pack("<IBBBBI", 8, r, g, b, a, 0))
    return b"".join(out)


# ─────────────────────────── GPL (GIMP Palette) ───────────────────────────


_GPL_LINE_RE = re.compile(r"^\s*(\d{1,3})\s+(\d{1,3})\s+(\d{1,3})(?:\s+(.*))?$")


def parse_gpl(text: str, *, default_name: str = DEFAULT_GROUP_PREFIX) -> list[dict]:
    lines = text.splitlines()
    if not lines or not lines[0].strip().startswith("GIMP Palette"):
        raise ValueError("不是有效的 GPL 色板文件")
    name = default_name
    entries: list[dict] = []
    for line in lines[1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("Name:"):
            raw_name = stripped[5:].strip()
            if raw_name:
                name = raw_name[:MAX_GROUP_NAME_LEN]
            continue
        if stripped.startswith("Columns:"):
            continue
        m = _GPL_LINE_RE.match(line)
        if not m:
            continue
        r, g, b = (_clamp_byte(int(m.group(1))), _clamp_byte(int(m.group(2))), _clamp_byte(int(m.group(3))))
        entry: dict = {"rgb": [r, g, b]}
        cname = (m.group(4) or "").strip()
        if cname:
            entry["name"] = cname[:MAX_COLOR_NAME_LEN]
        entries.append(entry)
        if len(entries) >= MAX_COLORS_PER_GROUP:
            break
    if not entries:
        raise ValueError("GPL 文件中没有可导入的颜色")
    clean, _ = sanitize_color_groups([{"name": name, "colors": entries}])
    return clean


def dump_gpl(groups: list[dict], *, palette_name: str = "") -> str:
    clean_groups, _ = sanitize_color_groups(groups)
    name = (palette_name or (clean_groups[0]["name"] if clean_groups else "Colorink")).strip()
    lines = ["GIMP Palette", f"Name: {name}", "# Exported by Colorink"]
    for grp in clean_groups:
        if len(clean_groups) > 1:
            lines.append(f"# Group: {grp['name']}")
        for entry in grp["colors"]:
            if is_empty_entry(entry):
                continue
            r, g, b = (int(v) for v in entry["rgb"][:3])
            cname = entry.get("name", "")
            if cname:
                lines.append(f"{r:3d} {g:3d} {b:3d}\t{cname}")
            else:
                lines.append(f"{r:3d} {g:3d} {b:3d}")
    return "\n".join(lines) + "\n"


# ─────────────────────────── JSON (Colorink native) ───────────────────────────


def parse_json_palettes(text: str, *, default_name: str = DEFAULT_GROUP_PREFIX) -> list[dict]:
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise ValueError("JSON 色板文件格式错误") from exc

    if isinstance(data, dict) and isinstance(data.get("groups"), list):
        clean, _ = sanitize_color_groups(data["groups"], default_prefix=default_name)
    elif isinstance(data, dict) and isinstance(data.get("colors"), list):
        clean, _ = sanitize_color_groups([data], default_prefix=default_name)
    elif isinstance(data, list):
        if data and all(isinstance(x, dict) and "colors" in x for x in data):
            clean, _ = sanitize_color_groups(data, default_prefix=default_name)
        else:
            entries = [e for item in data if (e := sanitize_color_entry(item)) is not None]
            clean, _ = sanitize_color_groups(
                [{"name": default_name, "colors": entries}], default_prefix=default_name
            )
    else:
        raise ValueError("不支持的 JSON 色板结构")

    if not clean:
        raise ValueError("JSON 文件中没有可导入的颜色组")
    return clean


def dump_json_palettes(groups: list[dict], *, active_id: str = "") -> str:
    clean_groups, clean_active = sanitize_color_groups(groups, active_id)
    payload = {
        "schema": COLOR_GROUPS_SCHEMA,
        "format": "colorink-palettes",
        "activeGroupId": clean_active,
        "groups": clean_groups,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


# ─────────────────────────── Unified file I/O ───────────────────────────


def import_palettes_file(path: str) -> list[dict]:
    """Read any supported swatch file (``.ase`` / ``.aco`` / ``.cls`` / ``.gpl`` / ``.json``)."""
    if not path or not os.path.isfile(path):
        raise ValueError("文件不存在")
    if os.path.getsize(path) > _MAX_FILE_BYTES:
        raise ValueError("色板文件过大")
    ext = os.path.splitext(path)[1].lower()
    stem = os.path.splitext(os.path.basename(path))[0].strip() or DEFAULT_GROUP_PREFIX

    if ext == ".ase":
        with open(path, "rb") as fh:
            return parse_ase(fh.read(), default_name=stem)
    if ext == ".aco":
        with open(path, "rb") as fh:
            return parse_aco(fh.read(), group_name=stem)
    if ext == ".cls":
        with open(path, "rb") as fh:
            return parse_cls(fh.read(), default_name=stem)
    if ext == ".gpl":
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
            return parse_gpl(fh.read(), default_name=stem)
    if ext == ".json":
        with open(path, "r", encoding="utf-8-sig") as fh:
            return parse_json_palettes(fh.read(), default_name=stem)
    raise ValueError(f"不支持的文件格式：{ext or '无后缀'}")


def export_palettes_file(path: str, groups: list[dict], *, active_id: str = "") -> None:
    """Atomically write *groups* in the format implied by *path*'s extension."""
    clean_groups, clean_active = sanitize_color_groups(groups, active_id)
    if not clean_groups:
        raise ValueError("没有可导出的颜色组")
    if len(clean_groups) > MAX_GROUPS:
        clean_groups = clean_groups[:MAX_GROUPS]
    ext = os.path.splitext(path)[1].lower()
    if ext == ".ase":
        payload = dump_ase(clean_groups)
    elif ext == ".aco":
        payload = dump_aco(clean_groups)
    elif ext == ".cls":
        payload = dump_cls(clean_groups)
    elif ext == ".gpl":
        payload = dump_gpl(clean_groups).encode("utf-8")
    elif ext == ".json":
        payload = dump_json_palettes(clean_groups, active_id=clean_active).encode("utf-8")
    else:
        raise ValueError(f"不支持的导出格式：{ext or '无后缀'}")
    _atomic_write_bytes(path, payload)
