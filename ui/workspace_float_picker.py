"""Local controls for floating sliders and standalone LAB pages."""

from PyQt6 import sip
from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QWidget,
)

from ui.settings.settings_helpers import NonScrollSpinBox
from ui.workspace_float_pages import _page_layout, _style, _tr


def floating_picker(session, pid):
    """Undo and layout changes can replace a page while its preview stays open."""
    window = session._workspace_window
    if not pid or window is None or (isinstance(window, QWidget) and sip.isdeleted(window)):
        return None
    try:
        page = window.panel(pid)
    except (KeyError, RuntimeError):
        return None
    if isinstance(page, QWidget) and sip.isdeleted(page):
        return None
    return page


def capture_picker(page) -> dict:
    """Wheel elements live in the session's configuration snapshot, not on the page."""
    if getattr(page, 'is_floating_lab_page', False):
        return {'show_swatches': page.show_swatches}
    return {}


def restore_picker(page, state):
    """Replay only the UI. The workspace owns the configuration snapshot."""
    if state and getattr(page, 'is_floating_lab_page', False) and 'show_swatches' in state:
        page.set_show_swatches(state['show_swatches'], remember=False)


class FloatPickerProperties(QWidget):
    """Standalone LAB/OKLab modules have just one local option."""

    def __init__(self, main):
        super().__init__()
        self._main = main
        self._pid = None
        box = _page_layout(self)
        self._hint = QLabel()
        self._hint.setObjectName('hint')
        self._hint.setWordWrap(True)
        box.addWidget(self._hint)
        self._swatches = QCheckBox()
        self._swatches.setObjectName('show_swatches')
        self._swatches.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._swatches.clicked.connect(self._edit)
        box.addWidget(self._swatches)
        box.addStretch()
        self.refresh()

    def set_panel(self, pid):
        self._pid = pid
        self.refresh()

    def _page(self):
        return floating_picker(self._main, self._pid)

    def _edit(self, checked):
        page = self._page()
        if getattr(page, 'is_floating_lab_page', False) and page.show_swatches != checked:
            page.set_show_swatches(checked, remember=True)
            self._main._workspace_changed()
        self.refresh()

    def refresh(self):
        _style(self, self._main)
        state = capture_picker(self._page())
        self.setEnabled(bool(state))
        self._hint.setText(_tr('仅调整当前浮窗中的这个模块。', 'Changes affect only this module in this window.')
                           if state else _tr('当前模块不可用。', 'No picker selected.'))
        self._swatches.setText(_tr('显示前景/背景色', 'Show foreground/background colors'))
        self._swatches.setToolTip(self._swatches.text())
        self._swatches.setVisible(bool(state))
        self._swatches.setChecked(state.get('show_swatches', False))


class FloatSliderProperties(QWidget):
    def __init__(self, main):
        super().__init__()
        self._main = main
        self._pid = None
        self.slider_preview = None
        box = self._box = _page_layout(self)
        self._hint = QLabel()
        self._hint.setObjectName('hint')
        self._hint.setWordWrap(True)
        box.addWidget(self._hint)
        row = QHBoxLayout()
        box.addLayout(row)
        self._label = QLabel()
        row.addWidget(self._label, 1)
        self._step = NonScrollSpinBox()
        self._step.setRange(1, 10)
        self._step.setFixedSize(72, 20)
        self._step.valueChanged.connect(self._set_step)
        row.addWidget(self._step)
        self._oklch_clip = QCheckBox()
        self._oklch_clip.setObjectName('oklchChromaClipGamut')
        self._oklch_clip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._oklch_clip.clicked.connect(self._set_oklch_clip)
        box.addWidget(self._oklch_clip)
        box.addStretch()
        self.refresh()

    def set_panel(self, pid):
        self._pid = pid
        refreshed_preview = False
        if pid:
            if self.slider_preview is None:
                from ui.workspace_sliders import SliderChannelsEditor
                self.slider_preview = SliderChannelsEditor(self._main, pid, self)
                self._box.insertWidget(0, self.slider_preview)
            else:
                self.slider_preview.set_panel(pid)
            refreshed_preview = True
        self.refresh(refresh_preview=not refreshed_preview)

    def _set_step(self, value):
        if self._main._workspace_window is not None:
            self._main.workspace_float_layout('sliderScrollStep', int(value))

    def _set_oklch_clip(self, checked):
        setter = getattr(self._main, 'workspace_set_option', None)
        if callable(setter):
            setter('oklchChromaClipGamut', bool(checked))

    def refresh(self, *, refresh_preview: bool = True):
        _style(self, self._main)
        window = self._main._workspace_window
        options = getattr(window, '_workspace_options', None) or {}
        self.setEnabled(window is not None)
        if refresh_preview and self.slider_preview is not None and self._pid:
            self.slider_preview.refresh(getattr(self._main, 'cfg', {}))
        self._hint.setText(_tr('滑块滚轮步长仅作用于当前浮窗。', 'Scroll step affects only sliders in this window.')
                           if (window is not None and self.slider_preview is not None) else
                           (_tr('仅调整当前浮窗中的滑块。', 'Changes affect only sliders in this window.')
                            if window is not None else _tr('当前浮窗不可用。', 'No floating window selected.')))
        self._label.setText(_tr('滑块滚轮步长', 'Slider scroll step'))
        self._step.setAccessibleName(self._label.text())
        with QSignalBlocker(self._step):
            self._step.setValue(options.get('sliderScrollStep', self._main.cfg.get('sliderScrollStep', 1)))
        is_oklch = isinstance(self._pid, str) and self._pid.lower() == 'sliders.oklch'
        self._oklch_clip.setVisible(is_oklch)
        self._oklch_clip.setText(_tr('裁剪色度条超色域区', 'Clip out-of-gamut chroma'))
        self._oklch_clip.setToolTip(_tr(
            '开启时铺满当前可用色域；关闭时显示完整绝对范围与不可选灰区',
            'Fill the reachable sRGB chroma range when on; show the full absolute range with a gray out-of-gamut region when off',
        ))
        with QSignalBlocker(self._oklch_clip):
            self._oklch_clip.setChecked(bool(getattr(self._main, 'cfg', {}).get('oklchChromaClipGamut', True)))
