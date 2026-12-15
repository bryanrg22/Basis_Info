"""evals.outline_eval: the shape metrics on polygons whose answers are known in closed form, the
rebuild of the shell's building (its outline and section-105 quantities exactly derive's), the
paired interval, and a whole run on a synthetic house."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.geo import outline as ol
from basis.geo import shell
from evals import outline_eval as oe
from evals import outline_points as op

from ..geo.test_parcels_and_lidar import LAT, LON, box_m
from ..geo.test_shell import cloud, points, stack
from ..geo.test_wall_planes import wall

SQ = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
L_SHAPE = [(0.0, 0.0), (10.0, 0.0), (10.0, 5.0), (5.0, 5.0), (5.0, 10.0), (0.0, 10.0)]


# ------------------------------------------------------------------ intersection and IoU


@pytest.mark.parametrize(
    ("other", "area"),
    [
        (SQ, 100.0),  # identical: every edge shared, running the same way
        ([(5.0, 5.0), (15.0, 5.0), (15.0, 15.0), (5.0, 15.0)], 25.0),
        ([(10.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0)], 0.0),  # touching along an edge
        ([(0.0, 0.0), (10.0, 0.0), (10.0, 5.0), (0.0, 5.0)], 50.0),  # three edges shared
        ([(20.0, 20.0), (30.0, 20.0), (30.0, 30.0)], 0.0),  # apart
        ([(5.0, 0.0), (10.0, 5.0), (5.0, 10.0), (0.0, 5.0)], 50.0),  # a diamond inside
        ([(-5.0, -5.0), (15.0, -5.0), (15.0, 15.0), (-5.0, 15.0)], 100.0),  # contains it
        (L_SHAPE, 75.0),  # non-convex
    ],
)
def test_intersection_area_known_answers(other: list[tuple[float, float]], area: float) -> None:
    assert oe.intersection_area(SQ, other) == pytest.approx(area, abs=1e-9)
    assert oe.intersection_area(other, SQ) == pytest.approx(area, abs=1e-9)
    assert oe.intersection_area(SQ[::-1], other[::-1]) == pytest.approx(area, abs=1e-9)


def test_intersection_of_two_non_convex_shapes() -> None:
    inner = [(2.0, 2.0), (8.0, 2.0), (8.0, 8.0), (2.0, 8.0)]
    assert oe.intersection_area(L_SHAPE, inner) == pytest.approx(36 - 9)
    flipped = [(10 - x, 10 - y) for x, y in L_SHAPE]  # the other L: they share two 5 x 5 squares
    assert oe.intersection_area(L_SHAPE, flipped) == pytest.approx(50.0)


def test_intersection_agrees_with_a_fine_raster_on_turned_shapes() -> None:
    a = [(float(x), float(y)) for x, y in ol.rotate(np.asarray(L_SHAPE), 0.4)]
    b = [(x + 1.3, y - 0.7) for x, y in SQ]
    xs, ys = np.meshgrid(np.arange(-15, 20, 0.02) + 0.01, np.arange(-15, 20, 0.02) + 0.01)
    q = np.column_stack([xs.ravel(), ys.ravel()])
    raster = float((oe.points_in(q, np.asarray(a)) & oe.points_in(q, np.asarray(b))).sum()) * 4e-4
    assert oe.intersection_area(a, b) == pytest.approx(raster, rel=2e-3)


def test_iou() -> None:
    assert oe.iou(SQ, SQ) == 1.0
    shifted = [(x + 1.0, y) for x, y in SQ]
    assert oe.iou(SQ, shifted) == pytest.approx(90 / 110)
    assert oe.iou(SQ, [(20.0, 20.0), (21.0, 20.0), (21.0, 21.0)]) == 0.0


# ------------------------------------------------------------------ the other metrics


def test_shape_metrics_of_a_square_moved_one_metre_east() -> None:
    m = oe.shape_metrics([(x + 1.0, y) for x, y in SQ], SQ)
    assert m["iou"] == pytest.approx(90 / 110)
    # Each boundary: 20 m on the other's boundary (0) and 20 m one metre off it.
    assert m["c2t_mean_m"] == pytest.approx(0.5, abs=0.01)
    assert m["t2c_mean_m"] == pytest.approx(0.5, abs=0.01)
    assert m["dist_p95_m"] == pytest.approx(1.0)
    assert m["hausdorff_m"] == pytest.approx(1.0)
    # PoLiS: of each square's corners, two lie on the other's boundary and two 1 m off it.
    assert m["polis_m"] == pytest.approx(0.5)
    assert m["area_pct"] == pytest.approx(0.0) and m["perimeter_pct"] == pytest.approx(0.0)
    assert m["corners"] == m["truth_corners"] == 4 and m["corner_ratio"] == 1.0
    assert m["centroid_east_m"] == pytest.approx(1.0) and m["centroid_north_m"] == pytest.approx(0)


def test_shape_metrics_of_a_grown_square() -> None:
    grown = [(-0.5, -0.5), (10.5, -0.5), (10.5, 10.5), (-0.5, 10.5)]
    m = oe.shape_metrics(grown, SQ)
    assert m["iou"] == pytest.approx(100 / 121)
    assert m["area_pct"] == pytest.approx(21.0)
    assert m["perimeter_pct"] == pytest.approx(10.0)
    assert m["t2c_max_m"] == pytest.approx(0.5)
    assert m["c2t_max_m"] == pytest.approx(math.hypot(0.5, 0.5))
    assert m["centroid_east_m"] == pytest.approx(0.0, abs=1e-12)


def test_corners_ignore_a_nearly_straight_run() -> None:
    assert oe.corners(SQ) == 4
    assert oe.corners(L_SHAPE) == 6
    wobbly = [(0.0, 0.0), (5.0, 0.2), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert oe.corners(wobbly) == 4  # the 4.6 degree bends are no corner
    assert oe.corners(wobbly, min_turn_deg=1.0) == 5


def test_centroid_and_sampling() -> None:
    # The 10 x 10 square (centre 5) less the 5 x 5 one (centre 7.5): (500 - 187.5) / 75.
    assert oe.centroid(L_SHAPE) == pytest.approx((312.5 / 75, 312.5 / 75))
    s = oe.sample_boundary(np.asarray(SQ), 0.5)
    assert len(s) == 80 and float(np.hypot(*np.diff(s, axis=0).T).max()) <= 0.5 + 1e-12


def test_paired_interval() -> None:
    got = oe.paired([1.0, 2.0, 3.0, 4.0], [2.0, 3.0, 4.0, 5.5])
    d = np.array([1.0, 1.0, 1.0, 1.5])
    assert got["mean"] == pytest.approx(d.mean())
    assert got["ci95"] == pytest.approx(3.182446 * d.std(ddof=1) / 2, rel=1e-5)


# ------------------------------------------------------------------ the rebuild


@pytest.mark.parametrize("roof_class", [6, 1])  # class 6, then the own classification
def test_rebuild_reproduces_derives_outline_and_quantities(roof_class: int) -> None:
    cols = cloud(roof="hip", density=6.0, roof_class=roof_class)
    b = oe.rebuild(points(cols), LON, LAT, box_m(40))
    assert b is not None
    assert b.classification == ("lidar" if roof_class == 6 else "own")
    assert oe.check_rebuild(b) and oe.check_downstream(b)
    rings = oe.run_candidates(b)
    assert rings["grid-0.5"][0] == [tuple(p) for p in b.shell.roof_outline_m]
    for cid, (ring, seconds, _) in rings.items():
        assert len(ring) >= 3, cid
        assert seconds >= 0
        assert ring_simple(ring), cid
    # The hip roof is a 17 x 11 m rectangle on the grid: the cell candidates and the box read
    # its area; the boundary-point candidates run through the outermost points, inside the
    # edge (about half a point spacing), so they read under it.
    for cid in ("grid-0.5", "grid-0.5-turned", "box", "grid-0.5+square"):
        assert ol.signed_area(rings[cid][0]) == pytest.approx(17 * 11, rel=0.05), cid
    for cid in ("alpha-2L", "lines", "lines+square"):
        assert 0.88 * 17 * 11 < ol.signed_area(rings[cid][0]) < 17 * 11, cid


@pytest.mark.parametrize("how", ["keep", "drop"])
def test_rebuild_fits_the_planes_as_derive_does_under_wall_planes(how: str) -> None:
    """``GEO_SHELL_WALL_PLANES`` (EVAL_REPORT 150) reaches the rebuilt building: its shell and
    its planes are derive's own, with the wall's plane (keep) or without it (drop)."""
    pts = points(stack(cloud(), wall(-5.0)))
    b = oe.rebuild(pts, LON, LAT, box_m(40), wall_planes=how)  # type: ignore[arg-type]
    s = shell.derive(pts, LON, LAT, box_m(40), wall_planes=how)  # type: ignore[arg-type]
    assert b is not None and oe.check_rebuild(b)
    assert b.shell.roof_area_m2 == s.roof_area_m2 and b.shell.roof_outline_m == s.roof_outline_m
    slopes = [shell.plane_slope_deg(normal) for normal, _ in b.planes]
    assert (max(slopes) > 85.0) == (how == "keep")
    assert all(slope <= shell.WALL_ANGLE_DEG for slope in slopes) == (how == "drop")
    assert int(b.plane_of.max()) == len(b.planes) - 1


@pytest.mark.parametrize("how", ["keep", "drop"])
def test_rebuild_gives_the_setting_to_both_plane_fits_of_an_own_classified_roof(
    how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An own-classified roof's edge is grown on a first plane fit, and derive gives that fit
    the setting too: so does the rebuild, or its cells could differ from the shell's."""
    seen: list[object] = []
    fit = shell._planes_on

    def spy(pts: Any, *args: Any, **kw: Any) -> Any:
        seen.append((args, kw))
        return fit(pts, *args, **kw)

    pts = points(cloud(roof="hip", density=6.0, roof_class=1))
    monkeypatch.setattr(shell, "_planes_on", spy)
    b = oe.rebuild(pts, LON, LAT, box_m(40), wall_planes=how)  # type: ignore[arg-type]
    assert b is not None and b.classification == "own" and oe.check_rebuild(b)
    # derive's two fits (seed and setting by position), then the rebuild's two (by name).
    assert seen == [
        ((shell.RANSAC_SEED, how, shell.WALL_ANGLE_DEG), {}),
        ((shell.RANSAC_SEED, how, shell.WALL_ANGLE_DEG), {}),
        ((), {"wall_planes": how}),
        ((), {"wall_planes": how}),
    ]


def test_rebuild_s_default_is_derive_s_the_shell_as_it_was() -> None:
    pts = points(stack(cloud(), wall(-5.0)))
    b = oe.rebuild(pts, LON, LAT, box_m(40))
    assert b is not None and b.shell == shell.derive(pts, LON, LAT, box_m(40))
    assert max(shell.plane_slope_deg(normal) for normal, _ in b.planes) > 85.0


def ring_simple(ring: list[tuple[float, float]]) -> bool:
    from basis.domain.traced import ring_problem

    return ring_problem(ring) is None and ol.signed_area(ring) > 0


def test_downstream_on_a_candidate_changes_only_the_outline_quantities() -> None:
    b = oe.rebuild(points(cloud(density=6.0)), LON, LAT, box_m(40))
    assert b is not None
    box = ol.min_area_rectangle(b.roof_xy)
    got = oe.downstream(b, box)
    assert got["perimeter_m"] == pytest.approx(2 * (16 + 10), rel=0.03)
    assert got["gutter_m"] == pytest.approx(2 * 17, rel=0.03)


# ------------------------------------------------------------------ the fetcher's choices


def test_outer_rings_takes_every_part_of_a_multipolygon() -> None:
    sq = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
    far = [[5, 5], [6, 5], [6, 6], [5, 6], [5, 5]]
    got = op.outer_rings({"type": "MultiPolygon", "coordinates": [[sq], [far]]})
    assert len(got) == 2 and got[1][0] == (5.0, 5.0) and len(got[0]) == 4
    assert len(op.outer_rings({"type": "Polygon", "coordinates": [sq]})) == 1
    assert op.outer_rings({"type": "Point", "coordinates": [0, 0]}) == []


def test_interior_point_of_a_u() -> None:
    u = [
        (0.0, 0.0),
        (3.0, 0.0),
        (3.0, 3.0),
        (2.0, 3.0),
        (2.0, 1.0),
        (1.0, 1.0),
        (1.0, 3.0),
        (0.0, 3.0),
    ]
    x, y = op.interior_point(u)
    from evals import site_truth as st

    assert st.inside((x, y), u)


# ------------------------------------------------------------------ a whole run


def test_a_run_on_a_synthetic_habs_house_leaves_a_record(tmp_path: Path) -> None:
    """The HABS path on one house whose points are the synthetic hip roof (written as the
    cache would be), through main: a record, every case passed, today's outline first."""
    from evals import measure_points
    from evals import measure_truth as mt

    truth_dir = tmp_path / "truth"
    truth_dir.mkdir()
    src = sorted(mt.FIXTURES.glob("*.json"))[0]
    house = json.loads(src.read_text())
    house["location"]["lon"], house["location"]["lat"] = LON, LAT
    (truth_dir / src.name).write_text(json.dumps(house))
    geo = tmp_path / "geo" / house["id"]
    geo.mkdir(parents=True)
    p = points(cloud(roof="hip", density=6.0))

    class Read:
        points = p

    measure_points.save_points(geo, Read())  # type: ignore[arg-type]
    from basis.geo.geometry import from_mercator

    x0, y0, x1, y1 = box_m(40)
    w, s = from_mercator(x0, y0)
    e, n = from_mercator(x1, y1)
    (geo / "points.json").write_text(
        json.dumps({"project": "synthetic", "box_lonlat": [w, s, e, n]})
    )
    out = tmp_path / "run"
    code = oe.main(
        ["--out", str(out), "--habs", str(tmp_path / "geo"), "--habs-truth", str(truth_dir)]
    )
    assert code == 0
    doc = json.loads((out / "outline_eval.json").read_text())
    assert doc["cases"][0]["meta"]["rebuild_exact"] and doc["cases"][0]["meta"]["downstream_exact"]
    assert (out / "manifest.json").is_file() and (out / "outline_eval.md").is_file()


# ------------------------------------------------------------------ a house drawn in parts


def test_union_of_parts_that_share_an_edge_is_one_ring() -> None:
    right = [(10.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0)]
    garage = [(20.0, 2.0), (26.0, 2.0), (26.0, 8.0), (20.0, 8.0)]
    ring = oe.union_ring([SQ, right, garage])
    assert oe.corners(ring) == 8
    assert ol.signed_area(ring) == pytest.approx(236.0, abs=0.5)
    assert oe.iou(ring, [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)]) > 0.84


@pytest.mark.parametrize("angle", [0.0, 0.1, 0.3, 0.45, 0.6, 0.785])
def test_union_of_one_turned_part_is_that_part_within_the_raster(angle: float) -> None:
    turned = [(float(x), float(y)) for x, y in ol.rotate(np.asarray(L_SHAPE), angle)]
    ring = oe.union_ring([turned])
    assert oe.iou(ring, turned) > 0.99
    assert oe.shape_metrics(ring, turned)["hausdorff_m"] < 0.05
    assert oe.corners(ring) == 6


def test_house_parts_joins_touching_outlines_only() -> None:
    right = [(10.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0)]
    beyond = [(20.0, 0.0), (25.0, 0.0), (25.0, 5.0), (20.0, 5.0)]  # touches right, not SQ
    shed = [(0.0, 11.0), (3.0, 11.0), (3.0, 14.0), (0.0, 14.0)]  # 1 m off
    assert oe.house_parts([SQ, right, beyond, shed], 0) == [0, 1, 2]
    assert oe.house_parts([SQ, right, beyond, shed], 3) == [3]
