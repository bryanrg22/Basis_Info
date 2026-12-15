"""The setups harness (:mod:`evals.lidar_setups`, EVAL_REPORT 133): a stored coverage run's
houses scored again under named product setups. Synthetic clouds only; no network (the
second source is a routed fake)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from geotest_support import Router

from basis.domain import measure_drafts as md
from basis.geo import shell, structures
from evals import lidar_setups as ls
from evals import measure_points

from ..geo.test_parcels_and_lidar import LAT, LON
from ..geo.test_shell import cloud, points
from .test_lidar_coverage import box_lonlat, cached_house, in_pieces, roof_ring

PIN = (LON, LAT)
ALL = ["131 on", "size check", "as read"]


def on_record(area_m2: float) -> dict[str, Any]:
    return {
        "source": structures.SOURCE,
        "name": structures.NAME,
        "area_m2": area_m2,
        "outline": [list(p) for p in roof_ring()],
    }


def setups(*names: str) -> list[ls.Setup]:
    return [ls.SETUPS[n] for n in names]


def test_every_setup_is_named_in_the_products_settings_and_as_read_is_the_defaults() -> None:
    assert list(ls.SETUPS) == [
        "as read",
        "131 on",
        "size check",
        "old classes",
        "newer project",
        "wall height",
        "wall planes",
        "wall planes at 60",
        "wall planes at 80",
    ]
    assert all(
        (s.height_reads, s.wall_height) == (1, "eave")
        for name, s in ls.SETUPS.items()
        if not name.startswith("wall ")
    )
    height = ls.SETUPS["wall height"]
    walls = {n: ls.SETUPS[n] for n in ls.SETUPS if n.startswith("wall planes")}
    assert dict(walls["wall planes"].derive) == {**height.derive, "wall_planes": "drop"}
    assert walls["wall planes at 60"].derive["wall_angle_deg"] == 60.0
    assert walls["wall planes at 80"].derive["wall_angle_deg"] == 80.0
    for s in walls.values():  # everything else as the setup before it
        assert (s.cut_roof, s.size_check, s.read) == (height.cut_roof, height.size_check, "first")
        assert (s.height_reads, s.wall_height) == (height.height_reads, height.wall_height)
    old = ls.SETUPS["old classes"]
    assert dict(old.derive) == {"pieces": "one", "old_classes": "read"} and old.read == "first"
    newer = ls.SETUPS["newer project"]
    assert (dict(newer.derive), newer.read) == (dict(old.derive), "newer")
    assert (newer.cut_roof, newer.size_check) == (old.cut_roof, old.size_check)
    read = ls.SETUPS["as read"]
    assert (dict(read.derive), read.cut_roof, read.size_check) == ({}, "draft", "off")
    check = ls.SETUPS["size check"]
    assert (dict(check.derive), check.cut_roof, check.size_check) == (
        {"pieces": "one"},
        "refuse",
        "refuse",
    )
    assert all(s.what and s.name == name for name, s in ls.SETUPS.items())


def test_a_house_in_one_piece_is_the_same_under_every_setup_that_does_not_check() -> None:
    got = ls.score(points(cloud()), PIN, box_lonlat(), setups(*ALL), project="X_2019")
    assert got["131 on"] == got["as read"] == got["size check"]
    row = got["131 on"]
    assert row["outcome"] == "drafted" and row["labels"] == ["siding", "roof", "gutter"]
    assert "size_ratio" not in row and "overlap" not in row  # nothing on record given
    assert row["eave_main_m"] == pytest.approx(3.0, abs=0.3)


def test_the_size_check_is_the_products_verdict_on_the_footprint_given() -> None:
    agrees = ls.score(points(cloud()), PIN, box_lonlat(), setups(*ALL), structure=on_record(170.0))
    for name in ALL:
        assert agrees[name]["labels"] == ["siding", "roof", "gutter"]
        assert agrees[name]["size_ratio"] == pytest.approx(187 / 170, abs=0.05)
        assert agrees[name]["overlap"] > 0.95
    assert agrees["131 on"]["quantities"] == agrees["size check"]["quantities"]

    small = ls.score(points(cloud()), PIN, box_lonlat(), setups(*ALL), structure=on_record(40.0))
    assert small["131 on"]["outcome"] == "drafted" and small["size check"]["outcome"] == "refused"
    assert small["size check"]["quantities"] == {} and small["size check"]["size_ratio"] > 4
    reason = small["size check"]["skipped"]["roof"]
    assert reason.endswith("it may not be this building's roof") and "USA Structures" in reason


def test_a_roof_in_pieces_and_a_roof_at_the_edge_differ_from_as_read() -> None:
    pieces = ls.score(points(in_pieces()), PIN, box_lonlat(), setups("as read", "131 on"))
    assert pieces["as read"]["quantities"]["roof"] != pieces["131 on"]["quantities"]["roof"]
    cut = ls.score(points(cloud()), PIN, box_lonlat(8.0), setups("as read", "131 on"))
    assert cut["as read"]["labels"] == ["roof", "gutter"] and cut["131 on"]["labels"] == []
    assert cut["131 on"]["reaches_box_edge"] is True


async def test_the_second_source_is_asked_through_the_products_reader() -> None:
    ring = [[*p] for p in roof_ring()]
    router = Router()
    calls = {"n": 0}

    def answer(_request: Any) -> Any:
        import httpx

        calls["n"] += 1
        if calls["n"] == 2:
            return httpx.Response(200, json={"features": []})
        if calls["n"] == 3:
            return httpx.Response(500, content=b"down")
        feature = {
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
            "properties": {"OCC_CLS": "Residential"},
        }
        return httpx.Response(200, json={"features": [feature]})

    router.on("USA_Structures_View", answer)
    got = await ls.fetch_structures(
        router.client(retries=0), {"h000": PIN, "h001": PIN, "h002": PIN}
    )
    assert set(got) == {"h000", "h001"}  # the failed one is left out, to be asked again
    assert got["h001"] is None
    assert got["h000"] is not None and got["h000"]["area_m2"] == pytest.approx(187.0, rel=0.01)
    assert got["h000"] == structures.as_record(
        structures.pick(
            [
                {
                    "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
                    "properties": {"OCC_CLS": "Residential"},
                }
            ],
            PIN,
        )  # type: ignore[arg-type]
    )


def row(labels: list[str], roof: str = "100.00 SF", **more: Any) -> dict[str, Any]:
    quantities = {label: roof if label == "roof" else "10.00 LF" for label in labels}
    outcome = "drafted" if len(labels) == 3 else "partial" if labels else "refused"
    return {"outcome": outcome, "labels": labels, "quantities": quantities, **more}


FULL = ["siding", "roof", "gutter"]


def test_a_reading_holds_only_for_the_draft_that_was_read() -> None:
    read = row(FULL)
    readings = {"h1": "wrong"}
    assert ls.reading_of("h1", row(FULL), read, readings) == "wrong"
    assert ls.reading_of("h2", row(FULL), read, readings) == "unread"
    assert ls.reading_of("h1", row([]), read, readings) == "none"
    # A different roof is a different draft; a row dropped leaves the others as read.
    assert ls.reading_of("h1", row(FULL, roof="250.00 SF"), read, readings) == "changed"
    assert ls.reading_of("h1", row(["roof", "gutter"]), read, readings) == "wrong"
    # A row the read draft did not have was never read.
    assert ls.reading_of("h1", row(FULL), row(["roof"]), readings) == "changed"
    # No setup named as read on: the reading is taken as it is.
    assert ls.reading_of("h1", row(FULL, roof="250.00 SF"), None, readings) == "wrong"


def test_the_summary_counts_drafts_by_reading_and_what_a_setup_loses() -> None:
    houses = {
        "h1": {"a": row(FULL), "b": row(FULL)},  # read fits, kept
        "h2": {"a": row(FULL), "b": row([])},  # read wrong, refused
        "h3": {"a": row(FULL), "b": row([])},  # read fits, refused: lost
        "h4": {"a": row(FULL), "b": row(FULL, roof="9.00 SF")},  # changed, not read again
        "h5": {"a": row(FULL), "b": row(FULL)},  # never opened
        "h6": {"a": row([]), "b": row([])},
    }
    stored = {**dict.fromkeys(houses, {"outcome": "drafted"}), "h7": {"outcome": "no_project"}}
    readings = {"h1": "fits", "h2": "wrong", "h3": "fits", "h4": "unclear"}
    doc = ls.summarize(houses, stored, ["a", "b"], readings=readings, read_on="a")
    assert (doc["asked"], doc["scored"], doc["baseline"]) == (7, 6, "a")
    a, b = doc["setups"]["a"], doc["setups"]["b"]
    assert a["outcomes"] == {"drafted": 5, "no_project": 1, "refused": 1}
    assert b["outcomes"] == {"drafted": 3, "no_project": 1, "refused": 3}
    assert a["rows"] == {"siding": 5, "roof": 5, "gutter": 5} and b["houses_with_a_draft"] == 3
    assert a["changed_from_baseline"] == [] and b["changed_from_baseline"] == ["h2", "h3", "h4"]
    assert a["drafts_by_reading"] == {
        "wrong": ["h2"],
        "fits": ["h1", "h3"],
        "unclear": ["h4"],
        "unread": ["h5"],
        "changed": [],
    }
    assert b["drafts_by_reading"] == {
        "wrong": [],
        "fits": ["h1"],
        "unclear": [],
        "unread": ["h5"],
        "changed": ["h4"],
    }
    assert a["read_fits_and_lost"] == [] and b["read_fits_and_lost"] == ["h3"]
    assert ls.of_all(doc, "a") == {
        "follows": 3,
        "wrong": 1,
        "unclear": 1,
        "changed, not read": 0,
        "refused": 1,
        "no lidar": 1,
    }
    assert ls.of_all(doc, "b") == {
        "follows": 2,
        "wrong": 0,
        "unclear": 0,
        "changed, not read": 1,
        "refused": 3,
        "no lidar": 1,
    }
    text = ls.markdown(doc, {"a": "the first", "b": "the second"})
    assert (
        "| follows | 3 | 2 |" in text and "| b | h3 |" in text and "b: changed h2, h3, h4" in text
    )
    # Without readings there is no table of readings.
    plain = ls.summarize(houses, stored, ["a", "b"])
    assert "drafts_by_reading" not in plain["setups"]["a"]
    assert "Of every house" not in ls.markdown(plain, {"a": "x", "b": "y"})


def test_the_candidate_rules_refuse_by_size_and_by_overlap() -> None:
    rows = {
        "h1": row(FULL, size_ratio=1.1, overlap=0.8),
        "h2": row(FULL, size_ratio=3.0, overlap=0.3),
        "h3": row(FULL, size_ratio=0.45, overlap=0.05),
        "h4": row(FULL, size_ratio=1.6, overlap=0.15),
        "h5": row(FULL),  # nothing on record: never refused
        "h6": row([], size_ratio=9.0, overlap=0.0),  # not drafted: not counted
    }
    readings = {"h1": "fits", "h2": "wrong", "h3": "wrong", "h4": "unclear"}
    table = {r["rule"]: r for r in ls.rule_table(rows, readings)}
    first = table["roof 0.5 to 2 times the footprint"]
    assert (first["refused"], first["wrong"], first["fits"], first["unclear"]) == (2, 2, 0, 0)
    tight = table["roof 0.67 to 1.5 times the footprint"]
    assert (tight["refused"], tight["wrong"], tight["unclear"]) == (3, 2, 1)
    assert table["overlap at least 0.1"]["refused"] == 1
    assert table["overlap at least 0.5"]["refused"] == 3
    both = table["roof 0.5 to 2 times and overlap at least 0.2"]
    assert (both["refused"], both["wrong"], both["unclear"], both["unread"]) == (3, 2, 1, 0)
    assert len(table) == len(ls.RANGES) + len(ls.OVERLAPS) + 3


def test_readings_files_replace_each_other_house_by_house(tmp_path: Path) -> None:
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    first.write_text(
        json.dumps({"houses": {"h1": {"reading": "wrong"}, "h2": {"reading": "fits"}}})
    )
    second.write_text(json.dumps({"houses": {"h1": {"reading": "fits"}}}))
    assert ls.load_readings([first, second]) == {"h1": "fits", "h2": "fits"}
    assert ls.load_readings([]) is None


def test_the_arguments_refuse_an_unknown_setup_and_a_run_written_over_its_source(
    tmp_path: Path,
) -> None:
    base = ["--from", str(tmp_path / "run"), "--out", str(tmp_path / "new")]
    args = ls.parse_args([*base, "--setups", "131 on, size check", "--read-on", "131 on"])
    assert args.names == ["131 on", "size check"] and args.read_on == "131 on"
    for bad in (
        [*base, "--setups", "131 on,tomorrow"],
        [*base, "--setups", " , "],
        [*base, "--setups", "131 on", "--read-on", "size check"],
        [*base, "--setups", "131 on", "--rules-on", "nothing"],
        ["--from", str(tmp_path), "--out", str(tmp_path), "--setups", "131 on"],
    ):
        with pytest.raises(SystemExit):
            ls.parse_args(bad)


def test_a_run_scores_another_runs_houses_into_its_own_folder(tmp_path: Path) -> None:
    source, out = tmp_path / "run", tmp_path / "setups"
    cached_house(source, "h000", cloud())
    cached_house(source, "h001", cloud(), half=8.0)
    cached_house(source, "h002", cloud())
    bare = source / "houses" / "h003"
    bare.mkdir()
    (bare / "result.json").write_text(json.dumps({"draw": 3, "outcome": "no_project"}))
    kept = tmp_path / "structures.json"
    kept.write_text(json.dumps({"h000": on_record(170.0), "h001": None, "h002": on_record(40.0)}))
    readings = tmp_path / "readings.json"
    readings.write_text(
        json.dumps({"houses": {"h000": {"reading": "fits"}, "h002": {"reading": "wrong"}}})
    )
    before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    argv = [
        "--from",
        str(source),
        "--out",
        str(out),
        "--setups",
        "131 on,size check",
        "--structures",
        str(kept),
        "--readings",
        str(readings),
        "--read-on",
        "131 on",
        "--rules-on",
        "131 on",
    ]
    assert ls.main(argv) == 0
    assert {p: p.read_bytes() for p in source.rglob("*") if p.is_file()} == before  # read only
    doc = json.loads((out / "setups.json").read_text())
    summary = doc["summary"]
    assert (summary["asked"], summary["scored"], summary["baseline"]) == (4, 3, "131 on")
    assert summary["structures"] == {
        "asked": 3,
        "found": 2,
        "none_on_record": 1,
        "source_failed": 0,
    }
    on, check = summary["setups"]["131 on"], summary["setups"]["size check"]
    assert on["outcomes"] == {"drafted": 2, "no_project": 1, "refused": 1}
    assert check["outcomes"] == {"drafted": 1, "no_project": 1, "refused": 2}
    assert check["changed_from_baseline"] == ["h002"] and check["read_fits_and_lost"] == []
    assert on["drafts_by_reading"]["wrong"] == ["h002"]
    assert check["drafts_by_reading"]["wrong"] == [] and check["drafts_by_reading"]["fits"] == [
        "h000"
    ]
    assert summary["rules_on"] == "131 on" and summary["rules"][0]["wrong"] == 1
    # The rows are the product's: the same call by hand gives the same row.
    by_hand = ls.score(
        points(cloud()),
        PIN,
        box_lonlat(),
        [ls.SETUPS["size check"]],
        project="XX_Test_2019",
        structure=on_record(40.0),
    )
    assert doc["houses"]["h002"]["size check"] == by_hand["size check"]
    text = (out / "setups.md").read_text()
    assert (
        text.startswith("# Coverage houses under product setups") and "Candidate size rules" in text
    )
    assert (out / "manifest.json").is_file() and (out / "results.json").is_file()


def test_without_a_second_source_the_check_has_nothing_to_compare(tmp_path: Path) -> None:
    source, out = tmp_path / "run", tmp_path / "setups"
    cached_house(source, "h000", cloud())
    assert ls.main(["--from", str(source), "--out", str(out), "--setups", "131 on,size check"]) == 0
    doc = json.loads((out / "setups.json").read_text())
    assert doc["summary"]["structures"]["asked"] == 0
    assert doc["houses"]["h000"]["131 on"] == doc["houses"]["h000"]["size check"]
    assert "rules" not in doc["summary"]
    assert md.SIZE_UNCHECKED  # the product says so on the row; the harness keeps quantities only


def test_old_classes_reads_a_roof_the_other_setups_refuse() -> None:
    got = ls.score(
        points(cloud(roof_class=17)), PIN, box_lonlat(), setups("size check", "old classes")
    )
    assert got["size check"]["outcome"] == "refused" and got["size check"]["shell_code"]
    assert got["old classes"]["labels"] == ["siding", "roof", "gutter"]
    plain = ls.score(points(cloud(roof_class=1)), PIN, box_lonlat(), setups("old classes"))
    assert got["old classes"]["quantities"] == plain["old classes"]["quantities"]


def test_the_newer_project_setup_reads_the_houses_other_stored_read(tmp_path: Path) -> None:
    source, out = tmp_path / "run", tmp_path / "setups"
    cached_house(source, "h000", cloud())  # no other read stored: the same points either way
    cached_house(source, "h001", cloud())
    other = source / "houses" / "h001" / "newer"
    other.mkdir()
    measure_points.save_points(
        other,
        shell.PointsRead(points(cloud(walls=(22.0, 9.0))), "XX_Test_1_B22", "u", 1, 1, ()),
    )
    (other / "points.json").write_text(
        json.dumps({"project": "XX_Test_1_B22", "box_lonlat": list(box_lonlat())})
    )
    argv = ["--from", str(source), "--out", str(out), "--setups", "old classes,newer project"]
    assert ls.main(argv) == 0
    doc = json.loads((out / "setups.json").read_text())
    same, changed = doc["houses"]["h000"], doc["houses"]["h001"]
    assert same["old classes"] == same["newer project"]
    assert changed["old classes"]["project"] == "XX_Test_2019"
    assert changed["newer project"]["project"] == "XX_Test_1_B22"
    assert changed["newer project"]["roof_plan_m2"] == pytest.approx(23 * 10, rel=0.02)
    assert changed["old classes"]["roof_plan_m2"] == pytest.approx(17 * 11, rel=0.02)
    assert doc["summary"]["setups"]["newer project"]["changed_from_baseline"] == ["h001"]


# ------------------------------------------------------------------ wall planes (section 150)


def wall_sheet() -> list[Any]:
    from ..geo.test_shell import stack
    from ..geo.test_wall_planes import wall

    return stack(cloud(), wall(-5.0))


def test_a_wall_plane_inflates_the_roof_row_under_every_setup_but_wall_planes() -> None:
    names = ["wall height", "wall planes", "wall planes at 60", "wall planes at 80"]
    got = ls.score(points(wall_sheet()), PIN, box_lonlat(), setups(*names), project="X_2019")
    kept, dropped = got["wall height"], got["wall planes"]
    assert kept["steepest_plane_deg"] > 85 and kept["roof_area_m2"] > 10 * kept["roof_plan_m2"]
    assert dropped["steepest_plane_deg"] <= shell.WALL_ANGLE_DEG
    assert dropped["roof_area_m2"] == pytest.approx(187 / 0.866, rel=0.03)
    assert dropped["roof_plan_m2"] == kept["roof_plan_m2"] == 187.0
    assert dropped["labels"] == kept["labels"] == ["siding", "roof", "gutter"]
    assert dropped["quantities"]["roof"] != kept["quantities"]["roof"]
    assert dropped["quantities"]["siding"] == kept["quantities"]["siding"]
    assert got["wall planes at 80"]["roof_area_m2"] == dropped["roof_area_m2"]
    assert got["wall planes at 60"]["steepest_plane_deg"] <= 60.0
    plain = ls.score(points(cloud()), PIN, box_lonlat(), setups("wall height", "wall planes"))
    assert plain["wall planes"] == plain["wall height"]  # no wall plane: the same row


def test_the_roof_surface_summary_counts_the_roofs_no_pitch_explains() -> None:
    def row(area: float | None, plan: float, steepest: float | None, roof: bool = True) -> dict:
        labels = ["siding", "roof", "gutter"] if roof else []
        return {
            "labels": labels,
            "roof_area_m2": area,
            "roof_plan_m2": plan,
            "steepest_plane_deg": steepest,
        }

    rows = {
        "h1": row(108.0, 100.0, 22.0),
        "h2": row(150.0, 100.0, 48.0),  # steeper than 45 degrees overall
        "h3": row(2800.0, 100.0, 89.5),  # a wall plane
        "h4": row(120.0, 100.0, 64.0),  # a steep plane, a plausible roof
        "h5": row(900.0, 100.0, 89.0, roof=False),  # no roof row: not counted
        "h6": row(None, 100.0, None),  # a roof with no planes: no surface to compare
    }
    got = ls.roof_surface(rows)
    assert got["roofs"] == 4 and got["median"] == 1.35 and got["max"] == 28.0
    assert got["over_1_41"] == ["h2", "h3"] and got["over_2"] == ["h3"]
    assert got["steep"] == ["h3", "h4"]
    assert (got["area_m2"], got["plan_m2"]) == (3178.0, 400.0)
    empty = ls.roof_surface({})
    assert empty["roofs"] == 0 and empty["median"] is None and empty["over_2"] == []


def test_the_run_writes_the_roof_surface_table(tmp_path: Path) -> None:
    source = tmp_path / "run"
    cached_house(source, "h001", wall_sheet())
    out = tmp_path / "out"
    assert (
        ls.main(["--from", str(source), "--out", str(out), "--setups", "wall height,wall planes"])
        == 0
    )
    doc = json.loads((out / "setups.json").read_text())
    before = doc["summary"]["setups"]["wall height"]["roof_surface"]
    after = doc["summary"]["setups"]["wall planes"]["roof_surface"]
    assert before["over_2"] == ["h001"] and after["over_2"] == []
    assert before["steep"] == ["h001"] and after["plan_m2"] == before["plan_m2"] == 187.0
    assert doc["summary"]["setups"]["wall planes"]["changed_from_baseline"] == ["h001"]
    text = (out / "setups.md").read_text()
    assert "roof row / plan area, median" in text and "| wall planes | 1 |" in text
