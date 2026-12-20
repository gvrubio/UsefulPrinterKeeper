import itertools

import pytest

from app import tiling


def test_image_area_portrait():
    assert tiling.image_area_mm("P", 3, 8) == (188, 275)


def test_image_area_landscape():
    assert tiling.image_area_mm("L", 3, 8) == (275, 188)


def _printed_area(layout, w, h):
    return (w / layout.scale_px_per_mm) * (h / layout.scale_px_per_mm)


def test_plan_layout_tall_image_picks_tall_poster():
    lay = tiling.plan_layout(3000, 9000, 2, 3, 3, 8)
    assert lay.rows * lay.tile_h_mm > lay.cols * lay.tile_w_mm


def test_plan_layout_wide_image_swaps_grid():
    w, h = 9000, 6000
    lay = tiling.plan_layout(w, h, 2, 3, 3, 8)
    assert lay.cols >= lay.rows
    best = _printed_area(lay, w, h)
    for (r, c), o in itertools.product([(2, 3), (3, 2)], "PL"):
        tw, th = tiling.image_area_mm(o, 3, 8)
        s = min(c * tw / w, r * th / h)  # mm per px
        assert best >= w * h * s * s - 1e-6


def test_plan_layout_prefers_given_grid_on_tie():
    # square image, square-ish options: given 2x2 grid stays 2x2 and portrait
    lay = tiling.plan_layout(1000, 1000, 2, 2, 3, 8)
    assert (lay.rows, lay.cols) == (2, 2)


@pytest.mark.parametrize("w,h", [(9000, 6000), (3000, 9000), (1234, 987)])
def test_crop_boxes_cover_image(w, h):
    lay = tiling.plan_layout(w, h, 2, 3, 3, 8)
    covered = 0
    for r in range(lay.rows):
        for c in range(lay.cols):
            box = tiling.tile_crop_box(lay, w, h, r, c)
            if box:
                x0, y0, x1, y1 = box
                assert 0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h
                covered += (x1 - x0) * (y1 - y0)
    assert abs(covered - w * h) <= (w + h) * lay.rows * lay.cols


def test_dpi():
    lay = tiling.plan_layout(1880, 2750, 1, 1, 3, 8)
    assert lay.orientation == "P"
    assert tiling.effective_dpi(lay) == pytest.approx(254, rel=0.01)


def test_label():
    assert tiling.tile_label(3, 1, 1) == "Image 3 – B2"


def test_fixed_layout_keeps_choice_with_other_margin():
    chosen = tiling.plan_layout(9000, 6000, 2, 3, 3, 8)
    again = tiling.fixed_layout(9000, 6000, chosen.rows, chosen.cols, chosen.orientation, 5, 8)
    assert (again.rows, again.cols, again.orientation) == (chosen.rows, chosen.cols, chosen.orientation)
    assert again.tile_w_mm == chosen.tile_w_mm - 4
