from PIL import Image

from app import render, tiling

INKS = {"C": (0, 255, 255), "M": (255, 0, 255), "Y": (255, 255, 0), "K": (0, 0, 0)}
MM = 300 / 25.4


def _page(w=1000, h=1500, color=(255, 0, 0), rows=1, cols=1):
    src = Image.new("RGB", (w, h), color)
    lay = tiling.plan_layout(w, h, rows, cols, 3, 8)
    return render.render_page(src, lay, 1, 0, 0, 3, 8), lay


def test_page_size_portrait():
    page, lay = _page(1000, 1500)
    assert lay.orientation == "P"
    assert page.size == (2480, 3508)


def test_page_size_landscape():
    page, lay = _page(1500, 1000)
    assert lay.orientation == "L"
    assert page.size == (3508, 2480)


def test_strip_contains_all_inks():
    page, _ = _page()
    top = page.crop((0, round(3 * MM), page.width, round(11 * MM)))
    colors = {c for _, c in top.getcolors(maxcolors=1 << 20)}
    for name, rgb in INKS.items():
        assert rgb in colors, name


def test_strip_on_all_sides():
    page, _ = _page()
    w, h = page.size
    m, p = round(3 * MM), round(8 * MM)
    strips = [(0, m, w, m + p), (0, h - m - p, w, h - m), (m, 0, m + p, h), (w - m - p, 0, w - m, h)]
    for box in strips:
        colors = {c for _, c in page.crop(box).getcolors(maxcolors=1 << 20)}
        assert INKS["C"] in colors and INKS["K"] in colors


def test_image_area_has_source_pixels():
    page, _ = _page(color=(255, 0, 0))
    assert page.getpixel((page.width // 2, page.height // 2)) == (255, 0, 0)


def test_margin_is_white():
    page, _ = _page()
    assert page.getpixel((5, page.height // 2)) == (255, 255, 255)


def test_page_bytes_jpeg_and_pdf():
    page, _ = _page()
    assert render.page_bytes(page, "image/jpeg")[:2] == b"\xff\xd8"
    assert render.page_bytes(page, "application/pdf")[:4] == b"%PDF"
