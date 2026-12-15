"""The wall-grade harness (:mod:`evals.wall_grades`, EVAL_REPORT 153): a side's wall height
under each setup against a height measured another way. Synthetic clouds only; no network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.geo import facade as fc
from basis.geo import shell
from evals import measure_points
from evals import wall_grades as wg

from ..geo.test_parcels_and_lidar import LAT, LON
from ..geo.test_shell import points
from ..geo.test_side_grades import falling_east, house_on, level
from .test_lidar_coverage import box_lonlat

NEAR, MID, FAR = (wg.strip_name(s) for s in wg.STRIPS)


def stored(root: Path, name: str, cols: list[np.ndarray]) -> Path:
    """One house as a coverage run stores it: its points, their read area and the pin."""
    sub = root / name
    sub.mkdir(parents=True)
    measure_points.save_points(sub, shell.PointsRead(points(cols), "XX_Test_2019", "u", 1, 1, ()))
    (sub / "points.json").write_text(
        json.dumps({"project": "XX_Test_2019", "box_lonlat": list(box_lonlat(40.0))})
    )
    (sub / "house.json").write_text(json.dumps({"pin": [LON, LAT]}))
    return sub


def house(grades: dict[str, float | None], eave: float = 3.0) -> dict[str, Any]:
    """A read house whose every strip found the same ground at each side."""
    side = {k: {"grade_m": v, "points": 0 if v is None else 40} for k, v in grades.items()}
    return {
        "eave_main_m": eave,
        "sides": [{"side": k, "azimuth_deg": a, "width_m": 10.0} for k, a in fc_sides(grades)],
        "grades": {NEAR: side, MID: side, FAR: side, wg.CORNERS_SKIPPED: side},
        "seconds": 0.001,
    }


def fc_sides(grades: dict[str, Any]) -> list[tuple[str, float]]:
    at = {"north": 0.0, "east": 90.0, "south": 180.0, "west": 270.0}
    return [(k, at[k]) for k in grades]


# ------------------------------------------------------------------ the setups


def test_the_products_strip_is_scored_first_and_two_wider_ones_beside_it() -> None:
    assert wg.STRIPS[0] == shell.SIDE_GRADE_STRIP_M
    assert (NEAR, MID, FAR) == ("0.5 to 2 m", "0.5 to 3 m", "0.5 to 5 m")
    assert fc.SIDE_GRADE_MIN_M in wg.THRESHOLDS_M


def test_a_sides_height_under_every_setup() -> None:
    h = house({"east": -1.2, "north": 0.3, "west": None})
    east = wg.heights(h, "east")
    assert east["building"] == 3.0
    assert east["side"] == pytest.approx(4.2) and east["rule"] == pytest.approx(4.2)
    assert east["rule at 1 m"] == pytest.approx(4.2)
    north = wg.heights(h, "north")
    assert north["side"] == pytest.approx(2.7)
    assert north["rule"] == 3.0  # under half a metre: the building's height
    assert north["rule at 0.25 m"] == pytest.approx(2.7)
    assert north["rule at 0.75 m"] == 3.0
    west = wg.heights(h, "west")
    assert west["side"] is None and west["rule"] == 3.0  # no ground read: the building's
    assert west[f"side, {FAR}"] is None and west[f"rule, {FAR}"] == 3.0
    assert set(east) == {
        "building",
        "side",
        "rule",
        "rule at 0.25 m",
        "rule at 0.75 m",
        "rule at 1 m",
        f"side, {MID}",
        f"rule, {MID}",
        f"side, {FAR}",
        f"rule, {FAR}",
        f"side, {wg.CORNERS_SKIPPED}",
        f"rule, {wg.CORNERS_SKIPPED}",
    }
    assert wg.pct(4.2, 4.0) == pytest.approx(5.0) and wg.pct(None, 4.0) is None


def test_the_side_nearest_a_bearing() -> None:
    sides = [("north", 20.0, 10.0, 1), ("east", 110.0, 8.0, 1), ("west", 290.0, 8.0, 1)]
    assert wg.nearest_side(sides, 95.0) == ("east", 110.0)
    assert wg.nearest_side(sides, 350.0) == ("north", 20.0)  # across north
    assert wg.nearest_side([], 10.0) is None


def test_a_street_wall_is_left_out_only_for_a_named_reason() -> None:
    assert wg.not_scored({"house": "h001", "lidar_m": 3.0}, 3.1) is None
    assert wg.not_scored({"house": "h001"}, 3.1) is None
    other = wg.not_scored({"house": "x", "lidar_m": 4.38}, 7.03)
    assert other is not None and "another eave" in other
    assert "145.5" in (wg.not_scored({"house": "h004", "lidar_m": 3.7}, 3.7) or "")


def test_the_table_leaves_out_the_walls_not_scored_and_the_setups_with_nothing() -> None:
    rows = [
        {"pct": {"building": -20.0, "side": 2.0, "rule": 2.0}},
        {"pct": {"building": 4.0, "side": None, "rule": 4.0}},
        {"pct": {"building": 90.0, "side": 90.0, "rule": 90.0}, "not_scored": "why"},
    ]
    got = {t["setup"]: t for t in wg.table(rows)}
    assert got["building"]["n"] == 2 and got["side"]["n"] == 1
    assert got["building"]["mean_pct"] == pytest.approx(-8.0)
    assert got["building"]["mean_abs_pct"] == pytest.approx(12.0)
    assert got["building"]["worst_pct"] == -20.0 and got["building"]["within_5"] == 1
    assert wg.table([{"pct": {"side": None}}]) == []


# ------------------------------------------------------------------ stored houses


def test_a_stored_house_is_read_under_the_products_settings_over_every_strip(
    tmp_path: Path,
) -> None:
    folder = stored(tmp_path, "h000", house_on(falling_east))
    got = wg.read_house(
        measure_points.load_points(folder), LON, LAT, wg.lc.mercator_box(box_lonlat(40.0))
    )
    assert got is not None and got["eave_main_m"] == pytest.approx(3.0, abs=0.1)
    assert [s["side"] for s in got["sides"]] == ["north", "east", "south", "west"]
    assert got["grades"][NEAR]["east"]["grade_m"] == pytest.approx(-1.95, abs=0.15)
    assert got["grades"][FAR]["east"]["grade_m"] == pytest.approx(-2.25, abs=0.15)
    assert got["grades"][NEAR]["east"]["points"] < got["grades"][FAR]["east"]["points"]
    # No roof: nothing to read.
    none = stored(tmp_path, "h001", [c[-50:] for c in house_on(level)])
    assert (
        wg.read_house(
            measure_points.load_points(none), LON, LAT, wg.lc.mercator_box(box_lonlat(40.0))
        )
        is None
    )


def test_the_population_counts_the_sides_off_the_buildings_ground(tmp_path: Path) -> None:
    stored(tmp_path, "h000", house_on(level))
    stored(tmp_path, "h001", house_on(falling_east))
    (tmp_path / "h002").mkdir()  # a house with no stored points
    pop = wg.population(tmp_path)
    assert sorted(pop["houses"]) == ["h000", "h001"]
    s = pop["summary"]
    assert (s["houses"], s["sides"], s["sides_no_ground"]) == (2, 8, 0)
    over = s["sides_over"]
    assert (over["0.25"], over["0.5"], over["1"]) == (2, 2, 2)  # the east and west sides
    assert s["houses_with_a_side_over"]["0.5"] == 1
    assert s["size_largest_m"] == pytest.approx(1.95, abs=0.15)
    down, up = sorted(s["height_change_pct_at_rule"])  # the uphill wall, the downhill wall
    assert down == pytest.approx(-65.0, abs=5.0) and up == pytest.approx(65.0, abs=5.0)
    siding = s["siding_by_side"]
    assert siding["houses_changed"] == 1  # the level house is exactly today's
    # One side taller, the opposite one shorter by the same: the siding sum hardly moves.
    assert abs(siding["largest_pct"]) < 2.0
    assert set(s["by_strip"]) == {NEAR, MID, FAR, wg.CORNERS_SKIPPED}
    assert s["by_strip"][NEAR]["sides_over_rule"] == 2
    # Leaving the corners' ground out reads fewer points and the same two sides.
    skipped = s["by_strip"][wg.CORNERS_SKIPPED]
    assert skipped["points_median"] < s["by_strip"][NEAR]["points_median"]
    assert skipped["sides_over_rule"] == 2
    assert wg.population(tmp_path, limit=1)["summary"]["houses"] == 1
    assert wg.population_summary({})["houses"] == 0


def street_run(root: Path, facing: dict[str, float], methods: dict[str, dict[str, Any]]) -> Path:
    run = root / "street"
    run.mkdir()
    scores = []
    for name, deg in facing.items():
        (run / name).mkdir()
        (run / name / "case.json").write_text(
            json.dumps({"house": name, "seen": {"facing_deg": deg}})
        )
        scores.append({"house": name, **methods[name]})
    (run / "skipped").mkdir()  # a folder that is not a case
    (run / "scores.json").write_text(json.dumps(scores))
    return run


def captures(root: Path, names: list[str]) -> Path:
    out = root / "captures"
    for name in names:
        (out / name).mkdir(parents=True)
        (out / name / "result.json").write_text(json.dumps({"lat": LAT, "lon": LON}))
    return out


def test_street_walls_are_scored_on_the_side_the_picture_faces(tmp_path: Path) -> None:
    houses = tmp_path / "houses"
    stored(houses, "h001", house_on(falling_east))
    stored(houses, "h004", house_on(level))
    stored(houses, "h007", house_on(level))
    run = street_run(
        tmp_path,
        {"h001": 85.0, "h004": 180.0, "h007": 0.0, "h009": 0.0},
        {
            # The street's own height of the downhill wall: the eave above that wall's ground.
            "h001": {"methods": {"depth / depth foot": 4.95, "roof / foot": 9.0}, "lidar_m": 3.0},
            "h004": {"methods": {"depth / foot": 3.0}, "lidar_m": 3.0},
            "h007": {"methods": {"roof / lidar": 3.0}},  # only a method that uses lidar ground
            "h009": {"methods": {"depth / foot": 3.0}},  # no stored points
        },
    )
    rows, read = wg.street_rows(
        run, captures(tmp_path, ["h001", "h004", "h007", "h009"]), houses, houses
    )
    assert [r["wall"] for r in rows] == ["h001-east", "h004-south"]
    assert sorted(read) == ["h001", "h004"]
    east = rows[0]
    assert east["truth_how"] == "street (depth / depth foot)" and east["not_scored"] is None
    assert east["pct"]["building"] == pytest.approx(-39.4, abs=2.0)  # one height: far short
    assert abs(east["pct"]["rule"]) < 4.0  # the side's own height
    assert rows[1]["not_scored"] is not None  # the home section 145.5 names
    both = {t["setup"]: t for t in wg.table(rows)}
    assert both["building"]["n"] == 1


def test_a_run_writes_its_record_and_leaves_its_sources_alone(tmp_path: Path) -> None:
    houses = tmp_path / "houses"
    stored(houses, "h001", house_on(falling_east))
    stored(houses, "h002", house_on(level))
    run = street_run(
        tmp_path,
        {"h001": 90.0},
        {"h001": {"methods": {"depth / depth foot": 4.95}, "lidar_m": 3.0}},
    )
    shots = captures(tmp_path, ["h001"])
    truth = tmp_path / "truth"
    truth.mkdir()  # no drawn wall in this run
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    out = tmp_path / "out"
    argv = ["--out", str(out), "--truth", str(truth), "--points", str(tmp_path / "none")]
    argv += ["--street", str(run), "--captures", str(shots), "--coverage", str(houses)]
    assert wg.main(argv) == 0
    assert {p: p.read_bytes() for p in before} == before
    doc = json.loads((out / "wall_grades.json").read_text())
    assert doc["min_m"] == fc.SIDE_GRADE_MIN_M and doc["strips_m"][0] == [0.5, 2.0]
    assert doc["drawn"] == [] and [r["wall"] for r in doc["street"]] == ["h001-east"]
    assert doc["population"]["summary"]["houses"] == 2
    text = (out / "wall_grades.md").read_text()
    for heading in ("## Drawn walls", "## Street-measured walls", "## The population's houses"):
        assert heading in text
    assert "| h001-east | 4.95 |" in text and "GEO_SHELL_SIDE_GRADES" in text
    assert text.isascii()
    assert json.loads((out / "run.json").read_text()) == {"drawn": 0, "street": 1}
    kept = json.loads((out / "manifest.json").read_text())
    assert kept["tree"]["component"] == wg.COMPONENT and kept["tree"]["version"] == wg.VERSION
    assert kept["status"] == "ok" and kept["harness"]["module"] == "evals.wall_grades"
    # Without a street run or a coverage run the drawn walls alone are scored.
    alone = tmp_path / "alone"
    assert wg.main(["--out", str(alone), "--truth", str(truth), "--points", str(houses)]) == 0
    plain = json.loads((alone / "wall_grades.json").read_text())
    assert plain["street"] == [] and "population" not in plain
