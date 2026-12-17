"""Thin wrapper around PyMuPDF (fitz) for rendering and stamping a single PDF.

Keeps all PDF-specific logic out of the Qt UI code. Coordinates exposed to the UI
are in *rendered pixel* space at the current zoom; conversion to PDF points happens
here when stamping.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from typing import Literal

import fitz  # PyMuPDF
from PySide6.QtGui import QImage, QPixmap

from markdown_document import is_markdown_path, markdown_file_to_pdf_bytes


class PdfPasswordError(ValueError):
    """The PDF needs a password or the supplied password was rejected."""


def _open_pdf(source: str | bytes, password: str | None) -> fitz.Document:
    """Open a file or a save snapshot, returning only a usable document."""
    doc = fitz.open(stream=source, filetype="pdf") if isinstance(source, bytes) else fitz.open(source)
    try:
        # Check the lock only on a fresh handle. Querying needs_pass again
        # after authentication can invalidate the decryption key in MuPDF.
        if doc.is_encrypted:
            if password is None:
                raise PdfPasswordError("This PDF requires a password.")
            if not doc.authenticate(password):
                raise PdfPasswordError("Incorrect PDF password.")
        return doc
    except Exception:
        doc.close()
        raise


@dataclass
class PdfAnnotation:
    """A user-placed annotation to be stamped onto a page."""
    page_index: int
    rect_pixels: tuple[float, float, float, float]  # (x0, y0, x1, y1) local to target page at `zoom`
    type: Literal["image", "text", "highlight"]

    # Image properties
    image_path: str | None = None
    rotation: int = 0

    # Text properties
    text: str = ""


class PdfDocument:
    """Loads a PDF and renders / stamps pages.

    A page is rendered at ``zoom`` (1.0 == 72 dpi, the PDF's native unit). The same
    ``zoom`` is used to map a signature rectangle from screen pixels back to PDF
    points when stamping, so what you see is what gets saved.
    """

    def __init__(self) -> None:
        self._doc: fitz.Document | None = None
        # Reopen protected files and snapshots for this tab only.
        self._password: str | None = None
        self.path: str | None = None
        # Cache of rendered thumbnails keyed by (page_index, max_px). Rasterizing a
        # page is expensive, so the sidebar reuses these across tab switches.
        self._thumb_cache: dict[tuple[int, int], QImage] = {}
        # Bumped whenever the page set changes (e.g. a delete) so callers can tell
        # a cached view is stale without diffing the whole document.
        self._structure_version = 0
        # True while the in-memory document differs from the file on disk: pages
        # were rotated, deleted or appended and the result hasn't been saved.
        # Nothing touches the file until save() / save_with_annotations().
        self._modified = False
        # False when ``path`` isn't a PDF but a source Inkstone rendered into
        # one in memory (Markdown). Such a document can only be saved to a new
        # .pdf: writing over ``path`` would replace the user's text with PDF.
        self._saves_in_place = True

    # ----- lifecycle ---------------------------------------------------------
    def load(self, path: str, password: str | None = None) -> None:
        """Open a document, raising PdfPasswordError if a password is needed or incorrect."""
        # A failed or cancelled password prompt must leave any live tab intact.
        markdown = is_markdown_path(path)
        if markdown:
            doc = fitz.open(stream=markdown_file_to_pdf_bytes(path), filetype="pdf")
        else:
            doc = _open_pdf(path, password)
        self.close()
        self._doc = doc
        self._saves_in_place = not markdown
        if password is not None and doc.metadata.get("encryption"):
            self._password = password
        self.path = path

    def close(self) -> None:
        self._password = None
        if self._doc is not None:
            self._doc.close()
            self._doc = None
        self.path = None
        self._modified = False
        self._saves_in_place = True
        self._thumb_cache.clear()

    @property
    def is_open(self) -> bool:
        return self._doc is not None

    @property
    def password_protected(self) -> bool:
        """Whether opening this document required a password."""
        return self._password is not None

    @property
    def modified(self) -> bool:
        """True if page changes (rotate / delete / append) are waiting to be saved."""
        return self._modified

    @property
    def saves_in_place(self) -> bool:
        """False if the source isn't a PDF (e.g. Markdown): save to a new .pdf instead."""
        return self._saves_in_place

    @property
    def structure_version(self) -> int:
        """Increments each time the page set changes (used to invalidate caches)."""
        return self._structure_version

    @property
    def page_count(self) -> int:
        return self._doc.page_count if self._doc is not None else 0

    # ----- rendering ---------------------------------------------------------
    def render_page(self, index: int, zoom: float, dpr: float = 1.0) -> QPixmap:
        """Render page ``index`` to a QPixmap at the given zoom factor.

        ``dpr`` is the display's device-pixel ratio. The page is rasterized at
        ``zoom * dpr`` for crisp text on HiDPI screens, and the returned pixmap is
        tagged with that ratio so it still occupies ``zoom``-sized logical space.
        """
        if self._doc is None:
            raise RuntimeError("No document open")
        page = self._doc[index]
        scale = zoom * dpr
        matrix = fitz.Matrix(scale, scale)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        image = QImage(
            pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888
        )
        # Copy so the QImage owns its buffer (pix.samples is freed with pix).
        pixmap = QPixmap.fromImage(image.copy())
        pixmap.setDevicePixelRatio(dpr)
        return pixmap

    def page_size_points(self, index: int) -> tuple[float, float]:
        """Return (width, height) of the page in PDF points."""
        if self._doc is None:
            raise RuntimeError("No document open")
        rect = self._doc[index].rect
        return rect.width, rect.height

    def _apply_annotations_to_work(self, work: fitz.Document, annotations: list[PdfAnnotation], zoom: float) -> None:
        """Apply a list of annotations to the opened PyMuPDF document."""
        for ann in annotations:
            x0, y0, x1, y1 = ann.rect_pixels
            pdf_rect = fitz.Rect(x0 / zoom, y0 / zoom, x1 / zoom, y1 / zoom)

            if ann.type == "image":
                work[ann.page_index].insert_image(
                    pdf_rect,
                    filename=ann.image_path,
                    keep_proportion=True,
                    overlay=True,
                    rotate=ann.rotation,
                )
            elif ann.type == "highlight":
                # A real PDF highlight annotation: multiply-blended yellow that
                # stays legible over text and is recognised by other viewers.
                work[ann.page_index].add_highlight_annot(pdf_rect)
            elif ann.type == "text":
                # The on-screen TextItem uses a 16pt font in scene units, and scene
                # units map to PDF points via 1/zoom -- so the stamped font size must
                # be divided by zoom just like the rect for WYSIWYG sizing.
                font_size = 16.0 / zoom
                # insert_textbox handles text wrapping, but needs slightly more room than
                # Qt's tight bounding box to prevent it from rejecting the text.
                text_rect = pdf_rect + (-5, -5, 5, 5)
                rc = work[ann.page_index].insert_textbox(
                    text_rect,
                    ann.text,
                    fontsize=font_size,
                    fontname="helv",
                    color=(0, 0, 0),
                    align=0,
                )
                if rc < 0:
                    # If it STILL doesn't fit, use insert_text directly as a fallback
                    # so data is never silently dropped.
                    work[ann.page_index].insert_text(
                        (pdf_rect.x0, pdf_rect.y0 + font_size * 0.75),
                        ann.text,
                        fontsize=font_size,
                        fontname="helv",
                        color=(0, 0, 0),
                    )

    # ----- saving ------------------------------------------------------------
    def save(self) -> None:
        """Write pending page changes back to the file this document was opened from."""
        if self.path is None:
            raise RuntimeError("No document open")
        self.save_with_annotations(self.path, [], 1.0)

    def save_with_annotations(
        self,
        target_path: str,
        annotations: list[PdfAnnotation],
        zoom: float,
    ) -> None:
        """Write the document, with ``annotations`` stamped in, to ``target_path``.

        If ``target_path`` is the open document, the result is written to a
        temp file beside it and swapped in atomically, so a failure never
        leaves a half-written file. Any other target gets a copy and the open
        document stays as it is, pending changes included.
        """
        if self._doc is None or self.path is None:
            raise RuntimeError("No document open")

        target = os.path.abspath(target_path)
        is_open_doc = target == os.path.abspath(self.path)
        if not self._saves_in_place:
            if is_open_doc:
                raise ValueError(
                    f"{os.path.basename(self.path)} isn't a PDF and can't be "
                    "overwritten; save it as a new PDF instead"
                )
            # There is no PDF on disk to copy and append to: write the
            # rendered document out whole.
            self._save_rewritten(target, annotations, zoom, is_open_doc=False)
            return
        if self._modified or (annotations and self.password_protected and not self._doc.can_save_incrementally()):
            self._save_rewritten(target, annotations, zoom, is_open_doc)
            return
        if not annotations:
            self.copy_to(target)
            return

        # No page changes pending, so the file on disk is still the document:
        # append the annotations to a copy of it as an incremental update,
        # which is fast and leaves the existing bytes (and any digital
        # signatures over them) intact.
        target_save = target
        if is_open_doc:
            target_save = self._temp_beside(target)

        try:
            shutil.copyfile(self.path, target_save)
            with _open_pdf(target_save, self._password) as work:
                self._apply_annotations_to_work(work, annotations, zoom)
                work.save(
                    target_save,
                    incremental=True,
                    encryption=fitz.PDF_ENCRYPT_KEEP,
                )
        except Exception:
            if is_open_doc and os.path.exists(target_save):
                os.remove(target_save)
            raise

        if is_open_doc:
            self._swap_in(target_save, target, fallback=None)

    @staticmethod
    def _temp_beside(target: str) -> str:
        """An empty temp file in ``target``'s folder (same volume, so replace is atomic)."""
        fd, tmp_path = tempfile.mkstemp(suffix=".pdf", dir=os.path.dirname(target) or ".")
        os.close(fd)
        return tmp_path

    def _save_rewritten(
        self, target: str, annotations: list[PdfAnnotation], zoom: float, is_open_doc: bool
    ) -> None:
        """Full rewrite for page changes or when incremental saving is unavailable."""
        if self._doc is None:
            raise RuntimeError("No document open")
        # Snapshot the in-memory document and work on a copy of that: a failure
        # part-way (unreadable signature image, disk full) leaves the open
        # document exactly as it was, and the snapshot can restore it if the
        # final swap is refused.
        snapshot = self._doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP)
        tmp_path = self._temp_beside(target)
        try:
            with _open_pdf(snapshot, self._password) as work:
                self._apply_annotations_to_work(work, annotations, zoom)
                # garbage=4 drops the objects of deleted pages so the file shrinks.
                work.save(tmp_path, garbage=4, deflate=True, encryption=fitz.PDF_ENCRYPT_KEEP)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

        if is_open_doc:
            self._swap_in(tmp_path, target, fallback=snapshot)
            self._modified = False
        else:
            try:
                os.replace(tmp_path, target)
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)

    def _swap_in(self, tmp_path: str, target: str, fallback: bytes | None) -> None:
        """Replace ``target`` with ``tmp_path`` and reopen it as the live document.

        The live document has to be closed first: Windows refuses to replace
        a file that is open. If the replace is refused anyway (the file is
        read-only, or open in another program), the document is reopened as
        it was — from ``fallback`` when it had unsaved page changes, otherwise
        from the untouched file — and the error propagates.
        """
        if self._doc is None:
            raise RuntimeError("No document open")
        self._doc.close()
        self._doc = None
        try:
            os.replace(tmp_path, target)
        except Exception:
            self._doc = _open_pdf(fallback if fallback is not None else target, self._password)
            raise
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        self._doc = _open_pdf(target, self._password)
        self.path = target

    def copy_to(self, target_path: str) -> None:
        """Copy the currently-open file to ``target_path`` (no-op if same path)."""
        if self.path is None:
            raise RuntimeError("No document open")
        if os.path.abspath(target_path) == os.path.abspath(self.path):
            return
        if not self._saves_in_place:
            # The file on disk isn't the PDF; write the rendered one.
            self.save_with_annotations(target_path, [], 1.0)
            return
        shutil.copyfile(self.path, target_path)

    # ----- navigation: thumbnails + outline ----------------------------------
    def render_thumbnail(self, index: int, max_px: int = 160) -> QImage:
        """Render a small thumbnail of page ``index`` fitting within ``max_px``."""
        if self._doc is None:
            raise RuntimeError("No document open")
        cached = self._thumb_cache.get((index, max_px))
        if cached is not None:
            return cached
        page = self._doc[index]
        rect = page.rect
        longest = max(rect.width, rect.height) or 1.0
        scale = max_px / longest
        matrix = fitz.Matrix(scale, scale)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        image = QImage(
            pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888
        ).copy()
        self._thumb_cache[(index, max_px)] = image
        return image

    def cached_thumbnail(self, index: int, max_px: int = 160) -> QImage | None:
        """The thumbnail for page ``index`` if it has already been rendered."""
        return self._thumb_cache.get((index, max_px))

    def outline(self) -> list[tuple[int, str, int]]:
        """Return the table of contents as (level, title, page_index) rows.

        Page numbers from PyMuPDF's ``get_toc`` are 1-based; we convert to 0-based
        page indices and drop entries that don't point at a real page.
        """
        if self._doc is None:
            raise RuntimeError("No document open")
        rows: list[tuple[int, str, int]] = []
        for level, title, page in self._doc.get_toc():
            page_index = page - 1
            if 0 <= page_index < self._doc.page_count:
                rows.append((level, title, page_index))
        return rows

    # ----- page surgery ------------------------------------------------------
    def extract_pages(self, target_path: str, page_indices: list[int]) -> None:
        """Write a new PDF at ``target_path`` containing only ``page_indices``.

        The open document is never modified. Pages are written in the order given.
        """
        if self._doc is None or self.path is None:
            raise RuntimeError("No document open")
        if not page_indices:
            raise ValueError("No pages selected to extract")
        for idx in page_indices:
            if not (0 <= idx < self._doc.page_count):
                raise IndexError(f"Page {idx} out of range")
        if self.password_protected:
            # Selecting from an encrypted copy retains both original passwords.
            snapshot = self._doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP)
            with _open_pdf(snapshot, self._password) as out:
                out.select(page_indices)
                out.save(target_path, garbage=4, deflate=True, encryption=fitz.PDF_ENCRYPT_KEEP)
            return
        with fitz.open() as out:
            for idx in page_indices:
                out.insert_pdf(self._doc, from_page=idx, to_page=idx)
            out.save(target_path, garbage=4, deflate=True)

    def delete_page(self, index: int) -> None:
        """Delete page ``index``. The last remaining page cannot be deleted.

        Like every page change this happens in memory: the file on disk is
        only rewritten by save().
        """
        if self._doc is None or self.path is None:
            raise RuntimeError("No document open")
        if not (0 <= index < self._doc.page_count):
            raise IndexError(f"Page {index} out of range")
        if self._doc.page_count <= 1:
            raise ValueError("Cannot delete the only page in the document")
        self._doc.delete_page(index)
        self._pages_changed()

    def rotate_page(self, index: int, delta_deg: int) -> None:
        """Rotate page ``index`` by a multiple of 90 degrees (in memory until saved)."""
        if self._doc is None or self.path is None:
            raise RuntimeError("No document open")
        if not (0 <= index < self._doc.page_count):
            raise IndexError(f"Page {index} out of range")
        if delta_deg % 90 != 0:
            raise ValueError("Rotation must be a multiple of 90 degrees")
        page = self._doc[index]
        page.set_rotation((page.rotation + delta_deg) % 360)
        self._pages_changed()

    def append_pdf(self, source_path: str, password: str | None = None) -> None:
        """Append every page of ``source_path`` to the end (in memory until saved)."""
        if self._doc is None or self.path is None:
            raise RuntimeError("No document open")
        if os.path.abspath(source_path) == os.path.abspath(self.path):
            raise ValueError("Cannot append a document to itself")
        with _open_pdf(source_path, password) as src:
            self._doc.insert_pdf(src)
        self._pages_changed()

    def _pages_changed(self) -> None:
        """Record an unsaved change to the page set."""
        self._modified = True
        # Cached thumbnails are stale and any structure-aware view (the
        # sidebar) needs to know to rebuild.
        self._thumb_cache.clear()
        self._structure_version += 1

    # ----- search ------------------------------------------------------------
    def search_page(self, index: int, text: str) -> list[fitz.Rect]:
        """Return rectangles (PDF points) where ``text`` matches on page ``index``."""
        if self._doc is None:
            raise RuntimeError("No document open")
        if not text:
            return []
        return self._doc[index].search_for(text)

    # ----- printing ----------------------------------------------------------
    def render_page_for_print(self, index: int, dpi: int) -> QImage:
        """Render page ``index`` as a QImage at the given DPI for sending to a printer."""
        if self._doc is None:
            raise RuntimeError("No document open")
        page = self._doc[index]
        scale = dpi / 72.0
        matrix = fitz.Matrix(scale, scale)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        image = QImage(
            pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888
        )
        return image.copy()
