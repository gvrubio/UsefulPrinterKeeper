"""Pure layout maths: how a source image is spread over a grid of A4 tiles."""
from dataclasses import dataclass

A4_MM = (210.0, 297.0)


@dataclass(frozen=True)
class Layout:
    rows: int
    cols: int
    orientation: str  # 'P' | 'L'
    tile_w_mm: float  # image area of one tile (page minus margin and pattern strip)
    tile_h_mm: float
    scale_px_per_mm: float  # source pixels per printed mm
    offset_mm: tuple[float, float]  # top-left of the image inside the poster (centred)


def image_area_mm(orientation: str, margin_mm: float, pattern_mm: float) -> tuple[float, float]:
    w, h = A4_MM if orientation == "P" else A4_MM[::-1]
    border = 2 * (margin_mm + pattern_mm)
    return (w - border, h - border)


def plan_layout(img_w: int, img_h: int, rows: int, cols: int,
                margin_mm: float, pattern_mm: float) -> Layout:
    """Contain-fit the image; pick grid (rows x cols or swapped) and tile orientation
    giving the largest printed image. Ties keep the given grid, then portrait."""
    best = None
    for r, c in ((rows, cols), (cols, rows)):
        for o in "PL":
            tw, th = image_area_mm(o, margin_mm, pattern_mm)
            mm_per_px = min(c * tw / img_w, r * th / img_h)
            if best is None or mm_per_px > best[0] + 1e-9:
                best = (mm_per_px, r, c, o, tw, th)
    _, r, c, o, _, _ = best
    return fixed_layout(img_w, img_h, r, c, o, margin_mm, pattern_mm)


def fixed_layout(img_w: int, img_h: int, rows: int, cols: int, orientation: str,
                 margin_mm: float, pattern_mm: float) -> Layout:
    """Layout for an already chosen grid and orientation (margins may differ at print time)."""
    tw, th = image_area_mm(orientation, margin_mm, pattern_mm)
    mm_per_px = min(cols * tw / img_w, rows * th / img_h)
    off = ((cols * tw - img_w * mm_per_px) / 2, (rows * th - img_h * mm_per_px) / 2)
    return Layout(rows, cols, orientation, tw, th, 1 / mm_per_px, off)


def tile_rect_mm(layout: Layout, img_w: int, img_h: int, row: int, col: int):
    """Part of the tile's image area covered by the picture, in mm relative to the
    tile's top-left, or None when the tile is all blank."""
    ox, oy = layout.offset_mm
    iw, ih = img_w / layout.scale_px_per_mm, img_h / layout.scale_px_per_mm
    tx, ty = col * layout.tile_w_mm, row * layout.tile_h_mm
    x0, y0 = max(tx, ox), max(ty, oy)
    x1, y1 = min(tx + layout.tile_w_mm, ox + iw), min(ty + layout.tile_h_mm, oy + ih)
    if x1 - x0 < 1e-6 or y1 - y0 < 1e-6:
        return None
    return (x0 - tx, y0 - ty, x1 - tx, y1 - ty)


def tile_crop_box(layout: Layout, img_w: int, img_h: int, row: int, col: int):
    rect = tile_rect_mm(layout, img_w, img_h, row, col)
    if rect is None:
        return None
    ox, oy = layout.offset_mm
    tx, ty = col * layout.tile_w_mm, row * layout.tile_h_mm
    s = layout.scale_px_per_mm
    x0 = max(0, round((rect[0] + tx - ox) * s))
    y0 = max(0, round((rect[1] + ty - oy) * s))
    x1 = min(img_w, round((rect[2] + tx - ox) * s))
    y1 = min(img_h, round((rect[3] + ty - oy) * s))
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def effective_dpi(layout: Layout) -> float:
    return layout.scale_px_per_mm * 25.4


def tile_label(image_id: int, row: int, col: int) -> str:
    return f"Image {image_id} – {chr(65 + row)}{col + 1}"
