"""Theme-aware QSS builder for the Colorink settings sidebar."""

from PyQt6.QtGui import QColor

from ui.settings.settings_helpers import (
    _ARROW_DOWN_DARK,
    _ARROW_DOWN_LIGHT,
    _CHECKBOX_CHECK_ICON,
)
from ui.dialog_theme import dialog_qss
from ui.theme_contrast import DARK_INK, muted_ink


def build_settings_stylesheet(c: dict, font_factor: float = 1.0) -> str:
    """Build the complete QSS stylesheet for the settings sidebar."""
    font_size = int(11 * font_factor)
    header_font_size = int(12 * font_factor)

    bg = c["bg"]
    text = c["text"]              # ink on the input surface (bg)
    barBg = c["bar_bg"]
    bar_text = c["bar_text"]      # ink on the panel surface (bar_bg)
    bar_muted = c["bar_muted"]
    accent = c["accent"]
    success = c["success"]
    warning = c["warning"]
    danger = c["danger"]

    is_dark_text = QColor(text).lightness() < 128
    borderColor = "#d0d0d0" if is_dark_text else "#555555"

    # Srgb components for semi-transparent derivations
    tc = QColor(text)
    text_r, text_g, text_b = tc.red(), tc.green(), tc.blue()
    # Overlays and scrollbars sit on the panel, so they are tinted with
    # the panel ink; disabled button text stays on the input surface.
    bc = QColor(bar_text)
    bar_r, bar_g, bar_b = bc.red(), bc.green(), bc.blue()
    panel_is_light = bar_text == DARK_INK

    if panel_is_light:
        card_bg = "rgba(0, 0, 0, 0.035)"
        card_border = "rgba(0, 0, 0, 0.08)"
        tip_bg = "rgba(0, 0, 0, 0.04)"
        tip_border = "rgba(0, 0, 0, 0.10)"
        hover_bg = "rgba(0,0,0,0.06)"
        pressed_bg = "rgba(0,0,0,0.10)"
        scroll_handle = f"rgba({bar_r},{bar_g},{bar_b},0.25)"
        scroll_handle_hover = f"rgba({bar_r},{bar_g},{bar_b},0.45)"
    else:
        card_bg = "rgba(255, 255, 255, 0.04)"
        card_border = "rgba(255, 255, 255, 0.08)"
        tip_bg = "rgba(255, 255, 255, 0.04)"
        tip_border = "rgba(255, 255, 255, 0.10)"
        hover_bg = "rgba(255,255,255,0.08)"
        pressed_bg = "rgba(255,255,255,0.04)"
        scroll_handle = f"rgba({bar_r},{bar_g},{bar_b},0.20)"
        scroll_handle_hover = f"rgba({bar_r},{bar_g},{bar_b},0.35)"
    disabled_color = (f"rgba({text_r},{text_g},{text_b},0.40)" if is_dark_text
                      else f"rgba({text_r},{text_g},{text_b},0.30)")


    # Combo dropdown arrow — theme-aware (dark arrow on light chrome, light on dark)
    arrow_normal = _ARROW_DOWN_DARK if is_dark_text else _ARROW_DOWN_LIGHT
    
    # ── Main stylesheet (single source of truth for the settings UI) ──
    return f"""
        QScrollArea {{
            background-color: transparent;
            border: none;
        }}
        /* Uncover the tab pane behind scroll viewports */
        QScrollArea > QWidget > QWidget {{
            background-color: transparent;
        }}
        QStackedWidget {{
            background-color: transparent;
        }}
        /* Left rail: quiet flat panel with solid selection */
        QListWidget#NavRail {{
            background-color: {barBg};
            border: 1px solid {card_border};
            border-radius: 3px;
            outline: none;
            padding: 3px;
        }}
        QListWidget#NavRail::item {{
            color: {bar_muted};
            border-radius: 3px;
            padding: 0 {max(1, min(8, 30 - 2 * font_size))}px;
            margin: 1px 0;
        }}
        QListWidget#NavRail::item:hover {{
            background-color: {hover_bg};
            color: {bar_text};
        }}
        QListWidget#NavRail::item:selected {{
            background-color: {accent};
            color: white;
        }}
        /* Card containers with subtle surface */
        QFrame#SettingsCard {{
            background-color: {card_bg};
            border: 1px solid {card_border};
            border-radius: 6px;
        }}
        QDialog#DrawingPicker {{
            background-color: {barBg};
        }}
        QDialog#DrawingPicker QScrollArea {{
            border: 1px solid {card_border};
            border-radius: 4px;
            background-color: {card_bg};
        }}
        QFrame#TipBanner {{
            background-color: {tip_bg};
            border: 1px solid {tip_border};
            border-left: 3px solid {accent};
            border-radius: 4px;
        }}
        QFrame#HotkeyConflictBanner {{
            background-color: {card_bg};
            border: 1px solid {danger};
            border-left: 3px solid {danger};
            border-radius: 4px;
        }}
        SettingsSidebar {{ color: {bar_text}; }}
        QLabel, QCheckBox, QRadioButton, QComboBox, QPushButton, QToolButton, QSpinBox, QLineEdit {{
            color: {bar_text};
            font-size: {font_size}px;
        }}
        QLabel {{
            color: {bar_text};
            background: transparent;
        }}
        QLabel#SectionHeader {{
            font-weight: bold;
            font-size: {header_font_size}px;
            margin-top: 2px;
            margin-bottom: 2px;
            color: {bar_text};
        }}
        QLabel#RowTitle {{
            font-size: {font_size}px;
            color: {bar_text};
            background: transparent;
        }}
        QLabel#RowSubtitle {{
            font-size: {max(9, int(font_size * 0.9))}px;
            color: {bar_muted};
            background: transparent;
        }}
        QLabel#TipKey {{
            font-size: {font_size}px;
            font-weight: bold;
            color: {bar_text};
            background: transparent;
        }}
        QLabel#TipDesc {{
            font-size: {font_size}px;
            color: {bar_text};
            background: transparent;
        }}
        QLabel#StatusHint {{
            color: {bar_muted};
            background: transparent;
            font-size: {font_size}px;
        }}
        QLabel#StatusMuted {{
            color: {bar_muted};
            background: transparent;
        }}
        QLabel#StatusLinked {{
            border-left: 3px solid {accent};
            padding-left: 6px;
            color: {bar_text};
            font-weight: bold;
        }}
        QLabel#HotkeyScope {{
            color: {muted_ink(bar_text, .78)};
            font-size: {max(9, font_size - 1)}px;
        }}
        QLabel#StatusAccent {{
            color: {accent};
            font-weight: bold;
            background: transparent;
        }}
        QLabel#StatusSuccess {{
            color: {success};
            font-weight: bold;
            background: transparent;
        }}
        QLabel#StatusWarning {{
            color: {warning};
            background: transparent;
        }}
        QLabel#StatusDanger {{
            color: {danger};
            background: transparent;
        }}
        QCheckBox {{
            color: {bar_text};
            spacing: 6px;
        }}
        QCheckBox:disabled {{
            color: {disabled_color};
        }}
        QCheckBox::indicator {{
            width: 14px;
            height: 14px;
            border: 1px solid {borderColor};
            background-color: {bg};
            border-radius: 3px;
        }}
        QCheckBox::indicator:checked {{
            background-color: {accent};
            border-color: {accent};
            image: url("{_CHECKBOX_CHECK_ICON}");
        }}
        QCheckBox::indicator:hover {{
            border-color: {accent};
        }}
        QComboBox {{
            background-color: {bg};
            border: 1px solid {borderColor};
            color: {text};
            border-radius: 3px;
            padding: 2px 6px;
            min-height: 22px;
        }}
        QComboBox:hover {{
            border-color: {accent};
        }}
        QComboBox:disabled {{
            color: {disabled_color};
        }}
        QComboBox::drop-down {{
            border: none;
            width: 20px;
        }}
        QComboBox::down-arrow {{
            image: url("{arrow_normal}");
            width: 12px;
            height: 12px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {bg};
            border: 1px solid {borderColor};
            color: {text};
            selection-background-color: {accent};
            selection-color: white;
            outline: none;
            padding: 2px;
        }}
        QWidget#EnglishSystemPage QPushButton, QWidget#EnglishSystemPage QLabel {{
            font-family: "Segoe UI";
        }}
        QPushButton {{
            background-color: {bg};
            border: 1px solid {borderColor};
            color: {text};
            border-radius: 3px;
            padding: 2px 8px;
            min-height: 22px;
        }}
        QPushButton:hover {{
            border-color: {accent};
            background-color: {hover_bg};
        }}
        QPushButton:pressed {{
            background-color: {pressed_bg};
        }}
        QPushButton:focus {{
            border-color: {accent};
        }}
        QPushButton:disabled {{
            color: {disabled_color};
        }}
        QPushButton#GrayscaleToggleBtn[activeFilter="true"] {{
            background-color: {accent};
            border-color: {accent};
            color: white;
            font-weight: bold;
        }}
        QPushButton#GrayscaleActionSmall,
        QPushButton#GrayscaleRemoveSmall {{
            padding: 1px 7px;
            min-height: 20px;
            font-size: {max(9, int(font_size * 0.92))}px;
        }}
        QPushButton#GrayscaleRemoveSmall:hover {{
            border-color: {danger};
            color: {danger};
        }}
        QFrame#GrayscaleRegionRow {{
            background-color: {bg};
            border: 1px solid {borderColor};
            border-radius: 5px;
        }}
        QFrame#GrayscaleRegionRow:hover {{
            border-color: {accent};
        }}
        QPushButton#StepButton {{
            min-width: 28px;
            max-width: 28px;
            min-height: 26px;
            max-height: 26px;
            padding: 0;
            border: 1px solid {borderColor};
            border-radius: 3px;
            font-size: 14px;
            font-weight: bold;
            background-color: {bg};
            color: {text};
        }}
        QPushButton#StepButton:hover {{
            border-color: {accent};
            background-color: {hover_bg};
        }}
        QPushButton#StepButton:pressed {{
            background-color: {pressed_bg};
        }}
        QPushButton#StepButton:focus {{
            border-color: {accent};
        }}
        QPushButton#StepButton:disabled {{
            color: {disabled_color};
        }}
        QPushButton#HotkeyCapture {{
            color: {bar_text};
            background-color: {tip_bg};
            border: 1px solid {scroll_handle};
            padding: 1px 4px;
            min-height: 21px;
        }}
        QPushButton#HotkeyCapture:hover, QPushButton#HotkeyCapture:focus {{
            border-color: {accent};
            background-color: {hover_bg};
        }}
        QPushButton#HotkeyCapture[hotkeyConflict="true"] {{
            border-color: {danger};
            color: {danger};
        }}
        QPushButton#HotkeyNoneButton {{
            min-width: {max(36, font_size * 3)}px;
            max-width: {max(36, font_size * 3)}px;
            min-height: 21px;
            padding: 1px 0;
            background: transparent;
            border: 1px solid transparent;
            color: {muted_ink(bar_text, .76)};
        }}
        QPushButton#HotkeyNoneButton:hover, QPushButton#HotkeyNoneButton:focus {{
            background-color: {hover_bg};
            color: {bar_text};
            border-color: {scroll_handle};
        }}
        QLabel#StepValueLabel {{
            border: 1px solid {borderColor};
            background-color: {bg};
            color: {text};
            border-radius: 3px;
            font-size: {font_size}px;
            min-height: 26px;
            min-width: 48px;
            padding: 0 2px;
            qproperty-alignment: AlignCenter;
        }}
        QSlider::groove:horizontal {{
            height: 6px;
            background: {bg};
            border: 1px solid {borderColor};
            border-radius: 3px;
        }}
        QSlider::handle:horizontal {{
            background: {text};
            border: 1px solid {borderColor};
            width: 12px;
            height: 12px;
            margin: -4px 0;
            border-radius: 6px;
        }}
        QSlider::handle:horizontal:hover {{
            border-color: {accent};
        }}
        QSlider::groove:horizontal:disabled {{
            opacity: 0.5;
        }}
        QSlider::handle:horizontal:disabled {{
            background: {disabled_color};
        }}
        QSpinBox {{
            background-color: {bg};
            border: 1px solid {borderColor};
            color: {text};
            border-radius: 3px;
            padding: 2px 4px;
            min-height: 22px;
            font-size: {font_size}px;
        }}
        QSpinBox:hover, QSpinBox:focus {{
            border-color: {accent};
        }}
        QSpinBox:disabled {{
            color: {disabled_color};
        }}
        QScrollBar:vertical {{
            border: none;
            background: transparent;
            width: 8px;
            margin: 0;
        }}
        QScrollBar::handle:vertical {{
            background: {scroll_handle};
            border-radius: 4px;
            min-height: 20px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {scroll_handle_hover};
        }}
        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical {{
            height: 0px;
        }}
        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {{
            background: transparent;
        }}
        QScrollBar:horizontal {{
            border: none;
            background: transparent;
            height: 8px;
            margin: 0;
        }}
        QScrollBar::handle:horizontal {{
            background: {scroll_handle};
            border-radius: 4px;
            min-width: 20px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background: {scroll_handle_hover};
        }}
        QScrollBar::add-line:horizontal,
        QScrollBar::sub-line:horizontal {{
            width: 0px;
        }}
        QScrollBar::add-page:horizontal,
        QScrollBar::sub-page:horizontal {{
            background: transparent;
        }}
        {dialog_qss(bg=bg, bar_bg=barBg, accent=accent, font_size=max(12, font_size + 1))}
    """
