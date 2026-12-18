"""evals.squared_outline_rerun (EVAL_REPORT 193): a house's points are found only for the survey
and area its gather read, the rows are the product's under today's settings with each reason
named, the two outlines are compared row by row at the 5 % line, a reading is carried only to
the roof that was read, the errors' spread is what it says, and two identical runs are the
same. Scripted inputs: the synthetic gable house of ``tests/unit/geo``, no stored points, no
network."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.geo import lidar, shell
from basis.geo.geometry import from_mercator
from evals import draft_shape_check as dsc
from evals import measure_points
from evals import squared_outline_rerun as sor

from ..geo.test_parcels_and_lidar import LAT, LON, box_m
from ..geo.test_shell import cloud, derive, points
from ..geo.test_structures_and_size_check import K_LAT

REC = shell.as_record(derive(cloud(), overhang_m=0.5))


def foot(ring: list[list[float]], scale: float = 1.0) -> dict[str, Any]:
    """A footprint on record: the ring grown (or shrunk) about its first corner."""
    x0, y0 = ring[0]
    grown = [[x0 + (p[0] - x0) * scale, y0 + (p[1] - y0) * scale] for p in ring]
    return {"name": "USA Structures", "outline": grown, "area_m2": float(md._ring_m2(grown))}


def case(structure: dict[str, Any] | None = None, **kw: Any) -> sor.Case:
    base: dict[str, Any] = {
        "name": "h1",
        "pin": (LON, LAT),
        "box_lonlat": None,
        "project": "TEST_2020",
        "year": 2020,
        "source_name": None,
        "shift": lidar.NO_SHIFT,
        "structure": structure,
        "stored": None,
        "points": None,
        "origin": "coverage run",
    }
    return sor.Case(**{**base, **kw})


def write_points(folder: Path, project: str, box: list[float]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "points.npz").write_bytes(b"")
    (folder / "points.json").write_text(json.dumps({"project": project, "box_lonlat": box}))


# ------------------------------------------------------------------ the points


def test_points_are_found_only_for_the_survey_and_area_the_gather_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dsc, "POINTS", tmp_path / "coverage")
    monkeypatch.setattr(sor, "SECOND", tmp_path / "second")
    box = [1.0, 2.0, 3.0, 4.0]
    write_points(tmp_path / "coverage" / "houses" / "h1", "A", box)
    write_points(tmp_path / "coverage" / "houses" / "h2" / "newer", "B", box)
    write_points(tmp_path / "second" / "h3", "NOAA 1", box)
    write_points(tmp_path / "coverage" / "houses" / "h4", "D", [1.0, 2.0, 3.0, 5.0])  # smaller
    write_points(tmp_path / "fetched" / "h4", "D", box)
    fetched = tmp_path / "fetched"
    assert sor.locate("h1", "A", box, fetched)[1] == "coverage run"
    # Stored points are preferred to points fetched again for the same survey and area.
    write_points(fetched / "h1", "A", box)
    assert sor.locate("h1", "A", box, fetched)[1] == "coverage run"
    assert sor.locate("h2", "B", box, fetched)[1] == "coverage run, newer survey"
    assert sor.locate("h3", "NOAA 1", box, fetched)[1] == "second source (NOAA)"
    # The coverage run read another area: the points fetched again for the gather's are used.
    assert sor.locate("h4", "D", box, fetched) == (fetched / "h4", "fetched again")
    assert sor.locate("h4", "D", box, None)[0] is None
    # Another survey over the same area is not this house's points.
    assert sor.locate("h1", "Z", box, fetched) == (
        None,
        "no stored points for this survey and area",
    )


def test_a_third_source_house_takes_the_footprint_the_gather_would_pick(tmp_path: Path) -> None:
    ring = foot(REC["roof_outline"])["outline"]
    box = [LON - 0.0005, LAT - 0.0004, LON + 0.0005, LAT + 0.0004]
    folder = tmp_path / "h9"
    folder.mkdir()
    (folder / "points.json").write_text(json.dumps({"project": "ME_TEST_B24", "box_lonlat": box}))
    (folder / "house.json").write_text(json.dumps({"ring": ring}))
    (folder / "result.json").write_text(json.dumps({"year": 2024}))
    got = sor.third_source_case("h9", (LON, LAT), folder)
    assert got.structure is not None and got.structure["outline"][0] == ring[0]
    assert got.year == 2024 and got.origin == "third source (3DEP tiles)"
    assert got.shift != lidar.NO_SHIFT  # the gather moves every source by the datum
    # A footprint more than 10 m from the pin is not the one at the pin (structures.NEAR_M).
    k = K_LAT * math.cos(math.radians(LAT))
    far = [[p[0] + 60.0 / k, p[1]] for p in ring]
    (folder / "house.json").write_text(json.dumps({"ring": far}))
    assert sor.third_source_case("h9", (LON, LAT), folder).structure is None


# ------------------------------------------------------------------ the rows


def test_a_house_is_drafted_on_the_products_rows_with_each_measure() -> None:
    row = sor.row_of(REC, case(foot(REC["roof_outline"])), Settings())
    assert row["outcome"] == "drafted" and row["labels"] == ["siding", "roof", "gutter"]
    assert row["skipped"] == {} and row["outline_method"] == "grid"
    roof = row["rows"]["roof"]
    # The roof row is the outline's plan area times the planes' slope factor.
    assert roof["quantity"] == pytest.approx(roof["measure"] * roof["factor"], rel=1e-3)
    siding = row["rows"]["siding"]
    # The siding row is the gross wall face less 15 % openings.
    assert siding["quantity"] == pytest.approx(siding["measure"] * 0.85, rel=1e-3)
    assert row["size_ratio"] == pytest.approx(1.0, abs=0.01)
    assert sor.row_of(None, case(origin="no lidar from any source"), Settings()) == {
        "outcome": "no shell",
        "labels": [],
        "why": "no lidar from any source",
    }


def test_each_refusal_is_named_with_its_code() -> None:
    small = sor.row_of(REC, case(foot(REC["roof_outline"], scale=2.0)), Settings())
    assert small["outcome"] == "refused"
    assert set(small["skipped_kind"].values()) == {"size check"}
    cut = sor.row_of(dict(REC, reaches_box_edge=True), case(), Settings())
    assert cut["skipped_kind"]["roof"].startswith("cut roof")
    assert sor.reason_kind("the shell was refused (BASIS-GEO-018)") == (
        "shell refused (BASIS-GEO-018)"
    )
    assert sor.reason_kind("the wall height did not hold when the points were read again: x") == (
        "wall height"
    )
    assert sor.reason_kind("something new") == "other"


def test_two_reads_are_apart_only_past_five_percent() -> None:
    a = {"rows": {"roof": {"quantity": 100.0}, "gutter": {"quantity": 100.0}}}
    b = {"rows": {"roof": {"quantity": 105.0}, "gutter": {"quantity": 94.9}}}
    assert sor.apart(a, b) == {"gutter": -5.1}
    assert sor.apart(a, {"rows": {}}) == {}


def test_the_squared_shell_is_drawn_squared_and_says_so() -> None:
    pts = points(cloud(density=12.0))
    box = list(box_m(40))
    lonlat = [*from_mercator(box[0], box[1]), *from_mercator(box[2], box[3])]
    recs = {
        o: dsc.derive_record(pts, (LON, LAT), lonlat, lidar.NO_SHIFT, None, o, Settings())
        for o in sor.OUTLINES
    }
    assert "outline_method" not in recs["grid"] and recs["squared"]["outline_method"] == "squared"
    assert sor.roof_iou(recs["grid"], recs["squared"]) == pytest.approx(1.0, abs=0.12)
    rows = {o: sor.row_of(r, case(), Settings()) for o, r in recs.items()}
    assert rows["grid"]["labels"] == rows["squared"]["labels"] == ["siding", "roof", "gutter"]
    assert rows["squared"]["corners"] == 4 and rows["grid"]["corners"] >= 4
    # A ring that repeats its first corner at the end counts it once.
    assert sor.corners([[0, 0], [1, 0], [1, 1], [0, 0]]) == 3
    assert sor.corners([[0, 0], [1, 0], [1, 1]]) == 3


# ------------------------------------------------------------------ comparing the two


def _rows(**by: list[str]) -> dict[str, dict[str, Any]]:
    out = {}
    for h, labels in by.items():
        out[h] = {
            "outcome": "drafted" if len(labels) == 3 else "partial" if labels else "refused",
            "labels": labels,
            "rows": {label: {"quantity": 100.0} for label in labels},
            "skipped_kind": {label: "wall height" for label in ("siding",) if label not in labels},
            "outline_method": "squared",
        }
    return out


ALL = ["siding", "roof", "gutter"]


def test_the_comparison_counts_good_and_wrong_roofs_lost() -> None:
    rows = {
        "grid": _rows(h1=ALL, h2=ALL, h3=ALL, h4=[]),
        "squared": _rows(h1=ALL, h2=["roof", "gutter"], h3=[], h4=["roof", "gutter"]),
    }
    reads = {
        "grid": {h: {"reading": r} for h, r in (("h1", "fits"), ("h2", "fits"), ("h3", "wrong"))},
        "squared": {h: {"reading": r} for h, r in (("h1", "fits"), ("h2", "fits"), ("h4", "fits"))},
    }
    got = sor.comparison(rows, reads)
    assert got["grid"]["drafted_any"] == 3 and got["squared"]["drafted_any"] == 3
    assert got["roof_lost"] == ["h3"] and got["roof_gained"] == ["h4"]
    assert got["good_lost"] == [] and got["wrong_dropped"] == ["h3"]
    assert got["row_lost"]["siding"] == ["h2", "h3"] and got["row_gained"]["siding"] == []
    assert got["grid"]["roof_readings"]["wrong"] == ["h3"]
    dis = sor.disagreements(rows, reads, {})
    assert sorted(dis) == ["h2", "h3", "h4"]
    assert dis["h2"]["squared_why"] == {"siding": "wall height"}


def _run_173(tmp_path: Path, squared_roof: dict[str, Any]) -> Path:
    run = tmp_path / "173"
    (run / "derived").mkdir(parents=True)
    readings = {"grid": {"h1": "wrong", "h2": "fits"}, "squared": {"h1": "wrong"}}
    (run / "score.json").write_text(json.dumps({"readings": readings}))
    (run / "derived" / "h1.json").write_text(json.dumps({"squared": squared_roof}))
    return run


def test_a_reading_is_carried_only_to_the_roof_that_was_read(tmp_path: Path) -> None:
    k = K_LAT * math.cos(math.radians(LAT))
    away = dict(REC, roof_outline=[[p[0] + 40.0 / k, p[1]] for p in REC["roof_outline"]])
    run = _run_173(tmp_path, REC)
    rows = {o: {"h1": {"labels": ["roof"]}, "h2": {"labels": ["roof"]}} for o in sor.OUTLINES}
    derived = {"h1": {"grid": REC, "squared": REC}, "h2": {"grid": REC, "squared": away}}
    got = sor.readings(rows, derived, {}, run)
    assert got["squared"]["h1"] == {"reading": "wrong", "from": "173 (squared)"}
    assert got["grid"]["h2"] == {"reading": "fits", "from": "173 (grid)"}
    # A squared roof that is not the grid roof read is unread until it is looked at.
    assert got["squared"]["h2"] == {"reading": "unread", "from": "none"}
    looks = {"squared": {"h2": {"reading": "fits", "why": "looked"}}}
    assert sor.readings(rows, derived, looks, run)["squared"]["h2"]["from"] == "looks 193"
    # 173's squared roof moved away: the grid reading is carried instead, and says so.
    run2 = _run_173(tmp_path / "b", away)
    again = sor.readings(rows, derived, {}, run2)["squared"]["h1"]
    assert again == {"reading": "wrong", "from": "173 (grid, carried)"}


# ------------------------------------------------------------------ truth and sameness


def test_the_spread_is_the_mean_sd_mean_abs_and_worst() -> None:
    got = sor.spread([-2.0, 4.0, 1.0])
    assert got == {"n": 3, "mean": 1.0, "sd": 3.0, "mean_abs": 2.33, "worst_abs": 4.0}
    assert sor.spread([])["n"] == 0


def test_the_truth_table_pairs_only_houses_both_draft() -> None:
    houses: dict[str, Any] = {
        "a": {"grid": {"errors_pct": {"roof": 10.0}}, "squared": {"errors_pct": {"roof": 5.0}}},
        "b": {"grid": {"errors_pct": {"roof": -4.0}}, "squared": {"errors_pct": {"roof": -2.0}}},
        "c": {"grid": {"errors_pct": {"roof": 50.0}}, "squared": {"errors_pct": {}}},
    }
    got = sor.truth_table(houses)["roof"]
    assert got["houses"] == ["a", "b"] and got["grid"]["mean_abs"] == 7.0
    assert got["abs_squared_less_grid"]["mean"] == pytest.approx(-3.5)


def test_a_surveyed_county_house_is_scored_only_where_it_corresponds() -> None:
    assert sor.corresponds({"corresponds": True}) is True
    assert sor.corresponds({"iou": 0.9}) is False  # never drafted against the county's outline


def test_two_identical_runs_are_the_same_and_one_changed_byte_is_not(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name / "derived").mkdir(parents=True)
        (tmp_path / name / "truth").mkdir()
        seconds = 1.5 if name == "a" else 2.5  # the timing differs between runs
        (tmp_path / name / "derived" / "h1.json").write_text(
            json.dumps({"grid": 1, "grid_seconds": seconds})
        )
        doc: dict[str, Any] = {"rows": {}, "readings": {}, "comparison": {}, "disagreements": {}}
        (tmp_path / name / "score.json").write_text(json.dumps(doc))
        tables: dict[str, Any] = {"fairfax": {}, "habs": {}, "tables": {}}
        (tmp_path / name / "truth" / "truth.json").write_text(json.dumps(tables))
    args = type("A", (), {"out": tmp_path / "a", "other": tmp_path / "b"})
    assert sor.same(args) == 0  # type: ignore[arg-type]
    (tmp_path / "b" / "derived" / "h1.json").write_text('{"grid": 2, "grid_seconds": 2.5}')
    assert sor.same(args) == 1  # type: ignore[arg-type]
    got = json.loads((tmp_path / "a" / "same_as_b.json").read_text())
    assert got["derived_differ"] == ["h1.json"]


def test_fetched_points_round_trip_through_the_stored_format(tmp_path: Path) -> None:
    cols = cloud()
    pts = points(cols)
    read = shell.PointsRead(pts, "TEST_2020", "https://example.invalid/ept.json", 1, 10, ())
    measure_points.save_points(tmp_path, read)
    (tmp_path / "points.json").write_text(json.dumps({"project": "TEST_2020"}))
    back = measure_points.load_points(tmp_path)
    assert np.array_equal(back.x, pts.x) and np.array_equal(back.cls, pts.cls)


def test_every_house_is_one_line_with_its_reason_and_rows() -> None:
    drafted = sor.row_of(REC, case(foot(REC["roof_outline"])), Settings())
    refused = sor.row_of(REC, case(foot(REC["roof_outline"], scale=2.0)), Settings())
    doc = {
        "origins": {"h1": "coverage run", "h2": "second source (NOAA)", "h3": "none"},
        "rows": {
            "grid": {"h1": drafted, "h2": refused, "h3": {"outcome": "no shell", "why": "x"}},
            "squared": {"h1": drafted, "h2": drafted, "h3": {"outcome": "no shell", "why": "x"}},
        },
        "readings": {"grid": {"h1": {"reading": "fits"}}, "squared": {"h1": {"reading": "fits"}}},
    }
    text = sor.per_house(doc)
    lines = [line for line in text.splitlines() if line.startswith("| h")]
    assert len(lines) == 3 and "fits / fits" in lines[0]
    assert "refused: siding,roof,gutter wait (size check)" in lines[1]
    assert "no shell (x)" in lines[2]
    roof = f"{drafted['rows']['roof']['quantity']:,.0f}"
    assert lines[0].count(roof) == 2
