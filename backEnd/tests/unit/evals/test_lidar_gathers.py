"""``evals.lidar_gathers`` (EVAL_REPORT 138): the product's own gather at a coverage run's
pins, scored beside an earlier run. Scripted sources and stub readers; no network."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from geotest_support import Router

from basis.activities.draft_inputs import shell_source
from basis.config import Settings
from basis.errors.codes import E
from basis.geo import lidar, noaa, shell, usgs_tiles
from basis.geo.gather import GatherConfig
from basis.geo.http import SourceError
from evals import lidar_coverage as lc
from evals import lidar_gathers as lg

from ..geo.test_gather import LAT, LON, shell_points
from ..geo.test_lidar_read_area import HOUSE
from ..geo.test_structures_and_size_check import feature

PIN = (LON, LAT)
NAME = "NOAA 6209: 2015 NCFMP Lidar: Statewide North Carolina (Phase 3)"
SETTINGS = Settings(_env_file=None)
DRAFTING = lg.draft_settings(SETTINGS)
CONFIG = replace(lg.product_config(SETTINGS), shell_height_reads=3)


def stub(monkeypatch: pytest.MonkeyPatch, federal: str = "points", second: str = "points") -> None:
    async def summary(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> Any:
        if federal == "fails":
            raise SourceError(E.GEO_LIDAR_UNREADABLE, "the tiles could not be read")
        if federal == "none":
            return None
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> shell.PointsRead:
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    async def other(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> Any:
        return (
            None
            if second == "none"
            else shell.PointsRead(shell_points(lon, lat), NAME, "u", 3, 1234, ())
        )

    async def third(*_a: Any, **_kw: Any) -> None:
        # the USGS tiles (GEO_LIDAR_FALLBACK=noaa+usgs, the default since EVAL_REPORT 165): none
        # here, so a house NOAA has no survey for stays a house with no lidar
        return None

    monkeypatch.setattr(lidar, "summarize", summary)
    monkeypatch.setattr(shell, "read_points", read)
    monkeypatch.setattr(noaa, "read_points", other)
    monkeypatch.setattr(usgs_tiles, "read_points_within", third)


async def gathered(ring: Any = HOUSE, config: GatherConfig = CONFIG) -> dict[str, Any]:
    router = Router()
    router.on("USA_Structures_View", {"features": [feature(ring)] if ring else []})
    client = router.client(retries=0)
    try:
        return await lg.gather_one(client, PIN, config)
    finally:
        await client.aclose()


# ------------------------------------------------------------------ the settings


def test_the_gather_is_the_products_settings_with_the_shell_and_footprint_on() -> None:
    config = lg.product_config(SETTINGS)
    assert config.shell and config.structure and config.lidar and not config.history
    assert SETTINGS.geo_shell  # on by default since EVAL_REPORT 162
    # every other value is the setting's, so a default that changes is measured as changed
    assert config == replace(
        GatherConfig.of(SETTINGS), history=False, lidar=True, shell=True, structure=True
    )
    assert (config.lidar_area, config.lidar_fallback) == ("footprint", "noaa+usgs")  # 165
    assert (config.shell_pieces, config.shell_old_classes) == ("one", "read")
    assert (config.shell_height_reads, config.lidar_datum) == (9, "nad83")
    assert DRAFTING == {"cut_roof": "refuse", "size_check": "refuse", "wall_height": "reread"}


# ------------------------------------------------------------------ one house


async def test_one_gather_is_the_products_own_with_no_parcel_and_no_photograph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub(monkeypatch)
    kept = await gathered()
    assert kept["status"] == "succeeded" and kept["incidents"] == []
    # the footprint on record and the 3DEP index for the survey's dates (GEO_SOURCE_DATES,
    # EVAL_REPORT 178); the stub readers ask nothing
    assert kept["requests"] == 2
    # the index has no answer here: the date is unknown with the reason, never a failure
    assert kept["lidar"]["dates"]["published"]["precision"] == "unknown"
    assert kept["lidar"]["captured"]["how"] == "name"  # the stub's points carry no GPS time
    assert [(o["kind"], o["status"]) for o in kept["sources"]] == [
        ("structure", "ok"),
        ("lidar", "ok"),
    ]
    steps = [step for _, step in kept["beats"]]
    assert steps[0] == "lidar" and "lidar shell wall height 3" in steps
    assert not any(step.startswith("parcels") for step in steps)
    assert kept["lidar"]["project"] == "P_2018" and "source" not in kept["lidar"]
    assert json.loads(json.dumps(kept)) == json.loads(json.dumps(kept))  # it can be kept

    row = lg.score_house(kept, PIN, DRAFTING)
    assert row["outcome"] == "drafted" and row["labels"] == ["siding", "roof", "gutter"]
    assert row["source"] == "us-3dep-lidar" and row["area"] == "fixed"
    assert row["wall_height_steady"] is True and row["summary_building"] is True
    assert row["source_text"].startswith("USGS 3DEP lidar P_2018 (2018)")
    # a 17 x 11 m roof on a 16 x 16 m footprint on record
    assert 0.55 < row["overlap"] < 0.7 and 0.65 < row["size_ratio"] < 0.8
    assert set(row["quantities"]) == {"siding", "roof", "gutter"}
    assert row["quantities"]["roof"].endswith(" SF") and row["requests"] == 2


async def test_a_house_with_no_federal_lidar_is_drafted_from_the_second_source_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub(monkeypatch, federal="none")
    kept = await gathered()
    assert [(o["source"], o["status"]) for o in kept["sources"] if o["kind"] == "lidar"] == [
        ("us-3dep-lidar", "none"),
        (noaa.SOURCE, "ok"),
    ]
    row = lg.score_house(kept, PIN, DRAFTING)
    assert row["outcome"] == "drafted" and row["source"] == noaa.SOURCE
    assert row["source_text"].startswith("NOAA Digital Coast lidar, NOAA 6209")
    assert row["year"] == 2015


async def test_no_lidar_a_failed_source_and_a_refused_shell_are_three_outcomes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub(monkeypatch, federal="none", second="none")
    nothing = lg.score_house(await gathered(), PIN, DRAFTING)
    assert nothing["outcome"] == "no_lidar" and nothing["labels"] == []
    assert "source" not in nothing and nothing["incidents"] == []

    stub(monkeypatch, federal="fails")
    failed = lg.score_house(await gathered(), PIN, DRAFTING)
    assert failed["outcome"] == "failed" and failed["incidents"] == [E.GEO_LIDAR_UNREADABLE]

    stub(monkeypatch)
    kept = await gathered()
    kept["lidar"]["shell"] = {"method": None, "code": E.GEO_SHELL_NO_BUILDING}
    refused = lg.score_house(kept, PIN, DRAFTING)
    assert refused["outcome"] == "refused" and refused["shell_code"] == E.GEO_SHELL_NO_BUILDING
    assert refused["labels"] == [] and refused["source"] == "us-3dep-lidar"

    assert lg.score_house({"status": "failed", "seconds": 1.0}, PIN, DRAFTING)["outcome"] == (
        "failed"
    )


async def test_a_roof_far_from_the_footprint_on_record_is_refused_by_the_size_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub(monkeypatch)
    kept = await gathered()
    kept["lidar"]["structure"]["area_m2"] = 2000.0  # the footprint on record is ten times it
    row = lg.score_house(kept, PIN, DRAFTING)
    assert row["outcome"] == "refused" and row["size_ratio"] < 0.2
    assert set(row["skipped"]) == {"siding", "roof", "gutter"}
    off = lg.score_house(kept, PIN, {**DRAFTING, "size_check": "off"})
    assert off["outcome"] == "drafted"  # the setting is what refuses it


def test_a_draft_source_is_built_from_a_stored_record_and_bad_values_are_left_out() -> None:
    made = shell_source("g", {"project": "P", "year": 2018, "structure": {"area_m2": 1.0}}, {})
    assert (made.gather_id, made.project, made.year, made.source_name) == ("g", "P", 2018, None)
    assert made.structure == {"area_m2": 1.0}
    odd = shell_source("g", {"project": 7, "year": True, "structure": [], "source_name": ""}, {})
    assert (odd.project, odd.year, odd.structure, odd.source_name) == (None, None, None, None)
    named = shell_source("g", {"source_name": "NOAA Digital Coast lidar"}, {})
    assert named.source_name == "NOAA Digital Coast lidar"


# ------------------------------------------------------------------ the summary


def row(labels: list[str], roof: float = 2000.0, **more: Any) -> dict[str, Any]:
    units = {"siding": "1500.0 SF", "roof": f"{roof} SF", "gutter": "120.0 LF"}
    outcome = "drafted" if len(labels) == 3 else "partial" if labels else "refused"
    return {
        "outcome": outcome,
        "labels": labels,
        "quantities": {k: units[k] for k in labels},
        "skipped": {},
        "incidents": [],
        "seconds": 40.0,
        "requests": 20,
        "source": "us-3dep-lidar",
        "area": "fixed",
        **more,
    }


ALL = ["siding", "roof", "gutter"]


def test_a_roof_is_the_one_read_while_its_roof_and_gutter_are_the_quantities_read() -> None:
    read = {"siding": "900.0 SF", "roof": "2000.0 SF", "gutter": "120.0 LF"}
    assert lg.same_roof({"roof": "2000.0 SF", "gutter": "120.0 LF"}, read)  # siding refused
    assert lg.same_roof({"roof": "2009.9 SF", "gutter": "120.5 LF", "siding": "1 SF"}, read)
    assert not lg.same_roof({"roof": "2011.0 SF", "gutter": "120.0 LF"}, read)
    assert not lg.same_roof({"roof": "2000.0 SF", "gutter": "121.0 LF"}, read)
    assert not lg.same_roof({"roof": "2000.0 SF"}, read)  # the gutter was read and is gone
    assert lg.same_roof({"roof": "2000.0 SF"}, {"roof": "2000.0 SF"})  # no gutter in either
    assert not lg.same_roof({"gutter": "120.0 LF"}, {"gutter": "120.0 LF"})  # no roof row
    assert not lg.same_roof({"roof": "2000.0 SF", "gutter": "120.0 LF"}, {"roof": "2000.0 SF"})


def test_the_summary_counts_what_moved_and_carries_a_reading_only_to_the_roof_read() -> None:
    rows = {
        "h1": row(ALL, overlap=0.8, wall_height_steady=True),
        "h2": row(["roof", "gutter"], overlap=0.4, wall_height_steady=False),
        "h3": row(ALL, roof=2500.0, area="footprint"),  # a different roof from the one read
        "h4": row([], shell_code="BASIS-GEO-018"),
        "h5": row(ALL, source=noaa.SOURCE, seconds=20.0),
        "h6": {"outcome": "no_lidar", "labels": [], "quantities": {}, "incidents": []},
        "h7": row([], skipped={"roof": "the roof is 3.1 times the footprint on record"}),
    }
    stored = {h: {"outcome": "drafted"} for h in rows} | {
        "h5": {"outcome": "no_project"},
        "h6": {"outcome": "no_points"},
        "h8": {"outcome": "drafted"},  # asked, not gathered yet
    }
    before = {h: row(ALL) for h in ("h1", "h2", "h3", "h7")} | {"h4": row(["roof", "gutter"])}
    readings = {"h1": "fits", "h2": "unclear", "h3": "fits", "h4": "fits", "h7": "wrong"}
    doc = lg.summarize(rows, stored, before, readings=readings, read=before)
    assert (doc["asked"], doc["gathered"]) == (8, 7)
    assert doc["outcomes"] == {"drafted": 3, "partial": 1, "refused": 2, "no_lidar": 1, "failed": 0}
    assert doc["outcomes_before"] == {
        "drafted": 4,
        "partial": 1,
        "refused": 0,
        "no_lidar": 2,
        "failed": 0,
    }
    assert doc["moved_houses"] == {
        "drafted -> partial": ["h2"],
        "drafted -> refused": ["h7"],
        "no_lidar -> drafted": ["h5"],
        "partial -> refused": ["h4"],
    }
    assert {"before": "drafted", "now": "drafted", "houses": 2} in doc["moved"]
    assert doc["rows"] == {"siding": 3, "roof": 4, "gutter": 4}
    assert doc["rows_before"] == {"siding": 4, "roof": 5, "gutter": 5}
    assert doc["sources"] == {"us-3dep-lidar": 5, noaa.SOURCE: 1}
    assert doc["areas"] == {"fixed": 5, "footprint": 1}
    assert doc["refusals"] == {"BASIS-GEO-018": 1, "None": 1}
    assert doc["rows_not_drafted"] == {"roof: the roof is times the footprint on record": 1}
    assert lg.why_short("the shell was refused (BASIS-GEO-018)") == "the shell was refused"
    assert lg.why_short("read 9 times: 6 within 10 %") == "read times"
    assert doc["wall_height_not_steady"] == ["h2"]
    assert doc["seconds"]["n"] == 6 and doc["seconds"]["median"] == 40.0
    assert doc["overlap"] == {"houses": 2, "median": 0.6, "under_half": 1}
    # readings: h3's roof is not the one read and h5 has no earlier roof: both are new
    assert doc["roofs"] == 4
    assert doc["roofs_by_reading"] == {
        "fits": ["h1"],
        "unclear": ["h2"],
        "wrong": [],
        "not opened": [],
        "new": ["h3", "h5"],
    }
    # the same roof as before and nobody opened it: counted apart from a new one
    quiet = lg.summarize(rows, stored, before, readings={"h2": "wrong"}, read=before)
    assert quiet["roofs_by_reading"]["not opened"] == ["h1"]
    assert quiet["roofs_by_reading"]["wrong"] == ["h2"]
    assert doc["read_wrong_and_gone"] == ["h7"] and doc["read_fits_and_gone"] == ["h4"]
    text = lg.markdown(doc, "as read")
    assert "| Siding, roof and gutter drafted | 4 | 3 |" in text
    assert "| no_lidar | drafted | 1 |" in text and "| fits | 1 |" in text
    assert "roofs" not in lg.summarize(rows, stored, before)


# ------------------------------------------------------------------ the stages


def coverage(root: Path, names: list[str]) -> Path:
    for name in names:
        sub = root / "houses" / name
        sub.mkdir(parents=True)
        (sub / "house.json").write_text(json.dumps({"pin": [LON, LAT]}))
        (sub / "result.json").write_text(json.dumps({"outcome": "drafted"}))
    return root


def test_houses_are_taken_in_order_by_name_part_or_list(tmp_path: Path) -> None:
    source = coverage(tmp_path / "cov", ["h003", "h001", "h002", "h004", "h005"])
    assert lg.houses_of(source, None, (1, 1)) == ["h001", "h002", "h003", "h004", "h005"]
    assert lg.houses_of(source, None, (1, 2)) == ["h001", "h003", "h005"]
    assert lg.houses_of(source, None, (2, 2)) == ["h002", "h004"]
    assert lg.houses_of(source, ["h004", "h001", "h999"], (1, 1)) == ["h001", "h004"]


async def test_the_run_stage_keeps_each_gather_and_does_not_ask_a_kept_house_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = coverage(tmp_path / "cov", ["h001", "h002"])
    out = tmp_path / "out"
    asked: list[lc.LonLat] = []

    async def one(_client: Any, pin: lc.LonLat, config: GatherConfig) -> dict[str, Any]:
        asked.append(pin)
        assert config == lg.product_config(SETTINGS)
        return {"status": "succeeded", "seconds": 1.0, "requests": 2, "lidar": None}

    monkeypatch.setattr(lg, "gather_one", one)
    monkeypatch.setattr(lg, "Settings", lambda **_kw: SETTINGS)
    args = lg.parse_args(["run", "--from", str(source), "--out", str(out), "--interval-s", "0"])
    assert await lg.run_run(args) == 0 and asked == [PIN, PIN]
    kept = json.loads((out / "houses/h001/gather.json").read_text())
    assert kept["pin"] == [LON, LAT] and kept["status"] == "succeeded"
    assert await lg.run_run(args) == 0 and len(asked) == 2  # both kept: nothing asked


async def test_the_score_stage_writes_the_table_the_rows_and_a_run_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub(monkeypatch)
    source = coverage(tmp_path / "cov", ["h001", "h002"])
    out = tmp_path / "out"
    kept = await gathered()
    for name, lidar_record in (("h001", kept["lidar"]), ("h002", None)):
        (out / "houses" / name).mkdir(parents=True)
        (out / "houses" / name / "gather.json").write_text(
            json.dumps({**kept, "pin": [LON, LAT], "lidar": lidar_record})
        )
    now = lg.score_house(kept, PIN, DRAFTING)
    earlier = tmp_path / "before" / "setups.json"
    earlier.parent.mkdir()
    earlier.write_text(
        json.dumps({"houses": {"h001": {"as read": now, "read": now}, "h002": {"as read": now}}})
    )
    readings = tmp_path / "readings.json"
    readings.write_text(json.dumps({"houses": {"h001": {"reading": "fits"}}}))
    argv = ["score", "--from", str(source), "--out", str(out), "--before", str(earlier)]
    argv += ["--before-setup", "as read", "--readings", str(readings)]
    argv += ["--read", f"{earlier}::read"]
    monkeypatch.setattr(lg, "Settings", lambda **_kw: SETTINGS)
    assert lg.main(argv) == 0
    doc = json.loads((out / "gathers.json").read_text())
    assert (
        doc["summary"]["outcomes"]["drafted"] == 1 and doc["summary"]["outcomes"]["no_lidar"] == 1
    )
    assert doc["summary"]["moved_houses"] == {"drafted -> no_lidar": ["h002"]}
    assert doc["summary"]["roofs_by_reading"]["fits"] == ["h001"]
    assert doc["summary"]["settings"]["lidar_fallback"] == "noaa+usgs"
    assert doc["summary"]["settings"]["size_check"] == "refuse"
    assert "| Siding, roof and gutter drafted | 2 | 1 |" in (out / "gathers.md").read_text()
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["harness"]["module"] == "evals.lidar_gathers"
    assert manifest["calls"]["count"] == 0
    assert json.loads((out / "run.json").read_text())["gathered"] == 2


def test_the_command_line(tmp_path: Path) -> None:
    base = ["--from", str(tmp_path / "a"), "--out", str(tmp_path / "b")]
    args = lg.parse_args(["run", *base, "--part", "2/4", "--houses", "h001, h002"])
    assert args.part == (2, 4) and args.houses == ["h001", "h002"] and args.interval_s == 1.0
    assert lg.parse_args(["run", *base]).part == (1, 1)
    for bad in (["--part", "5/4"], ["--part", "0/4"], ["--part", "x"]):
        with pytest.raises(SystemExit):
            lg.parse_args(["run", *base, *bad])
    with pytest.raises(SystemExit):  # a run's record would replace the coverage run's
        lg.parse_args(["run", "--from", str(tmp_path), "--out", str(tmp_path)])
    score = ["score", *base, "--before", "x.json", "--before-setup", "as read"]
    assert lg.parse_args(score).readings == []
    with pytest.raises(SystemExit):  # readings without the rows they were made on
        lg.parse_args([*score, "--readings", "r.json"])


def test_readings_and_the_rows_they_were_made_on_are_read_from_either_kind_of_file(
    tmp_path: Path,
) -> None:
    setups = tmp_path / "setups.json"
    setups.write_text(
        json.dumps(
            {"houses": {"h1": {"a": row(ALL), "b": row(ALL, roof=9.0)}, "h2": {"a": row([])}}}
        )
    )
    flat = tmp_path / "second.json"
    flat.write_text(json.dumps({"houses": {"h3": row(ALL, roof=7.0), "h4": {"outcome": "none"}}}))
    rows = lg.load_rows([f"{setups}::b", str(flat)])
    assert rows is not None and set(rows) == {"h1", "h3"}  # h2 has no setup b, h4 no rows
    assert rows["h1"]["quantities"]["roof"] == "9.0 SF"
    assert lg.load_rows([]) is None and lg.load_readings([]) is None
    first, second = tmp_path / "r1.json", tmp_path / "r2.json"
    first.write_text(
        json.dumps({"houses": {"h1": {"reading": "fits"}, "h2": {"reading": "wrong"}}})
    )
    second.write_text(json.dumps({"h2": "unclear", "h3": "fits"}))
    assert lg.load_readings([first, second]) == {"h1": "fits", "h2": "unclear", "h3": "fits"}
