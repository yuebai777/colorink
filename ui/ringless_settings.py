"""Ringless-mode settings widget for the settings sidebar.

Owns a checkbox (enable ringless mode), a control-bar position row
(top/bottom), and a side-selector row (left/right controls placement).
Emits one ``changed`` signal on user interaction;
``set_config()`` blocks signals internally so refresh does not persist
unexpectedly.
"""

from typing import Final

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from core import i18n
from ui.ringless_mode import ControlBarPosition, ControlsSide, RinglessConfig
from ui.settings.settings_helpers import NonScrollComboBox

_SIDE_LABEL: Final[str] = "前景/背景色位置"
_SIDE_ITEMS: Final[list[tuple[str, ControlsSide]]] = [
    ("左侧", "left"),
    ("右侧", "right"),
]


class RinglessSettingsWidget(QWidget):
    """Composite widget: checkbox + side-row (label + combo).

    The side row is wrapped in a ``QWidget`` so visibility methods never
    operate on a QLayout.
    """

    changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._build_ui()

    # ── public API ──────────────────────────────────────────────────────

    _INDEX_TO_SIDE: Final[dict[int, ControlsSide]] = {0: "left", 1: "right"}
    _INDEX_TO_POSITION: Final[dict[int, ControlBarPosition]] = {0: "top", 1: "bottom"}

    def config(self) -> RinglessConfig:
        """Read current widget state as a typed RinglessConfig."""
        side = self._INDEX_TO_SIDE.get(
            self.side_combo.currentIndex(), "right"
        )
        position = self._INDEX_TO_POSITION.get(
            self.control_bar_position_combo.currentIndex(), "top"
        )
        return RinglessConfig(
            enabled=self.enabled_checkbox.isChecked(),
            controls_side=side,
            control_bar_position=position,
        )

    def set_config(self, config: RinglessConfig) -> None:
        """Push a RinglessConfig into the widget without emitting ``changed``."""
        self.enabled_checkbox.blockSignals(True)
        self.control_bar_position_combo.blockSignals(True)
        self.side_combo.blockSignals(True)

        self.enabled_checkbox.setChecked(config.enabled)
        self._select_position_item(config.control_bar_position)
        self._select_combo_item(config.controls_side)
        self.control_bar_position_row.setVisible(config.enabled)
        self.side_row_wrapper.setVisible(config.enabled)

        self.enabled_checkbox.blockSignals(False)
        self.control_bar_position_combo.blockSignals(False)
        self.side_combo.blockSignals(False)

    # ── internal ────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # -- toggle row (matches _make_setting_row style) -----------------
        self.enabled_checkbox = QCheckBox("")
        self.enabled_checkbox.setToolTip(i18n.tr(
            "隐藏色环并放大取色切片，界面更紧凑；可继续选择控制栏位置和前景/背景色位置"))
        self.enabled_checkbox.stateChanged.connect(self._on_checkbox_changed)

        cb_ref = self.enabled_checkbox

        class _ClickableToggleRow(QWidget):
            def mouseReleaseEvent(self, event):
                if event.button() == Qt.MouseButton.LeftButton:
                    cb_ref.click()
                super().mouseReleaseEvent(event)

        self.enabled_row = _ClickableToggleRow()
        self.enabled_row.setObjectName("SettingRow")
        toggle_layout = QHBoxLayout(self.enabled_row)
        toggle_layout.setContentsMargins(2, 3, 2, 3)
        toggle_layout.setSpacing(8)

        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)
        title_lbl = QLabel(i18n.tr("隐藏色环并放大取色切片"))
        title_lbl.setObjectName("RowTitle")
        text_layout.addWidget(title_lbl)
        sub_lbl = QLabel(i18n.tr("隐藏外圈色环以放大取色切片，适合紧凑窗口"))
        sub_lbl.setObjectName("RowSubtitle")
        sub_lbl.setWordWrap(True)
        text_layout.addWidget(sub_lbl)

        toggle_layout.addLayout(text_layout, 1)
        toggle_layout.addWidget(
            self.enabled_checkbox,
            0,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )
        layout.addWidget(self.enabled_row)

        # -- control-bar position row ---------------------------------------
        self.control_bar_position_row = QWidget()
        position_layout = QHBoxLayout(self.control_bar_position_row)
        position_layout.setContentsMargins(12, 0, 0, 0)
        position_layout.setSpacing(8)
        pos_lbl = QLabel(i18n.tr("控制栏位置"))
        pos_lbl.setMinimumWidth(98)
        position_layout.addWidget(pos_lbl)
        self.control_bar_position_combo = NonScrollComboBox()
        self.control_bar_position_combo.setToolTip(i18n.tr(
            "隐藏色环后控制栏显示在上方还是下方"))
        self.control_bar_position_combo.addItem(i18n.tr("上方"), "top")
        self.control_bar_position_combo.addItem(i18n.tr("下方"), "bottom")
        self.control_bar_position_combo.currentIndexChanged.connect(
            self._on_control_bar_position_changed
        )
        position_layout.addWidget(self.control_bar_position_combo, 1)
        layout.addWidget(self.control_bar_position_row)

        # -- side row (wrapped in QWidget) --------------------------------
        self.side_row_wrapper = QWidget()
        row = QHBoxLayout(self.side_row_wrapper)
        row.setContentsMargins(12, 0, 0, 0)
        row.setSpacing(8)

        self.side_label = QLabel(i18n.tr(_SIDE_LABEL))
        self.side_label.setMinimumWidth(98)
        row.addWidget(self.side_label)
        self.side_combo = NonScrollComboBox()
        self.side_combo.setToolTip(i18n.tr(
            "控制栏中前景/背景色块放在左侧还是右侧"))
        for display, key in _SIDE_ITEMS:
            self.side_combo.addItem(i18n.tr(display), key)
        self.side_combo.currentIndexChanged.connect(self._on_side_changed)
        row.addWidget(self.side_combo, 1)

        layout.addWidget(self.side_row_wrapper)

        # initial state: disabled → hide side row; combo defaults to "right"
        self._select_combo_item("right")
        self._select_position_item("top")
        self.control_bar_position_row.setVisible(False)
        self.side_row_wrapper.setVisible(False)

    def _select_combo_item(self, side: ControlsSide) -> None:
        idx = self.side_combo.findData(side)
        if idx >= 0:
            self.side_combo.setCurrentIndex(idx)

    def _on_checkbox_changed(self, _state: int) -> None:
        enabled = self.enabled_checkbox.isChecked()
        self.control_bar_position_row.setVisible(enabled)
        self.side_row_wrapper.setVisible(enabled)
        self.changed.emit()

    def _select_position_item(self, position: ControlBarPosition) -> None:
        idx = self.control_bar_position_combo.findData(position)
        if idx >= 0:
            self.control_bar_position_combo.setCurrentIndex(idx)

    def _on_control_bar_position_changed(self, _index: int) -> None:
        self.changed.emit()

    def _on_side_changed(self, _index: int) -> None:
        self.changed.emit()
