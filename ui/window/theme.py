"""Theme application for the main window.

Extracted from ``ui.main_window``: applies the resolved UI theme, slider
visual theme and per-widget geometry/stylesheet updates.
"""

from ui.lazy_views import mounted
from functools import lru_cache
from math import ceil
from typing import Any, cast

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor, QFontMetricsF

from core import config

from ui.border_themes import (
    get_border_theme,
    resolve_border_theme,
)
from ui.window.color_updates import apply_slider_bleed, slider_readout_value, slider_unit, slider_value_formatter
from ui.window.lab_pages import standalone_lab_pages
from ui.window.picker_elements import lab_config, primary_config
from ui.chrome_opacity import (
    CHROME_OPACITY_MAX,
    resolve_chrome_opacity,
    with_opacity,
)
from ui.dialog_theme import dialog_qss
from ui import window_layout
from ui.panels.drag import PanelTitleBar
from ui.picker_panes import visible_picker_chrome_height
from ui.ringless_mode import RINGLESS_ACTIVE_BORDER
from ui.slider_themes import get_slider_theme, resolve_slider_theme
from ui.theme_contrast import (
    build_mode_button_css,
    derive_chrome_palette,
)
from ui.theme_resolver import (
    EffectiveAppearance,
    resolve_effective_appearance,
)
from ui.window_layout import snap_border_width
from ui.widgets import (
    GradientSlider,
    _title_bar_content_offset,
    _visible_title_bar_height,
)


def _set_css(widget, css: str) -> None:
    """Assign a stylesheet only when it actually changed.

    Qt re-polishes the whole subtree on every assignment, and a full theme
    pass writes ~50 sheets. Re-running that on each resize event (nothing
    style-related changes while dragging a window) is what made the drag
    stutter: 4240 assignments over 80 passes, each cascading thousands of
    polish events through the app event filter.
    """
    if getattr(widget, "_cached_css", None) == css:
        return
    widget._cached_css = css
    widget.setStyleSheet(css)


def _apply_floating_panel_chrome(owner, chrome) -> None:
    """Style shared windows once, including LAB pages between mounts."""
    floating = getattr(owner, "floating_windows", None)
    windows = floating().values() if callable(floating) else ()
    panels = {id(page): page for page in standalone_lab_pages(owner)}
    for window in {id(win): win for win in windows}.values():
        try:
            window.apply_chrome(chrome)
            pids = window.panel_ids
        except (RuntimeError, AttributeError):
            continue
        for pid in pids:
            try:
                panel = window.panel(pid)
            except (RuntimeError, AttributeError):
                continue
            if panel is not None:
                panels[id(panel)] = panel
    for panel in panels.values():
        try:
            apply = getattr(panel, "apply_chrome", None)
            if callable(apply):
                apply(chrome)
        except RuntimeError:
            continue


@lru_cache(maxsize=128)
def _readout_text_width(font, minimum, maximum, formatter):
    # Measure once per font and range, including signs,
    # fractional digits and proportional numerals, never during a slider drag.
    metrics = QFontMetricsF(font)
    return max(metrics.horizontalAdvance(formatter(n)) for n in range(minimum, maximum + 1))


def _fit_slider_columns(owner, scale, theme):
    """Measure after QSS polish, including hidden/torn-off slider groups."""
    letters = getattr(owner, "slider_labels", {}).values()
    letter_width = ceil(12 * scale * theme["channel_label_width_factor"])
    for label in letters:
        label.ensurePolished()
        letter_width = max(letter_width, label.sizeHint().width())
    for label in letters:
        label.setFixedWidth(letter_width)

    # Share a compact column across groups. Only grow it if the styled
    # numbers themselves (including signs and decimals) need more.
    style = owner._slider_readout_style
    column_width = 0
    for channel, (slider, label) in owner.slider_widgets.items():
        label.ensurePolished()
        formatter = slider_value_formatter(channel, style)
        label.setText(formatter(slider_readout_value(channel, slider)))
        text_width = _readout_text_width(
            label.font(), slider.minimum(), slider.maximum(), formatter)
        margins = label.contentsMargins()
        width = ceil(text_width * theme["value_label_width_factor"]) + margins.left() + margins.right()
        column_width = max(column_width, width)
    for _, label in owner.slider_widgets.values():
        label.setFixedWidth(column_width)


def _title_bar_visible_in_window(owner, title_bar) -> bool:
    """Whether *title_bar* counts as shown (even before the window is first shown)."""
    if hasattr(title_bar, "isHidden"):
        try:
            win_vis = getattr(owner, "isVisible", None)
            if callable(win_vis) and not win_vis():
                return not bool(title_bar.isHidden())
        except RuntimeError:
            pass
    return bool(title_bar.isVisible())


def resolve_window_frame_metrics(
    cfg: dict,
    border_theme: dict,
    title_bar_visible: bool,
    ratio: float,
) -> tuple[int, bool, bool]:
    """Return ``(win_bw, title_inset, needs_top_frame)`` for outer window frames.

    When ``showWindowBorder`` is False, all four edges collapse to 0px and both
    ``title_inset`` and ``needs_top_frame`` stay False (even when ``showTitleBar``
    is also False or the border theme normally insets the title bar).
    """
    if not bool(cfg.get("showWindowBorder", True)):
        return 0, False, False
    raw_bw = max(0, int(cast(int, border_theme.get("window_border_width", 4))))
    win_bw = snap_border_width(raw_bw, ratio)
    title_inset = bool(border_theme.get("title_bar_inset", False))
    needs_top_frame = win_bw > 0 and (title_inset or not bool(title_bar_visible))
    return win_bw, title_inset, needs_top_frame


def resolve_style_tokens(owner, scale=None) -> dict[str, Any]:
    """Compute immutable appearance, border, slider, and font tokens (no widget mutations)."""
    if scale is None:
        scale = owner.cfg.get("uiScale", 100) / 100.0
    slider_theme, border_theme = owner._theme_presets()
    ratio = owner._device_ratio()
    title_visible = _title_bar_visible_in_window(owner, owner.title_bar)
    win_bw, title_inset, needs_top_frame = resolve_window_frame_metrics(
        owner.cfg, border_theme, title_visible, ratio
    )

    eff = owner.effective_appearance()
    bg = eff.bg
    text = eff.text
    border_color = eff.border
    bar_bg = eff.bar_bg

    palette = derive_chrome_palette(bg, bar_bg, border_color)
    channel_text_color = palette["channel_text"]
    input_bg = palette["input_bg"]
    input_border = palette["input_border"]
    handle_border_global = "#999999" if QColor(text).lightness() < 128 else "#b0b0b0"

    border = resolve_border_theme(
        border_theme,
        chrome_border=border_color,
        input_bg=input_bg,
        input_border=input_border,
        text=text,
        bg=bg,
        bar_bg=bar_bg,
    )
    resolved_slider = resolve_slider_theme(slider_theme, bg=bg)
    win_radius = border["window_border_radius"]
    win_border_color = border["window_border_color"]

    chrome_opacity = resolve_chrome_opacity(owner.cfg)
    chrome_bg = with_opacity(bg, chrome_opacity)
    chrome_bar_bg = with_opacity(bar_bg, chrome_opacity)
    chrome_win_border = with_opacity(win_border_color, chrome_opacity)
    chrome_divider = with_opacity(border["title_bar_divider_color"], chrome_opacity)
    value_border_css = (
        f"{border['value_box_border_width']}px solid {border['value_box_border']}"
        if border["value_box"] and border["value_box_border_width"] > 0
        else "none"
    )
    value_bg_css = border["value_box_bg"] if border["value_box"] else "transparent"
    value_text_css = border["value_box_text"]

    font_factor = (owner.cfg.get("fontSize", 100) / 100.0) * scale
    lbl_font_size = int(11 * font_factor)
    val_font_size = int(cast(int, slider_theme["value_font_size"]) * font_factor)
    slider_font = '"Segoe UI"'
    if eff.slider_style == "csp":
        slider_font = '"SimSun", "Times New Roman", ' + slider_font
        if not border["value_box"]:
            value_text_css = channel_text_color
    elif eff.slider_style == "sai":
        slider_font = '"Arial", ' + slider_font
    label_bottom = round(cast(int, slider_theme["label_bottom_padding"]) * scale)

    return {
        "scale": scale,
        "ratio": ratio,
        "slider_theme": slider_theme,
        "border_theme": border_theme,
        "resolved_slider": resolved_slider,
        "border": border,
        "eff": eff,
        "bg": bg,
        "text": text,
        "border_color": border_color,
        "bar_bg": bar_bg,
        "palette": palette,
        "channel_text_color": channel_text_color,
        "input_bg": input_bg,
        "border_color_input": input_border,
        "handle_border_global": handle_border_global,
        "win_bw": win_bw,
        "title_inset": title_inset,
        "needs_top_frame": needs_top_frame,
        "win_radius": win_radius,
        "win_border_color": win_border_color,
        "chrome_opacity": chrome_opacity,
        "chrome_bg": chrome_bg,
        "chrome_bar_bg": chrome_bar_bg,
        "chrome_win_border": chrome_win_border,
        "chrome_divider": chrome_divider,
        "value_border_css": value_border_css,
        "value_bg_css": value_bg_css,
        "value_text_css": value_text_css,
        "title_text_color": palette["bar_text"],
        "hover_bg": palette["bar_hover_bg"],
        "font_factor": font_factor,
        "lbl_font_size": lbl_font_size,
        "val_font_size": val_font_size,
        "slider_font": slider_font,
        "label_bottom": label_bottom,
        "fs_settings": max(6, int(14 * font_factor / ratio)),
        "fs_title": max(6, int(11 * font_factor / ratio)),
        "fs_min": max(5, int(10 * font_factor / ratio)),
        "fs_close": max(6, int(14 * font_factor / ratio)),
    }


def _apply_window_chrome_styles(owner, tokens: dict[str, Any]) -> None:
    """Build PanelChrome, sync floating hosts/bars, and apply main window QSS."""
    from ui.panels.floating import PanelChrome

    scale = tokens["scale"]
    border = tokens["border"]
    palette = tokens["palette"]
    win_bw = tokens["win_bw"]
    win_radius = tokens["win_radius"]
    chrome_bg = tokens["chrome_bg"]
    chrome_bar_bg = tokens["chrome_bar_bg"]
    chrome_win_border = tokens["chrome_win_border"]
    chrome_divider = tokens["chrome_divider"]
    title_text_color = tokens["title_text_color"]
    hover_bg = tokens["hover_bg"]
    fs_settings = tokens["fs_settings"]
    fs_title = tokens["fs_title"]

    win_border_css = f"{win_bw}px solid {chrome_win_border}" if win_bw > 0 else "none"
    top_border = win_border_css if tokens["needs_top_frame"] else "none"
    tb_divider_w = int(border["title_bar_divider_width"])
    title_divider_css = f"{tb_divider_w}px solid {chrome_divider}" if tb_divider_w > 0 else "none"

    owner._floating_chrome = PanelChrome(
        background=chrome_bg,
        border_color=chrome_win_border,
        border_width=win_bw,
        radius=int(win_radius),
        text=tokens["text"],
        bar_bg=tokens["bar_bg"],
        bar_text=title_text_color,
        divider_color=border["title_bar_divider_color"],
        divider_width=tb_divider_w,
        scale=scale,
        font_size=fs_title,
        opacity=tokens["chrome_opacity"] / 100.0,
        title_inset=tokens["title_inset"],
        grip_gap=max(2, int(4 * scale)),
        content_margins=(int(4 * scale), int(6 * scale), int(4 * scale), int(6 * scale)),
        top_gap=max(0, int(owner.cfg.get("panelTopGap", 6) * scale)),
        diff_space=max(0, int(owner.cfg.get("sliderDiffSpace", 8) * scale)),
        tab_style=str(border["tab_style"]),
        tab_border_color=str(palette["tab_border"]),
        tab_accent_bg=str(palette["tab_accent_bg"]),
        tab_accent_border=str(palette["tab_accent_border"]),
        button_radius=int(border["button_radius"]),
        mode_btn_bg=str(palette["mode_btn_bg"]),
        mode_btn_fg=str(palette["mode_btn_fg"]),
        mode_btn_border=str(palette["mode_btn_border"]),
        swatch_shape=str(border["swatch_shape"]),
        swatch_inactive_border=str(palette["swatch_inactive_border"]),
        wheel_style=str(border["wheel_style"]),
        wheel_ring_border=str(border["wheel_ring_border_color"]),
        wheel_slice_border=str(border["wheel_slice_border_color"]),
        groove_border_w=int(border["groove_border_width"]),
        groove_border_color=str(border["groove_border_color"]),
        groove_inner_border_w=int(border["groove_inner_border_width"]),
        groove_inner_border_color=str(border["groove_inner_border_color"]),
    )
    for attr in ("panel_host", "picker_drop", "picker_tab_bar", "wheel_grip_bar"):
        widget = getattr(owner, attr, None)
        if widget is not None:
            widget.apply_chrome(owner._floating_chrome)
    picker_gap = getattr(owner, "picker_top_gap", None)
    if picker_gap is not None:
        picker_gap.setFixedHeight(max(0, int(owner._floating_chrome.top_gap)))
    _apply_floating_panel_chrome(owner, owner._floating_chrome)
    dialogs_css = dialog_qss(
        bg=tokens["bg"],
        bar_bg=tokens["bar_bg"],
        font_size=max(12, int(tokens["lbl_font_size"]) + 1),
    )

    from ui.surface_policy import SurfacePolicy
    win_radius = SurfacePolicy.apply(owner, opacity=tokens["chrome_opacity"] / 100,
                                     radius=win_radius, resize_layer=True)
    _set_css(owner, f"""
        QWidget#CentralWidget {{
            background-color: {chrome_bg};
            border-left: {win_border_css};
            border-right: {win_border_css};
            border-bottom: {win_border_css};
            border-top: {top_border};
            border-radius: {win_radius}px;
        }}
        TitleBar {{
            background-color: {chrome_bar_bg};
            color: {title_text_color};
            border-bottom: {title_divider_css};
        }}
        TitleBar QLabel {{
            color: {title_text_color};
            font-size: {fs_title}px;
            font-weight: bold;
            font-family: "Segoe UI";
        }}
        TitleBar QPushButton {{
            color: {title_text_color};
            font-size: {fs_settings}px;
        }}
        TitleBar QPushButton:hover {{
            background-color: {hover_bg};
            border-radius: 2px;
        }}
        QLabel {{
            color: {tokens["text"]};
            font-size: {tokens["lbl_font_size"]}px;
        }}
        QLabel#ChannelLabel {{
            color: {tokens["channel_text_color"]};
            font-family: {tokens["slider_font"]};
            font-weight: {tokens["slider_theme"]["channel_label_weight"]};
            font-size: {tokens["lbl_font_size"]}px;
            padding-bottom: {tokens["label_bottom"]}px;
        }}
        QSlider::groove:horizontal {{
            height: {int(6 * scale)}px;
            background: transparent;
        }}
        QSlider::handle:horizontal {{
            background: #ffffff;
            border: 1px solid {tokens["handle_border_global"]};
            width: {int(6 * scale)}px;
            height: {int(14 * scale)}px;
            margin-top: {-int(4 * scale)}px;
            margin-bottom: {-int(4 * scale)}px;
            border-radius: {int(3 * scale)}px;
        }}
        QSlider::handle:horizontal:hover {{
            background: #eaeaea;
            border-color: #5a94e2;
        }}
        {dialogs_css}
    """)


def _apply_slider_and_label_styles(owner, tokens: dict[str, Any]) -> None:
    """Style slider readouts, scale GradientSliders, apply bleed and group frames."""
    scale = tokens["scale"]
    slider_theme = tokens["slider_theme"]
    resolved_slider = tokens["resolved_slider"]
    border = tokens["border"]
    eff = tokens["eff"]
    bg = tokens["bg"]
    border_color = tokens["border_color_input"]
    value_bg_css = tokens["value_bg_css"]
    value_text_css = tokens["value_text_css"]
    value_border_css = tokens["value_border_css"]
    font_factor = tokens["font_factor"]
    label_bottom = tokens["label_bottom"]

    val_radius = max(0, int(3 * scale * float(cast(float, slider_theme["value_label_radius_factor"]))))
    pad_y, pad_x = cast(tuple[int, int], slider_theme["value_label_padding"])
    pad_y = round(pad_y * scale)
    pad_x = max(1, round(pad_x * scale))
    val_align = {
        "right": Qt.AlignmentFlag.AlignRight,
        "center": Qt.AlignmentFlag.AlignHCenter,
    }.get(str(slider_theme.get("value_label_align", "left")), Qt.AlignmentFlag.AlignLeft)
    val_align |= Qt.AlignmentFlag.AlignVCenter
    owner._slider_readout_style = eff.slider_style
    brightness_label = getattr(owner, "slider_labels", {}).get("V_hsv")
    if brightness_label is not None:
        brightness_label.setText("B" if eff.slider_style == "ps" else "V")
    for chan, (slider, val_label) in owner.slider_widgets.items():
        val_label.setAlignment(val_align)
        if hasattr(val_label, "set_stepper_style"):
            val_label.set_stepper_style(
                value_text_css,
                value_bg_css if border["value_box"] else bg,
                border["value_box_border"] if border["value_box"] else border_color,
                val_radius,
                eff.slider_style,
            )
        unit = getattr(val_label, "unit_label", None)
        if unit is not None:
            unit.setText(slider_unit(chan))
            unit.setFixedWidth(ceil(10 * font_factor))
            unit.setVisible(eff.slider_style == "ps" and not slider.isHidden())
        _set_css(val_label, f"""
            background-color: {value_bg_css};
            border: {value_border_css};
            border-radius: {val_radius}px;
            color: {value_text_css};
            font-family: {tokens["slider_font"]};
            font-size: {tokens["val_font_size"]}px;
            padding: {pad_y}px {pad_x}px {pad_y + label_bottom}px;
        """)

    _fit_slider_columns(owner, scale, slider_theme)

    for _chan, (slider, _val_label) in owner.slider_widgets.items():
        if isinstance(slider, GradientSlider):
            slider.update_scale(scale, resolved_slider, border)

    spend = 0
    caret_height = 0
    for _chan, (slider, _val_label) in owner.slider_widgets.items():
        if isinstance(slider, GradientSlider):
            spend = max(spend, int(round(slider._cursor_pad())))
            if resolved_slider["handle_tri_style"] == "caret":
                caret_height = max(caret_height, slider._triangle_extent())
    apply_slider_bleed(owner, spend)

    frame_mode = str(border["group_frame"])
    gf_w = int(border["group_frame_width"])
    gf_color = border["group_frame_color"]
    gf_radius = int(border["group_frame_radius"])
    gf_pad = max(0, int(border["group_frame_padding"] * scale))
    gf_pad_y = int(border["group_frame_padding_y"] * scale)
    last_line_group = None
    if frame_mode == "line":
        shown = []
        for group in config.sorted_slider_groups(owner.cfg):
            if group in config.TOOL_GROUPS:
                continue
            candidate = getattr(owner, "slider_containers", {}).get(group)
            if candidate is None:
                continue
            parent = candidate.parentWidget()
            visible = candidate.isVisibleTo(parent) if parent is not None else candidate.isVisible()
            if visible:
                shown.append(group)
        last_line_group = shown[-1] if shown else None
    for group in [g for g in config.SLIDER_GROUPS if g not in config.TOOL_GROUPS]:
        container = getattr(owner, "slider_containers", {}).get(group)
        if container is None:
            continue
        container.setObjectName("SliderGroupFrame")
        lay = container.layout()
        if frame_mode == "box" and gf_w > 0:
            container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            _set_css(
                container,
                f"QWidget#SliderGroupFrame {{ background: transparent;"
                f" border: {gf_w}px solid {gf_color};"
                f" border-radius: {gf_radius}px; }}",
            )
            if lay is not None:
                inset_x, inset_y = gf_w + gf_pad, gf_w + gf_pad_y
                lay.setContentsMargins(inset_x, inset_y + caret_height, inset_x, inset_y)
        elif frame_mode == "line" and gf_w > 0 and group != last_line_group:
            container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            _set_css(
                container,
                f"QWidget#SliderGroupFrame {{ background: transparent;"
                f" border: none; border-bottom: {gf_w}px solid {gf_color}; }}",
            )
            if lay is not None:
                lay.setContentsMargins(0, 0, 0, gf_w + gf_pad_y)
        else:
            container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
            _set_css(container, "")
            if lay is not None:
                lay.setContentsMargins(0, 0, 0, 0)
        if lay is not None:
            lay.invalidate()
        container.updateGeometry()


def _apply_title_bar_and_control_styles(owner, tokens: dict[str, Any]) -> None:
    """Style title bar buttons, swatches, pickers, readouts, and tool panels."""
    scale = tokens["scale"]
    border = tokens["border"]
    palette = tokens["palette"]
    bg = tokens["bg"]
    text = tokens["text"]
    border_color = tokens["border_color_input"]
    chrome_opacity = tokens["chrome_opacity"]
    title_text_color = tokens["title_text_color"]
    hover_bg = tokens["hover_bg"]
    fs_settings = tokens["fs_settings"]
    fs_title = tokens["fs_title"]
    fs_min = tokens["fs_min"]
    fs_close = tokens["fs_close"]

    if hasattr(owner, "preview_box"):
        owner.preview_box.set_theme_colors(
            RINGLESS_ACTIVE_BORDER,
            palette["swatch_inactive_border"],
            swatch_shape=str(border["swatch_shape"]),
        )

    _set_css(owner.title_bar.btn_settings, f"QPushButton {{ background: transparent; border: none; color: {title_text_color}; font-size: {fs_settings}px; }} QPushButton:hover {{ background-color: {hover_bg}; border-radius: 2px; }}")
    grips_btn = getattr(owner.title_bar, "btn_panels", None)
    if grips_btn is not None:
        grips_btn.set_workspace_style(title_text_color, palette["bar_accent"], palette["bar_accent_bg"], hover_bg)
    if hasattr(owner.title_bar, "face_buttons"):
        owner.title_bar.face_buttons.ink = QColor(title_text_color)
        owner.title_bar.position_face_buttons()
    _set_css(owner.title_bar.title_label, f"font-weight: bold; color: {title_text_color}; font-size: {fs_title}px;")
    _set_css(owner.title_bar.btn_min, f"QPushButton {{ background: transparent; border: none; color: {title_text_color}; font-size: {fs_min}px; }} QPushButton:hover {{ background-color: {hover_bg}; border-radius: 2px; }}")
    _set_css(owner.title_bar.btn_close, f"QPushButton {{ background: transparent; border: none; color: {title_text_color}; font-size: {fs_close}px; }} QPushButton:hover {{ background-color: #ff5050; color: white; border-radius: 2px; }}")

    btn_w = int(28 * scale)
    btn_h = int(28 * scale)
    btn_radius = max(0, int(round(int(border["button_radius"]) * scale)))
    mode_btn_bg = palette["mode_btn_bg"]
    mode_btn_css = build_mode_button_css(
        bg=bg,
        bar_bg=mode_btn_bg,
        fg=palette["mode_btn_fg"],
        hover_fg=text,
        border=palette["mode_btn_border"],
        accent_border=palette["tab_accent_border"],
        radius=btn_radius,
        font_size=int(13 * scale),
    )
    for btn in (
        owner.btn_mode_wheel,
        owner.btn_mode_lab,
        getattr(owner, "btn_module", None),
        getattr(owner, "btn_lab_shape", None),
        getattr(owner, "btn_lab_harmony", None),
    ):
        if btn is not None:
            btn.setFixedSize(btn_w, btn_h)
            _set_css(btn, mode_btn_css)
    btn_sv_lock = getattr(owner, "btn_sv_lock", None)
    if btn_sv_lock is not None and hasattr(btn_sv_lock, "set_circle_theme"):
        btn_sv_lock.set_circle_theme(
            bg=bg,
            bar_bg=mode_btn_bg,
            fg=palette["mode_btn_fg"],
            hover_fg=text,
            border=palette["mode_btn_border"],
            accent_border=palette["tab_accent_border"],
        )

    wheel_theme_kw = dict(
        wheel_style=str(border["wheel_style"]),
        ring_border_color=str(border["wheel_ring_border_color"]),
        slice_border_color=str(border["wheel_slice_border_color"]),
    )
    owner._wheel_theme = wheel_theme_kw
    seen_wheels = set()
    for wheel in [
        getattr(owner, "color_wheel", None),
        *(getattr(p, "wheel", None) for p in getattr(owner, "wheel_panels", {}).values()),
    ]:
        if wheel is not None and id(wheel) not in seen_wheels:
            seen_wheels.add(id(wheel))
            if hasattr(wheel, "set_visual_theme"):
                wheel.set_visual_theme(**wheel_theme_kw)

    lab_sl = getattr(owner, "lab_slider", None)
    if lab_sl is not None and hasattr(lab_sl, "set_border_theme"):
        lab_sl.set_border_theme(
            border_w=int(border["groove_border_width"]),
            border_color=str(border["groove_border_color"]),
            inner_w=int(border["groove_inner_border_width"]),
            inner_color=str(border["groove_inner_border_color"]),
        )

    is_sharp_ps = str(border["tab_style"]) == "ps"
    for ro_attr in ("readout_wheel", "readout_lab"):
        ro = getattr(owner, ro_attr, None)
        if ro is not None:
            ro.set_theme(
                bg=bg, bar_bg=mode_btn_bg, text=text, border=border_color, scale=scale,
                corner_radius=0.0 if is_sharp_ps else 3.5,
                chip_radius=0.5 if is_sharp_ps else 1.5,
            )

    swatch_bar = mounted(owner, "swatch_bar")
    if swatch_bar is not None and hasattr(swatch_bar, "apply_scale_and_theme"):
        swatch_bar.apply_scale_and_theme(
            scale=scale,
            bg=bg,
            bar_bg=mode_btn_bg,
            text=text,
            border=border_color,
            active_border=RINGLESS_ACTIVE_BORDER,
            inactive_border=palette["swatch_inactive_border"],
            swatch_shape=str(border["swatch_shape"]),
            corner_radius=0.0 if is_sharp_ps else 3.5,
        )

    harmony_menu = getattr(owner, "_lab_harmony_menu", None)
    if harmony_menu is not None:
        _set_css(harmony_menu, f"""
            QMenu {{
                background-color: {mode_btn_bg};
                border: 1px solid {palette["mode_btn_border"]};
                color: {palette["mode_btn_fg"]};
            }}
            QMenu::item {{
                padding: 4px 12px;
            }}
            QMenu::item:selected {{
                background-color: #5a94e2;
                color: #ffffff;
            }}
        """)

    if hasattr(owner, "color_history"):
        owner.color_history.configure(
            owner.cfg.get("historyColumns", 8),
            owner.cfg.get("historyRows", 2),
        )
        history_bg = QColor(bg)
        if chrome_opacity < CHROME_OPACITY_MAX:
            history_bg.setAlpha(0)
        owner.color_history.apply_theme(history_bg, border["history_border_color"], text)

    if hasattr(owner, "color_mixer"):
        size_changed = owner.color_mixer.configure(
            rows=owner.cfg.get("mixerRows", 4),
            row_height=owner.cfg.get("mixerRowHeight", 16),
            row_spacing=owner.cfg.get("mixerRowSpacing", 2),
            color_space=owner.cfg.get("mixerColorSpace", "srgb"),
            steps=(owner.cfg.get("mixerSteps", 5) if owner.cfg.get("mixerStepped", False) else 0),
            pairs=owner.cfg.get("mixerColors", []),
        )
        mixer_bg = QColor(bg)
        if chrome_opacity < CHROME_OPACITY_MAX:
            mixer_bg.setAlpha(0)
        owner.color_mixer.apply_theme(mixer_bg, border["history_border_color"], text, scale=scale)
        if size_changed:
            cont = getattr(owner, "slider_containers", {}).get("Mixer")
            if cont is not None:
                cont.updateGeometry()

    if mounted(owner, "shading_ramp") is not None:
        ramp_resized = owner.shading_ramp.configure(
            steps=owner.cfg.get("shadingRampSteps", 7),
            preset=owner.cfg.get("shadingRampPreset", "warm_light"),
            hue_shift_deg=owner.cfg.get("shadingRampHueShift", 28),
            lightness_span=owner.cfg.get("shadingRampLightnessSpan", 0.36),
            chroma_curve=owner.cfg.get("shadingRampChromaCurve", 0.15),
        )
        ramp_bg = QColor(bg)
        if chrome_opacity < CHROME_OPACITY_MAX:
            ramp_bg.setAlpha(0)
        owner.shading_ramp.apply_theme(ramp_bg, border["history_border_color"], text, scale=scale)
        if ramp_resized:
            cont = getattr(owner, "slider_containers", {}).get("ShadingRamp")
            if cont is not None:
                cont.updateGeometry()

    if mounted(owner, "mixing_pad") is not None:
        pad_changed = owner.mixing_pad.configure(
            color_space=owner.cfg.get("mixingPadColorSpace", "pigment"),
            stepped=bool(owner.cfg.get("mixingPadStepped", False)),
            grid_size=owner.cfg.get("mixingPadGridSize", 5),
            corners=owner.cfg.get("mixingPadCorners"),
        )
        pad_bg = QColor(bg)
        if chrome_opacity < CHROME_OPACITY_MAX:
            pad_bg.setAlpha(0)
        owner.mixing_pad.apply_theme(pad_bg, border["history_border_color"], text, scale=scale)
        if pad_changed:
            cont = getattr(owner, "slider_containers", {}).get("MixingPad")
            if cont is not None:
                cont.updateGeometry()

    cg_panels = getattr(owner, "color_group_panels", None)
    if cg_panels is not None:
        groups_bg = QColor(bg)
        chrome_style = str(border.get("tab_style", "default"))
        if chrome_style == "ps":
            groups_hdr = QColor(palette["ps_box_bg"])
            groups_hdr.setAlpha(56 if chrome_opacity < CHROME_OPACITY_MAX else 255)
        elif chrome_style == "sai":
            groups_hdr = QColor(bg)
            groups_hdr.setAlpha(36 if chrome_opacity < CHROME_OPACITY_MAX else 255)
        elif chrome_style == "csp":
            groups_hdr = QColor(palette["mode_btn_bg"])
            groups_hdr.setAlpha(28 if chrome_opacity < CHROME_OPACITY_MAX else 60)
        else:
            groups_hdr = QColor(palette["mode_btn_bg"])
            groups_hdr.setAlpha(42 if chrome_opacity < CHROME_OPACITY_MAX else 90)
        if chrome_opacity < CHROME_OPACITY_MAX:
            groups_bg.setAlpha(0)
        theme_kw = dict(
            bg=groups_bg,
            border_color=border["history_border_color"],
            text=text,
            scale=scale,
            accent=palette["tab_accent_border"],
            header_bg=groups_hdr,
            radius=int(border.get("button_radius", 0) or 0),
            chrome_style=chrome_style,
            group_frame=str(border.get("group_frame", "none")),
            group_frame_color=border.get("group_frame_color"),
            inner_bevel=(
                border.get("groove_inner_border_color")
                if int(border.get("groove_inner_border_width", 0) or 0) > 0
                else None
            ),
        )
        owner._last_cg_theme_kw = theme_kw
        for cg_panel in cg_panels.values():
            cg_panel.configure_defaults(
                cols=owner.cfg.get("colorGroupsCols", 8),
                rows=min(2, int(owner.cfg.get("colorGroupsRows", 2))),
                allow_duplicates=bool(owner.cfg.get("colorGroupsAllowDuplicates", False)),
            )
            cg_panel.apply_theme(**theme_kw)


class ThemeMixin:

    def _sync_lab_lightness_bar(self, scale=None):
        """Compose the LAB pane as [gap][plane][gap][bar][gap].

        Showing the vertical lightness bar used to simply steal a fixed
        column from the left-hand widget: the a*b* plane kept centring
        itself in whatever was left, so the pane ended up with a wide hole
        between the plane and the bar while the bar itself hugged the window
        edge — and the circular disc silently shrank away from the hue
        ring's size.  Both are laid out here instead:

        * the plane is sized against the FULL pane width minus the bar
          cluster, so all three margins come out even;
        * the column is exactly ``gap + bar + gap`` wide, so the plane's
          right margin and the bar's right margin match;
        * the bar's own band is aligned with the plane's top and bottom
          (while clearing the floating mode buttons in the bottom-right
          corner) instead of spanning the whole pane height.
        """
        if not hasattr(self, "lab_square") or not hasattr(self, "lab_slider_column"):
            return
        # setFixedWidth() below re-enters through LabSquare.resizeEvent →
        # planeGeometryChanged; one pass is always enough.
        if getattr(self, "_syncing_lab_bar", False):
            return
        if scale is None:
            scale = self.cfg.get("uiScale", 100) / 100.0

        visible = bool(lab_config(self.cfg).get("showLabLightnessSlider", False))
        gap = max(4, int(round(8 * scale)))
        bar_w = max(10, int(round(18 * scale)))

        self._syncing_lab_bar = True
        try:
            self.lab_slider_column.setVisible(visible)
            column_layout = self.lab_slider_column.layout()
            total = 0
            if visible:
                margins = self.lab_layout.contentsMargins()
                total = self.pane_lab.width() - margins.left() - margins.right()
            if not visible or total <= bar_w + 3 * gap:
                # Hidden (or a pane too narrow to share): the plane goes back
                # to centring itself on the whole pane.
                self.lab_square.set_side_cluster(0, 0, gap)
                return

            # The column owns every pixel between the plane and the window
            # edge, so the layout spacing must not add another seam.
            self.lab_layout.setSpacing(0)
            self.lab_square.set_side_cluster(total, bar_w, gap)
            plane_gap, _x, plane_y, plane_size = self.lab_square.plane_geometry()

            side = max(gap, int(round(plane_gap)))
            column_w = 2 * side + bar_w
            self.lab_slider.setFixedWidth(bar_w)
            if self.lab_slider_column.maximumWidth() != column_w:
                self.lab_slider_column.setFixedWidth(column_w)

            column_h = self.lab_square.height()
            # The band is pushed to the bar itself, NOT set as layout margins:
            # margins count towards the column's minimum height, which feeds
            # stack.minimumSizeHint() → the window's content-height policy →
            # a taller pane → a taller bottom margin … a loop that inflated
            # the window and left a huge blank strip under the plane.
            min_bar_h = max(24, int(round(40 * scale)))
            top = max(0.0, float(plane_y))
            bottom = float(plane_y + plane_size)
            # The legacy layout floats the mode buttons over the pane's
            # bottom-right corner — directly under this bar. End the bar one
            # gap above them instead of running flush into them. Ringless
            # mode parks those buttons in their own control bar, which the
            # LAB layout margin already keeps out of this row.
            ringless = getattr(self.pane_lab, "_ringless_layout", None)
            if not (ringless is not None and ringless.controls_enabled):
                btn_size = int(getattr(self.pane_lab, "_btn_size", 0) or round(28 * scale))
                btn_margin = int(getattr(self.pane_lab, "_btn_margin", 0) or round(6 * scale))
                bottom = min(bottom, float(column_h - btn_size - btn_margin - gap))
            height = max(float(min_bar_h), bottom - top)
            if top + height > column_h:
                top = max(0.0, column_h - height)
            if column_layout is not None:
                column_layout.setContentsMargins(side, 0, column_w - bar_w - side, 0)
            self.lab_slider.set_track_band(top, height)
        finally:
            self._syncing_lab_bar = False

    def effective_appearance(self) -> EffectiveAppearance:
        """The resolved appearance for the live/foreground state.

        Previewing an app in the settings UI takes precedence over the detected
        foreground app, but only while the master toggle is enabled; both are
        normalized by the resolver so this never invents an unknown app.
        """
        active_app = getattr(self, "_active_theme_app", None)
        if active_app is None:
            active_app = getattr(
                getattr(self, "sync_thread", None), "software_mode", None)
        preview_app = getattr(self, "_appearance_preview_app", None)
        return resolve_effective_appearance(
            self.cfg, active_app=active_app, preview_app=preview_app)

    def _theme_presets(self):
        """(slider theme, border theme) resolved from the current config.

        "auto" borderStyle follows the slider theme's `pairs_with` field, so the
        two presets always match unless the user pins one explicitly.
        """
        eff = self.effective_appearance()
        return (
            get_slider_theme(eff.slider_style),
            get_border_theme(eff.resolved_border_style),
        )

    def _refresh_settings_appearance_status(self) -> None:
        """Refresh only the settings theme-status label (cheap no-op path)."""
        if getattr(self, "_syncing_settings_theme", False):
            return
        self._syncing_settings_theme = True
        try:
            sidebar = mounted(self, 'settings_sidebar')
            refresh_status = getattr(sidebar, "_refresh_theme_status", None)
            if sidebar is not None and callable(refresh_status):
                refresh_status()
        finally:
            self._syncing_settings_theme = False

    def refresh_effective_appearance(self, *, force: bool = False) -> str:
        """Apply only what changed: ``noop`` / ``style`` / ``theme``.

        The foreground tracker polls every 100 ms. Rebuilding the full chrome
        on every tick would be wasteful, so the style fingerprint decides
        whether anything actually moved; a slider/border *layout* change still
        takes the full pass because geometry depends on those presets.
        """
        eff = self.effective_appearance()
        status_key = (
            eff.active_app, eff.preview_app, eff.target_app,
            eff.theme_mode, eff.theme_source,
        )
        if (not force
                and getattr(self, "_last_applied_style_fp", None)
                == eff.style_fingerprint):
            # Even an unchanged style may change *which* app supplies it; keep
            # the settings status label honest when two apps resolve alike.
            if getattr(self, "_last_applied_status_key", None) != status_key:
                self._last_applied_status_key = status_key
                self._refresh_settings_appearance_status()
            return "noop"
        self._last_applied_status_key = status_key
        if (force
                or getattr(self, "_last_applied_layout_fp", None)
                != eff.layout_fingerprint):
            self.apply_theme()
            action = "theme"
        else:
            self.apply_style()
            action = "style"
        if not getattr(self, "_syncing_settings_theme", False):
            self._syncing_settings_theme = True
            try:
                settings_window = getattr(self, "settings_window", None)
                apply_window_theme = getattr(
                    settings_window, "_apply_window_theme", None)
                if settings_window is not None and callable(apply_window_theme):
                    apply_window_theme()
                sidebar = mounted(self, 'settings_sidebar')
                refresh_status = getattr(sidebar, "_refresh_theme_status", None)
                if sidebar is not None and callable(refresh_status):
                    refresh_status()
            finally:
                self._syncing_settings_theme = False
        return action

    def set_appearance_preview_app(self, app_id: str | None) -> None:
        """Preview *app_id*'s overrides (``None`` = live/global appearance)."""
        self._appearance_preview_app = config.normalize_app_appearance_id(app_id)
        self.refresh_effective_appearance()

    def _sync_sliders_margins(self, scale=None) -> None:
        """Sync slider column margins with tabs / docked top-picker chrome."""
        if scale is None:
            scale = self.cfg.get("uiScale", 100) / 100.0
        top_gap = int(self.cfg.get("panelTopGap", 6) * scale)
        side = int(4 * scale)
        tabs_on = bool(self.cfg.get("slidersTabs", False))
        host = getattr(self, "panel_host", None)
        has_visible_tabs = (
            bool(getattr(host, "_tabs", None)) if host is not None else tabs_on
        )
        docked_top_picker = getattr(self, "_picker_tab_source", None) == "docked"
        primary_top_margin = 0 if (tabs_on and has_visible_tabs) else top_gap
        top_margin = 0 if docked_top_picker else primary_top_margin
        if host is not None and callable(
            getattr(host, "set_picker_below_gap", None)
        ):
            band_fn = getattr(self, "_band_spacing", None)
            band = int(band_fn(scale)) if callable(band_fn) else int(4 * scale)
            host.set_picker_below_gap(band + primary_top_margin)
        if host is not None and callable(
            getattr(host, "set_non_picker_side_margin", None)
        ):
            host.set_non_picker_side_margin(side)
            self.sliders_layout.setContentsMargins(0, top_margin, 0, top_gap)
        else:
            # Lightweight harnesses without PanelHost keep side margins here.
            self.sliders_layout.setContentsMargins(
                side, top_margin, side, top_gap,
            )
        pdrop = getattr(self, "picker_drop", None)
        sync_margins = getattr(pdrop, "sync_side_margins", None) if pdrop is not None else None
        if callable(sync_margins):
            sync_margins(side)

    def _device_ratio(self):
        ratio = self.devicePixelRatio() if hasattr(self, "devicePixelRatio") else 1.0
        return 1.0 if ratio < 0.1 else ratio

    def apply_theme(self, scale=None, is_resize_event=False):
        """Full pass: geometry, then chrome.

        Kept as the entry point for settings/theme changes. The resize path
        calls :meth:`apply_layout` alone — see the note there.
        """
        if scale is None:
            scale = self.cfg.get("uiScale", 100) / 100.0
        if not self.apply_layout(scale):
            self.apply_style(scale)
        if not is_resize_event:
            self._adjust_content_height()
            update_geom = getattr(self, "update_geometries", None)
            if callable(update_geom):
                update_geom()

    def apply_layout(self, scale=None):
        """Geometry only: bands, margins, widget sizes, floating placement.

        Split out of apply_theme so dragging the window stops rebuilding the
        chrome — every stylesheet in the window — on each of the ~60 resize
        events per second. Nothing the style half produces depends on the
        window size, only on the config and the device ratio.
        """
        if scale is None:
            scale = self.cfg.get("uiScale", 100) / 100.0
        slider_theme, border_theme = self._theme_presets()

        # Vertical lightness bar: visibility + the whole LAB-pane composition
        # (plane size/placement and the bar's own band) — see
        # _sync_lab_lightness_bar.
        self._sync_lab_lightness_bar(scale)

        if not getattr(self, '_panel_controls_current', False):
            self.update_mode_buttons_visibility()

        # Update layouts margins & spacing
        # Get screen device pixel ratio to keep the physical size exactly 28px on High-DPI screens.
        # Only adjust title bar height on non-resize-event calls (init / settings change)
        # to avoid DPI-triggered layout cascades when dragging between monitors.
        ratio = self.devicePixelRatio() if hasattr(self, "devicePixelRatio") else 1.0
        if ratio < 0.1:
            ratio = 1.0
            
        # The title bar is part of the window frame (while it is visible the
        # top border line is suppressed and this band takes over), so the
        # border theme sizes it and owns its bottom divider. Both values are
        # target pixels divided by the device ratio (physical size stays put),
        # rounded rather than truncated so 36px does not land on 35.
        tb_height_px = max(1, int(cast(int, border_theme.get("title_bar_height", 28))))
        tb_button_px = max(1, int(cast(int, border_theme.get("title_bar_button_size", 18))))
        tb_height = max(12, round(tb_height_px / ratio))
        # Buttons keep their own size (a tall PS-style header still has small
        # controls) but may never outgrow the band they sit in.
        title_btn_size = max(8, round(tb_button_px / ratio))
        title_btn_size = min(title_btn_size, max(8, tb_height - 4))
        tb_margin = max(2, int(6 / ratio))
        tb_spacing = max(2, int(6 / ratio))
        
        self.title_bar.setFixedHeight(tb_height)
        tb_layout = self.title_bar.layout()
        if tb_layout is not None:
            tb_layout.setContentsMargins(tb_margin, 0, tb_margin, 0)
            tb_layout.setSpacing(tb_spacing)
            
        self.title_bar.btn_settings.setFixedSize(title_btn_size, title_btn_size)
        self.title_bar.btn_min.setFixedSize(title_btn_size, title_btn_size)
        self.title_bar.btn_close.setFixedSize(title_btn_size, title_btn_size)
        panels_btn = getattr(self.title_bar, "btn_panels", None)
        if panels_btn is not None:
            side = min(tb_height - 4, PanelTitleBar.workspace_button_size(scale, ratio, tb_button_px))
            panels_btn.setFixedSize(side, side)
        
        
        # Side/bottom margins match the window border width when showWindowBorder
        # is enabled; when disabled, every edge (including hidden/inset top) drops to 0.
        title_visible = _title_bar_visible_in_window(self, self.title_bar)
        win_bw, _title_inset, needs_top_frame = resolve_window_frame_metrics(
            self.cfg, border_theme, title_visible, self._device_ratio()
        )
        self.main_layout.setContentsMargins(
            win_bw, win_bw if needs_top_frame else 0, win_bw, win_bw
        )
        spacing = int(4 * scale)
        if hasattr(self, "_sync_band_spacers"):
            self.main_layout.setSpacing(0)
            self._sync_band_spacers(scale)
        else:
            self.main_layout.setSpacing(spacing)
        
        # Get Same-space and Diff-space spacing values from configuration
        same_space = self.cfg.get("sliderSameSpace", 6)
        diff_space = self.cfg.get("sliderDiffSpace", 8)
        
        self.sliders_layout.setSpacing(int(diff_space * scale))
        host = getattr(self, "panel_host", None)
        if host is not None:
            host.set_stack_spacing(int(diff_space * scale))
        # Top/bottom gaps and side gutters (moved into the panel host for
        # non-picker panels so docked pickers span the full picker width).
        self._sync_sliders_margins(scale)
        
        # Update spacing within each color space block (including VHSV)
        for group in [g for g in config.SLIDER_GROUPS
                      if g not in config.TOOL_GROUPS]:
            if hasattr(self, "slider_containers") and group in self.slider_containers:
                container = self.slider_containers[group]
                lay = container.layout()
                if lay is not None:
                    lay.setSpacing(int(same_space * scale))
                    # Keep surplus height outside the rows, preserving the
                    # configured spacing. Centre rows inside a closed frame.
                    first = lay.itemAt(0) if lay.count() else None
                    has_top = first is not None and first.spacerItem() is not None
                    if border_theme["group_frame"] == "box":
                        if not has_top:
                            lay.insertStretch(0, 1)
                    elif has_top:
                        lay.takeAt(0)
                    last = lay.itemAt(lay.count() - 1) if lay.count() else None
                    if last is None or last.spacerItem() is None:
                        lay.addStretch(1)
                    lay.invalidate()
                container.updateGeometry()

        # Row spacing (字母 / 滑条 / 数值 之间) comes from the slider theme:
        # PS leaves a visible gap after the letter, SAI/CSP sit tighter.
        row_spacing = float(cast(float, slider_theme.get("row_spacing", 1)))
        row_spacing_px = max(0, int(row_spacing * scale))
        for row in getattr(self, "slider_row_layouts", []):
            row.setSpacing(row_spacing_px)

        sync_spacers = getattr(self, "_sync_band_spacers", None)
        if callable(sync_spacers):
            sync_spacers(scale)

        docks = getattr(self, "picker_drop", None)
        if docks is not None:
            docks.update_side_geometry()
        self._place_floating_chrome(scale)

        # A DPI change arrives as a plain resize, and the chrome carries
        # ratio-scaled fonts, so refresh it once when the ratio really moves.
        restyled = ratio != getattr(self, "_style_ratio", None)
        if restyled:
            self._style_ratio = ratio
            self.apply_style(scale)
            ensure_dpi = getattr(self, "_ensure_dpi_min_height", None)
            if callable(ensure_dpi):
                ensure_dpi()

        # The empty-window guard owns the title bar while there is no content:
        # a theme/layout pass must not re-hide the only visible chrome.
        if getattr(self, "_empty_window_forced_title_bar", False):
            self.title_bar.show()

        return restyled

    def apply_style(self, scale=None):
        """Chrome only: palette, borders, stylesheets, fonts.

        None of this depends on the window size, which is why the resize path
        can skip it entirely.
        """
        tokens = resolve_style_tokens(self, scale=scale)
        eff = tokens["eff"]
        self._last_applied_style_fp = eff.style_fingerprint
        self._last_applied_layout_fp = eff.layout_fingerprint
        _apply_window_chrome_styles(self, tokens)
        _apply_slider_and_label_styles(self, tokens)
        _apply_title_bar_and_control_styles(self, tokens)

    def _place_floating_chrome(self, scale):
        """Place the floating swatch cluster and keep the sidebar on top."""
        if getattr(self, '_laying_out_panels', False):
            return
        if not (hasattr(self, 'preview_box') and hasattr(self, 'sliders_container')
                and hasattr(self, 'title_bar')):
            return
        # Event-driven re-clamp once the container gets its real geometry
        # (install once per container instance to avoid filter-list churn).
        if (not getattr(self, '_has_app_event_filter', False)
                and getattr(self, "_sliders_filter_installed_on", None) is not self.sliders_container):
            self.sliders_container.installEventFilter(self)
            self._sliders_filter_installed_on = self.sliders_container

        stack = getattr(self, "stack", None)
        stack_hidden = stack is not None and stack.isHidden() is True
        swatches_fn = getattr(self, "_is_picker_swatches_enabled", None)
        if callable(swatches_fn):
            swatches_enabled = bool(swatches_fn())
        else:
            swatches_enabled = bool(self.cfg.get("showPickerSwatches", True))
        if stack_hidden or not swatches_enabled:
            # No picker / no swatches: leaving the cluster positioned where it
            # last was would paint it over the sliders (or an empty window).
            if primary_config(self).get("hideHueRing", False):
                prev_skip = getattr(self, "_skip_ringless_stack_min", False)
                self._skip_ringless_stack_min = True
                try:
                    self._sync_ringless_mode()
                finally:
                    self._skip_ringless_stack_min = prev_skip
            self.preview_box.hide()
            sync_ro = getattr(self, "_sync_readout_clearance", None)
            if callable(sync_ro):
                sync_ro()
            if mounted(self, 'settings_sidebar') is not None and self.settings_sidebar.isVisible():
                self.settings_sidebar.raise_()
            return

        if primary_config(self).get("hideHueRing", False):
            # Chrome placement runs in response to sliders_container events and
            # must never overwrite the bounded stack height constraints.
            prev_skip = getattr(self, "_skip_ringless_stack_min", False)
            self._skip_ringless_stack_min = True
            try:
                self._sync_ringless_mode()
            finally:
                self._skip_ringless_stack_min = prev_skip
            self.preview_box.raise_()
            for _ro_attr in ("readout_wheel", "readout_lab"):
                _ro = getattr(self, _ro_attr, None)
                if _ro is not None and _ro.isVisible():
                    _ro.raise_()
            if mounted(self, 'settings_sidebar') is not None and self.settings_sidebar.isVisible():
                self.settings_sidebar.raise_()
            return

        title_offset = (
            _title_bar_content_offset(self.title_bar, self.main_layout)
            + visible_picker_chrome_height(self)
        )
        sliders_h = self.sliders_container.sizeHint().height()
        h = self.height()
        place = getattr(self, "_place_preview_box", None)
        resolve = getattr(self, "window_layout", None)
        if callable(place) and callable(resolve):
            # Literally the same layout object the resize pass uses, so the
            # two paths cannot drift apart again (they once trimmed 4px vs
            # 6px, and the cluster changed size depending on which ran last).
            place(resolve(scale), title_offset, h, sliders_h)
        else:
            self.preview_box.resize_and_position(
                int(window_layout.wheel_size_for(self.width(), h, scale)),
                title_offset, h, sliders_h, self.active_slot)

        clamp = getattr(self, "_clamp_preview_box", None)
        if callable(clamp):
            clamp(self.preview_box)
        self.preview_box.raise_()
        for _ro_attr in ("readout_wheel", "readout_lab"):
            _ro = getattr(self, _ro_attr, None)
            if _ro is not None and _ro.isVisible():
                _ro.raise_()
        sync_ro = getattr(self, "_sync_readout_clearance", None)
        if callable(sync_ro):
            sync_ro()

        # If settings sidebar is open, ensure it remains on top!
        if mounted(self, 'settings_sidebar') is not None and self.settings_sidebar.isVisible():
            self.settings_sidebar.raise_()
