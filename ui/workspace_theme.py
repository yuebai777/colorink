"""Shared colours for the workspace editor and its independently refreshed pages."""

from core import i18n
from ui.theme_contrast import (
    blend_colors,
    derive_chrome_palette,
    is_light_color,
    readable_ink,
)
from ui.theme_resolver import resolve_effective_appearance


def tr_bi(zh: str, en: str) -> str:
    """Pick the current UI language's text."""
    return en if i18n.get_language() == i18n.LANG_EN else zh


def section_header_qss(theme):
    return f"""
        QLabel#SectionHeader {{ background: {theme['bar_bg']}; color: {theme['bar_text']};
            padding: 3px 6px; margin: 0; font-size: 10px; font-weight: bold; }}
    """


def vertical_scrollbar_qss(handle: str, hover: str) -> str:
    """Thin vertical scrollbar styling shared by the workspace pages."""
    return (
        "QScrollBar:vertical { background: transparent; width: 6px; margin: 0; }\n"
        f"QScrollBar::handle:vertical {{ background: {handle}; border-radius: 1px; min-height: 20px; }}\n"
        f"QScrollBar::handle:vertical:hover {{ background: {hover}; }}\n"
        "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }\n"
        "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
    )


def workspace_theme(main) -> dict[str, str]:
    """Return a fresh palette for the main window's *current* appearance.

    Use bg/text/muted for the page, disabled for unavailable actions, bar_bg/bar_text for the title strip,
    card/card_text, hover/hover_text and selected/selected_text for controls.
    These, border and accent are solid colours usable in QSS and QPainter.
    The original chrome tokens (including CSS-only rgba values) are retained.
    """
    resolve = getattr(main, 'effective_appearance', None)
    eff = resolve() if callable(resolve) else resolve_effective_appearance(
        getattr(main, 'cfg', {'ui-theme': 'gray'}))
    bg = eff.bg
    bar = getattr(eff, 'bar_bg', bg)
    border = getattr(eff, 'border', bar)
    palette = derive_chrome_palette(bg, bar, border)
    # The main window's bar accent is for the title strip. In a split theme
    # it can disappear against the opposite-polarity body behind the cards.
    accent = palette['bar_accent']
    if is_light_color(bg) != is_light_color(bar):
        accent = derive_chrome_palette(bg, bg, border)['bar_accent']
    hover = palette['mode_btn_bg']
    card = blend_colors(bg, hover, .55)
    selected = palette['tab_accent_bg']
    ink = getattr(eff, 'text', palette['text'])
    palette.update(
        bg=bg, bar_bg=bar, border=border, text=ink, disabled=blend_colors(bg, ink, .48),
        muted=palette['channel_text'], accent=accent,
        card=card, card_text=readable_ink(card), hover=hover, hover_text=palette['mode_btn_fg'],
        selected=selected, selected_text=readable_ink(selected),
        border_style=getattr(eff, 'resolved_border_style', 'default'),
    )
    return palette
