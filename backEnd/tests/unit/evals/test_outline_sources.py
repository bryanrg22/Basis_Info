"""``evals.outline_sources`` (EVAL_REPORT 172): the ways of combining two outlines have
closed-form answers on rectangles, a thinned read keeps the share asked for, the density bands
are the ones the report names, and the laser's methods are the product's own shells."""

from __future__ import annotations

import math

import numpy as np
import pytest

from basis.geo import outline as ol
from basis.geo import shell
from evals import outline_sources as src

from ..geo import roofs as R
from ..geo.test_parcels_and_lidar import LAT, LON, box_m

Ring = list[tuple[float, float]]


def rect(x0: float, y0: float, w: float, h: float) -> Ring:
    return [(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)]


def test_placed_moves_a_shape_onto_another_without_turning_or_sizing_it() -> None:
    """Within the shift search's reach (``outline_sam.REACH_M``)."""
    got = src.placed(rect(2, 1.5, 16, 10), rect(0, 0, 16, 10))
    assert ol.signed_area(got) == pytest.approx(160.0)
    assert np.asarray(got) == pytest.approx(np.asarray(rect(0, 0, 16, 10)), abs=0.3)
    assert src.placed([], rect(0, 0, 1, 1)) == [] and src.placed(rect(0, 0, 1, 1), []) == []


def test_sized_takes_the_other_ring_s_area() -> None:
    got = src.sized(rect(5, 5, 8, 5), rect(0, 0, 16, 10))
    assert ol.signed_area(got) == pytest.approx(160.0, rel=1e-6)
    assert R.right_angles(got) == 4


def test_squared_along_turns_a_ragged_ring_to_the_laser_s_directions() -> None:
    c, s = math.cos(math.radians(20)), math.sin(math.radians(20))
    laser = [(c * x - s * y, s * x + c * y) for x, y in rect(0, 0, 16, 10)]
    ragged = [(x + 0.1 * math.sin(7 * x), y) for x, y in ol.densify(laser, 1.0)]
    got = src.squared_along(ol.ccw(ragged), laser)
    assert R.right_angles(got) == len(got) >= 4
    assert math.degrees(ol.dominant_direction(got)) == pytest.approx(20.0, abs=0.5)


def test_snapped_moves_each_edge_onto_the_photo_s_edge_beside_it() -> None:
    laser = rect(0, 0, 16, 10)
    photo = rect(-0.5, 0, 16.5, 10.6)  # west 0.5 m out, north 0.6 m out
    got = src.snapped(laser, photo)
    assert ol.signed_area(got) == pytest.approx(16.5 * 10.6, rel=0.01)
    # A photo edge farther than the reach leaves the laser's edge where it is.
    far = src.snapped(laser, rect(-3, 0, 19, 10))
    assert min(x for x, _ in far) == pytest.approx(0.0)
    assert src.snapped(laser, []) == laser


def test_combinations_name_only_what_the_house_has() -> None:
    sq = rect(0, 0, 16, 10)
    got = src.combinations({"squared": sq}, 20.0)
    assert set(got) == {"squared|footprint", "by density 3", "by density 6"}
    assert got["by density 3"] == sq
    sam = rect(0.3, 0.2, 15, 10)
    both = src.combinations({"squared": sq, "sam_house": sam}, 2.0)
    assert both["by density 3"] == both["samsq@squared"]  # sparse: the photo's shape
    dense = src.combinations({"squared": sq, "sam_house": sam}, 20.0)
    assert dense["by density 6"] == sq
    fp = rect(40, 40, 10, 10)  # the footprint misses the laser outline: the photo's shape
    missed = src.combinations({"squared": sq, "sam_house": sam, "footprint": fp}, 20.0)
    assert missed["squared|footprint"] == missed["samsq@squared"]


def test_a_thinned_read_keeps_the_share_asked_for() -> None:
    pts = R.shell_points(*R.scatter(R.RECTANGLE))
    half = src.thinned(pts, 0.5, 11)
    assert half.x.size == pytest.approx(pts.x.size * 0.5, rel=0.03)
    assert src.thinned(pts, 1.0, 11) is pts
    assert np.array_equal(src.thinned(pts, 0.5, 11).x, half.x)  # the seed fixes it


@pytest.mark.parametrize(
    ("d", "band"),
    [(None, "unknown"), (0.5, "0 to 3"), (3.0, "3 to 6"), (7.8, "6 to 12"), (45.0, "24 and over")],
)
def test_density_bands(d: float | None, band: str) -> None:
    assert src.band_of(d) == band


def test_the_laser_methods_are_the_product_s_own_shells() -> None:
    pts = R.shell_points(*R.scatter(R.L_SHAPE, deg=17.0))
    got = src.laser(pts, LON, LAT, box_m(40), None)
    assert set(got) == set(src.LIDAR)
    for how, s in got.items():
        assert src.drafted(s)
        assert s.outline_method == how
        want = shell.derive_kept(
            pts,
            LON,
            LAT,
            box_m(40),
            None,
            when=src.KEEP,
            shift_m=src.datum.lidar_shift_m(LAT, LON),
            outline=how,  # type: ignore[arg-type]
            **src.SETTINGS,
        ).shell
        assert s == want
    d = src.density(got["grid"])
    assert d is not None and d == pytest.approx(6.0, rel=0.15)
