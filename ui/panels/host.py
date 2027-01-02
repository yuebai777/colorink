"""PanelHost — renders a dock tree into real widgets.

Part of the panelisation plan. The host owns the *arrangement*; the panels
themselves are supplied by a provider callback, so the host never has to know
what a picker or a slider block is, and the widgets keep whatever owner they
already had (they are re-parented, never re-created — rebuilding a layout
must not destroy a users state).
"""

from __future__ import annotations

import weakref
from contextlib import contextmanager

from ui.panels.edit_controls import on_language_change, off_language_change

from PyQt6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ui.panels import rearrange, registry
from ui.panels.drag import (
    PANEL_MIME,
    DropIndicator,
    PanelFrame,
    PanelTitleBar,
    active_library_drag,
    active_panel_qdrag,
    on_panel_drag_change,
)
from ui.panels.tree import HORIZONTAL, VERTICAL, Leaf, Split, Tabs, default_tree

_ORIENTATION = {
    HORIZONTAL: Qt.Orientation.Horizontal,
}


class _TopAlignHolder(QWidget):
    """Wraps a raw non-fill panel to keep it tightly sized and top-aligned."""

    def __init__(self, widget: QWidget, parent: QWidget | None = None, *, mirror_hidden: bool = False):
        super().__init__(parent)
        self._content = widget
        self._mirror_hidden = mirror_hidden
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.setAlignment(Qt.AlignmentFlag.AlignTop)
        box.addWidget(widget, 0)
        box.addStretch(1)
        if mirror_hidden:
            widget.installEventFilter(self)

    def follow_content_visibility(self) -> None:
        if self._mirror_hidden and self._content is not None and self._content.parentWidget() is self:
            self.setVisible(not self._content.isHidden())

    def eventFilter(self, obj, event):
        if obj is self._content and self._mirror_hidden:
            etype = event.type()
            if etype in (QEvent.Type.HideToParent, QEvent.Type.ShowToParent):
                if obj.parentWidget() is self:
                    self.setVisible(not obj.isHidden())
            elif etype == QEvent.Type.ParentChange and obj.parentWidget() is not self:
                obj.removeEventFilter(self)
                self._content = None
        return super().eventFilter(obj, event)


class PanelTabWidget(QTabWidget):
    """QTabWidget whose size hints account for styled pane margin-top."""

    def sizeHint(self) -> QSize:
        host = self.parent()
        if host is not None and hasattr(host, "_tabs") and hasattr(host, "_tabs_hint"):
            node = next((n for t, n in host._tabs if t is self), None)
            if node is not None:
                h = host._tabs_hint(node)
                if h > 0:
                    return QSize(super().sizeHint().width(), h)
        hint = super().sizeHint()
        top_gap = max(0, int(getattr(getattr(host, "_chrome", None), "top_gap", 0) or 0))
        return QSize(hint.width(), hint.height() + top_gap)

    def minimumSizeHint(self) -> QSize:
        host = self.parent()
        if host is not None and hasattr(host, "_tabs") and hasattr(host, "_tabs_hint"):
            node = next((n for t, n in host._tabs if t is self), None)
            if node is not None:
                h = host._tabs_hint(node)
                if h > 0:
                    return QSize(super().minimumSizeHint().width(), h)
        hint = super().minimumSizeHint()
        top_gap = max(0, int(getattr(getattr(host, "_chrome", None), "top_gap", 0) or 0))
        return QSize(hint.width(), hint.height() + top_gap)


class PanelHost(QWidget):
    """Builds (and reads back) a dock tree of panels.

    mount_changed fires after a tree mount, when the stack of panels behind it
    changed (and therefore the window content height may have).
    """

    mount_changed = pyqtSignal()
    #: A tree mount finished. Unlike mount_changed this fires on *every*
    #: rebuild, including one that mounts exactly the same panels — the
    #: window owning this host uses it to re-decide its own visibility once
    #: the transient detach/adopt of a rebuild is over.
    mount_finished = pyqtSignal()
    rearranged = pyqtSignal(object)
    split_resized = pyqtSignal(object)
    tab_changed = pyqtSignal(int)
    #: Explicit float requests only, never a fallback for a cancelled drag.
    float_requested = pyqtSignal(str)
    #: A grip was right-clicked: (panel id, global position).
    menu_requested = pyqtSignal(str, object)

    def __init__(self, provider, parent=None, *, persistent_column=False):
        super().__init__(parent)
        self._persistent_column = persistent_column
        self._column_signature = None
        self._provider = provider
        self._tree = default_tree()
        self._splitters: list[tuple[QSplitter, Split]] = []
        self._splitter_meta: dict[QSplitter, tuple[tuple[int, ...], tuple[int, ...]]] = {}
        self._split_handles: set[QWidget] = set()
        self._split_resize_dirty = False
        self._tabs: list[tuple[QTabWidget, Tabs]] = []
        self._stacks: list[tuple[QWidget, Split]] = []
        self._wrappers: list[QWidget] = []
        self._mounted: dict[str, QWidget] = {}
        # Optional presentation around a provider's widget. Keep it across
        # rebuilds (including grip changes), never across ownership changes.
        self._dock_views: dict[str, QWidget] = {}
        self._frames: dict[str, PanelFrame] = {}
        #: Retired grip frames kept alive (hidden, parentless) instead of
        #: deleteLater'd: a drag can still be in flight when a frame is taken
        #: off the tree, and deleting the C++ object under Qt's modal drag
        #: loop (or letting PyQt recycle its wrapper) crashes the process.
        self._parked_frames: list[PanelFrame] = []
        self._drag_retired = []
        self._batch_depth = 0
        self._pending_tree = None
        on_panel_drag_change(self._finish_retiring)
        self._floating: set[str] = set()
        #: Panels switched off (showSlidersX=False) or outside the current
        #: module. Like ``_floating`` they keep their slot in ``_tree`` so
        #: the arrangement is not rewritten by a visibility toggle; they are
        #: just not mounted here.
        self._hidden: set[str] = set()
        self._chrome = None
        self._drag_enabled = False
        #: True while set_tree is rebuilding: holders must not mirror the
        #: transient Hide/Show of a panel that is being detached and adopted.
        self._mounting = False
        #: Whether each panel was hidden *on purpose* when this host last
        #: detached it. setParent(None) marks a widget hidden in passing, and
        #: Qt cannot tell that apart from the user switching the group off —
        #: so the host carries the intent itself across its own re-mounts.
        #: Without it a rebuild either resurrects a group the user hid (a
        #: column of dead grips) or parks a floating window whose panels all
        #: read "hidden".
        self._hidden_intent: dict[str, bool] = {}
        self._indicator: DropIndicator | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._root: QWidget | None = None
        #: Workspace editing and the tabbed layout both enable center drops.
        self._allow_tab_drops = False
        self._editing_workspace = False
        #: Allow panels from another host/picker to be inserted here. Only the
        #: main window host enables this; a floating window's inner host must
        #: keep rejecting panels it does not own.
        self._allow_external_drops = False
        self._external_drop_filter = None
        #: Horizontal inset applied inside this host to non-picker panels.
        #: MainWindow moves its slider side margin here so a docked picker can
        #: span the full picker width while sliders keep their 4px gutters.
        self._non_picker_side_margin: int = 0
        #: Vertical gap below a top-anchored docked picker leaf so flipping
        #: between primary stack and docked picker has 0px height jump.
        self._picker_below_gap: int | None = None
        #: Last spacing the theme pass asked for. Tab pages are built from the
        #: Tabs node, which has no spacing field, so they read it back from
        #: here — a rebuild after a drag must keep the same gap as the plain
        #: column, not silently drop to 0.
        self._stack_spacing = 0
        #: Accumulate every crossing, without rebuilding any pages mid-drag.
        self._tab_pending: dict = {}
        self._tab_start: dict = {}
        # Never claim more height than the panels need. An expanding host
        # swallows the window's spare room — with every panel torn off it
        # grew to 600px of nothing while the picker stayed frozen, and the
        # colour wheel could not use the space it looked like it had.
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Maximum)

    # ── building ─────────────────────────────────────────────────────────

    @contextmanager
    def batch_update(self):
        """Mount only the final requested tree, after masks and grips settle."""
        self._batch_depth += 1
        try:
            yield self
        finally:
            self._batch_depth -= 1
            if not self._batch_depth and self._pending_tree is not None:
                node, self._pending_tree = self._pending_tree, None
                self.set_tree(node)

    def set_tree(self, node) -> None:
        """Mount *node*. Panels missing from the provider are skipped."""
        if self._batch_depth:
            self._pending_tree = node
            return
        # A re-mount detaches and re-adopts every panel, which fires Hide/Show
        # on them. Holders mirror a panel's visibility onto their own chrome,
        # so without this flag a floating window hid itself when its panel
        # passed through the parentless state and never came back (the panel's
        # own flag was never touched, so no Show ever followed the Hide).
        # The host settles every holder's visibility itself, below.
        self._mounting = True
        from ui.panels.transitions import snap_widget_update
        try:
            with snap_widget_update(self):
                self._set_tree(node)
        finally:
            self._mounting = False

    def _toggle_column_grips(self, node):
        # A stable non-resizable main column needs only a layout invalidation.
        # No QWidget ownership, tab selection, dock view or drag loop can change.
        signature = (self._non_picker_side_margin, self._stack_spacing)
        previous, self._column_signature = self._column_signature, (signature, self._drag_enabled)
        if (not self._persistent_column or previous != (signature, not self._drag_enabled)
                or self._tree != node or not self._frames or self._frames.keys() != self._mounted.keys()
                or self._tabs or self._splitters or self._dock_views or active_panel_qdrag()):
            return False
        for pid in node.panels():
            item = self._mounted.get(pid)
            if self._is_excluded(pid):
                if item is not None:
                    return False
            elif (item is None or self._provider(pid) is not item
                  or item.parentWidget() is not self._frames[pid]):
                return False
        for frame in self._frames.values():
            frame.title_bar.setVisible(self._drag_enabled)
            frame.updateGeometry()
        self.mount_finished.emit()
        return True

    def _set_tree(self, node) -> None:
        if self._toggle_column_grips(node):
            return
        was_mounted = set(self._mounted)
        # Capture current active tab page before detaching so setting adjustments
        # or module refreshes never flip the user's foreground tab.
        prev_active_page = None
        for tabs, _ in self._tabs:
            if tabs is not None and tabs.count() > 0:
                idx = tabs.currentIndex()
                if hasattr(tabs, "_panel_pages") and 0 <= idx < len(tabs._panel_pages):
                    prev_active_page = tabs._panel_pages[idx]
                break
        self._prev_active_page = prev_active_page
        # A splitter destroys handles immediately when its panels leave.
        for handle in self._split_handles:
            if not self._is_deleted(handle):
                handle.removeEventFilter(self)
        for tabs, _ in self._tabs:
            tabs.tabBar().removeEventFilter(self)
            tabs.removeEventFilter(self)
        old_containers = ({c for c, _ in self._stacks}
                          | {sp for sp, _ in self._splitters}
                          | {t for t, _ in self._tabs}
                          | set(self._wrappers))
        # Removing a grip can make Qt switch pages. Do it only after the
        # selection is captured, while transient tab signals are suppressed.
        if not self._drag_enabled and self._frames:
            self._release_frames()
        self._detach_mounted()
        self._split_resize_dirty = False
        self._splitters.clear()
        self._splitter_meta.clear()
        self._split_handles.clear()
        self._tabs.clear()
        self._tab_pending.clear()
        self._tab_start.clear()
        self._stacks.clear()
        self._wrappers.clear()
        self._mounted.clear()
        if self._root is not None:
            self._root.hide()
            self._layout.removeWidget(self._root)
            if self._root in old_containers:
                self._root.setParent(None)
                self._root.deleteLater()
            self._root = None
        self._tree = node
        if self._parked_frames:
            ids = set(node.panels())
            for frame in tuple(self._parked_frames):
                if frame.panel_id not in ids:
                    self._parked_frames.remove(frame)
                    self._drag_retired.append(frame)
            self._finish_retiring(bool(active_panel_qdrag()))
        built = self._build(node)
        if built is not None:
            self._root = built
            self._layout.addWidget(built)
        # Re-apply each panel's preserved hidden intent (and its frame's
        # follow_content_visibility) while every container in `built` is still
        # hidden and already parented under `self`, so no PanelFrame is ever
        # shown without a parent/layout (which would spawn a top-level HWND).
        self._restore_hidden_intent()
        if built is not None and self.isVisible():
            # Containers created under an already-visible host start with
            # WA_WState_Visible=False; reveal them synchronously after
            # _restore_hidden_intent so measurements (_adjust_content_height)
            # see real tab/stack heights immediately, while hidden hosts skip
            # .hide()/.show() cycles that defer synchronous layout.activate().
            built.show()
        # The tab strips were built while hidden; re-apply single-page
        # visibility now so the first painted frame already shows one page.
        self._sync_tab_visibility()
        # A remount can drop panels from the tree (a panel torn off or moved
        # to another host). Their old frames were parked by _detach_mounted
        # but still sit in _frames: drop them for good so nothing can ever
        # re-show an empty grip as a blank slot.
        self._drop_stale_frames()
        for pid in self._dock_views.keys() - self._mounted.keys():
            self._release_dock_view(pid)
        for panel_id in list(self._hidden_intent):
            if panel_id not in self._mounted:
                self._hidden_intent.pop(panel_id, None)
        self._prev_active_page = None
        if set(self._mounted) != was_mounted:
            # Which panels are on screen decides the content height; the
            # order they sit in does not, so an ordering change stays quiet.
            self.mount_changed.emit()
        self.mount_finished.emit()

    def _remember_hidden(self, panel_id: str, widget) -> None:
        """Record whether *widget* was hidden on purpose before a detach.

        A panel on a tab page that is not the current one is hidden by the
        stack, not by the user: recording that as an intent would pin the
        panel hidden for good as soon as the page is switched once.
        """
        if self._in_background_page(panel_id):
            return
        try:
            self._hidden_intent[panel_id] = bool(widget.isHidden())
        except RuntimeError:
            self._hidden_intent.pop(panel_id, None)

    def _in_background_page(self, panel_id: str) -> bool:
        """True when the panel sits on a tab page that is not the current one."""
        node = self._panel_box(panel_id)
        while node is not None:
            parent = node.parentWidget()
            if parent is None:
                return False
            if isinstance(parent, QStackedWidget):
                return parent.currentWidget() is not node
            node = parent
        return False

    def _restore_hidden_intent(self) -> None:
        """Put every mounted panel back the way this host wants it seen.

        Qt keeps the hidden flag ``setParent(None)`` left on a widget —
        adopting it does not clear that again — so the host has to state the
        answer itself: the visibility it recorded before detaching the panel,
        or "visible" for a panel that arrives from somewhere else (docked
        back, restored into a floating window). ``_sync_tab_visibility()``
        re-parks non-current pages right after this, and the showSliders
        policy pass runs after the mount as well.
        """
        for panel_id in list(self._mounted):
            widget = self._mounted.get(panel_id)
            if widget is None:
                continue
            try:
                widget.setVisible(not self._hidden_intent.get(panel_id, False))
            except RuntimeError:
                continue
            frame = self._frames.get(panel_id)
            if frame is not None and frame.panel() is widget:
                # The grip follows its content: a hidden group must not keep a
                # strip of dead handles above nothing.
                frame.follow_content_visibility()
            else:
                parent = widget.parentWidget()
                if isinstance(parent, _TopAlignHolder):
                    parent.follow_content_visibility()

    def _detach_mounted(self) -> None:
        """Take panel widgets out of the old tree so it can be deleted.

        A framed panel is detached by its frame — pulling the panel out of
        its own grip would drop the pair apart on every re-mount.
        """
        for panel_id, widget in self._mounted.items():
            frame = self._frames.get(panel_id)
            if frame is None:
                # Only a widget that is still parented carries a meaningful
                # hidden flag. One that is already parentless was parked by
                # _release_frames a moment ago (which recorded the real state
                # before setParent(None) hid it in passing) — reading it now
                # would record "hidden" for every panel.
                if widget.parent() is not None:
                    self._remember_hidden(panel_id, widget)
                widget.hide()
                widget.setParent(None)
                continue
            # Hide the frame first while it still belongs to its container, and
            # keep it parented to `self` rather than `setParent(None)` so a
            # reused frame never passes through the parentless top-level state.
            self._remember_hidden(panel_id, widget)
            frame.hide()
            if frame.parent() is not self:
                frame.setParent(self)

    def set_non_picker_side_margin(self, margin: int) -> None:
        """Set the horizontal inset for non-picker subtrees and re-mount."""
        margin = max(0, int(margin))
        if margin == self._non_picker_side_margin:
            return
        self.flush_pending_split_resize()
        self._non_picker_side_margin = margin
        if self._mounted:
            self.set_tree(self._tree)

    def set_picker_below_gap(self, gap: int | None) -> None:
        """Match the vertical gap below a top-anchored docked picker to the primary stack."""
        value = None if gap is None else max(0, int(gap))
        if value == self._picker_below_gap:
            return
        self._picker_below_gap = value
        for splitter, node in self._splitters:
            self._style_splitter(splitter, node)
            splitter.updateGeometry()
        self._layout.invalidate()
        self.updateGeometry()

    def _is_top_picker_divider(self, node: Split | None) -> bool:
        if (
            self._picker_below_gap is None
            or not isinstance(node, Split)
            or node.orientation != VERTICAL
            or len(node.children) != 2
        ):
            return False
        first, second = node.children
        return (
            isinstance(first, Leaf)
            and self._is_picker_panel_id(first.panel)
            and not self._contains_picker_leaf(second)
        )

    def _splitter_gap(self, node: Split | None = None) -> int:
        if self._is_top_picker_divider(node):
            return self._picker_below_gap
        return max(2, int(getattr(self._chrome, "diff_space", 8) or 8))

    @staticmethod
    def _is_picker_panel_id(pid: str) -> bool:
        return registry.is_wheel_panel(pid) or registry.is_lab_panel(pid)

    @staticmethod
    def _contains_picker_leaf(node) -> bool:
        if isinstance(node, Leaf):
            return PanelHost._is_picker_panel_id(node.panel)
        if isinstance(node, Split):
            return any(PanelHost._contains_picker_leaf(c) for c in node.children)
        # A PanelTabWidget tab strip always aligns at the side margin,
        # matching PickerTabBar.
        return False

    def _build(self, node, *, apply_side_margin: bool = True,
               _path: tuple[int, ...] = ()) -> QWidget | None:
        pad = self._non_picker_side_margin if apply_side_margin else 0
        if pad > 0 and not self._contains_picker_leaf(node):
            if isinstance(node, Split) and not node.resizable:
                children = [
                    self._build(child, apply_side_margin=False, _path=_path + (i,))
                    for i, child in enumerate(node.children)
                ]
                children = [child for child in children if child is not None]
                if not children:
                    return None
                return self._build_stack(node, children, side_pad=pad)
            built = self._build(node, apply_side_margin=False, _path=_path)
            if built is None:
                return None
            wrapper = QWidget(self)
            box = QVBoxLayout(wrapper)
            box.setContentsMargins(pad, 0, pad, 0)
            box.setSpacing(0)
            box.addWidget(built)
            wrapper.setSizePolicy(QSizePolicy.Policy.Preferred,
                                  built.sizePolicy().verticalPolicy())
            self._wrappers.append(wrapper)
            return wrapper
        if isinstance(node, Leaf):
            return self._mount(node.panel)
        if isinstance(node, Tabs):
            return self._build_tabs(node, apply_side_margin=apply_side_margin)
        if isinstance(node, Split):
            return self._build_split(node, apply_side_margin=apply_side_margin, _path=_path)
        return None

    def _is_excluded(self, panel_id: str) -> bool:
        """True when *panel_id* stays in the tree but must not be mounted here."""
        return panel_id in self._floating or panel_id in self._hidden

    def _release_dock_view(self, panel_id: str) -> None:
        view = self._dock_views.pop(panel_id, None)
        if view is not None:
            # A single unframed leaf can itself be the root. A deferred
            # remount may run after Qt has disposed of this view.
            if self._root is view:
                self._layout.removeWidget(view)
                self._root = None
            view.hide()
            view.take_panel()  # Only detaches the content if it still owns it.
            view.deleteLater()

    def _dock_widget(self, panel_id: str, widget: QWidget) -> QWidget:
        # Provider lookups also run during drag previews. Only a committed
        # mount may move the real widget into a decorated page.
        view = self._dock_views.get(panel_id)
        if view is not None:
            if widget.parentWidget() is view:
                return view
            self._release_dock_view(panel_id)
        factory = getattr(widget, "create_dock_view", None)
        view = factory(self) if callable(factory) else None
        if view is None:
            return widget
        self._dock_views[panel_id] = view
        return view

    def _mount(self, panel_id: str) -> QWidget | None:
        if self._is_excluded(panel_id):
            # Torn off into its own window or switched off: it still belongs
            # to this tree (that is how it finds its way home), it just is
            # not mounted here.
            return None
        widget = self._provider(panel_id)
        if widget is None:
            return None
        widget = self._dock_widget(panel_id, widget)
        self._mounted[panel_id] = widget
        if not self._drag_enabled:
            # The caller's layout adopts it right after this returns, and
            # _build_stack / addTab show it there. Showing it here — while it
            # is still parentless — made it a stray top-level window for a
            # moment, and that show/hide pair is what a floating window
            # mirrored onto itself (see PanelHolder.eventFilter).
            return widget
        frame = self._frames.get(panel_id)
        if frame is None:
            frame = next((item for item in self._parked_frames if item.panel_id == panel_id), None)
            if frame is None:
                spec = registry.panel(panel_id)
                frame = PanelFrame(panel_id, spec.title if spec else panel_id, self)
                frame.title_bar.set_edit_controls(True)
            else:
                self._parked_frames.remove(frame)
                frame.setParent(self)
                on_language_change(frame.title_bar._retranslate)
                frame.title_bar._retranslate()
            frame.title_bar.menu_requested.connect(self.menu_requested)
            frame.title_bar.apply_chrome(self._chrome)
            self._frames[panel_id] = frame
        else:
            if frame.parent() is None:
                frame.setParent(self)
        frame.hide()
        frame.title_bar.show()
        # Adopt first while hidden inside `self`; _set_tree settles visibility
        # (including follow_content_visibility) after the whole tree is placed
        # into self._layout, so no unparented PanelFrame HWND is ever created.
        frame.set_panel(widget)
        return frame

    def _build_tabs(self, node: Tabs, *,
                    apply_side_margin: bool = True) -> QWidget | None:
        # Every page is a content-sized stack of panels (a tab hosting one
        # column; pages were flattened to single-item pages by __post_init__).
        titles = []
        built = []
        page_entries = []
        single_flags = []
        for page in node.pages:
            page_active = tuple(pid for pid in page
                                if not self._is_excluded(pid)
                                and self._provider(pid) is not None)
            if not page_active:
                continue
            first_id = page_active[0]
            spec = registry.panel(first_id)
            is_single = len(page_active) == 1
            if is_single:
                widget = self._mount(first_id)
                names = [spec.title if spec else first_id]
            else:
                col = Split(VERTICAL,
                            tuple(Leaf(pid) for pid in page_active), (), False,
                            self._stack_spacing)
                widget = self._build(col, apply_side_margin=apply_side_margin)
                names = [(registry.panel(pid).title if registry.panel(pid) else pid)
                         for pid in page_active]
            if widget is None:
                continue
            built.append(widget)
            page_entries.append(page)
            titles.append("/".join(names))
            single_flags.append(is_single)
        if not built:
            return None
        if len(built) == 1:
            return built[0]
        tabs = PanelTabWidget(self)
        tabs.setDocumentMode(True)
        for index, (widget, title, is_single) in enumerate(zip(built, titles, single_flags)):
            if is_single:
                if not isinstance(widget, PanelFrame) and not self._widget_fills_holder(widget):
                    widget = self._wrap_top_aligned(widget)
                else:
                    self._top_align_panel(widget)
            tabs.addTab(widget, title)
            tabs.setTabToolTip(index, title)
        prev_page = getattr(self, "_prev_active_page", None)
        if prev_page is not None and prev_page in page_entries:
            target_index = page_entries.index(prev_page)
        else:
            target_index = self._visual_tab_index(node, page_entries)
        tabs.setCurrentIndex(target_index)
        #: tab index -> original page tuple (pages with nothing mounted are
        #: skipped from the strip, so bar indices do not match node.pages).
        tabs._panel_pages = tuple(page_entries)
        # QStackedLayout defers page visibility until the stack itself is
        # shown/laid out. A freshly rebuilt tab stack that is inserted into an
        # already-visible host would therefore paint its first frame with every
        # page "not hidden" — the one-frame overlap the user sees right after
        # a drop, which only clears after switching tabs a couple of times.
        # Mark the pages ourselves AND force the internal stack layout to
        # activate, so the first frame already shows one page.
        current = tabs.currentIndex()
        for index in range(tabs.count()):
            tabs.widget(index).setVisible(index == current)
        stack = tabs.findChild(QStackedWidget)
        if stack is not None:
            stack_layout = stack.layout()
            if stack_layout is not None:
                stack_layout.activate()
        self._tabs.append((tabs, node))
        bar = tabs.tabBar()
        # A page is a whole column of panels: the tab names them all. Let tabs
        # take their natural width so combined names like 历史颜色/HSV render in
        # full; if they overflow the strip, Qt shows scroll buttons instead of
        # compressing/eliding the text. ElideRight stays as a fallback for a
        # single over-long name (hover shows the full tooltip).
        bar.setElideMode(Qt.TextElideMode.ElideRight)
        bar.setExpanding(False)
        # Dragging a tab header reorders whole pages; the tree is updated on
        # release (the internal tabMoved signal fires mid-drag, and a rebuild
        # in the middle of the gesture would kill it).
        bar.setMovable(True)
        bar.installEventFilter(self)
        bar.tabMoved.connect(
            lambda frm, to, bar=bar: self._on_tab_moved(bar, frm, to))
        # Re-applied on Paint if Qt re-shows every page (see eventFilter).
        tabs.installEventFilter(self)
        tabs.currentChanged.connect(
            lambda idx, t=tabs: self._on_tab_current_changed(t, idx))
        self._style_tabs(tabs)
        return tabs

    @staticmethod
    def _visual_tab_index(node: Tabs,
                          page_entries: list[tuple[str, ...]]) -> int:
        """Map ``node.current`` (a canonical page index) to the built strip.

        Pages whose panels are all floating or hidden are skipped from the
        strip, so ``tabs.count()`` is smaller than ``len(node.pages)`` and a
        raw index would select the wrong page (or none at all).
        """
        if not page_entries:
            return 0
        if (0 <= node.current < len(node.pages)
                and node.pages[node.current] in page_entries):
            return page_entries.index(node.pages[node.current])
        # The requested page was skipped: pick the next page that is still
        # on the strip, or the last one when every later page is gone too.
        for vis_idx, page in enumerate(page_entries):
            try:
                canonical = node.pages.index(page)
            except ValueError:
                continue
            if canonical >= node.current:
                return vis_idx
        return len(page_entries) - 1

    @staticmethod
    def _canonical_tab_index(tabs: QTabWidget, node: Tabs,
                             visual_idx: int) -> int:
        """Map a visual ``QTabWidget`` index back to a canonical page index."""
        pages = getattr(tabs, "_panel_pages", None)
        if (pages and 0 <= visual_idx < len(pages)
                and pages[visual_idx] in node.pages):
            return node.pages.index(pages[visual_idx])
        if not node.pages:
            return 0
        return max(0, min(visual_idx, len(node.pages) - 1))

    def _on_tab_current_changed(self, tabs: QTabWidget, idx: int) -> None:
        # Qt selects another page as we detach the current one. That isn't a
        # user selection: persisting it overwrites the saved page on startup.
        if self._mounting or getattr(self, "_syncing_tabs", False) or idx < 0 or tabs in self._tab_start:
            return
        for i, (t, n) in enumerate(self._tabs):
            if t is tabs:
                real_idx = self._canonical_tab_index(tabs, n, idx)
                updated = Tabs(items=n.items, current=real_idx, pages=n.pages)
                self._tabs[i] = (t, updated)
                self.tab_changed.emit(idx)
                return

    def _sync_tab_visibility(self) -> None:
        """Make each tab strip's non-current pages explicitly hidden.

        QStackedLayout defers page visibility until the stack is shown, then
        briefly re-shows every page while a freshly built tab strip is mounted
        into a visible host; only a later layout pass hides them again. This
        re-applies the current page right after mounting so the first painted
        frame — and the first tab click — already shows one page.
        """
        self._syncing_tabs = True
        try:
            for tabs, _node in self._tabs:
                if tabs is None:
                    continue
                current = tabs.currentIndex()
                # QStackedLayout.setCurrentIndex hides the outgoing page and shows
                # the incoming one *synchronously*; a round-trip through another
                # page forces that bookkeeping to run immediately, while the long
                # deferred pass on first show would otherwise light every page up
                # for a frame. Swapping there and back ends on the same page.
                if tabs.count() > 1:
                    other = (current + 1) % tabs.count()
                    tabs.setCurrentIndex(other)
                    tabs.setCurrentIndex(current)
                self._show_current_tab_page(tabs)
        finally:
            self._syncing_tabs = False

    @staticmethod
    def _show_current_tab_page(tabs: QTabWidget) -> None:
        """Make exactly the current page of *tabs* visible, right now.

        The stack's own bookkeeping is deferred until it is laid out, so a
        page switched by anything other than a click (the local view
        shortcut) would otherwise share the frame with the page it replaced
        until the next layout pass.
        """
        current = tabs.currentIndex()
        for index in range(tabs.count()):
            page = tabs.widget(index)
            if page is not None:
                page.setVisible(index == current)
        stack = tabs.findChild(QStackedWidget)
        if stack is not None and stack.layout() is not None:
            stack.layout().activate()

    def tab_widget_at(self, global_pos: QPoint) -> QTabWidget | None:
        """The tab stack whose visible area holds *global_pos*, or None.

        The area is the whole QTabWidget rectangle — the header strip *and*
        the current page below it — matching the whole-pane rule the
        wheel/LAB zone already uses, so the shortcut keeps working after the
        cursor has moved off the strip onto the page. Stacks with a single
        page are skipped: there is nothing to switch to.
        """
        for tabs, _node in self._tabs:
            if tabs is None or tabs.count() < 2 or not tabs.isVisible():
                continue
            try:
                if tabs.rect().contains(tabs.mapFromGlobal(global_pos)):
                    return tabs
            except RuntimeError:
                # Stale entry from a torn-down strip: its C++ object is gone,
                # so it cannot own the cursor either.
                continue
        return None

    def current_panel_id(self) -> str | None:
        """The panel on the visible page, used by per-window menus."""
        for tabs, node in self._tabs:
            try:
                if tabs is None or not self._box_is_mine(tabs):
                    continue
                index = tabs.currentIndex()
            except RuntimeError:
                continue
            pages = (getattr(tabs, "_panel_pages", None)
                     or (node.pages if isinstance(node, Tabs) else ()))
            if 0 <= index < len(pages):
                for pid in pages[index]:
                    if (pid not in self._floating
                            and self._provider(pid) is not None):
                        return pid
        if isinstance(self._tree, Leaf):
            return self._tree.panel
        panels = [p for p in self._tree.panels()
                  if p not in self._floating]
        return panels[0] if panels else None

    def advance_tab(self, tabs: QTabWidget) -> bool:
        """Select the next page of *tabs*, wrapping past the last one.

        Returns True when the active page changed. Single-page stacks and a
        stack with no current page (count 0) are left alone.
        """
        if tabs is None:
            return False
        count = tabs.count()
        current = tabs.currentIndex()
        if count < 2 or current < 0:
            return False
        tabs.setCurrentIndex((current + 1) % count)
        self._show_current_tab_page(tabs)
        return True

    def _wrap_top_aligned(self, widget: QWidget, *, mirror_hidden: bool = False) -> QWidget:
        """Keep a raw non-fill panel tightly sized and top-aligned in a taller slot."""
        return _TopAlignHolder(widget, self, mirror_hidden=mirror_hidden)

    def _top_align_panel(self, widget) -> None:
        """Keep a single-panel tab page's content glued to the tab strip.

        The page is stretched to the tallest page's height; without an
        explicit bottom spacer the raw panel's own layout (History's
        container in particular) would centre its content in all that spare
        room. Frames already park a bottom stretch, so this is a no-op for
        them.
        """
        if widget is None:
            return
        getter = getattr(widget, "panel", None)
        panel = getter() if callable(getter) else widget
        if panel is not None and getattr(panel, "fill_holder", False):
            return
        box = widget.layout()
        if box is None:
            return
        box.setAlignment(Qt.AlignmentFlag.AlignTop)
        if box.count() and box.itemAt(box.count() - 1).spacerItem() is not None:
            return
        box.addStretch(1)

    @staticmethod
    def _equal_width_row(node: Split) -> bool:
        """Ignore past wheel sizes and differing readout widths in unweighted rows."""
        if node.orientation != HORIZONTAL or node.sizes:
            return False
        ids = node.panels()
        return (all(PanelHost._is_picker_panel_id(pid) for pid in ids)
                or all(pid.startswith(registry.SLIDER_PREFIX) for pid in ids))

    def _build_split(self, node: Split, *,
                     apply_side_margin: bool = True,
                     _path: tuple[int, ...] = ()) -> QWidget | None:
        mounted: list[tuple[int, QWidget]] = []
        for idx, child in enumerate(node.children):
            widget = self._build(
                child, apply_side_margin=apply_side_margin, _path=_path + (idx,)
            )
            if widget is not None:
                mounted.append((idx, widget))
        if not mounted:
            return None
        children = [widget for _, widget in mounted]
        if not node.resizable:
            return self._build_stack(node, children)
        if len(children) == 1:
            return children[0]
        mounted_indices = tuple(idx for idx, _ in mounted)
        splitter = QSplitter(
            _ORIENTATION.get(node.orientation, Qt.Orientation.Vertical), self)
        splitter.setChildrenCollapsible(False)
        horizontal_split = node.orientation == HORIZONTAL
        mounted_ids = {id(w) for w in self._mounted.values()} if horizontal_split else ()
        for i, (_, child) in enumerate(mounted):
            display = child
            if (horizontal_split and id(child) in mounted_ids
                    and not isinstance(child, PanelFrame)
                    and not self._widget_fills_holder(child)):
                display = self._wrap_top_aligned(child, mirror_hidden=True)
            splitter.addWidget(display)
            splitter.setStretchFactor(
                i, 1 if self._widget_fills_holder(child) else 0,
            )
        applied_saved = False
        if node.sizes and len(node.sizes) == len(node.children):
            sub_sizes = [node.sizes[idx] for idx in mounted_indices]
            sub_total = sum(sub_sizes)
            if sub_total > 0:
                splitter.setSizes(
                    [max(1, round(10000 * size / sub_total)) for size in sub_sizes]
                )
                applied_saved = True
        if not applied_saved:
            if self._equal_width_row(node):
                splitter.setSizes([10000] * len(children))
            else:
                horizontal = node.orientation == HORIZONTAL
                hints = []
                for child in children:
                    if horizontal:
                        hint = max(1, int(child.sizeHint().width()),
                                   int(child.minimumSizeHint().width()))
                    else:
                        hint = max(1, int(child.sizeHint().height()),
                                   int(child.minimumSizeHint().height()))
                    hints.append(hint)
                splitter.setSizes(hints)
        splitter.splitterMoved.connect(
            lambda _pos, _idx, sp=splitter: self._on_splitter_moved(sp)
        )
        for handle_idx in range(1, len(children)):
            handle = splitter.handle(handle_idx)
            if handle is not None:
                handle.installEventFilter(self)
                self._split_handles.add(handle)
        self._splitters.append((splitter, node))
        self._splitter_meta[splitter] = (_path, mounted_indices)
        self._style_splitter(splitter, node)
        return splitter

    @staticmethod
    def _replace_split_sizes(
        node,
        path: tuple[int, ...],
        new_sizes: tuple[float, ...],
        mapping: dict[int, Split],
    ):
        if not path:
            if isinstance(node, Split):
                updated = Split(
                    node.orientation, node.children, new_sizes,
                    node.resizable, node.spacing, node.margins,
                )
                mapping[id(node)] = updated
                return updated
            return node
        if isinstance(node, Split):
            idx = path[0]
            if 0 <= idx < len(node.children):
                children = list(node.children)
                children[idx] = PanelHost._replace_split_sizes(
                    children[idx], path[1:], new_sizes, mapping
                )
                updated = Split(
                    node.orientation, tuple(children), node.sizes,
                    node.resizable, node.spacing, node.margins,
                )
                mapping[id(node)] = updated
                return updated
        return node

    def _on_splitter_moved(self, splitter: QSplitter) -> None:
        if self._mounting:
            return
        meta = self._splitter_meta.get(splitter)
        if meta is None:
            return
        path, mounted_indices = meta
        source = next((node for sp, node in self._splitters if sp is splitter), None)
        if source is None:
            return
        live = splitter.sizes()
        total = sum(live)
        if total <= 0 or len(live) != len(mounted_indices) or any(v <= 0 for v in live):
            return
        if len(mounted_indices) == len(source.children):
            new_sizes = tuple(v / total for v in live)
        else:
            count = len(source.children)
            if source.sizes and len(source.sizes) == count and sum(source.sizes) > 0:
                base_total = sum(source.sizes)
                base = [s / base_total for s in source.sizes]
            else:
                base = [1.0 / count] * count
            mounted_budget = sum(base[i] for i in mounted_indices)
            if mounted_budget <= 0:
                mounted_budget = len(mounted_indices) / count
            for slot_i, px in zip(mounted_indices, live):
                base[slot_i] = mounted_budget * (px / total)
            norm = sum(base) or 1.0
            new_sizes = tuple(s / norm for s in base)

        mapping: dict[int, Split] = {}
        self._tree = self._replace_split_sizes(self._tree, path, new_sizes, mapping)
        self._splitters = [(sp, mapping.get(id(src), src)) for sp, src in self._splitters]
        self._stacks = [(box, mapping.get(id(src), src)) for box, src in self._stacks]
        self._split_resize_dirty = True
        if QApplication.mouseButtons() == Qt.MouseButton.NoButton:
            self.flush_pending_split_resize()

    def flush_pending_split_resize(self) -> None:
        """Commit at release, hide, remount or exit, never halfway through a drag."""
        if not self._split_resize_dirty:
            return
        self._split_resize_dirty = False
        self.split_resized.emit(self.tree())

    def hideEvent(self, event) -> None:
        if getattr(self, "_split_resize_dirty", False):
            self.flush_pending_split_resize()
        super().hideEvent(event)

    @staticmethod
    def _widget_fills_holder(widget: QWidget | None) -> bool:
        if widget is None:
            return False
        if bool(getattr(widget, "fill_holder", False)):
            return True
        getter = getattr(widget, "panel", None)
        inner = getter() if callable(getter) else None
        return bool(inner is not None and getattr(inner, "fill_holder", False))

    def has_fill_holder(self) -> bool:
        """True when any mounted panel opts into expanding to fill its holder."""
        return any(
            self._widget_fills_holder(w) for w in self._mounted.values()
        )

    def _build_stack(self, node: Split, children: list[QWidget], *,
                     side_pad: int = 0) -> QWidget:
        """A plain column/row: children keep their own preferred size.

        This is what today's slider area is — blocks as tall as their
        content, with a fixed gap and no draggable handles.
        """
        container = QWidget(self)
        if node.orientation == HORIZONTAL:
            box = QHBoxLayout(container)
        else:
            box = QVBoxLayout(container)
        left, top, right, bottom = (int(m) for m in node.margins)
        box.setContentsMargins(left + side_pad, top, right + side_pad, bottom)
        gap = int(node.spacing) if node.spacing > 0 else (self._stack_spacing or 0)
        box.setSpacing(gap)
        any_fills = any(self._widget_fills_holder(c) for c in children)
        equal_row = self._equal_width_row(node)
        for child in children:
            # addWidget adopts the child and shows it only if it is not
            # explicitly hidden — which is exactly the rule a panel needs:
            # the transient hide of setParent(None) is cleared, a group the
            # user switched off stays hidden. Forcing setVisible(True) here
            # instead re-showed the grip of every hidden group (a strip of
            # dead handles) and, because the container was already hidden,
            # nothing later hid it again.
            stretch = 1 if equal_row or self._widget_fills_holder(child) else 0
            if node.orientation == HORIZONTAL and not self._widget_fills_holder(child):
                box.addWidget(child, stretch, Qt.AlignmentFlag.AlignTop)
            else:
                box.addWidget(child, stretch)
        if any_fills:
            container.setSizePolicy(QSizePolicy.Policy.Preferred,
                                    QSizePolicy.Policy.Expanding)
        else:
            # Park the leftover height at the bottom. Without this Qt spreads it
            # *between* the blocks, so every gap in the column shifts whenever
            # any one block changes height — which is what "touch one thing and
            # everything moves" looked like.
            if not equal_row:
                box.addStretch(1)
            container.setSizePolicy(QSizePolicy.Policy.Preferred,
                                    QSizePolicy.Policy.Maximum)
        container.setProperty("_panel_gap", float(node.spacing))
        container.setProperty("_panel_margin", tuple(node.margins))
        self._stacks.append((container, node))
        return container

    @staticmethod
    def _box_height(box: QWidget, include_grips: bool) -> int:
        target = box
        if not include_grips and isinstance(box, PanelFrame):
            inner = box.panel()
            if inner is not None:
                target = inner
        return max(int(target.sizeHint().height()),
                   int(target.minimumSizeHint().height()))

    def column_hint(self, spacing: float | None = None, margins=None, *,
                    include_grips: bool = True) -> int:
        """Deterministic height of the mounted arrangement, without a layout pass.

        QLayout.sizeHint is unreliable before the first polish (it reads ~16px
        even though the children are hundreds of pixels tall), and the window
        content-height policy runs exactly in that window. So walk the tree
        instead: panels have their own hints, a column adds them up, and a
        row is as tall as its tallest column — two columns side by side must
        not bill the window for both.
        """
        return self._node_hint(self._tree, include_grips=include_grips)

    def sizeHint(self) -> QSize:
        """An empty column asks for no height at all.

        QWidget's default sums *every* child, hidden ones included, so a host
        whose panels were all floated or switched off still reported a full
        column height — and the window's content-height policy grew the frame
        to fit that phantom band instead of closing up (the blank strip the
        user sees after dragging the last module out). When populated, return
        ``column_hint()`` directly so layout hints stay lockstep with the
        window height budget.
        """
        col_h = self.column_hint()
        if col_h <= 0:
            return QSize(super().sizeHint().width(), 0)
        if not self.has_fill_holder():
            return QSize(super().sizeHint().width(), col_h)
        base = super().sizeHint()
        return QSize(base.width(), max(base.height(), col_h))

    def minimumSizeHint(self) -> QSize:
        col_h = self.column_hint()
        if col_h <= 0:
            return QSize(super().minimumSizeHint().width(), 0)
        if not self.has_fill_holder():
            return QSize(super().minimumSizeHint().width(), col_h)
        return super().minimumSizeHint()

    def _panel_hidden(self, panel_id: str) -> bool:
        """True when this panel is off screen because the *user* turned it off.

        Not the same question as "is it visible": a panel on a background tab
        page is not visible either, but it still belongs to the column — its
        page is one of the pages the tab strip has to size, and a drop aimed
        at that page's empty space must still resolve to it. Reading
        ``isVisibleTo`` here made the tab host shrink to the current page and
        left a dead strip below the tabs where drops resolved to nothing.

        So: hidden content only. The group containers the refresh loop drives
        are exactly that — a hidden container makes its panel's frame
        collapse with it (PanelFrame.follow_content_visibility).
        """
        return self._box_hidden(self._panel_box(panel_id))

    @staticmethod
    def _box_hidden(widget):
        if widget is None:
            return True
        try:
            if widget.isHidden():
                return True
            inner = getattr(widget, "panel", None)
            inner = inner() if callable(inner) else None
            return inner is not None and inner.isHidden()
        except RuntimeError:
            return True

    def visible_panels(self) -> tuple[str, ...]:
        """Mounted panels the user can actually see right now."""
        return tuple(pid for pid in self._mounted
                     if not self._panel_hidden(pid))

    def _node_hint(self, node, *, include_grips: bool = True) -> int:
        if isinstance(node, Leaf):
            box = self._panel_box(node.panel)
            # A group the user switched off must not bill the window for its
            # height. Qt's own sizeHint() sums hidden children too, so a
            # column whose every remaining panel was hidden still reported a
            # full block — that was the grey band left under the picker after
            # dragging the visible groups out into their own window.
            if box is None or self._box_hidden(box):
                return 0
            return self._box_height(box, include_grips)
        if isinstance(node, Tabs):
            return self._tabs_hint(node, include_grips=include_grips)
        if not isinstance(node, Split):
            return 0
        heights = [height for height in
                   (self._node_hint(child, include_grips=include_grips)
                    for child in node.children)
                   if height > 0]
        if not heights:
            return 0
        if node.orientation == HORIZONTAL:
            total = max(heights)
        else:
            if node.resizable and len(heights) > 1:
                gap = self._splitter_gap(node)
            else:
                gap = self._stack_gap(node)
            total = sum(heights) + gap * (len(heights) - 1)
        return total + int(node.margins[1]) + int(node.margins[3])

    def _stack_gap(self, node: Split) -> int:
        """The gap actually in effect — set_stack_spacing may have retuned it."""
        for container, source in self._stacks:
            if source is node:
                box = container.layout()
                if box is not None:
                    return max(0, box.spacing())
        return int(node.spacing)

    def _matching_tabs(self, node: Tabs) -> QTabWidget | None:
        """Return the QTabWidget built for *node* even after tab-index updates replace its wrapper."""
        for tabs, source in self._tabs:
            if source is node or (
                hasattr(source, "pages") and source.pages == node.pages
            ):
                return tabs
        return None

    def _tabs_hint(self, node: Tabs, *, include_grips: bool = True) -> int:
        """Only one page shows at a time: the tallest one, plus the tab bar."""
        pages = []
        for page in node.pages:
            panel_heights = []
            for pid in page:
                box = self._panel_box(pid)
                # Hidden groups do not bill the window here either (same rule
                # as _node_hint).
                if box is not None and not self._panel_hidden(pid):
                    panel_heights.append(self._box_height(box, include_grips))
            if not panel_heights:
                continue
            page_h = sum(panel_heights)
            if len(panel_heights) > 1:
                page_h += self._stack_spacing * (len(panel_heights) - 1)
            pages.append(page_h)

        bar = 0
        top_gap = max(0, int(getattr(self._chrome, "top_gap", 0) or 0))
        tabs = self._matching_tabs(node)
        if tabs is not None and tabs.tabBar() is not None:
            tab_bar = tabs.tabBar()
            bar = max(int(tab_bar.sizeHint().height()),
                      int(tab_bar.height()))
        if not pages:
            # Nothing is mounted on any page. The pane's top gap is chrome for
            # content that is not there; billing it kept a band of nothing
            # under the picker after every panel was dragged out (measured
            # 21px where the window needs 9). A tab strip that is still
            # mounted is real chrome, so it is still counted.
            return bar
        return (max(pages) if pages else 0) + bar + top_gap

    def apply_chrome(self, chrome) -> None:
        """Push the window theme down to every grip strip."""
        self._chrome = chrome
        diff_space = getattr(chrome, "diff_space", None)
        if diff_space is not None:
            self.set_stack_spacing(diff_space)
        for view in self.dock_views():
            view.apply_chrome(chrome)
        for frame in self._frames.values():
            frame.title_bar.apply_chrome(chrome)
            frame.updateGeometry()
        for tabs, _node in self._tabs:
            self._style_tabs(tabs)
        for splitter, node in self._splitters:
            self._style_splitter(splitter, node)
        for container, _node in self._stacks:
            box = container.layout()
            if box is not None:
                box.invalidate()
            container.updateGeometry()
        self._layout.invalidate()
        self.updateGeometry()

    def _style_splitter(self, splitter: QSplitter, node: Split | None = None) -> None:
        """Style QSplitter handles with transparent background and theme spacing."""
        splitter.setHandleWidth(self._splitter_gap(node))
        chrome = self._chrome
        if chrome is None:
            return
        css = """
            QSplitter {
                background: transparent;
                border: none;
            }
            QSplitter::handle {
                background: transparent;
            }
        """
        if getattr(splitter, "_applied_splitter_css", None) != css:
            splitter._applied_splitter_css = css
            splitter.setStyleSheet(css)

    def _style_tabs(self, tabs: QTabWidget) -> None:
        """Paint the tab strip with the same chrome as the grips/window.

        QTabWidget defaults to Qt's palette (a Windows blue highlight and
        grey body), which is the only thing in the window that never changed
        with the theme; the tab strip is part of the panel chrome, so it
        wears the title band's colour, the resolved text colours, the divider
        and the UI scale.
        """
        chrome = self._chrome
        if chrome is None:
            return
        from ui.theme_contrast import build_tab_bar_css

        top_gap = max(0, int(getattr(chrome, "top_gap", 0) or 0))
        pane_css = (
            "QTabWidget { background: transparent; }"
            "QTabWidget::pane { border: none; background: transparent;"
            f" margin-top: {top_gap}px;"
            " }"
        )
        css = build_tab_bar_css(
            chrome,
            bar_selector="QTabBar",
            tab_selector="QTabBar::tab",
            pane_css=pane_css,
        )
        if getattr(tabs, "_panel_css", None) == css:
            return
        tabs._panel_css = css
        tabs.setStyleSheet(css)
        tabs.updateGeometry()

    def set_stack_spacing(self, spacing: float) -> None:
        """Retune the gap between stacked panels without a rebuild.

        The theme pass changes this with the UI scale; rebuilding the tree
        for it would re-parent every panel on each pass.
        """
        gap = max(0, int(spacing))
        self._stack_spacing = gap
        for container, _node in self._stacks:
            box = container.layout()
            if box is not None:
                box.setSpacing(gap)
                box.invalidate()
                box.activate()
            container.updateGeometry()
        for tabs, _node in self._tabs:
            tabs.updateGeometry()
        self._layout.invalidate()
        self.updateGeometry()

    # ── drag to rearrange ────────────────────────────────────────────────

    def set_drag_enabled(self, enabled: bool, *, remount=True) -> None:
        """Show (or hide) the grip strips and accept panel drops.

        Off by default: the grips are chrome the classic window never had,
        so a user who does not rearrange keeps exactly today's pixels.
        """
        enabled = bool(enabled)
        if enabled == self._drag_enabled:
            return
        self._drag_enabled = enabled
        self.setAcceptDrops(enabled)
        if not remount or (self._root is None and not self._mounted):
            # Nothing mounted yet: the caller is about to set a tree, and
            # mounting the *default* one here would ask the provider for
            # panels this host was never meant to own — the picker among
            # them, which would be pulled out of the main window.
            return
        self.set_tree(self.tree())

    def drag_enabled(self) -> bool:
        return self._drag_enabled

    def set_allow_tab_drops(self, enabled: bool, *, editing: bool = False) -> None:
        """In the workspace, stack only the panel under the pointer."""
        self._editing_workspace = editing
        self._allow_tab_drops = editing or bool(enabled)

    def set_allow_external_drops(self, enabled: bool) -> None:
        """Let main-window hosts adopt pages from the picker and other docks."""
        self._allow_external_drops = bool(enabled)

    def set_external_drop_filter(self, predicate) -> None:
        """Restrict which panels may be adopted from outside this host."""
        self._external_drop_filter = predicate

    def _park_frame(self, frame: PanelFrame) -> None:
        """Detach callbacks and defer reuse until Qt's native drag loop unwinds."""
        frame.hide()
        frame.take_panel()
        frame.setParent(None)
        off_language_change(frame.title_bar._retranslate)
        frame.title_bar.menu_requested.disconnect(self.menu_requested)
        self._drag_retired.append(frame)
        self._finish_retiring(bool(active_panel_qdrag()))

    def _finish_retiring(self, active):
        if active or not self._drag_retired:
            return
        # One spare per id in the current tree, never one per operation.
        spare = {f.panel_id for f in self._parked_frames}
        for frame in self._drag_retired:
            if frame.panel_id in spare or frame.panel_id not in self._tree.panels():
                frame.deleteLater()
            else:
                self._parked_frames.append(frame)
                spare.add(frame.panel_id)
        self._drag_retired.clear()

    def set_floating_panels(self, panel_ids, remount: bool = True) -> None:
        """Panels torn off into their own windows: mounted by someone else.

        The tree is left alone — it is what lets a floated panel dock back
        into the slot it came from. The source frame is parked, never deleted
        (see :meth:`_park_frame`).

        With *remount* off the caller is going to re-mount the column itself
        straight after (the float/dock paths all end in a refresh), so this
        only updates the parked frames and the floating set. Doing the
        re-mount here as well was one of the two full column rebuilds every
        single tear-off cost.
        """
        wanted = set(panel_ids or ())
        if wanted == self._floating:
            return
        self._floating = wanted
        for pid in self._floating:
            frame = self._frames.pop(pid, None)
            if frame is not None:
                self._park_frame(frame)
            # A panel that is now floating must not stay in the mounted
            # bookkeeping: the next re-mount would detach it again, and that
            # detach (setParent(None)) tears it straight out of the floating
            # window that just adopted it.
            widget = self._mounted.pop(pid, None)
            if widget is not None and widget.parent() is None:
                widget.hide()
            self._release_dock_view(pid)
        if remount:
            self.set_tree(self._tree)

    def hidden_panels(self) -> frozenset[str]:
        """Panels kept in the tree but intentionally not mounted here."""
        return frozenset(self._hidden)

    def set_hidden_panels(self, panel_ids, remount: bool = True) -> None:
        """Panels switched off or outside the module: kept, but not mounted.

        Like :meth:`set_floating_panels`, the tree is left alone so the
        panel's slot (its tab page, its position in a split) is preserved and
        a later re-enable restores it exactly where it was. The widget is
        detached from any container that the rebuild is about to delete, but
        never deleted itself: the provider still owns it and will hand the
        same object back when the panel is shown again.
        """
        wanted = set(panel_ids or ())
        if wanted == self._hidden:
            return
        self._hidden = wanted
        for pid in self._hidden:
            frame = self._frames.pop(pid, None)
            if frame is not None:
                self._park_frame(frame)
            widget = self._mounted.pop(pid, None)
            if widget is not None:
                try:
                    if self.isAncestorOf(widget):
                        # Still parented under a container this rebuild is
                        # going to deleteLater(). Take it out first, or the
                        # C++ widget dies with the old tree and the provider
                        # hands back a dangling wrapper on re-enable.
                        widget.hide()
                        widget.setParent(None)
                    elif widget.parent() is None:
                        widget.hide()
                except RuntimeError:
                    # Already-deleted C++ widget: nothing left to detach.
                    pass
            self._release_dock_view(pid)
            # A panel that is hidden through this API was not hidden by the
            # user. Clearing the intent lets _restore_hidden_intent reveal it
            # when it is re-enabled instead of remembering an old flag.
            self._hidden_intent.pop(pid, None)
        if remount:
            self.set_tree(self._tree)

    def frame_for(self, panel_id: str) -> PanelFrame | None:
        return self._frames.get(panel_id) if self._drag_enabled else None

    def _release_frames(self) -> None:
        """Hand every panel back and park the frames (never delete them).

        The panel's own visibility is remembered first: take_panel() detaches
        it with setParent(None), which hides it in passing, and the re-mount
        that follows has to know whether it was hidden on purpose.
        """
        for panel_id, frame in list(self._frames.items()):
            widget = frame.panel()
            if widget is not None:
                self._remember_hidden(panel_id, widget)
            self._park_frame(frame)
        self._frames.clear()

    def _drop_stale_frames(self) -> None:
        """Park frames whose panel is no longer in the mounted tree.

        A remount that dropped panels (tear-off, move to another host) leaves
        the old frame in ``_frames`` — hidden and parentless, so it is
        invisible, and ``_panel_box`` only uses a frame that actually holds a
        panel. Keeping the C++ object alive (instead of deleteLater) avoids
        PyQt wrapper recycling turning a live-looking frame into a freed
        pointer mid-drag.
        """
        for pid in list(self._frames):
            if pid in self._mounted:
                continue
            frame = self._frames.pop(pid, None)
            if frame is not None:
                self._park_frame(frame)

    def _panel_box(self, panel_id: str) -> QWidget | None:
        """What occupies the arrangement slot: the frame, or the panel."""
        frame = self._frames.get(panel_id)
        if frame is not None and frame.panel() is not None:
            return frame
        return self._mounted.get(panel_id)

    def _panel_lives_in_tabs(self, panel_id: str) -> bool:
        """Existing tab groups always accept another page in the center."""

        def walk(node) -> bool:
            if isinstance(node, Tabs):
                return panel_id in node.panels()
            if isinstance(node, Split):
                return any(walk(child) for child in node.children)
            return False

        return walk(self._tree)

    # ── tab header reorder ────────────────────────────────────────────────

    def _on_tab_moved(self, bar, from_index: int, to_index: int) -> None:
        """Remember an in-flight tab drag; committed when the button lifts.

        ``QTabBar.tabMoved`` fires on every crossing while the mouse is
        still down, so rebuilding the host there would cancel the gesture.
        """
        self._tab_pending.setdefault(bar, []).append((from_index, to_index))

    def eventFilter(self, obj, event):
        # Child destruction can deliver events after cyclic GC clears the
        # Python wrapper. Only input and tab paints require live host state.
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            for tabs, node in self._tabs:
                if obj is tabs.tabBar() and obj.tabAt(event.pos()) >= 0:
                    # Qt changes currentIndex *before* tabMoved. Freeze reads
                    # at the original page identity for this entire gesture.
                    self._tab_start[tabs] = self._canonical_tab_index(tabs, node, tabs.currentIndex())
                    self._tab_pending[obj] = []
                    break
        if kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.TabletRelease):
            if obj in self._split_handles:
                self.flush_pending_split_resize()
        if ((kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton)
                or kind in (QEvent.Type.UngrabMouse, QEvent.Type.WindowDeactivate)):
            if obj in self._tab_pending:
                self._commit_tab_reorder(obj)
        # Qt can re-show every page of a freshly mounted tab stack while it is
        # first laid out; the Paint filter runs before the widget paints, so
        # re-applying the current page here keeps every frame single-page.
        if kind == QEvent.Type.Paint and isinstance(obj, QTabWidget):
            current = obj.currentIndex()
            if any(not obj.widget(i).isHidden()
                   for i in range(obj.count()) if i != current):
                self._sync_tab_visibility()
        return super().eventFilter(obj, event)

    def _commit_tab_reorder(self, bar, from_index=None, to_index=None) -> None:
        """Reorder just the visible pages in one strip, not the entire dock."""
        moves = self._tab_pending.pop(bar, [])
        entry = next(((tabs, node) for tabs, node in self._tabs
                      if tabs.tabBar() is bar), None)
        if entry is None:
            return
        tabs, node = entry
        start = self._tab_start.pop(tabs, None)
        selected = tabs.currentIndex()
        if from_index is not None and to_index is not None:
            moves = [(from_index, to_index)]
            selected = None  # A programmatic move has not changed Qt's index.
        strip = rearrange.reorder_visible_pages(node, tabs._panel_pages, moves, selected=selected)
        if strip is node:
            if start is not None and self._canonical_tab_index(tabs, node, selected) != start:
                self._on_tab_current_changed(tabs, selected)
            return
        # Read live splitter proportions and the OTHER strips' active pages.
        moved = rearrange.replace_panels(self.tree(), node.panels(), strip)
        self.set_tree(moved)
        self.select_drop_page(strip.pages[strip.current][0])
        self.rearranged.emit(moved)

    def check_tab_hover(self, pos: QPoint) -> None:
        """Switch tab if pos hovers over a different tab header during drag."""
        for tabs, _node in self._tabs:
            if not self._box_is_mine(tabs) or not tabs.isVisibleTo(self):
                continue
            bar = tabs.tabBar()
            if bar is None or bar.isHidden() or not self._box_is_mine(bar):
                continue
            pos_in_bar = bar.mapFrom(self, pos)
            if bar.rect().contains(pos_in_bar):
                index = bar.tabAt(pos_in_bar)
                if 0 <= index < tabs.count() and index != tabs.currentIndex():
                    tabs.setCurrentIndex(index)

    @staticmethod
    def _is_deleted(obj) -> bool:
        """True when the C++ object behind *obj* is gone.

        Used as a defensive net around drag-time geometry walks: a race can
        leave a stale widget in ``_mounted``/``_frames`` (another drop's
        deferred surgery, a window torn down mid-drag) whose wrapper still
        exists. Calling a method on such an object is what turned into an
        access violation in ``drop_target_at``.
        """
        try:
            from PyQt6 import sip
            return bool(sip.isdeleted(obj))
        except Exception:
            return False

    def _box_is_mine(self, widget) -> bool:
        """True when *widget* is alive AND still a descendant of this host.

        Alive is not enough. QWidget::mapTo / mapFrom walk the
        ``parentWidget()`` chain until they reach the target widget and
        dereference the NULL they get instead when the chain never does —
        so a live panel that was handed to a floating window while this
        host still listed it turned a geometry read into a native access
        violation (three identical crashes in faulthandler.log, all in
        drop_target_at; sip.isdeleted() is helpless there because the
        widget is alive, it just lives somewhere else now). The paths that
        hand panels between windows are deferred and rebuilt on purpose;
        this check is the hard floor that makes any window between those
        steps safe instead of fatal, and lets a genuinely stale bookkeeping
        entry degrade to "no drop target" rather than a crash.
        """
        if widget is None:
            return False
        try:
            if self._is_deleted(widget) or self._is_deleted(self):
                return False
            node = widget
            while node is not None:
                if node is self:
                    return True
                node = node.parentWidget()
        except RuntimeError:
            return False
        return False

    def drop_target_at(self, pos: QPoint):
        """(panel_id, zone) under a host-local point, or None.

        Ties go to the smaller panel: a drop is meant for the thing you can
        see under the cursor, and panels never overlap except by nesting.
        """
        if self._is_deleted(self):
            return None
        # A point on a page's tab header means "merge the dragged panel into
        # that page" — more direct than switching to the page first and
        # aiming at its edge.
        for tabs, node in self._tabs:
            if not self._box_is_mine(tabs):
                continue
            bar = tabs.tabBar()
            if bar is None or bar.isHidden() or not self._box_is_mine(bar):
                continue
            bar_rect = QRect(bar.mapTo(self, QPoint(0, 0)), bar.size())
            if not bar_rect.contains(pos):
                continue
            index = bar.tabAt(bar.mapFrom(self, pos))
            pages = getattr(tabs, "_panel_pages", None) or node.pages
            if (isinstance(node, Tabs) and 0 <= index < len(pages)
                    and pages[index]):
                # The page's last panel may be the very panel being dragged
                # / floated right now (not mounted) — aim at a mounted panel
                # in that page, or skip the header entirely. Otherwise the
                # drop hint would dereference a None box.
                target_panel = None
                for panel_id in reversed(pages[index]):
                    if panel_id in self._mounted:
                        target_panel = panel_id
                        break
                if target_panel is not None:
                    return (target_panel, rearrange.MERGE_PAGE)
                continue
        found = None
        for panel_id in self._mounted:
            box = self._panel_box(panel_id)
            # isHidden() is NOT enough: a frame inside a non-current tab page
            # reports "not hidden" (only its ancestor page is hidden), so it
            # would steal drops aimed at the visible page and the panel would
            # get stuffed into a page the user cannot even see. isVisibleTo()
            # walks the explicit hidden flags up to this host and is correct
            # even for a host that is not shown yet.
            # _box_is_mine covers the rest: deleted, parentless, or a panel
            # already adopted by a floating window — mapTo() on any of those
            # is the native crash this loop must never reach.
            if (box is None or not self._box_is_mine(box)
                    or not box.isVisibleTo(self)):
                continue
            rect = box.rect()
            tl = box.mapTo(self, rect.topLeft())
            global_rect = QRect(tl, rect.size())
            if not global_rect.contains(pos):
                continue
            local = box.mapFrom(self, pos)
            content = getattr(box, "_panel", None)
            if content is not None and content.isVisibleTo(box):
                content_bottom = content.y() + content.height()
                if local.y() >= content_bottom:
                    zone = rearrange.BOTTOM
                else:
                    zone = rearrange.zone_at(
                        box.width(), max(1, content_bottom),
                        local.x(), local.y(),
                        allow_center=(self._allow_tab_drops
                                      or self._panel_lives_in_tabs(panel_id)))
            else:
                zone = rearrange.zone_at(
                    box.width(), box.height(),
                    local.x(), local.y(),
                    allow_center=(self._allow_tab_drops
                                  or self._panel_lives_in_tabs(panel_id)))
            if zone is None:
                continue
            area = box.width() * box.height()
            if found is None or area < found[0]:
                found = (area, panel_id, zone)
        if found is not None:
            return found[1], found[2]

        # Check if cursor is in the empty space of an active tab page (e.g. stretch below panels)
        for tabs, node in self._tabs:
            if not self._box_is_mine(tabs) or not tabs.isVisibleTo(self):
                continue
            bar = tabs.tabBar()
            if bar is None or not self._box_is_mine(bar):
                continue
            bar_bottom = bar.mapTo(self, QPoint(0, bar.height())).y()
            tabs_rect = QRect(tabs.mapTo(self, QPoint(0, 0)), tabs.size())
            if tabs_rect.contains(pos) and pos.y() >= bar_bottom:
                curr_idx = tabs.currentIndex()
                pages = getattr(tabs, "_panel_pages", None) or (node.pages if isinstance(node, Tabs) else ())
                if 0 <= curr_idx < len(pages):
                    page_pids = []
                    for pid in pages[curr_idx]:
                        if pid not in self._mounted:
                            continue
                        b = self._panel_box(pid)
                        if not self._box_is_mine(b):
                            continue
                        if b.isVisibleTo(self):
                            page_pids.append(pid)
                    if page_pids:
                        last_box = self._panel_box(page_pids[-1])
                        if not self._box_is_mine(last_box):
                            continue
                        last_bottom = last_box.mapTo(self, QPoint(0, last_box.height())).y()
                        if pos.y() >= last_bottom:
                            return (page_pids[-1], rearrange.BOTTOM)
                        first_box = self._panel_box(page_pids[0])
                        if not self._box_is_mine(first_box):
                            continue
                        first_top = first_box.mapTo(self, QPoint(0, 0)).y()
                        if pos.y() <= first_top:
                            return (page_pids[0], rearrange.TOP)
                        for i in range(len(page_pids) - 1):
                            bi = self._panel_box(page_pids[i])
                            bj = self._panel_box(page_pids[i + 1])
                            if not (self._box_is_mine(bi)
                                    and self._box_is_mine(bj)):
                                continue
                            b_bottom = bi.mapTo(self, QPoint(0, bi.height())).y()
                            b_next_top = bj.mapTo(self, QPoint(0, 0)).y()
                            if b_bottom <= pos.y() <= b_next_top:
                                return (page_pids[i], rearrange.BOTTOM)

        return None

    def show_drop_hint(self, pos: QPoint):
        """Highlight where a drop at *pos* would land; returns the target."""
        # Tab changes persist immediately. A library preview must be reversible
        # without rebuilding the layout or writing settings on cancellation.
        pending = active_library_drag()
        if pending is None:
            self.check_tab_hover(pos)
        target = self.drop_target_at(pos)
        if target is None:
            self.clear_drop_hint()
            return None
        box = self._panel_box(target[0])
        if not self._box_is_mine(box):
            self.clear_drop_hint()
            return None
        raw_zone = target[1]
        zone = raw_zone
        if zone == rearrange.MERGE_PAGE:
            # The whole panel is the landing zone; the page's header just
            # points at it.
            zone = rearrange.CENTER
        content = getattr(box, "_panel", None)
        effective_h = box.height()
        if content is not None and content.isVisibleTo(box):
            effective_h = max(1, content.y() + content.height())
        x, y, width, height = rearrange.drop_rect(box.width(), effective_h,
                                                  zone)
        if self._indicator is None:
            self._indicator = DropIndicator(self)
        rect = QRect(box.mapTo(self, QPoint(x, y)), QSize(width, height))
        if pending is not None and raw_zone == rearrange.MERGE_PAGE:
            # The destination page may still be hidden. Its last frame has
            # stale geometry, so highlight the tab the cursor is actually on.
            tabs = self.tab_widget_at(self.mapToGlobal(pos))
            if tabs is not None:
                bar = tabs.tabBar()
                index = bar.tabAt(bar.mapFrom(self, pos))
                if index >= 0:
                    rect = bar.tabRect(index).translated(bar.mapTo(self, QPoint()))
        self._indicator.show_drop(rect, zone=raw_zone)
        return target

    def clear_drop_hint(self) -> None:
        if self._indicator is not None:
            self._indicator.hide()

    def drop_hint_rect(self):
        """The highlighted rectangle, or None when nothing is highlighted."""
        if self._indicator is None or self._indicator.isHidden():
            return None
        return self._indicator.target_rect()

    def _owns_panel(self, panel_id: str) -> bool:
        """True when *panel_id* is one of this host's own mounted panels.

        A drop is only a re-arrangement *within* the host that owns the panel.
        The tree may legitimately name panels this host does not hold — a
        torn-off slot stays in the tree so the panel can find its way home —
        and Qt delivers a drop to the innermost widget under the cursor, which
        for a panel dragged over a floating window is that window's own inner
        host. Without this check that host ran ``move_panel`` on a panel it
        never mounted, adopted the widget into its own tree, and left the
        owning host still listing it: one panel with two homes, a bare grip
        and a phantom height in the column it left (the reported residue).
        Cross-window drops belong to the window layer, which routes them
        through ``panel_dropped_here``.
        """
        # A panel being dragged within this host is mounted; the tree alone is
        # not enough (it keeps the slots of floated panels).
        return panel_id in self._mounted

    def _can_accept_panel(self, panel_id: str) -> bool:
        return self._owns_panel(panel_id) or self._can_adopt_panel(panel_id)

    def _can_adopt_panel(self, panel_id: str, *, from_widget=None) -> bool:
        # Check ownership before asking a lazy provider to create a canvas.
        if not self._allow_external_drops or panel_id in self._floating:
            return False
        accept = self._external_drop_filter
        if callable(accept) and not accept(panel_id):
            return False
        widget = self._provider(panel_id)
        return widget is not None and (from_widget is None or widget is from_widget)

    @staticmethod
    def _parent_host(widget: QWidget) -> PanelHost | None:
        parent = widget.parentWidget()
        while parent is not None and not isinstance(parent, PanelHost):
            parent = parent.parentWidget()
        return parent

    def _landing_target_widget(self, panel_id: str) -> QWidget | None:
        """Resolve a visible widget representing *panel_id* after settlement."""
        if self._is_deleted(self):
            return None
        box = self._panel_box(panel_id)
        if box is not None and self._box_is_mine(box) and box.isVisibleTo(self):
            return box
        for tabs, node in self._tabs:
            if not self._box_is_mine(tabs) or not tabs.isVisibleTo(self):
                continue
            pages = getattr(tabs, "_panel_pages", None) or (
                node.pages if isinstance(node, Tabs) else ()
            )
            if any(panel_id in page for page in pages):
                return tabs
        return self if self.isVisible() else None

    def selected_tab_panels(self) -> set[str]:
        """Read the current page of every strip before a face change remounts it."""
        return {pid for tabs, _ in self._tabs if tabs.currentIndex() >= 0
                for pid in tabs._panel_pages[tabs.currentIndex()] if pid in self._mounted}

    def select_drop_page(self, panel_id: str) -> None:
        """Select a mounted page by panel id after a drop or a face change."""
        for tabs, _ in self._tabs:
            for index, page in enumerate(tabs._panel_pages):
                if panel_id in page:
                    tabs.setCurrentIndex(index)
                    return

    def trigger_landing_animation(self, panel_id: str, snapshot=None) -> None:
        """Defer a landing highlight/glide until after synchronous rearrange finishes."""
        from ui.panels.transitions import animate_panel_landing

        host_ref = weakref.ref(self)

        def _play() -> None:
            host = host_ref()
            if host is None or host._is_deleted(host):
                return
            target = host._landing_target_widget(panel_id)
            if target is not None:
                animate_panel_landing(target, start_snapshot=snapshot)

        QTimer.singleShot(0, _play)

    def apply_drop(self, panel_id: str, pos: QPoint) -> bool:
        """Move *panel_id* to whatever is under *pos*. True when it moved.

        The panel does not have to be mounted in this host yet: a picker page
        dragged out of the picker is offered by the window's provider, and
        the drop inserts it into this tree.
        """
        from ui.panels.transitions import capture_widget_snapshot

        if not self._can_accept_panel(panel_id):
            return False
        target = self.drop_target_at(pos)
        self.clear_drop_hint()
        if target is None:
            return False
        source_widget = self._panel_box(panel_id) or self._provider(panel_id)
        snapshot = capture_widget_snapshot(source_widget)
        target_panel, zone = target
        if zone == rearrange.MERGE_PAGE and target_panel == panel_id:
            for tabs, node in self._tabs:
                if not self._box_is_mine(tabs):
                    continue
                bar = tabs.tabBar()
                if (bar is not None and not bar.isHidden()
                        and self._box_is_mine(bar)):
                    pos_in_bar = bar.mapFrom(self, pos)
                    if bar.rect().contains(pos_in_bar):
                        idx = bar.tabAt(pos_in_bar)
                        pages = getattr(tabs, "_panel_pages", None) or (node.pages if isinstance(node, Tabs) else ())
                        if 0 <= idx < len(pages):
                            others = [p for p in pages[idx] if p != panel_id]
                            if others:
                                target_panel = others[-1]
        current = self.tree()
        moved = rearrange.drop_panels(current, (panel_id,), target_panel, zone,
                                      stack_column=not self._editing_workspace)
        if moved == current:
            return False
        if registry.is_lab_panel(panel_id) and not self._owns_panel(panel_id):
            # The column's rearranged handler immediately reconciles against
            # saved edge slots. Release the old slot only after a valid hit,
            # but before that refresh can claim the plane back for the edge.
            origin = self._parent_host(source_widget)
            if origin is not None:
                if (not origin._allow_external_drops or origin.window() is not self.window()
                        or origin.widget_for(panel_id) is not source_widget):
                    return False
                remaining = rearrange.remove_panels(origin.tree(), (panel_id,))
                origin.set_tree(remaining or Split(VERTICAL, ()))
        self.set_tree(moved)
        if zone == rearrange.MERGE_PAGE:
            self.select_drop_page(panel_id)
        self.rearranged.emit(moved)
        self.trigger_landing_animation(panel_id, snapshot=snapshot)
        return True

    # ── drag events ──────────────────────────────────────────────────────

    @staticmethod
    def _dragged_panel(event) -> str | None:
        data = event.mimeData()
        if data is None or not data.hasFormat(PANEL_MIME):
            return None
        return bytes(data.data(PANEL_MIME)).decode("utf-8", "ignore") or None

    def _host_drag_panel(self, event) -> str | None:
        if not self._drag_enabled:
            return None
        pid = self._dragged_panel(event)
        pending = active_library_drag()
        if pending is not None and (self not in pending.hosts or pid != pending.panel_id):
            return None
        if pending is not None and pending.member_source is not None and event.source() is not pending.member_source:
            return None
        if not registry.is_lab_panel(pid):
            return pid

        source = event.source()
        if pending is not None:
            # Only a card from this editor can introduce an unmounted plane.
            origin = pending.member_source or getattr(self.window(), "workspace_editor", None)
            if source is not None and source is not origin:
                return None
            return pid if self._can_adopt_panel(pid) else None
        return pid if self._accepts_lab_grip(pid, source) else None

    def _accepts_lab_grip(self, pid: str, source) -> bool:
        # A float and the main window can own different canvases with the
        # same ID. Neither a MIME payload nor an arbitrary same-window grip
        # identifies the canvas. Only a mounted grip can reorder a float.
        owner = self.window()
        if (not isinstance(source, PanelTitleBar) or self._is_deleted(source)
                or source.panel_id != pid or source.window() is not owner):
            return False
        if source is getattr(owner, "wheel_grip_bar", None):
            return not self._owns_panel(pid) and self._can_adopt_panel(pid)

        origin = self._parent_host(source)
        frame = origin.frame_for(pid) if origin is not None else None
        if frame is None or frame.title_bar is not source or frame.panel() is None:
            return False
        if origin is self:
            return True
        return (origin._allow_external_drops and not self._owns_panel(pid)
                and self._can_adopt_panel(pid, from_widget=frame.panel()))

    def dragEnterEvent(self, event):
        if self._is_deleted(self):
            event.ignore()
            return
        panel_id = self._host_drag_panel(event)
        if panel_id:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self._is_deleted(self):
            event.ignore()
            return
        panel_id = self._host_drag_panel(event)
        if panel_id is None:
            self.clear_drop_hint()
            event.ignore()
            return
        if self.show_drop_hint(event.position().toPoint()) is None:
            event.ignore()
        else:
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.clear_drop_hint()

    def dropEvent(self, event):
        if self._is_deleted(self):
            event.ignore()
            return
        panel_id = self._host_drag_panel(event)
        pending = active_library_drag()
        if panel_id is None:
            self.clear_drop_hint()
            event.ignore()
            return
        if pending is not None:
            self.clear_drop_hint()
            target = self.drop_target_at(event.position().toPoint())
            if target is None or self._provider(panel_id) is None or target[0] == panel_id:
                event.ignore()
                return
            pending.host_drop = (self, *target)
            event.acceptProposedAction()
            return
        if not self.apply_drop(panel_id, event.position().toPoint()):
            self.clear_drop_hint()
            event.ignore()
            return
        event.acceptProposedAction()

    # ── reading back ─────────────────────────────────────────────────────

    def layout_ids(self) -> tuple[str, ...]:
        """All slots, including hidden ones, without reading live splitter sizes."""
        return self._tree.panels()

    def tree(self):
        """The mounted tree, with each splitters current proportions."""
        return self._read(self._tree)

    def _read(self, node):
        if isinstance(node, Split):
            children = tuple(self._read(child) for child in node.children)
            sizes = node.sizes
            # Split proportions are owned by the tree and updated on user
            # splitter drags (_on_splitter_moved). Never scrape live
            # QSplitter.sizes() passively here: hidden (100px), narrowed
            # (min-width clamped), or child-hidden splitters report bogus
            # 50/50 or 100/0 pixel widths that would corrupt saved ratios.
            if sizes and len(sizes) == len(children):
                total = sum(sizes)
                if total > 0:
                    sizes = tuple(value / total for value in sizes)
            return Split(node.orientation, children, sizes, node.resizable,
                         node.spacing, node.margins)
        if isinstance(node, Tabs):
            tabs = self._matching_tabs(node)
            if tabs is not None:
                # Keep the pages: rebuilding from *items* alone would
                # break a page holding several panels into one tab each.
                real_idx = self._tab_start.get(tabs)
                if real_idx is None:
                    real_idx = self._canonical_tab_index(tabs, node, max(0, tabs.currentIndex()))
                return Tabs((), real_idx, node.pages)
        return node

    def dock_views(self) -> tuple[QWidget, ...]:
        """Live decorated pages, including hidden tabs but not stale drop sources."""
        # The next host can adopt a panel one event-loop turn before this
        # host loses its tree entry. Don't broadcast to both wrappers.
        return tuple(view for pid, view in self._dock_views.items()
                     if self._mounted.get(pid) is view and view.panel.parentWidget() is view)

    def widget_for(self, panel_id: str) -> QWidget | None:
        """Return the provider's live widget, not its optional presentation."""
        widget = self._mounted.get(panel_id)
        if widget is not None and widget is self._dock_views.get(panel_id):
            return widget.panel
        return widget

    def mounted_panels(self) -> tuple[str, ...]:
        return tuple(self._mounted)


from core import perf_trace as _perf
if _perf.ENABLED:
    _perf.instrument(PanelHost, "_set_tree")
