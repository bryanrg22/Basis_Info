"""``GEO_LIDAR_AREA`` (EVAL_REPORT 136): the area of lidar read grown to hold the building
footprint on record, the fallback when the larger read fails, and a heartbeat between the wall
height's re-reads. Scripted sources and stub readers; no network."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import httpx
import pytest

from basis.config import Settings
from basis.errors.codes import E
from basis.geo import gather as g
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig, Gatherer, lot_part, widen_to_footprint
from basis.geo.geometry import to_mercator
from basis.geo.http import SourceError

from .recorded_settings import lidar_differs_only_in
from .test_gather import LAT, LON, rect, servers, setup, shell_points, sources
from .test_structures_and_size_check import feature, square

PIN = (LON, LAT)


def metres(box: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """How far the box runs west, south, east and north of the pin, in ground metres."""
    k = math.cos(math.radians(LAT))
    px, py = to_mercator(LON, LAT)
    x0, y0 = to_mercator(box[0], box[1])
    x1, y1 = to_mercator(box[2], box[3])
    return ((px - x0) * k, (py - y0) * k, (x1 - px) * k, (y1 - py) * k)


EIGHTY = lidar.box_around(LON, LAT, g.LIDAR_NO_PARCEL_HALF_M)

# ------------------------------------------------------------------ the box


def test_a_house_inside_the_area_is_read_exactly_as_before() -> None:
    for ring in (square(-8, -5, 16), square(-29, -29, 58), square(-29.5, 0, 20)):
        assert widen_to_footprint(PIN, EIGHTY, ring) is EIGHTY
    # 10 m round it: a footprint 31 m from the pin needs 41, and the area grows by that metre
    grown = widen_to_footprint(PIN, EIGHTY, square(-31, -31, 62))
    assert metres(grown) == pytest.approx((41, 41, 41, 41), abs=0.1)


def test_a_building_wider_than_the_area_is_held_with_ten_metres_round_it() -> None:
    wide = widen_to_footprint(PIN, EIGHTY, square(-70, -20, 140))  # 140 m square, off north
    west, south, east, north = metres(wide)
    assert west == pytest.approx(80, abs=0.3) and east == pytest.approx(80, abs=0.3)
    assert south == pytest.approx(40, abs=0.1)  # the 80 m area's own edge: never smaller
    assert north == pytest.approx(130, abs=0.3)


def test_it_grows_only_towards_the_building() -> None:
    wide = widen_to_footprint(PIN, EIGHTY, square(-10, -10, 90))  # runs east and north
    west, south, east, north = metres(wide)
    assert (west, south) == (pytest.approx(40, abs=0.1), pytest.approx(40, abs=0.1))
    assert east == pytest.approx(90, abs=0.3) and north == pytest.approx(90, abs=0.3)


def test_it_never_reads_further_than_the_cap_from_the_pin() -> None:
    wide = widen_to_footprint(PIN, EIGHTY, square(-600, -50, 1200))
    west, south, east, north = metres(wide)
    assert west == pytest.approx(250, abs=0.3) and east == pytest.approx(250, abs=0.3)
    assert south == pytest.approx(60, abs=0.3) and north == pytest.approx(250, abs=0.3)
    assert g.LIDAR_AREA_CAP_HALF_M == 250.0


def test_a_parcel_larger_than_the_cap_stays_the_parcel() -> None:
    farm = lidar.box_around(LON, LAT, 400)
    assert widen_to_footprint(PIN, farm, square(-390, -390, 780)) is farm
    past = widen_to_footprint(PIN, farm, square(-450, -10, 900))
    assert metres(past) == pytest.approx(metres(farm), abs=0.01)  # past the cap: not followed


@pytest.mark.parametrize(
    "ring", [[], [[LON, LAT]], [[LON, LAT], [LON, LAT + 0.01]], [[1], [2], [3]]]
)
def test_a_ring_that_is_no_ring_changes_nothing(ring: list[list[float]]) -> None:
    assert widen_to_footprint(PIN, EIGHTY, ring) is EIGHTY


def around(west_m: float, south_m: float, east_m: float, north_m: float) -> Any:
    """A box running that far each way from the pin, in ground metres."""
    a = lidar.box_around(LON, LAT, 1.0)
    dx, dy = (a[2] - a[0]) / 2, (a[3] - a[1]) / 2
    return (LON - west_m * dx, LAT - south_m * dy, LON + east_m * dx, LAT + north_m * dy)


def test_the_part_of_a_lot_round_its_building() -> None:
    lot = around(200, 200, 200, 200)
    assert metres(lot_part(PIN, lot, square(-8, -5, 16))) == pytest.approx((40,) * 4, abs=0.1)
    grown = metres(lot_part(PIN, lot, square(-70, -20, 140)))
    assert grown == pytest.approx((80, 40, 80, 130), abs=0.3)  # as the square is grown
    # no footprint on record: the square alone
    assert metres(lot_part(PIN, lot, None)) == pytest.approx((40,) * 4, abs=0.1)


def test_the_part_never_passes_the_lot() -> None:
    lot = around(10, 200, 200, 25)  # the pin 10 m from the lot's west edge, 25 from its north
    assert metres(lot_part(PIN, lot, square(-70, -20, 140))) == pytest.approx(
        (10, 40, 80, 25), abs=0.3
    )
    small = around(20, 15, 30, 17)  # a lot inside the square is the lot itself
    assert lot_part(PIN, small, square(-8, -5, 16)) is small
    assert lot_part(PIN, EIGHTY, square(-8, -5, 16)) is EIGHTY


# ------------------------------------------------------------------ the gather


class Readers:
    """Stub lidar readers that record the area each was asked for."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        fail_over_m: float | None = None,
        code: str = E.GEO_LIDAR_UNREADABLE,
    ):
        self.summaries: list[tuple[float, float, float, float]] = []
        self.shells: list[tuple[float, float, float, float]] = []
        self.fail_over_m = fail_over_m

        async def found(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> Any:
            self.summaries.append(tuple(box))
            if self.fail_over_m is not None and sum(metres(tuple(box))[::2]) > self.fail_over_m:
                raise SourceError(code, "more than 64 lidar tiles over the lot")
            b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
            return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

        async def read(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> shell.PointsRead:
            self.shells.append(tuple(box))
            return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

        monkeypatch.setattr(lidar, "summarize", found)
        monkeypatch.setattr(shell, "read_points", read)


BASE: dict[str, Any] = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)
BIG = square(-70, -20, 140)
HOUSE = square(-8, -5, 16)


def no_parcel_layer() -> list[Any]:
    """The test sources without the parcel layer: the lidar is read over the 80 m square."""
    return [s for s in sources() if s.kind != "parcels"]


async def run(
    tmp_path: Path,
    ring: Any,
    config: GatherConfig,
    *,
    structures: Any = None,
    parcel: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]], Any, int]:
    router = servers()
    answer = structures if structures is not None else {"features": [feature(ring)]}
    router.on("USA_Structures_View", answer)
    srcs = None if parcel else no_parcel_layer()
    store, gatherer, gid, _ = setup(tmp_path, router, config, srcs)
    assert await gatherer.run(gid) == "succeeded"
    asked = sum("USA_Structures_View" in str(r.url) for r in router.requests)
    return store.finished[gid]["lidar"], store.finished[gid]["sources"], store, asked


async def test_the_area_grows_to_the_footprint_on_record_and_both_reads_use_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    plain, _, _, _ = await run(tmp_path, BIG, GatherConfig(**BASE, structure=True))
    parcel_box = readers.summaries[-1]
    assert "area" not in plain and readers.shells[-1] == parcel_box
    assert metres(parcel_box) == pytest.approx((40, 40, 40, 40), abs=0.1)  # no parcel: 80 m

    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    stored, sources, store, asked = await run(tmp_path, BIG, on)
    wide = readers.summaries[-1]
    assert wide != parcel_box and readers.shells[-1] == wide  # the summary and the shell
    assert stored["area"] == "footprint" and tuple(stored["box_lonlat"]) == wide
    west, south, east, north = metres(wide)
    assert west == pytest.approx(80, abs=0.3) and north == pytest.approx(130, abs=0.3)
    assert south == pytest.approx(40, abs=0.1) and east == pytest.approx(80, abs=0.3)
    before = metres(parcel_box)
    assert all(a >= b - 1e-6 for a, b in zip(metres(wide), before, strict=True))  # never smaller
    # one request for the footprint, made before the lidar, and stored as before
    assert asked == 1 and stored["structure"] == plain["structure"]
    kinds = [o["kind"] for o in sources if o["kind"] in ("structure", "lidar")]
    assert kinds == ["structure", "lidar"]
    assert not store.incidents


async def test_a_house_is_gathered_exactly_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    plain, _, _, _ = await run(tmp_path, HOUSE, GatherConfig(**BASE, structure=True))
    before = (readers.summaries[-1], readers.shells[-1])
    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    stored, _, _, asked = await run(tmp_path, HOUSE, on)
    assert (readers.summaries[-1], readers.shells[-1]) == before and asked == 1
    for record in (plain, stored):
        record["shell"].pop("seconds")
    # The same record but for the setting it says it ran under (EVAL_REPORT 161).
    lidar_differs_only_in(plain, stored, GEO_LIDAR_AREA=("fixed", "footprint"))
    assert "area" not in stored


async def test_a_larger_read_that_fails_reads_the_area_as_it_was_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch, fail_over_m=120.0)
    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    stored, sources, store, _ = await run(tmp_path, BIG, on)
    wide, narrow = readers.summaries[-2:]
    assert sum(metres(wide)[::2]) > 120 > sum(metres(narrow)[::2])
    assert readers.shells == [narrow] and tuple(stored["box_lonlat"]) == narrow
    assert stored["area"] == "fixed"
    assert stored["area_note"] == (
        "the area holding the footprint on record was not read: more than 64 lidar tiles over "
        "the lot"
    )
    assert stored["shell"]["method"] is not None and stored["structure"]["area_m2"] > 19_000
    assert not store.incidents  # the building is read as before: not an incident
    (outcome,) = [o for o in sources if o["kind"] == "lidar"]
    assert outcome["status"] == "ok"


async def test_a_lidar_source_that_fails_at_both_areas_is_the_incident_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch, fail_over_m=0.0)
    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    router = servers()
    router.on("USA_Structures_View", {"features": [feature(BIG)]})
    store, gatherer, gid, _ = setup(tmp_path, router, on, no_parcel_layer())
    assert await gatherer.run(gid) == "succeeded"
    assert store.finished[gid]["lidar"] is None and len(readers.summaries) == 2
    (incident,) = store.incidents
    assert incident.code == E.GEO_LIDAR_UNREADABLE and readers.shells == []
    # without a larger area there is one try, as before
    readers.summaries.clear()
    plain = GatherConfig(**BASE, structure=True)
    store, gatherer, gid, _ = setup(tmp_path, router, plain, no_parcel_layer())
    assert await gatherer.run(gid) == "succeeded" and len(readers.summaries) == 1


async def test_no_footprint_or_a_failed_footprint_source_reads_the_area_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    plain, _, _, _ = await run(tmp_path, HOUSE, GatherConfig(**BASE, structure=True))
    parcel_box = readers.summaries[-1]
    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    stored, _, store, asked = await run(tmp_path, None, on, structures={"features": []})
    assert readers.summaries[-1] == parcel_box and asked == 1 and "area" not in stored
    assert stored["structure"] == {"source": "us-usa-structures", "code": E.GEO_NO_STRUCTURE}
    stored, _, store, asked = await run(
        tmp_path, None, on, structures=httpx.Response(503, content=b"busy")
    )
    assert readers.summaries[-1] == parcel_box and "area" not in stored
    assert stored["structure"] == {"source": "us-usa-structures", "code": E.GEO_SOURCE_HTTP}
    assert len(store.incidents) == 1 and stored["shell"]["method"] is not None


async def test_a_parcels_area_is_never_grown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lot is the property: a footprint running past it is an attached row or another
    lot's building, and the cut at the lot's edge is what refuses it (section 131.2)."""
    readers = Readers(monkeypatch)
    plain, was, _, _ = await run(tmp_path, BIG, GatherConfig(**BASE, structure=True), parcel=True)
    before = (readers.summaries[-1], readers.shells[-1])
    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    stored, now, _, asked = await run(tmp_path, BIG, on, parcel=True)
    assert (readers.summaries[-1], readers.shells[-1]) == before and asked == 1
    west, south, east, north = metres(before[0])
    assert west + east == pytest.approx(70, abs=0.5)  # the 50 m lot and 10 m each side
    for record in (plain, stored):
        record["shell"].pop("seconds")
    lidar_differs_only_in(plain, stored, GEO_LIDAR_AREA=("fixed", "footprint"))
    assert "area" not in stored
    order = [[o["kind"] for o in got if o["kind"] in ("structure", "lidar")] for got in (was, now)]
    assert order == [["lidar", "structure"], ["lidar", "structure"]]  # asked after, as before


def big_lot(router: Any, side_m: float = 400.0) -> None:
    """The parcel layer answers with one lot of ``side_m`` centred on the pin."""
    k = 111_412.84 * math.cos(math.radians(LAT))
    lot = {
        "type": "Feature",
        "geometry": rect(LON - side_m / 2 / k, LAT - side_m / 2 / 111_132.954, side_m, side_m),
        "properties": {"PID": "campus", "OWNER": "A", "ACRES": 39.5},
    }
    router.routes.insert(
        0, ("parcels.test", lambda _r: httpx.Response(200, json={"features": [lot]}))
    )


async def on_a_lot(
    tmp_path: Path, config: GatherConfig, ring: Any = HOUSE, side_m: float = 400.0
) -> tuple[Any, list[dict[str, Any]], Any, int]:
    router = servers()
    big_lot(router, side_m)
    router.on("USA_Structures_View", {"features": [feature(ring)]})
    store, gatherer, gid, _ = setup(tmp_path, router, config)
    assert await gatherer.run(gid) == "succeeded"
    asked = sum("USA_Structures_View" in str(r.url) for r in router.requests)
    return store.finished[gid]["lidar"], store.finished[gid]["sources"], store, asked


async def test_a_lot_of_more_tiles_than_the_limit_is_read_round_its_building(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch, fail_over_m=300.0)
    # as before: the lot is not read, nothing is stored, and it is an incident
    stored, sources, store, asked = await on_a_lot(tmp_path, GatherConfig(**BASE, structure=True))
    assert stored is None and len(readers.summaries) == 1 and asked == 0
    assert sum(metres(readers.summaries[0])[::2]) == pytest.approx(420, abs=1)  # lot and 10 m
    (incident,) = store.incidents
    assert incident.code == E.GEO_LIDAR_UNREADABLE

    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    stored, sources, store, asked = await on_a_lot(tmp_path, on)
    lot, part = readers.summaries[-2:]
    assert metres(part) == pytest.approx((40,) * 4, abs=0.1) and readers.shells == [part]
    assert stored["area"] == "lot_part" and tuple(stored["box_lonlat"]) == part
    assert stored["area_note"] == (
        "the lot was not read whole (more than 64 lidar tiles over the lot): the part round "
        "the building was"
    )
    assert stored["shell"]["method"] is not None and asked == 1
    assert stored["structure"]["area_m2"] == pytest.approx(256.0, abs=0.6)
    assert not store.incidents
    kinds = [o["kind"] for o in sources if o["kind"] in ("structure", "lidar")]
    assert kinds == ["structure", "lidar"]
    (outcome,) = [o for o in sources if o["kind"] == "lidar"]
    assert outcome["status"] == "ok"


async def test_the_part_of_a_lot_holds_a_wide_building_on_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch, fail_over_m=300.0)
    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    stored, _, _, _ = await on_a_lot(tmp_path, on, BIG)
    assert metres(readers.summaries[-1]) == pytest.approx((80, 40, 80, 130), abs=0.3)
    assert stored["area"] == "lot_part"


async def test_a_lot_that_reads_is_never_asked_for_a_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    stored, sources, _, asked = await on_a_lot(tmp_path, on)
    assert len(readers.summaries) == 1 and "area" not in stored and asked == 1
    kinds = [o["kind"] for o in sources if o["kind"] in ("structure", "lidar")]
    assert kinds == ["lidar", "structure"]


async def test_only_the_tile_limit_sends_the_gather_to_the_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    on = GatherConfig(**BASE, structure=True, lidar_area="footprint")
    # another failure of the source is the incident it was, with one try
    readers = Readers(monkeypatch, fail_over_m=300.0, code=E.GEO_SOURCE_HTTP)
    stored, _, store, asked = await on_a_lot(tmp_path, on)
    assert stored is None and len(readers.summaries) == 1 and asked == 0
    assert [i.code for i in store.incidents] == [E.GEO_SOURCE_HTTP]
    # a part that cannot be read either is the incident too, after two tries
    readers = Readers(monkeypatch, fail_over_m=0.0)
    stored, _, store, asked = await on_a_lot(tmp_path, on)
    assert stored is None and len(readers.summaries) == 2 and readers.shells == []
    assert [i.code for i in store.incidents] == [E.GEO_LIDAR_UNREADABLE]
    # a lot no larger than the part has no part to fall back to
    readers = Readers(monkeypatch, fail_over_m=0.0)
    stored, _, store, _ = await on_a_lot(tmp_path, on, side_m=50.0)
    assert stored is None and len(readers.summaries) == 1
    assert [i.code for i in store.incidents] == [E.GEO_LIDAR_UNREADABLE]


async def test_without_the_shell_or_the_footprint_setting_nothing_is_asked_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readers = Readers(monkeypatch)
    for config in (
        GatherConfig(**BASE, lidar_area="footprint"),  # GEO_STRUCTURE off
        GatherConfig(**{**BASE, "shell": False}, structure=True, lidar_area="footprint"),
    ):
        stored, sources, _, asked = await run(tmp_path, BIG, config)
        assert asked == 0 and "area" not in stored and "structure" not in stored
        assert sum(metres(readers.summaries[-1])[::2]) == pytest.approx(80, abs=0.2)


async def test_each_reread_of_the_wall_height_is_its_own_call_with_a_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Readers(monkeypatch)
    router = servers()
    store, _, gid, storage = setup(tmp_path, router, GatherConfig(**BASE))
    beats: list[str] = []
    config = GatherConfig(**BASE, shell_height_reads=4)
    gatherer = Gatherer(
        store, storage, "bucket", router.client(retries=0), config=config, heartbeat=beats.append
    )
    gatherer._sources = setup(tmp_path, router, config)[1]._sources
    calls: list[int] = []
    real = shell.reread_one

    def spy(*a: Any, **kw: Any) -> float | None:
        calls.append(a[4])
        return real(*a, **kw)

    monkeypatch.setattr(shell, "reread_one", spy)
    assert await gatherer.run(gid) == "succeeded"
    assert calls == [0, 1, 2, 3]
    assert [b for b in beats if b.startswith("lidar shell wall height")] == [
        f"lidar shell wall height {k}" for k in (1, 2, 3, 4)
    ]
    stored = store.finished[gid]["lidar"]["shell"]["wall_height"]
    pts = shell_points(LON, LAT)
    assert stored["reads"] == 4 and stored["heights_m"] == [
        real(pts, LON, LAT, _box(store, gid), k) for k in range(4)
    ]


def _box(store: Any, gid: Any) -> tuple[float, float, float, float]:
    w, s, e, n = store.finished[gid]["lidar"]["box_lonlat"]
    x0, y0 = to_mercator(w, s)
    x1, y1 = to_mercator(e, n)
    return (x0, y0, x1, y1)


def test_the_rereads_one_by_one_are_the_rereads_together() -> None:
    from .test_parcels_and_lidar import box_m
    from .test_shell import cloud, points

    pts = points(cloud())
    together = shell.reread_wall_height(pts, LON, LAT, box_m(40), reads=3)
    assert together.heights_m == tuple(
        shell.reread_one(pts, LON, LAT, box_m(40), k) for k in range(3)
    )


def test_the_setting_and_its_default() -> None:
    plain = Settings(_env_file=None, env="test")
    assert plain.geo_lidar_area == "footprint"
    assert GatherConfig.of(plain).lidar_area == "footprint"
    assert GatherConfig().lidar_area == "fixed"  # the gather as it was
    fixed = Settings(_env_file=None, env="test", geo_lidar_area="fixed")
    assert GatherConfig.of(fixed).lidar_area == "fixed"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_lidar_area="parcel")  # type: ignore[arg-type]
    text = (Path(__file__).resolve().parents[3] / ".env.example").read_text()
    assert "\nGEO_LIDAR_AREA=\n" in text
