"""Compose the full A4 page for one tile: image slice, pattern strip and label."""
import io

from PIL import Image, ImageDraw, ImageFont

from . import pattern, tiling


def _px(mm: float, dpi: int) -> int:
    return round(mm * dpi / 25.4)


def render_page(src: Image.Image, layout: tiling.Layout, image_id: int, row: int, col: int,
                margin_mm: float, pattern_mm: float, dpi: int = 300) -> Image.Image:
    pw_mm, ph_mm = tiling.A4_MM if layout.orientation == "P" else tiling.A4_MM[::-1]
    W, H = _px(pw_mm, dpi), _px(ph_mm, dpi)
    page = Image.new("RGB", (W, H), pattern.WHITE)
    m, p = _px(margin_mm, dpi), _px(pattern_mm, dpi)

    # pattern on all four sides, inside the printer margin
    pattern.draw_strip(page, (m, m, W - m, m + p), dpi)
    pattern.draw_strip(page, (m, H - m - p, W - m, H - m), dpi)
    pattern.draw_strip(page, (m, m + p, m + p, H - m - p), dpi)
    pattern.draw_strip(page, (W - m - p, m + p, W - m, H - m - p), dpi)

    ix, iy = m + p, m + p  # image area origin
    rect = tiling.tile_rect_mm(layout, src.width, src.height, row, col)
    box = tiling.tile_crop_box(layout, src.width, src.height, row, col)
    if rect and box:
        x0, y0 = ix + _px(rect[0], dpi), iy + _px(rect[1], dpi)
        size = (max(1, _px(rect[2], dpi) - _px(rect[0], dpi)),
                max(1, _px(rect[3], dpi) - _px(rect[1], dpi)))
        piece = src.crop(box).convert("RGB").resize(size, Image.Resampling.LANCZOS)
        page.paste(piece, (x0, y0))

    # small label over the image, so it survives trimming the pattern strip
    font = ImageFont.load_default(size=max(8, _px(2.1, dpi)))  # ~6 pt
    # the built-in font has no en dash glyph
    text = tiling.tile_label(image_id, row, col).replace("–", "-")
    d = ImageDraw.Draw(page)
    pad = _px(0.5, dpi)
    tx, ty = ix + _px(1, dpi), iy + _px(1, dpi)
    l, t, r, b = d.textbbox((tx, ty), text, font=font)
    d.rectangle((l - pad, t - pad, r + pad, b + pad), fill=pattern.WHITE)
    d.text((tx, ty), text, fill=pattern.K, font=font)
    return page


def page_bytes(page: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "image/jpeg":
        page.save(buf, "JPEG", quality=92, dpi=(300, 300))
    elif fmt == "application/pdf":
        page.save(buf, "PDF", resolution=300)
    else:
        raise ValueError(f"unsupported format {fmt}")
    return buf.getvalue()
