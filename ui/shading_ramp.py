"""Compact OKLCh shading / hue-shift ramp widget (non-activating, WinTab-safe)."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QMouseEvent, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QMenu, QSizePolicy, QWidget

from core import i18n
from core.shading_ramp import (
    SHADING_PRESETS,
    VALID_SHADING_STEPS,
    ShadingStep,
    generate_shading_ramp,
)
from ui.theme_contrast import readable_ink

_PRESET_LABELS: dict[str, str] = {
    "warm_light": "暖光冷影",
    "cool_light": "冷光暖影",
    "neutral": "纯明暗（无色相偏移）",
    "custom": "自定义角度",
}


class ShadingRampWidget(QWidget):
    """Row of perceptually balanced OKLCh shadow-to-highlight swatches."""

    color_picked = pyqtSignal(float, float, float)
    interactionStarted = pyqtSignal()
    interactionFinished = pyqtSignal()
    config_changed = pyqtSignal(dict)
    save_ramp_requested = pyqtSignal(list)
    send_endpoints_to_mixer_requested = pyqtSignal(tuple, tuple)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._steps_count: int = 7
        self._preset: str = "warm_light"
        self._hue_shift_deg: float = 28.0
        self._lightness_span: float = 0.36
        self._chroma_curve: float = 0.15
        self._base_rgb: tuple[int, int, int] = (200, 90, 70)
        self._locked: bool = False
        self._active_index: int | None = None
        self._hover_index: int | None = None
        self._dragging: bool = False
        self._scale: float = 1.0

        self._bg = QColor("#f0f0f0")
        self._border = QColor("#b8b8b8")
        self._text = QColor("#222222")

        self._steps: list[ShadingStep] = []
        self._rebuild_steps()

        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(i18n.tr("左键取色 · 双击重设基准色 · 右键切换预设或锁定"))

    def configure(
        self,
        *,
        steps: int | None = None,
        preset: str | None = None,
        hue_shift_deg: float | None = None,
        lightness_span: float | None = None,
        chroma_curve: float | None = None,
    ) -> bool:
        """Update ramp parameters. Returns True if layout geometry changed."""
        changed = False
        old_steps = self._steps_count
        if steps is not None:
            try:
                val = int(steps)
            except (TypeError, ValueError):
                val = 7
            if val in VALID_SHADING_STEPS and val != self._steps_count:
                self._steps_count = val
                changed = True
        if preset is not None:
            norm = str(preset).lower()
            if norm in SHADING_PRESETS and norm != self._preset:
                self._preset = norm
                changed = True
        if hue_shift_deg is not None:
            val_f = max(-90.0, min(90.0, float(hue_shift_deg)))
            if val_f != self._hue_shift_deg:
                self._hue_shift_deg = val_f
                changed = True
        if lightness_span is not None:
            val_f = max(0.12, min(0.55, float(lightness_span)))
            if val_f != self._lightness_span:
                self._lightness_span = val_f
                changed = True
        if chroma_curve is not None:
            val_f = max(0.0, min(0.4, float(chroma_curve)))
            if val_f != self._chroma_curve:
                self._chroma_curve = val_f
                changed = True
        if changed:
            self._active_index = None
            self._rebuild_steps()
            if self._steps_count != old_steps:
                self.updateGeometry()
            self.update()
        return self._steps_count != old_steps

    def set_base_color(self, r: int, g: int, b: int, *, force: bool = False) -> None:
        """Set the anchor color and regenerate the ramp unless locked."""
        rgb = (
            max(0, min(255, int(r))),
            max(0, min(255, int(g))),
            max(0, min(255, int(b))),
        )
        if self._locked and not force:
            return
        if rgb == self._base_rgb and self._steps and not force:
            return
        self._base_rgb = rgb
        self._active_index = None
        self._rebuild_steps()
        self.update()

    def sync_external_color(self, r: int, g: int, b: int) -> None:
        """Follow external color changes when unlocked, or clear stale pick highlight."""
        rgb = (
            max(0, min(255, int(r))),
            max(0, min(255, int(g))),
            max(0, min(255, int(b))),
        )
        if self._locked:
            if self._active_index is not None and 0 <= self._active_index < len(self._steps):
                if self._steps[self._active_index].rgb != rgb:
                    self._active_index = None
                    self.update()
            return
        self.set_base_color(*rgb)

    def set_locked(self, locked: bool) -> None:
        flag = bool(locked)
        if flag != self._locked:
            self._locked = flag
            self.update()

    def is_locked(self) -> bool:
        return self._locked

    def steps_rgb(self) -> list[tuple[int, int, int]]:
        return [s.rgb for s in self._steps]

    def apply_theme(
        self,
        bg,
        border_color,
        text,
        *,
        scale: float = 1.0,
    ) -> None:
        self._bg = QColor(bg)
        self._border = QColor(border_color)
        self._text = QColor(text)
        new_scale = max(0.65, min(2.0, float(scale)))
        if abs(new_scale - self._scale) > 1e-3:
            self._scale = new_scale
            self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        h = max(24, round(30.0 * self._scale))
        return QSize(max(180, round(200.0 * self._scale)), h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(120, max(24, round(30.0 * self._scale)))

    def _rebuild_steps(self) -> None:
        self._steps = generate_shading_ramp(
            self._base_rgb,
            steps=self._steps_count,
            preset=self._preset,
            hue_shift_deg=self._hue_shift_deg,
            lightness_span=self._lightness_span,
            chroma_curve=self._chroma_curve,
        )

    def _swatch_rect(self, index: int) -> QRectF:
        n = max(1, len(self._steps))
        gap = max(1.0, round(1.5 * self._scale))
        pad = 1.0
        total_w = max(1.0, self.width() - 2.0 * pad - gap * (n - 1))
        cell_w = total_w / n
        x = pad + index * (cell_w + gap)
        h = max(1.0, self.height() - 2.0 * pad)
        return QRectF(x, pad, cell_w, h)

    def _index_at(self, x: float) -> int:
        n = len(self._steps)
        if n <= 0:
            return -1
        gap = max(1.0, round(1.5 * self._scale))
        pad = 1.0
        total_w = max(1.0, self.width() - 2.0 * pad - gap * (n - 1))
        cell_w = total_w / n
        stride = cell_w + gap
        if stride <= 0.0:
            return 0
        idx = int((x - pad) // stride)
        return max(0, min(n - 1, idx))

    def _pick_at(self, x: float) -> None:
        idx = self._index_at(x)
        if not (0 <= idx < len(self._steps)):
            return
        self._active_index = idx
        r, g, b = self._steps[idx].rgb
        self.update()
        self.color_picked.emit(float(r), float(g), float(b))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self._open_context_menu(event.globalPosition().toPoint())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self.interactionStarted.emit()
            self._pick_at(event.position().x())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        idx = self._index_at(event.position().x())
        if idx != self._hover_index:
            self._hover_index = idx
            if 0 <= idx < len(self._steps):
                r, g, b = self._steps[idx].rgb
                self.setToolTip(f"#{r:02X}{g:02X}{b:02X} · {i18n.tr('左键取色 · 双击重设基准色 · 右键切换预设或锁定')}")
            self.update()
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            self._pick_at(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.interactionFinished.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        pending = getattr(self, "_pending_external_rgb", None)
        if pending is not None:
            self._pending_external_rgb = None
            self.sync_external_color(*pending)

    def hideEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._dragging = False
            self.interactionFinished.emit()
        super().hideEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position().x())
            if 0 <= idx < len(self._steps):
                r, g, b = self._steps[idx].rgb
                self.set_base_color(r, g, b, force=True)
                self.color_picked.emit(float(r), float(g), float(b))
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_index is not None:
            self._hover_index = None
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()

    def _emit_config(self, changes: dict) -> None:
        self.configure(**{
            ("hue_shift_deg" if k == "shadingRampHueShift" else
             "steps" if k == "shadingRampSteps" else
             "preset" if k == "shadingRampPreset" else k): v
            for k, v in changes.items()
        })
        self.config_changed.emit(changes)

    def _open_context_menu(self, global_pos) -> None:
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        menu.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
        menu.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        bg_hex = self._bg.name() if self._bg.alpha() > 0 else "#2a2a2a"
        menu.setStyleSheet(
            f"QMenu {{ background-color: {bg_hex}; border: 1px solid {self._border.name()};"
            f" color: {readable_ink(bg_hex)}; }}"
            "QMenu::item { padding: 4px 12px; }"
            "QMenu::item:selected { background-color: #5a94e2; color: #ffffff; }"
        )
        preset_menu = menu.addMenu(i18n.tr("色相偏移预设"))
        for key in SHADING_PRESETS:
            act = preset_menu.addAction(i18n.tr(_PRESET_LABELS[key]))
            act.setCheckable(True)
            act.setChecked(self._preset == key)
            act.triggered.connect(
                lambda _checked=False, p=key: self._emit_config({"shadingRampPreset": p})
            )

        steps_menu = menu.addMenu(i18n.tr("色阶数量"))
        for count in VALID_SHADING_STEPS:
            act = steps_menu.addAction(f"{count}")
            act.setCheckable(True)
            act.setChecked(self._steps_count == count)
            act.triggered.connect(
                lambda _checked=False, n=count: self._emit_config({"shadingRampSteps": n})
            )

        lock_act = menu.addAction(i18n.tr("锁定基准色"))
        lock_act.setCheckable(True)
        lock_act.setChecked(self._locked)
        lock_act.triggered.connect(lambda checked=False: self.set_locked(bool(checked)))

        menu.addSeparator()
        save_act = menu.addAction(i18n.tr("存为颜色组"))
        save_act.triggered.connect(lambda _checked=False: self.save_ramp_requested.emit(self.steps_rgb()))
        mix_act = menu.addAction(i18n.tr("发送两端到中间色"))
        mix_act.triggered.connect(
            lambda _checked=False: (
                self.send_endpoints_to_mixer_requested.emit(self._steps[0].rgb, self._steps[-1].rgb)
                if len(self._steps) >= 2
                else None
            )
        )
        menu.exec(global_pos)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._bg.alpha() > 0:
            painter.fillRect(self.rect(), self._bg)

        border_col = self._border if self._border.alpha() > 0 else QColor(127, 127, 127)
        for i, step in enumerate(self._steps):
            rect = self._swatch_rect(i)
            r, g, b = step.rgb
            fill = QColor(r, g, b)
            painter.setPen(QPen(border_col, 1.0))
            painter.setBrush(fill)
            painter.drawRect(rect)

            if step.is_anchor:
                cx = rect.center().x()
                by = rect.bottom() - 3.0
                d = max(2.6, 3.2 * self._scale)
                diamond = QPolygonF([
                    QPointF(cx, by - d * 2.0),
                    QPointF(cx + d, by - d),
                    QPointF(cx, by),
                    QPointF(cx - d, by - d),
                ])
                lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
                marker_fill = QColor("#ffd859") if self._locked else QColor("#ffffff" if lum < 140 else "#1a1a1a")
                marker_edge = QColor("#1a1a1a" if lum < 140 else "#ffffff")
                painter.setPen(QPen(marker_edge, 1.0))
                painter.setBrush(marker_fill)
                painter.drawPolygon(diamond)

            if i == self._active_index:
                painter.setPen(QPen(QColor(220, 40, 40), 2.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(rect.adjusted(1.0, 1.0, -1.0, -1.0))
            elif i == self._hover_index:
                painter.setPen(QPen(QColor(55, 88, 255), 1.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(rect.adjusted(0.8, 0.8, -0.8, -0.8))

        painter.end()
