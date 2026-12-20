"""Test-pattern strip: solid ink patches, ink gradients and fine lines (nozzle-check style)."""
from PIL import Image, ImageDraw

C, M, Y, K = (0, 255, 255), (255, 0, 255), (255, 255, 0), (0, 0, 0)
R, G, B = (255, 0, 0), (0, 255, 0), (0, 0, 255)
SOLIDS = [C, M, Y, K, R, G, B]
WHITE = (255, 255, 255)


def _gradient(color, t):
    # 0 -> white, 1 -> full ink
    return tuple(round(255 - (255 - ch) * t) for ch in color)


def _segment(thickness: int, dpi: int) -> Image.Image:
    """One repeat unit of the pattern, laid out horizontally."""
    px = lambda mm: max(1, round(mm * dpi / 25.4))  # noqa: E731
    solid, grad, lines = px(10), px(30), px(20)
    width = solid * len(SOLIDS) + grad * 4 + lines
    seg = Image.new("RGB", (width, thickness), WHITE)
    d = ImageDraw.Draw(seg)
    x = 0
    for col in SOLIDS:
        d.rectangle((x, 0, x + solid - 1, thickness - 1), fill=col)
        x += solid
    for col in (C, M, Y, K):
        for i in range(grad):
            d.line((x + i, 0, x + i, thickness - 1), fill=_gradient(col, i / (grad - 1)))
        x += grad
    # fine lines: 1 px and 2 px lines in each ink, separated by white
    i = 0
    while x < width:
        col = (K, C, M, Y)[i % 4]
        w = 1 + (i // 4) % 2
        d.rectangle((x, 0, x + w - 1, thickness - 1), fill=col)
        x += w + 3
        i += 1
    return seg


def draw_strip(page: Image.Image, box: tuple[int, int, int, int], dpi: int = 300) -> None:
    """Fill box on page with the pattern; long axis of the box picks the direction."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return
    horizontal = w >= h
    length, thick = (w, h) if horizontal else (h, w)
    seg = _segment(thick, dpi)
    strip = Image.new("RGB", (length, thick), WHITE)
    for x in range(0, length, seg.width):
        strip.paste(seg, (x, 0))
    if not horizontal:
        strip = strip.transpose(Image.Transpose.ROTATE_90)
    page.paste(strip, (x0, y0))
