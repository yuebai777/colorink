"""One-shot local drawing app selection. Never pass candidate lists to settings."""
import ntpath

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core import drawing_targets, i18n
from ui.settings.group_hotkeys import GroupNameLabel

STARTUP_ERRORS = {
    "unsupported": "自动启动仅适用于 Windows 打包版。",
    "renamed": "请将主程序改回 Colorink.exe 后再启用联动。",
    "long": "Windows 启动路径过长。请将 Colorink 移到路径较短的文件夹。",
    "missing": "助手缺失或损坏。请重新安装完整的 Colorink。",
    "invalid": "位置已变更，请重新选择",
    "deploy": "无法安装助手。请检查 Colorink 所在文件夹是否允许写入。",
    "conflict": "配置文件已被外部修改、损坏或版本更高。为保护文件，已停止写入。",
    "late_save": "配置已生效，但后续修改尚未保存。请检查磁盘空间和写入权限后重试。",
    "save": "无法保存配置。请检查磁盘空间和写入权限。",
    "registry": "无法更新 Windows 启动项，请检查系统启动设置后重试。",
    "stop": "无法停止助手，请重新登录 Windows 后重试。",
    "rollback": "未能完整还原。当前显示已保存的设置，请点击恢复自启动并检查任务管理器。",
}


class _Result(QObject):
    ready = pyqtSignal(list)


class _Scan(QRunnable):
    def __init__(self):
        super().__init__()
        self.result = _Result()

    def run(self):
        try:
            paths = drawing_targets.running_targets()
        except Exception:  # noqa: BLE001 - exceptions escaping QRunnable can abort Qt
            # Window enumeration can be unavailable. Browsing still works.
            paths = []
        self.result.ready.emit(paths)


def _note(text, style="StatusHint"):
    label = QLabel(text)
    label.setObjectName(style)
    label.setWordWrap(True)
    return label


class DrawingPicker(QDialog):
    """Edits only a draft. Unchecking every saved app explicitly disables startup."""

    def __init__(self, parent, paths: list[str], *, login: bool, onefile: bool):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        title = i18n.tr("随绘画软件启动")
        self.setWindowTitle(title)
        self.setObjectName("DrawingPicker")
        self.resize(480, 400)
        self.original = paths
        self.checks = {}
        self._closed = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(9)
        layout.addWidget(_note(title, "SectionHeader"))
        layout.addWidget(_note(i18n.tr(
            "登录 Windows 或退出 Colorink 后，助手会在后台等待。下次打开任一所选软件时，Colorink 会自动启动。已在运行的软件不会触发重启。"
        ), "RowTitle"))
        if login:
            layout.addWidget(_note(i18n.tr("确认后将关闭「开机自启动」。"), "StatusWarning"))
        if onefile:
            layout.addWidget(_note(i18n.tr("单文件版会在 Colorink 旁创建助手文件。")))

        actions = QHBoxLayout()
        actions.addWidget(_note(i18n.tr("从正在运行的软件选择"), "SectionHeader"), 1)
        self.refresh = QPushButton(i18n.tr("刷新"))
        self.refresh.clicked.connect(self._scan)
        actions.addWidget(self.refresh)
        self.browse = QPushButton(i18n.tr("浏览并选择 .exe"))
        self.browse.clicked.connect(self._browse)
        actions.addWidget(self.browse)
        layout.addLayout(actions)

        self.status = _note("")
        layout.addWidget(self.status)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumHeight(96)
        layout.addWidget(self.scroll, 1)
        layout.addWidget(_note(i18n.tr(
            "自定义或改名的软件仅用于启动。前台显隐和颜色同步仍限于原本支持的软件。"
        )))
        self.error = _note("", "StatusWarning")
        self.error.hide()
        layout.addWidget(self.error)
        footer = QHBoxLayout()
        self.count = _note("")
        footer.addWidget(self.count, 1)
        cancel = QPushButton(i18n.tr("取消"))
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.confirm = QPushButton()
        self.confirm.clicked.connect(self.accept)
        self.confirm.setDefault(True)
        footer.addWidget(self.confirm)
        layout.addLayout(footer)
        self._populate(paths, paths)
        self._scan()

    def done(self, result):
        self._closed = True
        super().done(result)

    def selected_paths(self):
        return [path for path, box in self.checks.items() if box.isChecked()]

    def _scan(self):
        self.refresh.setEnabled(False)
        self.status.setText(i18n.tr("正在查找绘画软件…"))
        task = _Scan()
        task.result.ready.connect(self._scanned)
        QThreadPool.globalInstance().start(task)

    @pyqtSlot(list)
    def _scanned(self, paths):
        if self._closed:
            return
        self.refresh.setEnabled(True)
        self.status.setText(i18n.tr("取消勾选即可移除软件。") if paths else i18n.tr(
            "未找到正在运行的绘画软件。请打开软件后刷新，或浏览选择改名版等程序。"))
        selected = self.selected_paths()
        self._populate(self.original + selected + paths, selected)

    def _populate(self, paths, selected):
        content = QWidget()
        rows = QVBoxLayout(content)
        rows.setContentsMargins(8, 4, 8, 4)
        rows.setSpacing(2)
        self.checks.clear()
        keys = {p.lower() for p in selected}
        for path in drawing_targets.normalize_paths(paths):
            name = ntpath.basename(path).replace("&", "&&")
            try:
                drawing_targets.validate_target(path)
            except (OSError, ValueError):
                name += "    " + i18n.tr("位置已变更，请重新选择")
            box = QCheckBox(name)
            box.setChecked(path.lower() in keys)
            box.toggled.connect(self._update_count)
            box.setToolTip(path)
            rows.addWidget(box)
            folder = GroupNameLabel(ntpath.dirname(path))
            folder.setObjectName("StatusHint")
            folder.setIndent(22)
            rows.addWidget(folder)
            rows.addSpacing(6)
            self.checks[path] = box
        rows.addStretch()
        self.scroll.setWidget(content)
        self.scroll.setVisible(bool(self.checks))
        self._update_count()

    def _update_count(self):
        n = len(self.selected_paths())
        self.count.setText(i18n.tr("已选择 {n} 个软件", n=n))
        self.confirm.setEnabled(bool(n or self.original))
        self.confirm.setText(i18n.tr("关闭联动") if not n and self.original else i18n.tr("确认"))

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr("浏览并选择 .exe"), "", i18n.tr("程序文件 (*.exe)"))
        if not path:
            return
        try:
            path = drawing_targets.validate_target(path)
        except (OSError, ValueError):
            self.error.setText(i18n.tr("请选择本机的绘画程序 .exe 文件。不能选择快捷方式、Colorink 或助手。"))
            self.error.show()
            return
        self.error.hide()
        self._populate([*self.checks, path], [*self.selected_paths(), path])
        match = next(box for key, box in self.checks.items() if key.lower() == path.lower())
        self.scroll.ensureWidgetVisible(match)
