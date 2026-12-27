"""Theme-aware contrast QSS for standard Qt dialogs (QMessageBox, QInputDialog, etc.).

Qt Widgets cascades ancestor stylesheets into child ``Qt::Dialog`` windows.
When a parent window styles ``QLabel`` / ``QWidget`` / ``QPushButton`` with
light ink for a dark theme without styling ``QMessageBox`` itself, Qt renders
white text on the default light system dialog background.

In Qt6, parent-widget stylesheets also beat ``QApplication.setStyleSheet()``
regardless of selector specificity, while a more specific descendant rule in
the *same* parent stylesheet (e.g. ``QMessageBox QLabel`` vs ``QLabel``) wins
reliably with zero runtime event-filter or global re-polish overhead.
"""

from __future__ import annotations

from ui.theme_contrast import blend_colors, is_light_color, readable_ink


def build_dialog_stylesheet(
    *,
    bg: str = "#f3f3f3",
    bar_bg: str | None = None,
    text: str | None = None,
    border: str = "#555555",
    accent: str = "#5a94e2",
    font_size: int = 12,
) -> tuple[str, bool]:
    """Return ``(css, is_dark)`` with guaranteed foreground/background contrast."""
    del text, border  # Surface-derived ink prevents split-theme contrast bugs.
    light = is_light_color(bg)
    is_dark = not light
    if is_dark:
        surface = blend_colors(bg, "#ffffff", 0.06)
        if is_light_color(surface):
            surface = "#262626"
        ink = readable_ink(surface, light="#f2f2f2", dark="#1f1f1f")
        btn_bg = blend_colors(surface, "#ffffff", 0.10)
        btn_hover = blend_colors(surface, "#ffffff", 0.16)
        btn_pressed = blend_colors(surface, "#ffffff", 0.05)
        btn_disabled_fg = "rgba(242, 242, 242, 0.42)"
        btn_border = "#555555"
        input_bg = blend_colors(surface, "#000000", 0.22)
        input_border = "#5a5a5a"
    else:
        surface = blend_colors(bg, "#ffffff", 0.65) if bar_bg is not None else "#f5f5f5"
        if not is_light_color(surface):
            surface = "#f5f5f5"
        ink = readable_ink(surface, light="#f2f2f2", dark="#1f1f1f")
        btn_bg = "#ffffff"
        btn_hover = "#eef3fa"
        btn_pressed = "#e0e8f4"
        btn_disabled_fg = "rgba(31, 31, 31, 0.40)"
        btn_border = "#c4c4c4"
        input_bg = "#ffffff"
        input_border = "#bdbdbd"

    fs = max(11, min(18, int(font_size)))
    css = f"""
        QMessageBox, QInputDialog, QDialog#PaletteExtractorDialog {{
            background-color: {surface};
            color: {ink};
            font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei";
            font-size: {fs}px;
        }}
        QMessageBox QLabel,
        QInputDialog QLabel,
        QDialog#PaletteExtractorDialog QLabel {{
            color: {ink};
            background: transparent;
            font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei";
            font-size: {fs}px;
        }}
        QMessageBox QCheckBox {{
            color: {ink};
            background: transparent;
            font-size: {fs}px;
        }}
        QMessageBox QTextEdit,
        QInputDialog QLineEdit,
        QInputDialog QComboBox,
        QInputDialog QSpinBox,
        QInputDialog QDoubleSpinBox,
        QDialog#PaletteExtractorDialog QComboBox,
        QDialog#PaletteExtractorDialog QSpinBox {{
            background-color: {input_bg};
            color: {ink};
            border: 1px solid {input_border};
            border-radius: 4px;
            padding: 3px 6px;
            font-size: {fs}px;
        }}
        QMessageBox QPushButton,
        QInputDialog QPushButton,
        QDialog#PaletteExtractorDialog QPushButton {{
            background-color: {btn_bg};
            color: {ink};
            border: 1px solid {btn_border};
            border-radius: 4px;
            padding: 5px 14px;
            min-width: 68px;
            font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei";
            font-size: {fs}px;
        }}
        QMessageBox QPushButton:hover,
        QInputDialog QPushButton:hover,
        QDialog#PaletteExtractorDialog QPushButton:hover {{
            background-color: {btn_hover};
            border-color: {accent};
        }}
        QMessageBox QPushButton:pressed,
        QInputDialog QPushButton:pressed,
        QDialog#PaletteExtractorDialog QPushButton:pressed {{
            background-color: {btn_pressed};
        }}
        QMessageBox QPushButton:default,
        QInputDialog QPushButton:default {{
            border-color: {accent};
        }}
        QMessageBox QPushButton:disabled,
        QInputDialog QPushButton:disabled,
        QDialog#PaletteExtractorDialog QPushButton:disabled {{
            color: {btn_disabled_fg};
            background-color: {surface};
            border-color: {btn_border};
        }}
    """
    return css, is_dark


def dialog_qss(
    *,
    bg: str = "#f3f3f3",
    bar_bg: str | None = None,
    accent: str = "#5a94e2",
    font_size: int = 12,
) -> str:
    """Return dialog QSS ready to append to any themed parent stylesheet."""
    css, _ = build_dialog_stylesheet(
        bg=bg, bar_bg=bar_bg, accent=accent, font_size=font_size
    )
    return css
