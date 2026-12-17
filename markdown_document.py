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

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QIODevice,
    QLocale,
    QMarginsF,
    QPointF,
    QRectF,
    Qt,
    QUrl,
)
from PySide6.QtGui import (
    QColor,
    QFontDatabase,
    QFontMetricsF,
    QImage,
    QPageLayout,
    QPageSize,
    QPainter,
    QPainterPath,
    QPdfWriter,
    QPen,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextImageFormat,
)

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


_TASK_BLUE = "#2563EB"
_TASK_EDGE = "#6B7280"
# Drawn large and scaled down by the PDF, so the box stays sharp when zoomed.
_TASK_IMAGE_PX = 128


def _task_box_image(checked: bool) -> QImage:
    """A task-list checkbox picture.

    Qt's own checkbox marker is a thin grey square with a cross, which reads as
    "cancelled" and nearly vanishes at normal zoom.
    """
    side = float(_TASK_IMAGE_PX)
    image = QImage(_TASK_IMAGE_PX, _TASK_IMAGE_PX, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    stroke = side / 11.0
    box = QRectF(0, 0, side, side).adjusted(stroke / 2, stroke / 2, -stroke / 2, -stroke / 2)
    radius = side * 0.18
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if checked:
        painter.setPen(QPen(QColor(_TASK_BLUE), stroke))
        painter.setBrush(QColor(_TASK_BLUE))
        painter.drawRoundedRect(box, radius, radius)
        tick = QPainterPath()
        tick.moveTo(QPointF(box.left() + box.width() * 0.22, box.top() + box.height() * 0.54))
        tick.lineTo(QPointF(box.left() + box.width() * 0.43, box.top() + box.height() * 0.74))
        tick.lineTo(QPointF(box.left() + box.width() * 0.79, box.top() + box.height() * 0.29))
        pen = QPen(QColor("#FFFFFF"), stroke * 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(tick)
    else:
        painter.setPen(QPen(QColor(_TASK_EDGE), stroke))
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawRoundedRect(box, radius, radius)
    painter.end()
    return image


def _restyle_task_lists(document: QTextDocument) -> None:
    """Replace Qt's checkbox markers with our own drawn boxes."""
    size = QFontMetricsF(document.defaultFont()).capHeight() * 1.25
    gap = size * 0.55
    names = {}
    for checked in (False, True):
        names[checked] = f"inkstone-task-{'done' if checked else 'open'}"
        document.addResource(
            QTextDocument.ResourceType.ImageResource,
            QUrl(names[checked]),
            _task_box_image(checked),
        )

    tasks = []
    block = document.begin()
    while block.isValid():
        marker = block.blockFormat().marker()
        # Qt leaves the marker set on blocks that follow a task list; only
        # real list items count.
        if marker != QTextBlockFormat.MarkerType.NoMarker and block.textList() is not None:
            tasks.append((block.position(), marker == QTextBlockFormat.MarkerType.Checked))
        block = block.next()

    # Back to front, so inserting a box does not shift the positions still to do.
    for position, checked in reversed(tasks):
        block = document.findBlock(position)
        text_list = block.textList()
        if text_list is not None:
            # Out of the list so no bullet is drawn; Qt keeps the indent.
            text_list.remove(block)
        cursor = QTextCursor(document)
        cursor.setPosition(position)
        block_format = cursor.blockFormat()
        block_format.setMarker(QTextBlockFormat.MarkerType.NoMarker)
        # The box hangs to the left, where the bullet would be, so the text
        # lines up with ordinary list items and wrapped lines stay aligned.
        block_format.setTextIndent(-(size + gap))
        cursor.setBlockFormat(block_format)
        box_format = QTextImageFormat()
        box_format.setName(names[checked])
        box_format.setWidth(size)
        box_format.setHeight(size)
        box_format.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignBaseline)
        cursor.insertImage(box_format)
        cursor.insertText("\u2002", QTextCharFormat())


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
    _restyle_task_lists(document)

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
