"""Unit tests for core.color_text_parser (multi-format color text parsing)."""

import pytest

from core.color_text_parser import format_parsed_preview, parse_color_text


@pytest.mark.parametrize(
    "raw, expected_space, expected_vals",
    [
        ("#f0a", "rgb", (255.0, 0.0, 170.0)),
        ("#3A9BD9", "rgb", (58.0, 155.0, 217.0)),
        ("3a9bd9", "rgb", (58.0, 155.0, 217.0)),
        ("  rgb(10, 20, 30)  ", "rgb", (10.0, 20.0, 30.0)),
        ("rgba(10, 20, 30, 0.5)", "rgb", (10.0, 20.0, 30.0)),
        ("rgb(100% 50% 0%)", "rgb", (255.0, 127.5, 0.0)),
        ("12, 34, 56", "rgb", (12.0, 34.0, 56.0)),
        ("hsv(210, 50%, 80%)", "hsv", (210.0, 50.0, 80.0)),
        ("hsv(390, 25, 90)", "hsv", (30.0, 25.0, 90.0)),
        # Colorink Color.from_space("hls", ...) takes (h, l, s)!
        ("hsl(120, 80%, 40%)", "hls", (120.0, 40.0, 80.0)),
        ("hls(120, 40%, 80%)", "hls", (120.0, 40.0, 80.0)),
        ("lab(55, -20, 30)", "lab", (55.0, -20.0, 30.0)),
        ("lab(55% -20 30)", "lab", (55.0, -20.0, 30.0)),
        ("oklab(0.65 -0.1 0.08)", "oklab", (0.65, -0.1, 0.08)),
        ("oklab(65% -0.1 0.08)", "oklab", (0.65, -0.1, 0.08)),
        ("oklch(0.7 0.15 240)", "oklch", (0.7, 0.15, 240.0)),
        ("oklch(70% 0.15 240deg)", "oklch", (0.7, 0.15, 240.0)),
        ("oklch(0.7 0.15 240 / 0.8)", "oklch", (0.7, 0.15, 240.0)),
    ],
)
def test_parse_color_text_valid_formats(raw, expected_space, expected_vals):
    res = parse_color_text(raw)
    assert res is not None, f"failed to parse {raw!r}"
    space, vals = res
    assert space == expected_space
    assert vals == pytest.approx(expected_vals, abs=1e-6)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "bad",
        "#12345",
        "#ZZZZZZ",
        "rgb(300, 0, 0)",
        "rgb(50%, 100, 0)",
        "hsl(120, 120%, 50%)",
        "lab(120, 0, 0)",
        "oklab(1.2, 0.9, 0.0)",
        "oklch(0.7, 0.9, 120)",
        "cmyk(0, 100, 100, 0)",
        "hello world",
        "12, 34",
        None,
    ],
)
def test_parse_color_text_invalid_returns_none(raw):
    assert parse_color_text(raw) is None


def test_format_parsed_preview():
    assert format_parsed_preview("rgb", (58, 155, 217)) == "#3A9BD9"
    assert format_parsed_preview("hsv", (210, 50, 80)) == "hsv(210, 50%, 80%)"
    assert format_parsed_preview("hls", (120, 40, 80)) == "hsl(120, 80%, 40%)"
    assert format_parsed_preview("lab", (55, -20, 30)) == "lab(55, -20, 30)"
    assert format_parsed_preview("oklab", (0.65, -0.1, 0.08)) == "oklab(0.650, -0.100, 0.080)"
    assert format_parsed_preview("oklch", (0.7, 0.15, 240)) == "oklch(0.700, 0.150, 240°)"
