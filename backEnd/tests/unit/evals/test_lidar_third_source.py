"""``evals.lidar_third_source`` (EVAL_REPORT 155): the USGS work-unit tiles at houses neither
the federal index nor NOAA has lidar for. The tile cache in front of the client, the download
log, the collect stage on stub readers and the summary. No network."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from geotest_support import Router

from basis.errors.codes import E
from basis.geo import lidar, shell, usgs_tiles
from basis.geo.http import PoliteClient, SourceError
from evals import lidar_third_source as l3

from ..geo.test_parcels_and_lidar import LAT, LON
from ..geo.test_shell import cloud, points
from .test_lidar_second_source import cache

BOX = lidar.box_around(LON, LAT, 40)
UNIT = usgs_tiles.WorkUnit(
    "MT_Statewide_P5_5_D23",
    "MT_Statewide_Phase5_D23",
    "https://rocky.test/P/MT_Statewide_Phase5_D23/MT_Statewide_P5_5_D23",
    1_691_452_800_000,
    "QL 2",
    "Meets",
    "5703",
)
TILE = UNIT.link + "/LAZ/USGS_LPC_MT_1.laz"


def caching(tmp_path: Path, router: Router, budget: int = 10**6) -> l3.CachingTransport:
    return l3.CachingTransport(
        tmp_path / "tiles", tmp_path / "log.jsonl", budget, inner=httpx.MockTransport(router)
    )


async def test_a_tile_is_downloaded_once_kept_and_logged(tmp_path: Path) -> None:
    router = Router()
    router.on("/LAZ/", httpx.Response(200, content=b"tile-bytes"))
    router.on("tnmaccess", {"items": []})
    transport = caching(tmp_path, router)
    client = PoliteClient(transport=transport, host_interval_s=0)
    for _ in range(2):
        got = await client.get(TILE)
        assert got.content == b"tile-bytes"
    await client.get("https://tnmaccess.nationalmap.gov/api/v1/products")
    await client.get("https://tnmaccess.nationalmap.gov/api/v1/products")
    # the tile went to the network once; the tile list both times
    assert [str(r.url) for r in router.requests].count(TILE) == 1
    assert len(router.requests) == 3
    kept = tmp_path / "tiles" / "MT_Statewide_P5_5_D23" / "USGS_LPC_MT_1.laz"
    assert kept.read_bytes() == b"tile-bytes" and transport.fetched == 10
    (row,) = [json.loads(x) for x in (tmp_path / "log.jsonl").read_text().splitlines()]
    assert row["url"] == TILE and row["bytes"] == 10 and row["seconds"] >= 0
    # a tile the prefetch kept under another folder name is found by its file name
    other = tmp_path / "tiles" / "elsewhere" / "USGS_LPC_MT_2.laz"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"old")
    assert (await client.get(UNIT.link + "/LAZ/USGS_LPC_MT_2.laz")).content == b"old"
    assert len(router.requests) == 3


async def test_no_new_download_starts_past_the_budget_and_failures_are_not_kept(
    tmp_path: Path,
) -> None:
    router = Router()
    router.on("/LAZ/a.laz", httpx.Response(200, content=b"x" * 20))
    router.on("/LAZ/gone.laz", httpx.Response(404))
    transport = caching(tmp_path, router, budget=10)
    client = PoliteClient(transport=transport, host_interval_s=0, retries=0)
    with pytest.raises(SourceError) as missing:
        await client.get(UNIT.link + "/LAZ/gone.laz")
    assert missing.value.status == 404 and not list((tmp_path / "tiles").rglob("gone.laz"))
    await client.get(UNIT.link + "/LAZ/a.laz")
    with pytest.raises(SourceError) as spent:
        await client.get(UNIT.link + "/LAZ/b.laz")
    assert spent.value.code == E.GEO_SOURCE_HTTP and transport.budget_hit


def test_download_seconds_come_from_either_log(tmp_path: Path) -> None:
    ours, prefetch = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    ours.write_text(json.dumps({"url": "u1", "bytes": 5, "seconds": 12.5}) + "\n")
    prefetch.write_text(
        json.dumps({"url": "u2", "ok": True, "curl": "75992022 610.4 124495", "seconds": 611})
        + "\n"
        + json.dumps({"url": "u3", "ok": False, "curl": "", "seconds": 3})
        + "\n"
    )
    logs = [ours, prefetch, tmp_path / "missing.jsonl"]
    assert l3.download_seconds(logs, ["u1", "u2"]) == 622.9
    assert l3.download_seconds(logs, ["u1", "u3"]) is None  # a failed download is no timing
    assert l3.download_seconds(logs, []) is None


async def test_collect_reads_only_the_houses_noaa_had_nothing_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = tmp_path / "second"
    cache(second, "g1", None, {"outcome": "no_survey", "state": "MT", "from": "gap draw"})
    cache(second, "g2", None, {"outcome": "read", "state": "OR"})
    cache(second, "g3", None, {"outcome": "no_points", "state": "HI"})
    cache(second, "g4", None, {"outcome": "no_survey", "state": "TX"})
    cache(second, "g5", None, {"outcome": "no_survey", "state": "ID"})
    asked: list[str] = []

    async def units(_c: Any, lon: float, lat: float) -> list[usgs_tiles.WorkUnit]:
        return [] if len(asked) == 2 else [UNIT]

    async def read(
        _c: Any, lon: float, lat: float, box: Any, *, max_bytes: int, units: Any
    ) -> usgs_tiles.TilesRead | None:
        asked.append("read")
        assert max_bytes == l3.READ_CAP_BYTES and list(units) == [UNIT]
        if len(asked) == 2:
            raise SourceError(E.GEO_SOURCE_TOO_LARGE, "over")
        p = points(cloud())
        got = shell.PointsRead(p, UNIT.label, UNIT.link, 1, 70_000_000, ())
        return usgs_tiles.TilesRead(got, UNIT, "tnm", (TILE,), 600.0, 8.0, "NAD83(2011) / Montana")

    monkeypatch.setattr(usgs_tiles, "work_units", units)
    monkeypatch.setattr(usgs_tiles, "read_points", read)
    out = tmp_path / "run"
    log = tmp_path / "prefetch.jsonl"
    log.write_text(json.dumps({"url": TILE, "ok": True, "curl": "70000000 575.0 121000"}) + "\n")
    args = l3.parse_args(
        [
            "collect",
            "--out",
            str(out),
            "--second",
            str(second),
            "--tiles",
            str(tmp_path / "tiles"),
            "--prefetch-log",
            str(log),
        ]
    )
    assert await l3.run_collect(args) == 0
    got = {p.parent.name: json.loads(p.read_text()) for p in (out / "houses").glob("*/result.json")}
    assert sorted(got) == ["g1", "g3", "g4", "g5"]  # g2 NOAA read
    assert got["g1"]["outcome"] == "read" and got["g1"]["download_seconds"] == 575.0
    assert got["g1"]["year"] == 2023 and got["g1"]["bytes"] == 70_000_000
    assert got["g1"]["crs"] == "NAD83(2011) / Montana" and got["g1"]["noaa"] == "no_survey"
    assert got["g3"]["outcome"] == "source_failed" and got["g3"]["code"] == E.GEO_SOURCE_TOO_LARGE
    assert got["g4"]["outcome"] == "no_work_unit"
    assert (out / "houses" / "g1" / "points.npz").is_file()
    meta = json.loads((out / "houses" / "g1" / "points.json").read_text())
    assert meta["tiles"] == [TILE] and meta["lookup"] == "tnm"
    # a second run reads nothing again
    asked.clear()
    assert await l3.run_collect(args) == 0 and asked == []


def test_the_summary_adds_what_the_tiles_cost() -> None:
    results = {
        "a": {
            "outcome": "read",
            "state": "MT",
            "year": 2023,
            "lidar_seconds": 9.0,
            "bytes": 70,
            "tiles": 1,
            "download_seconds": 600.0,
            "decode_seconds": 8.0,
            "lookup": "tnm",
        },
        "b": {
            "outcome": "read",
            "state": "ID",
            "year": 2023,
            "lidar_seconds": 20.0,
            "bytes": 300,
            "tiles": 4,
            "download_seconds": None,
            "decode_seconds": 30.0,
            "lookup": "vpc",
        },
        "c": {"outcome": "no_work_unit", "state": "TX"},
    }
    rows = {
        "a": {
            "labels": ["siding", "roof", "gutter"],
            "overlap": 0.9,
            "size_ratio": 1.1,
            "density_per_m2": 9.0,
            "classes": [1, 2],
        },
        "b": {
            "labels": [],
            "shell_code": "BASIS-GEO-018",
            "density_per_m2": 2.0,
            "classes": [1, 2, 6],
        },
    }
    doc = l3.summarize(results, rows, {"a": "fits"})
    assert doc["houses"] == 3 and doc["read"] == 2 and doc["rows"]["roof"] == 1
    assert doc["outcomes"] == {"drafted": 1, "no_work_unit": 1, "shell refused": 1}
    assert doc["tiles_median"] == 2.5 and doc["tiles_max"] == 4
    assert doc["download_seconds_known"] == 1 and doc["download_seconds_median"] == 600.0
    assert doc["lookups"] == {"tnm": 1, "vpc": 1} and doc["by_unit_year"] == {"2023": 2}
    assert doc["readings"]["fits"] == ["a"]
    text = l3.markdown(doc)
    assert "no federal or NOAA lidar" in text and "Tiles a house: 2.5" in text


def test_the_options() -> None:
    args = l3.parse_args(["score", "--out", "x"])
    assert isinstance(args, argparse.Namespace) and args.stage == "score"
    with pytest.raises(SystemExit):
        l3.parse_args(["positions", "--out", "x", "--coverage", "y", "--tiles", "t", "--n", "0"])


def test_a_house_is_scored_under_todays_defaults_and_section_137s_rules(tmp_path: Path) -> None:
    cache(tmp_path, "g0001", cloud(), {"outcome": "read"})
    row = l3.score_house(tmp_path / "houses" / "g0001")
    assert row["labels"] == ["siding", "roof", "gutter"] and row["shell_code"] is None
    assert row["size_ratio"] == pytest.approx(1.0, abs=0.06) and row["overlap"] > 0.75
    assert row["as_137"]["labels"] == row["labels"]
    assert row["classes"] == [lidar.GROUND, lidar.BUILDING] and row["density_per_m2"] > 4
    assert l3.DEFAULTS.keep == "larger" and l3.DEFAULTS.derive["wall_planes"] == "drop"
    # the score stage: the table, the rows, the run record
    (tmp_path / "houses" / "g0001" / "result.json").write_text(
        json.dumps(
            {
                "outcome": "read",
                "state": "MT",
                "year": 2023,
                "lidar_seconds": 9.0,
                "bytes": 7,
                "tiles": 1,
                "download_seconds": 60.0,
                "decode_seconds": 2.0,
                "lookup": "tnm",
            }
        )
    )
    cache(tmp_path, "g0002", None, {"outcome": "no_work_unit", "state": "TX"})
    assert l3.main(["score", "--out", str(tmp_path)]) == 0
    doc = json.loads((tmp_path / "third_source.json").read_text())
    assert doc["summary"]["outcomes"] == {"drafted": 1, "no_work_unit": 1}
    assert doc["summary"]["drafted_as_137"] == 1 and set(doc["houses"]) == {"g0001"}
    assert (
        "A roof drafted under section 137's rules: 1" in (tmp_path / "third_source.md").read_text()
    )
    assert json.loads((tmp_path / "run.json").read_text()) == {"houses": 2, "read": 1}
