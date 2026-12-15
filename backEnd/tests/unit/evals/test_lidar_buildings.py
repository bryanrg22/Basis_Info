"""``evals.lidar_buildings`` (EVAL_REPORT 136): buildings that are not houses under the two
areas of lidar. Synthetic clouds and scripted sources; no network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from geotest_support import Router

from basis.errors.codes import E
from basis.geo import gather, lidar, shell
from evals import lidar_buildings as lb
from evals import lidar_coverage as lc
from evals import measure_points

from ..geo.test_parcels_and_lidar import LAT, LON
from ..geo.test_shell import cloud, points, stack
from .test_lidar_coverage import footprint, structure

PIN = (LON, LAT)


def wide_cloud(walls: tuple[float, float] = (100.0, 30.0)) -> list[np.ndarray]:
    """A 100 by 30 m roof with ground 160 by 100 m round it: wider than the 80 m square."""
    roof = cloud(walls=walls, eave=6.0, ground=False, density=4.0)
    rng = np.random.default_rng(5)
    count = 160 * 100 * 2
    e, n = rng.uniform(-80, 80, count), rng.uniform(-50, 50, count)
    keep = (np.abs(e) > walls[0] / 2 + 0.5) | (np.abs(n) > walls[1] / 2 + 0.5)
    ones = np.ones(int(keep.sum()), dtype=np.int64)
    z = 100.0 + rng.normal(0, 0.02, ones.size)
    return stack(roof, [e[keep], n[keep], z, ones * lidar.GROUND, ones, ones])


def building(w: float, h: float, **more: Any) -> dict[str, Any]:
    return {
        "ring": footprint(0, 0, w, h),
        "pin": [LON, LAT],
        "area_m2": w * h,
        "class": "Commercial",
        "occupancy": "Retail",
        **more,
    }


# ------------------------------------------------------------------ collect


def test_the_building_picked_is_the_nearest_of_at_least_the_size_asked() -> None:
    shed = structure(footprint(5, 0, 6, 6), "Commercial", PRIM_OCC="Retail")
    shop = structure(footprint(60, 0, 30, 20), "Commercial", PRIM_OCC="Retail", HEIGHT=6.5)
    plant = structure(footprint(300, 0, 120, 60), "Industrial", PRIM_OCC="Light Industrial")
    got = lb.pick([plant, shed, shop], PIN, 300)
    assert got is not None and got["class"] == "Commercial" and got["height_m"] == 6.5
    assert got["area_m2"] == pytest.approx(600, rel=0.01)
    assert got["distance_m"] == pytest.approx(60, abs=0.5)
    big = lb.pick([plant, shed, shop], PIN, 5000)
    assert big is not None and big["class"] == "Industrial"
    assert lb.pick([shed], PIN, 300) is None and lb.pick([], PIN, 300) is None


def test_the_areas_are_the_gathers_own() -> None:
    fixed, wide = lb.areas(PIN, footprint(0, 0, 17, 11))
    assert wide == fixed == lidar.box_around(LON, LAT, gather.LIDAR_NO_PARCEL_HALF_M)
    ring = footprint(0, 0, 100, 30)
    fixed, wide = lb.areas(PIN, ring)
    assert wide == gather.widen_to_footprint(PIN, fixed, ring) and wide != fixed
    assert wide[0] < fixed[0] and wide[2] > fixed[2] and (wide[1], wide[3]) == (fixed[1], fixed[3])


def structures_router(features: list[dict[str, Any]]) -> Router:
    router = Router()
    router.on("USA_Structures_View", {"features": features})
    return router


async def test_a_building_is_collected_over_the_larger_area_and_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[tuple[float, ...], int]] = []

    async def read(_c: Any, lon: float, lat: float, box: Any, **kw: Any) -> shell.PointsRead:
        asked.append((tuple(box), kw["max_nodes"]))
        return shell.PointsRead(points(wide_cloud()), "XX_Test_2019", "u", 31, 4321, ())

    monkeypatch.setattr(shell, "read_points", read)
    router = structures_router(
        [structure(footprint(0, 0, 100, 30), "Commercial", PRIM_OCC="Retail")]
    )
    client = router.client(retries=0)
    index = lc.ProjectIndex([])
    res = await lb.collect_one(client, index, PIN, tmp_path, 300)
    await client.aclose()
    assert res["outcome"] == "read" and (res["nodes"], res["bytes"]) == (31, 4321)
    assert res["cls"] == "Commercial" and res["footprint_m2"] == pytest.approx(3000, rel=0.01)
    house = json.loads((tmp_path / "house.json").read_text())
    (box, limit), fixed = asked[0], tuple(house["box_fixed_lonlat"])
    assert box == tuple(house["box_lonlat"]) and box != fixed and limit == 1000  # no tile limit
    assert house["radius_m"] == lb.RADII_M[0]
    assert json.loads((tmp_path / "points.json").read_text())["box_lonlat"] == list(box)
    assert measure_points.load_points(tmp_path).x.size == res["points"]
    where = str(router.requests[0].url)
    assert "Commercial" in where and "SQMETERS" in where and "Residential" not in where


async def test_nothing_near_and_no_points_are_outcomes_not_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    router = structures_router([])
    client = router.client(retries=0)
    index = lc.ProjectIndex([])
    assert await lb.collect_one(client, index, PIN, tmp_path, 300) == {"outcome": "no_building"}
    assert len(router.requests) == len(lb.RADII_M)  # every radius was tried

    async def nothing(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(shell, "read_points", nothing)
    router = structures_router([structure(footprint(0, 0, 40, 20), "Education")])
    client = router.client(retries=0)
    res = await lb.collect_one(client, index, PIN, tmp_path, 300)
    assert res["outcome"] == "no_project" and not (tmp_path / "points.npz").exists()
    await client.aclose()


# ------------------------------------------------------------------ score


def test_the_crop_is_the_points_inside_the_area() -> None:
    pts = points(wide_cloud())
    fixed, wide = lb.areas(PIN, footprint(0, 0, 100, 30))
    inside = lb.crop(pts, fixed)
    x0, y0, x1, y1 = lc.mercator_box(fixed)
    assert 0 < inside.x.size < pts.x.size and inside.project == pts.project
    assert inside.x.min() >= x0 and inside.x.max() <= x1 and inside.y.min() >= y0
    assert lb.crop(pts, lidar.box_around(LON + 1.0, LAT, 40.0)).x.size == 0
    assert lb.crop(pts, wide).x.size > inside.x.size


def test_a_building_inside_the_square_is_scored_once_and_is_the_same_under_both() -> None:
    got = lb.score_building(points(cloud()), building(17, 11), 12, reads=3)
    assert got["widened"] is False and got["over_tile_limit"] is False
    assert got["footprint"] is got["fixed"]
    row = got["fixed"]
    assert row["labels"] == ["siding", "roof", "gutter"] and row["shell_code"] is None
    assert row["wall_height"]["reads"] == 3 and row["cpu_rereads_s"] is not None
    assert row["size_ratio"] == pytest.approx(1.0, abs=0.05) and row["overlap"] > 0.75
    assert got["span_m"] == pytest.approx([17.0, 11.0], abs=0.2)


def test_a_building_wider_than_the_square_is_cut_by_it_and_whole_in_the_larger_area() -> None:
    got = lb.score_building(points(wide_cloud()), building(100, 30), 30, reads=3)
    assert got["widened"] is True and got["over_tile_limit"] is False
    fixed, sized = got["fixed"], got["footprint"]
    assert fixed["labels"] == [] and fixed["reaches_box_edge"] is True
    assert fixed["shell_code"] == E.GEO_LIDAR_FOOTPRINT_UNCERTAIN
    assert sized["labels"] == ["siding", "roof", "gutter"] and sized["reaches_box_edge"] is False
    assert sized["roof_plan_m2"] == pytest.approx(101 * 31, rel=0.02)
    assert sized["size_ratio"] == pytest.approx(1.04, abs=0.03) and sized["overlap"] > 0.9
    assert sized["points"] > fixed["points"] and sized["eave_main_m"] == pytest.approx(6.0, abs=0.2)


def test_past_the_tile_limit_the_building_is_read_as_before() -> None:
    got = lb.score_building(points(wide_cloud()), building(100, 30), 65, reads=1)
    assert got["widened"] is True and got["over_tile_limit"] is True
    assert got["footprint"] is got["fixed"] and got["fixed"]["labels"] == []
    at = lb.score_building(points(wide_cloud()), building(100, 30), 64, reads=1)
    assert at["over_tile_limit"] is False and "roof" in at["footprint"]["labels"]
    more = lb.score_building(points(wide_cloud()), building(100, 30), 65, reads=1, max_nodes=80)
    assert more["over_tile_limit"] is False


def test_the_size_check_still_refuses_a_roof_that_is_not_the_footprints_size() -> None:
    # the footprint on record is three times the roof the lidar holds
    got = lb.score_building(points(cloud()), building(17, 11, area_m2=600.0), 12, reads=1)
    row = got["fixed"]
    assert "roof" not in row["labels"] and "times the building footprint" in row["skipped"]["roof"]


def cache(root: Path, name: str, cols: list[np.ndarray], house: dict[str, Any], nodes: int) -> None:
    sub = root / "houses" / name
    sub.mkdir(parents=True)
    read = shell.PointsRead(points(cols), "XX_Test_2019", "u", nodes, 1000 * nodes, ())
    measure_points.save_points(sub, read)
    (sub / "points.json").write_text(json.dumps({"project": "XX_Test_2019", "nodes": nodes}))
    (sub / "house.json").write_text(json.dumps(house))
    (sub / "result.json").write_text(
        json.dumps({"outcome": "read", "nodes": nodes, "bytes": 1000 * nodes, "lidar_seconds": 2.5})
    )


def test_the_score_stage_writes_the_table_the_rows_and_a_run_record(tmp_path: Path) -> None:
    cache(tmp_path, "b000", cloud(), building(17, 11), 12)
    cache(tmp_path, "b001", wide_cloud(), building(100, 30), 30)
    cache(tmp_path, "b002", wide_cloud(), building(100, 30, **{"class": "Industrial"}), 70)
    bare = tmp_path / "houses" / "b003"
    bare.mkdir()
    (bare / "result.json").write_text(json.dumps({"outcome": "no_building"}))
    assert lb.main(["score", "--out", str(tmp_path)]) == 0
    doc = json.loads((tmp_path / "buildings.json").read_text())
    summary, rows = doc["summary"], doc["buildings"]
    assert set(rows) == {"b000", "b001", "b002"}
    assert summary["collected"] == {"read": 3, "no_building": 1} and summary["buildings"] == 3
    assert summary["by_class"] == {"Commercial": 2, "Industrial": 1}
    assert summary["wider_than_80_m"] == 2 and summary["past_the_fixed_area"] == 2
    assert summary["over_tile_limit"] == ["b002"] and summary["nodes_max"] == 70
    assert (summary["fixed"]["roof"], summary["footprint"]["roof"]) == (1, 2)
    assert summary["roof_gained"] == ["b001"] and summary["roof_lost"] == []
    assert (summary["inside_unchanged"], summary["inside"]) == (1, 1)
    assert summary["fixed"]["no_roof_because"] == {E.GEO_LIDAR_FOOTPRINT_UNCERTAIN: 2}
    assert (summary["past_fixed"]["roof"], summary["past_footprint"]["roof"]) == (0, 1)
    text = (tmp_path / "buildings.md").read_text()
    assert (
        "| Buildings with a roof row | 1 | 2 |" in text and "over the tile limit: ['b002']" in text
    )
    assert "Roof row gained: 1 (b001); lost: none." in text
    assert f"| {E.GEO_LIDAR_FOOTPRINT_UNCERTAIN} | 2 | 1 |" in text
    assert json.loads((tmp_path / "run.json").read_text()) == {"buildings": 3}
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["harness"]["module"] == "evals.lidar_buildings"
    assert manifest["calls"]["count"] == 0  # nothing paid


def test_arguments() -> None:
    args = lb.parse_args(["score", "--out", "x"])
    assert args.stage == "score" and args.max_nodes == lc.MAX_NODES
    args = lb.parse_args(["collect", "--out", "x", "--block-groups", "g.txt"])
    assert (args.n, args.min_m2, args.seed) == (60, 300.0, 136)
    for bad in (["collect", "--out", "x", "--block-groups", "g", "--n", "0"], ["collect"], []):
        with pytest.raises(SystemExit):
            lb.parse_args(bad)
