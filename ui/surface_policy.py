"""Pixel-alpha policy for frameless Windows palettes and overlays."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication


def _native_corners(hwnd, radius):
    try:
        # DWMWA_WINDOW_CORNER_PREFERENCE; unlike a region mask this leaves
        # the opaque backing store and client hit-test geometry intact.
        value = ctypes.c_int((3 if radius <= 4 else 2) if radius else 1)
        return ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 33, ctypes.byref(value), ctypes.sizeof(value)) == 0
    except (AttributeError, OSError):
        return False


class SurfacePolicy:
    """Keep the HWND and focus. Never substitute whole-window opacity for alpha."""
    @staticmethod
    def apply(widget, *, opacity=1.0, holes=False, radius=0, resize_layer=False):
        windows = sys.platform == 'win32' and QApplication.platformName() == 'windows'
        modern = windows and sys.getwindowsversion().build >= 22000
        # Frequent content-driven native resizes on the main palette cause
        # synchronous full WM_PAINT on opaque Qt/Windows backing stores.
        layered = resize_layer or holes or opacity < 1 or (radius > 0 and not modern)
        if modern and (radius or getattr(widget, '_dwm_radius', 0)):
            desired = 0 if layered else radius
            if not _native_corners(int(widget.winId()), desired):
                layered = True
            widget._dwm_radius = desired
        attr = Qt.WidgetAttribute.WA_TranslucentBackground
        if widget.testAttribute(attr) != layered:
            widget.setAttribute(attr, layered)
            widget.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, layered)
            widget.update()
        # On an existing Qt Windows surface changing the QWidget attribute
        # alone leaves the old alpha depth (and WS_EX_LAYERED) in place.
        window = widget.windowHandle() if windows else None
        if window is not None:
            fmt = window.format()
            if (fmt.alphaBufferSize() > 0) != layered:
                fmt.setAlphaBufferSize(8 if layered else -1)
                window.setFormat(fmt)
                widget.update()
        return radius if layered else 0
