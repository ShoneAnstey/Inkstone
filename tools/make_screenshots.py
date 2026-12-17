"""Regenerate the README screenshots in images/screenshots/.

Run from the repository root:  .venv/bin/python tools/make_screenshots.py

It starts the real main window headless, with throwaway settings and sample
documents it writes itself, so no personal file or setting appears in a shot.
"""

from __future__ import annotations

import math
import os
import random
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import fitz  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402
from PySide6.QtCore import QSettings, QStandardPaths  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

OUT = os.path.join(ROOT, "images", "screenshots")
WORK = tempfile.mkdtemp(prefix="inkstone-shots-")

MARKDOWN = """# Trip notes: Lisbon

A plain Markdown file, opened as pages. Find, print and sign work as they do in a PDF.

## Plan

| Day | Morning | Afternoon |
|-----|---------|-----------|
| Fri | Alfama on foot | Tile museum |
| Sat | Tram 28 | Belem and the river |
| Sun | Market | Flight home at 18:40 |

## To do

- [x] Book the flat
- [x] Airport transfer
- [ ] Museum tickets

> Save writes a new PDF. The Markdown file is never changed.

```python
budget = {"flat": 420, "food": 180, "transit": 35}
print(sum(budget.values()))
```
"""


def make_agreement(path: str) -> None:
    doc = fitz.open()
    page = doc.new_page()
    y = 90
    page.insert_text((72, y), "Service Agreement", fontsize=22, fontname="hebo")
    y += 34
    body = [
        "This agreement is made between Harbour Print Co. and the client named below.",
        "",
        "1. Scope. Harbour Print Co. will design and print 500 brochures to the",
        "   approved proof, delivered within ten working days of sign-off.",
        "",
        "2. Fee. The total fee is $1,240.00, payable within 30 days of delivery.",
        "",
        "3. Changes. Changes requested after sign-off are quoted separately.",
        "",
        "4. Acceptance. Signing below confirms the proof and these terms.",
    ]
    for line in body:
        page.insert_text((72, y), line, fontsize=11.5)
        y += 19
    y += 60
    page.draw_line((72, y), (300, y), width=0.8)
    page.insert_text((72, y + 16), "Client signature", fontsize=9, color=(0.4, 0.4, 0.4))
    page.draw_line((340, y), (520, y), width=0.8)
    page.insert_text((340, y + 16), "Date", fontsize=9, color=(0.4, 0.4, 0.4))
    for n in (2, 3):
        extra = doc.new_page()
        extra.insert_text((72, 90), f"Schedule {n - 1}", fontsize=18, fontname="hebo")
        extra.insert_text((72, 120), "Proof reference and delivery details.", fontsize=11.5)
    doc.set_toc([[1, "Service Agreement", 1], [1, "Schedule 1", 2], [1, "Schedule 2", 3]])
    doc.save(path)
    doc.close()


def make_signature_photo(path: str) -> None:
    """A made-up signature scribble on greyish 'paper', like a phone photo."""
    rnd = random.Random(7)
    w, h = 900, 380
    img = Image.new("RGB", (w, h), (226, 223, 214))
    draw = ImageDraw.Draw(img)
    pts = []
    x = 90.0
    for i in range(260):
        t = i / 259
        x += 2.7 + rnd.uniform(-0.4, 0.4)
        amp = 85 * (1 - t) ** 0.6 + 14
        y = 190 + amp * math.sin(t * 21 + 0.6) * math.cos(t * 5.5) - 30 * t
        pts.append((x, y))
    draw.line(pts, fill=(24, 38, 120), width=7, joint="curve")
    draw.line([(120, 268), (800, 232)], fill=(24, 38, 120), width=5)
    img.filter(ImageFilter.GaussianBlur(0.8)).save(path)


def settle(ms: int = 500) -> None:
    QTest.qWait(ms)
    QApplication.processEvents()


def shot(window, name: str) -> None:
    settle()
    window.grab().save(os.path.join(OUT, name))
    print("wrote", name)


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    QStandardPaths.setTestModeEnabled(True)
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, WORK)
    QApplication.instance() or QApplication([])

    import config
    from signature_processing import prepare_signature
    from viewer import MainWindow

    pdf = os.path.join(WORK, "Service Agreement.pdf")
    md = os.path.join(WORK, "Trip notes.md")
    photo = os.path.join(WORK, "signature-photo.jpg")
    sig = os.path.join(WORK, "signature.png")
    make_agreement(pdf)
    with open(md, "w", encoding="utf-8") as fh:
        fh.write(MARKDOWN)
    make_signature_photo(photo)
    prepare_signature(photo, sig)
    Image.open(photo).save(os.path.join(OUT, "signature-photo.jpg"), quality=88)

    QSettings().clear()
    config.set_dark_mode(False)
    config.set_sidebar_visible(True)
    window = MainWindow()
    window.resize(1180, 820)
    window.show()
    settle()

    window.open_path(pdf)
    settle(900)
    tab = window.current_tab()
    assert tab is not None
    tab.set_zoom_percent(110)
    settle()
    tab.add_signature(sig)
    item = tab._signature
    assert item is not None
    page = tab._page_rect_in_scene(0)
    scale = page.width() / 595.0
    item.setPos(page.left() + 80 * scale, page.top() + 318 * scale)
    tab.view.verticalScrollBar().setValue(0)
    shot(window, "sign.png")

    window.open_path(md)
    settle(1200)
    md_tab = window.current_tab()
    assert md_tab is not None
    md_tab.set_zoom_percent(110)
    md_tab.view.verticalScrollBar().setValue(0)
    shot(window, "markdown.png")

    window.toggle_dark_mode(True)
    window.tabs.setCurrentIndex(0)
    shot(window, "dark.png")
    sys.stdout.flush()
    os._exit(0)  # skip the "unsaved changes" prompt that closing would raise


if __name__ == "__main__":
    main()
