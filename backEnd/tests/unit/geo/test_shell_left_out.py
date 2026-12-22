"""What a read kept to the footprint leaves out of the first read's roof
(:func:`basis.geo.shell.left_out`, EVAL_REPORT 202), and the plane each point lay on
(``Seen.plane``). Synthetic clouds whose roofs are known; no network."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from basis.geo import lidar, shell

from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, points, stack
from .test_shell_keep import alone, ground, joined, on_record

#: The lean-to: 10 m along the south eave, from it 3.5 m out, rising 7 degrees to the house.
LEAN = (-5.0, -9.0, 5.0, -5.5)


def lean_to(seed: int = 4) -> list[np.ndarray]:
    """The default house with a low roof against its south side that the footprint on record
    does not show: 2.2 m above the ground at its outer edge, 7 degrees."""
    rng = np.random.default_rng(seed)
    west, south, east, north = LEAN
    count = int((east - west) * (north - south) * 8)
    e, n = rng.uniform(west, east, count), rng.uniform(south, north, count)
    z = 100.0 + 2.2 + math.tan(math.radians(7.0)) * (n - south) + rng.normal(0, 0.02, count)
    ones = np.ones(count, dtype=np.int64)
    low = [e, n, z, ones * lidar.BUILDING, ones, ones]
    return stack(cloud(ground=False), low, ground((-8.5, -9.0, 8.5, 5.5)))


def rough_neighbour() -> list[np.ndarray]:
    """The default house and, touching its east eave, building-class points with no plane in
    them (a tree a survey classed as building)."""
    return stack(
        cloud(ground=False),
        cloud(ground=False, roof="rough", centre=(17.0, 0.0), seed=2),
        ground((-8.5, -5.5, 25.5, 5.5)),
    )


def two(
    cols: list[np.ndarray], footprint: Any = None
) -> tuple[shell.Shell, shell.Seen, shell.Shell, shell.Seen]:
    """The first read and the read kept to ``footprint`` (the default house's walls), each
    with what it worked on."""
    a, b = shell.Seen(), shell.Seen()
    pts = points(cols)
    first = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5, seen=a)
    kept = shell.derive_kept(
        pts,
        LON,
        LAT,
        box_m(40),
        footprint if footprint is not None else on_record(),
        when="always",
        overhang_m=0.5,
        seen=b,
    )
    assert kept.note is not None
    return first, a, kept.shell, b


# ------------------------------------------------------------------ the plane of each point


def test_a_read_says_which_plane_each_of_the_buildings_points_lay_on() -> None:
    seen = shell.Seen()
    s = shell.derive(points(alone()), LON, LAT, box_m(40), overhang_m=0.5, seen=seen)
    assert seen.plane is not None and seen.building is not None and seen.east is not None
    assert seen.plane.shape == seen.east.shape and seen.plane.dtype == np.int64
    assert len(s.planes) >= 2 and set(np.unique(seen.plane)) <= {-1, *range(len(s.planes))}
    for q, p in enumerate(s.planes):
        assert int((seen.plane == q).sum()) == p.points
    # No point outside the building is on one of its planes.
    assert (seen.plane[~seen.building] == -1).all()
    assert (seen.plane[seen.building] >= 0).mean() > 0.95


def test_asking_what_a_read_worked_on_does_not_change_the_read() -> None:
    pts = points(lean_to())
    plain = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    watched = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5, seen=shell.Seen())
    assert shell.as_record(plain) == shell.as_record(watched)


def test_a_read_that_finds_no_building_names_no_planes() -> None:
    seen = shell.Seen()
    s = shell.derive(points(ground()), LON, LAT, box_m(40), seen=seen)
    assert s.code is not None and seen.plane is None


# ------------------------------------------------------------------ what is left out


def test_nothing_is_left_out_of_a_house_whose_footprint_shows_all_of_it() -> None:
    out = shell.left_out(*two(alone()))
    assert out is not None and out["points_lost"] == 0 and out["planes"] == []
    assert out["points_first"] > 1000
    assert out["plan_first_m2"] == out["plan_kept_m2"] == pytest.approx(187.0, rel=0.03)
    # With nothing lost there is nothing to describe.
    assert set(out) == {"points_first", "points_lost", "plan_first_m2", "plan_kept_m2", "planes"}


def test_a_neighbours_roof_left_out_is_counted_plane_by_plane() -> None:
    first, a, kept, b = two(joined())
    out = shell.left_out(first, a, kept, b)
    assert out is not None and a.building is not None and b.building is not None
    assert out["points_first"] == int(a.building.sum()) == first.building_points
    assert out["points_lost"] == int((a.building & ~b.building).sum())
    assert out["points_lost"] / out["points_first"] == pytest.approx(0.44, abs=0.05)
    assert out["plan_first_m2"] == pytest.approx(2 * 187.0, rel=0.03)
    # The kept roof ends 2 m past the walls: 16.5 + 2 m of the 11 m deep roof.
    assert out["plan_kept_m2"] == pytest.approx(18.5 * 11.0, rel=0.05)
    # The two gables share their slopes: each of the two planes is cut through, not dropped.
    # (The fit also lays a sliver of a plane along the ridge.)
    slopes = [p for p in out["planes"] if p["plan_m2"] > 20.0]
    assert len(slopes) == 2 and len(out["planes"]) <= 3
    for p in slopes:
        assert p["slope_deg"] == pytest.approx(30.0, abs=1.0)
        assert 0.35 < p["points_lost"] / p["points"] < 0.55
        assert p["plan_m2"] == pytest.approx(187.0, rel=0.06)
    assert sum(p["points_lost"] for p in out["planes"]) <= out["points_lost"]
    assert out["on_planes"] > 0.95
    # The same roof at the same height, a block as deep as the house, away from the kept roof.
    assert out["height_lost_m"] == pytest.approx(out["height_kept_m"], abs=0.3)
    assert out["long_m"] == pytest.approx(0.9 * 15.0, abs=1.5)
    assert out["short_m"] == pytest.approx(0.9 * 11.0, abs=1.0)
    assert out["beside"] < 0.15


def test_a_low_roof_past_the_footprint_is_a_strip_below_the_kept_roof() -> None:
    first, a, kept, b = two(lean_to())
    out = shell.left_out(first, a, kept, b)
    assert out is not None
    # The lean-to runs 3.5 m out from the eave; the margin keeps 1.5 m of it (to 2 m past the
    # walls): 2 m by 10 m is left out.
    assert out["plan_first_m2"] - out["plan_kept_m2"] == pytest.approx(20.0, abs=4.0)
    assert out["long_m"] == pytest.approx(9.0, abs=0.8) and out["short_m"] == pytest.approx(
        1.8, abs=0.4
    )
    low = [p for p in out["planes"] if p["slope_deg"] < 12.0]
    assert len(low) == 1 and low[0]["slope_deg"] == pytest.approx(7.0, abs=1.0)
    assert low[0]["plan_m2"] == pytest.approx(35.0, abs=5.0)
    assert low[0]["points_lost"] / low[0]["points"] == pytest.approx(2.0 / 3.5, abs=0.1)
    # No plane of the house itself loses a point.
    assert all(p["slope_deg"] < 12.0 for p in out["planes"])
    assert out["on_planes"] > 0.95
    assert out["height_lost_m"] == pytest.approx(2.3, abs=0.15)
    assert out["height_kept_m"] > out["height_lost_m"] + 1.5
    # Its inner edge lies against what was kept.
    assert 0.3 < out["beside"] < 0.8


def test_points_with_no_plane_in_them_are_not_on_planes() -> None:
    out = shell.left_out(*two(rough_neighbour()))
    assert out is not None and out["points_lost"] > 500
    assert out["on_planes"] < 0.3


def test_the_record_is_plain_numbers_rounded_for_storing() -> None:
    out = shell.left_out(*two(lean_to()))
    assert out is not None
    again = json.loads(json.dumps(out))
    assert again == out
    for key in ("plan_first_m2", "plan_kept_m2", "height_lost_m", "height_kept_m", "long_m"):
        assert round(out[key], 2) == out[key], key
    assert round(out["on_planes"], 3) == out["on_planes"]
    assert round(out["beside"], 3) == out["beside"]
    assert all(
        isinstance(p["points"], int) and isinstance(p["points_lost"], int) for p in out["planes"]
    )
    assert shell.LEFT_OUT_BESIDE_M == 1.0


def test_the_same_reads_give_the_same_record() -> None:
    assert shell.left_out(*two(lean_to())) == shell.left_out(*two(lean_to()))


@pytest.mark.parametrize("missing", ["building", "plane", "east", "north", "z"])
def test_without_what_a_read_worked_on_there_is_no_record(missing: str) -> None:
    first, a, kept, b = two(joined())
    setattr(a, missing, None)
    assert shell.left_out(first, a, kept, b) is None


def test_reads_of_different_points_are_not_compared() -> None:
    first, a, kept, b = two(joined())
    assert b.building is not None
    b.building = b.building[:-1]
    assert shell.left_out(first, a, kept, b) is None
    first, a, kept, b = two(joined())
    b.building = None
    assert shell.left_out(first, a, kept, b) is None


def test_heights_are_above_the_kept_reads_ground_and_fall_back_to_the_first_reads() -> None:
    first, a, kept, b = two(lean_to())
    level = kept.ground_elevation_m
    assert level is not None and level == pytest.approx(100.0, abs=0.05)
    out = shell.left_out(first, a, kept, b)
    assert out is not None and a.z is not None and a.building is not None and b.building is not None
    lost = a.building & ~b.building
    assert out["height_lost_m"] == round(float(np.median(a.z[lost])) - level, 2)
    # A kept read that could not find its ground: the first read's is used.
    no_ground = replace(kept, ground_elevation_m=None)
    assert shell.left_out(first, a, no_ground, b) == out
    neither = shell.left_out(replace(first, ground_elevation_m=None), a, no_ground, b)
    assert neither is not None and "height_lost_m" not in neither and "long_m" in neither


def test_the_kept_read_is_the_product_s_read_whether_or_not_it_is_watched() -> None:
    pts = points(joined())
    plain = shell.derive_kept(pts, LON, LAT, box_m(40), on_record(), overhang_m=0.5)
    seen = shell.Seen()
    watched = shell.derive_kept(pts, LON, LAT, box_m(40), on_record(), overhang_m=0.5, seen=seen)
    assert plain.note == watched.note and plain.note is not None
    assert shell.as_record(plain.shell) == shell.as_record(watched.shell)
    assert seen.plane is not None and "left_out" not in plain.note
