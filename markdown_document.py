"""Render a Markdown file to PDF bytes so Inkstone can open it like any PDF.

Uses Qt's own Markdown engine (CommonMark plus GitHub tables, task lists and
strikethrough) and its PDF writer, so there is no extra dependency. The PDF
lives only in memory: the .md file is never written to. Once rendered, the
document gets everything a PDF tab has — thumbnails, find, print, signing,
page surgery — and is saved with Save As to a new .pdf.

Images are resolved relative to the Markdown file's folder. Remote (http)
images are not fetched: opening a document never touches the network.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QLocale, QMarginsF, QUrl
from PySide6.QtGui import QFontDatabase, QPageLayout, QPageSize, QPdfWriter, QTextDocument

MARKDOWN_EXTENSIONS = (".md", ".markdown", ".mdown", ".mkd")
MARKDOWN_GLOBS = " ".join(f"*{ext}" for ext in MARKDOWN_EXTENSIONS)

# Markdown files are text; refuse anything absurd rather than lay out a
# gigabyte of it on the UI thread.
MAX_MARKDOWN_BYTES = 20 * 1024 * 1024

_BODY_POINT_SIZE = 11
_MARGIN_MM = 20


def is_markdown_path(path: str) -> bool:
    return path.lower().endswith(MARKDOWN_EXTENSIONS)


# Where paper is US Letter. Not derived from the measurement system: Qt calls
# Canada metric, yet its paper is Letter.
_LETTER_TERRITORIES = {
    QLocale.Country.UnitedStates,
    QLocale.Country.Canada,
    QLocale.Country.Mexico,
    QLocale.Country.Philippines,
    QLocale.Country.Chile,
    QLocale.Country.Colombia,
    QLocale.Country.Venezuela,
    QLocale.Country.CostaRica,
    QLocale.Country.Guatemala,
    QLocale.Country.PuertoRico,
}


def _default_page_size() -> QPageSize:
    letter = QLocale.system().territory() in _LETTER_TERRITORIES
    return QPageSize(QPageSize.PageSizeId.Letter if letter else QPageSize.PageSizeId.A4)


def _read_text(path: str) -> str:
    size = os.path.getsize(path)
    if size > MAX_MARKDOWN_BYTES:
        raise ValueError(
            f"Markdown file is too large ({size // (1024 * 1024)} MB; "
            f"the limit is {MAX_MARKDOWN_BYTES // (1024 * 1024)} MB)"
        )
    with open(path, "rb") as handle:
        raw = handle.read()
    # utf-8-sig drops a BOM if present; fall back for legacy-encoded files
    # rather than refusing to open them.
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def markdown_to_pdf_bytes(text: str, base_dir: str | None = None, title: str = "") -> bytes:
    """Lay ``text`` (Markdown) out on pages and return the resulting PDF."""
    document = QTextDocument()
    body_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
    body_font.setPointSize(_BODY_POINT_SIZE)
    document.setDefaultFont(body_font)
    if base_dir:
        # Trailing separator so relative image paths resolve inside the folder.
        document.setBaseUrl(QUrl.fromLocalFile(os.path.join(base_dir, "")))
    document.setMarkdown(text, QTextDocument.MarkdownFeature.MarkdownDialectGitHub)

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setPageSize(_default_page_size())
    writer.setPageMargins(
        QMarginsF(_MARGIN_MM, _MARGIN_MM, _MARGIN_MM, _MARGIN_MM),
        QPageLayout.Unit.Millimeter,
    )
    writer.setTitle(title)
    writer.setCreator("Inkstone")
    document.print_(writer)
    # The PDF is only finalised when the writer is destroyed.
    del writer
    buffer.close()
    return bytes(data.data())


def markdown_file_to_pdf_bytes(path: str) -> bytes:
    """Read the Markdown file at ``path`` and render it to PDF bytes."""
    text = _read_text(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    return markdown_to_pdf_bytes(text, os.path.dirname(os.path.abspath(path)), title=stem)
