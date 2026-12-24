"""Theme-aware gradient slider with optional in-gamut masking."""

import math
from typing import cast

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PyQt6.QtGui import (
    QColor,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTabletEvent,
)
from PyQt6.QtWidgets import QSlider, QStyle, QStyleOptionSlider

from ui.slider_themes import get_slider_theme


def _slider_value_at(slider: QSlider, pos: QPoint, hr: QRect | None = None) -> int:
    """Map a local widget point to a QSlider value along its track."""
    if hr is None:
        opt = QStyleOptionSlider()
        slider.initStyleOption(opt)
        hr = slider.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderHandle, slider,
        )
    if slider.orientation() == Qt.Orientation.Horizontal:
        handle_w = hr.width()
        span = max(1, slider.width() - handle_w)
        pos_x = max(0, min(slider.width() - 1, pos.x()))
        return QStyle.sliderValueFromPosition(
            slider.minimum(), slider.maximum(),
            int(pos_x - handle_w / 2),
            span,
            slider.invertedAppearance(),
        )
    handle_h = hr.height()
    span = max(1, slider.height() - handle_h)
    pos_y = max(0, min(slider.height() - 1, pos.y()))
    return QStyle.sliderValueFromPosition(
        slider.minimum(), slider.maximum(),
        int(pos_y - handle_h / 2),
        span,
        not slider.invertedAppearance(),
    )


def step_slider(slider: QSlider, steps: int) -> None:
    """Run a wheel/readout edit through the same single commit as a drag."""
    target = max(slider.minimum(), min(slider.maximum(),
                                       slider.value() + steps * slider.singleStep()))
    if target == slider.value():
        return
    if slider.isSliderDown():
        slider.setValue(target)
        return
    slider.setSliderDown(True)
    try:
        slider.setValue(target)
    finally:
        slider.setSliderDown(False)


def handle_slider_tablet_event(
    slider: QSlider, event: QTabletEvent, *, hide_cursor: bool = False,
) -> bool:
    """Drive a QSlider from direct tablet press/move/release events."""
    kind = event.type()
    if kind == QEvent.Type.TabletPress:
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        if hide_cursor:
            slider.setCursor(Qt.CursorShape.BlankCursor)
        reset_fine = getattr(slider, "_reset_fine_drag", None)
        if callable(reset_fine):
            reset_fine()
        # setSliderDown transitions emit sliderPressed / sliderReleased once.
        slider.setSliderDown(True)
        slider.setValue(_slider_value_at(slider, event.position().toPoint()))
        event.accept()
        return True
    if kind == QEvent.Type.TabletMove:
        if not slider.isSliderDown():
            return False
        apply_fine = getattr(slider, "_apply_fine_drag_pos", None)
        if callable(apply_fine) and apply_fine(event.position(), event.modifiers()):
            event.accept()
            return True
        slider.setValue(_slider_value_at(slider, event.position().toPoint()))
        event.accept()
        return True
    if kind == QEvent.Type.TabletRelease:
        if not slider.isSliderDown():
            return False
        if hide_cursor:
            slider.unsetCursor()
        reset_fine = getattr(slider, "_reset_fine_drag", None)
        if callable(reset_fine):
            reset_fine()
        slider.setSliderDown(False)
        event.accept()
        return True
    return False


def handle_slider_jump_press(slider: QSlider, event: QMouseEvent) -> bool:
    """Handle mouse press on a QSlider so that left-clicking anywhere on the track
    immediately jumps to that position and engages dragging, even on platforms
    like Windows 10 (windowsvista / Fusion style) where QSlider defaults to
    page-stepping on left-click.

    Returns True if jump was handled (caller should return without calling super()),
    or False if default handling should proceed.
    """
    if event.button() == Qt.MouseButton.LeftButton:
        opt = QStyleOptionSlider()
        slider.initStyleOption(opt)
        hr = slider.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderHandle, slider
        )
        pos = event.position().toPoint()
        if not hr.contains(pos):
            val = _slider_value_at(slider, pos, hr)
            # Mark the slider down before setValue so downstream sync handlers
            # recognise an active drag and wait for sliderReleased instead of
            # pushing an immediate mid-drag sync echo.
            slider.setSliderDown(True)
            slider.setValue(val)
            slider.initStyleOption(opt)
            new_hr = slider.style().subControlRect(
                QStyle.ComplexControl.CC_Slider, opt,
                QStyle.SubControl.SC_SliderHandle, slider
            )
            clamped_pt = QPointF(new_hr.center().x(), new_hr.center().y())
            global_pos = event.globalPosition() if hasattr(event, "globalPosition") else clamped_pt
            synth_event = QMouseEvent(
                event.type(),
                clamped_pt,
                global_pos,
                event.button(),
                event.buttons(),
                event.modifiers()
            )
            QSlider.mousePressEvent(slider, synth_event)
            return True
    return False


class GradientSlider(QSlider):
    _FINE_DRAG_SCALE = 0.2

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.gradient_colors = []
        self.groove_h = 16
        self.groove_radius = 3.0
        self.scale = 1.0
        self._theme = get_slider_theme("default")
        # Border theme fields (already resolved to concrete colours by
        # ThemeMixin.apply_theme); None = no groove outline.
        self._groove_border_w = 0
        self._groove_hairline = False
        self._groove_border_color = "#000000"
        self._groove_inner_border_w = 0
        self._groove_inner_border_color = "#ffffff"
        self.update_scale(1.0)
        self._gamut_min = None
        self._gamut_max = None
        self._fine_active = False
        self._fine_anchor_pos: float | None = None
        self._fine_anchor_val: float | None = None

    def _reset_fine_drag(self) -> None:
        self._fine_active = False
        self._fine_anchor_pos = None
        self._fine_anchor_val = None

    def _apply_fine_drag_pos(self, pos: QPoint | QPointF, modifiers) -> bool:
        """Apply damped 0.2x drag sensitivity while Shift is held mid-drag."""
        if not self.isSliderDown():
            self._reset_fine_drag()
            return False
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        if not shift:
            if self._fine_active:
                self._reset_fine_drag()
            return False
        axis_coord = float(pos.x() if self.orientation() == Qt.Orientation.Horizontal else pos.y())
        if not self._fine_active or self._fine_anchor_pos is None or self._fine_anchor_val is None:
            self._fine_active = True
            self._fine_anchor_pos = axis_coord
            self._fine_anchor_val = float(self.value())
            return True
        if self.orientation() == Qt.Orientation.Horizontal:
            axis_x0, axis_x1 = self.track_span()
            span = max(1.0, axis_x1 - axis_x0)
            delta_px = (axis_coord - self._fine_anchor_pos) * self._FINE_DRAG_SCALE
            if self.invertedAppearance():
                delta_px = -delta_px
        else:
            span = max(1.0, float(self.height()))
            delta_px = (self._fine_anchor_pos - axis_coord) * self._FINE_DRAG_SCALE
            if self.invertedAppearance():
                delta_px = -delta_px
        value_range = self.maximum() - self.minimum()
        target = int(round(self._fine_anchor_val + (delta_px / span) * value_range))
        target = max(self.minimum(), min(self.maximum(), target))
        if target != self.value():
            self.setValue(target)
        return True

    def _preferred_height(self) -> int:
        """Height needed for groove and cursor indicator across all QStyles."""
        return max(int(self.minimumHeight()), int(self.groove_h), 1)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        if self.orientation() == Qt.Orientation.Horizontal:
            return QSize(hint.width(), max(hint.height(), self._preferred_height()))
        return hint

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        if self.orientation() == Qt.Orientation.Horizontal:
            return QSize(hint.width(), max(hint.height(), self._preferred_height()))
        return hint

    def set_in_gamut_range(self, mn, mx):
        """Set the valid in-gamut L range.
        Values outside [mn, mx] will be grayed on the track.
        Pass None for both to clear the marking."""
        self._gamut_min = mn
        self._gamut_max = mx
        self.update()

    def clear_in_gamut_range(self):
        self._gamut_min = None
        self._gamut_max = None
        self.update()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.ignore()
            return
        # Sliders can move between windows; resolve the current host on each tick.
        win = self.window()
        options = getattr(win, "_workspace_options", None) or {}
        step = options.get("sliderScrollStep")
        if step is None:
            cfg = getattr(win, "cfg", None)
            if cfg is None and win is not None:
                cfg = getattr(win.parentWidget(), "cfg", None)
            step = (cfg or {}).get("sliderScrollStep", 1)
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            step = 1

        delta = event.angleDelta().y()
        if delta == 0:
            return

        step_slider(self, step if delta > 0 else -step)
        event.accept()

    def mousePressEvent(self, event):
        self._reset_fine_drag()
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.BlankCursor)
        if handle_slider_jump_press(self, event):
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._apply_fine_drag_pos(event.position(), event.modifiers()):
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._reset_fine_drag()
        self.unsetCursor()
        super().mouseReleaseEvent(event)

    def tabletEvent(self, event):
        if handle_slider_tablet_event(self, event, hide_cursor=True):
            return
        super().tabletEvent(event)

    def _triangle_extent(self, scale=None):
        """Vertical space the triangle indicator needs below the groove."""
        t = self._theme
        s = self.scale if scale is None else scale
        offset = int(float(cast(float, t.get("handle_tri_offset_y", 2))) * s)
        height = int(float(cast(float, t.get("handle_tri_size_h", 6))) * s)
        raw_bw = float(cast(float, t.get("handle_tri_border_width", 1)))
        stroke = max(1, int(raw_bw * s)) if raw_bw > 0 else 0
        return offset + height + stroke

    def _triangle_half_width(self, scale=None):
        """Horizontal half-extent of the triangle indicator.

        Covers the widest part actually painted: the triangle's own half
        width, SAI's base bar overhanging it on both sides, and half of the
        outline pen (a stroke straddles the path).
        """
        t = self._theme
        s = self.scale if scale is None else scale
        half = float(cast(float, t.get("handle_tri_size_w", 5))) * s
        half += float(cast(float, t.get("handle_tri_base_overhang", 0))) * s
        raw_bw = float(cast(float, t.get("handle_tri_border_width", 1)))
        if raw_bw > 0:
            half += max(1, int(raw_bw * s)) / 2.0
        return half

    def _rect_handle_width(self, scale=None):
        """Width of the ring drawn for a `handle_shape == "rect"` theme."""
        s = self.scale if scale is None else scale
        factor = float(cast(float, self._theme.get("handle_w_factor", 1.6)))
        return max(2, int(5 * s * factor))

    def _cursor_half_width(self, scale=None):
        """Half of the total ink extent of this theme's cursor ("thumb").

        The cursor is anchored by its geometric centre — that centre is what
        points at the value it represents (see `value_anchor_x`) — so this is
        also the smallest distance the end anchors may keep from the widget
        edge. Any less and half the cursor's stroke lands outside the widget,
        where the parent's clip rect slices it off, which is exactly what
        happened at min / max.
        """
        if str(self._theme.get("handle_shape", "rect")) == "triangle-below":
            return self._triangle_half_width(scale)
        # Rect handle: the double ring is stroked *inside* its own rect
        # (paintEvent insets the path by half a pen), so the handle is as
        # wide as its ink.
        return self._rect_handle_width(scale) / 2.0

    def _cursor_pad(self):
        """Distance each end anchor keeps from the widget edge.

        Every horizontal coordinate in this widget derives from it: the value
        axis — the gradient's stops, the out-of-gamut mask and the cursor's
        own centre — spans exactly `[pad, width - pad]`, so `minimum()` sits
        under the cursor's centre at the far left and `maximum()` at the far
        right, while the cursor itself (ink extent `2 * _cursor_half_width()`)
        still fits inside the widget at both ends.

        Size-independent by design: it feeds the stylesheet, so `update_scale`
        can call it before the widget has a width.
        """
        half = self._cursor_half_width()
        if str(self._theme.get("handle_shape", "rect")) != "triangle-below":
            return half
        # The triangle painter snaps to a half-pixel so the 1px pen lands on
        # one pixel column. A half-integer pad makes that snap a no-op at both
        # extremes, so they come out exactly mirrored instead of one end being
        # nudged outwards into the clip rect. Round up to the next half-pixel
        # so the ink can never overrun the pad it was given.
        pad = math.floor(half) + 0.5
        return pad if pad >= half else pad + 1.0

    def track_span(self, width=None):
        """`(x0, x1)` — the x range this slider's value axis is drawn over.

        The groove itself is painted across exactly this span, and the
        gradient's stops, the out-of-gamut mask and the cursor's centre all
        live on it, so the bar's two ends are `minimum()` / `maximum()` and
        the colour under the cursor's centre is the colour that value encodes.
        """
        w = float(self.width() if width is None else width)
        pad = min(self._cursor_pad(), max(0.0, w / 2.0))
        return pad, max(pad, w - pad)

    def value_anchor_x(self, frac=None, width=None):
        """x the cursor's geometric centre takes for `frac` through the range.

        Defaults to the slider's current value. The widget's edges are *not*
        the ends of the range: `track_span` insets them by half a cursor.
        """
        x0, x1 = self.track_span(width)
        if frac is None:
            vrange = self.maximum() - self.minimum()
            frac = (self.value() - self.minimum()) / vrange if vrange > 0 else 0.0
        frac = min(1.0, max(0.0, float(frac)))
        return x0 + frac * (x1 - x0)

    def update_scale(self, scale, theme=None, border=None):
        """Re-apply geometry for `scale`, optionally switching themes.

        `theme`  — a slider theme dict (see `ui/slider_themes.py`).
        `border` — a *resolved* border theme dict (see `ui/border_themes.py`);
                   only its groove-outline fields are used here.
        """
        # Nothing here depends on the widget's size, only on scale/theme, so a
        # window drag re-ran the whole thing (stylesheet + re-polish) for every
        # slider on every resize event. Skip when the inputs are unchanged.
        theme_sig = (
            None
            if theme is None
            else tuple(sorted((str(k), repr(v)) for k, v in theme.items()))
        )
        border_sig = (
            None
            if border is None
            else (
                int(border.get("groove_border_width", 0) or 0),
                bool(border.get("groove_hairline", False)),
                str(border.get("groove_border_color", "#000000")),
                int(border.get("groove_inner_border_width", 0) or 0),
                str(border.get("groove_inner_border_color", "#ffffff")),
            )
        )
        signature = (float(scale), theme_sig, border_sig)
        if signature == getattr(self, "_scale_signature", None):
            return
        self._scale_signature = signature

        if theme is not None:
            self._theme = theme
        if border is not None:
            raw_w = int(border.get("groove_border_width", 0) or 0)
            self._groove_hairline = bool(border.get("groove_hairline", False))
            self._groove_border_w = raw_w if self._groove_hairline else int(raw_w * scale)
            self._groove_border_color = str(border.get("groove_border_color", "#000000"))
            raw_in_w = int(border.get("groove_inner_border_width", 0) or 0)
            self._groove_inner_border_w = max(0, int(raw_in_w * scale)) if raw_in_w > 0 else 0
            self._groove_inner_border_color = str(border.get("groove_inner_border_color", "#ffffff"))
        t = self._theme
        handle_shape = str(t.get("handle_shape", "rect"))
        self.scale = scale
        self.groove_h = max(2, int(16 * scale * float(cast(float, t["groove_h_factor"]))))
        self.groove_radius = 3.0 * scale * float(cast(float, t["groove_radius_factor"]))
        # The native handle owns the hit area AND the travel span Qt maps
        # values onto, so its width is not a free parameter: its centre sweeps
        # [w/2, width - w/2], which has to be the very span `track_span()`
        # paints the value axis over. Deriving it from the cursor's own ink
        # extent (instead of the theme's raw handle width) is what keeps the
        # cursor's centre on the value it points at, and its ink inside the
        # widget at min / max.
        handle_w = max(2, int(math.ceil(2.0 * self._cursor_pad())))
        handle_h = max(4, int(24 * scale * float(cast(float, t["handle_h_factor"]))))
        margin_y = -max(1, int(4 * scale * float(cast(float, t["handle_margin_y_factor"]))))
        border_radius = max(0, int(1 * scale * float(cast(float, t["handle_radius_factor"]))))

        if handle_shape == "triangle-below":
            # Native handle is invisible; it only reserves the travel span the
            # triangle is then centred on.
            self.setStyleSheet(f"""
                QSlider::groove:horizontal {{
                    height: {self.groove_h}px;
                    background: transparent;
                }}
                QSlider::handle:horizontal {{
                    background: transparent;
                    border: none;
                    width: {handle_w}px;
                    height: {handle_h}px;
                    margin: 0px;
                }}
            """)
            # Reserve the groove plus everything the triangle needs below it.
            # paintEvent centres that same assembly, so the indicator can never
            # be clipped by the bottom edge.
            pad = round(cast(int, t.get("indicator_padding", 2)) * scale)
            self.setMinimumHeight(self.groove_h + self._triangle_extent(scale) + pad)
        else:
            # Native handle is invisible (transparent fill, no border).
            # The double-ring border is drawn underneath in paintEvent and
            # shows through. Hover adds a blue ring on top.
            self.setStyleSheet(f"""
                QSlider::groove:horizontal {{
                    height: {self.groove_h}px;
                    background: transparent;
                }}
                QSlider::handle:horizontal {{
                    background: transparent;
                    border: none;
                    width: {handle_w}px;
                    height: {handle_h}px;
                    margin-top: {margin_y}px;
                    margin-bottom: {margin_y}px;
                    border-radius: {border_radius}px;
                }}
                QSlider::handle:horizontal:hover {{
                    background: transparent;
                    border: none;
                }}
            """)
            # Reserve space for the handle's overhangs above and below the groove
            self.setMinimumHeight(self.groove_h + 2 * abs(margin_y))

        # Qt caches the parsed stylesheet rule per widget: setStyleSheet
        # refreshes the painting but NOT the geometry subControlRect() reports,
        # so switching slider styles left the handle's hit area — and the
        # travel span mouse positions are mapped onto — stuck at the previous
        # theme's width (every triangle theme inherited the default's 8px).
        widget_style = self.style()
        if widget_style is not None:
            widget_style.unpolish(self)
            widget_style.polish(self)
        self.updateGeometry()

    def set_gradient(self, colors):
        if hasattr(self, "_cached_colors") and self._cached_colors == colors:
            return
        self._cached_colors = colors
        self.gradient_colors = colors
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(self.rect())  # prevent partial-update clipping of handle overhang

        rect = self.rect()
        t = self._theme
        handle_shape = str(t.get("handle_shape", "rect"))

        # With a triangle indicator the groove is NOT centred on its own: the
        # whole assembly (groove + gap + triangle) is, otherwise any spare
        # height is split evenly above and below and the triangle is clipped
        # off the bottom edge.
        if handle_shape == "triangle-below":
            assembly_h = self.groove_h + self._triangle_extent()
            # Put an odd spare pixel above the CSP band to match the
            # vertically centred letter and value on either side.
            extra = rect.height() - assembly_h
            groove_y = max(0, (extra + int(t.get("handle_tri_style") == "caret")) // 2)
        else:
            groove_y = (rect.height() - self.groove_h) // 2
        # The *value axis* is not the widget: both ends are inset by half a
        # cursor. The groove is painted across exactly that span and the
        # cursor's centre travels it, so the bar's two ends ARE `minimum()`
        # and `maximum()` — the cursor's centre lands on the bar's end at
        # either extreme — while the cursor itself, which overhangs the bar
        # by half its width there, still stays inside the widget instead of
        # hanging outside where the parent's clip rect slices it.
        axis_x0, axis_x1 = self.track_span()
        axis_w = max(0.0, axis_x1 - axis_x0)
        groove_rect = QRectF(axis_x0, groove_y, axis_w, self.groove_h)
        if self._groove_hairline and self.groove_radius < 0.5:
            # Snap the fill and its outline together. A half-pixel of fill
            # protruding above the outline otherwise looks like a second line.
            dpr = self.devicePixelRatioF()
            groove_rect.setTop(math.floor(groove_y * dpr) / dpr)
            groove_rect.setBottom(math.ceil((groove_y + self.groove_h) * dpr) / dpr)
            groove_rect.setLeft(round(axis_x0 * dpr) / dpr)
            groove_rect.setRight(round(axis_x1 * dpr) / dpr)

        def axis_x(frac):
            """Widget x of `frac` through the value range."""
            return axis_x0 + min(1.0, max(0.0, float(frac))) * axis_w

        grad = QLinearGradient(axis_x0, 0, axis_x1, 0)
        for stop, color in self.gradient_colors:
            grad.setColorAt(stop, color)

        # Fill groove
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        if axis_w > 0:
            painter.drawRoundedRect(groove_rect, self.groove_radius, self.groove_radius)

        # Out-of-gamut overlay (clipped to the rounded groove and drawn before
        # the groove border so it never bleeds past rounded corners or covers
        # the border stroke).
        if self._gamut_min is not None and self._gamut_max is not None:
            vmin = self.minimum()
            vrange = self.maximum() - vmin
            if vrange > 0 and axis_w > 0:
                left_frac = (self._gamut_min - vmin) / vrange
                right_frac = (self._gamut_max - vmin) / vrange
                if left_frac > 0.005 or right_frac < 0.995:
                    painter.save()
                    clip_path = QPainterPath()
                    clip_path.addRoundedRect(groove_rect, self.groove_radius, self.groove_radius)
                    painter.setClipPath(clip_path)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(160, 160, 160, 140))
                    if left_frac > 0.005:
                        painter.drawRect(QRectF(axis_x0, groove_y,
                                                axis_w * left_frac, self.groove_h))
                    if right_frac < 0.995:
                        right_x = axis_x(right_frac)
                        painter.drawRect(QRectF(right_x, groove_y,
                                                axis_x1 - right_x, self.groove_h))
                    painter.restore()

        # Groove outline (border theme). Inset by half the pen width so the
        # stroke stays inside the widget instead of being clipped; optional
        # inner bevel (SAI's classic crisp light/recessed inner rim) sits
        # immediately inside the outer outline.
        if self._groove_border_w > 0 and axis_w > 0:
            bw_g = self._groove_border_w
            edge_color = QColor(self._groove_border_color)
            if self._groove_hairline:
                # Keep the translucent CSP edge one device pixel wide.
                bw_g /= self.devicePixelRatioF()
                edge_color.setAlphaF(0.75)
            painter.save()
            if self.groove_radius < 0.5:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            if self.groove_radius < 0.5 and not self._groove_hairline:
                outer_rect = QRectF(
                    math.floor(axis_x0) + bw_g / 2.0,
                    groove_y + bw_g / 2.0,
                    max(1.0, math.ceil(axis_x1) - math.floor(axis_x0) - bw_g),
                    max(1.0, self.groove_h - bw_g),
                )
            else:
                outer_rect = groove_rect.adjusted(bw_g / 2, bw_g / 2, -bw_g / 2, -bw_g / 2)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(edge_color, bw_g))
            if self.groove_radius < 0.5:
                painter.drawRect(outer_rect)
            else:
                painter.drawRoundedRect(outer_rect, self.groove_radius, self.groove_radius)

            if self._groove_inner_border_w > 0:
                bw_in = self._groove_inner_border_w
                inset = bw_g + bw_in / 2.0
                if self.groove_radius < 0.5:
                    inner_rect = QRectF(
                        math.floor(axis_x0) + inset,
                        groove_y + inset,
                        max(1.0, math.ceil(axis_x1) - math.floor(axis_x0) - 2.0 * inset),
                        max(1.0, self.groove_h - 2.0 * inset),
                    )
                    painter.setPen(QPen(QColor(self._groove_inner_border_color), bw_in))
                    painter.drawRect(inner_rect)
                else:
                    inner_rect = groove_rect.adjusted(inset, inset, -inset, -inset)
                    inner_r = max(0.0, self.groove_radius - bw_g)
                    painter.setPen(QPen(QColor(self._groove_inner_border_color), bw_in))
                    painter.drawRoundedRect(inner_rect, inner_r, inner_r)
            painter.restore()

        if handle_shape == "triangle-below":
            half_w = self._triangle_half_width()
            # The cursor's *geometric centre* is the anchor: it is placed on
            # the value's own position on the track above, not offset by half
            # its width. `track_span` has already reserved `half_w` of room at
            # each end, so the whole triangle stays inside the widget.
            centre = self.value_anchor_x()
            # Snap to a half-pixel so a 1px pen lands on one pixel column
            # instead of smearing across two (the indicator is small enough
            # that the blur reads as grey mush otherwise).
            handle_x = math.floor(centre) + 0.5
            if rect.width() < 2 * half_w:
                # Widget narrower than the marker itself: nothing can keep it
                # whole, so at least keep it centred instead of hard left.
                handle_x = rect.width() / 2.0
            elif handle_x - half_w < 0.0:
                handle_x = half_w
            elif handle_x + half_w > rect.width():
                handle_x = rect.width() - half_w

            tri_style = str(t.get("handle_tri_style", "filled"))
            tri_fill = str(t.get("handle_tri_color", t["handle_bg"]))
            tri_border_color = QColor(str(t.get("handle_tri_border", t["handle_border"])))
            tri_size_w = float(cast(float, t.get("handle_tri_size_w", 5))) * self.scale
            tri_size_h = float(cast(float, t.get("handle_tri_size_h", 6))) * self.scale
            tri_offset_y = int(float(cast(float, t.get("handle_tri_offset_y", 2))) * self.scale)
            tri_base_y = groove_y + self.groove_h + tri_offset_y

            raw_bw = float(cast(float, t.get("handle_tri_border_width", 1)))
            tri_bw = max(1, int(raw_bw * self.scale)) if raw_bw > 0 else 0
            tri_pen = QPen(tri_border_color, tri_bw) if tri_bw > 0 else QPen(Qt.PenStyle.NoPen)

            apex = QPointF(handle_x, tri_base_y)
            # The indicator's *horizontal* edges — the base bar and the inner
            # line sitting on it — are landed on whole device pixels. On a
            # fractional uiScale (105%, 110%, …) or a scaled display the raw
            # float falls between two rows, and antialiasing then paints a
            # half-lit grey row under the indicator that reads as a drop
            # shadow. The slanted sides are diagonal either way.
            dpr = max(1.0, float(self.devicePixelRatioF()))
            tri_bottom = round((tri_base_y + tri_size_h) * dpr) / dpr
            left = QPointF(handle_x - tri_size_w, tri_bottom)
            right = QPointF(handle_x + tri_size_w, tri_bottom)

            if tri_style == "caret":
                # Thin "^" indicator (CSP): stroke only, never filled.
                # Drawn as two lines *from the apex outward* rather than one
                # polyline: a polyline's join makes the second segment
                # rasterise differently, so the two arms come out visibly
                # asymmetric (one crisp column, one 2px smear).
                caret_pen = QPen(tri_border_color, max(1, tri_bw))
                caret_pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(caret_pen)
                painter.drawLine(apex, left)
                painter.drawLine(apex, right)
            else:
                # "filled" / "outline" only differ in whether the fill colour
                # is opaque; "transparent" lets the panel show through.
                base_raw = float(cast(float, t.get("handle_tri_base_width", 0)))
                base_h = max(1, int(base_raw * self.scale)) if base_raw > 0 else 0

                if tri_fill.strip().lower() in ("transparent", "none", ""):
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                else:
                    painter.setBrush(QColor(tri_fill))

                if base_h > 0:
                    # Heavy base edge (SAI): the bottom edge IS the bar, so the
                    # polygon is filled without a pen and only the two slanted
                    # sides are stroked — otherwise the bottom pen's outer half
                    # bleeds past the bar as a grey fringe.
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawPolygon(QPolygonF([apex, left, right]))

                    overhang = float(cast(float, t.get("handle_tri_base_overhang", 0))) * self.scale
                    # Both bar edges snapped in device space, so the bar keeps
                    # a whole number of device rows and none of them bleeds
                    # out as a half-lit grey one.
                    bar_rows = max(1, round(base_h * dpr))
                    bar_top = tri_bottom - bar_rows / dpr

                    # Stop the slanted sides on top of the bar; running them to
                    # the full bottom would stroke half a pen width below it.
                    side_y = bar_top
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    side_pen = QPen(tri_pen)
                    side_pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                    painter.setPen(side_pen)
                    # Two lines from the apex (see the caret note above).
                    painter.drawLine(apex, QPointF(left.x(), side_y))
                    painter.drawLine(apex, QPointF(right.x(), side_y))
                    bx0 = round(handle_x - tri_size_w - overhang)
                    bx1 = round(handle_x + tri_size_w + overhang)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(str(t.get("handle_tri_base_color", "#000000"))))
                    painter.drawRect(QRectF(bx0, bar_top, bx1 - bx0, bar_rows / dpr))

                    inner_line = str(t.get("handle_tri_inner_line_color", "none"))
                    if inner_line.strip().lower() not in ("none", "transparent", ""):
                        line_h = max(1, round(max(1, int(self.scale)) * dpr)) / dpr
                        inset = base_h
                        inner_w = (bx1 - bx0) - 2 * inset
                        if inner_w > 0:
                            painter.setBrush(QColor(inner_line))
                            painter.drawRect(QRectF(
                                bx0 + inset, bar_top, inner_w, line_h
                            ))
                elif bool(t.get("handle_tri_pentagon", False)) and tri_style == "filled":
                    # PS pointer: steep roof, short sides and soft bottom corners.
                    shoulder_y = round((tri_base_y + tri_size_h * 0.6) * dpr) / dpr
                    x0, x1 = left.x(), right.x()
                    radius = tri_size_w * 0.32
                    path = QPainterPath(apex)
                    path.lineTo(x0, shoulder_y)
                    path.lineTo(x0, tri_bottom - radius)
                    path.quadTo(x0, tri_bottom, x0 + radius, tri_bottom)
                    path.lineTo(x1 - radius, tri_bottom)
                    path.quadTo(x1, tri_bottom, x1, tri_bottom - radius)
                    path.lineTo(x1, shoulder_y)
                    path.closeSubpath()
                    pen = QPen(tri_pen)
                    if tri_bw > 0:
                        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                    painter.setPen(pen)
                    painter.drawPath(path)
                else:
                    painter.setPen(tri_pen)
                    painter.drawPolygon(QPolygonF([apex, left, right]))
            painter.end()
            # Do NOT call super().paintEvent — we own this paint
        else:
            # Draw the double-ring border UNDER the invisible native handle.
            # QStyle's rect ensures alignment; hover state is custom-drawn
            # so it always matches pixel-for-pixel.
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            _style = self.style()
            if _style is None:
                hr_q = QRect()
            else:
                hr_q = _style.subControlRect(
                    QStyle.ComplexControl.CC_Slider, opt,
                    QStyle.SubControl.SC_SliderHandle, self
                )
            is_active = bool(opt.activeSubControls & QStyle.SubControl.SC_SliderHandle)
            hx, hy, hw, hh = float(hr_q.x()), float(hr_q.y()), float(hr_q.width()), float(hr_q.height())
            hr = max(0, int(1 * self.scale * float(cast(float, t["handle_radius_factor"]))))

            bw = max(1, int(1 * self.scale))
            # Both rings are stroked *inside* the handle rect (the pen straddles
            # its path, so the path is inset by half a pen). Straddling the rect
            # instead — as this used to — put half of each outer stroke outside
            # the widget at min and at max, where the clip rect shaved it off:
            # the cursor's edge facing the widget border came out at half
            # weight while the opposite edge stayed solid.
            hf = QRectF(hx + bw / 2, hy + bw / 2, hw - bw, hh - bw)
            painter.setBrush(Qt.BrushStyle.NoBrush)

            # Inner ring: white (normal) or theme hover colour (active)
            inner_color = QColor(t["handle_hover_border"]) if is_active else QColor(255, 255, 255, 200)
            wi = QRectF(hf.x() + bw, hf.y() + bw, hf.width() - 2 * bw, hf.height() - 2 * bw)
            wr = max(0, hr - bw)
            painter.setPen(QPen(inner_color, bw))
            painter.drawRoundedRect(wi, wr, wr)

            # Black outer ring (on top)
            painter.setPen(QPen(QColor(0, 0, 0, 200), bw))
            painter.drawRoundedRect(hf, hr, hr)

            painter.end()
            super().paintEvent(event)
