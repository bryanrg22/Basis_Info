"""``evals.lidar_third_source`` (EVAL_REPORT 155): the USGS work-unit tiles at houses neither
the federal index nor NOAA has lidar for. The tile cache in front of the client, the download
log, the collect stage on stub readers and the summary. The speed stage and the collect stage
with nothing on disk (EVAL_REPORT 163): a tile timed over several connections against a
scripted range server, the stop at a limited download and at a full disk. No network."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from geotest_support import Router

from basis.errors.codes import E
from basis.geo import http as geo_http
from basis.geo import lidar, shell, usgs_tiles
from basis.geo.http import PoliteClient, SourceError
from evals import lidar_third_source as l3

from ..geo.test_http_parts import Server, body_of, turns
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


# ------------------------------------------------------------------ speed (EVAL_REPORT 163)


async def once(server: Server, connections: int) -> dict[str, Any]:
    return await l3.download_once(
        TILE, connections, interval_s=0, connect_interval_s=0, transport=server, sleep=turns(0)
    )


async def test_a_tile_is_timed_over_the_connections_asked_and_hashed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(geo_http, "MIN_PART_BYTES", 1)
    body = body_of(50_000)
    rows = [await once(Server(body), n) for n in (1, 2, 4, 8)]
    assert [r["served"] for r in rows] == [1, 2, 4, 8] == [r["asked"] for r in rows]
    assert {r["sha256"] for r in rows} == {hashlib.sha256(body).hexdigest()}
    assert all(r["bytes"] == 50_000 and r["seconds"] >= 0 and not r["limited"] for r in rows)
    assert [r["statuses"] for r in rows] == [
        {"200": 1},
        {"200": 1, "206": 1},
        {"200": 1, "206": 3},
        {"200": 1, "206": 7},
    ]
    # every answer is noted with the range asked and the range served
    part = rows[1]["answers"][1]
    assert part["range"] == "bytes=25000-49999" and part["status"] == 206
    assert part["content_range"] == "bytes 25000-49999/50000"
    assert part["file"] == "USGS_LPC_MT_1.laz" and part["host"] == "rocky.test"


async def test_a_limited_download_and_a_failed_one_are_rows_not_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(geo_http, "MIN_PART_BYTES", 1)
    body = body_of(50_000)
    limited = Server(body)
    limited.answers[2] = lambda request, _s: httpx.Response(429, request=request)
    row = await once(limited, 8)
    # refused once, asked again and used (EVAL_REPORT 165): the row says so and counts it
    assert row["limited"] and row["throttled"] == 429 and row["refusals"] == 1
    assert row["statuses"]["429"] == 1 and row["statuses"]["200"] == 1
    assert row["opened"] >= row["served"] >= 2
    assert row["sha256"] == hashlib.sha256(body).hexdigest()  # read whole all the same
    gone = Server(body)
    gone.answers[0] = lambda request, _s: httpx.Response(404, request=request)
    row = await once(gone, 4)
    assert row["error"] == E.GEO_SOURCE_HTTP and row["status"] == 404 and "sha256" not in row
    assert not row["limited"] and row["statuses"] == {"404": 1}


def speed_args(tmp_path: Path, *more: str) -> argparse.Namespace:
    return l3.parse_args(
        ["speed", "--out", str(tmp_path / "speed"), "--pause-s", "0", "--url", TILE, *more]
    )


async def test_the_speed_stage_compares_with_one_stream_and_stops_when_limited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, int]] = []

    async def fake(url: str, connections: int, **_kw: Any) -> dict[str, Any]:
        asked.append((url, connections))
        return {
            "file": url.rsplit("/", 1)[-1],
            "asked": connections,
            "bytes": 20_000_000,
            "seconds": 160.0 / connections,
            "kb_s": 122.0 * connections,
            "served": connections,
            "throttled": 429 if connections == 4 else None,
            "note": "",
            "sha256": "aa" if connections != 2 else "bb",
            "answers": [],
            "statuses": {"200": 1},
            "limited": connections == 4,
        }

    monkeypatch.setattr(l3, "download_once", fake)
    other = TILE.replace("MT_1", "MT_2")
    assert await l3.run_speed(speed_args(tmp_path, other)) == 0
    # one tile at a time, 1 then 2 then 4; limited at 4: no 8, and no second tile
    assert asked == [(TILE, 1), (TILE, 2), (TILE, 4)]
    doc = json.loads((tmp_path / "speed" / "speed.json").read_text())
    assert [r["same_as_single"] for r in doc["rows"]] == [True, False, True]
    assert "limited the download of USGS_LPC_MT_1.laz at 4 connections" in doc["stopped"]
    text = (tmp_path / "speed" / "speed.md").read_text()
    assert "| USGS_LPC_MT_1.laz | 20.0 | 2 | 2 | 80 | 244 | {'200': 1} | NO |" in text
    assert "Stopped: the server limited" in text
    # an earlier single stream's hash is what every download is compared with, the first too
    asked.clear()
    args = speed_args(tmp_path, "--connections", "1", "2", "--sha256", "USGS_LPC_MT_1.laz=bb")
    assert await l3.run_speed(args) == 0
    doc = json.loads((tmp_path / "speed" / "speed.json").read_text())
    assert [r["same_as_single"] for r in doc["rows"]] == [False, True] and doc["stopped"] is None


async def test_the_speed_stage_starts_no_download_on_a_full_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise AssertionError("no download with the disk under the limit")

    monkeypatch.setattr(l3, "download_once", never)
    monkeypatch.setattr(l3, "free_gb", lambda _p: 0.9)
    assert await l3.run_speed(speed_args(tmp_path)) == 0
    doc = json.loads((tmp_path / "speed" / "speed.json").read_text())
    assert doc == {"rows": [], "stopped": "under 1.0 GB free on the disk"}
    assert l3.free_gb(tmp_path) > 0


def test_the_speed_table_and_its_options(tmp_path: Path) -> None:
    failed = {"file": "t.laz", "asked": 2, "error": "BASIS-GEO-005", "statuses": {"500": 4}}
    assert "failed: BASIS-GEO-005" in l3.speed_markdown([failed])
    args = speed_args(tmp_path)
    assert args.connections == [1, 2, 4, 8] and args.min_free_gb == 1.0
    assert args.connect_interval_s == geo_http.CONNECT_INTERVAL_S and args.sha256 == {}
    for bad in (["--connections", "9"], ["--connections", "0"], ["--sha256", "nohash"]):
        with pytest.raises(SystemExit):
            speed_args(tmp_path, *bad)
    with pytest.raises(SystemExit):
        l3.parse_args(["collect", "--out", "x", "--second", "y", "--connections", "9"])


async def test_without_a_tile_cache_nothing_of_a_tile_is_written_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``collect`` with no ``--tiles``: the read the gather makes (the connections, the
    deadline), every request noted; a house the server limited is not a stop (EVAL_REPORT
    165: the client waits refusals out), and the houses are read with a pause between."""
    second = tmp_path / "second"
    for name in ("g1", "g2", "g3"):
        cache(second, name, None, {"outcome": "no_survey", "state": "MT"})
    asked: list[dict[str, Any]] = []

    async def units(_c: Any, lon: float, lat: float) -> list[usgs_tiles.WorkUnit]:
        return [UNIT]

    async def read(
        deadline_s: float, client: Any, lon: float, lat: float, box: Any, **kw: Any
    ) -> usgs_tiles.TilesRead | None:
        asked.append({"deadline_s": deadline_s, **kw})
        await client.get(TILE)
        p = points(cloud())
        got = shell.PointsRead(p, UNIT.label, UNIT.link, 1, 70_000_000, ())
        return usgs_tiles.TilesRead(
            got,
            UNIT,
            "tnm",
            (TILE,),
            150.0,
            8.0,
            "NAD83(2011) / Montana",
            connections=4,
            throttled=429 if len(asked) == 2 else None,
            refusals=2 if len(asked) == 2 else 0,
        )

    router = Router()
    router.on("/LAZ/", httpx.Response(200, content=b"tile"))
    # the network the harness would open, with no cache in front of it
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: httpx.MockTransport(router))
    monkeypatch.setattr(usgs_tiles, "work_units", units)
    monkeypatch.setattr(usgs_tiles, "read_points_within", read)
    paused: list[float] = []

    async def pause(seconds: float) -> None:
        paused.append(seconds)

    monkeypatch.setattr(l3, "pause_between", pause)
    out = tmp_path / "run"
    argv = ["collect", "--out", str(out), "--second", str(second), "--pause-s", "90"]
    args = l3.parse_args([*argv, "--connections", "4", "--deadline-s", "600", "--interval-s", "0"])
    assert args.tiles is None and args.max_refusals == 10
    assert await l3.run_collect(args) == 0
    got = {p.parent.name: json.loads(p.read_text()) for p in (out / "houses").glob("*/result.json")}
    assert sorted(got) == ["g1", "g2", "g3"]  # the house the server limited is not a stop
    assert [a["connections"] for a in asked] == [4, 4, 4] and asked[0]["deadline_s"] == 600.0
    assert got["g1"]["connections"] == 4 and got["g1"]["throttled"] is None
    assert got["g1"]["download_seconds"] == 150.0  # this read's own: there is no cache log
    assert got["g2"]["throttled"] == 429 and got["g1"]["deadline_s"] == 600.0
    assert (got["g1"]["refusals"], got["g2"]["refusals"]) == (0, 2)
    assert paused.count(90.0) == 2  # between the houses, not before the first
    for name in ("g1", "g2", "g3"):  # each house's own requests, and only its own
        (noted,) = json.loads((out / "houses" / name / "requests.json").read_text())
        assert (noted["status"], noted["file"], noted["range"]) == (200, "USGS_LPC_MT_1.laz", None)
        assert noted["retry_after"] is None
    assert len(router.requests) == 3 and not (out / "stopped.json").exists()
    # nothing of a tile on disk: no cache folder, no download log
    assert not (out / "downloads.jsonl").exists()
    assert not [p for p in tmp_path.rglob("*") if p.suffix in (".laz", ".part", ".vpc")]


async def test_collect_stops_before_a_house_when_the_disk_is_nearly_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = tmp_path / "second"
    cache(second, "g1", None, {"outcome": "no_survey", "state": "MT"})

    async def units(*_a: Any) -> list[usgs_tiles.WorkUnit]:
        raise AssertionError("no house is read with the disk under the limit")

    monkeypatch.setattr(usgs_tiles, "work_units", units)
    monkeypatch.setattr(l3, "free_gb", lambda _p: 0.2)
    out = tmp_path / "run"
    args = l3.parse_args(["collect", "--out", str(out), "--second", str(second)])
    assert await l3.run_collect(args) == 0
    assert not list((out / "houses").glob("*/result.json"))


# ------------------------------------------------------------------ the run's stop rule (165)


def answers(*statuses: int, retry_after: str | None = None) -> Any:
    queue = list(statuses)

    def answer(request: httpx.Request) -> httpx.Response:
        headers = {} if retry_after is None else {"retry-after": retry_after}
        return httpx.Response(queue.pop(0), headers=headers, content=b"x", request=request)

    return answer


async def ask(transport: l3.WatchingTransport, url: str, ranged: bool = False) -> int:
    headers = {"range": "bytes=10-20"} if ranged else {}
    request = httpx.Request("GET", url, headers=headers)
    return (await transport.handle_async_request(request)).status_code


TILE_AT = f"https://{l3.TILE_HOST}/x/LAZ/t.laz"


async def test_the_run_stops_when_a_plain_first_request_is_refused_twice_in_a_row() -> None:
    watching = l3.WatchingTransport(
        httpx.MockTransport(answers(429, 200, 429, 429)), guard_host=l3.TILE_HOST
    )
    assert await ask(watching, TILE_AT) == 429 and watching.stop is None
    assert await ask(watching, TILE_AT) == 200 and watching.stop is None  # not in a row
    assert await ask(watching, TILE_AT) == 429 and watching.stop is None
    assert await ask(watching, TILE_AT) == 429
    assert watching.stop is not None and "twice in a row" in watching.stop
    with pytest.raises(l3.RunStopped):  # nothing more is sent to the tile server
        await ask(watching, TILE_AT)
    assert len(watching.seen) == 4 and watching.refusals == 3
    assert not issubclass(l3.RunStopped, httpx.HTTPError)  # the client never retries it


async def test_refused_further_connections_are_counted_to_the_runs_limit() -> None:
    watching = l3.WatchingTransport(
        httpx.MockTransport(answers(503, 503, 429, retry_after="30")),
        guard_host=l3.TILE_HOST,
        max_refusals=10,
        prior=7,  # from the houses read before, in their requests.json
    )
    assert await ask(watching, TILE_AT, ranged=True) == 503
    assert await ask(watching, TILE_AT, ranged=True) == 503 and watching.stop is None
    assert await ask(watching, TILE_AT, ranged=True) == 429
    assert watching.stop is not None and "10 refusals" in watching.stop
    assert watching.seen[0]["retry_after"] == "30" and watching.plain_refused == 0
    with pytest.raises(l3.RunStopped):
        await ask(watching, TILE_AT)


@pytest.mark.parametrize("status", [401, 403, 451])
async def test_an_answer_that_may_be_a_block_stops_the_run_at_once(status: int) -> None:
    watching = l3.WatchingTransport(
        httpx.MockTransport(answers(status, 200)), guard_host=l3.TILE_HOST
    )
    assert await ask(watching, TILE_AT, ranged=True) == status
    assert watching.stop is not None and "blocking" in watching.stop
    with pytest.raises(l3.RunStopped):
        await ask(watching, TILE_AT)


async def test_other_hosts_are_not_watched_and_no_guard_is_no_stop() -> None:
    other = l3.WatchingTransport(
        httpx.MockTransport(answers(429, 429, 403, 200)), guard_host=l3.TILE_HOST
    )
    for _ in range(3):
        await ask(other, "https://index.example.test/query")
    assert other.stop is None and other.refusals == 0
    assert await ask(other, TILE_AT) == 200
    unguarded = l3.WatchingTransport(httpx.MockTransport(answers(429, 429, 429)))
    for _ in range(3):
        assert await ask(unguarded, TILE_AT) == 429
    assert unguarded.stop is None


def test_the_refusals_so_far_are_read_from_the_houses_of_the_run(tmp_path: Path) -> None:
    for name, rows in (
        ("a", [{"host": l3.TILE_HOST, "status": 429}, {"host": l3.TILE_HOST, "status": 206}]),
        ("b", [{"host": l3.TILE_HOST, "status": 503}, {"host": "other.test", "status": 429}]),
    ):
        (tmp_path / name).mkdir()
        (tmp_path / name / "requests.json").write_text(json.dumps(rows))
    assert l3.refusals_so_far(tmp_path) == 2


async def test_a_stopped_run_writes_why_and_the_next_run_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = tmp_path / "second"
    for name in ("g1", "g2"):
        cache(second, name, None, {"outcome": "no_survey", "state": "MT"})

    async def units(_c: Any, lon: float, lat: float) -> list[usgs_tiles.WorkUnit]:
        return [UNIT]

    async def read(
        client: Any, lon: float, lat: float, box: Any, **kw: Any
    ) -> usgs_tiles.TilesRead | None:
        await client.get(TILE_AT)
        raise AssertionError("never reached: the tile server refused the first request")

    async def no_sleep(_s: float) -> None:
        return None

    router = Router()
    router.on("/LAZ/", httpx.Response(429))
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: httpx.MockTransport(router))
    monkeypatch.setattr(usgs_tiles, "work_units", units)
    monkeypatch.setattr(usgs_tiles, "read_points", read)  # one connection, no deadline
    monkeypatch.setattr(l3, "PoliteClient", lambda **kw: PoliteClient(sleep=no_sleep, **kw))
    out = tmp_path / "run"
    args = l3.parse_args(["collect", "--out", str(out), "--second", str(second)])
    assert await l3.run_collect(args) == 0
    stopped = json.loads((out / "stopped.json").read_text())
    assert stopped["after"] == "g1" and "twice in a row" in stopped["why"]
    (result,) = [json.loads(p.read_text()) for p in (out / "houses").glob("*/result.json")]
    assert result["outcome"] == "stopped"
    assert len(router.requests) == 2  # the third try was never sent
    assert await l3.run_collect(args) == 0  # a later run does not start
    assert len(router.requests) == 2
