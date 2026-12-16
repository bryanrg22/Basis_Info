"""``GEO_LIDAR_FALLBACK`` (EVAL_REPORT 137): where the federal index has no lidar, the gather
reads NOAA's surveys, once, for the summary and the shell, and says which source it used.
Scripted sources and stub readers; no network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from basis.config import Settings
from basis.errors.codes import E
from basis.geo import gather as g
from basis.geo import lidar, noaa, shell
from basis.geo.gather import GatherConfig
from basis.geo.http import SourceError

from .recorded_settings import lidar_differs_only_in
from .test_gather import LAT, LON, servers, setup, shell_points
from .test_lidar_read_area import BASE, BIG, HOUSE, metres, no_parcel_layer
from .test_structures_and_size_check import feature

NAME = "NOAA 6209: 2015 NCFMP Lidar: Statewide North Carolina (Phase 3)"
URL = "https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/entwine/geoid18/6209/ept.json"
OFF = GatherConfig(**BASE, structure=True, shell_height_reads=3)
ON = GatherConfig(**BASE, structure=True, lidar_fallback="noaa", shell_height_reads=3)


class Readers:
    """Stub readers for both sources, recording what each was asked."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        federal: bool = False,
        second: str = "points",
        fail_over_m: float | None = None,
    ):
        self.federal_summaries: list[tuple[float, ...]] = []
        self.federal_shells: list[tuple[float, ...]] = []
        self.second_reads: list[tuple[float, ...]] = []

        async def found(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> Any:
            self.federal_summaries.append(tuple(box))
            if not federal:
                return None
            b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
            return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

        async def read(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> shell.PointsRead:
            self.federal_shells.append(tuple(box))
            return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

        async def other(
            _c: Any, lon: float, lat: float, box: Any, *, max_nodes: int
        ) -> shell.PointsRead | None:
            self.second_reads.append(tuple(box))
            assert max_nodes == ON.lidar_max_nodes
            if second == "fails" or (
                fail_over_m is not None and sum(metres(tuple(box))[::2]) > fail_over_m
            ):
                raise SourceError(E.GEO_LIDAR_UNREADABLE, "more than 64 lidar tiles over the lot")
            if second == "none":
                return None
            return shell.PointsRead(shell_points(lon, lat), NAME, URL, 3, 1234, ("NOAA 5: thin",))

        monkeypatch.setattr(lidar, "summarize", found)
        monkeypatch.setattr(shell, "read_points", read)
        monkeypatch.setattr(noaa, "read_points", other)


async def run(
    tmp_path: Path, config: GatherConfig, ring: Any = HOUSE
) -> tuple[Any, list[dict[str, Any]], Any]:
    router = servers()
    router.on("USA_Structures_View", {"features": [feature(ring)]})
    store, gatherer, gid, _ = setup(tmp_path, router, config, no_parcel_layer())
    assert await gatherer.run(gid) == "succeeded"
    done = store.finished[gid]
    return done["lidar"], [o for o in done["sources"] if o["kind"] == "lidar"], store


async def test_with_no_federal_lidar_the_second_source_is_read_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    stored, outcomes, store = await run(tmp_path, ON)
    assert stored["source"] == noaa.SOURCE == "us-noaa-digital-coast-lidar"
    assert stored["source_name"] == "NOAA Digital Coast lidar"
    assert stored["project"] == NAME and stored["year"] == 2015 and stored["ept_url"] == URL
    assert stored["credit"] == noaa.CREDIT and stored["terms_class"] == "open-with-credit"
    assert stored["terms_url"] == noaa.TERMS_URL
    assert stored["skipped"] == ("NOAA 5: thin",) and stored["nodes"] == 3
    # one read of the second source for the summary and the shell; the federal tiles are not
    # read for a shell they do not hold
    (box,) = readers.second_reads
    assert readers.federal_summaries == [box] and readers.federal_shells == []
    assert tuple(stored["box_lonlat"]) == box
    assert metres(box) == pytest.approx((40,) * 4, abs=0.1)
    # the same shell, re-reads and footprint on record as from the federal source
    made = stored["shell"]
    assert made["method"] is not None and made["project"] == NAME and made["nodes"] == 3
    assert made["wall_height"]["reads"] == 3 and stored["structure"]["area_m2"] > 0
    assert stored["building_points"] > 0 and stored["ground_points"] > 0
    assert stored["points"] == stored["building_points"] + stored["ground_points"]
    # the record of sources: the federal one had none, the second one answered
    assert [(o["source"], o["status"]) for o in outcomes] == [
        (g.LIDAR_SOURCE, "none"),
        (noaa.SOURCE, "ok"),
    ]
    assert outcomes[0]["code"] == E.GEO_NO_LIDAR and outcomes[1]["bytes"] == 1234
    assert not store.incidents


async def test_off_there_is_no_lidar_there_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    stored, outcomes, store = await run(tmp_path, OFF)
    assert stored is None and readers.second_reads == []
    assert [(o["source"], o["status"], o["code"]) for o in outcomes] == [
        (g.LIDAR_SOURCE, "none", E.GEO_NO_LIDAR)
    ]
    assert not store.incidents and GatherConfig().lidar_fallback == "off"


async def test_federal_lidar_is_gathered_exactly_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch, federal=True)
    plain, was, _ = await run(tmp_path, OFF)
    stored, now, _ = await run(tmp_path, ON)
    assert readers.second_reads == [] and len(readers.federal_shells) == 2
    for record in (plain, stored):
        record["shell"].pop("seconds")
    # The same record but for the setting it says it ran under (EVAL_REPORT 161).
    lidar_differs_only_in(plain, stored, GEO_LIDAR_FALLBACK=("off", "noaa"))
    assert "source" not in stored and "source_name" not in stored
    assert stored["credit"] == lidar.CREDIT and stored["terms_class"] == "public-domain"
    for outcome in (*was, *now):
        outcome.pop("seconds")
    assert was == now and [o["source"] for o in now] == [g.LIDAR_SOURCE]


async def test_no_survey_either_is_no_lidar_and_not_an_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch, second="none")
    stored, outcomes, store = await run(tmp_path, ON)
    assert stored is None and len(readers.second_reads) == 1
    assert [(o["source"], o["status"], o["code"]) for o in outcomes] == [
        (g.LIDAR_SOURCE, "none", E.GEO_NO_LIDAR),
        (noaa.SOURCE, "none", E.GEO_NO_LIDAR),
    ]
    assert not store.incidents


async def test_a_second_source_that_fails_is_its_own_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch, second="fails")
    stored, outcomes, store = await run(tmp_path, ON)
    assert stored is None
    (incident,) = store.incidents
    assert incident.code == E.GEO_LIDAR_UNREADABLE and incident.source_id == noaa.SOURCE
    assert [o["source"] for o in outcomes] == [g.LIDAR_SOURCE, noaa.SOURCE]
    assert outcomes[1]["status"] != "ok"


async def test_the_area_grown_to_a_footprint_is_the_area_the_second_source_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    grown = GatherConfig(**BASE, structure=True, lidar_fallback="noaa", lidar_area="footprint")
    stored, _, _ = await run(tmp_path, grown, BIG)
    (box,) = readers.second_reads
    assert readers.federal_summaries == [box] and stored["area"] == "footprint"
    assert metres(box) == pytest.approx((80, 40, 80, 130), abs=0.3)

    # the larger area cannot be read: the square is, and the record says
    readers = Readers(monkeypatch, fail_over_m=120.0)
    stored, outcomes, store = await run(tmp_path, grown, BIG)
    wide, narrow = readers.second_reads
    assert metres(narrow) == pytest.approx((40,) * 4, abs=0.1) and wide == box
    assert stored["area"] == "fixed" and tuple(stored["box_lonlat"]) == narrow
    assert stored["area_note"].startswith("the area holding the footprint on record was not read")
    assert stored["source"] == noaa.SOURCE and not store.incidents
    assert [o["status"] for o in outcomes] == ["none", "ok"]


async def test_without_the_shell_the_second_source_is_not_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    base = {**BASE, "shell": False}
    stored, outcomes, _ = await run(tmp_path, GatherConfig(**base, lidar_fallback="noaa"))
    assert stored is None and readers.second_reads == [] and len(outcomes) == 1


def test_the_summary_is_measured_as_the_federal_one_is() -> None:
    points = shell_points(LON, LAT)
    read = shell.PointsRead(points, NAME, URL, 4, 999, ("NOAA 5: thin",))
    box = lidar.box_around(LON, LAT, 40)
    got = noaa.summarize(read, LON, LAT, box)
    plain = lidar.Points(points.x, points.y, points.z, points.cls)
    x0, y0 = g.to_mercator(box[0], box[1])
    x1, y1 = g.to_mercator(box[2], box[3])
    in_box, area, building, drawn = lidar.measure_drawn(plain, LON, LAT, (x0, y0, x1, y1))
    assert (got.points, got.box_area_m2, got.building, got.outline_method) == (
        in_box,
        area,
        building,
        drawn,
    )
    assert got.building is not None and got.building.footprint_m2 == pytest.approx(176, rel=0.15)
    assert got.density_per_m2 == pytest.approx(in_box / area)
    assert (got.project, got.year, got.ept_url, got.nodes, got.bytes) == (NAME, 2015, URL, 4, 999)
    assert got.skipped == ("NOAA 5: thin",)
    assert got.building_points == int((points.cls == 6).sum())
    assert got.ground_points == int((points.cls == 2).sum())
    # a survey the index does not hold has no year, never a guessed one
    unknown = shell.PointsRead(points, "NOAA 999999: Test", URL, 1, 1, ())
    assert noaa.summarize(unknown, LON, LAT, box).year is None


def test_the_setting_and_its_default() -> None:
    plain = Settings(_env_file=None, env="test")
    # noaa from EVAL_REPORT 137; noaa+usgs (NOAA first, then the USGS tiles) since 165
    assert plain.geo_lidar_fallback == "noaa+usgs"
    assert GatherConfig.of(plain).lidar_fallback == "noaa+usgs"
    noaa_only = Settings(_env_file=None, env="test", geo_lidar_fallback="noaa")
    assert GatherConfig.of(noaa_only).lidar_fallback == "noaa"
    off = Settings(_env_file=None, env="test", geo_lidar_fallback="off")
    assert GatherConfig.of(off).lidar_fallback == "off"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_lidar_fallback="usgs")  # type: ignore[arg-type]
    text = (Path(__file__).parents[3] / ".env.example").read_text(encoding="utf-8")
    assert "\nGEO_LIDAR_FALLBACK=\n" in text
