"""Tests for PdfDocument: page surgery, annotation stamping, search, outline."""

from __future__ import annotations

from collections.abc import Iterator

import fitz
import pytest
from PIL import Image

from pdf_document import PdfAnnotation, PdfDocument, PdfPasswordError


def make_pdf(path: str, pages: int = 3, text: str = "Hello world") -> None:
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page()  # default A4-ish 595x842
        page.insert_text((72, 72), f"{text} page {i + 1}", fontsize=12)
    doc.save(path)
    doc.close()


@pytest.fixture
def pdf_path(tmp_path) -> str:
    path = str(tmp_path / "sample.pdf")
    make_pdf(path)
    return path


@pytest.fixture
def doc(pdf_path) -> Iterator[PdfDocument]:
    d = PdfDocument()
    d.load(pdf_path)
    yield d
    d.close()


# ----- basics ----------------------------------------------------------------
def test_load_and_page_count(doc):
    assert doc.is_open
    assert doc.page_count == 3


def test_page_size_points(doc):
    w, h = doc.page_size_points(0)
    assert w > 0 and h > 0


def test_search_page(doc):
    assert doc.search_page(0, "page 1")
    assert not doc.search_page(0, "page 2")
    assert doc.search_page(0, "") == []


# ----- password-protected PDFs --------------------------------------------------
def test_locked_pdf_is_never_exposed_as_an_open_document(encrypted_pdf):
    path, user, _ = encrypted_pdf
    doc = PdfDocument()
    for attempt in (None, "", user.strip()):
        with pytest.raises(PdfPasswordError):
            doc.load(path, password=attempt)
        assert not doc.is_open and doc.path is None and not doc.password_protected
    doc.load(path, password=user)
    try:
        assert doc.password_protected and doc.outline() == [(1, "Opening", 0)]
        assert doc.search_page(0, "Protected page 1")
        assert not doc.render_page(0, 1.0).isNull()
        assert not doc.render_thumbnail(1).isNull()
    finally:
        doc.close()
    assert not doc.password_protected
    with pytest.raises(PdfPasswordError):
        doc.load(path)


def test_owner_only_encryption_needs_no_prompt_and_survives_a_rewrite(tmp_path):
    path = str(tmp_path / "open.pdf")
    with fitz.open() as source:
        source.new_page().insert_text((72, 72), "Readable")
        source.save(path, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="")
    doc = PdfDocument()
    doc.load(path)
    try:
        assert not doc.password_protected and doc.search_page(0, "Readable")
        doc.rotate_page(0, 90)
        doc.save()
    finally:
        doc.close()
    with fitz.open(path) as check:
        assert not check.is_encrypted and check.authenticate("owner") == 4
        assert check[0].rotation == 90 and "Readable" in check[0].get_text()


@pytest.mark.parametrize("rewrite", [False, True])
def test_encrypted_save_and_save_as_keep_passwords_and_edits(encrypted_pdf, tmp_path, rewrite):
    path, user, owner = encrypted_pdf
    copy = str(tmp_path / "copy.pdf")
    before = open(path, "rb").read()
    doc = PdfDocument()
    doc.load(path, password=owner)
    note = PdfAnnotation(0, (72, 150, 240, 200), "text", text="NOTE")
    try:
        if rewrite:
            doc.delete_page(1)
        doc.save_with_annotations(copy, [note], 1.0)
        assert open(path, "rb").read() == before and not doc.search_page(0, "NOTE")
        doc.save_with_annotations(path, [note], 1.0)
        assert not doc.modified and doc.search_page(0, "NOTE")
    finally:
        doc.close()
    for output in (path, copy):
        for password in (user, owner):
            with fitz.open(output) as check:
                assert check.is_encrypted and check.authenticate(password)
                assert "256-bit AES" in check.metadata["encryption"]
                assert check.page_count == (1 if rewrite else 2)
                assert "Protected page 1" in check[0].get_text() and "NOTE" in check[0].get_text()
                assert check.get_toc() == [[1, "Opening", 1]]


def test_encrypted_save_failure_restores_unlocked_edits(encrypted_pdf, monkeypatch):
    path, user, _ = encrypted_pdf
    doc = PdfDocument()
    doc.load(path, password=user)

    def refuse(src, dst):
        raise PermissionError("Access denied")

    try:
        doc.delete_page(0)
        with monkeypatch.context() as patch:
            patch.setattr("pdf_document.os.replace", refuse)
            with pytest.raises(PermissionError):
                doc.save()
        assert doc.modified and doc.search_page(0, "Protected page 2")
        doc.save()
        assert not doc.modified and doc.search_page(0, "Protected page 2")
    finally:
        doc.close()
    with fitz.open(path) as check:
        assert check.is_encrypted and check.authenticate(user)
        assert check.page_count == 1


def test_extracted_page_keeps_password_protection(encrypted_pdf, tmp_path):
    path, user, owner = encrypted_pdf
    target = str(tmp_path / "single.pdf")
    doc = PdfDocument()
    doc.load(path, password=owner)
    try:
        doc.extract_pages(target, [1])
        assert doc.page_count == 2 and not doc.modified
    finally:
        doc.close()
    with fitz.open(target) as check:
        assert check.is_encrypted and check.authenticate(user)
        assert check.page_count == 1 and "Protected page 2" in check[0].get_text()


# ----- page surgery ------------------------------------------------------------
# Page changes happen in memory; the file is only rewritten by save().
def test_delete_page(doc, pdf_path):
    version = doc.structure_version
    before = open(pdf_path, "rb").read()
    assert not doc.modified
    doc.delete_page(1)
    assert doc.page_count == 2
    assert doc.structure_version == version + 1
    assert doc.path == pdf_path
    assert doc.modified
    # Nothing on disk yet...
    assert open(pdf_path, "rb").read() == before
    # ...until it is saved.
    doc.save()
    assert not doc.modified
    assert doc.is_open and doc.page_count == 2
    with fitz.open(pdf_path) as check:
        assert check.page_count == 2
        assert "page 1" in check[0].get_text()
        assert "page 3" in check[1].get_text()


def test_delete_only_page_raises(tmp_path):
    path = str(tmp_path / "one.pdf")
    make_pdf(path, pages=1)
    d = PdfDocument()
    d.load(path)
    try:
        with pytest.raises(ValueError):
            d.delete_page(0)
        assert d.page_count == 1
    finally:
        d.close()


def test_rotate_page(doc, pdf_path):
    version = doc.structure_version
    doc.rotate_page(1, 90)
    assert doc.structure_version == version + 1
    assert doc.modified
    # The open document shows the rotation (A4 portrait becomes landscape)...
    width, height = doc.page_size_points(1)
    assert width > height
    # ...the file doesn't, until saved.
    with fitz.open(pdf_path) as check:
        assert check[1].rotation == 0
    doc.save()
    with fitz.open(pdf_path) as check:
        assert check[1].rotation == 90
        assert check[0].rotation == 0
    # Rotating back restores the original orientation.
    doc.rotate_page(1, -90)
    doc.save()
    with fitz.open(pdf_path) as check:
        assert check[1].rotation == 0


def test_rotate_page_invalid_angle(doc):
    with pytest.raises(ValueError):
        doc.rotate_page(0, 45)


def test_append_pdf(doc, pdf_path, tmp_path):
    other = str(tmp_path / "other.pdf")
    make_pdf(other, pages=2, text="Appended")
    version = doc.structure_version
    doc.append_pdf(other)
    assert doc.page_count == 5
    assert doc.structure_version == version + 1
    assert doc.modified
    with fitz.open(pdf_path) as check:
        assert check.page_count == 3
    doc.save()
    with fitz.open(pdf_path) as check:
        assert check.page_count == 5
        assert "Appended page 1" in check[3].get_text()
        assert "Appended page 2" in check[4].get_text()


def test_closing_without_saving_leaves_the_file_alone(doc, pdf_path):
    before = open(pdf_path, "rb").read()
    doc.delete_page(0)
    doc.rotate_page(0, 90)
    doc.close()
    assert open(pdf_path, "rb").read() == before


def test_save_with_nothing_changed_does_not_touch_the_file(doc, pdf_path):
    before = open(pdf_path, "rb").read()
    doc.save()
    assert open(pdf_path, "rb").read() == before
    assert doc.is_open and not doc.modified


def test_save_page_change_and_annotation_together(doc, pdf_path):
    doc.delete_page(0)  # old page 2 is now page 1
    ann = PdfAnnotation(page_index=0, rect_pixels=(100.0, 200.0, 400.0, 300.0), type="text", text="NOTE")
    doc.save_with_annotations(pdf_path, [ann], 1.0)
    assert not doc.modified
    with fitz.open(pdf_path) as check:
        assert check.page_count == 2
        assert "page 2" in check[0].get_text() and "NOTE" in check[0].get_text()
        assert "NOTE" not in check[1].get_text()
    # The live document is the saved one: saving again changes nothing.
    assert "NOTE" in "".join(s["text"] for s in _text_spans(pdf_path))
    before = open(pdf_path, "rb").read()
    doc.save()
    assert open(pdf_path, "rb").read() == before


def test_save_as_includes_pending_page_changes_and_keeps_them_pending(doc, pdf_path, tmp_path):
    target = str(tmp_path / "copy.pdf")
    before = open(pdf_path, "rb").read()
    doc.delete_page(2)
    doc.save_with_annotations(target, [], 1.0)
    with fitz.open(target) as check:
        assert check.page_count == 2
    # The original file is untouched and the open document still has the change to save.
    assert open(pdf_path, "rb").read() == before
    assert doc.modified and doc.page_count == 2 and doc.path == pdf_path


def test_refused_overwrite_keeps_the_unsaved_page_changes(doc, pdf_path, monkeypatch, tmp_path):
    """Read-only file / open in another program: nothing is lost, and a retry works."""
    import pdf_document

    before = open(pdf_path, "rb").read()
    doc.delete_page(1)
    real_replace = pdf_document.os.replace

    def refuse(src, dst):
        raise PermissionError(13, "Access is denied", dst)

    monkeypatch.setattr(pdf_document.os, "replace", refuse)
    with pytest.raises(PermissionError):
        doc.save()
    # File untouched, no temp file left behind, edits still there and still unsaved.
    assert open(pdf_path, "rb").read() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sample.pdf"]
    assert doc.is_open and doc.modified and doc.page_count == 2
    assert doc.search_page(1, "page 3")

    monkeypatch.setattr(pdf_document.os, "replace", real_replace)
    doc.save()
    assert not doc.modified
    with fitz.open(pdf_path) as check:
        assert check.page_count == 2


def test_refused_overwrite_of_an_annotation_save_leaves_document_usable(doc, pdf_path, monkeypatch, tmp_path):
    import pdf_document

    before = open(pdf_path, "rb").read()

    def refuse(src, dst):
        raise PermissionError(13, "Access is denied", dst)

    monkeypatch.setattr(pdf_document.os, "replace", refuse)
    ann = PdfAnnotation(page_index=0, rect_pixels=(100.0, 200.0, 400.0, 300.0), type="text", text="NOTE")
    with pytest.raises(PermissionError):
        doc.save_with_annotations(pdf_path, [ann], 1.0)
    assert open(pdf_path, "rb").read() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sample.pdf"]
    assert doc.is_open and doc.page_count == 3 and not doc.search_page(0, "NOTE")


def test_append_pdf_to_itself_raises(doc, pdf_path):
    with pytest.raises(ValueError):
        doc.append_pdf(pdf_path)
    assert doc.page_count == 3


def test_delete_out_of_range(doc):
    with pytest.raises(IndexError):
        doc.delete_page(99)


def test_extract_pages(doc, tmp_path):
    target = str(tmp_path / "extracted.pdf")
    doc.extract_pages(target, [2, 0])
    with fitz.open(target) as out:
        assert out.page_count == 2
        assert "page 3" in out[0].get_text()  # order preserved
        assert "page 1" in out[1].get_text()
    assert doc.page_count == 3  # source untouched


def test_extract_no_pages_raises(doc, tmp_path):
    with pytest.raises(ValueError):
        doc.extract_pages(str(tmp_path / "x.pdf"), [])


def test_extract_out_of_range_raises(doc, tmp_path):
    with pytest.raises(IndexError):
        doc.extract_pages(str(tmp_path / "x.pdf"), [99])


# ----- outline -----------------------------------------------------------------
def test_outline(tmp_path):
    path = str(tmp_path / "toc.pdf")
    src = fitz.open()
    for _ in range(3):
        src.new_page()
    src.set_toc([[1, "Chapter 1", 1], [2, "Section 1.1", 2], [1, "Chapter 2", 3]])
    src.save(path)
    src.close()

    d = PdfDocument()
    d.load(path)
    try:
        rows = d.outline()
    finally:
        d.close()
    # 1-based TOC pages are converted to 0-based indices.
    assert rows == [(1, "Chapter 1", 0), (2, "Section 1.1", 1), (1, "Chapter 2", 2)]


def test_outline_empty(doc):
    assert doc.outline() == []


# ----- annotation stamping -------------------------------------------------------
def _text_spans(path: str, page: int = 0) -> list[dict]:
    with fitz.open(path) as check:
        spans = []
        for block in check[page].get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                spans.extend(line.get("spans", []))
        return spans


def test_save_text_annotation_fontsize_scales_with_zoom(doc, pdf_path):
    """A 16pt on-screen font at zoom 2.0 must be stamped at 8 PDF points."""
    zoom = 2.0
    ann = PdfAnnotation(
        page_index=0,
        rect_pixels=(100.0, 200.0, 500.0, 320.0),  # PDF rect (50, 100, 250, 160)
        type="text",
        text="STAMPED",
    )
    doc.save_with_annotations(pdf_path, [ann], zoom)
    spans = [s for s in _text_spans(pdf_path) if "STAMPED" in s["text"]]
    assert spans, "stamped text not found in saved PDF"
    assert spans[0]["size"] == pytest.approx(16.0 / zoom, abs=0.1)
    # And roughly where we put it (inside the padded rect).
    x0, y0, _, _ = spans[0]["bbox"]
    assert 40 <= x0 <= 60
    assert 90 <= y0 <= 170


def test_save_image_annotation(doc, pdf_path, tmp_path):
    sig = str(tmp_path / "sig.png")
    Image.new("RGBA", (60, 24), (200, 30, 30, 255)).save(sig)
    ann = PdfAnnotation(
        page_index=1,
        rect_pixels=(150.0, 150.0, 450.0, 270.0),
        type="image",
        image_path=sig,
    )
    doc.save_with_annotations(pdf_path, [ann], 1.5)
    with fitz.open(pdf_path) as check:
        assert check[1].get_images(full=True)
        assert not check[0].get_images(full=True)
    # The document was reopened in place and still works.
    assert doc.is_open and doc.page_count == 3


def test_save_as_leaves_original_untouched(doc, pdf_path, tmp_path):
    target = str(tmp_path / "copy.pdf")
    before = open(pdf_path, "rb").read()
    ann = PdfAnnotation(
        page_index=0,
        rect_pixels=(100.0, 200.0, 400.0, 300.0),
        type="text",
        text="ONLY IN COPY",
    )
    doc.save_with_annotations(target, [ann], 1.0)
    assert open(pdf_path, "rb").read() == before
    spans = [s for s in _text_spans(target) if "ONLY IN COPY" in s["text"]]
    assert spans


def test_save_highlight_annotation(doc, pdf_path):
    """A highlight rect at zoom 2.0 lands as a Highlight annot at half size."""
    zoom = 2.0
    ann = PdfAnnotation(
        page_index=0,
        rect_pixels=(100.0, 120.0, 500.0, 170.0),  # PDF rect (50, 60, 250, 85)
        type="highlight",
    )
    doc.save_with_annotations(pdf_path, [ann], zoom)
    with fitz.open(pdf_path) as check:
        # Keep page references alive: a PyMuPDF Annot segfaults if its parent
        # Page (e.g. a temporary check[0]) is garbage-collected mid-use.
        page0, page1 = check[0], check[1]
        annots = list(page0.annots(types=[fitz.PDF_ANNOT_HIGHLIGHT]))
        assert len(annots) == 1
        # The annot's bounding rect is padded by PyMuPDF; the quad vertices
        # carry the exact highlighted area.
        xs = [p[0] for p in annots[0].vertices]
        ys = [p[1] for p in annots[0].vertices]
        assert min(xs) == pytest.approx(50.0, abs=1.0)
        assert min(ys) == pytest.approx(60.0, abs=1.0)
        assert max(xs) == pytest.approx(250.0, abs=1.0)
        assert max(ys) == pytest.approx(85.0, abs=1.0)
        assert not list(page1.annots(types=[fitz.PDF_ANNOT_HIGHLIGHT]))
    assert doc.is_open and doc.page_count == 3


def test_copy_to(doc, pdf_path, tmp_path):
    target = str(tmp_path / "dup.pdf")
    doc.copy_to(target)
    assert open(target, "rb").read() == open(pdf_path, "rb").read()


# ----- thumbnails ----------------------------------------------------------------
def test_render_thumbnail_cached_and_invalidated(doc):
    a = doc.render_thumbnail(0, 100)
    assert max(a.width(), a.height()) <= 100
    assert doc.render_thumbnail(0, 100) is a  # cache hit
    doc.delete_page(2)
    assert doc.render_thumbnail(0, 100) is not a  # cache cleared by delete
