"""``GEO_SHELL_SIDE_GRADES`` (EVAL_REPORT 153): the ground at each side of the building against
the building's one ground, and the side's own wall height it gives where the lot slopes.
Synthetic clouds whose ground is known; no network."""

from __future__ import annotations

import itertools
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.api.routes.property_public import _lidar_out, _shell_out
from basis.geo import facade as fc
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig

from .test_facade_sides import lonlat_ring
from .test_gather import servers, setup, shell_points
from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, points, stack

NAMED = [("north", 0.0), ("east", 90.0), ("south", 180.0), ("west", 270.0)]


def house_on(
    ground: Any,
    *,
    drop: Any = None,
    seed: int = 3,
    count: int = 25600,
) -> list[np.ndarray]:
    """The default house of :func:`tests.unit.geo.test_shell.cloud` (16 x 10 m walls, 0.5 m
    overhang, its eave 3 m above elevation 100) on ground whose elevation is ``ground(e, n)``;
    ``drop(e, n)`` marks ground points to leave out."""
    rng = np.random.default_rng(seed)
    e = rng.uniform(-40, 40, count)
    n = rng.uniform(-40, 40, count)
    keep = ~((np.abs(e) <= 8.5) & (np.abs(n) <= 5.5))
    if drop is not None:
        keep &= ~drop(e, n)
    e, n = e[keep], n[keep]
    ones = np.ones(e.size, dtype=np.int64)
    z = ground(e, n) + rng.normal(0, 0.02, e.size)
    return stack(cloud(ground=False), [e, n, z, ones * lidar.GROUND, ones, ones])


def read(cols: list[np.ndarray], **kw: Any) -> tuple[shell.Shell, dict[str, shell.SideGrade]]:
    pts = points(cols)
    s = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    return s, {g.side: g for g in shell.side_grades(pts, LON, LAT, s, NAMED, **kw)}


def level(e: np.ndarray, n: np.ndarray) -> np.ndarray:
    return np.full(e.shape, 100.0)


def falling_east(e: np.ndarray, n: np.ndarray) -> np.ndarray:
    return 100.0 - 0.2 * e  # 1 in 5: the east side's ground is lower


# ------------------------------------------------------------------ the sides' ground


def test_on_level_ground_every_side_is_the_buildings_ground() -> None:
    s, got = read(house_on(level))
    assert s.code is None and s.eave_main_m == pytest.approx(3.0, abs=0.05)
    assert set(got) == {"north", "east", "south", "west"}
    for g in got.values():
        assert g.grade_m == pytest.approx(0.0, abs=0.02) and g.points > 50
        assert fc.side_height_m(s.eave_main_m, g.grade_m) == s.eave_main_m  # the rule: no change


def test_on_a_slope_the_downhill_side_is_lower_and_the_uphill_side_higher() -> None:
    s, got = read(house_on(falling_east))
    assert s.eave_main_m is not None and s.ground_elevation_m == pytest.approx(100.0, abs=0.1)
    # The strip is 0.5 to 2 m outside the roof outline (8.5 m from the centre): its middle is
    # 9.75 m out, so the east side's ground is 0.2 x 9.75 = 1.95 m below the centre's.
    assert got["east"].grade_m == pytest.approx(-1.95, abs=0.15)
    assert got["west"].grade_m == pytest.approx(+1.95, abs=0.15)
    # The sides that run down the slope hold the whole fall: their median is the middle's.
    assert got["north"].grade_m == pytest.approx(0.0, abs=0.25)
    assert got["south"].grade_m == pytest.approx(0.0, abs=0.25)
    east = fc.side_height_m(s.eave_main_m, got["east"].grade_m)
    west = fc.side_height_m(s.eave_main_m, got["west"].grade_m)
    assert east == pytest.approx(s.eave_main_m + 1.95, abs=0.15)  # the downhill wall is taller
    assert west == pytest.approx(s.eave_main_m - 1.95, abs=0.15)
    assert fc.side_height_m(s.eave_main_m, got["north"].grade_m) == s.eave_main_m


def test_a_wider_strip_reads_ground_farther_from_the_wall() -> None:
    assert shell.SIDE_GRADE_STRIP_M == (0.5, 2.0)
    _, near = read(house_on(falling_east))
    _, far = read(house_on(falling_east), strip_m=(0.5, 5.0))
    assert far["east"].grade_m == pytest.approx(-0.2 * 11.25, abs=0.15)
    assert abs(near["east"].grade_m or 0) < abs(far["east"].grade_m or 0)
    assert near["east"].points < far["east"].points


def test_a_side_with_no_ground_points_has_no_ground_and_keeps_the_buildings_height() -> None:
    # Paving, water or a neighbour's roof east of the house: no ground-class point within 6 m,
    # and nothing is borrowed from farther out.
    def paved(e: np.ndarray, n: np.ndarray) -> np.ndarray:
        return (e > 8.5) & (e < 15.0) & (np.abs(n) < 12.0)

    s, got = read(house_on(falling_east, drop=paved))
    assert got["east"].grade_m is None and got["east"].points < shell.SIDE_GRADE_MIN_POINTS
    # The west side's ground is where it was (2.25 m above the centre's); the building's one
    # ground moved, because the low ground east of the house is no longer in its ring.
    assert s.eave_main_m is not None and s.ground_elevation_m is not None
    assert got["west"].grade_m is not None
    assert got["west"].grade_m + s.ground_elevation_m == pytest.approx(101.95, abs=0.15)
    assert fc.side_height_m(s.eave_main_m, got["east"].grade_m) == s.eave_main_m


def test_the_ring_either_way_round_and_the_datum_shift_give_the_same_ground() -> None:
    cols = house_on(falling_east)
    pts = points(cols)
    s = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    first = shell.side_grades(pts, LON, LAT, s, NAMED)
    turned = replace(s, roof_outline_m=tuple(reversed(s.roof_outline_m)))
    assert shell.side_grades(pts, LON, LAT, turned, NAMED) == first
    # The points 1.2 m west of where the outline is placed (GEO_LIDAR_DATUM): the shell places
    # the outline east by the shift, and the sides' ground is read in the points' own frame.
    moved = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5, shift_m=(1.2, 0.0))
    assert moved.datum_shift_m == (1.2, 0.0)
    again = {g.side: g for g in shell.side_grades(pts, LON, LAT, moved, NAMED)}
    for g in first:
        assert again[g.side].grade_m == pytest.approx(g.grade_m, abs=0.05)


def test_many_points_are_read_in_pieces_to_the_same_answer() -> None:
    # Over one piece (4096 ground points near the building): the same medians as a brute read.
    cols = house_on(falling_east, count=400_000)
    pts = points(cols)
    s = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    got = {g.side: g for g in shell.side_grades(pts, LON, LAT, s, NAMED)}
    assert sum(g.points for g in got.values()) > 4096  # more than one piece
    e, n, z, cls = cols[0], cols[1], cols[2], cols[3]
    ring = np.asarray(s.roof_outline_m)
    east_edge = ring[:, 0].max()
    strip = (cls == lidar.GROUND) & (e >= east_edge + 0.5) & (e <= east_edge + 2.0)
    strip &= (n >= ring[:, 1].min()) & (n <= ring[:, 1].max())  # beside the wall, not the corners
    assert s.ground_elevation_m is not None
    brute = float(np.median(z[strip])) - s.ground_elevation_m
    assert got["east"].grade_m == pytest.approx(brute, abs=0.1)


def test_a_corners_ground_is_split_between_its_two_sides() -> None:
    # Ground only beyond the north-east corner, 1 m out along the diagonal and beside it:
    # the points north of the diagonal are the north side's, those east of it the east side's.
    pts_cols = house_on(level)
    pts = points(pts_cols)
    s = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    ring = np.asarray(s.roof_outline_m)
    cx, cy = ring[:, 0].max(), ring[:, 1].max()  # the corner
    rng = np.random.default_rng(9)
    e = cx + rng.uniform(0.0, 1.4, 4000)
    n = cy + rng.uniform(0.0, 1.4, 4000)
    z = np.where(n - cy > e - cx, 101.0, 99.0)  # north of the diagonal 1 m up, east 1 m down
    ones = np.ones(e.size, dtype=np.int64)
    only = stack(cloud(ground=False), [e, n, z, ones * lidar.GROUND, ones, ones])
    at = shell.side_grades(points(only), LON, LAT, s, NAMED)
    got = {g.side: g for g in at}
    assert got["north"].grade_m == pytest.approx(1.0, abs=0.02)
    assert got["east"].grade_m == pytest.approx(-1.0, abs=0.02)
    assert got["north"].points == pytest.approx(got["east"].points, rel=0.15)
    assert got["south"].points == 0 and got["west"].points == 0
    # The outline started at another corner, or the other way round: the same split.
    for ring_again in (
        s.roof_outline_m[2:] + s.roof_outline_m[:2],
        tuple(reversed(s.roof_outline_m)),
    ):
        again = shell.side_grades(
            points(only), LON, LAT, replace(s, roof_outline_m=ring_again), NAMED
        )
        assert again == at
    # corners="skip": the ground beyond a corner is nobody's.
    skipped = shell.side_grades(points(only), LON, LAT, s, NAMED, corners="skip")
    assert [g.points for g in skipped] == [0, 0, 0, 0]


def test_an_outline_of_many_corners_keeps_its_ground_when_corners_are_split() -> None:
    # The same house with its outline stepped every half metre (what an unsimplified grid
    # outline looks like): most ground is nearest a step's corner. Split, a side still reads
    # it; skipped, most of it is lost.
    pts = points(house_on(falling_east))
    s = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    ring = np.asarray(s.roof_outline_m)
    x0, x1, y0, y1 = ring[:, 0].min(), ring[:, 0].max(), ring[:, 1].min(), ring[:, 1].max()
    east_steps: list[tuple[float, float]] = []
    for i, y in enumerate(np.arange(y0, y1, 0.5)):
        x = x1 - (0.25 if i % 2 else 0.0)
        east_steps += [(x, float(y)), (x, float(min(y + 0.5, y1)))]
    stepped = replace(s, roof_outline_m=((x0, y0), *east_steps, (x0, y1)))
    plain = {g.side: g for g in shell.side_grades(pts, LON, LAT, s, NAMED)}
    split = {g.side: g for g in shell.side_grades(pts, LON, LAT, stepped, NAMED)}
    skip = {g.side: g for g in shell.side_grades(pts, LON, LAT, stepped, NAMED, corners="skip")}
    assert split["east"].grade_m == pytest.approx(plain["east"].grade_m, abs=0.1)
    assert split["east"].points == pytest.approx(plain["east"].points, rel=0.2)
    assert skip["east"].points < 0.8 * split["east"].points


def extra(e: Any, n: Any, z: float, cls: int) -> list[np.ndarray]:
    e, n = np.asarray(e, dtype=float), np.asarray(n, dtype=float)
    ones = np.ones(e.size, dtype=np.int64)
    return [e, n, np.full(e.size, z), ones * cls, ones, ones]


def test_only_ground_points_in_the_strip_count() -> None:
    base = house_on(level)
    s, plain = read(base)
    ring = np.asarray(s.roof_outline_m)
    east = float(ring[:, 0].max())
    rng = np.random.default_rng(4)
    n = rng.uniform(-4.0, 4.0, 600)
    # Ground-class points 3 m low: under the roof (a crawl space the scan saw through a gap),
    # and in the first half metre outside the outline (under the eave's drip line).
    under = extra(east - rng.uniform(0.6, 1.9, 600), n, 97.0, lidar.GROUND)
    at_the_eave = extra(east + rng.uniform(0.05, 0.45, 600), n, 97.0, lidar.GROUND)
    # Shrubs in the strip, 2 m up: not ground.
    shrubs = extra(east + rng.uniform(0.6, 1.9, 600), n, 102.0, 5)
    for more in (under, at_the_eave, shrubs):
        pts = points(stack(base, more))
        got = {g.side: g for g in shell.side_grades(pts, LON, LAT, s, NAMED)}
        for side, g in got.items():  # every side: a point under the roof lies inward of it
            assert g.grade_m == pytest.approx(plain[side].grade_m, abs=0.02)
            assert g.points == plain[side].points
    # The same low points inside the strip are that side's ground.
    low = extra(east + rng.uniform(0.6, 1.9, 600), n, 97.0, lidar.GROUND)
    got = {g.side: g for g in shell.side_grades(points(stack(base, low)), LON, LAT, s, NAMED)}
    assert got["east"].grade_m == pytest.approx(-3.0, abs=0.05)


def test_a_side_needs_five_ground_points() -> None:
    # No ground but a few points east of the house, 1 m low.
    s, _ = read(house_on(level))
    east = float(np.asarray(s.roof_outline_m)[:, 0].max())
    for count, want in ((4, None), (5, -1.0)):
        few = extra([east + 1.0] * count, np.linspace(-2.0, 2.0, count), 99.0, lidar.GROUND)
        pts = points(stack(cloud(ground=False), few))
        got = {g.side: g for g in shell.side_grades(pts, LON, LAT, s, NAMED)}
        assert got["east"].points == count
        assert got["east"].grade_m == (None if want is None else pytest.approx(want, abs=0.01))
    assert shell.SIDE_GRADE_MIN_POINTS == 5


def test_no_outline_no_ground_or_no_sides_reads_nothing() -> None:
    pts = points(house_on(level))
    s = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    assert shell.side_grades(pts, LON, LAT, s, []) == ()
    bare = replace(s, roof_outline_m=())
    assert [g.grade_m for g in shell.side_grades(pts, LON, LAT, bare, NAMED)] == [None] * 4
    unknown = replace(s, ground_elevation_m=None)
    got = shell.side_grades(pts, LON, LAT, unknown, NAMED)
    assert [(g.side, g.grade_m, g.points) for g in got] == [(n, None, 0) for n, _ in NAMED]


def test_a_turned_house_reads_its_own_sides() -> None:
    # The sides of an outline are square to its main axis, not to the compass: a side whose
    # normal is 20 degrees east of north still takes the edges that face it.
    pts = points(house_on(falling_east))
    s = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    turned = [("north", 20.0), ("east", 110.0), ("south", 200.0), ("west", 290.0)]
    got = {g.side: g for g in shell.side_grades(pts, LON, LAT, s, turned)}
    assert got["east"].grade_m == pytest.approx(-1.95, abs=0.15)
    assert got["east"].azimuth_deg == 110.0


# ------------------------------------------------------------------ the rule


@pytest.mark.parametrize(
    ("grade", "want"),
    [
        (None, 3.0),  # no ground read at that side
        (0.0, 3.0),
        (0.49, 3.0),  # a level lot's noise
        (-0.49, 3.0),
        (0.5, 2.5),  # the side's ground higher: a shorter wall
        (-0.5, 3.5),  # lower: a taller wall
        (-2.0, 5.0),
    ],
)
def test_a_side_has_its_own_height_only_where_its_ground_is_half_a_metre_off(
    grade: float | None, want: float
) -> None:
    assert fc.SIDE_GRADE_MIN_M == 0.5
    assert fc.side_height_m(3.0, grade) == pytest.approx(want)


@pytest.mark.parametrize(
    ("grade", "want"),
    [
        (None, 3.0),  # no ground read at that side
        (0.0, 3.0),
        (0.25, 3.0),  # where the ramp starts: nothing yet
        (-0.25, 3.0),
        (0.3, 3.0 - 0.2 * 0.3),  # a fifth of the way up the ramp: a fifth of the ground
        (-0.375, 3.0 + 0.5 * 0.375),  # half way
        (-0.46, 3.0 + 0.84 * 0.46),  # the side today's line leaves at the building's height
        (0.5, 2.5),  # the top: all of it, as the line gives
        (-0.5, 3.5),
        (-2.0, 5.0),
    ],
)
def test_the_ramp_takes_a_rising_share_of_a_sides_ground(grade: float | None, want: float) -> None:
    assert fc.SIDE_GRADE_RAMP_M == (0.25, 0.5)
    assert fc.side_height_m(3.0, grade, "ramp") == pytest.approx(want)
    # From the top of the ramp on, the two rules are one; the default is the line.
    if grade is None or abs(grade) >= 0.5 or abs(grade) <= 0.25:
        assert fc.side_height_m(3.0, grade, "ramp") == fc.side_height_m(3.0, grade)
    assert fc.side_height_m(3.0, grade) == fc.side_height_m(3.0, grade, "line")


def test_the_ramp_has_no_step() -> None:
    steps = [fc.side_height_m(3.0, -g / 1000.0, "ramp") for g in range(0, 801)]
    assert max(b - a for a, b in itertools.pairwise(steps)) < 0.004  # the line steps 0.5 m
    assert all(b >= a for a, b in itertools.pairwise(steps))  # lower ground: never shorter
    line = [fc.side_height_m(3.0, -g / 1000.0) for g in range(0, 801)]
    assert max(b - a for a, b in itertools.pairwise(line)) == pytest.approx(0.5, abs=0.002)


def test_the_rule_is_read_from_the_stored_record() -> None:
    grades = (shell.SideGrade("east", 90.0, -0.4, 95),)
    plain = shell.side_grades_record(grades)
    assert "rule" not in plain and fc.side_grade_rule(plain) == "line"
    assert plain == shell.side_grades_record(grades, strip_m=shell.SIDE_GRADE_STRIP_M, rule="line")
    marked = shell.side_grades_record(grades, strip_m=shell.SIDE_GRADE_RAMP_STRIP_M, rule="ramp")
    assert marked["rule"] == "ramp" and marked["strip_m"] == [0.5, 3.0]
    assert marked["sides"] == plain["sides"] and marked["method"] == plain["method"]
    assert fc.side_grade_rule(marked) == "ramp"
    for odd in (None, [], "ramp", {"rule": "RAMP"}, {"rule": None}, {"rule": "slope"}, {}):
        assert fc.side_grade_rule(odd) == "line"


# ------------------------------------------------------------------ the record and the API


def test_the_record_and_what_the_api_shows() -> None:
    grades = (
        shell.SideGrade("north", 0.0, 0.04, 210),
        shell.SideGrade("east", 90.0, -1.7812, 95),
        shell.SideGrade("south", 180.0, None, 2),
        shell.SideGrade("west", 270.0, 0.6, 80),
    )
    kept = shell.side_grades_record(grades)
    assert kept["method"].startswith("basis.geo.shell.side_grades")
    assert kept["strip_m"] == [0.5, 2.0]
    assert kept["sides"][1] == {
        "side": "east",
        "azimuth_deg": 90.0,
        "grade_m": -1.781,
        "points": 95,
    }
    record = {
        "code": None,
        "wall_outline": lonlat_ring(12.0, 8.0),
        "overhang_m": 0.4572,
        "perimeter_m": 40.0,
        "eave_main_m": 3.3,
        "side_grades": kept,
    }
    shown = _shell_out(record)
    assert shown is not None
    by = {s["side"]: s for s in shown["sides"]}  # type: ignore[union-attr]
    assert (by["north"]["grade_m"], by["north"]["wall_height_m"]) == (0.04, 3.3)
    assert by["east"]["grade_m"] == -1.781
    assert by["east"]["wall_height_m"] == pytest.approx(5.081)
    assert (by["south"]["grade_m"], by["south"]["wall_height_m"]) == (None, 3.3)
    assert by["west"]["grade_m"] == 0.6 and by["west"]["wall_height_m"] == pytest.approx(2.7)
    assert shown["eave_main_m"] == 3.3  # the building's one height is still served
    # The same sides stored for the ramp (EVAL_REPORT 200): the route reads the mark.
    near = (
        shell.SideGrade("north", 0.0, 0.04, 210),
        shell.SideGrade("east", 90.0, -0.46, 95),
        shell.SideGrade("south", 180.0, None, 2),
        shell.SideGrade("west", 270.0, 0.6, 80),
    )
    by_line = _shell_out({**record, "side_grades": shell.side_grades_record(near)})
    ramp = shell.side_grades_record(near, strip_m=shell.SIDE_GRADE_RAMP_STRIP_M, rule="ramp")
    by_ramp = _shell_out({**record, "side_grades": ramp})
    assert by_line is not None and by_ramp is not None
    line_sides = {s["side"]: s for s in by_line["sides"]}  # type: ignore[union-attr]
    ramp_sides = {s["side"]: s for s in by_ramp["sides"]}  # type: ignore[union-attr]
    assert line_sides["east"]["wall_height_m"] == 3.3  # 0.46 m: under the line
    assert ramp_sides["east"]["wall_height_m"] == pytest.approx(3.3 + 0.84 * 0.46)
    assert ramp_sides["east"]["grade_m"] == -0.46
    for name in ("north", "south", "west"):
        assert ramp_sides[name] == line_sides[name]
    # A shell stored before the setting, or with it off: the sides as they were.
    plain = _shell_out({k: v for k, v in record.items() if k != "side_grades"})
    assert plain is not None
    assert all(set(s) == {"side", "azimuth_deg", "width_m", "edges"} for s in plain["sides"])  # type: ignore[union-attr]
    # No main eave: nothing to give a side.
    no_eave = _shell_out({**record, "eave_main_m": None})
    assert no_eave is not None and all("wall_height_m" not in s for s in no_eave["sides"])  # type: ignore[union-attr]
    # A record whose sides are not rows is read as none.
    odd = _shell_out({**record, "side_grades": {"sides": ["east", None]}})
    assert odd is not None and all("grade_m" not in s for s in odd["sides"])  # type: ignore[union-attr]


def test_the_response_model_carries_the_sides_own_heights() -> None:
    summary = {
        "project": "XX_2018",
        "year": 2018,
        "points": 1,
        "density_per_m2": 1.0,
        "building": None,
        "code": None,
        "credit": "USGS 3DEP",
        "terms_class": "public-domain",
        "terms_url": "https://www.usgs.gov/",
        "shell": {
            "code": None,
            "wall_outline": lonlat_ring(12.0, 8.0),
            "eave_main_m": 3.0,
            "side_grades": shell.side_grades_record((shell.SideGrade("east", 90.0, -1.0, 60),)),
        },
    }
    out = _lidar_out(summary)
    assert out is not None and out.shell is not None
    by = {s.side: s for s in out.shell.sides}
    assert (by["east"].grade_m, by["east"].wall_height_m) == (-1.0, 4.0)
    assert (by["west"].grade_m, by["west"].wall_height_m) == (None, None)  # not read: not given


# ------------------------------------------------------------------ the gather and settings


async def test_the_gather_keeps_the_sides_ground_beside_the_shell_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def found(*_a: Any, **_kw: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read_points(
        _c: Any, lon: float, lat: float, box: Any, **_kw: Any
    ) -> shell.PointsRead:
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read_points)
    base = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)

    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**base))  # type: ignore[arg-type]
    assert await gatherer.run(gid) == "succeeded"
    plain = store.finished[gid]["lidar"]["shell"]
    assert "side_grades" not in plain

    on = GatherConfig(**base, shell_side_grades="read")  # type: ignore[arg-type]
    store, gatherer, gid, _ = setup(tmp_path, servers(), on)
    assert await gatherer.run(gid) == "succeeded"
    got = store.finished[gid]["lidar"]["shell"]
    kept = got["side_grades"]
    assert [s["side"] for s in kept["sides"]] == ["north", "east", "south", "west"]
    assert all(abs(s["grade_m"]) < 0.05 and s["points"] >= 20 for s in kept["sides"])  # flat ground
    drop = {"side_grades", "seconds"}
    assert {k: v for k, v in got.items() if k not in drop} == {
        k: v for k, v in plain.items() if k not in drop
    }  # the shell itself is the shell it was
    out = _lidar_out(store.finished[gid]["lidar"])
    assert out is not None and out.shell is not None
    assert all(s.wall_height_m == out.shell.eave_main_m for s in out.shell.sides)
    assert kept["strip_m"] == [0.5, 2.0] and "rule" not in kept
    assert "GEO_SHELL_SIDE_GRADE_RULE" not in store.finished[gid]["lidar"]["settings"]

    # GEO_SHELL_SIDE_GRADE_RULE=line is the gather above, to the member.
    line = GatherConfig(**base, shell_side_grades="read", shell_side_grade_rule="line")  # type: ignore[arg-type]
    store, gatherer, gid, _ = setup(tmp_path, servers(), line)
    assert await gatherer.run(gid) == "succeeded"
    same = store.finished[gid]["lidar"]
    assert same["shell"]["side_grades"] == kept and same["settings"] == on.lidar_settings()

    # ramp: the ground read a metre deeper, the record and the settings marked.
    ramp = GatherConfig(**base, shell_side_grades="read", shell_side_grade_rule="ramp")  # type: ignore[arg-type]
    store, gatherer, gid, _ = setup(tmp_path, servers(), ramp)
    assert await gatherer.run(gid) == "succeeded"
    deep = store.finished[gid]["lidar"]
    marked = deep["shell"]["side_grades"]
    assert marked["rule"] == "ramp" and marked["strip_m"] == [0.5, 3.0]
    assert [s["side"] for s in marked["sides"]] == ["north", "east", "south", "west"]
    assert all(
        m["points"] > k["points"] for m, k in zip(marked["sides"], kept["sides"], strict=True)
    )
    assert deep["settings"]["GEO_SHELL_SIDE_GRADE_RULE"] == "ramp"
    assert {k: v for k, v in deep["shell"].items() if k not in drop} == {
        k: v for k, v in plain.items() if k not in drop
    }  # the shell itself is still the shell it was

    # The rule alone, with the sides' ground off: nothing is read and nothing is marked.
    alone = GatherConfig(**base, shell_side_grade_rule="ramp")  # type: ignore[arg-type]
    store, gatherer, gid, _ = setup(tmp_path, servers(), alone)
    assert await gatherer.run(gid) == "succeeded"
    assert "side_grades" not in store.finished[gid]["lidar"]["shell"]


def test_the_setting_and_its_default() -> None:
    from basis.config import Settings

    plain = Settings(_env_file=None, env="test")
    assert plain.geo_shell_side_grades == "read"
    assert GatherConfig.of(plain).shell_side_grades == "read"
    assert GatherConfig().shell_side_grades == "off"  # the gatherer alone: the shell as it was
    other = Settings(_env_file=None, env="test", geo_shell_side_grades="off")
    assert GatherConfig.of(other).shell_side_grades == "off"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_shell_side_grades="walls")  # type: ignore[arg-type]
    # EVAL_REPORT 200: the ramp ships off.
    assert plain.geo_shell_side_grade_rule == "line"
    assert GatherConfig.of(plain).shell_side_grade_rule == "line"
    assert GatherConfig().shell_side_grade_rule == "line"
    ramp = Settings(_env_file=None, env="test", geo_shell_side_grade_rule="ramp")
    assert GatherConfig.of(ramp).shell_side_grade_rule == "ramp"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_shell_side_grade_rule="slope")  # type: ignore[arg-type]
