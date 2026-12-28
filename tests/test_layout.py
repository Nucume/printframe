# SPDX-License-Identifier: GPL-3.0-only
import pymupdf
import pytest

from printframe import layout as L

W, H = 595.28, 841.89


@pytest.fixture
def grid(tmp_path):
    """An A4 page with a labelled grid, once per page rotation."""
    doc = pymupdf.open()
    for rotation in (0, 90, 180, 270):
        page = doc.new_page(width=W, height=H)
        for x in range(0, 595, 100):
            for y in range(0, 842, 100):
                page.insert_text((x + 5, y + 20), f"{x},{y}")
                page.draw_rect(pymupdf.Rect(x, y, x + 100, y + 100))
        page.set_rotation(rotation)
    path = tmp_path / "grid.pdf"
    doc.save(path)
    return str(path)


def difference(a, b):
    assert (a.width, a.height) == (b.width, b.height)
    return sum(abs(x - y) for x, y in zip(a.samples, b.samples)) / len(a.samples)


@pytest.mark.parametrize("pno", range(4))
def test_cutout_matches_what_is_on_screen(grid, pno):
    clip = pymupdf.Rect(150, 120, 450, 500)
    expected = pymupdf.open(grid)[pno].get_pixmap(clip=clip)
    out = L.build(L.open_document(grid), [pno], clip,
                  L.Sheet(clip.width, clip.height), L.Placement())
    assert difference(out[0].get_pixmap(), expected) < 0.1


def test_region_hanging_off_the_page_is_not_stretched(grid):
    clip = pymupdf.Rect(-100, -100, 200, 200)
    out = L.build(L.open_document(grid), [0], clip, L.Sheet(300, 300), L.Placement())
    word = next(w for w in out[0].get_text("words") if w[4] == "0,0")
    assert word[0] == pytest.approx(105, abs=0.5)


def test_form_fields_and_annotations_are_printed(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    field = pymupdf.Widget()
    field.field_name = "name"
    field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    field.field_value = "FILLED"
    field.rect = pymupdf.Rect(20, 20, 200, 50)
    page.add_widget(field)
    page.add_highlight_annot(pymupdf.Rect(20, 100, 200, 140))
    path = tmp_path / "form.pdf"
    doc.save(path)
    expected = pymupdf.open(path)[0].get_pixmap()
    out = L.build(L.open_document(str(path)), [0], None, L.Sheet(300, 300), L.Placement())
    assert min(expected.samples) < 250
    assert difference(out[0].get_pixmap(), expected) < 0.1


def test_landscape_sheet_goes_out_in_the_paper_size(grid):
    out = L.build(L.open_document(grid), [0, 1], None, L.Sheet(H, W), L.Placement(),
                  landscape_on_portrait=True)
    assert len(out) == 2
    assert (out[0].rect.width, out[0].rect.height) == pytest.approx((W, H), abs=0.01)


def test_placement():
    sheet, clip = L.Sheet(W, H, (14, 14, 14, 14)), pymupdf.Rect(0, 0, 100, 50)
    r = L.target_rect(clip, sheet, L.Placement(anchor="bottom-right"))
    assert (r.x1, r.y1) == pytest.approx((W - 14, H - 14))
    assert (r.width, r.height) == pytest.approx((100, 50))
    fit = L.target_rect(clip, sheet, L.Placement(scale_mode="fit", anchor="center"))
    assert fit.width == pytest.approx(W - 28)
