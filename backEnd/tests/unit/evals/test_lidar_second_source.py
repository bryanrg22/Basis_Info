"""``evals.lidar_second_source`` (EVAL_REPORT 137): the second lidar source at addresses the
federal index has no lidar for. Synthetic clouds and stub readers; no network."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from geotest_support import Router

from basis.errors.codes import E
from basis.geo import lidar, noaa, shell
from basis.geo.http import SourceError
from evals import lidar_coverage as lc
from evals import lidar_second_source as l2
from evals import measure_points

from ..geo.test_parcels_and_lidar import LAT, LON
from ..geo.test_shell import cloud, points
from .test_lidar_coverage import footprint

PIN = (LON, LAT)
BOX = lidar.box_around(LON, LAT, 40)
NAME = "NOAA 6209: 2015 NCFMP Lidar: Statewide North Carolina (Phase 3)"


def house(w: float = 17.0, h: float = 11.0, **more: Any) -> dict[str, Any]:
    return {"ring": footprint(0, 0, w, h), "pin": [LON, LAT], "area_m2": w * h, **more}


def cache(
    root: Path, name: str, cols: list[np.ndarray] | None, result: dict[str, Any], **about: Any
) -> None:
    sub = root / "houses" / name
    sub.mkdir(parents=True)
    (sub / "result.json").write_text(json.dumps(result))
    (sub / "house.json").write_text(json.dumps({**house(**about), "box_lonlat": list(BOX)}))
    if cols is None:
        return
    measure_points.save_points(sub, shell.PointsRead(points(cols), NAME, "u", 3, 3000, ()))
    (sub / "points.json").write_text(json.dumps({"project": NAME, "box_lonlat": list(BOX)}))


# ------------------------------------------------------------------ collect


async def test_a_read_is_cached_with_its_survey_and_what_it_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[Any, int]] = []

    async def read(_c: Any, lon: float, lat: float, box: Any, *, max_nodes: int) -> Any:
        asked.append((tuple(box), max_nodes))
        return shell.PointsRead(points(cloud()), NAME, "u", 5, 4321, ("NOAA 5: thin",))

    monkeypatch.setattr(noaa, "read_points", read)
    monkeypatch.setattr(noaa, "rank", lambda *_a: [noaa.load_index()[0]])
    client = Router().client(retries=0)
    res: dict[str, Any] = {}
    await l2.read_one(client, tmp_path, house(), PIN, res)
    await client.aclose()
    assert asked == [(BOX, lc.MAX_NODES)]  # the product's 80 m area and its tile limit
    assert res["outcome"] == "read" and res["project"] == NAME and res["year"] == 2015
    assert (res["nodes"], res["bytes"], res["skipped"]) == (5, 4321, ["NOAA 5: thin"])
    assert res["surveys"] == [noaa.load_index()[0].id] and res["lidar_seconds"] >= 0
    assert measure_points.load_points(tmp_path).x.size == res["points"]
    assert json.loads((tmp_path / "points.json").read_text())["box_lonlat"] == list(BOX)
    assert json.loads((tmp_path / "house.json").read_text())["box_lonlat"] == list(BOX)


async def test_no_survey_no_points_and_a_failed_source_are_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = Router().client(retries=0)
    monkeypatch.setattr(noaa, "rank", lambda *_a: [])
    res: dict[str, Any] = {}
    await l2.read_one(client, tmp_path, house(), PIN, res)
    assert res == {"surveys": [], "survey_years": [], "outcome": "no_survey"}

    monkeypatch.setattr(noaa, "rank", lambda *_a: [noaa.load_index()[0]])

    async def nothing(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(noaa, "read_points", nothing)
    res = {}
    await l2.read_one(client, tmp_path, house(), PIN, res)
    assert res["outcome"] == "no_points" and not (tmp_path / "points.npz").exists()

    async def broken(*_a: Any, **_kw: Any) -> None:
        raise SourceError(E.GEO_SOURCE_HTTP, "503 from the bucket")

    monkeypatch.setattr(noaa, "read_points", broken)
    res = {}
    await l2.read_one(client, tmp_path, house(), PIN, res)
    assert res["outcome"] == "source_failed" and res["code"] == E.GEO_SOURCE_HTTP
    await client.aclose()


# ------------------------------------------------------------------ score


def test_a_house_is_scored_through_the_products_shell_and_drafts(tmp_path: Path) -> None:
    cache(tmp_path, "g0001", cloud(), {"outcome": "read"})
    row = l2.score_house(tmp_path / "houses" / "g0001")
    assert row["labels"] == ["siding", "roof", "gutter"] and row["shell_code"] is None
    assert row["size_ratio"] == pytest.approx(1.0, abs=0.06) and row["overlap"] > 0.75
    assert row["classes"] == [lidar.GROUND, lidar.BUILDING] and row["density_per_m2"] > 4
    # the size check against the footprint on record is on: a roof a third of it is refused
    cache(tmp_path, "g0002", cloud(), {"outcome": "read"}, w=30.0, h=20.0)
    small = l2.score_house(tmp_path / "houses" / "g0002")
    assert "roof" not in small["labels"]
    assert "times the building footprint" in small["skipped"]["roof"]


def test_the_area_of_a_box_is_its_ground_area() -> None:
    assert l2.lidar_area_m2(BOX) == pytest.approx(6400, rel=0.002)
    assert l2.lidar_area_m2(lidar.box_around(LON, LAT, 100)) == pytest.approx(40_000, rel=0.002)


def test_a_house_comes_to_one_of_five_things() -> None:
    assert l2.outcome_of({"outcome": "no_survey"}, None) == "no_survey"
    assert l2.outcome_of({"outcome": "no_points"}, None) == "no_points"
    read = {"outcome": "read"}
    assert l2.outcome_of(read, {"labels": ["roof", "gutter"], "shell_code": None}) == "drafted"
    refused = {"labels": [], "shell_code": E.GEO_SHELL_NO_BUILDING}
    assert l2.outcome_of(read, refused) == "shell refused"
    assert l2.outcome_of(read, {"labels": [], "shell_code": None}) == "draft refused"
    assert l2.outcome_of(read, {"labels": ["siding"], "shell_code": None}) == "draft refused"


def row(labels: list[str], **more: Any) -> dict[str, Any]:
    return {
        "labels": labels,
        "shell_code": None,
        "overlap": 0.8,
        "size_ratio": 1.1,
        "density_per_m2": 6.0,
        "classes": [1, 2],
        **more,
    }


def result(state: str, year: int | None = 2015, **more: Any) -> dict[str, Any]:
    return {
        "outcome": "read",
        "state": state,
        "year": year,
        "lidar_seconds": 10.0,
        "bytes": 4000,
        **more,
    }


def test_the_summary_counts_outcomes_states_years_and_one_readers_readings() -> None:
    results = {
        "a": result("OR"),
        "b": result("OR", 2009, lidar_seconds=30.0, bytes=9000),
        "c": result("NC", None),
        "d": result("NC"),
        "e": {"outcome": "no_survey", "state": "MT"},
        "f": {"outcome": "no_points", "state": "HI"},
        "g": {"outcome": "federal_at_pin", "state": "CA"},  # not a no-lidar house: left out
    }
    rows = {
        "a": row(["siding", "roof", "gutter"], classes=[1, 2, 6]),
        "b": row([], shell_code=E.GEO_SHELL_NO_GROUND, overlap=None, size_ratio=None),
        "c": row(["roof"], overlap=0.3, size_ratio=1.6),
        "d": row([], overlap=0.2, size_ratio=2.4),
    }
    doc = l2.summarize(results, rows, {"a": "fits", "c": "wrong", "d": "fits", "zz": "fits"})
    assert doc["houses"] == 6 and doc["read"] == 4
    assert doc["outcomes"] == {
        "draft refused": 1,
        "drafted": 2,
        "no_points": 1,
        "no_survey": 1,
        "shell refused": 1,
    }
    assert doc["rows"] == {"roof": 2, "siding": 1, "gutter": 1}
    assert doc["overlap_median"] == 0.55 and doc["overlap_under_half"] == 1
    assert doc["ratio_within_20_pct"] == 1 and doc["building_class"] == 1
    assert doc["by_state"]["OR"] == {"drafted": 1, "shell refused": 1}
    assert doc["by_state"]["MT"] == {"no_survey": 1} and "CA" not in doc["by_state"]
    assert doc["by_year"] == {
        "2012 on": {"draft refused": 1, "drafted": 1},
        "before 2012": {"shell refused": 1},
        "undated": {"drafted": 1},
    }
    assert (doc["seconds_median"], doc["seconds_max"], doc["bytes_max"]) == (10.0, 30.0, 9000)
    assert doc["refusals"] == {E.GEO_SHELL_NO_GROUND: 1, "the draft's own checks": 1}
    # a reading counts only for a drafted house; a drafted house nobody read is unread
    assert doc["readings"] == {"fits": ["a"], "unclear": [], "wrong": ["c"], "unread": []}
    assert l2.summarize(results, rows, {})["readings"]["unread"] == ["a", "c"]
    assert "readings" not in l2.summarize(results, rows)
    text = l2.markdown(doc)
    assert "| drafted | 2 |" in text and "| before 2012 | 0 | 0 | 1 |" in text
    assert "| wrong | 1 |" in text and "roof 2, siding 1, gutter 1" in text


def test_the_score_stage_writes_the_table_the_rows_and_a_run_record(tmp_path: Path) -> None:
    cache(tmp_path, "g0001", cloud(), result("OR"))
    cache(tmp_path, "g0002", None, {"outcome": "no_survey", "state": "MT"})
    readings = tmp_path / "readings.json"
    readings.write_text(json.dumps({"g0001": "fits"}))
    assert l2.main(["score", "--out", str(tmp_path), "--readings", str(readings)]) == 0
    doc = json.loads((tmp_path / "second_source.json").read_text())
    assert doc["summary"]["outcomes"] == {"drafted": 1, "no_survey": 1}
    assert doc["summary"]["readings"]["fits"] == ["g0001"]
    assert set(doc["houses"]) == {"g0001"}
    assert "| drafted | 1 |" in (tmp_path / "second_source.md").read_text()
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["harness"]["module"] == "evals.lidar_second_source"
    assert manifest["calls"]["count"] == 0
    assert json.loads((tmp_path / "run.json").read_text()) == {"houses": 2, "read": 1}


# ------------------------------------------------------------------ positions


def test_the_height_picture_is_the_highest_point_above_the_ground_in_each_cell() -> None:
    pts = points(cloud(eave=3.0, pitch_deg=30.0))
    picture = l2.height_picture(pts, PIN, lc.mercator_box(BOX))
    assert picture.shape == (80, 80)
    assert picture[40, 40] > 4.5  # under the ridge
    assert picture[30:34, 30:50].min() >= 0 and picture[5, 5] < 0.2  # open ground
    assert picture.max() <= 10.0
    assert picture[35:45, 32:48].min() > 2.5  # the roof: rows run north, columns east


def moved(cols: list[np.ndarray], east: float, north: float) -> list[np.ndarray]:
    return [cols[0] + east, cols[1] + north, *cols[2:]]


@pytest.mark.parametrize(
    ("east", "north"), [(0.0, 0.0), (3.0, 0.0), (0.0, -4.0), (-2.5, 1.5), (6.0, 7.0)]
)
def test_a_cloud_moved_by_a_known_amount_is_found_moved_by_it(east: float, north: float) -> None:
    box = lc.mercator_box(BOX)
    a = l2.height_picture(points(cloud(seed=1)), PIN, box)
    b = l2.height_picture(points(moved(cloud(seed=2), east, north)), PIN, box)
    got_east, got_north, at, none = l2.displacement(a, b)
    assert got_east == pytest.approx(east, abs=0.5) and got_north == pytest.approx(north, abs=0.5)
    assert at > 0.9 and at >= none
    if (east, north) == (0.0, 0.0):
        assert at == none


def test_pictures_that_do_not_match_give_a_shift_at_the_reach_and_are_counted_apart() -> None:
    rows = [
        {"house": "h1", "outcome": "read", "east_m": 0.1, "north_m": -0.2, "noaa": "A"}
        | {"horizontal": "6339"},
        {"house": "h2", "outcome": "read", "east_m": 0.7, "north_m": 0.7, "noaa": "B"}
        | {"horizontal": "6347"},
        {"house": "h3", "outcome": "read", "east_m": 12.5, "north_m": -12.5, "noaa": "C"}
        | {"horizontal": "3740"},
        {"house": "h4", "outcome": "no_points"},
    ]
    doc = l2.summarize_positions(rows)
    assert doc["houses"] == 4 and doc["read_from_both"] == 3 and doc["no_match"] == ["h3"]
    assert doc["systems"] == ["6339", "6347"] and doc["surveys"] == 2
    assert doc["within_half_m"] == 1 and doc["within_one_m"] == 2
    assert doc["displacement_max_m"] == pytest.approx(0.99, abs=0.01)
    assert doc["displacement_median_m"] == pytest.approx(0.607, abs=0.01)
    empty = l2.summarize_positions([])
    assert empty["displacement_median_m"] is None and empty["displacement_max_m"] is None


async def test_the_positions_stage_reads_the_second_source_where_the_federal_one_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    coverage, out = tmp_path / "coverage", tmp_path / "both"
    cache(coverage, "h000", cloud(seed=1), {"outcome": "drafted"})
    cache(coverage, "h001", cloud(seed=1), {"outcome": "drafted"})
    cache(coverage, "h002", None, {"outcome": "no_project"})  # no federal points: left out
    survey = noaa.load_index()[0]
    monkeypatch.setattr(noaa, "rank", lambda *_a: [survey])
    reads: list[Any] = []

    async def read(_c: Any, lon: float, lat: float, box: Any, *, max_nodes: int) -> Any:
        reads.append(tuple(box))
        if len(reads) == 2:
            return None
        return shell.PointsRead(
            points(moved(cloud(seed=2), 2.0, -1.0)), NAME, "https://n/e", 1, 1, ()
        )

    monkeypatch.setattr(noaa, "read_points", read)
    router = Router()
    router.on("n/e", {"srs": {"horizontal": "6339"}})
    monkeypatch.setattr(l2, "PoliteClient", lambda **_kw: router.client(retries=0))
    args = argparse.Namespace(
        out=out, coverage=coverage, n=5, since=2008, interval_s=0.0, stage="positions"
    )
    year = survey.year or 0
    args.since = min(2008, year)
    assert await l2.run_positions(args) == 0
    doc = json.loads((out / "positions.json").read_text())
    assert reads == [BOX, BOX]  # the area the federal read used
    first, second = doc["houses"]
    assert first["outcome"] == "read" and first["horizontal"] == "6339"
    assert first["east_m"] == pytest.approx(2.0, abs=0.5)
    assert first["north_m"] == pytest.approx(-1.0, abs=0.5)
    assert second == {"house": "h001", "federal": NAME, "outcome": "no_points"}
    assert doc["summary"]["read_from_both"] == 1


def test_the_command_line() -> None:
    args = l2.parse_args(["collect", "--out", "o", "--block-groups", "b"])
    assert (args.n, args.seed, args.draws, args.coverage) == (64, 137, 4000, None)
    assert l2.parse_args(["score", "--out", "o"]).readings is None
    args = l2.parse_args(["positions", "--out", "o", "--coverage", "c"])
    assert (args.n, args.since) == (24, 2008)
    with pytest.raises(SystemExit):
        l2.parse_args(["collect", "--out", "o", "--block-groups", "b", "--n", "0"])
