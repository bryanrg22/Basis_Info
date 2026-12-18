"""The lidar building on the pin's datum, and its outline as an alpha shape (EVAL_REPORT 129.1
and 129.2; ``GEO_LIDAR_DATUM``, ``GEO_LIDAR_OUTLINE``).

Synthetic tiles are written with "NAD 83 numbers": the true points moved by the negative of a
known shift, as the real tiles are. With the shift given, the summary and the shell are the
uncorrected ones moved by exactly the shift (no cell, footprint or height changes), which puts
them where the true points are to within the 0.5 m grid; without it they sit the datum
difference away. With the defaults nothing changes (``test_lidar_outline`` and
``test_shell_unchanged`` pin the numbers main computed)."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.domain.traced import plane
from basis.geo import datum, lidar, shell
from basis.geo import outline as shapes
from basis.geo.gather import GatherConfig
from basis.geo.geometry import to_mercator

from .test_gather import servers, setup, shell_points
from .test_parcels_and_lidar import LAT, LON, box_m, synthetic_points
from .test_shell import cloud, points

K = math.cos(math.radians(LAT))
SHIFT = (-0.58, 0.97)  # the size and direction measured in Fairfax County


def as_tiles(p: lidar.Points, shift: tuple[float, float]) -> lidar.Points:
    """The true points with the numbers a tile carries: each moved by the negative of the
    shift that puts them right."""
    return lidar.Points(p.x - shift[0] / K, p.y - shift[1] / K, p.z, p.cls)


def shell_tiles(p: shell.ShellPoints, shift: tuple[float, float]) -> shell.ShellPoints:
    return dataclasses.replace(p, x=p.x - shift[0] / K, y=p.y - shift[1] / K)


def metres(ring: Any) -> list[tuple[float, float]]:
    """A lon/lat ring in metres east and north of the pin."""
    cx, cy = to_mercator(LON, LAT)
    return [
        ((to_mercator(lon, lat)[0] - cx) * K, (to_mercator(lon, lat)[1] - cy) * K)
        for lon, lat in ring
    ]


def area_m2(ring: Any) -> float:
    return shapes.signed_area(metres(ring))


def centre(ring: Any) -> tuple[float, float]:
    """The ring's centre of area, in metres east and north of the pin."""
    m = np.asarray(metres(ring))
    x, y = m[:, 0] - m[0, 0], m[:, 1] - m[0, 1]
    xn, yn = np.roll(x, -1), np.roll(y, -1)
    cross = x * yn - xn * y
    area = cross.sum() / 2
    cx = ((x + xn) * cross).sum() / (6 * area) + m[0, 0]
    cy = ((y + yn) * cross).sum() / (6 * area) + m[0, 1]
    return float(cx), float(cy)


# ------------------------------------------------------------------ the summary: datum


def test_the_defaults_are_the_summary_as_it_was() -> None:
    pts = synthetic_points()
    plain = lidar.measure(pts, LON, LAT, box_m(40))
    spelled = lidar.measure(pts, LON, LAT, box_m(40), shift_m=(0.0, 0.0), outline="grid")
    assert plain == spelled
    assert lidar.measure_drawn(pts, LON, LAT, box_m(40))[:3] == plain
    assert lidar.measure_drawn(pts, LON, LAT, box_m(40))[3] == "grid"


def test_tiles_with_nad83_numbers_come_back_where_the_true_points_are() -> None:
    true = synthetic_points()
    _, _, want = lidar.measure(true, LON, LAT, box_m(40))
    tiles = as_tiles(true, SHIFT)
    _, _, placed = lidar.measure(tiles, LON, LAT, box_m(40), shift_m=SHIFT)
    _, _, raw = lidar.measure(tiles, LON, LAT, box_m(40))
    assert want is not None and placed is not None and raw is not None
    # Corrected: where the true points are, to within the grid (the cells are laid from the
    # edge of the area read, so tiles moved by a part of a cell are binned a little
    # differently: the footprint within 2 %, the centre within half a cell).
    assert placed.footprint_m2 == pytest.approx(want.footprint_m2, rel=0.02)
    for key in ("peak_m", "max_m", "eave_m", "ground_elevation_m"):
        assert getattr(placed, key) == pytest.approx(getattr(want, key), abs=0.02), key
    assert placed.points == want.points and placed.distance_m == want.distance_m == 0.0
    assert math.dist(centre(placed.outline), centre(want.outline)) < 0.25
    # Uncorrected: the outline sits the datum difference away, 0.58 m east and 0.97 m south.
    off = np.subtract(centre(raw.outline), centre(want.outline))
    assert off == pytest.approx((-SHIFT[0], -SHIFT[1]), abs=0.25)


def test_the_shift_moves_the_outline_and_changes_no_number() -> None:
    """On the same tiles, the corrected outline is the uncorrected one moved by the shift:
    the cells, the footprint and the heights are untouched."""
    tiles = synthetic_points()
    _, _, raw = lidar.measure(tiles, LON, LAT, box_m(40))
    _, _, placed = lidar.measure(tiles, LON, LAT, box_m(40), shift_m=SHIFT)
    assert raw is not None and placed is not None
    assert dataclasses.replace(placed, outline=()) == pytest.approx(
        dataclasses.replace(raw, outline=())
    )
    assert placed.footprint_m2 == raw.footprint_m2 and placed.points == raw.points
    for got, was in zip(metres(placed.outline), metres(raw.outline), strict=True):
        assert np.subtract(got, was) == pytest.approx(SHIFT, abs=1e-6)


def test_the_pin_is_looked_up_where_it_is_among_the_tiles_points() -> None:
    """A pin 0.6 m outside the east wall. The tiles' numbers put the wall 1 m further east,
    over the pin: uncorrected, the pin reads as on the building; corrected, beside it."""
    shift = (-1.0, 0.0)
    true = synthetic_points()  # the building spans 5 m east and west of the pin
    k = 1 / K
    beside = lidar.Points(true.x - 5.6 * k, true.y, true.z, true.cls)  # east wall at -0.6 m
    _, _, want = lidar.measure(beside, LON, LAT, box_m(40))
    tiles = as_tiles(beside, shift)
    _, _, raw = lidar.measure(tiles, LON, LAT, box_m(40))
    _, _, placed = lidar.measure(tiles, LON, LAT, box_m(40), shift_m=shift)
    assert want is not None and raw is not None and placed is not None
    assert raw.distance_m == 0.0
    assert placed.distance_m == pytest.approx(want.distance_m, abs=1e-9) and placed.distance_m > 0.3


# ------------------------------------------------------------------ the summary: alpha shape


def turned_house(deg: float, *, density: float = 6.0, seed: int = 3) -> lidar.Points:
    """A 16 x 10 m flat roof 5 m up, turned ``deg`` degrees, on flat ground over 80 x 80 m."""
    rng = np.random.default_rng(seed)
    n = int(16 * 10 * density)
    u, v = rng.uniform(-8, 8, n), rng.uniform(-5, 5, n)
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    e, north = c * u - s * v, s * u + c * v
    g = int(80 * 80 * 4)
    ge, gn = rng.uniform(-40, 40, g), rng.uniform(-40, 40, g)
    gu, gv = c * ge + s * gn, -s * ge + c * gn
    keep = ~((np.abs(gu) <= 8.6) & (np.abs(gv) <= 5.6))
    ge, gn = ge[keep], gn[keep]
    cx, cy = to_mercator(LON, LAT)
    x = cx + np.concatenate([e, ge]) / K
    y = cy + np.concatenate([north, gn]) / K
    z = np.concatenate([np.full(n, 105.0), np.full(ge.size, 100.0)])
    cls = np.concatenate([np.full(n, lidar.BUILDING), np.full(ge.size, lidar.GROUND)])
    return lidar.Points(x, y, z, cls.astype(np.int64))


@pytest.mark.parametrize("deg", [0.0, 17.0, 30.0, 45.0])
def test_the_alpha_outline_is_a_simple_ring_close_to_the_roof(deg: float) -> None:
    pts = turned_house(deg)
    _, _, grid, drawn_grid = lidar.measure_drawn(pts, LON, LAT, box_m(40))
    _, _, alpha, drawn = lidar.measure_drawn(pts, LON, LAT, box_m(40), outline="alpha")
    assert grid is not None and alpha is not None
    assert (drawn_grid, drawn) == ("grid", "alpha")
    # Only the ring differs: the footprint stays the cells', the heights the same points'.
    assert dataclasses.replace(alpha, outline=()) == dataclasses.replace(grid, outline=())
    ring = metres(alpha.outline)
    assert shapes.is_simple_ccw(ring) and len(ring) >= 4
    # The alpha shape's corners are roof points, so it never reaches past the roof (160 m2);
    # at 6 points a square metre it is within 8 % under it. The cells reach past it.
    assert 0.92 * 160 < shapes.signed_area(ring) <= 160.0
    assert area_m2(grid.outline) > shapes.signed_area(ring)
    c, s = math.cos(math.radians(-deg)), math.sin(math.radians(-deg))
    for e, n in ring:
        assert abs(c * e - s * n) <= 8.0 + 1e-6 and abs(s * e + c * n) <= 5.0 + 1e-6


def test_the_alpha_ring_is_the_candidate_the_harness_scored() -> None:
    """``alpha_ring`` is alpha-1.5L of ``evals.outline_eval``: the alpha shape at 1.5 mean
    spacings, simplified at the cells' tolerance."""
    rng = np.random.default_rng(11)
    east, north = rng.uniform(-8, 8, 900), rng.uniform(-5, 5, 900)
    plan = 170.0
    got = lidar.alpha_ring(east, north, plan)
    radius = 1.5 * math.sqrt(plan / 900)
    raw = shapes.alpha_shape(np.column_stack([east, north]), radius)
    assert got == lidar.simplify_ring(raw, lidar.OUTLINE_TOLERANCE_M)
    assert lidar.ALPHA_SPACINGS == 1.5 and 4 <= len(got) < len(raw)


def test_where_no_alpha_shape_can_be_drawn_the_cells_outline_is_kept() -> None:
    assert lidar.alpha_ring(np.array([0.0, 1.0]), np.array([0.0, 1.0]), 4.0) == []
    line = np.linspace(-5, 5, 40)
    assert lidar.alpha_ring(line, np.zeros(40), 10.0) == []  # all on one line
    assert lidar.alpha_ring(np.zeros(0), np.zeros(0), 0.0) == []
    # A roof whose points lie on one line: a strip of cells is traced, no alpha shape exists.
    rng = np.random.default_rng(5)
    g = 20000
    ge, gn = rng.uniform(-40, 40, g), rng.uniform(-40, 40, g)
    keep = ~((np.abs(ge) <= 6) & (np.abs(gn) <= 1.5))
    ge, gn = ge[keep], gn[keep]
    cx, cy = to_mercator(LON, LAT)
    x = cx + np.concatenate([line, ge]) / K
    y = cy + np.concatenate([np.full(40, 0.25), gn]) / K
    z = np.concatenate([np.full(40, 104.0), np.full(ge.size, 100.0)])
    cls = np.concatenate([np.full(40, lidar.BUILDING), np.full(ge.size, lidar.GROUND)])
    pts = lidar.Points(x, y, z, cls.astype(np.int64))
    _, _, grid, _ = lidar.measure_drawn(pts, LON, LAT, box_m(40))
    _, _, alpha, drawn = lidar.measure_drawn(pts, LON, LAT, box_m(40), outline="alpha")
    assert grid is not None and alpha == grid and drawn == "grid"


def test_both_together_on_the_summary() -> None:
    true = turned_house(30.0)
    _, _, want = lidar.measure(true, LON, LAT, box_m(40), outline="alpha")
    _, _, got = lidar.measure(
        as_tiles(true, SHIFT), LON, LAT, box_m(40), shift_m=SHIFT, outline="alpha"
    )
    assert want is not None and got is not None and len(got.outline) == len(want.outline)
    for a, b in zip(metres(got.outline), metres(want.outline), strict=True):
        assert a == pytest.approx(b, abs=1e-6)


# ------------------------------------------------------------------ the shell


def derive(p: shell.ShellPoints, **kw: Any) -> shell.Shell:
    return shell.derive(p, LON, LAT, box_m(40), **kw)


QUANTITIES = (
    "roof_plan_m2",
    "roof_perimeter_m",
    "footprint_m2",
    "perimeter_m",
    "long_side_m",
    "ground_elevation_m",
    "eave_m",
    "eave_main_m",
    "ridge_m",
    "roof_area_m2",
    "pitch_deg",
    "gutter_m",
    "wall_face_m2",
)


@pytest.mark.parametrize("roof_class", [lidar.BUILDING, 1])
def test_the_shift_moves_the_shell_and_changes_no_quantity(roof_class: int) -> None:
    """Class-6 roofs and roofs the shell classifies itself: on the same tiles the corrected
    shell is the uncorrected one with every outline and edge moved by the shift."""
    tiles = shell_tiles(
        points(cloud(roof="hip", density=6.0, roof_class=roof_class, seed=5)), SHIFT
    )
    raw = derive(tiles)
    got = derive(tiles, shift_m=SHIFT)
    assert raw.code is None and got.code is None
    assert got.datum_shift_m == SHIFT and raw.datum_shift_m == (0.0, 0.0)
    for key in QUANTITIES:
        assert getattr(got, key) == pytest.approx(getattr(raw, key), rel=1e-9), key
    assert (got.building_points, got.stories_estimate, got.offset_method, got.classification) == (
        raw.building_points,
        raw.stories_estimate,
        raw.offset_method,
        raw.classification,
    )
    assert len(got.planes) == len(raw.planes) and len(got.edges) == len(raw.edges)
    assert [e.kind for e in got.edges] == [e.kind for e in raw.edges]
    for name in ("roof_outline_m", "wall_outline_m"):
        moved = np.asarray(getattr(got, name)) - np.asarray(getattr(raw, name))
        assert moved == pytest.approx(np.tile(SHIFT, (len(moved), 1)), abs=1e-6), name
    for name in ("roof_outline_lonlat", "wall_outline_lonlat"):
        moved = np.asarray(metres(getattr(got, name))) - np.asarray(metres(getattr(raw, name)))
        assert moved == pytest.approx(np.tile(SHIFT, (len(moved), 1)), abs=1e-6), name
    for a_edge, b_edge in zip(got.edges_lonlat, raw.edges_lonlat, strict=True):
        moved = np.asarray(metres(a_edge)) - np.asarray(metres(b_edge))
        assert moved == pytest.approx(np.tile(SHIFT, (2, 1)), abs=1e-6)


def test_the_corrected_shell_is_where_the_true_points_put_it() -> None:
    true = points(cloud(roof="hip", density=6.0, seed=5))
    want = derive(true)
    tiles = shell_tiles(true, SHIFT)
    got, raw = derive(tiles, shift_m=SHIFT), derive(tiles)
    assert math.dist(centre(got.roof_outline_lonlat), centre(want.roof_outline_lonlat)) < 0.25
    off = np.subtract(centre(raw.roof_outline_lonlat), centre(want.roof_outline_lonlat))
    assert off == pytest.approx((-SHIFT[0], -SHIFT[1]), abs=0.25)
    assert got.perimeter_m == pytest.approx(want.perimeter_m, rel=0.02)
    assert got.eave_main_m == pytest.approx(want.eave_main_m, abs=0.05)


def test_the_shell_s_alpha_outline_carries_walls_eaves_and_gutters() -> None:
    """A 16 x 10 m gable house with 0.5 m overhangs (roof 17 x 11 m): the alpha outline is the
    roof within its points' reach, the walls are it less the overhang, the gutters its two
    long eaves; the plan area and the planes stay the cells'."""
    pts = points(cloud(roof="gable", density=8.0))
    grid = derive(pts, overhang_m=0.5)
    alpha = derive(pts, overhang_m=0.5, outline="alpha")
    assert (grid.outline_method, alpha.outline_method) == ("grid", "alpha")
    assert alpha.perimeter_m is not None and grid.perimeter_m is not None
    assert alpha.gutter_m is not None and alpha.eave_main_m is not None
    assert alpha.code is None and alpha.classification == "lidar"
    ring = list(alpha.roof_outline_m)
    assert shapes.is_simple_ccw(ring)
    assert 0.93 * 187 < shapes.signed_area(ring) <= 187.0
    # The alpha shape's corners are roof points, so the ring sits about half a point spacing
    # inside the roof's edge (0.18 m a side at 8 points a square metre) and its corners are
    # cut by the simplification: the walls come out short of the true 52 m, never long, and
    # the eave is read a little way up the slope. The cells here are the roof exactly (the
    # roof sits on the grid), so this is the grid's best case and the alpha shape's cost.
    assert 0.94 * 52 < alpha.perimeter_m <= 52.0 and grid.perimeter_m == pytest.approx(52, rel=0.02)
    assert 0.92 * 34 < alpha.gutter_m <= 34.0
    assert 3.0 <= alpha.eave_main_m < 3.25
    assert alpha.wall_face_m2 == pytest.approx(52 * 3.0, rel=0.06)
    for key in (
        "roof_plan_m2",
        "roof_area_m2",
        "pitch_deg",
        "eave_m",
        "ridge_m",
        "building_points",
    ):
        assert getattr(alpha, key) == getattr(grid, key), key
    # The record the gather stores: the outline in lon/lat is the ring drawn.
    record = shell.as_record(alpha)
    assert len(record["roof_outline"]) == len(ring)
    lats = [lat for _, lat in record["roof_outline"]]
    feet = plane(
        [(lon, lat) for lon, lat in record["roof_outline"]],
        record["roof_outline"][0],
        (min(lats) + max(lats)) / 2,
    )
    assert shapes.signed_area(feet) * 0.3048**2 == pytest.approx(shapes.signed_area(ring), rel=1e-3)


def test_the_shell_s_alpha_ring_is_the_harness_candidate() -> None:
    """The shell draws exactly alpha-1.5L of ``evals.outline_eval`` (what EVAL_REPORT 128.3
    scored), on a class-6 roof and on one it classified itself."""
    from evals import outline_eval as oe

    for kw in (
        dict(roof="hip", density=5.0, seed=3),
        dict(roof="gable", density=6.0, roof_class=1, seed=9),
    ):
        pts = points(cloud(**kw))  # type: ignore[arg-type]
        built = oe.rebuild(pts, LON, LAT, box_m(40))
        assert built is not None
        want = oe._alpha(built, 1.5)
        got = derive(pts, outline="alpha")
        assert list(got.roof_outline_m) == want and len(want) >= 4


def test_a_shell_under_trees_still_says_how_it_was_drawn() -> None:
    from .test_shell import stack, tree

    rng = np.random.default_rng(2)
    cols = stack(cloud(roof="gable", density=6.0), tree(rng, (0.0, 0.0), 6.0))
    got = derive(points(cols), outline="alpha", shift_m=SHIFT)
    if got.code is not None and got.roof_outline_m:
        assert got.outline_method == "alpha" and got.datum_shift_m == SHIFT


# ------------------------------------------------------------------ the gather


async def test_the_gather_passes_the_settings_and_records_what_it_did(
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
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)
    base = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)

    # The defaults: nothing new is passed on or stored.
    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**base))  # type: ignore[arg-type]
    assert await gatherer.run(gid) == "succeeded"
    plain = store.finished[gid]["lidar"]
    assert seen[-1]["shift_m"] == (0.0, 0.0) and seen[-1]["outline"] == "grid"
    assert "datum_shift_m" not in plain and "outline_method" not in plain
    assert "datum_shift_m" not in plain["shell"] and "outline_method" not in plain["shell"]

    on = GatherConfig(**base, lidar_datum="nad83", lidar_outline="alpha")  # type: ignore[arg-type]
    store, gatherer, gid, _ = setup(tmp_path, servers(), on)
    assert await gatherer.run(gid) == "succeeded"
    summary = store.finished[gid]["lidar"]
    row = store.gathers[gid]
    want = datum.lidar_shift_m(row.lat, row.lon)
    assert seen[-1]["shift_m"] == want and seen[-1]["outline"] == "alpha"
    assert math.hypot(*want) > 0.9
    assert summary["datum_shift_m"] == [round(want[0], 3), round(want[1], 3)]
    assert summary["outline_method"] == "alpha"
    got = summary["shell"]
    assert got["code"] is None and got["outline_method"] == "alpha"
    assert got["datum_shift_m"] == summary["datum_shift_m"]
    # The shell is the same house, placed by the shift: its quantities are the plain shell's
    # outline method apart, and its walls sit the shift away.
    assert got["eave_main_m"] == pytest.approx(plain["shell"]["eave_main_m"], abs=0.25)
    assert got["perimeter_m"] == pytest.approx(plain["shell"]["perimeter_m"], rel=0.06)
    moved = np.subtract(centre(got["wall_outline"]), centre(plain["shell"]["wall_outline"]))
    assert moved == pytest.approx(want, abs=0.35)
    # The route reads the stored record with its two new keys (it does not return them yet).
    from basis.api.routes.property_public import _lidar_out

    out = _lidar_out(summary)
    assert out is not None and out.shell is not None and len(out.shell.wall_outline) >= 4
    assert out.building is not None and out.building.footprint_m2 == 200.0
    assert _lidar_out(plain) is not None


def test_the_settings_reach_the_gather_config() -> None:
    from basis.config import Settings

    plain = GatherConfig.of(Settings(_env_file=None, env="test"))
    assert (plain.lidar_datum, plain.lidar_outline) == ("nad83", "squared")  # EVAL_REPORT 132, 194
    assert (GatherConfig().lidar_datum, GatherConfig().lidar_outline) == ("off", "grid")
    other = GatherConfig.of(
        Settings(_env_file=None, env="test", geo_lidar_datum="off", geo_lidar_outline="alpha")
    )
    assert (other.lidar_datum, other.lidar_outline) == ("off", "alpha")
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_lidar_outline="circle")  # type: ignore[arg-type]
