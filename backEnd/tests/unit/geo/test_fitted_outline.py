"""The fitted roof outline (EVAL_REPORT 139; ``GEO_LIDAR_OUTLINE=fitted``): squared lines along
the cells' boundary, each on the outermost roof points beside it.

The roofs are synthetic and of known shape (:mod:`.roofs`), so every number here is against
the truth: corner counts, right angles, area and perimeter of an L, a T and a U at four
rotations, and the edge cases section 139.6 lists (an angled and a round wing, a roof in two
pieces, a courtyard, a terrace, a roof under a tree, one cut by the edge of the area read, a
small and a large building, a sparse and a striped scan, a roof no line can be fitted to).
With the setting off the summary and the shell are the ones they were."""

from __future__ import annotations

import dataclasses
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo import outline as ol
from basis.geo.gather import GatherConfig

from . import roofs as R
from .test_gather import servers, setup
from .test_gather import shell_points as gather_points
from .test_parcels_and_lidar import LAT, LON, box_m

Ring = list[tuple[float, float]]
SQUARE: Ring = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]


def derived(roof: R.Roof, *, half: float = 40.0, how: str = "fitted", **kw: Any) -> shell.Shell:
    keys = {k: kw.pop(k) for k in ("pieces", "old_classes") if k in kw}
    pts = R.shell_points(*R.scatter(roof, half=half, **kw))
    return shell.derive(pts, LON, LAT, box_m(half), outline=how, **keys)  # type: ignore[arg-type]


def turned(ring: Ring, deg: float) -> Ring:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [(c * x - s * y, s * x + c * y) for x, y in ring]


def stairs(ring: Ring, cell: float = 0.5) -> tuple[np.ndarray, float, float]:
    """The cells whose centres are inside the ring (even-odd rule): the mask a dense scan of
    it would give, with where its west and south edges are."""
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    west, south = math.floor(min(xs)) - 1.0, math.floor(min(ys)) - 1.0
    ni, nj = int((max(xs) - west) / cell) + 3, int((max(ys) - south) / cell) + 3
    ii, jj = np.meshgrid(np.arange(ni), np.arange(nj), indexing="ij")
    x, y = west + (ii + 0.5) * cell, south + (jj + 0.5) * cell
    inside = np.zeros((ni, nj), dtype=bool)
    for k in range(len(ring)):
        (x0, y0), (x1, y1) = ring[k], ring[(k + 1) % len(ring)]
        if y0 == y1:
            continue
        crosses = ((y0 <= y) & (y < y1)) | ((y1 <= y) & (y < y0))
        inside ^= crosses & (x < x0 + (y - y0) * (x1 - x0) / (y1 - y0))
    return inside, west, south


# ------------------------------------------------------------------ the pieces


def test_direction_of_is_the_dominant_direction_s_search() -> None:
    ring = turned(SQUARE, 23.0)
    p = np.asarray(ring)
    d = np.roll(p, -1, axis=0) - p
    got = ol.direction_of(np.arctan2(d[:, 1], d[:, 0]), np.hypot(d[:, 0], d[:, 1]))
    assert got == pytest.approx(ol.dominant_direction(ring), abs=1e-12)
    assert math.degrees(got) == pytest.approx(23.0, abs=1e-6)


@pytest.mark.parametrize("deg", [0.0, 7.0, 17.0, 30.0, 45.0, 62.0, 88.0])
def test_the_boundary_s_direction_survives_the_cells_staircase(deg: float) -> None:
    """A 16 x 10 m rectangle turned ``deg``, as the stair-stepped boundary of its 0.5 m cells:
    the chords along it give the rectangle's direction within the 5 degrees the fit then
    searches on the roof's own points (a quarter turn is the same direction). The edges of
    the stairs themselves say 0 at every angle."""
    mask, west, south = stairs(turned([(-8, -5), (8, -5), (8, 5), (-8, 5)], deg))
    loop = ol.densify(
        [(west + i * 0.5, south + j * 0.5) for i, j in lidar.trace_outline(mask)], 0.25
    )
    got = math.degrees(ol.boundary_direction(loop))
    assert abs(math.remainder(got - deg, 90.0)) < ol.TURN_DEG
    assert ol.boundary_direction([]) == 0.0 and ol.boundary_direction(loop[:2]) == 0.0
    assert ol.boundary_direction([(1.0, 1.0)] * 5) == 0.0  # no length


def test_grow_moves_every_edge_out_or_in_and_refuses_a_collapse() -> None:
    out = ol.grow(SQUARE, 0.5)
    assert ol.signed_area(out) == pytest.approx(121.0) and R.perimeter(out) == pytest.approx(44.0)
    assert ol.signed_area(ol.grow(SQUARE, -1.0)) == pytest.approx(64.0)
    assert np.asarray(ol.grow(list(reversed(SQUARE)), 0.5)) == pytest.approx(np.asarray(out))
    assert ol.grow(SQUARE, -6.0) == []  # nothing is left 6 m inside a 10 m square


def test_densify_keeps_the_corners_and_adds_a_point_every_step() -> None:
    got = ol.densify(SQUARE, 0.25)
    assert len(got) == 160 and all(c in got for c in SQUARE)
    steps = [math.dist(got[k], got[(k + 1) % len(got)]) for k in range(len(got))]
    assert max(steps) == pytest.approx(0.25) and min(steps) == pytest.approx(0.25)
    assert ol.densify(SQUARE, 100.0) == SQUARE
    assert np.asarray(ol.densify([(0.0, 0.0), (1.1, 0.0), (1.1, 1.0)], 0.5)[:4]) == pytest.approx(
        np.asarray([(0.0, 0.0), (1.1 / 3, 0.0), (2.2 / 3, 0.0), (1.1, 0.0)])
    )


def test_opened_takes_off_what_is_under_three_cells_wide() -> None:
    mask = np.zeros((40, 40), dtype=bool)
    mask[5:25, 5:25] = True
    whole = mask.copy()
    mask[25:35, 10:12] = True  # a strip two cells wide
    mask[30, 30] = True  # a stray cell
    assert (ol.opened(mask) == whole).all()
    thin = np.zeros((40, 40), dtype=bool)
    thin[5:35, 10:12] = True  # a building two cells wide all over: opening leaves nothing
    assert (ol.opened(thin) == thin).all()
    assert (ol.opened(np.zeros((5, 5), dtype=bool)) == np.zeros((5, 5), dtype=bool)).all()


def test_an_edge_sits_on_its_outermost_roof_points() -> None:
    """Boundary points along y = 0 from x = 0 to 10 (the roof above it). Roof points fill
    y >= 0.3 at 0.1 m spacing; one stray point at y = -0.4 is one bin's outermost only, so
    the median of the bins' outermost points stays on the roof's real edge."""
    p = np.array([(x, 0.0) for x in np.arange(0.0, 10.01, 0.25)])
    xs, ys = np.meshgrid(np.arange(0.05, 10.0, 0.1), np.arange(0.3, 3.0, 0.1))
    roof = np.column_stack([xs.ravel(), ys.ravel()])
    idx = list(range(len(p)))
    clean = ol._Edge(p, roof, reach=1.0, bin_m=1.0, out=0.0)
    assert clean.offset(idx, 0.0) == pytest.approx(0.3)
    assert len(clean.outermost(idx, 0.0)) == 10  # one point a metre
    stray = ol._Edge(p, np.vstack([roof, [(4.5, -0.4)]]), reach=1.0, bin_m=1.0, out=0.0)
    assert stray.offset(idx, 0.0) == pytest.approx(0.3)
    # ``out`` moves the line outward (the roof is on the left of a line running east).
    assert ol._Edge(p, roof, reach=1.0, bin_m=1.0, out=0.2).offset(idx, 0.0) == pytest.approx(0.1)
    # No roof point within reach, or none at all: the boundary points' own mean.
    far = ol._Edge(p, roof + (0.0, 5.0), reach=1.0, bin_m=1.0, out=0.0)
    assert far.offset(idx, 0.0) == pytest.approx(0.0) and len(far.beside(idx)) == 0
    assert ol._Edge(p, None, reach=1.0, bin_m=1.0, out=0.0).offset(idx, 0.0) == pytest.approx(0.0)
    # The percentile reading (measured, not used: section 139.5): for points spread evenly
    # in from an edge at 0.3 it is the edge within one row of points.
    q = ol._Edge(p, roof, reach=1.0, bin_m=1.0, out=0.0, how="quantile")
    assert q.offset(idx, 0.0) == pytest.approx(0.3, abs=0.1)


@pytest.mark.parametrize("deg", [0.0, 12.0, 30.0, 45.0, 71.0])
def test_fit_square_gives_a_turned_rectangle_s_cells_four_square_corners(deg: float) -> None:
    truth = turned([(-8, -5), (8, -5), (8, 5), (-8, 5)], deg)
    mask, west, south = stairs(truth)
    corners = [(west + i * 0.5, south + j * 0.5) for i, j in lidar.trace_outline(mask)]
    got = ol.fit_square(ol.densify(corners, 0.25))
    assert len(got) == 4 and R.right_angles(got) == 4 and ol.is_simple_ccw(got)
    assert ol.signed_area(got) == pytest.approx(160.0, rel=0.03)
    assert R.perimeter(got) == pytest.approx(52.0, rel=0.02)


def test_fit_square_takes_out_a_spike_one_cell_wide() -> None:
    """A square with a one-cell spike on its east side: the boundary doubles back half a
    metre apart, which no edge may be; the spike goes and four corners are left."""
    mask = np.zeros((40, 50), dtype=bool)
    mask[5:25, 5:25] = True
    mask[25:33, 14] = True
    loop = ol.densify([(i * 0.5, j * 0.5) for i, j in lidar.trace_outline(mask)], 0.25)
    why: list[str] = []
    got = ol.fit_square(loop, why=why)
    assert why == [] and len(got) == 4 and R.right_angles(got) == 4
    assert ol.signed_area(got) == pytest.approx(100.0, rel=0.02)


def test_fit_square_says_why_it_draws_nothing() -> None:
    why: list[str] = []
    assert ol.fit_square([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)], why=why) == []
    assert why == ["fewer than four boundary points"]
    why.clear()
    line = [(float(x), 0.0) for x in range(10)]  # every point on one line: no ring
    assert ol.fit_square(line, why=why) == [] and len(why) == 1
    assert ol.fit_square(line) == []  # and without a list to tell
    why.clear()
    empty = np.zeros((6, 6), dtype=bool)
    assert ol.fitted_outline(empty, np.zeros((0, 2)), west=0, south=0, cell=0.5, why=why) == []
    assert why == ["fewer than four boundary points"]


def test_only_a_long_run_keeps_a_direction_of_its_own() -> None:
    """A 20 x 12 m rectangle with its north-east corner cut by a wall at 45 degrees. A cut of
    8.5 m is a wall and stays oblique (five corners, three of them square); a cut of 2.8 m is
    squared (a step, every corner square) unless short runs are left free."""
    long_cut: Ring = [(0, 0), (20, 0), (20, 6), (14, 12), (0, 12)]
    mask, west, south = stairs(long_cut)
    loop = ol.densify(
        [(west + i * 0.5, south + j * 0.5) for i, j in lidar.trace_outline(mask)], 0.25
    )
    got = ol.fit_square(loop, free_min=ol.FREE_MIN_M)
    assert len(got) == 5 and R.right_angles(got) == 3
    assert ol.signed_area(got) == pytest.approx(240 - 18, rel=0.03)
    short_cut: Ring = [(0, 0), (20, 0), (20, 10), (18, 12), (0, 12)]
    mask, west, south = stairs(short_cut)
    loop = ol.densify(
        [(west + i * 0.5, south + j * 0.5) for i, j in lidar.trace_outline(mask)], 0.25
    )
    squared = ol.fit_square(loop, free_min=ol.FREE_MIN_M)
    assert R.right_angles(squared) == len(squared) and len(squared) in (4, 6)
    free = ol.fit_square(loop, free_min=0.0)
    assert len(free) == 5 and R.right_angles(free) == 3


def test_fitted_ring_needs_three_roof_points_and_a_simple_ring() -> None:
    mask, west, south = stairs([(-8, -5), (8, -5), (8, 5), (-8, 5)])
    none = np.zeros(0)
    assert lidar.fitted_ring(mask, none, none, west_m=west, south_m=south) == []
    two = np.array([0.0, 1.0])
    assert lidar.fitted_ring(mask, two, two, west_m=west, south_m=south) == []
    rng = np.random.default_rng(4)
    e, n = rng.uniform(-8, 8, 900), rng.uniform(-5, 5, 900)
    got = lidar.fitted_ring(mask, e, n, west_m=west, south_m=south)
    assert len(got) == 4 and ol.is_simple_ccw(got)
    assert got == ol.fitted_outline(
        mask, np.column_stack([e, n]), west=west, south=south, cell=lidar.CELL_M
    )


# ------------------------------------------------------------------ shapes of known truth

ANGLES = (0.0, 17.0, 30.0, 45.0)
#: Where the outline has a step of two more corners at an inside corner: the closing of the
#: cells fills the corner of a turned building with a diagonal, and the run that takes it
#: in is squared to a short edge of its own. The perimeter is the same with or without it.
STEPPED = {("L", 30.0), ("T", 45.0)}
SHAPES = (R.RECTANGLE, R.L_SHAPE, R.T_SHAPE, R.U_SHAPE)


@pytest.mark.parametrize("roof", SHAPES, ids=[r.name for r in SHAPES])
@pytest.mark.parametrize("deg", ANGLES)
def test_an_l_a_t_and_a_u_come_back_with_their_own_corners(roof: R.Roof, deg: float) -> None:
    """Walls at 0, 17, 30 and 45 degrees to the grid (a lot that is not laid north-south):
    the fitted outline has the roof's own number of corners (14 of the 16 cases; a step at
    an inside corner in the other two), every one square, and sits just inside the true edge
    (the outermost point of each metre is a little way in: section 139.6)."""
    assert roof.corners is not None
    got = derived(roof, deg=deg)
    ring = list(got.roof_outline_m)
    assert got.code is None and got.outline_method == "fitted"
    assert ol.is_simple_ccw(ring)
    assert len(ring) == roof.corners + (2 if (roof.name, deg) in STEPPED else 0)
    assert R.right_angles(ring) == len(ring)
    assert 0.965 * roof.perimeter < R.perimeter(ring) <= roof.perimeter
    assert 0.91 * roof.area < ol.signed_area(ring) <= roof.area
    # What follows the outline is still drafted: the walls, the gutters, the wall height.
    assert got.perimeter_m is not None and got.gutter_m is not None
    assert got.eave_main_m == pytest.approx(5.0, abs=0.1)
    assert got.perimeter_m == pytest.approx(roof.perimeter - 8 * shell.OVERHANG_PRIOR_M, rel=0.04)


def test_the_cells_perimeter_swings_with_the_rotation_and_the_fitted_one_does_not() -> None:
    """The reason for the outline: the same 16 x 10 m roof, turned. Today's outline's
    perimeter runs from 2 % under to 6 % over the truth with the angle; the fitted one stays
    within a point of itself."""
    grid, fitted = [], []
    for deg in ANGLES:
        for how, into in (("grid", grid), ("fitted", fitted)):
            ring = list(derived(R.RECTANGLE, deg=deg, how=how).roof_outline_m)
            into.append(100 * (R.perimeter(ring) / R.RECTANGLE.perimeter - 1))
    assert max(grid) - min(grid) > 5.0
    assert max(fitted) - min(fitted) < 1.5 and max(abs(v) for v in fitted) < 3.0


@pytest.mark.parametrize("roof", [R.RECTANGLE, R.L_SHAPE], ids=str)
def test_leaving_out_one_point_in_a_hundred_barely_moves_it(roof: R.Roof) -> None:
    """Section 135.5's test on a roof of known shape: five copies with 1 % of the points left
    out. The corners stay the same in number and the perimeter moves under 1 %."""
    e, n, z, cls = R.scatter(roof, deg=17.0)
    own = shell.derive(R.shell_points(e, n, z, cls), LON, LAT, box_m(40), outline="fitted")
    was = R.perimeter(list(own.roof_outline_m))
    for seed in range(1000, 1005):
        keep = np.random.default_rng(seed).random(e.size) >= 0.01
        pts = R.shell_points(e[keep], n[keep], z[keep], cls[keep])
        copy = shell.derive(pts, LON, LAT, box_m(40), outline="fitted")
        assert len(copy.roof_outline_m) == roof.corners
        assert R.perimeter(list(copy.roof_outline_m)) == pytest.approx(was, rel=0.01)


# ------------------------------------------------------------------ the edge cases


@pytest.mark.parametrize("deg", [0.0, 17.0])
def test_an_angled_wing_keeps_its_own_direction(deg: float) -> None:
    """A wing at 45 degrees to the block: its long walls (12 m) are not squared to the
    block's direction, so the ring has corners that are not right angles, and it is not the
    stair of right angles squaring everything would draw."""
    got = derived(R.ANGLED_WING, deg=deg)
    ring = list(got.roof_outline_m)
    assert got.outline_method == "fitted" and ol.is_simple_ccw(ring)
    assert 7 <= len(ring) <= 14 and R.right_angles(ring) < len(ring)
    cells = derived(R.ANGLED_WING, deg=deg, how="grid")
    assert ol.signed_area(ring) == pytest.approx(cells.roof_plan_m2, rel=0.08)


@pytest.mark.parametrize("deg", [0.0, 30.0])
def test_a_round_wing_is_drawn_in_chords_or_boxed(deg: float) -> None:
    """A half-round end has no straight wall to fit: its chords are under 5 m, so they are
    squared and the end is drawn as steps. The area stays within 6 % and the perimeter
    within 6 % of the truth (a boxed half-round reads long, never short of the block)."""
    got = derived(R.ROUND_WING, deg=deg)
    ring = list(got.roof_outline_m)
    assert got.outline_method == "fitted" and ol.is_simple_ccw(ring)
    assert ol.signed_area(ring) == pytest.approx(R.ROUND_WING.area, rel=0.06)
    assert R.perimeter(ring) == pytest.approx(R.ROUND_WING.perimeter, rel=0.06)


@pytest.mark.parametrize("pieces", ["one", "all"])
@pytest.mark.parametrize("deg", [0.0, 30.0])
def test_a_roof_in_two_pieces_is_drawn_round_the_piece_under_the_pin(
    pieces: str, deg: float
) -> None:
    """A house and a garage 3 m apart: the outline is the house's (12 x 10 m), not a ring
    round both."""
    got = derived(R.TWO_PIECES, deg=deg, pieces=pieces)
    ring = list(got.roof_outline_m)
    assert got.outline_method == "fitted" and len(ring) == 4 and R.right_angles(ring) == 4
    assert ol.signed_area(ring) == pytest.approx(120.0, rel=0.06)


@pytest.mark.parametrize("deg", [0.0, 17.0, 30.0])
def test_a_courtyard_is_drawn_as_its_outer_wall(deg: float) -> None:
    """An 18 m square round a 6 m court: the cells are hole-filled (as they always were), so
    the outline is the outer square; the court is not an edge of it."""
    got = derived(R.COURTYARD, deg=deg)
    ring = list(got.roof_outline_m)
    assert len(ring) == 4 and R.right_angles(ring) == 4
    assert ol.signed_area(ring) == pytest.approx(324.0, rel=0.05)
    assert R.perimeter(ring) == pytest.approx(72.0, rel=0.03)


@pytest.mark.parametrize("deg", [0.0, 17.0])
def test_a_terrace_keeps_the_steps_between_its_houses(deg: float) -> None:
    """Four attached houses, each 2 m forward or back of the next: sixteen corners, the
    steps kept (a step of 1 m or less is not: that is the cells' own limit)."""
    got = derived(R.ROW, deg=deg)
    ring = list(got.roof_outline_m)
    assert len(ring) == 16 and R.right_angles(ring) == 16
    assert R.perimeter(ring) == pytest.approx(R.ROW.perimeter, rel=0.03)


def test_a_roof_under_a_tree_is_refused_or_drawn_the_same_way_as_today() -> None:
    """A roof the shell classifies itself with a crown over its corner: whatever the shell
    refuses with today's outline it refuses with the fitted one, and a ring it draws is
    simple."""
    from .test_shell import cloud, points, stack, tree

    rng = np.random.default_rng(2)
    for at in ((8.0, 5.0), (0.0, 6.0)):
        cols = stack(cloud(roof="gable", density=6.0, roof_class=1), tree(rng, at, 4.0))
        today = shell.derive(points(cols), LON, LAT, box_m(40))
        got = shell.derive(points(cols), LON, LAT, box_m(40), outline="fitted")
        assert got.code == today.code
        assert [c for _, c, _ in got.refusals] == [c for _, c, _ in today.refusals]
        assert got.roof_plan_m2 == today.roof_plan_m2
        if got.roof_outline_m:
            assert ol.is_simple_ccw(list(got.roof_outline_m))
            assert got.outline_method in ("fitted", "grid")


@pytest.mark.parametrize("deg", [0.0, 17.0])
def test_a_roof_cut_by_the_edge_of_the_area_read_is_still_refused_its_walls(deg: float) -> None:
    """The roof runs 2 m past a 24 m area: the walls are refused as they always were (the
    building may be cut there), whichever outline is drawn."""
    kw: dict[str, Any] = dict(deg=deg, half=12.0, centre=(6.0, 0.0))
    today = derived(R.RECTANGLE, how="grid", **kw)
    got = derived(R.RECTANGLE, **kw)
    assert today.reaches_box_edge and got.reaches_box_edge
    refused = [c for _, c, _ in got.refusals]
    assert E.GEO_LIDAR_FOOTPRINT_UNCERTAIN in refused
    assert refused == [c for _, c, _ in today.refusals]
    assert got.perimeter_m is None and today.perimeter_m is None
    assert got.roof_plan_m2 == today.roof_plan_m2


def test_a_small_and_a_large_building() -> None:
    shed = R.Roof("shed 5 x 4", R.box(-2.5, 2.5, -2.0, 2.0), 20.0, 18.0, 4)
    for deg in (0.0, 30.0):
        ring = list(derived(shed, deg=deg).roof_outline_m)
        assert len(ring) == 4 and R.right_angles(ring) == 4
        assert R.perimeter(ring) == pytest.approx(18.0, rel=0.07)
    # A 3 m shed is under the shell's smallest building with either outline; the summary
    # still draws it.
    assert derived(R.SMALL).code == derived(R.SMALL, how="grid").code == E.GEO_SHELL_NO_BUILDING
    pts = R.summary_points(*R.scatter(R.SMALL))
    _, _, b, drawn = lidar.measure_drawn(pts, LON, LAT, box_m(40), outline="fitted")
    assert b is not None and drawn == "fitted" and len(b.outline) == 4
    for deg in (0.0, 17.0):
        hall = derived(R.LARGE, deg=deg, half=60.0, density=5.0)
        ring = list(hall.roof_outline_m)
        assert len(ring) == 4 and R.right_angles(ring) == 4
        assert R.perimeter(ring) == pytest.approx(200.0, rel=0.01)
        assert ol.signed_area(ring) == pytest.approx(2400.0, rel=0.02)


def test_a_striped_scan_is_drawn_where_the_alpha_shape_falls_apart() -> None:
    """Points on flight lines 1.5 m apart (an old scan): the cells are still one roof and
    the fitted outline is its four corners; the alpha shape at 1.5 mean spacings breaks
    between the lines (section 139.3: why it is not the outline)."""
    kw: dict[str, Any] = dict(striped=1.5, density=4.0)
    got = derived(R.RECTANGLE, **kw)
    ring = list(got.roof_outline_m)
    assert got.outline_method == "fitted" and len(ring) == 4 and R.right_angles(ring) == 4
    assert R.perimeter(ring) == pytest.approx(52.0, rel=0.06)
    alpha = list(derived(R.RECTANGLE, how="alpha", **kw).roof_outline_m)
    assert R.perimeter(alpha) < 0.5 * 52.0


@pytest.mark.parametrize("density", [2.0, 1.0, 0.7])
def test_a_sparse_scan_gets_a_ring_no_outline_can_make_right(density: float) -> None:
    """Under about 3 points a square metre the 0.5 m cells themselves are not the roof (bays
    of empty cells eat into it: the plan reads 10 to 70 % small), so no outline of them is
    its shape. The fitted outline is then a simple ring or the cells' own; it never fails."""
    got = derived(R.RECTANGLE, deg=17.0, density=density)
    today = derived(R.RECTANGLE, deg=17.0, density=density, how="grid")
    ring = list(got.roof_outline_m)
    assert got.code is None and got.outline_method in ("fitted", "grid")
    assert ol.is_simple_ccw(ring) and len(ring) >= 4
    assert got.roof_plan_m2 == today.roof_plan_m2 < 0.92 * 160.0
    if got.outline_method == "grid":
        assert ring == list(today.roof_outline_m)


def test_where_no_line_can_be_fitted_the_cells_outline_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A roof whose points lie on one line (a strip of cells, nothing to square), and any
    roof the fit gives up on: the summary and the shell are today's, and say so."""
    rng = np.random.default_rng(5)
    line = np.linspace(-5, 5, 40)
    ge, gn = rng.uniform(-40, 40, 20000), rng.uniform(-40, 40, 20000)
    keep = ~((np.abs(ge) <= 6) & (np.abs(gn) <= 1.5))
    e = np.concatenate([line, ge[keep]])
    n = np.concatenate([np.full(40, 0.25), gn[keep]])
    z = np.concatenate([np.full(40, 104.0), np.full(int(keep.sum()), 100.0)])
    cls = np.concatenate([np.full(40, lidar.BUILDING), np.full(int(keep.sum()), lidar.GROUND)])
    pts = R.summary_points(e, n, z, cls.astype(np.int64))
    _, _, grid, _ = lidar.measure_drawn(pts, LON, LAT, box_m(40))
    _, _, got, drawn = lidar.measure_drawn(pts, LON, LAT, box_m(40), outline="fitted")
    assert grid is not None and got is not None
    assert drawn in ("grid", "fitted") and len(got.outline) >= 4
    assert dataclasses.replace(got, outline=()) == dataclasses.replace(grid, outline=())

    monkeypatch.setattr(ol, "fitted_outline", lambda *a, **kw: [])
    house = R.scatter(R.L_SHAPE, deg=17.0)
    today = shell.derive(R.shell_points(*house), LON, LAT, box_m(40))
    kept = shell.derive(R.shell_points(*house), LON, LAT, box_m(40), outline="fitted")
    assert kept == today and kept.outline_method == "grid"
    _, _, b, drawn = lidar.measure_drawn(
        R.summary_points(*house), LON, LAT, box_m(40), outline="fitted"
    )
    assert drawn == "grid" and b == lidar.measure(R.summary_points(*house), LON, LAT, box_m(40))[2]


# ------------------------------------------------------------------ the setting


def test_with_the_setting_off_the_shell_and_the_summary_are_byte_for_byte_what_they_were(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default never reaches the new code: the fit raises if it is called, and the
    record the gather stores is the same bytes with the outline spelled out or left out."""

    def never(*_a: Any, **_kw: Any) -> Ring:
        raise AssertionError("the fitted outline was drawn with the setting off")

    monkeypatch.setattr(ol, "fitted_outline", never)
    monkeypatch.setattr(lidar, "fitted_ring", never)
    for roof, deg in ((R.L_SHAPE, 17.0), (R.ROUND_WING, 30.0), (R.TWO_PIECES, 0.0)):
        cols = R.scatter(roof, deg=deg)
        plain = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40))
        spelled = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40), outline="grid")
        assert plain == spelled and plain.outline_method == "grid"
        assert json.dumps(shell.as_record(plain), sort_keys=True) == json.dumps(
            shell.as_record(spelled), sort_keys=True
        )
        pts = R.summary_points(*cols)
        assert lidar.measure(pts, LON, LAT, box_m(40)) == lidar.measure(
            pts, LON, LAT, box_m(40), outline="grid"
        )
        assert lidar.measure_drawn(pts, LON, LAT, box_m(40))[3] == "grid"


def test_only_the_outline_and_what_follows_it_change() -> None:
    """The cells, the plan area, the planes and the heights' points are the same shell; the
    ring, the walls, the edges and the gutters follow the outline drawn."""
    cols = R.scatter(R.L_SHAPE, deg=17.0)
    today = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40))
    got = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40), outline="fitted")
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
    assert (today.outline_method, got.outline_method) == ("grid", "fitted")
    assert got.roof_outline_m != today.roof_outline_m
    assert len(shell.as_record(got)["roof_outline"]) == len(got.roof_outline_m) == 6
    # The summary's building likewise: the ring only.
    pts = R.summary_points(*cols)
    _, _, a, _ = lidar.measure_drawn(pts, LON, LAT, box_m(40))
    _, _, b, drawn = lidar.measure_drawn(pts, LON, LAT, box_m(40), outline="fitted")
    assert a is not None and b is not None and drawn == "fitted"
    assert dataclasses.replace(b, outline=()) == dataclasses.replace(a, outline=())
    assert len(b.outline) == 6 and b.outline != a.outline


def test_the_datum_shift_moves_the_fitted_outline_and_changes_nothing_else() -> None:
    cols = R.scatter(R.L_SHAPE, deg=17.0)
    shift = (-0.58, 0.97)
    raw = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40), outline="fitted")
    got = shell.derive(R.shell_points(*cols), LON, LAT, box_m(40), outline="fitted", shift_m=shift)
    moved = np.asarray(got.roof_outline_m) - np.asarray(raw.roof_outline_m)
    assert moved == pytest.approx(np.tile(shift, (len(moved), 1)), abs=1e-6)
    assert got.perimeter_m == pytest.approx(raw.perimeter_m, rel=1e-9)
    assert got.gutter_m == pytest.approx(raw.gutter_m, rel=1e-9)


def test_the_setting_reaches_the_gather_config() -> None:
    from basis.config import Settings

    plain = Settings(_env_file=None, env="test")
    assert plain.geo_lidar_outline == "squared"  # EVAL_REPORT 194
    assert GatherConfig.of(plain).lidar_outline == "squared"
    on = Settings(_env_file=None, env="test", geo_lidar_outline="fitted")
    assert GatherConfig.of(on).lidar_outline == "fitted"
    assert "fitted" in lidar.OutlineMethod.__args__


async def test_the_gather_stores_how_the_outline_was_drawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []

    async def found(*_a: Any, **kw: Any) -> lidar.LidarSummary:
        seen.append(kw)
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary(
            "P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5, outline_method=kw["outline"]
        )

    async def read(
        _c: Any, lon: float, lat: float, box: Any, *, max_nodes: int
    ) -> shell.PointsRead:
        return shell.PointsRead(gather_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)
    base: dict[str, Any] = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)
    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**base))
    assert await gatherer.run(gid) == "succeeded"
    plain = store.finished[gid]["lidar"]
    assert seen[-1]["outline"] == "grid" and "outline_method" not in plain["shell"]

    on = GatherConfig(**base, lidar_outline="fitted")
    store, gatherer, gid, _ = setup(tmp_path, servers(), on)
    assert await gatherer.run(gid) == "succeeded"
    summary = store.finished[gid]["lidar"]
    assert seen[-1]["outline"] == "fitted" and summary["outline_method"] == "fitted"
    got = summary["shell"]
    assert got["code"] is None and got["outline_method"] in ("fitted", "grid")
    assert got["roof_plan_m2"] == plain["shell"]["roof_plan_m2"]
    assert got["perimeter_m"] == pytest.approx(plain["shell"]["perimeter_m"], rel=0.08)
    # The route reads the stored record as it reads today's.
    from basis.api.routes.property_public import _lidar_out

    out = _lidar_out(summary)
    assert out is not None and out.shell is not None and len(out.shell.wall_outline) >= 4
