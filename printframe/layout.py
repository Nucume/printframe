# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Nucume
"""Geometry and output: cut a region out of a page and place it on a sheet.

All lengths are PDF points (1/72 in), origin top-left, y down, in the page's
*displayed* orientation (what you see on screen, rotation applied).
The output is a vector PDF: text and line art stay sharp, nothing is
rasterised.
"""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf

PT_PER_MM = 72 / 25.4

# Region size presets in mm, portrait.
REGION_PRESETS: dict[str, tuple[float, float]] = {
    "A3": (297, 420), "A4": (210, 297), "A5": (148, 210), "A6": (105, 148),
    "A7": (74, 105), "A8": (52, 74), "B5": (176, 250), "B6": (125, 176),
    "C6 envelope": (114, 162), "DL envelope": (110, 220),
    "US Letter": (215.9, 279.4), "US Legal": (215.9, 355.6),
    "Postcard 4×6 in": (101.6, 152.4), "Index card 3×5 in": (76.2, 127),
    "Business card 85×55": (55, 85),
}

ANCHOR_POS = {
    "top-left": ("top", "left"), "top": ("top", "center"), "top-right": ("top", "right"),
    "left": ("center", "left"), "center": ("center", "center"), "right": ("center", "right"),
    "bottom-left": ("bottom", "left"), "bottom": ("bottom", "center"),
    "bottom-right": ("bottom", "right"),
}
ANCHORS = ["top-left", "top", "top-right", "left", "center", "right",
           "bottom-left", "bottom", "bottom-right"]


@dataclass
class Placement:
    """How the cut-out lands on the sheet."""
    scale_mode: str = "actual"    # "actual" | "fit" | "custom"
    scale_pct: float = 100.0      # used when scale_mode == "custom"
    anchor: str = "top-left"      # one of ANCHORS, or "custom"
    x: float = 0.0                # custom offset of the cut-out's top-left (pt)
    y: float = 0.0
    within_printable: bool = True  # anchor/fit against printable area, not the paper edge


@dataclass
class Sheet:
    width: float
    height: float
    margins: tuple[float, float, float, float] = (0, 0, 0, 0)  # l, t, r, b

    @property
    def printable(self) -> pymupdf.Rect:
        l, t, r, b = self.margins
        return pymupdf.Rect(l, t, self.width - r, self.height - b)


def open_document(path: str) -> pymupdf.Document:
    """Open a PDF, or an image/XPS/EPUB/... converted to PDF."""
    doc = pymupdf.open(path)
    if not doc.is_pdf:
        pdf_bytes = doc.convert_to_pdf()
        doc.close()
        doc = pymupdf.open("pdf", pdf_bytes)
    if any(page.rotation for page in doc):
        # Work on a copy whose rotated pages have the rotation applied to their
        # content, so screen coordinates and page coordinates are the same thing.
        work = pymupdf.open("pdf", doc.tobytes())
        doc.close()
        for page in work:
            if page.rotation:
                page.remove_rotation()
        doc = work
    # Turn form fields and annotations into page content: show_pdf_page() copies
    # only content, so without this a filled-in form would print empty.
    doc.bake()
    return doc


def scale_for(clip: pymupdf.Rect, sheet: Sheet, pl: Placement) -> float:
    if pl.scale_mode == "fit":
        area = sheet.printable if pl.within_printable else pymupdf.Rect(0, 0, sheet.width, sheet.height)
        return min(area.width / clip.width, area.height / clip.height)
    if pl.scale_mode == "custom":
        return max(pl.scale_pct, 1.0) / 100.0
    return 1.0


def target_rect(clip: pymupdf.Rect, sheet: Sheet, pl: Placement) -> pymupdf.Rect:
    """Where the (scaled) cut-out lands on the sheet."""
    s = scale_for(clip, sheet, pl)
    w, h = clip.width * s, clip.height * s
    if pl.anchor == "custom":
        x, y = pl.x, pl.y
    else:
        area = sheet.printable if pl.within_printable else pymupdf.Rect(0, 0, sheet.width, sheet.height)
        # A cut-out exactly the paper's size goes to the paper edge, whatever the margins.
        if abs(w - sheet.width) < 1 and abs(h - sheet.height) < 1:
            area = pymupdf.Rect(0, 0, sheet.width, sheet.height)
        vert, horiz = ANCHOR_POS[pl.anchor]
        x = {"left": area.x0, "right": area.x1 - w}.get(horiz, area.x0 + (area.width - w) / 2)
        y = {"top": area.y0, "bottom": area.y1 - h}.get(vert, area.y0 + (area.height - h) / 2)
    return pymupdf.Rect(x, y, x + w, y + h)


def place(out_page: pymupdf.Page, src: pymupdf.Document, pno: int,
          clip: pymupdf.Rect, target: pymupdf.Rect) -> None:
    """Draw the part of source page `pno` inside `clip` (displayed coords) into `target`.

    Parts of the clip that hang off the source page stay blank instead of
    stretching the rest.
    """
    page = src[pno]
    visible = clip & page.rect
    if visible.is_empty:
        return
    s = target.width / clip.width
    tgt = pymupdf.Rect(target.x0 + (visible.x0 - clip.x0) * s,
                       target.y0 + (visible.y0 - clip.y0) * s,
                       target.x0 + (visible.x1 - clip.x0) * s,
                       target.y0 + (visible.y1 - clip.y0) * s)
    # open_document() removed page rotation, so displayed == page coordinates.
    out_page.show_pdf_page(tgt, src, pno, clip=visible)


def rotate_margins(m: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """Margins (l, t, r, b) of a portrait paper, seen as the landscape sheet we print on it."""
    l, t, r, b = m  # the landscape sheet reaches the paper turned 90° clockwise
    return t, r, b, l


def build(src: pymupdf.Document, pages: list[int], clip: pymupdf.Rect | None,
          sheet: Sheet, pl: Placement, crop_marks: bool = False,
          outline: bool = False, landscape_on_portrait: bool = False) -> pymupdf.Document:
    """One output sheet per source page. clip=None means the whole page.

    With landscape_on_portrait the sheet is laid out landscape and then turned
    onto the paper as it is loaded, so every page sent to the printer has the
    paper's own size and the printer never has to guess about rotation.
    """
    logical = _build(src, pages, clip, sheet, pl, crop_marks, outline)
    if not landscape_on_portrait:
        return logical
    out = pymupdf.open()
    for i in range(len(logical)):
        op = out.new_page(width=sheet.height, height=sheet.width)
        op.show_pdf_page(op.rect, logical, i, rotate=90)
    return out


def _build(src, pages, clip, sheet, pl, crop_marks, outline) -> pymupdf.Document:
    out = pymupdf.open()
    for pno in pages:
        c = pymupdf.Rect(clip) if clip is not None else pymupdf.Rect(src[pno].rect)
        tgt = target_rect(c, sheet, pl)
        op = out.new_page(width=sheet.width, height=sheet.height)
        place(op, src, pno, c, tgt)
        if outline:
            op.draw_rect(tgt, color=(0.6, 0.6, 0.6), width=0.3, dashes="[2 2] 0")
        if crop_marks:
            _crop_marks(op, tgt)
    return out


def _crop_marks(page: pymupdf.Page, r: pymupdf.Rect, gap: float = 3 * PT_PER_MM,
                length: float = 5 * PT_PER_MM) -> None:
    shape = page.new_shape()
    for x in (r.x0, r.x1):
        for y, d in ((r.y0, -1), (r.y1, 1)):
            shape.draw_line((x, y + d * gap), (x, y + d * (gap + length)))
    for y in (r.y0, r.y1):
        for x, d in ((r.x0, -1), (r.x1, 1)):
            shape.draw_line((x + d * gap, y), (x + d * (gap + length), y))
    shape.finish(color=(0, 0, 0), width=0.25)
    shape.commit()
