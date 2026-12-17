"""Markdown support: .md files open as rendered PDFs and are never overwritten."""

from __future__ import annotations

import os

import fitz
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

import document_tab
from markdown_document import is_markdown_path, markdown_file_to_pdf_bytes, markdown_to_pdf_bytes
from pdf_document import PdfDocument
from viewer import MainWindow

SAMPLE = """# Project notes

Some **bold** text and a [link](https://example.com).

| Column | Value |
|--------|-------|
| alpha  | 1     |

```
print("code block")
```

- [x] done item
- [ ] open item
"""


def write(path, text: str = SAMPLE, encoding: str = "utf-8") -> str:
    with open(path, "w", encoding=encoding, newline="\n") as handle:
        handle.write(text)
    return str(path)


def all_text(pdf_bytes: bytes) -> str:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        return "".join(page.get_text() for page in doc)


# ----- rendering -------------------------------------------------------------
def test_markdown_renders_to_searchable_pdf_text():
    text = all_text(markdown_to_pdf_bytes(SAMPLE))
    for expected in ("Project notes", "bold", "alpha", 'print("code block")', "open item"):
        assert expected in text
    # Markup is rendered, not shown literally.
    assert "**" not in text and "|---" not in text


def test_task_lists_get_one_drawn_box_per_item():
    text = "- [x] done item\n- [ ] open item\n- plain item\n\n> a quote\n\n```\ncode\n```\n"
    with fitz.open(stream=markdown_to_pdf_bytes(text), filetype="pdf") as doc:
        page = doc[0]
        boxes = page.get_images()
        words = page.get_text()
    # Two task items, two different pictures; the quote and code get none.
    assert len(boxes) == 2
    assert len(page_image_rects(markdown_to_pdf_bytes(text))) == 2
    for expected in ("done item", "open item", "plain item", "a quote", "code"):
        assert expected in words


def page_image_rects(pdf_bytes: bytes) -> list:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        return [info["bbox"] for info in doc[0].get_image_info()]


def test_links_stay_clickable():
    with fitz.open(stream=markdown_to_pdf_bytes(SAMPLE), filetype="pdf") as doc:
        uris = [link.get("uri") for link in doc[0].get_links()]
    assert "https://example.com" in uris


def test_long_documents_paginate():
    long_text = "\n\n".join(f"Paragraph {i} " + "words " * 40 for i in range(200))
    with fitz.open(stream=markdown_to_pdf_bytes(long_text), filetype="pdf") as doc:
        assert doc.page_count > 5
        assert "Paragraph 199" in doc[-1].get_text()


def test_bom_and_legacy_encodings_are_read(tmp_path):
    bom = write(tmp_path / "bom.md", "# Café menu", encoding="utf-8-sig")
    legacy = write(tmp_path / "legacy.md", "# Café menu", encoding="cp1252")
    for path in (bom, legacy):
        assert "Café menu" in all_text(markdown_file_to_pdf_bytes(path))


def test_relative_images_resolve_from_the_markdown_folder(tmp_path):
    img = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40), False)
    img.set_rect(img.irect, (200, 30, 30))
    img.save(str(tmp_path / "dot.png"))
    path = write(tmp_path / "pic.md", "Before\n\n![dot](dot.png)\n\nAfter")
    with fitz.open(stream=markdown_file_to_pdf_bytes(path), filetype="pdf") as doc:
        assert doc[0].get_images()


def test_extension_detection():
    for name in ("a.md", "B.MD", "c.markdown", "d.mdown", "e.mkd"):
        assert is_markdown_path(name)
    for name in ("a.pdf", "notes.md.pdf", "readme.txt"):
        assert not is_markdown_path(name)


# ----- PdfDocument: the source file is never overwritten ---------------------
def test_markdown_document_cannot_be_saved_over_its_source(tmp_path):
    md = write(tmp_path / "notes.md")
    original = open(md, "rb").read()
    doc = PdfDocument()
    doc.load(md)
    try:
        assert doc.page_count >= 1 and not doc.saves_in_place
        with pytest.raises(ValueError):
            doc.save()
        with pytest.raises(ValueError):
            doc.save_with_annotations(md, [], 1.0)
    finally:
        doc.close()
    assert open(md, "rb").read() == original


def test_markdown_document_saves_as_pdf_with_page_changes(tmp_path):
    md = write(tmp_path / "notes.md", "\n\n".join(f"Para {i} " + "x " * 300 for i in range(40)))
    out = str(tmp_path / "out.pdf")
    doc = PdfDocument()
    doc.load(md)
    try:
        pages = doc.page_count
        assert pages >= 2
        doc.rotate_page(0, 90)
        doc.save_with_annotations(out, [], 1.0)
    finally:
        doc.close()
    with fitz.open(out) as check:
        assert check.page_count == pages and check[0].rotation == 90
        assert "Para 0" in check[0].get_text()


def test_copy_to_writes_the_rendered_pdf(tmp_path):
    md = write(tmp_path / "notes.md")
    out = str(tmp_path / "copy.pdf")
    doc = PdfDocument()
    doc.load(md)
    try:
        doc.copy_to(out)
    finally:
        doc.close()
    with open(out, "rb") as handle:
        assert handle.read(5) == b"%PDF-"


# ----- the window ------------------------------------------------------------
@pytest.fixture
def window():
    win = MainWindow()
    win.resize(1000, 800)
    win.show()
    QApplication.processEvents()
    yield win
    for i in range(win.tabs.count()):
        win.tabs.widget(i).close_document()
    win.hide()
    win.deleteLater()


def open_tab(win: MainWindow, path: str):
    win.open_path(path)
    for _ in range(5):
        QApplication.processEvents()
    return win.current_tab()


def choose_save_target(monkeypatch, target: str | None) -> list[str]:
    """Answer the Save-as-PDF dialog with ``target`` (None = cancel); returns suggestions."""
    suggested: list[str] = []

    def fake(_parent, _title, start, _filter, *_args, **_kwargs):
        suggested.append(start)
        return (target or "", "")

    monkeypatch.setattr(document_tab.QFileDialog, "getSaveFileName", staticmethod(fake))
    return suggested


def test_markdown_opens_in_a_tab(window, tmp_path):
    md = write(tmp_path / "notes.md")
    tab = open_tab(window, md)
    assert window.tabs.tabText(0) == "notes.md"
    assert tab.doc.page_count >= 1 and not tab.modified


def test_save_on_a_markdown_tab_writes_a_new_pdf_and_switches_to_it(window, tmp_path, monkeypatch):
    md = write(tmp_path / "notes.md")
    original = open(md, "rb").read()
    tab = open_tab(window, md)
    assert tab.add_text()
    tab._texts[-1].setPlainText("SIGNED-OFF")
    assert tab.modified

    target = str(tmp_path / "notes")  # no extension: .pdf is added
    suggested = choose_save_target(monkeypatch, target)
    window.act_save.trigger()
    QApplication.processEvents()

    assert suggested == [os.path.join(str(tmp_path), "notes.pdf")]
    saved = target + ".pdf"
    with fitz.open(saved) as check:
        text = check[0].get_text()
    assert "SIGNED-OFF" in text and "Project notes" in text
    assert open(md, "rb").read() == original  # the Markdown is untouched
    # The tab is now the saved PDF, clean, with the note baked in.
    assert tab.path == saved and tab.doc.saves_in_place and not tab.modified
    assert window.tabs.tabText(0) == "notes.pdf"
    assert window.tabs.tabToolTip(0) == saved
    assert not tab._texts


def test_cancelling_the_save_keeps_the_changes(window, tmp_path, monkeypatch):
    md = write(tmp_path / "notes.md")
    tab = open_tab(window, md)
    assert tab.add_text()
    choose_save_target(monkeypatch, None)
    window.act_save.trigger()
    assert tab.modified and tab.path == md


def test_closing_an_unsaved_markdown_tab_can_cancel(window, tmp_path, monkeypatch):
    md = write(tmp_path / "notes.md")
    tab = open_tab(window, md)
    assert tab.add_text()
    monkeypatch.setattr(
        document_tab.QMessageBox,
        "warning",
        staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Save),
    )
    choose_save_target(monkeypatch, None)  # Save chosen, then the dialog is cancelled
    window.close_tab(0)
    assert window.tabs.count() == 1  # still open: nothing was saved
