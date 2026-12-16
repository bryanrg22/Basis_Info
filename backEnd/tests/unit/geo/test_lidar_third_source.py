"""``GEO_LIDAR_FALLBACK=noaa+usgs`` (EVAL_REPORT 155): where neither the federal index nor NOAA
has lidar, the gather reads the USGS work-unit tiles, once, for the summary and the shell, and
says which source it used; ``off`` and ``noaa`` gather exactly what they gathered before.
Scripted sources and stub readers; no network."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from basis.config import Settings
from basis.errors.codes import E
from basis.geo import gather as g
from basis.geo import lidar, noaa, shell, trace, usgs_tiles
from basis.geo.gather import GatherConfig
from basis.geo.http import SourceError

from .recorded_settings import lidar_differs_only_in
from .test_gather import shell_points
from .test_lidar_read_area import BASE, metres
from .test_lidar_second_source import NAME as NOAA_NAME
from .test_lidar_second_source import URL as NOAA_URL
from .test_lidar_second_source import run

UNIT = usgs_tiles.WorkUnit(
    "ID_SouthernGaps_2_D23",
    "ID_SouthernGaps_D23",
    "https://rocky.test/Projects/ID_SouthernGaps_D23/ID_SouthernGaps_2_D23",
    1_694_476_800_000,
    "QL 1",
    "Meets",
    "5703",
)
OFF = GatherConfig(**BASE, structure=True, shell_height_reads=3)
NOAA = GatherConfig(**BASE, structure=True, lidar_fallback="noaa", shell_height_reads=3)
BOTH = GatherConfig(
    **BASE,
    structure=True,
    lidar_fallback="noaa+usgs",
    shell_height_reads=3,
    lidar_tile_max_bytes=123_000_000,
    lidar_tile_deadline_s=77.0,
)

#: What a record made under BOTH says differently from one made under NOAA: the three
#: settings BOTH turns, by name, each (NOAA's, BOTH's). EVAL_REPORT 161.
TILE_SETTINGS: dict[str, tuple[Any, Any]] = {
    "GEO_LIDAR_FALLBACK": ("noaa", "noaa+usgs"),
    "GEO_LIDAR_TILE_MAX_MB": (400, 123),
    "GEO_LIDAR_TILE_DEADLINE_S": (600.0, 77.0),
}


class Readers:
    """Stub readers for the three sources, recording what each was asked."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        federal: bool = False,
        second: str = "none",
        third: str = "points",
        served: int = 1,
        throttled: int | None = None,
        refusals: int = 0,
    ):
        self.federal: list[tuple[float, ...]] = []
        self.second: list[tuple[float, ...]] = []
        self.third: list[tuple[float, ...]] = []
        self.third_kw: list[dict[str, Any]] = []

        async def found(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> Any:
            self.federal.append(tuple(box))
            if not federal:
                return None
            b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
            return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

        async def read(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> shell.PointsRead:
            return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

        async def other(
            _c: Any, lon: float, lat: float, box: Any, *, max_nodes: int
        ) -> shell.PointsRead | None:
            self.second.append(tuple(box))
            if second == "fails":
                raise SourceError(E.GEO_SOURCE_TIMEOUT, "no answer within 60 s")
            if second == "none":
                return None
            return shell.PointsRead(shell_points(lon, lat), NOAA_NAME, NOAA_URL, 3, 1234, ())

        async def tiles(
            deadline_s: float, _c: Any, lon: float, lat: float, box: Any, **kw: Any
        ) -> usgs_tiles.TilesRead | None:
            self.third.append(tuple(box))
            self.third_kw.append({"deadline_s": deadline_s, **kw})
            kw["progress"](1_000_000)
            if third == "too large":
                raise SourceError(E.GEO_SOURCE_TOO_LARGE, "lidar tiles over the cap")
            if third == "none":
                return None
            read = shell.PointsRead(
                shell_points(lon, lat), UNIT.label, UNIT.link, 2, 150_000_000, ("X: none",)
            )
            return usgs_tiles.TilesRead(
                read,
                UNIT,
                "vpc",
                ("a.laz", "b.laz"),
                600.0,
                9.0,
                connections=served,
                throttled=throttled,
                throttled_url=None if throttled is None else f"{UNIT.link}/LAZ/b.laz",
                refusals=refusals,
            )

        monkeypatch.setattr(lidar, "summarize", found)
        monkeypatch.setattr(shell, "read_points", read)
        monkeypatch.setattr(noaa, "read_points", other)
        monkeypatch.setattr(usgs_tiles, "read_points_within", tiles)


def pairs(outcomes: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(o["source"], o["status"]) for o in outcomes]


async def test_with_neither_federal_nor_noaa_lidar_the_tiles_are_read_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    stored, outcomes, store = await run(tmp_path, BOTH)
    assert stored["source"] == usgs_tiles.SOURCE == "us-usgs-3dep-lidar-tiles"
    assert stored["source_name"] == usgs_tiles.NAME and stored["tile_lookup"] == "vpc"
    assert stored["project"] == "ID_SouthernGaps_2_D23" and stored["year"] == 2023
    assert stored["ept_url"] == UNIT.link and stored["nodes"] == 2
    assert stored["bytes"] == 150_000_000 and stored["skipped"] == ("X: none",)
    assert stored["credit"] == lidar.CREDIT and stored["terms_class"] == "public-domain"
    # one read of each source over the same area; the shell is drafted from the tiles' points
    (box,) = readers.third
    assert readers.federal == readers.second == [box]
    assert metres(box) == pytest.approx((40,) * 4, abs=0.1)
    (kw,) = readers.third_kw
    assert kw["deadline_s"] == 77.0 and kw["max_bytes"] == 123_000_000
    # one connection a tile (BOTH): the reader is called as it was before EVAL_REPORT 163
    assert set(kw) == {"deadline_s", "max_bytes", "progress"}
    assert stored["tile_connections"] == 1
    made = stored["shell"]
    assert made["method"] is not None and made["project"] == UNIT.label and made["nodes"] == 2
    assert made["wall_height"]["reads"] == 3 and stored["structure"]["area_m2"] > 0
    assert pairs(outcomes) == [
        (g.LIDAR_SOURCE, "none"),
        (noaa.SOURCE, "none"),
        (usgs_tiles.SOURCE, "ok"),
    ]
    assert outcomes[2]["bytes"] == 150_000_000 and not store.incidents


IN_PARTS = replace(BOTH, lidar_tile_connections=4)


async def test_the_tiles_are_read_over_the_connections_set_and_the_record_says_how_many(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``GEO_LIDAR_TILE_CONNECTIONS`` (EVAL_REPORT 163)."""
    readers = Readers(monkeypatch, served=3)
    stored, outcomes, store = await run(tmp_path, IN_PARTS)
    (kw,) = readers.third_kw
    assert kw["connections"] == 4 and kw["deadline_s"] == 77.0
    assert stored["tile_connections"] == 3  # what the tiles were read over, not what was asked
    assert stored[trace.SETTINGS]["GEO_LIDAR_TILE_CONNECTIONS"] == 4
    assert pairs(outcomes)[-1] == (usgs_tiles.SOURCE, "ok") and not store.incidents
    # the same record as one connection's, but for the two things that say how it was read
    Readers(monkeypatch)
    plain, _, _ = await run(tmp_path, BOTH)
    for record in (stored, plain):
        record["shell"].pop("seconds")
    assert plain.pop("tile_connections") == 1 and stored.pop("tile_connections") == 3
    lidar_differs_only_in(plain, stored, GEO_LIDAR_TILE_CONNECTIONS=(1, 4))


@pytest.mark.parametrize("status", [429, 503])
async def test_a_download_the_server_limited_is_an_incident_and_the_read_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    Readers(monkeypatch, served=2, throttled=status, refusals=2)
    stored, outcomes, store = await run(tmp_path, IN_PARTS)
    assert stored["source"] == usgs_tiles.SOURCE and stored["tile_connections"] == 2
    assert stored["shell"]["method"] is not None
    # the read is the tiles' outcome, ok; the limit is not one of the gather's sources
    assert pairs(outcomes) == [
        (g.LIDAR_SOURCE, "none"),
        (noaa.SOURCE, "none"),
        (usgs_tiles.SOURCE, "ok"),
    ]
    assert trace.lidar_trace(outcomes, stored)["outcome"] == "used"
    (incident,) = store.incidents
    assert (incident.source_id, incident.code, incident.http_status) == (
        usgs_tiles.SOURCE,
        E.GEO_SOURCE_HTTP,
        status,
    )
    assert incident.url == f"{UNIT.link}/LAZ/b.laz"
    assert incident.detail is not None and "2 of 4 connections" in incident.detail
    assert "2 refusals in all" in incident.detail  # the count (EVAL_REPORT 165)
    (event,) = [d for kind, d in store.events if kind == "geo.source_failed"]
    assert (event["source"], event["status"], event["code"], event["refusals"]) == (
        usgs_tiles.SOURCE,
        "throttled",
        E.GEO_SOURCE_HTTP,
        2,
    )


async def test_noaa_failing_is_its_incident_and_the_tiles_are_read_still(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch, second="fails")
    stored, outcomes, store = await run(tmp_path, BOTH)
    assert stored["source"] == usgs_tiles.SOURCE
    assert pairs(outcomes) == [
        (g.LIDAR_SOURCE, "none"),
        (noaa.SOURCE, "failed"),
        (usgs_tiles.SOURCE, "ok"),
    ]
    (incident,) = store.incidents
    assert incident.source_id == noaa.SOURCE and incident.code == E.GEO_SOURCE_TIMEOUT


async def test_tiles_over_the_cap_are_an_incident_and_no_lidar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch, third="too large")
    stored, outcomes, store = await run(tmp_path, BOTH)
    assert stored is None
    assert pairs(outcomes) == [
        (g.LIDAR_SOURCE, "none"),
        (noaa.SOURCE, "none"),
        (usgs_tiles.SOURCE, "failed"),
    ]
    assert outcomes[2]["code"] == E.GEO_SOURCE_TOO_LARGE
    (incident,) = store.incidents
    assert incident.source_id == usgs_tiles.SOURCE and incident.code == E.GEO_SOURCE_TOO_LARGE


async def test_no_tiles_either_is_no_lidar_and_not_an_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch, third="none")
    stored, outcomes, store = await run(tmp_path, BOTH)
    assert stored is None and not store.incidents
    assert [(o["source"], o["status"], o["code"]) for o in outcomes] == [
        (g.LIDAR_SOURCE, "none", E.GEO_NO_LIDAR),
        (noaa.SOURCE, "none", E.GEO_NO_LIDAR),
        (usgs_tiles.SOURCE, "none", E.GEO_NO_LIDAR),
    ]


async def test_where_noaa_reads_the_tiles_are_never_asked_and_the_record_is_noaas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch, second="points")
    with_noaa, was, _ = await run(tmp_path, NOAA)
    with_both, now, _ = await run(tmp_path, BOTH)
    assert readers.third == []
    for record in (with_noaa, with_both):
        record["shell"].pop("seconds")
    # The same record but for the settings it says it ran under (EVAL_REPORT 161).
    lidar_differs_only_in(with_noaa, with_both, **TILE_SETTINGS)
    assert "tile_lookup" not in with_both
    for outcome in (*was, *now):
        outcome.pop("seconds")
    assert was == now


@pytest.mark.parametrize("second", ["none", "fails", "points"])
async def test_off_and_noaa_never_read_the_tiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    readers = Readers(monkeypatch, second=second)
    for config in (OFF, NOAA):
        await run(tmp_path, config)
    assert readers.third == []
    assert len(readers.second) == 1  # noaa asked NOAA once; off never did


async def test_federal_lidar_is_gathered_exactly_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch, federal=True)
    records = [await run(tmp_path, c) for c in (OFF, NOAA, BOTH)]
    assert readers.second == readers.third == []
    for stored, outcomes, _ in records:
        stored["shell"].pop("seconds")
        for o in outcomes:
            o.pop("seconds")
    # The same record under each setting but for the setting it names (EVAL_REPORT 161).
    lidar_differs_only_in(records[0][0], records[1][0], GEO_LIDAR_FALLBACK=("off", "noaa"))
    lidar_differs_only_in(records[1][0], records[2][0], **TILE_SETTINGS)
    assert records[0][1] == records[1][1] == records[2][1]


async def test_the_trace_names_the_tiles_and_their_settings_where_they_were_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EVAL_REPORT 161: what the timeline and the operators' list say of a third-source gather."""
    Readers(monkeypatch)
    stored, outcomes, _ = await run(tmp_path, BOTH)
    got = trace.lidar_trace(outcomes, stored)
    assert (got["outcome"], got["source"], got["project"]) == (
        "used",
        usgs_tiles.SOURCE,
        stored["project"],
    )
    recorded = stored[trace.SETTINGS]
    assert recorded == BOTH.lidar_settings()
    assert (
        recorded["GEO_LIDAR_FALLBACK"],
        recorded["GEO_LIDAR_TILE_MAX_MB"],
        recorded["GEO_LIDAR_TILE_DEADLINE_S"],
    ) == ("noaa+usgs", 123, 77.0)


@pytest.mark.parametrize(
    ("second", "third", "outcome", "source", "code"),
    [
        ("none", "none", "none", usgs_tiles.SOURCE, E.GEO_NO_LIDAR),
        ("none", "too large", "failed", usgs_tiles.SOURCE, E.GEO_SOURCE_TOO_LARGE),
        # NOAA could not be read and the tiles have none: the address was not shown to have
        # no lidar, so the trace says failed and names the source that failed.
        ("fails", "none", "failed", noaa.SOURCE, None),
        ("fails", "too large", "failed", usgs_tiles.SOURCE, E.GEO_SOURCE_TOO_LARGE),
    ],
)
async def test_the_trace_of_a_gather_no_source_gave_lidar_to(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    second: str,
    third: str,
    outcome: str,
    source: str,
    code: str | None,
) -> None:
    Readers(monkeypatch, second=second, third=third)
    stored, outcomes, _ = await run(tmp_path, BOTH)
    assert stored is None
    got = trace.lidar_trace(outcomes, stored, settings=BOTH.lidar_settings())
    assert (got["outcome"], got["source"]) == (outcome, source)
    failed = [o for o in outcomes if o["status"] == "failed"]
    assert got["code"] == (code or failed[-1]["code"]) and got["code"] is not None
    assert got[trace.SETTINGS]["GEO_LIDAR_FALLBACK"] == "noaa+usgs"


async def test_without_the_shell_no_fallback_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    base = {**BASE, "shell": False}
    stored, outcomes, _ = await run(tmp_path, GatherConfig(**base, lidar_fallback="noaa+usgs"))
    assert stored is None and readers.second == readers.third == [] and len(outcomes) == 1


async def test_a_long_download_heartbeats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Readers(monkeypatch)
    beats: list[str] = []
    original = g.Gatherer.__init__

    def init(self: g.Gatherer, *a: Any, **kw: Any) -> None:
        original(self, *a, **kw)
        self._beat = beats.append

    monkeypatch.setattr(g.Gatherer, "__init__", init)
    await run(tmp_path, BOTH)
    assert "lidar third source" in beats and "lidar third source 1000000 bytes" in beats


def test_the_setting_its_values_and_the_caps() -> None:
    plain = Settings(_env_file=None, env="test")
    config = GatherConfig.of(plain)
    # EVAL_REPORT 165: the third source on and eight connections a tile, by the rule written
    # before the reads (11 of 15 houses inside the deadline, none wrong, one refusal that cost
    # speed only, peak memory inside the worker's 2 GiB); GatherConfig's own default stays the
    # gather before (off, one stream), as for every other source
    assert plain.geo_lidar_fallback == config.lidar_fallback == "noaa+usgs"
    assert plain.geo_lidar_tile_connections == config.lidar_tile_connections == 8
    assert GatherConfig().lidar_tile_connections == 1
    assert config.lidar_tile_max_bytes == plain.geo_lidar_tile_max_mb * 1_000_000
    assert config.lidar_tile_deadline_s == plain.geo_lidar_tile_deadline_s
    both = Settings(
        _env_file=None,
        env="test",
        geo_lidar_fallback="noaa+usgs",
        geo_lidar_tile_max_mb=250,
        geo_lidar_tile_deadline_s=300,
    )
    got = GatherConfig.of(both)
    assert got.lidar_fallback == "noaa+usgs" and got.lidar_tile_max_bytes == 250_000_000
    assert got.lidar_tile_deadline_s == 300
    # GEO_LIDAR_TILE_CONNECTIONS (EVAL_REPORT 163): 1 to 8, the deployment's value the gather's
    for connections in (1, 3, 8):
        one = Settings(_env_file=None, env="test", geo_lidar_tile_connections=connections)
        assert GatherConfig.of(one).lidar_tile_connections == connections
        assert GatherConfig.of(one).lidar_settings()["GEO_LIDAR_TILE_CONNECTIONS"] == connections
    for bad in (
        {"geo_lidar_fallback": "usgs"},
        {"geo_lidar_tile_max_mb": 0},
        {"geo_lidar_tile_deadline_s": 1800},  # past the gather's own 30 minutes
        {"geo_lidar_tile_connections": 0},
        {"geo_lidar_tile_connections": 9},  # more than a public server is asked for
    ):
        with pytest.raises(ValueError):
            Settings(_env_file=None, env="test", **bad)  # type: ignore[arg-type]
    text = (Path(__file__).parents[3] / ".env.example").read_text(encoding="utf-8")
    for line in (
        "GEO_LIDAR_FALLBACK=",
        "GEO_LIDAR_TILE_MAX_MB=",
        "GEO_LIDAR_TILE_DEADLINE_S=",
        "GEO_LIDAR_TILE_CONNECTIONS=",
    ):
        assert f"\n{line}\n" in text
    assert GatherConfig().lidar_fallback == "off"


def test_the_summary_is_measured_from_the_tiles_read() -> None:
    from .test_gather import LAT, LON

    points = shell_points(LON, LAT)
    read = shell.PointsRead(points, UNIT.label, UNIT.link, 1, 9, ())
    got = usgs_tiles.summarize(
        usgs_tiles.TilesRead(read, UNIT, "tnm", ("a",), 1.0, 1.0),
        LON,
        LAT,
        lidar.box_around(LON, LAT, 40),
    )
    assert got.building is not None and got.year == 2023 and got.project == UNIT.label


def test_a_draft_names_the_tiles_as_its_source() -> None:
    from basis.domain import measure_drafts as md

    named = md.ShellSource("g1", UNIT.label, 2023, {}, None, usgs_tiles.NAME).text
    assert named == (
        "USGS 3DEP lidar work-unit tiles, ID_SouthernGaps_2_D23 (2023), public records gather g1"
    )
