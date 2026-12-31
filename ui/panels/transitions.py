"""Smooth, non-activating transitions for floating panels and dock hints.

All helpers degrade cleanly to immediate updates when running under Qt's
``offscreen`` platform (unless a test explicitly opts in), and every running
animation cancels cleanly when its target widget is hidden, dragged, or
destroyed so DWM never sees stale geometry or alpha state on Windows.
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass, field
import os
import sys
import time
import weakref

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import QApplication, QWidget

from core import i18n

_ANIMATIONS_OVERRIDE: bool | None = None
_ACTIVE_GHOSTS: list[QWidget] = []
VALID_ANIMATION_MODES: tuple[str, ...] = ("standard", "fast", "off")
_SPI_GETCLIENTAREAANIMATION = 0x1042
_ANIMATION_MODE: str = "standard"
_SYSTEM_ANIMATIONS_CACHE: bool | None = None

ZONE_LABELS: dict[str, str] = {
    "center": "堆叠",
    "merge_page": "合并标签页",
    "top": "放在上方",
    "bottom": "放在下方",
    "window_top": "放在顶部全宽",
    "window_bottom": "放在底部全宽",
    "left": "放在左侧",
    "right": "放在右侧",
}

_ZONE_LABELS_EN: dict[str, str] = {
    "center": "Stack",
    "merge_page": "Merge tab",
    "top": "Place above",
    "bottom": "Place below",
    "window_top": "Place full-width top",
    "window_bottom": "Place full-width bottom",
    "left": "Place left",
    "right": "Place right",
}


def system_animations_enabled(*, refresh: bool = False) -> bool:
    """Return whether OS-level client area animations are enabled."""
    global _SYSTEM_ANIMATIONS_CACHE
    if _SYSTEM_ANIMATIONS_CACHE is not None and not refresh:
        return _SYSTEM_ANIMATIONS_CACHE
    if sys.platform != "win32":
        _SYSTEM_ANIMATIONS_CACHE = True
        return True
    try:
        flag = ctypes.c_int(1)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(flag), 0
        )
        _SYSTEM_ANIMATIONS_CACHE = bool(flag.value) if ok else True
    except Exception:
        _SYSTEM_ANIMATIONS_CACHE = True
    return _SYSTEM_ANIMATIONS_CACHE


def get_animation_mode() -> str:
    """Return the active UI animation speed mode ('standard' | 'fast' | 'off')."""
    return _ANIMATION_MODE


def set_animation_mode(mode: str) -> str:
    """Set the active UI animation speed mode, falling back to 'standard'."""
    global _ANIMATION_MODE
    candidate = str(mode or "").strip().lower()
    _ANIMATION_MODE = candidate if candidate in VALID_ANIMATION_MODES else "standard"
    return _ANIMATION_MODE


def animations_enabled() -> bool:
    """Return True when desktop visual transitions should animate."""
    if _ANIMATIONS_OVERRIDE is not None:
        return bool(_ANIMATIONS_OVERRIDE)
    env_platform = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
    if env_platform == "offscreen":
        return False
    if not env_platform:
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None and app.platformName().lower() == "offscreen":
            return False
    if _ANIMATION_MODE == "off":
        return False
    return system_animations_enabled()


def scaled_duration_ms(base_ms: int) -> int:
    """Scale *base_ms* by the configured animation mode and OS preference."""
    base = max(0, int(base_ms))
    if base <= 0 or not animations_enabled() or _ANIMATION_MODE == "off":
        return 0
    if _ANIMATION_MODE == "fast":
        return max(40, int(round(base * 0.55)))
    return base


def set_animations_enabled_for_test(enabled: bool | None) -> None:
    """Override animation enablement for deterministic tests (None restores default)."""
    global _ANIMATIONS_OVERRIDE
    _ANIMATIONS_OVERRIDE = enabled


@contextmanager
def snap_widget_update(widget: QWidget | None):
    """Batch child reparenting/layout swaps to avoid intermediate frame flicker."""
    if widget is None:
        yield
        return
    was_enabled = widget.updatesEnabled()
    widget.setUpdatesEnabled(False)
    try:
        yield
    finally:
        widget.setUpdatesEnabled(was_enabled)
        if was_enabled and widget.isVisible():
            widget.update()


def _stop_attr_anim(widget: QWidget, attr: str) -> None:
    anim = getattr(widget, attr, None)
    if anim is not None:
        try:
            anim.stop()
            anim.deleteLater()
        except RuntimeError:
            pass
        setattr(widget, attr, None)


def cancel_window_animations(widget: QWidget | None, *, restore_opacity: float | None = 1.0) -> None:
    """Stop active reveal/geometry animations on ``widget`` safely."""
    if widget is None:
        return
    _stop_attr_anim(widget, "_reveal_opacity_anim")
    _stop_attr_anim(widget, "_geom_transition_anim")
    if restore_opacity is not None and callable(getattr(widget, "setWindowOpacity", None)):
        try:
            widget.setWindowOpacity(float(restore_opacity))
        except RuntimeError:
            pass


def animate_window_opacity(
    widget: QWidget,
    target_opacity: float,
    *,
    duration_ms: int = 120,
    attr: str = "_reveal_opacity_anim",
) -> None:
    """Ease ``widget.windowOpacity()`` toward ``target_opacity``."""
    _stop_attr_anim(widget, attr)
    target = max(0.0, min(1.0, float(target_opacity)))
    eff_ms = scaled_duration_ms(duration_ms)
    if eff_ms <= 0:
        if callable(getattr(widget, "setWindowOpacity", None)):
            widget.setWindowOpacity(target)
        return
    if not callable(getattr(widget, "windowOpacity", None)) or not callable(
        getattr(widget, "setWindowOpacity", None)
    ):
        return
    start = float(widget.windowOpacity())
    if abs(start - target) < 0.01:
        widget.setWindowOpacity(target)
        return

    anim = QVariantAnimation(widget)
    anim.setDuration(eff_ms)
    anim.setStartValue(start)
    anim.setEndValue(target)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    ref = weakref.ref(widget)

    def _on_val(value) -> None:
        w = ref()
        if w is None:
            return
        try:
            w.setWindowOpacity(float(value))
        except RuntimeError:
            pass

    def _on_done() -> None:
        w = ref()
        if w is not None and getattr(w, attr, None) is anim:
            setattr(w, attr, None)
        anim.deleteLater()

    anim.valueChanged.connect(_on_val)
    anim.finished.connect(_on_done)
    setattr(widget, attr, anim)
    anim.start()


def reveal_floating_window(
    window: QWidget,
    show_fn,
    *,
    target_opacity: float = 1.0,
    duration_ms: int = 155,
) -> None:
    """Reveal a prepared window once at its settled rect with a flicker-free fade-in.

    Setting ``windowOpacity`` to ``0.0`` *before* showing ensures DWM allocates the
    translucent layered surface and applies ``WS_EX_NOACTIVATE`` before any visible
    pixels hit the screen.
    """
    _stop_attr_anim(window, "_reveal_opacity_anim")
    target = max(0.0, min(1.0, float(target_opacity)))
    has_opacity = callable(getattr(window, "setWindowOpacity", None))
    if scaled_duration_ms(duration_ms) <= 0 or not has_opacity:
        if has_opacity:
            window.setWindowOpacity(target)
        show_fn()
        return

    window.setWindowOpacity(0.0)
    show_fn()
    animate_window_opacity(
        window, target, duration_ms=duration_ms, attr="_reveal_opacity_anim"
    )


class _DockTransitionGhost(QWidget):
    """Non-activating translucent snapshot that glides toward a dock or tear target."""

    def __init__(self, pixmap: QPixmap, start_rect: QRect, target_rect: QRect,
                 no_focus: bool, *, lerp_full: bool = False, start_opacity: float = 0.88):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pixmap = pixmap
        self._start_rect = QRect(start_rect)
        self._end_rect = QRect(target_rect) if target_rect.isValid() else QRect(start_rect)
        self._no_focus = bool(no_focus)
        self._lerp_full = bool(lerp_full)
        self._start_opacity = float(start_opacity)
        self.setGeometry(self._start_rect)

    def paintEvent(self, _event) -> None:
        if self._pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(self.rect(), self._pixmap)

    def play(self, duration_ms: int = 165) -> None:
        eff_ms = scaled_duration_ms(duration_ms)
        if eff_ms <= 0:
            self.stop()
            return
        _ACTIVE_GHOSTS.append(self)
        self.setWindowOpacity(self._start_opacity)
        self.show()
        if self._no_focus:
            try:
                from ui.panels.floating import apply_no_activate
                apply_no_activate(self, True)
            except Exception:
                pass

        anim = QVariantAnimation(self)
        anim.setDuration(eff_ms)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        ref = weakref.ref(self)

        def _lerp(a: int, b: int, t: float) -> int:
            return int(round(a + (b - a) * t))

        s = self._start_rect
        e = self._end_rect
        if self._lerp_full:
            target_end = e
        else:
            # Glide ~75% toward the center of the dock slot while shrinking gently
            # rather than collapsing all the way to zero width/height.
            end_w = max(48, int(s.width() * 0.55 + e.width() * 0.45))
            end_h = max(32, int(s.height() * 0.55 + e.height() * 0.45))
            ec = e.center()
            target_end = QRect(ec.x() - end_w // 2, ec.y() - end_h // 2, end_w, end_h)

        def _on_val(val) -> None:
            w = ref()
            if w is None:
                return
            t = float(val)
            try:
                w.setWindowOpacity(max(0.0, w._start_opacity * (1.0 - t)))
                w.setGeometry(QRect(
                    _lerp(s.x(), target_end.x(), t),
                    _lerp(s.y(), target_end.y(), t),
                    _lerp(s.width(), target_end.width(), t),
                    _lerp(s.height(), target_end.height(), t),
                ))
            except RuntimeError:
                pass

        def _cleanup() -> None:
            w = ref()
            if w is not None:
                w.stop()

        anim.valueChanged.connect(_on_val)
        anim.finished.connect(_cleanup)
        self._anim = anim
        anim.start()

    def stop(self) -> None:
        anim = getattr(self, "_anim", None)
        self._anim = None
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass
        try:
            _ACTIVE_GHOSTS.remove(self)
        except ValueError:
            pass
        try:
            self.hide()
            self.deleteLater()
        except RuntimeError:
            pass


def capture_window_snapshot(window: QWidget | None) -> tuple[QPixmap, QRect] | None:
    """Capture a live floating window's pixmap and global rect before docking."""
    if window is None or not animations_enabled():
        return None
    try:
        if not window.isVisible() or window.width() <= 0 or window.height() <= 0:
            return None
        pixmap = window.grab()
        if pixmap.isNull():
            return None
        return (pixmap, QRect(window.geometry()))
    except RuntimeError:
        return None


def spawn_dock_ghost(
    snapshot: tuple[QPixmap, QRect] | None,
    target_global_rect: QRect,
    *,
    no_focus: bool = True,
    duration_ms: int = 165,
) -> None:
    """Play a brief glide+fade ghost after a floating window docks/merges."""
    if snapshot is None or not animations_enabled():
        return
    pixmap, start_rect = snapshot
    if pixmap.isNull() or not start_rect.isValid():
        return
    ghost = _DockTransitionGhost(pixmap, start_rect, target_global_rect, no_focus)
    ghost.play(duration_ms=duration_ms)


def spawn_tear_ghost(
    snapshot: tuple[QPixmap, QRect] | None,
    target_global_rect: QRect,
    *,
    no_focus: bool = True,
    duration_ms: int = 185,
) -> None:
    """Play an outward glide+fade ghost when tearing a docked panel into floating."""
    if snapshot is None or scaled_duration_ms(duration_ms) <= 0:
        return
    pixmap, start_rect = snapshot
    if pixmap.isNull() or not start_rect.isValid() or not target_global_rect.isValid():
        return
    ghost = _DockTransitionGhost(
        pixmap,
        start_rect,
        target_global_rect,
        no_focus,
        lerp_full=True,
        start_opacity=0.78,
    )
    ghost.play(duration_ms=duration_ms)


class _FadeOutGhost(QWidget):
    """Click-through, non-activating fade-out snapshot for popup/auto-hide."""

    def __init__(self, pixmap: QPixmap, rect: QRect, *, start_opacity: float = 1.0):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pixmap = pixmap
        self._start_opacity = max(0.0, min(1.0, float(start_opacity)))
        self._anim: QVariantAnimation | None = None
        self.setGeometry(QRect(rect))

    def paintEvent(self, _event) -> None:
        if self._pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(self.rect(), self._pixmap)

    def play(self, duration_ms: int = 65) -> None:
        eff_ms = scaled_duration_ms(duration_ms)
        if eff_ms <= 0:
            self.stop()
            return
        _ACTIVE_GHOSTS.append(self)
        self.setWindowOpacity(self._start_opacity)
        self.show()
        try:
            from ui.panels.floating import apply_no_activate
            apply_no_activate(self, True)
        except Exception:
            pass
        anim = QVariantAnimation(self)
        anim.setDuration(eff_ms)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        ref = weakref.ref(self)

        def _on_val(val) -> None:
            w = ref()
            if w is None:
                return
            try:
                w.setWindowOpacity(max(0.0, w._start_opacity * (1.0 - float(val))))
            except RuntimeError:
                pass

        def _cleanup() -> None:
            w = ref()
            if w is not None:
                w.stop()

        anim.valueChanged.connect(_on_val)
        anim.finished.connect(_cleanup)
        self._anim = anim
        anim.start()

    def stop(self) -> None:
        anim = self._anim
        self._anim = None
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass
        try:
            _ACTIVE_GHOSTS.remove(self)
        except ValueError:
            pass
        try:
            self.hide()
            self.deleteLater()
        except RuntimeError:
            pass


def spawn_fade_out_ghost(
    window: QWidget | None,
    *,
    duration_ms: int = 65,
) -> _FadeOutGhost | None:
    """Leave a brief click-through fading snapshot while *window* moves/hides now."""
    if window is None or scaled_duration_ms(duration_ms) <= 0:
        return None
    snapshot = capture_window_snapshot(window)
    if snapshot is None:
        return None
    pixmap, rect = snapshot
    if pixmap.isNull() or not rect.isValid():
        return None
    try:
        start_op = float(window.windowOpacity())
    except RuntimeError:
        return None
    if start_op <= 0.02:
        return None
    ghost = _FadeOutGhost(pixmap, rect, start_opacity=start_op)
    ghost.play(duration_ms=duration_ms)
    return ghost


class PulseAnimator:
    """Lightweight 0..1 decaying feedback pulse bound to a widget."""

    def __init__(self, widget: QWidget) -> None:
        self._widget_ref = weakref.ref(widget)
        self._anim: QVariantAnimation | None = None
        self.active: bool = False
        self.strength: float = 0.0
        self.color: QColor | None = None
        self.slot: str | None = None

    def trigger(
        self,
        color: QColor | str | None = None,
        *,
        duration_ms: int = 140,
        slot: str | None = None,
    ) -> bool:
        widget = self._widget_ref()
        if widget is None:
            return False
        self.stop()
        self.color = QColor(color) if color is not None else None
        self.slot = slot
        eff_ms = scaled_duration_ms(duration_ms)
        if eff_ms <= 0:
            try:
                widget.update()
            except RuntimeError:
                pass
            return False
        self.active = True
        self.strength = 1.0
        anim = QVariantAnimation(widget)
        anim.setDuration(eff_ms)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        ref = weakref.ref(self)

        def _on_val(val) -> None:
            p = ref()
            if p is None:
                return
            p.strength = max(0.0, min(1.0, float(val)))
            w = p._widget_ref()
            if w is not None:
                try:
                    w.update()
                except RuntimeError:
                    pass

        def _on_done() -> None:
            p = ref()
            if p is None:
                return
            p.active = False
            p.strength = 0.0
            if p._anim is anim:
                p._anim = None
            anim.deleteLater()
            w = p._widget_ref()
            if w is not None:
                try:
                    w.update()
                except RuntimeError:
                    pass

        anim.valueChanged.connect(_on_val)
        anim.finished.connect(_on_done)
        self._anim = anim
        anim.start()
        try:
            widget.update()
        except RuntimeError:
            pass
        return True

    def stop(self) -> None:
        anim = self._anim
        self._anim = None
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass
        self.active = False
        self.strength = 0.0


def trigger_preview_pulse(
    box: QWidget,
    slot: str | None = None,
    color: QColor | str | None = None,
    *,
    duration_ms: int = 140,
) -> bool:
    """Trigger a decaying swatch pulse on a ColorPreviewBox-compatible widget."""
    target_slot = slot if slot in ("fg", "bg") else box.active_slot
    pulse_color = color if color is not None else box.active_border_color
    return box._pulse.trigger(pulse_color, duration_ms=duration_ms, slot=target_slot)


def paint_preview_pulse(box: QWidget, painter: QPainter) -> None:
    """Paint a fading pulse ring around the active/target swatch slot."""
    pulse = getattr(box, "_pulse", None)
    if pulse is None or not pulse.active or pulse.strength <= 0.01:
        return
    s = pulse.strength
    slot = pulse.slot if pulse.slot in ("fg", "bg") else box.active_slot
    c = QColor(pulse.color or box.active_border_color)
    c.setAlpha(int(round(225 * s)))
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(c, 1.5 + 1.5 * s))
    grow = (1.0 - s) * 2.0
    rects = box._ringless_swatch_rects()
    if rects is not None and box._ringless_layout is not None:
        rect = rects[0] if slot == "fg" else rects[1]
        radius = 1.0 if box._swatch_shape == "square" else float(box._ringless_layout.corner_radius)
        painter.drawRoundedRect(
            rect.adjusted(-grow, -grow, grow, grow),
            radius + grow * 0.5,
            radius + grow * 0.5,
        )
    else:
        fg_cx, fg_cy, fg_r, bg_cx, bg_cy, bg_r = box.legacy_circle_geometry()
        cx, cy, r = (fg_cx, fg_cy, fg_r) if slot == "fg" else (bg_cx, bg_cy, bg_r)
        if box._swatch_shape == "square":
            half = max(4.0, r * 0.84) + grow
            painter.drawRect(QRectF(cx - half, cy - half, half * 2.0, half * 2.0))
        else:
            painter.drawEllipse(QPointF(cx, cy), r + grow, r + grow)
    painter.restore()


def zone_label(zone: str) -> str:
    """Return a concise label for a drop zone in the active language."""
    labels = _ZONE_LABELS_EN if i18n.get_language() == i18n.LANG_EN else ZONE_LABELS
    return labels.get(str(zone), "")


def capture_widget_snapshot(widget: QWidget | None) -> tuple[QPixmap, QRect] | None:
    """Capture a live child widget's pixmap and global rect before layout rebuild."""
    if widget is None or not animations_enabled():
        return None
    try:
        if not widget.isVisible() or widget.width() <= 0 or widget.height() <= 0:
            return None
        pixmap = widget.grab()
        if pixmap.isNull():
            return None
        global_rect = QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())
        return (pixmap, global_rect)
    except RuntimeError:
        return None


class _InWindowGlideOverlay(QWidget):
    """Child-widget snapshot glide inside a host window (no extra top-level HWND)."""

    def __init__(
        self,
        host_window: QWidget,
        pixmap: QPixmap,
        start_rect: QRect,
        end_rect: QRect,
    ):
        super().__init__(host_window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pixmap = pixmap
        self._start_rect = QRect(start_rect)
        self._end_rect = QRect(end_rect)
        self._progress = 0.0
        self._anim: QVariantAnimation | None = None
        self.setGeometry(self._start_rect)

    def paintEvent(self, _event) -> None:
        if self._pixmap.isNull():
            return
        alpha = max(0.0, 0.72 * (1.0 - self._progress))
        if alpha <= 0.01:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setOpacity(alpha)
        painter.drawPixmap(self.rect(), self._pixmap)
        pen = QPen(QColor(77, 156, 255, int(round(190 * (1.0 - self._progress)))), 1.5)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 4, 4)

    def stop(self) -> None:
        anim = getattr(self, "_anim", None)
        if anim is not None:
            anim.stop()
            anim.deleteLater()
            self._anim = None
        self.hide()
        self.deleteLater()

    def play(self, duration_ms: int = 160) -> None:
        eff_ms = scaled_duration_ms(duration_ms)
        if eff_ms <= 0:
            self.stop()
            return
        self.show()
        self.raise_()
        anim = QVariantAnimation(self)
        anim.setDuration(max(40, eff_ms))
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        ref = weakref.ref(self)

        def _lerp(a: int, b: int, t: float) -> int:
            return int(round(a + (b - a) * t))

        s = self._start_rect
        e = self._end_rect

        def _on_val(val) -> None:
            w = ref()
            if w is None:
                return
            t = float(val)
            w._progress = t
            try:
                w.setGeometry(QRect(
                    _lerp(s.x(), e.x(), t),
                    _lerp(s.y(), e.y(), t),
                    max(1, _lerp(s.width(), e.width(), t)),
                    max(1, _lerp(s.height(), e.height(), t)),
                ))
                w.update()
            except RuntimeError:
                pass

        def _on_done() -> None:
            w = ref()
            if w is not None:
                parent = w.parentWidget()
                if parent is not None and getattr(parent, "_glide_overlay", None) is w:
                    setattr(parent, "_glide_overlay", None)
                w._anim = None
                w.hide()
                w.deleteLater()

        anim.valueChanged.connect(_on_val)
        anim.finished.connect(_on_done)
        self._anim = anim
        anim.start()


class _PanelLandingOverlay(QWidget):
    """Non-activating child highlight overlay marking where a panel settled."""

    def __init__(self, target: QWidget):
        super().__init__(target)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._target_ref = weakref.ref(target)
        self._progress = 0.0
        self._anim: QVariantAnimation | None = None
        target.installEventFilter(self)
        self.setGeometry(target.rect())

    def eventFilter(self, obj, event):
        target = self._target_ref()
        if obj is target and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            try:
                self.setGeometry(target.rect())
                self.raise_()
            except RuntimeError:
                pass
        elif obj is target and event.type() == QEvent.Type.Hide:
            self.stop()
        return super().eventFilter(obj, event)

    def paintEvent(self, _event) -> None:
        t = self._progress
        fade = max(0.0, 1.0 - t)
        if fade <= 0.01 or self.width() <= 2 or self.height() <= 2:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        inset = 1 + int(round(fade * 3))
        box = self.rect().adjusted(inset, inset, -inset - 1, -inset - 1)
        if box.width() <= 2 or box.height() <= 2:
            box = self.rect().adjusted(1, 1, -2, -2)
        fill = QColor(77, 156, 255, int(round(38 * (fade ** 1.3))))
        border = QColor(77, 156, 255, int(round(230 * fade)))
        pen = QPen(border, max(1.2, 2.2 * fade + 0.8))
        painter.setBrush(fill)
        painter.setPen(pen)
        painter.drawRoundedRect(box, 5, 5)
        bar_alpha = int(round(220 * fade))
        if bar_alpha > 4:
            accent = QColor(145, 205, 255, bar_alpha)
            bar_w = max(8, int(round(box.width() * (0.45 + 0.55 * t))))
            bar_x = box.center().x() - bar_w // 2
            painter.fillRect(QRect(bar_x, box.top() + 1, bar_w, 2), accent)

    def stop(self) -> None:
        target = self._target_ref()
        if target is not None:
            try:
                target.removeEventFilter(self)
                if getattr(target, "_landing_overlay", None) is self:
                    setattr(target, "_landing_overlay", None)
            except RuntimeError:
                pass
        anim = getattr(self, "_anim", None)
        if anim is not None:
            anim.stop()
            anim.deleteLater()
            self._anim = None
        self.hide()
        self.deleteLater()

    def play(self, duration_ms: int = 220) -> None:
        eff_ms = scaled_duration_ms(duration_ms)
        if eff_ms <= 0:
            self.stop()
            return
        self.show()
        self.raise_()
        anim = QVariantAnimation(self)
        anim.setDuration(max(40, eff_ms))
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        ref = weakref.ref(self)

        def _on_val(val) -> None:
            ov = ref()
            if ov is None:
                return
            ov._progress = float(val)
            try:
                ov.update()
            except RuntimeError:
                pass

        def _on_done() -> None:
            ov = ref()
            if ov is not None:
                ov.stop()

        anim.valueChanged.connect(_on_val)
        anim.finished.connect(_on_done)
        self._anim = anim
        anim.start()


def animate_panel_landing(
    target_widget: QWidget | None,
    *,
    start_snapshot: tuple[QPixmap, QRect] | None = None,
    duration_ms: int = 220,
) -> bool:
    """Play a soft non-activating settle highlight (and optional glide) on drop."""
    if target_widget is None or not animations_enabled() or duration_ms <= 0:
        return False
    try:
        if (
            not target_widget.isVisible()
            or target_widget.width() <= 0
            or target_widget.height() <= 0
        ):
            return False
        prev = getattr(target_widget, "_landing_overlay", None)
        if prev is not None:
            try:
                prev.stop()
            except RuntimeError:
                pass
        overlay = _PanelLandingOverlay(target_widget)
        setattr(target_widget, "_landing_overlay", overlay)
        overlay.play(duration_ms=duration_ms)

        if start_snapshot is not None:
            pixmap, start_global = start_snapshot
            top_win = target_widget.window()
            if (
                not pixmap.isNull()
                and start_global.isValid()
                and top_win is not None
                and top_win.isVisible()
            ):
                start_local = QRect(
                    top_win.mapFromGlobal(start_global.topLeft()),
                    start_global.size(),
                )
                end_global = QRect(
                    target_widget.mapToGlobal(QPoint(0, 0)),
                    target_widget.size(),
                )
                end_local = QRect(
                    top_win.mapFromGlobal(end_global.topLeft()),
                    end_global.size(),
                )
                travel = (
                    abs(start_local.x() - end_local.x())
                    + abs(start_local.y() - end_local.y())
                )
                bounds = top_win.rect().adjusted(-140, -140, 140, 140)
                if travel > 4 and bounds.intersects(start_local):
                    prev_glide = getattr(top_win, "_glide_overlay", None)
                    if prev_glide is not None:
                        try:
                            prev_glide.stop()
                        except RuntimeError:
                            pass
                    glide = _InWindowGlideOverlay(
                        top_win, pixmap, start_local, end_local
                    )
                    setattr(top_win, "_glide_overlay", glide)
                    glide.play(duration_ms=min(170, max(90, int(duration_ms * 0.78))))
        return True
    except RuntimeError:
        return False


@dataclass
class TearHandoff:
    """Tear-out preview geometry and snapshot handed off to FloatingPanelWindow."""

    panel_id: str
    target_rect: QRect
    snapshot: QPixmap | None = None
    source_rect: QRect = field(default_factory=QRect)
    preview: _DragTearPreview | None = None
    from_drag: bool = False
    created_at: float = 0.0

    def drag_origin(self) -> QPoint | None:
        """Top-left point of the active drag tear preview, if any."""
        if self.from_drag and self.target_rect.isValid():
            return self.target_rect.topLeft()
        return None

    def has_visible_preview(self) -> bool:
        """True when a temporary preview window is currently displayed."""
        return self.preview is not None and self.preview.isVisible()


_PENDING_TEAR_HANDOFFS: dict[str, TearHandoff] = {}


def _clear_pending_handoff(panel_id: str) -> None:
    existing = _PENDING_TEAR_HANDOFFS.pop(str(panel_id), None)
    if existing is not None and existing.preview is not None:
        try:
            existing.preview.dismiss_immediate()
        except RuntimeError:
            pass


def register_tear_handoff(
    panel_id: str,
    target_rect: QRect,
    snapshot: QPixmap | None = None,
    *,
    source_rect: QRect | None = None,
    preview: _DragTearPreview | None = None,
    from_drag: bool = False,
) -> TearHandoff:
    """Record a tear-out handoff to align/cross-fade the new floating window."""
    key = str(panel_id)
    _clear_pending_handoff(key)
    handoff = TearHandoff(
        panel_id=key,
        target_rect=QRect(target_rect) if target_rect.isValid() else QRect(),
        snapshot=snapshot,
        source_rect=QRect(source_rect) if source_rect is not None else QRect(),
        preview=preview,
        from_drag=bool(from_drag),
        created_at=time.monotonic(),
    )
    _PENDING_TEAR_HANDOFFS[key] = handoff
    return handoff


def register_tear_snapshot(
    panel_id: str,
    snapshot: tuple[QPixmap, QRect] | None,
) -> TearHandoff | None:
    """Save a fallback snapshot before detaching (preserves any active drag handoff)."""
    if snapshot is None or not animations_enabled():
        return None
    key = str(panel_id)
    existing = _PENDING_TEAR_HANDOFFS.get(key)
    if existing is not None and existing.from_drag:
        return existing
    pixmap, rect = snapshot
    if pixmap.isNull() or not rect.isValid():
        return None
    return register_tear_handoff(
        key,
        QRect(),
        pixmap,
        source_rect=rect,
        preview=None,
        from_drag=False,
    )


def has_pending_drag_handoff(panel_id: str) -> bool:
    """True if an active drag tear handoff awaits *panel_id*."""
    existing = _PENDING_TEAR_HANDOFFS.get(str(panel_id))
    return existing is not None and existing.from_drag


def consume_tear_handoff(
    panel_id: str,
    *,
    max_age_s: float = 2.5,
) -> TearHandoff | None:
    """Pop and validate a pending tear-out handoff for *panel_id*."""
    key = str(panel_id)
    handoff = _PENDING_TEAR_HANDOFFS.pop(key, None)
    if handoff is None:
        return None
    if handoff.preview is not None:
        try:
            handoff.preview.disarm_safety_fade()
        except RuntimeError:
            handoff.preview = None
    if (time.monotonic() - handoff.created_at) > max_age_s:
        if handoff.preview is not None:
            try:
                handoff.preview.dismiss_immediate()
            except RuntimeError:
                pass
        return None
    return handoff


def _floating_size_from_chrome(content_size: QSize, chrome) -> QSize:
    """Compute the real FloatingPanelWindow outer dimensions for *content_size*."""
    from ui.panels.drag import PanelTitleBar
    from ui.panels.floating import BORDER, MIN_FLOATING_SIZE

    border = chrome.border_width if chrome is not None else BORDER
    bar = (
        max(12, int(round(PanelTitleBar.FLOATING_HEIGHT * chrome.scale)))
        if chrome is not None and chrome.scale
        else PanelTitleBar.FLOATING_HEIGHT
    )
    pad = chrome.content_margins if chrome is not None else (4, 6, 4, 6)
    gap = chrome.grip_gap if chrome is not None else 4
    w = max(MIN_FLOATING_SIZE[0], content_size.width()) + border * 2 + int(pad[0]) + int(pad[2])
    h = max(MIN_FLOATING_SIZE[1], content_size.height()) + bar + border + int(pad[1]) + int(gap) + int(pad[3])
    return QSize(w, h)


def _clamp_tear_card_rect(cursor_pos: QPoint, anchor: QPoint, card_size: QSize) -> QRect:
    w = card_size.width()
    h = card_size.height()
    rx = int(cursor_pos.x() - anchor.x())
    ry = int(cursor_pos.y() - anchor.y())
    scr = QApplication.screenAt(cursor_pos) or QApplication.primaryScreen()
    if scr is not None:
        pg = scr.availableGeometry()
        if pg.width() >= w:
            rx = max(pg.x(), min(rx, pg.right() - w + 1))
        if pg.height() >= h:
            ry = max(pg.y(), min(ry, pg.bottom() - h + 1))
    return QRect(rx, ry, w, h)


def capture_preview_content(
    source_widget: QWidget | None,
    overlay_widget: QWidget | None = None,
) -> tuple[QPixmap, QRect, QSize] | None:
    """Render *source_widget* 1:1 on a transparent backing so chrome opacity matches."""
    if source_widget is None or not animations_enabled():
        return None
    try:
        if (
            not source_widget.isVisible()
            or source_widget.width() <= 0
            or source_widget.height() <= 0
        ):
            return None
        dpr = max(1.0, float(source_widget.devicePixelRatioF() or 1.0))
        w_px = max(1, int(round(source_widget.width() * dpr)))
        h_px = max(1, int(round(source_widget.height() * dpr)))
        pm = QPixmap(w_px, h_px)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        source_widget.render(pm, QPoint(0, 0), flags=QWidget.RenderFlag.DrawChildren)
        if (
            overlay_widget is not None
            and overlay_widget.isVisible()
            and overlay_widget.width() > 0
            and overlay_widget.height() > 0
        ):
            src_global = QRect(
                source_widget.mapToGlobal(QPoint(0, 0)), source_widget.size()
            )
            ov_global = QRect(
                overlay_widget.mapToGlobal(QPoint(0, 0)), overlay_widget.size()
            )
            if src_global.intersects(ov_global):
                rel = source_widget.mapFromGlobal(ov_global.topLeft())
                overlay_widget.render(pm, rel, flags=QWidget.RenderFlag.DrawChildren)
        global_rect = QRect(
            source_widget.mapToGlobal(QPoint(0, 0)), source_widget.size()
        )
        return (pm, global_rect, QSize(source_widget.size()))
    except RuntimeError:
        return None


class _SnapshotBodyWidget(QWidget):
    """Transparent 1:1 widget canvas displaying a rendered panel without rescaling."""

    def __init__(self, pixmap: QPixmap | None, logical_size: QSize, parent=None):
        super().__init__(parent)
        self._pixmap = pixmap
        self._logical_size = QSize(max(120, logical_size.width()), max(24, logical_size.height()))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedSize(self._logical_size)

    def sizeHint(self) -> QSize:
        return QSize(self._logical_size)

    def paintEvent(self, _event) -> None:
        if self._pixmap is None or self._pixmap.isNull():
            return
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._pixmap)


class _DragTearPreview:
    """Disposable real FloatingPanelWindow preview shown while dragging out."""

    def __init__(
        self,
        panel_id: str,
        title: str,
        snapshot: QPixmap | None,
        content_size: QSize,
        chrome,
        grab_offset: QPoint,
        initial_cursor: QPoint,
        *,
        no_focus: bool = True,
    ):
        from ui.panels.drag import PanelTitleBar
        from ui.panels.floating import BORDER, FloatingPanelWindow

        self._panel_id = str(panel_id)
        self._no_focus = bool(no_focus)
        self._active = False
        self._handed_off = False
        self._anim: QVariantAnimation | None = None
        self._safety_timer: QTimer | None = None

        win = FloatingPanelWindow(
            self._panel_id,
            str(title or panel_id),
            None,
            no_focus=True,
            preview_only=True,
        )
        win._title_override = str(title or panel_id)
        body = _SnapshotBodyWidget(snapshot, content_size, win)
        with win.batch_setup():
            win.set_panel(body, self._panel_id)
            body.show()
            if chrome is not None:
                win.apply_chrome(chrome)
            target_size = _floating_size_from_chrome(content_size, chrome)
            win.resize(target_size)
            win.adjust_size_for_content(min_content_h=content_size.height())

        self.window = win
        self._card_size = QSize(win.size())
        edge = max(0, chrome.border_width if chrome is not None else BORDER)
        bar_h = (
            max(12, int(round(PanelTitleBar.FLOATING_HEIGHT * chrome.scale)))
            if chrome is not None and chrome.scale
            else PanelTitleBar.FLOATING_HEIGHT
        )
        top_inset_pad = edge if (chrome is not None and chrome.title_inset) else 0
        ax = max(18, min(int(grab_offset.x()) + edge, max(24, self._card_size.width() - 40)))
        ay = max(6, min(int(grab_offset.y()) + top_inset_pad, bar_h + top_inset_pad - 3))
        self._anchor = QPoint(ax, ay)
        self._card_rect = _clamp_tear_card_rect(
            initial_cursor, self._anchor, self._card_size
        )
        # Never spawn a HWND at (0, 0) if/when shown.
        win.setWindowOpacity(0.0)
        win.setGeometry(self._card_rect)

    def isVisible(self) -> bool:
        try:
            return bool(self.window.isVisible())
        except RuntimeError:
            return False

    def windowFlags(self):
        return self.window.windowFlags()

    def geometry(self) -> QRect:
        return self.window.geometry()

    def card_rect_for_cursor(self, cursor_pos: QPoint) -> QRect:
        return _clamp_tear_card_rect(cursor_pos, self._anchor, self._card_size)

    def card_target_rect(self) -> QRect:
        return QRect(self._card_rect)

    def is_tear_active(self) -> bool:
        return self._active

    def follow_cursor(self, cursor_pos: QPoint) -> None:
        if self._handed_off:
            return
        new_card = self.card_rect_for_cursor(cursor_pos)
        self._card_rect = new_card
        try:
            if self.window.isVisible() and self.window.geometry() != new_card:
                self.window.setGeometry(new_card)
        except RuntimeError:
            pass

    def set_tear_active(self, active: bool) -> None:
        if self._handed_off:
            return
        active = bool(active)
        if active == self._active:
            return
        self._active = active
        self._stop_anim()
        win = self.window

        if active:
            if not win.isVisible():
                win.setWindowOpacity(0.0)
                win.setGeometry(self._card_rect)
                win.show()
                try:
                    from ui.panels.floating import apply_no_activate
                    apply_no_activate(win, True)
                except Exception:
                    pass
            self._animate_opacity(target=1.0, duration_ms=115, hide_on_done=False)
        else:
            if not win.isVisible():
                return
            self._animate_opacity(target=0.0, duration_ms=85, hide_on_done=True)

    def arm_safety_fade(self, timeout_ms: int = 420) -> None:
        self.disarm_safety_fade()
        timer = QTimer(self.window)
        timer.setSingleShot(True)
        timer.setInterval(max(100, int(timeout_ms)))
        ref = weakref.ref(self)

        def _on_timeout() -> None:
            p = ref()
            if p is None or p._handed_off:
                return
            _PENDING_TEAR_HANDOFFS.pop(p._panel_id, None)
            p.handoff_to_window(None, duration_ms=95)

        timer.timeout.connect(_on_timeout)
        self._safety_timer = timer
        timer.start()

    def disarm_safety_fade(self) -> None:
        timer = self._safety_timer
        self._safety_timer = None
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except RuntimeError:
                pass

    def handoff_to_window(
        self,
        window: QWidget | None,
        duration_ms: int = 70,
    ) -> None:
        """Dissolve and discard the temporary preview once the permanent window appears."""
        self.disarm_safety_fade()
        if self._handed_off:
            return
        self._handed_off = True
        self._stop_anim()
        win = self.window
        if not win.isVisible():
            self.dismiss_immediate()
            return
        if self not in _ACTIVE_GHOSTS:
            _ACTIVE_GHOSTS.append(self)

        start_rect = QRect(win.geometry())
        target_rect = start_rect
        if window is not None:
            try:
                wg = window.geometry()
                if wg.isValid():
                    target_rect = QRect(wg)
            except RuntimeError:
                pass

        eff_ms = scaled_duration_ms(duration_ms)
        if eff_ms <= 0:
            self.dismiss_immediate()
            return
        start_opacity = max(0.05, float(win.windowOpacity()))
        anim = QVariantAnimation(win)
        anim.setDuration(max(40, eff_ms))
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        ref = weakref.ref(self)

        def _lerp(a: int, b: int, t: float) -> int:
            return int(round(a + (b - a) * t))

        def _on_val(val) -> None:
            p = ref()
            if p is None:
                return
            t = float(val)
            try:
                p.window.setWindowOpacity(max(0.0, start_opacity * (1.0 - t)))
                if start_rect != target_rect:
                    p.window.setGeometry(
                        QRect(
                            _lerp(start_rect.x(), target_rect.x(), t),
                            _lerp(start_rect.y(), target_rect.y(), t),
                            _lerp(start_rect.width(), target_rect.width(), t),
                            _lerp(start_rect.height(), target_rect.height(), t),
                        )
                    )
            except RuntimeError:
                pass

        def _on_done() -> None:
            p = ref()
            if p is not None:
                p.dismiss_immediate()

        anim.valueChanged.connect(_on_val)
        anim.finished.connect(_on_done)
        self._anim = anim
        anim.start()

    def dismiss_immediate(self) -> None:
        self.disarm_safety_fade()
        self._stop_anim()
        try:
            _ACTIVE_GHOSTS.remove(self)
        except ValueError:
            pass
        try:
            self.window.hide()
            self.window.deleteLater()
        except RuntimeError:
            pass

    stop = dismiss_immediate

    def _stop_anim(self) -> None:
        anim = self._anim
        self._anim = None
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass

    def _animate_opacity(
        self,
        *,
        target: float,
        duration_ms: int,
        hide_on_done: bool,
    ) -> None:
        win = self.window
        eff_ms = scaled_duration_ms(duration_ms)
        if eff_ms <= 0:
            try:
                win.setWindowOpacity(max(0.0, min(1.0, float(target))))
                if hide_on_done and not self._active:
                    win.hide()
            except RuntimeError:
                pass
            return
        start_op = max(0.0, min(1.0, float(win.windowOpacity())))
        anim = QVariantAnimation(win)
        anim.setDuration(max(40, eff_ms))
        anim.setStartValue(start_op)
        anim.setEndValue(float(target))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        ref = weakref.ref(self)

        def _on_val(val) -> None:
            p = ref()
            if p is None or p._handed_off:
                return
            try:
                p.window.setWindowOpacity(max(0.0, min(1.0, float(val))))
            except RuntimeError:
                pass

        def _on_done() -> None:
            p = ref()
            if p is None or p._handed_off:
                return
            if hide_on_done and not p._active:
                try:
                    p.window.hide()
                except RuntimeError:
                    pass

        anim.valueChanged.connect(_on_val)
        anim.finished.connect(_on_done)
        self._anim = anim
        anim.start()


class DragTearSession:
    """Tracks QDrag cursor/target state to preview floating tear-out with a real window."""

    DEBOUNCE_INSIDE_S = 0.11

    def __init__(
        self,
        panel_id: str,
        title: str,
        snapshot: QPixmap | None,
        content_size: QSize,
        source_rect: QRect,
        source_win_rect: QRect,
        grab_offset: QPoint,
        *,
        chrome=None,
        no_focus: bool = True,
        drag: object | None = None,
    ):
        self.panel_id = str(panel_id)
        self._snapshot = snapshot
        self._source_rect = QRect(source_rect)
        self._source_win_rect = QRect(source_win_rect)
        self._drag_ref = weakref.ref(drag) if drag is not None else None
        self._none_since: float | None = None
        self._finished = False
        self._preview: _DragTearPreview | None = None
        self._poll_timer: QTimer | None = None
        self._target_cb = None

        if animations_enabled():
            cursor = QCursor.pos()
            self._preview = _DragTearPreview(
                self.panel_id,
                title,
                snapshot,
                content_size,
                chrome,
                grab_offset,
                cursor,
                no_focus=no_focus,
            )
            self._card_size = self._preview.card_target_rect().size()
            self._anchor = QPoint(self._preview._anchor)
            ref = weakref.ref(self)
            if drag is not None:
                timer = QTimer(self._preview.window)
                timer.setInterval(16)

                def _poll() -> None:
                    sess = ref()
                    if sess is None or sess._finished:
                        return
                    d = sess._drag_ref() if sess._drag_ref is not None else None
                    try:
                        tgt = d.target() if d is not None else None
                    except RuntimeError:
                        tgt = None
                    sess.update_state(tgt, QCursor.pos())

                timer.timeout.connect(_poll)
                self._poll_timer = timer
                timer.start()

                if hasattr(drag, "targetChanged"):
                    def _on_target(tgt) -> None:
                        sess = ref()
                        if sess is not None and not sess._finished:
                            sess.update_state(tgt, QCursor.pos())

                    self._target_cb = _on_target
                    drag.targetChanged.connect(_on_target)
        else:
            self._card_size = _floating_size_from_chrome(content_size, chrome)
            self._anchor = QPoint(24, 8)

    @property
    def preview(self) -> _DragTearPreview | None:
        return self._preview

    def update_state(
        self,
        target: object | None,
        cursor_pos: QPoint | None = None,
        *,
        now: float | None = None,
        force_immediate: bool = False,
    ) -> None:
        if self._finished or self._preview is None:
            return
        pos = cursor_pos if cursor_pos is not None else QCursor.pos()
        ts = time.monotonic() if now is None else float(now)

        if target is not None:
            self._none_since = None
            self._preview.set_tear_active(False)
            return

        if self._none_since is None:
            self._none_since = ts

        inside_source = (
            self._source_win_rect.isValid()
            and self._source_win_rect.adjusted(4, 4, -4, -4).contains(pos)
        )
        should_show = (
            force_immediate
            or not inside_source
            or (ts - self._none_since) >= self.DEBOUNCE_INSIDE_S
        )
        self._preview.follow_cursor(pos)
        if should_show:
            self._preview.set_tear_active(True)

    def finish(
        self,
        *,
        accepted: bool,
        cursor_pos: QPoint | None = None,
    ) -> TearHandoff | None:
        if self._finished:
            return None
        self._finished = True
        if self._poll_timer is not None:
            try:
                self._poll_timer.stop()
                self._poll_timer.deleteLater()
            except RuntimeError:
                pass
            self._poll_timer = None
        if self._target_cb is not None and self._drag_ref is not None:
            d = self._drag_ref()
            if d is not None:
                try:
                    d.targetChanged.disconnect(self._target_cb)
                except (RuntimeError, TypeError):
                    pass
            self._target_cb = None

        if accepted:
            if self._preview is not None:
                self._preview.dismiss_immediate()
                self._preview = None
            return None

        pos = cursor_pos if cursor_pos is not None else QCursor.pos()
        if self._preview is not None:
            self._preview.follow_cursor(pos)
            target_rect = self._preview.card_target_rect()
            keep_preview: _DragTearPreview | None = (
                self._preview if self._preview.isVisible() else None
            )
            if keep_preview is None:
                self._preview.dismiss_immediate()
            else:
                keep_preview.arm_safety_fade(420)
            self._preview = None
        else:
            target_rect = _clamp_tear_card_rect(pos, self._anchor, self._card_size)
            keep_preview = None

        return register_tear_handoff(
            self.panel_id,
            target_rect,
            self._snapshot,
            source_rect=self._source_rect,
            preview=keep_preview,
            from_drag=True,
        )


def start_drag_tear_preview(
    panel_id: str,
    title: str,
    source_widget: QWidget | None,
    grab_offset: QPoint,
    *,
    chrome=None,
    overlay_widget: QWidget | None = None,
    crop_top: int = 0,
    no_focus: bool = True,
    drag: object | None = None,
) -> DragTearSession:
    """Start tracking a panel drag with a disposable real FloatingPanelWindow preview."""
    snap = capture_preview_content(source_widget, overlay_widget=overlay_widget)
    pixmap = snap[0] if snap is not None else None
    source_rect = snap[1] if snap is not None else QRect()
    content_size = snap[2] if snap is not None else QSize(240, 140)
    if chrome is None and source_widget is not None:
        top = source_widget.window()
        chrome = getattr(top, "_floating_chrome", None) or getattr(top, "_chrome", None)
    source_win_rect = QRect()
    if source_widget is not None:
        try:
            top = source_widget.window()
            if top is not None and top.isVisible():
                source_win_rect = QRect(top.frameGeometry())
        except RuntimeError:
            pass
    return DragTearSession(
        panel_id=panel_id,
        title=title,
        snapshot=pixmap,
        content_size=content_size,
        source_rect=source_rect,
        source_win_rect=source_win_rect,
        grab_offset=grab_offset,
        chrome=chrome,
        no_focus=no_focus,
        drag=drag,
    )


def finish_tear_reveal(
    window: QWidget | None,
    *,
    handoff: TearHandoff | None = None,
    fallback_snapshot: tuple[QPixmap, QRect] | None = None,
    no_focus: bool = True,
) -> bool:
    """Discard the temporary preview over the real window or play an outward ghost."""
    if window is None or not animations_enabled():
        if handoff is not None and handoff.preview is not None:
            try:
                handoff.preview.dismiss_immediate()
            except RuntimeError:
                pass
        return False

    used = False
    if handoff is not None and handoff.preview is not None:
        try:
            handoff.preview.handoff_to_window(window, duration_ms=70)
            used = True
        except RuntimeError:
            pass

    if not used:
        snap = fallback_snapshot
        if (
            snap is None
            and handoff is not None
            and handoff.snapshot is not None
            and not handoff.snapshot.isNull()
            and handoff.source_rect.isValid()
        ):
            snap = (handoff.snapshot, handoff.source_rect)
        if snap is not None:
            try:
                wg = QRect(window.geometry())
                if wg.isValid():
                    spawn_tear_ghost(snap, wg, no_focus=no_focus, duration_ms=185)
                    used = True
            except RuntimeError:
                pass
        target_body = getattr(window, "body", None) or window
        animate_panel_landing(target_body, duration_ms=170)
    return used
