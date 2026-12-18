"""The squared roof outline (EVAL_REPORT 172; ``GEO_LIDAR_OUTLINE=squared``): rectangles on
cells laid along the building's direction, every edge on the outermost roof points beside it.

The roofs are synthetic and of known shape (:mod:`.roofs`), so every number is against the
truth: corner counts, right angles, area and perimeter of a rectangle, an L, a T, a U, a
courtyard and a terrace at four rotations and three densities; the cases the outline must
refuse (too few points, two pieces, a wall at 45 degrees drawn as a staircase, a ring off the
cells); a tree over the roof; a scan in rows; one point in a hundred left out. With the setting
off the shell and the summary are what they were, and grid, alpha and fitted are unchanged."""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import math
from typing import Any

import numpy as np
import pytest

from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo import outline as ol
from basis.geo.gather import GatherConfig

from . import roofs as R
from .test_parcels_and_lidar import LAT, LON, box_m

Ring = list[tuple[float, float]]


def derived(roof: R.Roof, *, half: float = 40.0, how: str = "squared", **kw: Any) -> shell.Shell:
    pts = R.shell_points(*R.scatter(roof, half=half, **kw))
    return shell.derive(pts, LON, LAT, box_m(half), outline=how)  # type: ignore[arg-type]


def square(
    points: np.ndarray, cell: float = lidar.CELL_M, **kw: Any
) -> tuple[Ring, list[str], np.ndarray]:
    """``squared_outline`` straight on east/north roof points, with the cells the shell
    would make of them."""
    west = float(np.floor(points[:, 0].min() / cell) * cell - 2 * cell)
    south = float(np.floor(points[:, 1].min() / cell) * cell - 2 * cell)
    i = ((points[:, 0] - west) / cell).astype(int)
    j = ((points[:, 1] - south) / cell).astype(int)
    mask = np.zeros((int(i.max()) + 3, int(j.max()) + 3), dtype=bool)
    mask[i, j] = True
    why: list[str] = []
    ring = ol.squared_outline(mask, points, west=west, south=south, cell=cell, why=why, **kw)
    return ring, why, mask


def roof_points(roof: R.Roof, *, deg: float = 0.0, density: float = 6.0, seed: int = 1) -> Any:
    e, n, _, cls = R.scatter(roof, deg=deg, density=density, seed=seed, half=20.0)
    on = cls == lidar.BUILDING
    return np.column_stack([e[on], n[on]])


# ------------------------------------------------------------------ shapes of known truth

ANGLES = (0.0, 17.0, 30.0, 45.0)
SHAPES = (R.RECTANGLE, R.L_SHAPE, R.T_SHAPE, R.U_SHAPE, R.COURTYARD, R.ROW)


@pytest.mark.parametrize("roof", SHAPES, ids=[r.name for r in SHAPES])
@pytest.mark.parametrize("deg", ANGLES)
@pytest.mark.parametrize("density", [6.0, 25.0])
def test_every_shape_comes_back_with_its_own_corners_all_square(
    roof: R.Roof, deg: float, density: float
) -> None:
    """At 6 and 25 points a square metre and walls at 0, 17, 30 and 45 degrees to the grid,
    the squared outline has the roof's own number of corners (a courtyard: its outer four),
    every one a right angle, and its perimeter and area within 2.5 and 5 % of the truth
    (a little over: each edge sits half a spacing outside the outermost points)."""
    got = derived(roof, deg=deg, density=density)
    ring = list(got.roof_outline_m)
    assert got.code is None and got.outline_method == "squared"
    assert ol.is_simple_ccw(ring)
    corners = 4 if roof is R.COURTYARD else roof.corners
    assert len(ring) == corners and R.right_angles(ring) == len(ring)
    outer = 72.0 if roof is R.COURTYARD else roof.perimeter
    area = 324.0 if roof is R.COURTYARD else roof.area
    assert 0.99 * outer < R.perimeter(ring) < 1.025 * outer
    assert 0.99 * area < ol.signed_area(ring) < 1.05 * area
    assert got.perimeter_m is not None and got.gutter_m is not None
    assert got.eave_main_m == pytest.approx(5.0, abs=0.1)


def test_the_cells_perimeter_swings_with_the_rotation_and_the_squared_one_does_not() -> None:
    grid, squared = [], []
    for deg in ANGLES:
        for how, into in (("grid", grid), ("squared", squared)):
            ring = list(derived(R.RECTANGLE, deg=deg, how=how).roof_outline_m)
            into.append(100 * (R.perimeter(ring) / R.RECTANGLE.perimeter - 1))
    assert max(grid) - min(grid) > 5.0
    assert max(squared) - min(squared) < 1.5 and max(abs(v) for v in squared) < 2.5


@pytest.mark.parametrize("deg", [0.0, 17.0, 30.0])
def test_a_sparse_scan_is_still_squared_and_closer_than_the_cells(deg: float) -> None:
    """At 2 points a square metre (old surveys reach 3.6 on a roof) the 0.5 m cells leave
    bays (the plan 10 to 20 % small); the squared outline bins on cells of 1.25 spacings and
    keeps the rectangle's four corners within 3 % of its perimeter."""
    got = derived(R.RECTANGLE, deg=deg, density=2.0)
    grid = derived(R.RECTANGLE, deg=deg, density=2.0, how="grid")
    ring = list(got.roof_outline_m)
    assert got.outline_method == "squared" and len(ring) in (4, 6)
    assert R.right_angles(ring) == len(ring)
    assert R.perimeter(ring) == pytest.approx(52.0, rel=0.03)
    assert abs(ol.signed_area(ring) - 160.0) < abs(grid.roof_plan_m2 - 160.0)
    assert len(ring) < len(grid.roof_outline_m)


def test_a_scan_in_rows_is_drawn_as_its_four_corners() -> None:
    got = derived(R.RECTANGLE, striped=1.5, density=4.0)
    ring = list(got.roof_outline_m)
    assert got.outline_method == "squared" and len(ring) == 4 and R.right_angles(ring) == 4
    assert R.perimeter(ring) == pytest.approx(52.0, rel=0.03)


def test_a_small_and_a_large_building() -> None:
    shed = R.Roof("shed 5 x 4", R.box(-2.5, 2.5, -2.0, 2.0), 20.0, 18.0, 4)
    for deg in (0.0, 30.0):
        ring = list(derived(shed, deg=deg).roof_outline_m)
        assert len(ring) == 4 and R.right_angles(ring) == 4
        assert R.perimeter(ring) == pytest.approx(18.0, rel=0.06)
        hall = derived(R.LARGE, deg=deg, half=60.0, density=5.0)
        ring = list(hall.roof_outline_m)
        assert hall.outline_method == "squared" and len(ring) == 4
        assert R.perimeter(ring) == pytest.approx(200.0, rel=0.01)
        assert ol.signed_area(ring) == pytest.approx(2400.0, rel=0.02)


@pytest.mark.parametrize("roof", [R.RECTANGLE, R.L_SHAPE], ids=str)
def test_leaving_out_one_point_in_a_hundred_barely_moves_it(roof: R.Roof) -> None:
    e, n, z, cls = R.scatter(roof, deg=17.0)
    own = shell.derive(R.shell_points(e, n, z, cls), LON, LAT, box_m(40), outline="squared")
    was = R.perimeter(list(own.roof_outline_m))
    for seed in range(1000, 1005):
        keep = np.random.default_rng(seed).random(e.size) >= 0.01
        pts = R.shell_points(e[keep], n[keep], z[keep], cls[keep])
        copy = shell.derive(pts, LON, LAT, box_m(40), outline="squared")
        assert len(copy.roof_outline_m) == roof.corners
        assert R.perimeter(list(copy.roof_outline_m)) == pytest.approx(was, rel=0.005)


def test_noise_in_where_the_points_are_does_not_add_corners() -> None:
    """Every roof point moved by up to 0.3 m at random (a scan's horizontal error): an L is
    still six square corners, within 3 % of its perimeter."""
    rng = np.random.default_rng(9)
    pts = roof_points(R.L_SHAPE, deg=17.0, density=8.0)
    noisy = pts + rng.normal(0.0, 0.15, pts.shape).clip(-0.3, 0.3)
    ring, why, _ = square(noisy)
    assert not why and len(ring) == 6 and R.right_angles(ring) == 6
    assert R.perimeter(ring) == pytest.approx(52.0, rel=0.03)


def test_a_jog_of_one_cell_is_taken_out_and_a_real_one_is_kept() -> None:
    """A 16 x 10 m rectangle with a 0.4 m bump along 6 m of its north wall (under a cell
    and a half: the scan's own step) and, separately, one of 2 m (a bay)."""
    small = R.Roof("bump 0.4", R.either(R.box(-8, 8, -5, 5), R.box(-3, 3, 5, 5.4)), 0, 0, 4)
    bay = R.Roof("bay 2", R.either(R.box(-8, 8, -5, 5), R.box(-3, 3, 5, 7)), 0, 0, 8)
    assert len(derived(small, density=10.0).roof_outline_m) == 4
    assert len(derived(bay, density=10.0).roof_outline_m) == 8


# ------------------------------------------------------------------ what it refuses


def test_too_few_roof_points_is_refused_with_why() -> None:
    pts = roof_points(R.RECTANGLE, density=6.0)[:29]
    ring, why, _ = square(pts)
    assert ring == [] and why == ["fewer than 30 roof points"]
    empty: list[str] = []
    assert (
        ol.squared_outline(
            np.zeros((4, 4), dtype=bool), pts, west=0, south=0, cell=0.5, why=empty, min_points=1
        )
        == []
    )
    assert empty == ["no building cells"]


def test_two_buildings_are_refused() -> None:
    ring, why, _ = square(roof_points(R.TWO_PIECES))
    assert ring == [] and why == ["the cells along the building are two buildings"]


@pytest.mark.parametrize("deg", ANGLES)
def test_a_wing_at_45_degrees_is_refused_rather_than_drawn_as_stairs(deg: float) -> None:
    """A squared outline can draw a wall at 45 degrees to the building only as a staircase;
    it is refused and the shell keeps the cells' outline (simple, the wall straight)."""
    got = derived(R.ANGLED_WING, deg=deg)
    today = derived(R.ANGLED_WING, deg=deg, how="grid")
    assert got.outline_method == "grid" and got.roof_outline_m == today.roof_outline_m
    ring, why, _ = square(roof_points(R.ANGLED_WING, deg=deg))
    assert ring == [] and why[0].startswith("a staircase of")
    stairs, _, _ = square(roof_points(R.ANGLED_WING, deg=deg), stairs=999)
    assert ol.stair_run(stairs) >= ol.SQUARED_STAIR_EDGES


def test_stair_run_counts_short_edges_turning_left_and_right_in_turn() -> None:
    # A rectangle: no short edges.
    assert ol.stair_run([(0, 0), (16, 0), (16, 10), (0, 10)]) == 0
    # A rectangle with a 2 m step on its north side: one short edge between two corners
    # that turn the same way round, then the other way: a jog, run 1.
    jog: Ring = [(0, 0), (16, 0), (16, 10), (8, 10), (8, 12), (0, 12)]
    assert ol.stair_run(jog) == 1
    # A staircase of 1.5 m steps from (16, 4) to (10, 10).
    st: Ring = [(0.0, 0.0), (16.0, 0.0), (16.0, 4.0)]
    x, y = 16.0, 4.0
    for _ in range(4):
        x, y = x - 1.5, y
        st.append((x, y))
        y += 1.5
        st.append((x, y))
    st += [(0.0, y)]
    assert ol.is_simple_ccw(st)
    assert ol.stair_run(st) >= 7
    assert ol.stair_run(st[:3]) == 0  # under four corners


def test_a_ring_far_off_the_cells_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check against the building's own cells: a 0 m allowance refuses everything, the
    built 1 m passes an L, and the shell then keeps the cells' outline."""
    pts = roof_points(R.L_SHAPE, deg=17.0)
    ring, why, _ = square(pts, max_misfit=0.0)
    assert ring == [] and why[0].startswith("the squared ring is")
    assert square(pts)[0]
    monkeypatch.setattr(
        ol, "squared_outline", functools.partial(ol.squared_outline, max_misfit=0.0)
    )
    got = derived(R.L_SHAPE, deg=17.0)
    assert got.outline_method == "grid"
    assert got.roof_outline_m == derived(R.L_SHAPE, deg=17.0, how="grid").roof_outline_m


def test_a_round_wing_is_drawn_square_or_refused() -> None:
    for deg in ANGLES:
        got = derived(R.ROUND_WING, deg=deg)
        ring = list(got.roof_outline_m)
        assert ol.is_simple_ccw(ring)
        if got.outline_method == "squared":
            assert R.right_angles(ring) == len(ring) <= 10
            assert ol.signed_area(ring) == pytest.approx(R.ROUND_WING.area, rel=0.06)


def test_a_roof_under_a_tree_is_refused_or_drawn_the_same_way_as_today() -> None:
    from .test_shell import cloud, points, stack, tree

    rng = np.random.default_rng(2)
    for at in ((8.0, 5.0), (0.0, 6.0)):
        cols = stack(cloud(roof="gable", density=6.0, roof_class=1), tree(rng, at, 4.0))
        today = shell.derive(points(cols), LON, LAT, box_m(40))
        got = shell.derive(points(cols), LON, LAT, box_m(40), outline="squared")
        assert got.code == today.code
        assert [c for _, c, _ in got.refusals] == [c for _, c, _ in today.refusals]
        assert got.roof_plan_m2 == today.roof_plan_m2
        if got.roof_outline_m:
            ring = list(got.roof_outline_m)
            assert ol.is_simple_ccw(ring)
            assert got.outline_method in ("squared", "grid")
            if got.outline_method == "squared":
                assert R.right_angles(ring) == len(ring)


@pytest.mark.parametrize("deg", [0.0, 17.0])
def test_a_roof_cut_by_the_edge_of_the_area_read_is_still_refused_its_walls(deg: float) -> None:
    kw: dict[str, Any] = dict(deg=deg, half=12.0, centre=(6.0, 0.0))
    today = derived(R.RECTANGLE, how="grid", **kw)
    got = derived(R.RECTANGLE, **kw)
    assert today.reaches_box_edge and got.reaches_box_edge
    refused = [c for _, c, _ in got.refusals]
    assert E.GEO_LIDAR_FOOTPRINT_UNCERTAIN in refused
    assert refused == [c for _, c, _ in today.refusals]
    assert got.perimeter_m is None and today.perimeter_m is None


def test_a_three_metre_shed_is_under_the_shell_s_smallest_building_either_way() -> None:
    assert derived(R.SMALL).code == derived(R.SMALL, how="grid").code == E.GEO_SHELL_NO_BUILDING


# ------------------------------------------------------------------ the setting


def test_with_the_setting_off_the_squared_outline_is_never_drawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(*_a: Any, **_kw: Any) -> Ring:
        raise AssertionError("the squared outline was drawn with the setting off")

    monkeypatch.setattr(ol, "squared_outline", never)
    monkeypatch.setattr(lidar, "squared_ring", never)
    for how in ("grid", "alpha", "fitted"):
        for roof, deg in ((R.L_SHAPE, 17.0), (R.ROUND_WING, 30.0)):
            got = derived(roof, deg=deg, how=how)
            assert got.outline_method in (how, "grid")
            pts = R.summary_points(*R.scatter(roof, deg=deg))
            assert lidar.measure_drawn(pts, LON, LAT, box_m(40), outline=how)[3] in (how, "grid")  # type: ignore[arg-type]


#: The records grid, alpha and fitted gave on main before the squared outline was added
#: (sha256 of the shell record and the summary's building, rounded to a millimetre): EVAL_REPORT
#: 172's regression check that the existing outlines are unchanged.
BEFORE = {
    "grid": "48c85a8a58e1e7a5ac45950c077826385b1150f8a2bcc5dcd0576ffb3ce5771a",
    "alpha": "f4d79cb10e6dd4c8e8cd9e63e4d82cc3ded66db455613973312ab0212a9e26f3",
    "fitted": "cacb5852b7a81d5a0b7b71d61d9900472de735d1809d6a450bdd78abdf8e63e4",
}


def fingerprint(how: str) -> str:
    def rounded(v: Any) -> Any:
        if isinstance(v, float):
            return round(v, 3)
        if isinstance(v, (list, tuple)):
            return [rounded(x) for x in v]
        if isinstance(v, dict):
            return {k: rounded(x) for k, x in sorted(v.items())}
        return v

    out = []
    for roof, deg, density in (
        (R.L_SHAPE, 17.0, 6.0),
        (R.U_SHAPE, 30.0, 25.0),
        (R.ROUND_WING, 45.0, 6.0),
        (R.ANGLED_WING, 0.0, 6.0),
        (R.RECTANGLE, 17.0, 2.0),
    ):
        cols = R.scatter(roof, deg=deg, density=density)
        got = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40), outline=how)  # type: ignore[arg-type]
        b = lidar.measure_drawn(R.summary_points(*cols), LON, LAT, box_m(40), outline=how)[2]  # type: ignore[arg-type]
        out.append([rounded(shell.as_record(got)), rounded(dataclasses.asdict(b) if b else None)])
    return hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()


@pytest.mark.parametrize("how", ["grid", "alpha", "fitted"])
def test_grid_alpha_and_fitted_are_unchanged(how: str) -> None:
    assert fingerprint(how) == BEFORE[how]


def test_only_the_outline_and_what_follows_it_change() -> None:
    cols = R.scatter(R.L_SHAPE, deg=17.0)
    today = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40))
    got = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40), outline="squared")
    for key in (
        "code",
        "classification",
        "roof_plan_m2",
        "roof_area_m2",
        "pitch_deg",
        "eave_m",
        "ridge_m",
        "ground_elevation_m",
        "building_points",
        "reaches_box_edge",
        "datum_shift_m",
    ):
        assert getattr(got, key) == getattr(today, key), key
    assert (today.outline_method, got.outline_method) == ("grid", "squared")
    assert len(shell.as_record(got)["roof_outline"]) == len(got.roof_outline_m) == 6
    pts = R.summary_points(*cols)
    _, _, a, _ = lidar.measure_drawn(pts, LON, LAT, box_m(40))
    _, _, b, drawn = lidar.measure_drawn(pts, LON, LAT, box_m(40), outline="squared")
    assert a is not None and b is not None and drawn == "squared"
    assert dataclasses.replace(b, outline=()) == dataclasses.replace(a, outline=())
    assert len(b.outline) == 6 and b.outline != a.outline


def test_where_the_squared_outline_is_refused_the_cells_outline_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ol, "squared_outline", lambda *a, **kw: [])
    house = R.scatter(R.L_SHAPE, deg=17.0)
    today = shell.derive(R.shell_points(*house), LON, LAT, box_m(40))
    kept = shell.derive(R.shell_points(*house), LON, LAT, box_m(40), outline="squared")
    assert kept == today and kept.outline_method == "grid"
    _, _, b, drawn = lidar.measure_drawn(
        R.summary_points(*house), LON, LAT, box_m(40), outline="squared"
    )
    assert drawn == "grid" and b == lidar.measure(R.summary_points(*house), LON, LAT, box_m(40))[2]


def test_the_datum_shift_moves_the_squared_outline_and_changes_nothing_else() -> None:
    cols = R.scatter(R.L_SHAPE, deg=17.0)
    shift = (-0.58, 0.97)
    raw = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40), outline="squared")
    got = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40), outline="squared", shift_m=shift)
    moved = np.asarray(got.roof_outline_m) - np.asarray(raw.roof_outline_m)
    assert moved == pytest.approx(np.tile(shift, (len(moved), 1)), abs=1e-6)
    assert got.perimeter_m == pytest.approx(raw.perimeter_m, rel=1e-9)
    assert got.gutter_m == pytest.approx(raw.gutter_m, rel=1e-9)


def test_the_setting_reaches_the_gather_config() -> None:
    from basis.config import Settings

    plain = Settings(_env_file=None, env="test")
    assert plain.geo_lidar_outline == "squared"  # EVAL_REPORT 194
    assert GatherConfig.of(plain).lidar_outline == "squared"
    grid = Settings(_env_file=None, env="test", geo_lidar_outline="grid")
    assert GatherConfig.of(grid).lidar_outline == "grid"
    on = Settings(_env_file=None, env="test", geo_lidar_outline="squared")
    assert GatherConfig.of(on).lidar_outline == "squared"
    assert "squared" in lidar.OutlineMethod.__args__


def test_the_squared_outline_is_pure_and_deterministic() -> None:
    pts = roof_points(R.T_SHAPE, deg=30.0)
    a, _, _ = square(pts)
    b, _, _ = square(pts.copy())
    assert a == b and a
    assert math.isfinite(sum(x + y for x, y in a))
