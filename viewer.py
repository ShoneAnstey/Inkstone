"""Main application window: tab host, toolbar, and signature actions.

Each open PDF lives in its own DocumentTab. The toolbar actions operate on the
currently active tab.
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence, QPixmap
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
)

import config
from document_tab import DocumentTab, PasswordCancelled
from markdown_document import MARKDOWN_EXTENSIONS, MARKDOWN_GLOBS
from sidebar import Sidebar
from signature_processing import prepare_signature
from start_page import StartPage
from text_item import TextItem
from version import build_metadata, version_string

IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.bmp)"
PDF_FILTER = "PDF files (*.pdf)"
OPEN_FILTER = f"Documents (*.pdf {MARKDOWN_GLOBS});;{PDF_FILTER};;Markdown ({MARKDOWN_GLOBS})"
# What the open dialog and drag-and-drop accept.
OPENABLE_EXTENSIONS = (".pdf", *MARKDOWN_EXTENSIONS)

# A compact dark theme for the app chrome. PDF pages keep their own (usually
# white) background; only the surrounding UI is darkened.
_DARK_STYLESHEET = """
QWidget { background-color: #24272D; color: #E6E9EE; }
QMenuBar, QMenu { background-color: #24272D; color: #E6E9EE; }
QMenuBar::item:selected, QMenu::item:selected { background-color: #2F5FB3; }
QToolBar { background-color: #2B2F36; border: none; spacing: 2px; }
QToolBar::separator { background: #3B414B; width: 1px; margin: 5px 6px; }
QToolButton { background-color: transparent; color: #E6E9EE; padding: 4px 6px; border-radius: 4px; }
QToolButton:hover { background-color: #373E49; }
QToolButton:disabled { color: #6F7783; }
QTabWidget::pane { border: none; border-top: 1px solid #3B414B; }
QTabBar { background: #24272D; }
QToolBar QLabel, QStatusBar QLabel { background: transparent; }
QTabBar::tab { background: #24272D; color: #AAB3C0; padding: 6px 12px; border: none;
               border-bottom: 2px solid transparent; margin-right: 2px; }
QTabBar::tab:selected { background: #2B2F36; color: #FFFFFF; border-bottom: 2px solid #60A5FA; }
QTabBar::tab:disabled { color: #5E6672; }
QListWidget, QTreeWidget { background-color: #202329; color: #E6E9EE; border: none; }
QTreeWidget::item:selected { background-color: #233B57; color: #FFFFFF; }
QLineEdit { background-color: #202329; color: #E6E9EE; border: 1px solid #3B414B; border-radius: 4px; }
QLineEdit:focus { border-color: #60A5FA; }
QPushButton { background-color: #373E49; color: #E6E9EE; padding: 5px 12px; border-radius: 4px; }
QPushButton:hover { background-color: #2F5FB3; }
QStatusBar { background-color: #2B2F36; color: #AAB3C0; }
QSplitter::handle { background: #3B414B; }
QScrollBar:vertical { background: #24272D; width: 12px; }
QScrollBar:horizontal { background: #24272D; height: 12px; }
QScrollBar::handle { background: #4A515C; border-radius: 5px; min-height: 24px; min-width: 24px; margin: 2px; }
QScrollBar::handle:hover { background: #5B6370; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
"""

SIGNATURE_INSTRUCTIONS = (
    "How to set up your signature:\n"
    "\n"
    "  1. Sign your name on a clean, blank piece of paper.\n"
    "  2. Take a photo with your phone in good light.\n"
    "  3. Transfer the photo to this computer (email, AirDrop, USB \u2014 any way).\n"
    "  4. Click \u201cChoose image\u2026\u201d below and pick that photo.\n"
    "\n"
    "Inkstone removes the paper background automatically, so the signature can be\n"
    "dropped onto a PDF page as if signed directly on the document."
)


class SignatureSetupDialog(QDialog):
    """Walks the user through capturing and importing a signature photo."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setWindowTitle("Signature setup")
        self.setModal(True)
        self.resize(520, 360)

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel(SIGNATURE_INSTRUCTIONS))

        self._status = QLabel(self)
        self._status.setWordWrap(True)
        layout.addWidget(self._status)

        self._preview = QLabel(self)
        self._preview.setAlignment(Qt.AlignCenter)
        self._preview.setMinimumHeight(120)
        layout.addWidget(self._preview, 1)

        choose = QPushButton("Choose image\u2026", self)
        choose.clicked.connect(self._choose_image)
        layout.addWidget(choose)

        remove = QPushButton("Remove signature", self)
        remove.setToolTip("Forget the stored signature and delete the cached image")
        remove.clicked.connect(self._remove_signature)
        layout.addWidget(remove)

        buttons = QDialogButtonBox(QDialogButtonBox.Close, parent=self)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._refresh_preview()

    def _refresh_preview(self) -> None:
        path = config.get_signature_path()
        if path and os.path.exists(path):
            pix = QPixmap(path)
            if not pix.isNull():
                self._preview.setPixmap(
                    pix.scaled(
                        420,
                        140,
                        Qt.KeepAspectRatio,
                        Qt.SmoothTransformation,
                    )
                )
                self._status.setText(f"Current signature: {path}")
                return
        self._preview.clear()
        self._status.setText("No signature set yet.")

    def _choose_image(self) -> None:
        start_dir = (
            os.path.dirname(config.get_signature_path() or "")
            or os.path.expanduser("~")
        )
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose signature image", start_dir, IMAGE_FILTER
        )
        if not path:
            return
        if QPixmap(path).isNull():
            QMessageBox.warning(self, "Invalid image", "That file isn't a readable image.")
            return
        try:
            prepared = os.path.join(config.cache_dir(), "signature.png")
            prepare_signature(path, prepared)
        except ValueError as exc:
            QMessageBox.warning(self, "Couldn't prepare signature", str(exc))
            return
        config.set_signature_path(prepared)
        self._refresh_preview()

    def _remove_signature(self) -> None:
        """Forget the stored signature; delete the cached copy if we made it."""
        path = config.get_signature_path()
        config.clear_signature_path()
        if path:
            try:
                # Only delete files inside our own cache dir -- never a file the
                # user picked directly from their disk.
                cache = os.path.abspath(config.cache_dir())
                if os.path.dirname(os.path.abspath(path)) == cache:
                    os.remove(path)
            except OSError:
                pass
        self._refresh_preview()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"Inkstone {version_string()}")
        self.resize(1000, 800)
        self.setAcceptDrops(True)

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # Navigation sidebar (thumbnails + outline) on the left, pages on the right.
        self.sidebar = Sidebar(self)
        self.sidebar.page_selected.connect(self._on_sidebar_page_selected)

        # Start page and the tab widget share the right pane; the stack shows
        # the start page whenever no document is open.
        self.start_page = StartPage(self)
        self.start_page.open_requested.connect(self.open_dialog)
        self.start_page.file_selected.connect(self.open_path)
        self._stack = QStackedWidget(self)
        self._stack.addWidget(self.start_page)
        self._stack.addWidget(self.tabs)

        splitter = QSplitter(Qt.Horizontal, self)
        splitter.addWidget(self.sidebar)
        splitter.addWidget(self._stack)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([220, 780])
        self._splitter = splitter
        self.setCentralWidget(splitter)

        self._build_actions()
        self._build_toolbar()
        self._build_zoom_bar()
        self._build_menus()
        self._apply_theme(config.get_dark_mode())
        self.sidebar.setVisible(config.get_sidebar_visible())
        self._refresh_recent_ui()
        self._update_start_page()
        self._update_status()

        geometry = config.get_window_geometry()
        if geometry is not None:
            self.restoreGeometry(geometry)

    # ----- current tab helper ------------------------------------------------
    def current_tab(self) -> DocumentTab | None:
        widget = self.tabs.currentWidget()
        return widget if isinstance(widget, DocumentTab) else None

    # ----- UI construction ---------------------------------------------------
    def _build_actions(self) -> None:
        self.act_open = QAction("Open", self)
        self.act_open.setShortcut(QKeySequence.Open)
        self.act_open.triggered.connect(self.open_dialog)

        self.act_close_tab = QAction("Close Tab", self)
        self.act_close_tab.setShortcut(QKeySequence(Qt.CTRL | Qt.Key_W))
        self.act_close_tab.triggered.connect(
            lambda: self.close_tab(self.tabs.currentIndex())
        )
        self.addAction(self.act_close_tab)

        self.act_prev = QAction("Previous", self)
        self.act_prev.setShortcut(QKeySequence(Qt.Key_PageUp))
        self.act_prev.triggered.connect(lambda: self._on_tab(lambda t: t.prev_page()))

        self.act_next = QAction("Next", self)
        self.act_next.setShortcut(QKeySequence(Qt.Key_PageDown))
        self.act_next.triggered.connect(lambda: self._on_tab(lambda t: t.next_page()))

        self.act_zoom_in = QAction("Zoom In", self)
        self.act_zoom_in.setShortcut(QKeySequence.ZoomIn)
        self.act_zoom_in.triggered.connect(lambda: self._on_tab(lambda t: t.zoom_in()))

        self.act_zoom_out = QAction("Zoom Out", self)
        self.act_zoom_out.setShortcut(QKeySequence.ZoomOut)
        self.act_zoom_out.triggered.connect(lambda: self._on_tab(lambda t: t.zoom_out()))

        self.act_fit = QAction("Fit Width", self)
        self.act_fit.setShortcut(QKeySequence(Qt.CTRL | Qt.Key_0))
        self.act_fit.triggered.connect(lambda: self._on_tab(lambda t: t.fit_width()))

        self.act_actual_size = QAction("100%", self)
        self.act_actual_size.setShortcut(QKeySequence(Qt.CTRL | Qt.Key_1))
        self.act_actual_size.triggered.connect(
            lambda: self._on_tab(lambda t: t.zoom_actual())
        )

        self.act_fit_page = QAction("Fit Page", self)
        self.act_fit_page.setShortcut(QKeySequence(Qt.CTRL | Qt.Key_2))
        self.act_fit_page.triggered.connect(
            lambda: self._on_tab(lambda t: t.fit_page())
        )

        self.act_set_sig = QAction("Signature setup...", self)
        self.act_set_sig.triggered.connect(self.open_signature_setup)

        self.act_add_sig = QAction("Place signature on page", self)
        self.act_add_sig.triggered.connect(self.add_signature)

        self.act_rotate_sig_cw = QAction("Rotate signature 90° clockwise", self)
        self.act_rotate_sig_cw.setShortcut(QKeySequence(Qt.Key_R))
        self.act_rotate_sig_cw.triggered.connect(lambda: self.rotate_signature(90))
        self.addAction(self.act_rotate_sig_cw)

        self.act_rotate_sig_ccw = QAction(
            "Rotate signature 90° counter-clockwise", self
        )
        self.act_rotate_sig_ccw.setShortcut(QKeySequence(Qt.SHIFT | Qt.Key_R))
        self.act_rotate_sig_ccw.triggered.connect(lambda: self.rotate_signature(-90))
        self.addAction(self.act_rotate_sig_ccw)

        self.act_add_text = QAction("Add text / Typewriter", self)
        self.act_add_text.setShortcut(QKeySequence(Qt.CTRL | Qt.Key_T))
        self.act_add_text.triggered.connect(self.add_text_annotation)
        self.addAction(self.act_add_text)

        self.act_add_highlight = QAction("Highlight", self)
        self.act_add_highlight.setShortcut(QKeySequence("Ctrl+H"))
        self.act_add_highlight.triggered.connect(self.add_highlight_annotation)
        self.addAction(self.act_add_highlight)

        self.act_undo = QAction("Undo", self)
        self.act_undo.setShortcut(QKeySequence.StandardKey.Undo)
        self.act_undo.triggered.connect(self.undo_annotation)
        self.addAction(self.act_undo)

        self.act_append_pdf = QAction("Append PDF...", self)
        self.act_append_pdf.triggered.connect(self.append_pdf_dialog)

        self.act_save = QAction("Save", self)
        self.act_save.setShortcut(QKeySequence.Save)
        self.act_save.triggered.connect(self.save_document)
        # Enabled only while the active document has unsaved changes.
        self.act_save.setEnabled(False)

        self.act_save_as = QAction("Save As...", self)
        self.act_save_as.setShortcut(QKeySequence(Qt.CTRL | Qt.SHIFT | Qt.Key_S))
        self.act_save_as.triggered.connect(self.save_as_dialog)

        self.act_find = QAction("Find", self)
        self.act_find.setShortcut(QKeySequence.Find)
        self.act_find.triggered.connect(self.show_find)

        self.act_print = QAction("Print", self)
        self.act_print.setShortcut(QKeySequence.Print)
        self.act_print.triggered.connect(self.print_document)

        self.act_toggle_sidebar = QAction("Show Sidebar", self)
        self.act_toggle_sidebar.setCheckable(True)
        self.act_toggle_sidebar.setChecked(config.get_sidebar_visible())
        self.act_toggle_sidebar.setShortcut(QKeySequence(Qt.Key_F9))
        self.act_toggle_sidebar.triggered.connect(self.toggle_sidebar)
        self.addAction(self.act_toggle_sidebar)

        self.act_dark_mode = QAction("Dark Mode", self)
        self.act_dark_mode.setCheckable(True)
        self.act_dark_mode.setChecked(config.get_dark_mode())
        self.act_dark_mode.triggered.connect(self.toggle_dark_mode)

        self.act_about = QAction("About Inkstone", self)
        self.act_about.triggered.connect(self.show_about)

    def _build_menus(self) -> None:
        file_menu = self.menuBar().addMenu("File")
        file_menu.addAction(self.act_open)

        self.menu_recent = file_menu.addMenu("Open Recent")
        # Populated by _refresh_recent_ui() once the start page also exists.

        file_menu.addSeparator()
        file_menu.addAction(self.act_save)
        file_menu.addAction(self.act_save_as)
        file_menu.addAction(self.act_append_pdf)
        file_menu.addAction(self.act_print)
        file_menu.addSeparator()
        file_menu.addAction(self.act_close_tab)

        view_menu = self.menuBar().addMenu("View")
        view_menu.addAction(self.act_zoom_in)
        view_menu.addAction(self.act_zoom_out)
        view_menu.addAction(self.act_actual_size)
        view_menu.addAction(self.act_fit)
        view_menu.addAction(self.act_fit_page)
        view_menu.addSeparator()
        view_menu.addAction(self.act_toggle_sidebar)
        view_menu.addAction(self.act_dark_mode)

        help_menu = self.menuBar().addMenu("Help")
        help_menu.addAction(self.act_about)

    def _update_start_page(self) -> None:
        """Show the start page when no document is open, the tabs otherwise."""
        if self.tabs.count() == 0:
            self._stack.setCurrentWidget(self.start_page)
        else:
            self._stack.setCurrentWidget(self.tabs)

    def _refresh_recent_ui(self) -> None:
        """Rebuild every recents surface (menu + start page) from one pruned read.

        The single entry point for recents changes, so the menu and the start
        page can never disagree about what the list contains.
        """
        existing = config.get_existing_recent_files()
        self._populate_recent_menu(existing)
        self.start_page.refresh(existing)

    def _populate_recent_menu(self, existing: list[str]) -> None:
        self.menu_recent.clear()
        if not existing:
            empty = self.menu_recent.addAction("No recent files")
            empty.setEnabled(False)
            return

        for path in existing:
            # Use a default arg to bind the path
            action = self.menu_recent.addAction(os.path.basename(path))
            action.setToolTip(path)
            action.triggered.connect(lambda checked=False, p=path: self.open_path(p))

        self.menu_recent.addSeparator()
        clear = self.menu_recent.addAction("Clear Recent Files")
        clear.triggered.connect(self._clear_recent_files)

    def _clear_recent_files(self) -> None:
        config.clear_recent_files()
        self._refresh_recent_ui()

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Main", self)
        toolbar.setMovable(False)
        # Show labels under each button so the new actions are discoverable for
        # users who don't know the keyboard shortcuts.
        toolbar.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.addToolBar(toolbar)

        toolbar.addAction(self.act_open)
        toolbar.addSeparator()
        toolbar.addAction(self.act_prev)
        toolbar.addAction(self.act_next)
        toolbar.addSeparator()
        toolbar.addAction(self.act_zoom_out)
        toolbar.addAction(self.act_zoom_in)
        toolbar.addAction(self.act_fit)
        toolbar.addAction(self.act_fit_page)
        toolbar.addSeparator()
        toolbar.addAction(self.act_find)
        toolbar.addAction(self.act_print)
        toolbar.addSeparator()

        toolbar.addAction(self.act_add_text)
        toolbar.addAction(self.act_add_highlight)
        toolbar.addSeparator()

        # Single Signature dropdown replaces the old Set/Add/Sign buttons whose
        # names were too similar to tell apart at a glance.
        sig_menu = QMenu(self)
        sig_menu.addAction(self.act_set_sig)
        sig_menu.addAction(self.act_add_sig)
        sig_menu.addSeparator()
        sig_menu.addAction(self.act_rotate_sig_cw)
        sig_menu.addAction(self.act_rotate_sig_ccw)
        self._sig_menu = sig_menu

        sig_button = QToolButton(self)
        sig_button.setText("Signature")
        sig_button.setToolTip("Set up, place, or rotate your signature")
        sig_button.setPopupMode(QToolButton.InstantPopup)
        sig_button.setMenu(sig_menu)
        toolbar.addWidget(sig_button)

        toolbar.addAction(self.act_save)
        toolbar.addAction(self.act_save_as)

        # Apply tooltips that include the shortcut hint, e.g. "Find (Ctrl+F)".
        for action in (
            self.act_open, self.act_prev, self.act_next,
            self.act_zoom_out, self.act_zoom_in,
            self.act_fit, self.act_fit_page, self.act_actual_size,
            self.act_find, self.act_print,
            self.act_add_text, self.act_add_highlight,
            self.act_set_sig, self.act_add_sig,
            self.act_rotate_sig_cw, self.act_rotate_sig_ccw,
            self.act_save, self.act_save_as,
        ):
            shortcut = action.shortcut().toString()
            label = action.text().replace("&&", "&").replace("...", "")
            action.setToolTip(f"{label} ({shortcut})" if shortcut else label)

    def _build_zoom_bar(self) -> None:
        """Bottom-left zoom controls and page jump (Adobe-style).

        A toolbar rather than status-bar widgets: QStatusBar hides non-permanent
        widgets whenever a temporary showMessage() is displayed, and the app
        shows such messages after most actions.
        """
        bar = QToolBar("Zoom", self)
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.addToolBar(Qt.BottomToolBarArea, bar)

        def small_button(text: str, action: QAction) -> QToolButton:
            # A compact stand-in for the action (its own text is too wide here).
            btn = QToolButton(self)
            btn.setText(text)
            btn.setToolTip(action.toolTip())
            btn.clicked.connect(action.trigger)
            return btn

        self.zoom_edit = QLineEdit(self)
        self.zoom_edit.setFixedWidth(56)
        self.zoom_edit.setAlignment(Qt.AlignCenter)
        self.zoom_edit.setToolTip("Zoom — type a percent and press Enter")
        self.zoom_edit.returnPressed.connect(self._on_zoom_edited)

        self.page_edit = QLineEdit(self)
        self.page_edit.setFixedWidth(44)
        self.page_edit.setAlignment(Qt.AlignCenter)
        self.page_edit.setToolTip("Page — type a number and press Enter to jump")
        self.page_edit.returnPressed.connect(self._on_page_edited)
        self.page_count_label = QLabel("/ 0", self)

        btn_zoom_out = small_button("−", self.act_zoom_out)
        btn_zoom_in = small_button("+", self.act_zoom_in)

        bar.addWidget(btn_zoom_out)
        bar.addWidget(self.zoom_edit)
        bar.addWidget(btn_zoom_in)
        bar.addSeparator()
        bar.addAction(self.act_fit)
        bar.addAction(self.act_fit_page)
        bar.addAction(self.act_actual_size)
        bar.addSeparator()
        bar.addWidget(QLabel(" Page ", self))
        bar.addWidget(self.page_edit)
        bar.addWidget(self.page_count_label)

        # Input widgets that only make sense with a document open. The action
        # buttons stay enabled and no-op like their toolbar twins.
        self._doc_widgets = [btn_zoom_out, self.zoom_edit, btn_zoom_in, self.page_edit]

        self.status_label = QLabel("No document")
        self.statusBar().addPermanentWidget(self.status_label)

    def _on_zoom_edited(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        # Accept comma decimals ("62,5") — float() only takes a dot.
        text = self.zoom_edit.text().strip().rstrip("%").strip().replace(",", ".")
        try:
            percent = float(text)
        except ValueError:
            percent = 0.0
        if percent > 0:
            tab.set_zoom_percent(percent)
        # Hand focus back to the document and normalise the box: clamped or
        # invalid input may not change the zoom, so `changed` may never fire.
        self.zoom_edit.setModified(False)
        tab.view.setFocus()
        self._update_status()

    def _on_page_edited(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        try:
            page = int(self.page_edit.text().strip())
        except ValueError:
            page = 0
        if page >= 1:
            tab.goto_page(min(page, tab.doc.page_count) - 1)
        self.page_edit.setModified(False)
        tab.view.setFocus()
        self._update_status()

    def _on_tab(self, fn) -> None:
        tab = self.current_tab()
        if tab is not None:
            fn(tab)

    # ----- document handling -------------------------------------------------
    def open_dialog(self) -> None:
        start_dir = config.get_last_dir() or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(self, "Open", start_dir, OPEN_FILTER)
        if path:
            self.open_path(path)

    def open_paths(self, paths: list[str]) -> None:
        """Open each PDF in its own tab (a file that is already open is focused)."""
        for path in paths:
            self.open_path(path)

    def bring_to_front(self) -> None:
        """Surface the window, e.g. when another launch hands its files over."""
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def open_path(self, path: str) -> None:
        # Normalise so the same file via different spellings (relative path,
        # drag-drop URL, recent entry) maps to one tab.
        path = os.path.abspath(path)
        # If the file is already open, just focus its tab.
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if isinstance(widget, DocumentTab) and widget.path == path:
                self.tabs.setCurrentIndex(i)
                return
        try:
            tab = DocumentTab(path, dialog_parent=self)
        except PasswordCancelled:
            return
        except Exception as exc:  # noqa: BLE001 - surface any load error
            QMessageBox.critical(
                self, "Open failed", f"Could not open {os.path.basename(path)}:\n{exc}"
            )
            # A recent entry whose file vanished is dead weight — drop it
            # everywhere rather than keep offering it.
            if not os.path.exists(path):
                config.remove_recent_file(path)
                self._refresh_recent_ui()
            return
        tab.changed.connect(self._update_status)
        tab.structure_changed.connect(self._refresh_sidebar)
        tab.changed.connect(self._sync_sidebar_highlight)
        tab.path_changed.connect(lambda new_path, t=tab: self._on_tab_path_changed(t, new_path))
        config.set_last_dir(os.path.dirname(path))
        config.add_recent_file(path)
        self._refresh_recent_ui()
        index = self.tabs.addTab(tab, tab.title)
        self.tabs.setTabToolTip(index, path)
        # Making the new tab current fires currentChanged -> _on_tab_changed,
        # which updates the status bar and rebuilds the sidebar exactly once.
        self.tabs.setCurrentIndex(index)

    def _on_tab_path_changed(self, tab: DocumentTab, path: str) -> None:
        """A tab now shows a different file (a Markdown tab saved as a PDF)."""
        index = self.tabs.indexOf(tab)
        if index >= 0:
            self.tabs.setTabToolTip(index, path)
        config.set_last_dir(os.path.dirname(path))
        config.add_recent_file(path)
        self._refresh_recent_ui()
        self._update_status()

    def close_tab(self, index: int) -> None:
        if index < 0:
            return
        widget = self.tabs.widget(index)
        if isinstance(widget, DocumentTab):
            if not widget.confirm_close(config.get_signature_path()):
                return
            widget.close_document()
        self.tabs.removeTab(index)
        if widget is not None:
            widget.deleteLater()
        self._update_status()

    # ----- signature ---------------------------------------------------------
    def open_signature_setup(self) -> None:
        """Open the signature setup dialog (instructions + image picker)."""
        dialog = SignatureSetupDialog(self)
        dialog.exec()

    def add_signature(self) -> None:
        tab = self.current_tab()
        if tab is None:
            QMessageBox.information(self, "No document", "Open a PDF first.")
            return
        sig_path = config.get_signature_path()
        if not sig_path or not os.path.exists(sig_path):
            QMessageBox.information(
                self,
                "No signature set",
                "Open 'Signature ▾ → Signature setup...' to choose your signature image first.",
            )
            return
        if tab.add_signature(sig_path):
            self.statusBar().showMessage(
                "Drag to position, drag the corner to resize, press R to rotate, then Save (Ctrl+S).",
                6000,
            )

    def add_text_annotation(self) -> None:
        tab = self.current_tab()
        if tab is None:
            QMessageBox.information(self, "No document", "Open a PDF first.")
            return
        if tab.add_text():
            self.statusBar().showMessage(
                "Type your text, drag to position, then Save (Ctrl+S).",
                5000,
            )

    def add_highlight_annotation(self) -> None:
        tab = self.current_tab()
        if tab is None:
            QMessageBox.information(self, "No document", "Open a PDF first.")
            return
        if tab.add_highlight():
            self.statusBar().showMessage(
                "Drag over the text, drag the corner to resize, Delete to remove, then Save (Ctrl+S).",
                6000,
            )

    def undo_annotation(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        # If the user is editing inside a text box, Ctrl+Z must undo typing in
        # that box, not remove the most recently placed annotation.
        focus_item = tab.scene.focusItem()
        if isinstance(focus_item, TextItem):
            focus_item.document().undo()
            return
        if tab.undo_annotation():
            self.statusBar().showMessage("Annotation undone.", 3000)
        else:
            self.statusBar().showMessage("Nothing to undo.", 3000)

    def append_pdf_dialog(self) -> None:
        tab = self.current_tab()
        if tab is None:
            QMessageBox.information(self, "No document", "Open a PDF first.")
            return
        start_dir = config.get_last_dir() or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(
            self, "Append PDF to end of document", start_dir, PDF_FILTER
        )
        if not path:
            return
        if tab.append_pdf(path):
            self.statusBar().showMessage(
                f"Appended {os.path.basename(path)} — save to keep it (Ctrl+S).", 5000
            )

    def rotate_signature(self, delta_deg: int) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        if not tab.rotate_signature(delta_deg):
            self.statusBar().showMessage(
                "Place a signature first (Signature ▾ → Place signature on page).",
                4000,
            )

    def save_document(self) -> None:
        """Save the active document's unsaved changes over its own file."""
        tab = self.current_tab()
        if tab is None:
            return
        if not tab.modified:
            self.statusBar().showMessage("No changes to save.", 3000)
            return
        if tab.save(config.get_signature_path()):
            self.statusBar().showMessage(f"Saved {tab.title}.", 4000)
        self._update_status()

    def save_as_dialog(self) -> None:
        tab = self.current_tab()
        if tab is None:
            QMessageBox.information(self, "No document", "Open a PDF first.")
            return
        start_dir = config.get_last_dir() or os.path.expanduser("~")
        suggested = os.path.join(start_dir, tab.title)
        target, _ = QFileDialog.getSaveFileName(
            self, "Save PDF As", suggested, PDF_FILTER
        )
        if not target:
            return
        if not target.lower().endswith(".pdf"):
            target += ".pdf"
        if tab.save_as(target, config.get_signature_path()):
            config.set_last_dir(os.path.dirname(target))
            self.statusBar().showMessage(
                f"Saved {os.path.basename(target)}", 4000
            )

    def show_find(self) -> None:
        tab = self.current_tab()
        if tab is not None:
            tab.show_find_bar()

    def print_document(self) -> None:
        tab = self.current_tab()
        if tab is None:
            QMessageBox.information(self, "No document", "Open a PDF first.")
            return
        printer = QPrinter(QPrinter.HighResolution)
        dialog = QPrintDialog(printer, self)
        if dialog.exec() != QPrintDialog.Accepted:
            return
        tab.print_to(printer)
        self.statusBar().showMessage("Sent to printer.", 4000)

    # ----- status / lifecycle ------------------------------------------------
    def show_about(self) -> None:
        meta = build_metadata()
        commit = meta["commit"] or "development build"
        lines = [
            f"<b>Inkstone {version_string()}</b>",
            "A simple PDF reader with paper-photo signature stamping.",
            "",
            f"Commit: {commit}",
        ]
        if meta["date"]:
            lines.append(f"Built: {meta['date']}")
        lines.append("")
        lines.append("Released into the public domain (The Unlicense).")
        QMessageBox.about(self, "About Inkstone", "<br>".join(lines))

    def _update_status(self) -> None:
        tab = self.current_tab()
        if tab is not None:
            # Page and zoom already show in the bar at the bottom left.
            self.status_label.setText("")
            self.setWindowTitle(f"Inkstone {version_string()} — {tab.title}")
        else:
            self.status_label.setText("No document")
            self.setWindowTitle(f"Inkstone {version_string()}")
        self.act_save.setEnabled(tab is not None and tab.modified)
        self._update_tab_titles()
        self._update_zoom_page_widgets(tab)

    def _update_tab_titles(self) -> None:
        """Mark tabs that have unsaved changes with a leading dot."""
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if not isinstance(widget, DocumentTab):
                continue
            text = f"\u25cf {widget.title}" if widget.modified else widget.title
            if self.tabs.tabText(i) != text:
                self.tabs.setTabText(i, text)

    def _update_zoom_page_widgets(self, tab: DocumentTab | None) -> None:
        """Sync the zoom-bar controls with the active tab.

        Boxes the user has typed into (isModified — merely having focus doesn't
        block updates) are left alone so a render doesn't overwrite their input;
        setText resets the modified flag once the value is applied.
        """
        has_doc = tab is not None and tab.doc.is_open
        for widget in self._doc_widgets:
            widget.setEnabled(has_doc)
        if tab is None or not tab.doc.is_open:
            self.zoom_edit.clear()
            self.page_edit.clear()
            self.page_count_label.setText("/ 0")
            return
        if not self.zoom_edit.isModified():
            self.zoom_edit.setText(f"{int(round(tab.zoom * 100))}%")
        if not self.page_edit.isModified():
            self.page_edit.setText(str(tab.current_page + 1))
        self.page_count_label.setText(f"/ {tab.doc.page_count}")

    # ----- sidebar & theme ---------------------------------------------------
    def _on_tab_changed(self, _index: int = -1) -> None:
        """Refresh the status bar and rebuild the sidebar for the active tab."""
        self._update_start_page()
        self._update_status()
        self._refresh_sidebar()

    def _refresh_sidebar(self) -> None:
        tab = self.current_tab()
        if tab is None:
            self.sidebar.clear()
            return
        self.sidebar.load_document(tab.doc)
        self.sidebar.highlight_page(tab.current_page)

    def _sync_sidebar_highlight(self) -> None:
        tab = self.current_tab()
        if tab is not None:
            self.sidebar.highlight_page(tab.current_page)

    def _on_sidebar_page_selected(self, index: int) -> None:
        tab = self.current_tab()
        if tab is not None:
            tab.goto_page(index)

    def toggle_sidebar(self, checked: bool) -> None:
        self.sidebar.setVisible(checked)
        config.set_sidebar_visible(checked)

    def toggle_dark_mode(self, checked: bool) -> None:
        config.set_dark_mode(checked)
        self._apply_theme(checked)

    def _apply_theme(self, dark: bool) -> None:
        app = QApplication.instance()
        if not isinstance(app, QApplication):
            return
        app.setStyleSheet(_DARK_STYLESHEET if dark else "")
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if isinstance(widget, DocumentTab):
                widget.apply_theme(dark)
        self.sidebar.apply_theme(dark)
        # The stock base line under the tabs is near-white; the dark sheet draws its own.
        self.tabs.tabBar().setDrawBase(not dark)

    def closeEvent(self, event) -> None:
        # Offer to save each document that has unsaved changes.
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if isinstance(widget, DocumentTab) and widget.modified:
                self.tabs.setCurrentIndex(i)  # show which document is being asked about
                if not widget.confirm_close(config.get_signature_path()):
                    event.ignore()
                    return
        config.set_window_geometry(self.saveGeometry())
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if isinstance(widget, DocumentTab):
                widget.close_document()
        super().closeEvent(event)

    # ----- drag & drop -------------------------------------------------------
    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.toLocalFile().lower().endswith(OPENABLE_EXTENSIONS):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event) -> None:
        # Open every dropped PDF or Markdown file in its own tab.
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path.lower().endswith(OPENABLE_EXTENSIONS):
                self.open_path(path)
