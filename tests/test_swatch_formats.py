"""Round-trip and robustness tests for ASE, ACO, GPL and JSON swatch codecs."""

from __future__ import annotations

import os
import struct

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import color_groups as cg
from core import swatch_formats as sf


def _sample_groups() -> list[dict]:
    return [
        {
            "id": "grp_1",
            "name": "角色肤色",
            "colors": [
                {"rgb": [243, 210, 193], "name": "亮面"},
                {"rgb": [180, 120, 100], "name": "阴影", "s": "lab", "v": [55.0, 22.5, 19.25]},
            ],
        },
        {
            "id": "grp_2",
            "name": "冷光环境",
            "colors": [
                {"rgb": [42, 95, 168], "name": "天空"},
                {"rgb": [15, 25, 45], "s": "oklch", "v": [0.22, 0.05, 260.0]},
            ],
        },
    ]


def test_ase_multi_group_round_trip():
    raw = sf.dump_ase(_sample_groups())
    assert raw[:4] == b"ASEF"
    parsed = sf.parse_ase(raw)
    assert len(parsed) == 2
    assert parsed[0]["name"] == "角色肤色"
    assert parsed[0]["colors"][0]["rgb"] == [243, 210, 193]
    assert parsed[0]["colors"][0]["name"] == "亮面"
    # LAB precision survives ASE round-trip.
    lab_entry = parsed[0]["colors"][1]
    assert lab_entry["s"] == "lab"
    assert abs(lab_entry["v"][0] - 55.0) < 0.01
    assert abs(lab_entry["v"][1] - 22.5) < 0.01
    assert parsed[1]["name"] == "冷光环境"
    assert parsed[1]["colors"][0]["rgb"] == [42, 95, 168]


def test_ase_decodes_cmyk_gray_and_ungrouped_entries():
    def _entry(name: str, model: bytes, payload: bytes) -> bytes:
        nb = (name + "\x00").encode("utf-16-be")
        body = struct.pack(">H", len(nb) // 2) + nb + model + payload + struct.pack(">H", 2)
        return struct.pack(">HI", 0x0001, len(body)) + body

    b1 = _entry("纯红CMYK", b"CMYK", struct.pack(">ffff", 0.0, 1.0, 1.0, 0.0))
    b2 = _entry("中灰", b"Gray", struct.pack(">f", 0.5))
    raw = b"ASEF" + struct.pack(">HHI", 1, 0, 2) + b1 + b2

    groups = sf.parse_ase(raw, default_name="导入组")
    assert len(groups) == 1
    assert groups[0]["name"] == "导入组"
    assert groups[0]["colors"][0]["rgb"] == [255, 0, 0]
    assert groups[0]["colors"][0]["name"] == "纯红CMYK"
    assert abs(groups[0]["colors"][1]["rgb"][0] - 128) <= 1


def test_ase_rejects_invalid_and_truncated_data():
    with pytest.raises(ValueError):
        sf.parse_ase(b"BAD!")
    with pytest.raises(ValueError):
        sf.parse_ase(b"ASEF" + struct.pack(">HHI", 1, 0, 1) + struct.pack(">HI", 0xC001, 100) + b"x")


def test_aco_v2_round_trip_with_rgb_lab_and_hsb():
    groups = [
        {
            "id": "grp_1",
            "name": "PS测试",
            "colors": [
                {"rgb": [255, 128, 0], "name": "暖橙"},
                {"rgb": [180, 120, 100], "name": "皮肤暗部", "s": "lab", "v": [55.0, 22.5, 19.25]},
                {"rgb": [0, 255, 255], "name": "青色", "s": "hsv", "v": [180.0, 100.0, 100.0]},
            ],
        }
    ]
    raw = sf.dump_aco(groups)
    parsed = sf.parse_aco(raw, group_name="我的色板")
    assert len(parsed) == 1
    assert parsed[0]["name"] == "我的色板"
    c0, c1, c2 = parsed[0]["colors"]
    assert c0["rgb"] == [255, 128, 0] and c0["name"] == "暖橙"
    assert c1["s"] == "lab" and c1["name"] == "皮肤暗部"
    assert abs(c1["v"][0] - 55.0) < 0.02 and abs(c1["v"][1] - 22.5) < 0.02
    assert c2["s"] == "hsv" and c2["name"] == "青色"
    assert abs(c2["v"][0] - 180.0) < 0.05


def test_aco_v1_fallback_and_cmyk_grayscale():
    # Build a v1-only ACO with RGB red, inverted Adobe CMYK cyan, and Grayscale black/white.
    swatches = [
        (0, 65535, 0, 0, 0),            # RGB red
        (2, 0, 65535, 65535, 65535),    # Adobe CMYK cyan (inverted)
        (8, 0, 0, 0, 0),                # Grayscale 0 = black
        (8, 10000, 0, 0, 0),            # Grayscale 10000 = white
    ]
    raw = struct.pack(">HH", 1, len(swatches)) + b"".join(struct.pack(">HHHHH", *s) for s in swatches)
    groups = sf.parse_aco(raw, group_name="旧版PS")
    colors = groups[0]["colors"]
    assert colors[0]["rgb"] == [255, 0, 0]
    assert colors[1]["rgb"] == [0, 255, 255]
    assert colors[2]["rgb"] == [0, 0, 0]
    assert colors[3]["rgb"] == [255, 255, 255]


def test_aco_rejects_bad_version():
    with pytest.raises(ValueError):
        sf.parse_aco(struct.pack(">HH", 9, 1) + b"\x00" * 10)


def test_cls_round_trip_and_preserves_divider_spacers():
    raw = sf.dump_cls([_sample_groups()[0]])
    assert raw[:4] == b"SLCC"
    assert struct.unpack_from("<H", raw, 4)[0] == 256
    parsed = sf.parse_cls(raw)
    assert len(parsed) == 1
    assert parsed[0]["name"] == "角色肤色"
    assert [c["rgb"] for c in parsed[0]["colors"]] == [[243, 210, 193], [180, 120, 100]]

    # Craft a CLS with internal divider spacers (alpha=0) AND trailing padding.
    ascii_name = b"Test"
    utf8_name = "肤色测试".encode("utf-8")
    blocks = [
        struct.pack("<IBBBBI", 8, 12, 34, 56, 255, 0),
        struct.pack("<IBBBBI", 8, 0, 0, 0, 0, 0),
        struct.pack("<IBBBBI", 8, 0, 0, 0, 0, 0),
        struct.pack("<IBBBBI", 8, 200, 100, 80, 255, 0),
        struct.pack("<IBBBBI", 8, 0, 0, 0, 0, 0),  # trailing padding
    ]
    crafted = (
        b"SLCC"
        + struct.pack("<HIH", 256, len(ascii_name) + len(utf8_name) + 8, len(ascii_name))
        + ascii_name
        + struct.pack("<IH", 0, len(utf8_name))
        + utf8_name
        + struct.pack("<III", 4, len(blocks), len(blocks) * 12)
        + b"".join(blocks)
    )
    loaded = sf.parse_cls(crafted)
    assert loaded[0]["name"] == "肤色测试"
    assert loaded[0]["colors"] == [
        {"rgb": [12, 34, 56]},
        {"empty": True},
        {"empty": True},
        {"rgb": [200, 100, 80]},
    ]

    # Round-trip back to CLS preserves internal spacers as alpha=0.
    reexported = sf.dump_cls(loaded)
    reparsed = sf.parse_cls(reexported)
    assert reparsed[0]["colors"] == loaded[0]["colors"]

    # Formats without empty slots skip spacers instead of emitting fake black.
    ase_groups = sf.parse_ase(sf.dump_ase(loaded))
    assert [c["rgb"] for c in ase_groups[0]["colors"]] == [[12, 34, 56], [200, 100, 80]]
    aco_groups = sf.parse_aco(sf.dump_aco(loaded))
    assert [c["rgb"] for c in aco_groups[0]["colors"]] == [[12, 34, 56], [200, 100, 80]]
    gpl_groups = sf.parse_gpl(sf.dump_gpl(loaded))
    assert [c["rgb"] for c in gpl_groups[0]["colors"]] == [[12, 34, 56], [200, 100, 80]]
    # Native JSON preserves even trailing spacers losslessly.
    with_trailing = [{"id": "g", "name": "含尾空", "colors": [{"rgb": [1, 2, 3]}, {"empty": True}]}]
    assert sf.parse_json_palettes(sf.dump_json_palettes(with_trailing))[0]["colors"] == [
        {"rgb": [1, 2, 3]}, {"empty": True}
    ]


def test_cls_rejects_bad_header_or_channels():
    with pytest.raises(ValueError):
        sf.parse_cls(b"NOPE" + b"\x00" * 16)
    with pytest.raises(ValueError):
        sf.parse_cls(b"SLCC" + struct.pack("<H", 99) + b"\x00" * 20)
    bad_ch = (
        b"SLCC"
        + struct.pack("<HIH", 256, 10, 1) + b"a"
        + struct.pack("<IH", 0, 1) + b"a"
        + struct.pack("<III", 5, 0, 0)
    )
    with pytest.raises(ValueError):
        sf.parse_cls(bad_ch)


def test_gpl_and_json_round_trip():
    src = _sample_groups()
    gpl_text = sf.dump_gpl([src[0]])
    parsed_gpl = sf.parse_gpl(gpl_text)
    assert parsed_gpl[0]["name"] == "角色肤色"
    assert parsed_gpl[0]["colors"][0] == {"rgb": [243, 210, 193], "name": "亮面"}

    json_text = sf.dump_json_palettes(src, active_id="grp_2")
    parsed_json = sf.parse_json_palettes(json_text)
    assert len(parsed_json) == 2
    assert parsed_json[1]["colors"][1]["s"] == "oklch"
    assert abs(parsed_json[1]["colors"][1]["v"][0] - 0.22) < 1e-6


@pytest.mark.parametrize("ext", [".ase", ".aco", ".cls", ".gpl", ".json"])
def test_file_io_and_non_destructive_store_import(tmp_path, ext):
    store = cg.ColorGroupsStore()
    existing = store.create_group("原有组")
    store.add_color(existing["id"], {"rgb": [1, 2, 3]})

    path = str(tmp_path / f"sample{ext}")
    sf.export_palettes_file(path, _sample_groups())
    incoming = sf.import_palettes_file(path)
    imported = store.import_groups(incoming)
    assert imported
    # Existing group is never overwritten.
    assert store.groups[0]["name"] == "原有组"
    assert store.groups[0]["colors"][0]["rgb"] == [1, 2, 3]
    assert len({g["id"] for g in store.groups}) == len(store.groups)


def test_extension_helper_appends_missing_ext():
    from ui.color_groups import ensure_palette_extension, safe_palette_filename

    assert ensure_palette_extension("C:/tmp/my_set", "Photoshop 色板 (*.aco)") == "C:/tmp/my_set.aco"
    assert ensure_palette_extension("C:/tmp/my_set", "CLIP STUDIO PAINT 色板 (*.cls)") == "C:/tmp/my_set.cls"
    assert ensure_palette_extension("C:/tmp/my_set.ase", "Photoshop 色板 (*.aco)") == "C:/tmp/my_set.ase"
    assert safe_palette_filename('角色/肤色:v1?') == "角色_肤色_v1_"
